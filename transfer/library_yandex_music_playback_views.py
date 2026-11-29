"""Yandex Music authenticated audio playback endpoints."""

import logging

from django.contrib.auth.decorators import login_required
from django.http import Http404, JsonResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from .library_support import _profile, _yandex_music_access
from .models import LibraryPlaylist, LibraryTrack
from .services.common import TransferError

logger = logging.getLogger(__name__)


@login_required
@require_POST
def get_yandex_track_stream(request, track_id):
    """Return a same-origin audio proxy URL for a track owned by this profile."""
    track = get_object_or_404(
        LibraryTrack.objects.select_related("playlist"),
        pk=track_id,
        playlist__profile=_profile(request),
    )
    if (track.source_provider or track.playlist.provider) != LibraryPlaylist.Provider.YANDEX_MUSIC:
        return JsonResponse({"error": "Эта композиция не относится к Яндекс Музыке."}, status=400)
    response = JsonResponse({
        "url": reverse("library_yandex_track_audio", kwargs={"track_id": track.pk}),
    })
    response["Cache-Control"] = "private, no-store"
    return response


@login_required
@require_GET
def stream_yandex_track_audio(request, track_id):
    """Proxy a fresh, authorized Yandex MP3 stream with byte-range support."""
    track = get_object_or_404(
        LibraryTrack.objects.select_related("playlist"),
        pk=track_id,
        playlist__profile=_profile(request),
    )
    if (track.source_provider or track.playlist.provider) != LibraryPlaylist.Provider.YANDEX_MUSIC:
        raise Http404("Yandex Music track not found")
    track_id_value = (track.external_id or "").split(":", 1)[0]
    if not track_id_value.isdigit():
        raise Http404("Yandex Music track identifier is invalid")

    try:
        upstream = _yandex_music_access(request).open_track_audio(
            track_id_value, request.headers.get("Range", "")
        )
    except TransferError as exc:
        response = JsonResponse({"error": str(exc)}, status=422)
        response["Cache-Control"] = "private, no-store"
        return response

    def chunks():
        try:
            for chunk in upstream.iter_content(chunk_size=64 * 1024):
                if chunk:
                    yield chunk
        finally:
            upstream.close()

    response = StreamingHttpResponse(
        chunks(),
        status=upstream.status_code,
        content_type="audio/mpeg",
    )
    response["Accept-Ranges"] = upstream.headers.get("Accept-Ranges", "bytes")
    for header in ("Content-Range", "Content-Length"):
        if upstream.headers.get(header):
            response[header] = upstream.headers[header]
    response["Content-Disposition"] = "inline"
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response
