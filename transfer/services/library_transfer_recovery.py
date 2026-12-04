"""Safe recovery for stale library-transfer workers."""

from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from ..models import (
    LibraryPlaylist,
    LibraryTransfer,
    LibraryTransferEvent,
    LibraryTransferOperation,
)
from .library_transfer_events import record_library_transfer_event



def _has_reusable_initial_publish_result(transfer, operation):
    """Validate the provider-specific payload before resuming local persistence."""
    if (
        operation is None
        or operation.status != LibraryTransferOperation.Status.SUCCEEDED
        or not isinstance(operation.result, dict)
    ):
        return False

    provider_result = operation.result.get("provider_result")
    if transfer.target_provider == LibraryPlaylist.Provider.SPOTIFY:
        return isinstance(provider_result, str) and bool(provider_result.strip())
    if transfer.target_provider == LibraryPlaylist.Provider.SOUNDCLOUD:
        return (
            isinstance(provider_result, dict)
            and bool(str(provider_result.get("id") or "").strip())
        )
    if transfer.target_provider == LibraryPlaylist.Provider.YANDEX_MUSIC:
        return (
            isinstance(provider_result, (list, tuple))
            and len(provider_result) == 2
            and bool(str(provider_result[0] or "").strip())
        )
    return False


def recover_stale_library_transfers(
    *, stale_after_seconds=300, batch_size=100, dry_run=False
):
    """Requeue only stale workers that cannot be repeating an external mutation.

    A confirmed initial publish is reusable by the workflow: it resumes local
    persistence from the operation journal. An in-progress or uncertain provider
    mutation is deliberately left untouched for operator reconciliation.
    """
    if stale_after_seconds < 1 or batch_size < 1:
        raise ValueError("stale_after_seconds and batch_size must be greater than zero")

    now = timezone.now()
    stale_before = now - timedelta(seconds=stale_after_seconds)
    candidates = LibraryTransfer.objects.filter(
        status=LibraryTransfer.Status.RUNNING,
    ).filter(
        # Legacy workers may not have written a heartbeat yet.
        # The creation timestamp is the only safe fallback for those rows.
        Q(heartbeat_at__lt=stale_before)
        | Q(heartbeat_at__isnull=True, created_at__lt=stale_before)
    ).order_by("heartbeat_at", "created_at", "pk")
    transfer_ids = list(candidates.values_list("pk", flat=True)[:batch_size])

    result = {"checked": len(transfer_ids), "requeued": 0, "blocked": 0, "skipped": 0}
    if dry_run:
        for transfer_id in transfer_ids:
            transfer = LibraryTransfer.objects.get(pk=transfer_id)
            operation = LibraryTransferOperation.objects.filter(
                transfer=transfer,
                operation_key="initial-publish",
                operation_type=LibraryTransferOperation.Type.INITIAL_PUBLISH,
            ).first()
            unsafe = LibraryTransferOperation.objects.filter(
                transfer=transfer,
                status__in=(
                    LibraryTransferOperation.Status.IN_PROGRESS,
                    LibraryTransferOperation.Status.UNCERTAIN,
                ),
            ).exists()
            reusable = _has_reusable_initial_publish_result(transfer, operation)
            if unsafe or (operation and not reusable):
                result["blocked"] += 1
            else:
                result["requeued"] += 1
        return result

    for transfer_id in transfer_ids:
        with transaction.atomic():
            transfer = LibraryTransfer.objects.select_for_update().filter(
                pk=transfer_id
            ).first()
            if transfer is None or transfer.status != LibraryTransfer.Status.RUNNING:
                result["skipped"] += 1
                continue

            activity_at = transfer.heartbeat_at or transfer.created_at
            if activity_at >= stale_before:
                result["skipped"] += 1
                continue

            operations = list(
                LibraryTransferOperation.objects.select_for_update()
                .filter(transfer=transfer)
                .order_by("pk")
            )
            initial_publish = next(
                (
                    operation
                    for operation in operations
                    if operation.operation_key == "initial-publish"
                    and operation.operation_type
                    == LibraryTransferOperation.Type.INITIAL_PUBLISH
                ),
                None,
            )
            unsafe_operation = any(
                operation.status
                in {
                    LibraryTransferOperation.Status.IN_PROGRESS,
                    LibraryTransferOperation.Status.UNCERTAIN,
                }
                for operation in operations
            )
            reusable_publish = _has_reusable_initial_publish_result(
                transfer, initial_publish
            )
            if unsafe_operation or (initial_publish and not reusable_publish):
                result["blocked"] += 1
                continue

            previous_status = transfer.status
            transfer.status = LibraryTransfer.Status.QUEUED
            transfer.stage = "queued"
            transfer.stage_detail = (
                "Зависший worker остановлен; безопасный повтор поставлен в очередь"
            )
            transfer.progress = 0
            transfer.error = ""
            transfer.heartbeat_at = None
            transfer.dispatch_attempted_at = None
            # Fence any worker that was still running when recovery acquired the lock.
            transfer.dispatch_token = None
            transfer.completed_at = None
            transfer.save(update_fields=[
                "status",
                "stage",
                "stage_detail",
                "progress",
                "error",
                "heartbeat_at",
                "dispatch_attempted_at",
                "dispatch_token",
                "completed_at",
            ])
            record_library_transfer_event(
                transfer=transfer,
                event_type=LibraryTransferEvent.Type.QUEUED,
                from_status=previous_status,
                to_status=LibraryTransfer.Status.QUEUED,
                stage="queued",
            )
            result["requeued"] += 1

    return result
