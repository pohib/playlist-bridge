# ruff: noqa: I001
import logging

from celery import shared_task
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .services import SpotifyClient, TransferError, execute_transfer
from .services.credential_service import get_access_token
from .services.library_transfer_events import record_library_transfer_event
from .services.integration_event_recorder import (
    record_transfer_failure,
    sanitize_integration_message,
)
from .models import LibraryTransfer, LibraryTransferEvent, TransferJob

logger = logging.getLogger(__name__)


@shared_task(bind=True, max_retries=0)
def run_library_transfer(self, transfer_id, dispatch_token=None):
    """Run a library-to-provider transfer outside the request/response cycle."""
    from .library_support import _safe_candidate_url
    from .services.library_transfer_workflow import create_library_transfer_workflow

    try:
        transfer = LibraryTransfer.objects.select_related(
            "source_playlist", "profile"
        ).get(pk=transfer_id)
    except LibraryTransfer.DoesNotExist:
        logger.warning("Library transfer %s does not exist", transfer_id)
        return

    if not dispatch_token:
        logger.warning("Library transfer %s received without a dispatch token", transfer_id)
        return

    started_at = timezone.now()
    with transaction.atomic():
        claimed = LibraryTransfer.objects.filter(
            pk=transfer_id,
            status=LibraryTransfer.Status.QUEUED,
            dispatch_token=dispatch_token,
        ).update(
            status=LibraryTransfer.Status.RUNNING,
            stage="preparing",
            stage_detail="Подключаем целевой сервис",
            progress=3,
            heartbeat_at=started_at,
            error="",
        )
        if claimed != 1:
            return

        transfer.status = LibraryTransfer.Status.RUNNING
        transfer.stage = "preparing"
        record_library_transfer_event(
            transfer=transfer,
            event_type=LibraryTransferEvent.Type.STARTED,
            from_status=LibraryTransfer.Status.QUEUED,
            to_status=LibraryTransfer.Status.RUNNING,
            stage="preparing",
        )
    last_recorded_stage = "preparing"

    def update_progress(stage, progress, detail=""):
        nonlocal last_recorded_stage
        with transaction.atomic():
            updated = LibraryTransfer.objects.filter(
                pk=transfer.pk,
                status=LibraryTransfer.Status.RUNNING,
                dispatch_token=dispatch_token,
            ).update(
                stage=stage,
                stage_detail=str(detail or "")[:180],
                progress=max(0, min(99, int(progress))),
                heartbeat_at=timezone.now(),
            )
            if updated != 1:
                raise TransferError("Попытка переноса больше не активна; обновление остановлено.")
            if stage != last_recorded_stage:
                record_library_transfer_event(
                    transfer=transfer,
                    event_type=LibraryTransferEvent.Type.STAGE_CHANGED,
                    from_status=LibraryTransfer.Status.RUNNING,
                    to_status=LibraryTransfer.Status.RUNNING,
                    stage=stage,
                )
                last_recorded_stage = stage
        if detail:
            logger.info(
                "Library transfer progress transfer_id=%s stage=%s progress=%s detail=%s",
                transfer.pk,
                stage,
                progress,
                detail[:160],
            )

    try:
        from .services.library_transfer_persistence import initialize_library_transfer_items

        source_tracks = list(transfer.source_playlist.tracks.all())
        initialize_library_transfer_items(
            review=transfer,
            tracks=source_tracks,
            dispatch_token=dispatch_token,
        )
        update_progress("preparing", 5, "Подключаем целевой сервис")
        create_library_transfer_workflow(
            playlist=transfer.source_playlist,
            target_provider=transfer.target_provider,
            fingerprint=transfer.profile.session_fingerprint,
            safe_candidate_url=_safe_candidate_url,
            review=transfer,
            progress_callback=update_progress,
            dispatch_token=dispatch_token,
        )
        transfer.refresh_from_db()
        if str(transfer.dispatch_token) != str(dispatch_token):
            return
        if transfer.status in {
            LibraryTransfer.Status.REVIEW,
            LibraryTransfer.Status.COMPLETED,
        }:
            expected_event = (
                LibraryTransferEvent.Type.REVIEW_REQUIRED
                if transfer.status == LibraryTransfer.Status.REVIEW
                else LibraryTransferEvent.Type.COMPLETED
            )
            if not transfer.events.filter(event_type=expected_event).exists():
                record_library_transfer_event(
                    transfer=transfer,
                    event_type=expected_event,
                    from_status=LibraryTransfer.Status.RUNNING,
                    to_status=transfer.status,
                    stage=transfer.status,
                )
        if transfer.status == LibraryTransfer.Status.REVIEW:
            LibraryTransfer.objects.filter(
                pk=transfer.pk,
                status=LibraryTransfer.Status.REVIEW,
                dispatch_token=dispatch_token,
            ).update(
                progress=100,
                stage="review",
                heartbeat_at=timezone.now(),
            )
        elif transfer.status == LibraryTransfer.Status.COMPLETED:
            LibraryTransfer.objects.filter(
                pk=transfer.pk,
                status=LibraryTransfer.Status.COMPLETED,
                dispatch_token=dispatch_token,
            ).update(
                progress=100,
                stage="completed",
                heartbeat_at=timezone.now(),
            )
    except TransferError as exc:
        logger.warning("Library transfer %s failed: %s", transfer_id, exc)
        with transaction.atomic():
            updated = LibraryTransfer.objects.filter(
                pk=transfer.pk,
                status=LibraryTransfer.Status.RUNNING,
                dispatch_token=dispatch_token,
            ).update(
                status=LibraryTransfer.Status.FAILED,
                stage="failed",
                error=str(exc)[:500],
                heartbeat_at=timezone.now(),
            )
            if updated == 1:
                record_library_transfer_event(
                    transfer=transfer,
                    event_type=LibraryTransferEvent.Type.FAILED,
                    from_status=LibraryTransfer.Status.RUNNING,
                    to_status=LibraryTransfer.Status.FAILED,
                    stage="failed",
                )
    except Exception:
        logger.exception("Library transfer %s failed unexpectedly", transfer_id)
        with transaction.atomic():
            updated = LibraryTransfer.objects.filter(
                pk=transfer.pk,
                status=LibraryTransfer.Status.RUNNING,
                dispatch_token=dispatch_token,
            ).update(
                status=LibraryTransfer.Status.FAILED,
                stage="failed",
                error="Не удалось завершить перенос. Подробности сохранены в журнале сервера.",
                heartbeat_at=timezone.now(),
            )
            if updated == 1:
                record_library_transfer_event(
                    transfer=transfer,
                    event_type=LibraryTransferEvent.Type.FAILED,
                    from_status=LibraryTransfer.Status.RUNNING,
                    to_status=LibraryTransfer.Status.FAILED,
                    stage="failed",
                )


