"""Yandex Music connection and library import endpoints."""
from uuid import UUID

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST

from .library_support import _profile, _yandex_music_access
from .models import LibraryPlaylist
from .services.common import TransferError
from .services.credential_service import delete_credential, get_session_fingerprint, store_credential


@require_POST
def connect_yandex_music(request):
    token = (request.POST.get("token") or "").strip()
    if not token or len(token) > 4096:
        messages.error(request, "Введи корректный токен Яндекс Музыки.")
        return redirect("connections")
    fingerprint = get_session_fingerprint(request)
    try:
        from .services.yandex_music_client import YandexMusicClient
        client = YandexMusicClient(token)
        store_credential(
            fingerprint, "yandex_music", {"access_token": token},
            external_user_id=client.account_uid,
        )
    except TransferError as exc:
        messages.error(request, str(exc))
        return redirect("connections")
    messages.success(request, "Яндекс Музыка подключена. Токен сохранён в зашифрованном виде.")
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
                messages.error(request, "Выбери корректный плейлист для добавления композиции.")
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
    messages.success(request, f"Яндекс Музыка: импортировано плейлистов {imported}, композиций {track_count}.")
    return redirect("library")
