"""Create a cross-provider transfer from a local library playlist."""

import logging
import uuid

from django.contrib import messages
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST

from .library_support import _profile
from .models import (
    LibraryPlaylist,
    LibraryTransfer,
    LibraryTransferEvent,
    LibraryTransferItem,
    LibraryTransferOperation,
)
from .services.library_transfer_events import record_library_transfer_event
from .tasks import run_library_transfer

logger = logging.getLogger(__name__)


def _start_playlist_transfer(request, playlist, *, error_redirect="playlist_detail"):
    target = (request.POST.get("target_provider") or "").strip()
    supported = {
        LibraryPlaylist.Provider.SPOTIFY,
        LibraryPlaylist.Provider.SOUNDCLOUD,
        LibraryPlaylist.Provider.YANDEX_MUSIC,
    }
    if target not in supported:
        messages.error(request, "Выбери поддерживаемый целевой сервис.")
        if error_redirect == "library":
            return redirect("library")
        return redirect("playlist_detail", playlist_id=playlist.pk)

    track_count = playlist.tracks.count()
    if not track_count:
        messages.error(request, "В плейлисте нет композиций для переноса.")
        if error_redirect == "library":
            return redirect("library")
        return redirect("playlist_detail", playlist_id=playlist.pk)

    limit = 1000 if target == LibraryPlaylist.Provider.YANDEX_MUSIC else 100
    if track_count > limit:
        messages.error(
            request,
            f"Для выбранного сервиса доступен перенос до {limit} композиций за один запуск.",
        )
        if error_redirect == "library":
            return redirect("library")
        return redirect("playlist_detail", playlist_id=playlist.pk)

    with transaction.atomic():
        locked_playlist = LibraryPlaylist.objects.select_for_update().get(
            pk=playlist.pk,
            profile=playlist.profile,
        )
        existing = LibraryTransfer.objects.filter(
            profile=locked_playlist.profile,
            source_playlist=locked_playlist,
            target_provider=target,
            status__in=[LibraryTransfer.Status.QUEUED, LibraryTransfer.Status.RUNNING],
        ).order_by("-created_at").first()
        if existing:
            messages.info(
                request,
                "Перенос этого плейлиста в выбранный сервис уже выполняется. "
                "Открой существующую задачу, чтобы не создать дубликат.",
            )
            return redirect("transfer_review", transfer_id=existing.pk)

        uncertain = LibraryTransfer.objects.filter(
            profile=locked_playlist.profile,
            source_playlist=locked_playlist,
            target_provider=target,
        ).filter(
            Q(operations__status__in=[
                LibraryTransferOperation.Status.IN_PROGRESS,
                LibraryTransferOperation.Status.UNCERTAIN,
            ])
            | Q(
                status=LibraryTransfer.Status.FAILED,
                operations__status=LibraryTransferOperation.Status.SUCCEEDED,
            )
            | Q(
                operations__status=LibraryTransferOperation.Status.SUCCEEDED,
                operations__item__status=LibraryTransferItem.Status.PENDING,
            )
            | Q(
                operations__operation_type=LibraryTransferOperation.Type.INITIAL_PUBLISH,
                operations__status=LibraryTransferOperation.Status.SUCCEEDED,
            )
        ).distinct().order_by("-created_at").first()
        if uncertain:
            messages.error(
                request,
                "Для этого плейлиста и сервиса уже есть опубликованный или несверенный перенос. "
                "Повторная публикация заблокирована, открой существующую задачу.",
            )
            return redirect("transfer_review", transfer_id=uncertain.pk)

        review = LibraryTransfer.objects.create(
            profile=locked_playlist.profile,
            source_playlist=locked_playlist,
            target_provider=target,
            provider_playlist_id="",
            status=LibraryTransfer.Status.QUEUED,
            stage="queued",
            stage_detail="Ожидает свободного обработчика",
            progress=0,
            total=track_count,
        )
        record_library_transfer_event(
            transfer=review,
            event_type=LibraryTransferEvent.Type.QUEUED,
            to_status=LibraryTransfer.Status.QUEUED,
            stage="queued",
        )

    enqueued = True
    try:
        run_library_transfer.delay(str(review.pk))
    except Exception:
        logger.exception("Could not enqueue library transfer id=%s", review.pk)
        review.status = LibraryTransfer.Status.FAILED
        review.stage = "failed"
        review.stage_detail = "Не удалось запустить фоновую задачу"
        review.error = "Не удалось поставить перенос в очередь. Попробуй ещё раз."
        review.save(update_fields=["status", "stage", "stage_detail", "error"])
        record_library_transfer_event(
            transfer=review,
            event_type=LibraryTransferEvent.Type.FAILED,
            from_status=LibraryTransfer.Status.QUEUED,
            to_status=LibraryTransfer.Status.FAILED,
            stage="failed",
        )
        enqueued = False

    target_label = dict(LibraryPlaylist.Provider.choices).get(target, target)
    if enqueued:
        messages.success(
            request,
            f"Перенос в {target_label} поставлен в очередь. "
            f"Статус и обработка треков доступны на отдельной странице.",
        )
    else:
        messages.error(request, review.error)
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
