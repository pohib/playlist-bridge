"""Review and finalize track matches for cross-provider library transfers."""

import uuid

from django.contrib import messages
from django.db import transaction
from django.db.models import Count, Max
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from .library_support import (
    _profile,
    _safe_candidate_url,
    _soundcloud_access,
    _spotify_access,
    _yandex_music_access,
)
from .models import (
    LibraryTransfer,
    LibraryTransferEvent,
    LibraryTransferOperation,
)
from .services.common import TransferError
from .services.library_transfer_events import (
    record_library_transfer_event,
    update_library_transfer_operation,
)
from .services.library_transfer_review import (
    select_transfer_candidate as apply_transfer_candidate,
)
from .services.library_transfer_review import skip_all_pending_transfer_items
from .services.library_transfer_review import (
    skip_transfer_item as skip_pending_transfer_item,
)
from .services.library_transfer_review_queries import (
    get_transfer_candidate_url,
    get_transfer_review_page,
    get_transfer_target_url,
)
from .services.library_transfer_review_search import search_pending_transfer_item
from .services.provider_catalog_access import get_catalog_access


@require_GET
def open_transfer_target(request, transfer_id):
    review, target_url = get_transfer_target_url(
        profile=_profile(request),
        transfer_id=transfer_id,
        safe_candidate_url=_safe_candidate_url,
    )
    if not target_url:
        messages.error(request, "Ссылка на целевой плейлист недоступна.")
        return redirect("transfer_review", transfer_id=review.pk)
    return redirect(target_url)


@require_GET
def open_transfer_candidate(request, transfer_id, item_id, candidate_id):
    review, candidate_url = get_transfer_candidate_url(
        profile=_profile(request),
        transfer_id=transfer_id,
        item_id=item_id,
        candidate_id=candidate_id,
        safe_candidate_url=_safe_candidate_url,
    )
    if not candidate_url:
        messages.error(request, "Ссылка на вариант недоступна.")
        return redirect("transfer_review", transfer_id=review.pk)
    return redirect(candidate_url)


@require_GET
def transfer_review(request, transfer_id):
    review, items, first_pending_id = get_transfer_review_page(
        profile=_profile(request),
        transfer_id=transfer_id,
    )
    status_counts = {
        row["status"]: row["total"]
        for row in review.items.values("status").annotate(total=Count("pk"))
    }
    matched_count = status_counts.get("matched", review.matched)
    pending_count = status_counts.get("pending", 0)
    skipped_count = status_counts.get("skipped", review.skipped)
    processed_count = matched_count + skipped_count
    if review.status in ("queued", "running", "failed"):
        progress_percent = review.progress
    else:
        progress_percent = round(processed_count * 100 / review.total) if review.total else 100
    return render(request, "transfer/transfer_review.html", {
        "transfer": review,
        "items": items,
        "first_pending_id": first_pending_id,
        "matched_count": matched_count,
        "pending_count": pending_count,
        "skipped_count": skipped_count,
        "processed_count": processed_count,
        "progress_percent": progress_percent,
    })