@shared_task(bind=True, max_retries=0)
def run_transfer(self, job_id):
    try:
        job = TransferJob.objects.get(pk=job_id)
    except TransferJob.DoesNotExist:
        logger.warning("Transfer job %s does not exist", job_id)
        return

    # Claim atomically: duplicate Celery deliveries must never run the same job twice.
    started_at = timezone.now()
    claimed = TransferJob.objects.filter(
        pk=job_id,
        status=TransferJob.Status.QUEUED,
    ).update(
        status=TransferJob.Status.RUNNING,
        started_at=started_at,
        heartbeat_at=started_at,
    )
    if claimed != 1:
        return

    try:
        spotify = SpotifyClient(
            settings.SPOTIFY_CLIENT_ID,
            settings.SPOTIFY_CLIENT_SECRET,
            settings.SPOTIFY_REDIRECT_URI,
        )

        def spotify_token():
            return get_access_token(job.session_fingerprint, "spotify", spotify)[0]

        def update_progress(values):
            update_values = dict(values)
            update_values["heartbeat_at"] = timezone.now()
            TransferJob.objects.filter(
                pk=job.pk,
                status=TransferJob.Status.RUNNING,
            ).update(**update_values)

        def save_checkpoint(values):
            TransferJob.objects.filter(
                pk=job.pk,
                status=TransferJob.Status.RUNNING,
            ).update(checkpoint=values, heartbeat_at=timezone.now())

        result = execute_transfer(
            vk_version=settings.VK_API_VERSION,
            spotify=spotify,
            spotify_token=spotify_token(),
            token_provider=spotify_token,
            source_url=job.source_url,
            target_playlist=job.target_playlist or None,
            progress_callback=update_progress,
            checkpoint=job.checkpoint,
            checkpoint_callback=save_checkpoint,
        )

        finished_at = timezone.now()
        updated = TransferJob.objects.filter(
            pk=job.pk,
            status=TransferJob.Status.RUNNING,
        ).update(
            status=TransferJob.Status.SUCCEEDED,
            progress=100,
            total=result["total"],
            matched=result["matched"],
            not_found=result["not_found"],
            ambiguous=result["ambiguous"],
            result=result,
            finished_at=finished_at,
            heartbeat_at=finished_at,
        )
        if updated != 1:
            logger.warning(
                "Transfer job %s changed state before completion; preserving its current state",
                job_id,
            )
    except TransferError as exc:
        record_transfer_failure(job=job, error=exc)
        finished_at = timezone.now()
        updated = TransferJob.objects.filter(
            pk=job.pk,
            status=TransferJob.Status.RUNNING,
        ).update(
            status=TransferJob.Status.FAILED,
            error=sanitize_integration_message(exc),
            finished_at=finished_at,
            heartbeat_at=finished_at,
        )
        if updated != 1:
            logger.warning(
                "Transfer job %s changed state before failure handling; preserving its current state",
                job_id,
            )
    except Exception as exc:
        logger.exception("Transfer job %s failed unexpectedly", job_id)
        record_transfer_failure(job=job, error=exc)
        finished_at = timezone.now()
        updated = TransferJob.objects.filter(
            pk=job.pk,
            status=TransferJob.Status.RUNNING,
        ).update(
            status=TransferJob.Status.FAILED,
            error="Перенос не выполнен. Подробности сохранены в серверном журнале.",
            finished_at=finished_at,
            heartbeat_at=finished_at,
        )
        if updated != 1:
            logger.warning(
                "Transfer job %s changed state before unexpected-failure handling; preserving its current state",
                job_id,
            )


