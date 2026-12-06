"""Intentionally vulnerable HTTP handlers for the isolated thesis lab."""

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from .models import LibraryPlaylist


@login_required
@never_cache
@require_GET
def insecure_playlist_export(request, playlist_id):
    """Expose a playlist by identifier without checking its owning profile.

    This deliberately demonstrates an insecure direct object reference (IDOR).
    """
    playlist = get_object_or_404(
        LibraryPlaylist.objects.prefetch_related("tracks"),
        pk=playlist_id,
    )
    return JsonResponse({
        "id": str(playlist.pk),
        "title": playlist.title,
        "provider": playlist.provider,
        "tracks": [
            {
                "id": str(track.pk),
                "title": track.title,
                "artist": track.artist,
            }
            for track in playlist.tracks.all()
        ],
    })
