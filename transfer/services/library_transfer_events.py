"""Persist non-sensitive lifecycle events for asynchronous library transfers."""

from django.db import transaction

from ..models import (
    LibraryTransferEvent,
    LibraryTransferOperation,
    LibraryTransferOperationEvent,
)


def record_library_transfer_event(
    *,
    transfer,
    event_type,
    from_status="",
    to_status="",
    stage="",
):
    """Record a state transition without copying provider payloads or credentials."""
    return LibraryTransferEvent.objects.create(
        transfer=transfer,
        event_type=event_type,
        from_status=from_status or "",
        to_status=to_status or "",
        stage=stage or "",
    )


def record_library_transfer_operation_event(
    *,
    operation,
    event_type,
    from_status="",
    to_status="",
    from_stage="",
    to_stage="",
):
    """Store lifecycle metadata without provider payloads or credentials."""
    return LibraryTransferOperationEvent.objects.create(
        operation=operation,
        event_type=event_type,
        from_status=from_status or "",
        to_status=to_status or "",
        from_stage=from_stage or "",
        to_stage=to_stage or "",
    )


@transaction.atomic
def update_library_transfer_operation(
    operation_id,
    *,
    status=None,
    result=None,
    error_message=None,
):
    """Atomically update an operation and append an immutable transition event."""
    operation = LibraryTransferOperation.objects.select_for_update().get(pk=operation_id)
    previous_status = operation.status
    previous_result = operation.result if isinstance(operation.result, dict) else {}
    previous_stage = str(previous_result.get("stage") or "")

    if status is not None:
        operation.status = status
    if result is not None:
        operation.result = result
    if error_message is not None:
        operation.error_message = error_message

    next_result = operation.result if isinstance(operation.result, dict) else {}
    next_stage = str(next_result.get("stage") or "")
    status_changed = previous_status != operation.status
    stage_changed = previous_stage != next_stage
    update_fields = ["updated_at"]
    if status_changed:
        update_fields.append("status")
    if result is not None:
        update_fields.append("result")
    if error_message is not None:
        update_fields.append("error_message")
    operation.save(update_fields=update_fields)

    if status_changed or stage_changed:
        record_library_transfer_operation_event(
            operation=operation,
            event_type=(
                LibraryTransferOperationEvent.Type.STATUS_CHANGED
                if status_changed
                else LibraryTransferOperationEvent.Type.STAGE_CHANGED
            ),
            from_status=previous_status if status_changed else operation.status,
            to_status=operation.status,
            from_stage=previous_stage,
            to_stage=next_stage,
        )
    return operation
