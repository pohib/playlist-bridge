"""Intentionally vulnerable HTTP handlers for the isolated thesis lab."""

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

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


@login_required
@never_cache
@require_POST
def insecure_expression_evaluator(request):
    """Evaluate attacker-controlled Python expressions (intentional RCE lab).

    The endpoint is deliberately unsafe. Keep it confined to the local lab
    container; never expose it through a public ingress.
    """
    expression = request.POST.get("expression", "")
    if not expression or len(expression) > 512:
        return JsonResponse({"error": "invalid expression"}, status=400)

    try:
        result = eval(expression, {"__builtins__": __builtins__}, {})
    except Exception as exc:
        return JsonResponse({"error": type(exc).__name__}, status=400)

    return JsonResponse({"result": str(result)[:4096]})
