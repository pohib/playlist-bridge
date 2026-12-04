"""Durable dispatch for library transfers persisted in PostgreSQL."""

import logging
import uuid
from datetime import timedelta

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from ..models import LibraryTransfer, LibraryTransferEvent
from ..tasks import run_library_transfer
from .library_transfer_events import record_library_transfer_event

logger = logging.getLogger(__name__)


def dispatch_library_transfer(transfer_id, *, retry_after_seconds=120):
    """Acquire a database lease before publishing; duplicate deliveries are claim-safe."""
    if retry_after_seconds < 1:
        raise ValueError("retry_after_seconds must be greater than zero")
    now = timezone.now()
    retry_before = now - timedelta(seconds=retry_after_seconds)
    dispatch_token = uuid.uuid4()
    claimed = LibraryTransfer.objects.filter(
        pk=transfer_id,
        status=LibraryTransfer.Status.QUEUED,
    ).filter(
        Q(dispatch_attempted_at__isnull=True)
        | Q(dispatch_attempted_at__lte=retry_before)
    ).update(
        dispatch_attempted_at=now,
        dispatch_attempts=F("dispatch_attempts") + 1,
        dispatch_token=dispatch_token,
    )
    if claimed != 1:
        return False
    try:
        run_library_transfer.delay(str(transfer_id), str(dispatch_token))
    except Exception:
        logger.exception("Could not dispatch library transfer id=%s", transfer_id)
        # A delayed dispatch attempt must not overwrite a newer lease's state.
        with transaction.atomic():
            transfer = LibraryTransfer.objects.select_for_update().filter(
                pk=transfer_id,
                status=LibraryTransfer.Status.QUEUED,
                dispatch_token=dispatch_token,
            ).first()
            if transfer is not None:
                transfer.stage_detail = (
                    "Не удалось подтвердить отправку worker; автоматический повтор запланирован"
                )
                transfer.save(update_fields=["stage_detail"])
                record_library_transfer_event(
                    transfer=transfer,
                    event_type=LibraryTransferEvent.Type.DISPATCH_FAILED,
                    from_status=LibraryTransfer.Status.QUEUED,
                    to_status=LibraryTransfer.Status.QUEUED,
                    stage="dispatch_failed",
                )
        return False

    # The broker call may overlap a later lease rotation. Only the current
    # dispatch attempt is allowed to update the visible queue detail.
    with transaction.atomic():
        transfer = LibraryTransfer.objects.select_for_update().filter(
            pk=transfer_id,
            status=LibraryTransfer.Status.QUEUED,
            dispatch_token=dispatch_token,
        ).first()
        if transfer is not None:
            transfer.stage_detail = "Задача отправлена; ожидает подтверждения worker"
            transfer.save(update_fields=["stage_detail"])
    return True


def dispatch_pending_library_transfers(
    *, retry_after_seconds=120, batch_size=100, dry_run=False
):
    """Republish queued library transfers whose last dispatch lease expired."""
    if retry_after_seconds < 1 or batch_size < 1:
        raise ValueError("retry_after_seconds and batch_size must be greater than zero")
    retry_before = timezone.now() - timedelta(seconds=retry_after_seconds)
    eligible = LibraryTransfer.objects.filter(
        status=LibraryTransfer.Status.QUEUED,
    ).filter(
        Q(dispatch_attempted_at__isnull=True)
        | Q(dispatch_attempted_at__lte=retry_before)
    ).order_by("created_at", "pk")
    transfer_ids = list(eligible.values_list("pk", flat=True)[:batch_size])
    if dry_run:
        return {"eligible": len(transfer_ids), "dispatched": 0, "failed": 0}
    dispatched = failed = 0
    for transfer_id in transfer_ids:
        if dispatch_library_transfer(transfer_id, retry_after_seconds=retry_after_seconds):
            dispatched += 1
        else:
            failed += 1
    return {"eligible": len(transfer_ids), "dispatched": dispatched, "failed": failed}
