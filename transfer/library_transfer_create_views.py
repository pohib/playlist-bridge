"""Create a cross-provider transfer from a local library playlist."""

import uuid

from django.contrib import messages
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST

from .library_support import _profile, _safe_candidate_url
from .models import LibraryPlaylist
from .services.common import TransferError
from .services.credential_service import get_session_fingerprint
from .services.library_transfer_workflow import create_library_transfer_workflow


def _start_playlist_transfer(request, playlist, *, error_redirect="playlist_detail"):
    target = request.POST.get("target_provider", "").strip()
    fingerprint = get_session_fingerprint(request)
    try:
        review, matched, unmatched = create_library_transfer_workflow(
            playlist=playlist,
            target_provider=target,
            fingerprint=fingerprint,
            safe_candidate_url=_safe_candidate_url,
        )
    except TransferError as exc:
        messages.error(request, str(exc))
        if error_redirect == "library":
            return redirect("library")
        return redirect("playlist_detail", playlist_id=playlist.pk)

    target_label = dict(LibraryPlaylist.Provider.choices).get(target, target)
    messages.success(
        request,
        f"Создан плейлист {target_label}: найдено {len(matched)} из {review.total}. "
        f"Требуют ручного сопоставления: {len(unmatched)}.",
    )
    return redirect("transfer_review", transfer_id=review.pk)


@require_POST
def transfer_library_playlist(request, playlist_id):
    playlist = get_object_or_404(
        LibraryPlaylist.objects.prefetch_related("tracks"),
        pk=playlist_id,
        profile=_profile(request),
    )
    return _start_playlist_transfer(request, playlist)


@require_POST
def transfer_library_playlist_from_library(request):
    raw_playlist_id = (request.POST.get("playlist_id") or "").strip()
    try:
        playlist_id = uuid.UUID(raw_playlist_id)
    except (TypeError, ValueError, AttributeError) as exc:
        raise Http404 from exc
    playlist = get_object_or_404(
        LibraryPlaylist.objects.prefetch_related("tracks"),
        pk=playlist_id,
        profile=_profile(request),
    )
    return _start_playlist_transfer(request, playlist, error_redirect="library")
