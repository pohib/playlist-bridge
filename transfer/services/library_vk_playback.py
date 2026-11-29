"""VK stream resolution and bounded upstream audio connection."""

import logging
import re
import time

import requests

from .common import TransferError

logger = logging.getLogger(__name__)


class VKPlaybackError(Exception):
    """Expected, safe-to-return failure while resolving a VK audio stream."""

    def __init__(self, message, status_code=422, error_code="vk_stream_unavailable"):
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code


def resolve_vk_track_stream(api, playlist, external_id, stream_format):
    """Resolve playlist-local IDs and request a fresh short-lived VK stream URL."""
    audio_id = external_id
    # Playlist audio access keys can rotate. Refresh the exact ID from the
    # source playlist even when the stored ID already contains an old key.
    base_audio_id = "_".join(audio_id.split("_")[:2])
    if (
        re.fullmatch(r"-?\d+_\d+(?:_[A-Za-z0-9]+)?", audio_id)
        and "/music/playlist/" in (playlist.external_url or "")
    ):
        try:
            audio_id = api.resolve_playlist_audio_id(
                playlist.external_url, base_audio_id
            )
        except (ValueError, TransferError) as exc:
            logger.warning(
                "VK playlist audio ID refresh failed (audio_id=%s): %s",
                base_audio_id,
                exc,
            )
            raise VKPlaybackError(
                "Не удалось разрешить аудиозапись VK.",
                error_code="vk_playlist_lookup_failed",
            ) from exc

    last_error = None
    for attempt in range(2):
        try:
            return api.get_track_stream(audio_id, stream_format)
        except TransferError as exc:
            last_error = exc
            logger.warning(
                "VK stream resolution failed (audio_id=%s, format=%s, attempt=%s): %s",
                base_audio_id,
                stream_format,
                attempt + 1,
                exc,
            )
            if "ограничение доступа" in str(exc).lower() or "не предоставил" in str(exc).lower():
                break
            if attempt == 0:
                time.sleep(0.35)
    raise VKPlaybackError(
        "VK временно не предоставил аудиопоток. Попробуйте запустить трек позже."
    ) from last_error


def open_vk_track_audio(api, playlist, external_id, range_header="", stream_format="mp3"):
    """Open a fresh VK audio response and validate its Range semantics."""
    if stream_format not in {"mp3", "hls_ts"}:
        raise VKPlaybackError("Неподдерживаемый формат потока.", 400)
    stream = resolve_vk_track_stream(api, playlist, external_id, stream_format)
    headers = {
        **api.token_provider.BROWSER_HEADERS,
        "Accept": "audio/*,application/vnd.apple.mpegurl,video/mp2t,*/*;q=0.8",
        "Referer": api.token_provider.referer,
    }
    if range_header:
        headers["Range"] = range_header
    try:
        upstream = requests.get(
            stream["url"],
            headers=headers,
            stream=True,
            timeout=(8, 45),
            allow_redirects=False,
        )
    except requests.RequestException as exc:
        logger.exception("VK CDN stream request failed")
        raise VKPlaybackError(
            "Не удалось подключиться к CDN VK. Попробуйте запустить трек ещё раз.",
            502,
        ) from exc

    if upstream.status_code not in {200, 206}:
        upstream.close()
        raise VKPlaybackError("VK CDN не смог отдать аудиопоток.", 502)
    if upstream.status_code == 206 and not upstream.headers.get("Content-Range"):
        upstream.close()
        raise VKPlaybackError("VK CDN вернул некорректный диапазон аудио.", 502)
    return upstream
