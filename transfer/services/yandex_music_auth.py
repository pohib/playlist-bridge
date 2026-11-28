"""Yandex Music OAuth Device Flow helpers."""

import asyncio
import inspect

from .common import TransferError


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
