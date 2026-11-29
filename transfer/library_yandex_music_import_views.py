"""Yandex Music connection and library import endpoints."""
import time
from uuid import UUID

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_POST

from .library_support import _profile, _yandex_music_access
from .models import LibraryPlaylist
from .services.common import TransferError
from .services.credential_service import delete_credential, get_session_fingerprint, store_credential
from .services.yandex_music_auth import poll_yandex_device_token, request_yandex_device_code


@require_POST
def connect_yandex_music(request):
    """Start Yandex OAuth Device Flow without asking the user to paste a token."""
    try:
        code = request_yandex_device_code()
    except TransferError as exc:
        messages.error(request, str(exc))
        return redirect("connections")

    request.session["yandex_music_device_auth"] = {
        "device_code": code["device_code"],
        "user_code": code["user_code"],
        "verification_url": code["verification_url"],
        "expires_at": time.time() + code["expires_in"],
        "interval": code["interval"],
        "next_poll_at": 0,
    }
    request.session.modified = True
    messages.info(request, "Откройте страницу Яндекса, подтвердите вход и вернитесь сюда для проверки.")
    return redirect("connections")


@require_POST
def poll_yandex_music_connection(request):
    """Poll one Device Flow attempt; the device code never leaves the server."""
    auth = request.session.get("yandex_music_device_auth")
    if not isinstance(auth, dict) or not auth.get("device_code"):
        messages.error(request, "Активный вход в Яндекс Музыку не найден. Начните подключение заново.")
        return redirect("connections")

    now = time.time()
    if now >= float(auth.get("expires_at", 0)):
        request.session.pop("yandex_music_device_auth", None)
        messages.error(request, "Срок действия кода входа истёк. Начните подключение заново.")
        return redirect("connections")
    if now < float(auth.get("next_poll_at", 0)):
        messages.info(request, "Подождите несколько секунд перед следующей проверкой входа.")
        return redirect("connections")

    try:
        token = poll_yandex_device_token(auth["device_code"])
        if token is None:
            auth["next_poll_at"] = now + max(2, int(auth.get("interval", 5)))
            request.session["yandex_music_device_auth"] = auth
            request.session.modified = True
            messages.info(request, "Подтверждение пока не получено. Завершите вход на странице Яндекса и проверьте ещё раз.")
            return redirect("connections")

        access_token = token.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise TransferError("Яндекс не вернул данные авторизации. Попробуйте подключить сервис ещё раз.")

        from .services.yandex_music_client import YandexMusicClient

        client = YandexMusicClient(access_token)
        store_credential(
            get_session_fingerprint(request),
            "yandex_music",
            {
                "access_token": access_token,
                "refresh_token": token.get("refresh_token", ""),
                "expires_in": int(token.get("expires_in", 0) or 0),
                "token_type": token.get("token_type", "bearer"),
            },
            external_user_id=client.account_uid,
        )
    except TransferError as exc:
        messages.error(request, str(exc))
        return redirect("connections")
    finally:
        # Keep a pending code only while the user is still completing this login.
        pass

    request.session.pop("yandex_music_device_auth", None)
    request.session.modified = True
    messages.success(request, "Яндекс Музыка успешно подключена. Данные авторизации сохранены в зашифрованном виде.")
    return redirect("connections")


@require_POST
def disconnect_yandex_music(request):
    delete_credential(get_session_fingerprint(request), "yandex_music")
    messages.success(request, "Подключение Яндекс Музыки отключено.")
    return redirect("connections")


@require_POST
def import_yandex_music_playlist(request):
    from .services.library_import_yandex_music import import_yandex_music_playlist as import_playlist

    try:
        playlist, count = import_playlist(
            _profile(request), _yandex_music_access(request),
            (request.POST.get("source_url") or "").strip(),
        )
    except (ValueError, TransferError) as exc:
        messages.error(request, str(exc))
        return redirect("library")
    messages.success(request, f"Импортирован плейлист «{playlist.title}»: {count} композиций.")
    return redirect("library")


@require_POST
def import_yandex_music_track(request):
    from .services.library_import_yandex_music import import_yandex_music_track as import_track

    profile = _profile(request)
    try:
        playlist_id = (request.POST.get("playlist_id") or "").strip()
        playlist = None
        if playlist_id:
            try:
                playlist_uuid = UUID(playlist_id)
            except (AttributeError, TypeError, ValueError, OverflowError):
                messages.error(request, "Выберите корректный плейлист для добавления композиции.")
                return redirect("library")
            playlist = get_object_or_404(LibraryPlaylist, pk=playlist_uuid, profile=profile)
        playlist = import_track(
            profile, _yandex_music_access(request),
            (request.POST.get("source_url") or "").strip(), playlist=playlist,
        )
    except (ValueError, TransferError) as exc:
        messages.error(request, str(exc))
        return redirect("library")
    messages.success(request, f"Композиция добавлена в «{playlist.title}».")
    return redirect("playlist_detail", playlist_id=playlist.pk)


@require_POST
def import_yandex_music_library(request):
    from .services.library_import_yandex_music import import_yandex_music_library as import_library

    try:
        imported, track_count = import_library(
            _profile(request), _yandex_music_access(request),
        )
    except TransferError as exc:
        messages.error(request, str(exc))
        return redirect("library")
    if imported:
        messages.success(
            request,
            f"Яндекс Музыка: добавлено плейлистов {imported}, композиций {track_count}.",
        )
    else:
        messages.info(
            request,
            "Новых плейлистов не найдено: возможно, они уже импортированы или в аккаунте нет доступных композиций.",
        )
    return redirect("library")


@login_required
@require_GET
def select_yandex_music_playlists(request):
    """Show the connected account's playlists before importing any of them."""
    from .services.library_import_yandex_music import list_yandex_music_playlists

    profile = _profile(request)
    try:
        playlists = list_yandex_music_playlists(
            profile, _yandex_music_access(request),
        )
    except TransferError as exc:
        messages.error(request, str(exc))
        return redirect("connections")
    return render(request, "transfer/yandex_music_playlist_selection.html", {
        "yandex_playlists": playlists,
        "already_imported_count": sum(item["already_imported"] for item in playlists),
    })


@login_required
@require_POST
def import_selected_yandex_music_playlists(request):
    from .services.library_import_yandex_music import (
        import_selected_yandex_music_playlists as import_selected,
    )

    selected_ids = request.POST.getlist("playlist_ids")
    try:
        imported, track_count, skipped = import_selected(
            _profile(request), _yandex_music_access(request), selected_ids,
        )
    except TransferError as exc:
        messages.error(request, str(exc))
        return redirect("yandex_music_playlist_selection")
    if imported:
        messages.success(
            request,
            f"Импортировано плейлистов: {imported}, композиций: {track_count}. Уже имелись в библиотеке: {skipped}.",
        )
    elif skipped:
        messages.info(request, f"Все выбранные плейлисты уже есть в библиотеке. Пропущено: {skipped}.")
    else:
        messages.info(request, "Новых плейлистов для импорта не найдено.")
    return redirect("library")