@never_cache
@require_GET
def transfer_status_api(request, transfer_id):
    """Return the latest transfer state for in-place UI updates."""
    transfer = get_object_or_404(
        LibraryTransfer.objects.filter(profile=_profile(request)),
        pk=transfer_id,
    )
    counts = {
        row["status"]: row["total"]
        for row in transfer.items.values("status").annotate(total=Count("pk"))
    }
    matched = counts.get("matched", transfer.matched)
    pending = counts.get("pending", 0)
    matching = counts.get("matching", 0)
    found = counts.get("found", 0)
    skipped = counts.get("skipped", transfer.skipped)
    processed = matched + skipped
    progress = (
        transfer.progress
        if transfer.status in ("queued", "running", "failed")
        else round(processed * 100 / transfer.total) if transfer.total else 100
    )
    items = []
    first_pending_id = None
    items_cursor = transfer.items.aggregate(cursor=Max("updated_at"))["cursor"]
    items_cursor = items_cursor.isoformat() if items_cursor else ""
    if transfer.status in (
        LibraryTransfer.Status.RUNNING, LibraryTransfer.Status.FAILED,
        LibraryTransfer.Status.REVIEW, LibraryTransfer.Status.COMPLETED,
    ):
        item_queryset = transfer.items.select_related("source_track").order_by("position")
        since = parse_datetime(request.GET.get("items_since", ""))
        if since and transfer.status in (LibraryTransfer.Status.RUNNING, LibraryTransfer.Status.REVIEW):
            item_queryset = item_queryset.filter(updated_at__gte=since)
        items = [
            {
                "id": str(item.pk),
                "position": item.position + 1,
                "title": item.source_track.title,
                "artist": item.source_track.artist,
                "album": item.source_track.album,
                "status": item.status,
                "candidates": [
                    {
                        "id": str(candidate.get("id") or ""),
                        "title": str(candidate.get("title") or ""),
                        "artist": str(candidate.get("artist") or ""),
                        "has_url": bool(candidate.get("url")),
                    }
                    for candidate in (item.candidates or [])
                    if isinstance(candidate, dict) and candidate.get("id")
                ],
            }
            for item in item_queryset
        ]
        if transfer.status in (LibraryTransfer.Status.REVIEW, LibraryTransfer.Status.COMPLETED):
            pending_id = transfer.items.filter(
                status="pending",
            ).order_by("position").values_list("pk", flat=True).first()
            first_pending_id = str(pending_id) if pending_id else None
    return JsonResponse({
        "status": transfer.status,
        "status_label": transfer.get_status_display(),
        "stage": transfer.stage,
        "stage_detail": transfer.stage_detail,
        "progress": progress,
        "total": transfer.total,
        "matched": matched,
        "pending": pending,
        "matching": matching,
        "found": found,
        "skipped": skipped,
        "processed": processed,
        "error": transfer.error,
        "target_url": transfer.target_url,
        "is_active": transfer.status in ("queued", "running"),
        "items": items,
        "items_cursor": items_cursor,
        "first_pending_id": first_pending_id,
    })


@require_POST
def search_transfer_item(request, transfer_id, item_id):
    try:
        review, _item, candidates = search_pending_transfer_item(
            profile=_profile(request),
            transfer_id=transfer_id,
            item_id=item_id,
            query=(request.POST.get("query") or "").strip(),
            spotify_access=lambda: get_catalog_access("spotify"),
            soundcloud_access=lambda: get_catalog_access("soundcloud"),
            yandex_music_access=lambda: _yandex_music_access(request),
            safe_candidate_url=_safe_candidate_url,
        )
    except TransferError as exc:
        if request.headers.get("Accept") == "application/json":
            return JsonResponse({"error": str(exc)}, status=400)
        messages.error(request, str(exc))
        return redirect("transfer_review", transfer_id=transfer_id)

    if request.headers.get("Accept") == "application/json":
        return JsonResponse({"ok": True, "message": f"Найдено вариантов: {len(candidates)}."})
    messages.success(
        request,
        f"Найдено вариантов: {len(candidates)}. Выберите правильную композицию.",
    )
    return redirect("transfer_review", transfer_id=review.pk)


@require_POST
def select_transfer_candidate(request, transfer_id, item_id):
    try:
        review, item, candidate = apply_transfer_candidate(
            profile=_profile(request),
            transfer_id=transfer_id,
            item_id=item_id,
            candidate_id=(request.POST.get("candidate_id") or "").strip(),
            spotify_access=lambda: _spotify_access(request),
            soundcloud_access=lambda: _soundcloud_access(request),
            yandex_music_access=lambda: _yandex_music_access(request),
            safe_candidate_url=_safe_candidate_url,
        )
    except TransferError as exc:
        if request.headers.get("Accept") == "application/json":
            return JsonResponse({"error": str(exc)}, status=400)
        messages.error(request, str(exc))
        return redirect("transfer_review", transfer_id=transfer_id)

    message = f"«{candidate.get('title') or item.source_track.title}» добавлен в целевой плейлист."
    if request.headers.get("Accept") == "application/json":
        return JsonResponse({"ok": True, "message": message})
    messages.success(request, message)
    return redirect("transfer_review", transfer_id=review.pk)


