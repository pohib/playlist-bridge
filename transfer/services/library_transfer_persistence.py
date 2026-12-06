"""Transactional persistence for incremental library-transfer progress and results."""

from django.db import transaction
from django.utils import timezone

from ..models import LibraryTransfer, LibraryTransferEvent, LibraryTransferItem
from .common import TransferError
from .library_transfer_events import record_library_transfer_event


@transaction.atomic
def initialize_library_transfer_items(*, review, tracks, dispatch_token=None):
    """Create/reset per-track rows before a worker begins matching."""
    locked = LibraryTransfer.objects.select_for_update().get(pk=review.pk)
    if locked.status != LibraryTransfer.Status.RUNNING or (
        dispatch_token is not None and str(locked.dispatch_token) != str(dispatch_token)
    ):
        raise TransferError("Попытка переноса устарела; подготовка списка остановлена.")
    now = timezone.now()
    existing = {
        item.source_track_id: item
        for item in LibraryTransferItem.objects.select_for_update().filter(transfer=locked)
    }
    create_items, update_items = [], []
    for position, track in enumerate(tracks):
        item = existing.pop(track.pk, None)
        if item is None:
            create_items.append(LibraryTransferItem(
                transfer=locked, source_track=track, position=position,
                status=LibraryTransferItem.Status.MATCHING,
            ))
        else:
            item.position = position
            item.status = LibraryTransferItem.Status.MATCHING
            item.candidates = []
            item.target_external_id = ""
            item.target_url = ""
            item.updated_at = now
            update_items.append(item)
    if create_items:
        LibraryTransferItem.objects.bulk_create(create_items, batch_size=500)
    if update_items:
        LibraryTransferItem.objects.bulk_update(
            update_items,
            ["position", "status", "candidates", "target_external_id", "target_url", "updated_at"],
            batch_size=500,
        )
    if existing:
        LibraryTransferItem.objects.filter(pk__in=[item.pk for item in existing.values()]).delete()
    if locked.total != len(tracks):
        locked.total = len(tracks)
        locked.save(update_fields=["total"])
    return locked


@transaction.atomic
def record_library_transfer_match_result(*, review, track, outcome, dispatch_token=None):
    """Persist one provider search result while the worker lease is valid."""
    locked = LibraryTransfer.objects.select_for_update().filter(pk=review.pk).first()
    if locked is None or locked.status != LibraryTransfer.Status.RUNNING:
        raise TransferError("Попытка переноса больше не активна; результат поиска отброшен.")
    if dispatch_token is not None and str(locked.dispatch_token) != str(dispatch_token):
        raise TransferError("Попытка переноса устарела; результат поиска отброшен.")
    item, _created = LibraryTransferItem.objects.select_for_update().get_or_create(
        transfer=locked,
        source_track=track,
        defaults={
            "position": track.position,
            "status": LibraryTransferItem.Status.MATCHING,
        },
    )
    item.status = (
        LibraryTransferItem.Status.FOUND
        if outcome.get("matched") else LibraryTransferItem.Status.PENDING
    )
    item.candidates = outcome.get("candidates") or []
    item.updated_at = timezone.now()
    item.save(update_fields=["status", "candidates", "updated_at"])


@transaction.atomic
def persist_library_transfer(
    *, playlist, target_provider, tracks, matched, unmatched, target_id, target_url,
    review=None, dispatch_token=None,
):
    """Finalize item states only after the provider confirms playlist publication."""
    pending_by_id = {track.pk: candidates for track, candidates in unmatched}
    values = {
        "provider_playlist_id": str(target_id),
        "target_url": target_url,
        "status": LibraryTransfer.Status.REVIEW if unmatched else LibraryTransfer.Status.COMPLETED,
        "stage": "review" if unmatched else "completed",
        "stage_detail": "Ожидает ручного сопоставления" if unmatched else "Все треки перенесены",
        "progress": 100,
        "error": "",
        "heartbeat_at": timezone.now(),
        "total": len(tracks),
        "matched": len(matched),
        "completed_at": timezone.now() if not unmatched else None,
    }
    previous_status = review.status if review is not None else ""
    if review is not None and dispatch_token is not None:
        review = LibraryTransfer.objects.select_for_update().get(pk=review.pk)
        if review.status != LibraryTransfer.Status.RUNNING or str(review.dispatch_token) != str(dispatch_token):
            raise TransferError("Попытка переноса устарела; результат не сохранён.")
        previous_status = review.status
    if review is None:
        review = LibraryTransfer.objects.create(
            profile=playlist.profile, source_playlist=playlist,
            target_provider=target_provider, **values,
        )
    else:
        for field, value in values.items():
            setattr(review, field, value)
        review.save(update_fields=list(values))
    if previous_status != review.status:
        event_type = (
            LibraryTransferEvent.Type.REVIEW_REQUIRED
            if review.status == LibraryTransfer.Status.REVIEW
            else LibraryTransferEvent.Type.COMPLETED
        )
        record_library_transfer_event(
            transfer=review, event_type=event_type, from_status=previous_status,
            to_status=review.status, stage=review.stage,
        )

    existing = {
        item.source_track_id: item
        for item in LibraryTransferItem.objects.select_for_update().filter(transfer=review)
    }
    now = timezone.now()
    create_items, update_items = [], []
    for position, track in enumerate(tracks):
        match = matched.get(track.pk, {})
        is_matched = track.pk in matched
        item = existing.pop(track.pk, None)
        if item is None:
            item = LibraryTransferItem(transfer=review, source_track=track)
            create_items.append(item)
        else:
            update_items.append(item)
        item.position = position
        item.status = LibraryTransferItem.Status.MATCHED if is_matched else LibraryTransferItem.Status.PENDING
        item.candidates = pending_by_id.get(track.pk, [])
        item.target_external_id = match.get("id", "") if is_matched else ""
        item.target_url = match.get("url", "") if is_matched else ""
        item.updated_at = now
    if create_items:
        LibraryTransferItem.objects.bulk_create(create_items, batch_size=500)
    if update_items:
        LibraryTransferItem.objects.bulk_update(
            update_items,
            ["position", "status", "candidates", "target_external_id", "target_url", "updated_at"],
            batch_size=500,
        )
    if existing:
        LibraryTransferItem.objects.filter(pk__in=[item.pk for item in existing.values()]).delete()
    return review
