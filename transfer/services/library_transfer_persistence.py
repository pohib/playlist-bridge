"""Transactional persistence for completed library-transfer matching runs."""

from django.db import transaction
from django.utils import timezone

from ..models import LibraryTransfer, LibraryTransferEvent, LibraryTransferItem
from .common import TransferError
from .library_transfer_events import record_library_transfer_event


@transaction.atomic
def persist_library_transfer(
    *,
    playlist,
    target_provider,
    tracks,
    matched,
    unmatched,
    target_id,
    target_url,
    review=None,
    dispatch_token=None,
):
    """Persist transfer history and review items without mirroring the target playlist."""
    pending_by_id = {track.pk: candidates for track, candidates in unmatched}
    values = {
        "provider_playlist_id": str(target_id),
        "target_url": target_url,
        "status": (
            LibraryTransfer.Status.REVIEW
            if unmatched else LibraryTransfer.Status.COMPLETED
        ),
        "stage": "review" if unmatched else "completed",
        "stage_detail": (
            "Ожидает ручного сопоставления" if unmatched else "Все треки перенесены"
        ),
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
        if (
            review.status != LibraryTransfer.Status.RUNNING
            or str(review.dispatch_token) != str(dispatch_token)
        ):
            raise TransferError("Попытка переноса устарела; результат не сохранён.")
        previous_status = review.status
    if review is None:
        review = LibraryTransfer.objects.create(
            profile=playlist.profile,
            source_playlist=playlist,
            target_provider=target_provider,
            **values,
        )
    else:
        for field, value in values.items():
            setattr(review, field, value)
        review.save(update_fields=[*values.keys()])
    if previous_status != review.status:
        event_type = (
            LibraryTransferEvent.Type.REVIEW_REQUIRED
            if review.status == LibraryTransfer.Status.REVIEW
            else LibraryTransferEvent.Type.COMPLETED
        )
        record_library_transfer_event(
            transfer=review,
            event_type=event_type,
            from_status=previous_status,
            to_status=review.status,
            stage=review.stage,
        )
    LibraryTransferItem.objects.bulk_create([
        LibraryTransferItem(
            transfer=review,
            source_track=track,
            position=index,
            status=(
                LibraryTransferItem.Status.MATCHED
                if track.pk in matched
                else LibraryTransferItem.Status.PENDING
            ),
            candidates=pending_by_id.get(track.pk, []),
            target_external_id=matched.get(track.pk, {}).get("id", ""),
            target_url=matched.get(track.pk, {}).get("url", ""),
        )
        for index, track in enumerate(tracks)
    ])
    return review
