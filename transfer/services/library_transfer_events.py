"""Persist non-sensitive lifecycle events for asynchronous library transfers."""

from ..models import LibraryTransferEvent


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
