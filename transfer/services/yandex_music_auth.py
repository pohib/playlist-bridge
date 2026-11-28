"""Yandex Music OAuth Device Flow helpers."""

import asyncio
import inspect

import requests

from .common import ReauthorizationRequired, TransferError


def _value(value, key, default=None):
    if isinstance(value, dict):
        return value.get(key, default)
    return getattr(value, key, default)


async def _close_client(client):
    close = getattr(client, "close", None)
    if close is None:
        return
    result = close()
    if inspect.isawaitable(result):
        await result


async def _request_device_code():
    from yandex_music import ClientAsync

    client = ClientAsync()
    try:
        code = await client.request_device_code(device_name="Playlist Bridge")
        device_code = _value(code, "device_code")
        user_code = _value(code, "user_code")
        verification_url = _value(code, "verification_url")
        expires_in = int(_value(code, "expires_in", 0) or 0)
        interval = int(_value(code, "interval", 5) or 5)
        if not all((device_code, user_code, verification_url)) or expires_in <= 0:
            raise ValueError("Incomplete device authorization response")
        return {
            "device_code": str(device_code),
            "user_code": str(user_code),
            "verification_url": str(verification_url),
            "expires_in": expires_in,
            "interval": max(2, interval),
        }
    except Exception as exc:
        raise TransferError(
            "Не удалось начать вход в Яндекс Музыку. Попробуй ещё раз позже."
        ) from exc
    finally:
        await _close_client(client)


async def _poll_device_token(device_code):
    from yandex_music import ClientAsync

    client = ClientAsync()
    try:
        token = await client.poll_device_token(device_code)
        if token is None:
            return None
        payload = {
            "access_token": _value(token, "access_token"),
            "refresh_token": _value(token, "refresh_token", "") or "",
            "expires_in": int(_value(token, "expires_in", 0) or 0),
            "token_type": _value(token, "token_type", "bearer") or "bearer",
        }
        if not payload["access_token"]:
            raise ValueError("OAuth response has no access token")
        return payload
    except Exception as exc:
        raise TransferError(
            "Не удалось завершить вход в Яндекс Музыку. Код мог истечь или вход был отменён. Начни подключение заново."
        ) from exc
    finally:
        await _close_client(client)


def request_yandex_device_code():
    """Request a short-lived user code from Yandex."""
    try:
        return asyncio.run(_request_device_code())
    except RuntimeError as exc:
        raise TransferError("Не удалось запустить авторизацию Яндекс Музыки.") from exc


def poll_yandex_device_token(device_code):
    """Check whether the user approved the pending device authorization."""
    try:
        return asyncio.run(_poll_device_token(device_code))
    except RuntimeError as exc:
        raise TransferError("Не удалось проверить вход в Яндекс Музыку.") from exc



YANDEX_MUSIC_OAUTH_CLIENT_ID = "23cabbbdc6cd418abb4b39c32c41195d"
YANDEX_OAUTH_TOKEN_URL = "https://oauth.yandex.ru/token"  # nosec B105 - OAuth endpoint URL, not a credential


def refresh_yandex_music_token(refresh_token):
    """Exchange a Yandex Music refresh token for the current OAuth token pair."""
    if not isinstance(refresh_token, str) or not refresh_token or len(refresh_token) > 4096:
        raise ReauthorizationRequired(
            "Авторизация Яндекс Музыки больше недействительна. Подключи аккаунт повторно."
        )

    try:
        response = requests.post(
            YANDEX_OAUTH_TOKEN_URL,
            data={
                "grant_type": "refresh_token",
                "client_id": YANDEX_MUSIC_OAUTH_CLIENT_ID,
                "refresh_token": refresh_token,
            },
            headers={"Accept": "application/json"},
            timeout=(5, 15),
            allow_redirects=False,
        )
    except requests.RequestException as exc:
        raise TransferError(
            "Не удалось связаться с Яндекс OAuth для продления авторизации. Попробуй ещё раз."
        ) from exc

    try:
        payload = response.json()
    except ValueError as exc:
        raise TransferError(
            "Яндекс OAuth вернул некорректный ответ при продлении авторизации."
        ) from exc

    if (
        response.status_code == 400
        and isinstance(payload, dict)
        and payload.get("error") == "invalid_grant"
    ):
        raise ReauthorizationRequired(
            "Яндекс отозвал или срок действия авторизации истёк. Подключи аккаунт повторно."
        )
    if response.status_code != 200 or not isinstance(payload, dict):
        raise TransferError(
            "Не удалось продлить авторизацию Яндекс Музыки. Попробуй ещё раз позже."
        )

    access_token = payload.get("access_token")
    expires_in = payload.get("expires_in")
    if not isinstance(access_token, str) or not access_token:
        raise TransferError("Яндекс OAuth не вернул новый токен доступа.")
    try:
        expires_in = int(expires_in)
    except (TypeError, ValueError, OverflowError) as exc:
        raise TransferError("Яндекс OAuth вернул некорректный срок действия токена.") from exc
    if expires_in <= 0:
        raise TransferError("Яндекс OAuth вернул некорректный срок действия токена.")

    return {
        "access_token": access_token,
        "refresh_token": payload.get("refresh_token") or refresh_token,
        "expires_in": expires_in,
        "token_type": payload.get("token_type") or "bearer",
    }