@require_POST
def skip_transfer_item(request, transfer_id, item_id):
    try:
        review, item = skip_pending_transfer_item(
            profile=_profile(request),
            transfer_id=transfer_id,
            item_id=item_id,
        )
    except TransferError as exc:
        if request.headers.get("Accept") == "application/json":
            return JsonResponse({"error": str(exc)}, status=400)
        messages.error(request, str(exc))
        return redirect("transfer_review", transfer_id=transfer_id)

    message = f"«{item.source_track.title}» пропущен."
    if request.headers.get("Accept") == "application/json":
        return JsonResponse({"ok": True, "message": message})
    messages.info(request, message)
    return redirect("transfer_review", transfer_id=review.pk)


@require_POST
def skip_all_transfer_items(request, transfer_id):
    try:
        review, items = skip_all_pending_transfer_items(
            profile=_profile(request),
            transfer_id=transfer_id,
        )
    except TransferError as exc:
        if request.headers.get("Accept") == "application/json":
            return JsonResponse({"error": str(exc)}, status=400)
        messages.error(request, str(exc))
        return redirect("transfer_review", transfer_id=transfer_id)
    message = f"Пропущено композиций: {len(items)}. Ручная проверка завершена."
    if request.headers.get("Accept") == "application/json":
        return JsonResponse({"ok": True, "message": message})
    messages.info(request, message)
    return redirect("transfer_review", transfer_id=review.pk)


@require_POST
def cancel_library_transfer(request, transfer_id):
    """Stop a queued/running transfer and invalidate its worker lease."""
    profile = _profile(request)
    with transaction.atomic():
        transfer = get_object_or_404(
            LibraryTransfer.objects.select_for_update(),
            pk=transfer_id,
            profile=profile,
        )
        if transfer.status not in {
            LibraryTransfer.Status.QUEUED,
            LibraryTransfer.Status.RUNNING,
        }:
            messages.info(request, "Этот перенос уже нельзя отменить.")
            return redirect("transfer_review", transfer_id=transfer.pk)

        if transfer.status == LibraryTransfer.Status.RUNNING:
            in_progress = list(
                LibraryTransferOperation.objects.select_for_update().filter(
                    transfer=transfer,
                    status=LibraryTransferOperation.Status.IN_PROGRESS,
                )
            )
            for operation in in_progress:
                update_library_transfer_operation(
                    operation.pk,
                    status=LibraryTransferOperation.Status.UNCERTAIN,
                    error_message=(
                        "Пользователь отменил перенос во время внешней операции; "
                        "проверьте состояние в целевом сервисе."
                    ),
                )

        previous_status = transfer.status
        transfer.status = LibraryTransfer.Status.FAILED
        transfer.stage = "failed"
        transfer.stage_detail = "Перенос отменён пользователем"
        transfer.error = (
            "Перенос отменён пользователем. Если запрос уже обрабатывался внешним "
            "сервисом, проверьте целевой плейлист перед новой публикацией."
        )
        transfer.dispatch_token = uuid.uuid4()
        transfer.heartbeat_at = timezone.now()
        transfer.save(update_fields=[
            "status", "stage", "stage_detail", "error",
            "dispatch_token", "heartbeat_at",
        ])
        record_library_transfer_event(
            transfer=transfer,
            event_type=LibraryTransferEvent.Type.FAILED,
            from_status=previous_status,
            to_status=LibraryTransfer.Status.FAILED,
            stage="failed",
        )

    messages.warning(
        request,
        "Перенос отменён. Незавершённые внешние операции требуют сверки.",
    )
    return redirect("transfer_review", transfer_id=transfer.pk)