@shared_task(ignore_result=True)
def dispatch_queued_transfers():
    """Recover PostgreSQL queued jobs whose Redis message was lost or unavailable."""
    from .services.library_transfer_dispatch import dispatch_pending_library_transfers
    from .services.library_transfer_recovery import recover_stale_library_transfers
    from .services.transfer_dispatch import (
        dispatch_pending_transfers,
        recover_stale_transfers,
    )

    recovery = recover_stale_transfers()
    library_recovery = recover_stale_library_transfers()
    dispatch = dispatch_pending_transfers()
    library_dispatch = dispatch_pending_library_transfers()
    result = {
        "recovery": recovery,
        "library_recovery": library_recovery,
        **dispatch,
        "library_dispatch": library_dispatch,
    }
    logger.info(
        "Queued transfer dispatch completed: stale_resumed=%s stale_failed=%s "
        "stale_dispatch_failed=%s eligible=%s dispatched=%s failed=%s "
        "library_requeued=%s library_blocked=%s "
        "library_eligible=%s library_dispatched=%s library_failed=%s",
        recovery["resumed"],
        recovery["failed"],
        recovery["dispatch_failed"],
        dispatch["eligible"],
        dispatch["dispatched"],
        dispatch["failed"],
        library_recovery["requeued"],
        library_recovery["blocked"],
        library_dispatch["eligible"],
        library_dispatch["dispatched"],
        library_dispatch["failed"],
    )
    return result


@shared_task(ignore_result=True)
def purge_old_security_events():
    """Delete expired raw-IP authentication telemetry according to retention policy."""
    from .services.security_event_retention import purge_security_events

    result = purge_security_events()
    logger.info(
        "Security event retention completed: matched=%s deleted=%s retention_days=%s",
        result["matched"],
        result["deleted"],
        result["days"],
    )
    return result
