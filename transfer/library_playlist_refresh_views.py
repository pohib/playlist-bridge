"""HTTP endpoint for refreshing imported playlists from their source provider."""

import logging

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST

from .library_support import (
    _profile,
    _soundcloud_access,
    _spotify_access,
    _yandex_music_access,
)
from .models import LibraryPlaylist
from .services.common import TransferError
from .services.library_playlist_refresh import refresh_library_playlist
from .services.vk_client import VKClient

logger = logging.getLogger(__name__)


@require_POST
def refresh_playlist(request, playlist_id):
    playlist = get_object_or_404(
        LibraryPlaylist, pk=playlist_id, profile=_profile(request)
    )
    try:
        clients = {}
        if playlist.provider == LibraryPlaylist.Provider.VK:
            clients["vk_client"] = VKClient()
        elif playlist.provider == LibraryPlaylist.Provider.SPOTIFY:
            clients["spotify_client"], clients["spotify_token"] = _spotify_access(request)
        elif playlist.provider == LibraryPlaylist.Provider.SOUNDCLOUD:
            clients["soundcloud_client"], clients["soundcloud_token"] = _soundcloud_access(request)
        elif playlist.provider == LibraryPlaylist.Provider.YANDEX_MUSIC:
            clients["yandex_client"] = _yandex_music_access(request)
        added, source_count = refresh_library_playlist(playlist, **clients)
    except (ValueError, TransferError) as exc:
        messages.error(request, str(exc))
    except Exception:
        logger.exception("Unexpected error while refreshing library playlist id=%s", playlist.pk)
        messages.error(request, "Не удалось обновить плейлист. Подробности записаны в журнал.")
    else:
        if added:
            messages.success(
                request,
                f"Плейлист обновлён: добавлено {added} новых композиций из {source_count} в источнике.",
            )
        else:
            messages.info(
                request,
                f"Плейлист уже актуален: новых композиций нет (в источнике {source_count}).",
            )
    return redirect("playlist_detail", playlist_id=playlist.pk)
