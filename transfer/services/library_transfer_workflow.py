"""Application workflow for starting a cross-provider playlist transfer."""

from django.conf import settings

from transfer.models import LibraryPlaylist
from transfer.services.common import TransferError
from transfer.services.credential_service import get_access_token, load_payload
from transfer.services.library_transfer_creation import create_library_transfer
from transfer.services.soundcloud_client import SoundCloudClient
from transfer.services.spotify_client import SpotifyClient
from transfer.services.yandex_music_client import YandexMusicClient

MAX_SYNC_TRANSFER_TRACKS = 100
MAX_YANDEX_TRANSFER_TRACKS = 1000


def create_library_transfer_workflow(
    *,
    playlist,
    target_provider,
    fingerprint,
    safe_candidate_url,
    review=None,
    progress_callback=None,
    dispatch_token=None,
):
    """Validate a transfer request, authorize its provider and create its review."""
    if target_provider not in {
        LibraryPlaylist.Provider.SPOTIFY,
        LibraryPlaylist.Provider.SOUNDCLOUD,
        LibraryPlaylist.Provider.YANDEX_MUSIC,
    }:
        raise TransferError("Выберите поддерживаемый целевой сервис.")

    track_count = playlist.tracks.count()
    if not track_count:
        raise TransferError("В плейлисте нет композиций для переноса.")
    limit = (
        MAX_YANDEX_TRANSFER_TRACKS
        if target_provider == LibraryPlaylist.Provider.YANDEX_MUSIC
        else MAX_SYNC_TRANSFER_TRACKS
    )
    if track_count > limit:
        raise TransferError(
            f"Для выбранного сервиса доступен перенос до {limit} композиций за один запуск."
        )
    tracks = list(playlist.tracks.all())

    if target_provider == LibraryPlaylist.Provider.SPOTIFY:
        client = SpotifyClient(
            settings.SPOTIFY_CLIENT_ID,
            settings.SPOTIFY_CLIENT_SECRET,
            settings.SPOTIFY_REDIRECT_URI,
        )
    elif target_provider == LibraryPlaylist.Provider.SOUNDCLOUD:
        client = SoundCloudClient(
            settings.SOUNDCLOUD_CLIENT_ID,
            settings.SOUNDCLOUD_CLIENT_SECRET,
            settings.SOUNDCLOUD_REDIRECT_URI,
        )
    else:
        _credential, payload = load_payload(fingerprint, "yandex_music")
        client = YandexMusicClient(payload["access_token"])
        token = None

    if target_provider != LibraryPlaylist.Provider.YANDEX_MUSIC:
        token, _ = get_access_token(fingerprint, target_provider, client)
    return create_library_transfer(
        playlist=playlist,
        target_provider=target_provider,
        tracks=tracks,
        client=client,
        token=token,
        safe_candidate_url=safe_candidate_url,
        review=review,
        progress_callback=progress_callback,
        dispatch_token=dispatch_token,
    )
