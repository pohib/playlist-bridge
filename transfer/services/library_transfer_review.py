"""Application services for the manual library-transfer review workflow."""

import logging

from django.db import transaction
from django.utils import timezone

from ..models import (
    LibraryTransfer,
    LibraryTransferEvent,
    LibraryTransferItem,
    LibraryTransferOperation,
    LibraryTransferOperationEvent,
)
from .common import TransferError
from .library_transfer_events import (
    record_library_transfer_event,
    record_library_transfer_operation_event,
    update_library_transfer_operation,
)
from .library_transfer_review_provider import apply_review_candidate_to_provider

logger = logging.getLogger(__name__)


def _locked_review_and_item(*, profile, transfer_id, item_id, pending_only=True):
    try:
        review = LibraryTransfer.objects.select_for_update().get(
            pk=transfer_id,
            profile=profile,
        )
    except LibraryTransfer.DoesNotExist as exc:
        raise TransferError("Перенос не найден.") from exc

    if pending_only and review.status != LibraryTransfer.Status.REVIEW:
        raise TransferError("Ручная проверка станет доступна после завершения автоматического поиска.")

    items = LibraryTransferItem.objects.select_for_update().select_related("source_track")
    try:
        item = items.get(
            pk=item_id,
            transfer=review,
            **({"status": LibraryTransferItem.Status.PENDING} if pending_only else {}),
        )
    except LibraryTransferItem.DoesNotExist as exc:
        raise TransferError("Композиция уже обработана или не найдена.") from exc

    return review, item


def _ensure_item_is_next(review, item):
    if review.items.filter(
        status=LibraryTransferItem.Status.PENDING,
        position__lt=item.position,
    ).exists():
        raise TransferError("Сначала разберитесь с предыдущими треками.")


def _persist_selected_match(*, profile, transfer_id, item_id, candidate, candidate_id):
    with transaction.atomic():
        review, item = _locked_review_and_item(
            profile=profile,
            transfer_id=transfer_id,
            item_id=item_id,
            pending_only=False,
        )
        if item.status == LibraryTransferItem.Status.MATCHED:
            if item.target_external_id == candidate_id:
                return review, item
            raise TransferError("Композиция уже сопоставлена с другим вариантом.")
        if item.status != LibraryTransferItem.Status.PENDING:
            raise TransferError("Композиция уже обработана или не найдена.")
        _ensure_item_is_next(review, item)

        previous_status = review.status
        item.status = LibraryTransferItem.Status.MATCHED
        item.target_external_id = candidate_id
        item.target_url = candidate.get("url", "")
        item.save(update_fields=["status", "target_external_id", "target_url", "updated_at"])

        review.matched += 1
        if not review.items.filter(status=LibraryTransferItem.Status.PENDING).exclude(
            pk=item.pk,
        ).exists():
            review.status = LibraryTransfer.Status.COMPLETED
            review.stage = "completed"
            review.stage_detail = "Все треки обработаны"
            review.progress = 100
            review.completed_at = timezone.now()
        review.save(update_fields=[
            "matched", "status", "stage", "stage_detail", "progress", "completed_at",
        ])
        record_library_transfer_event(
            transfer=review,
            event_type=LibraryTransferEvent.Type.TRACK_MATCHED,
            from_status=previous_status,
            to_status=review.status,
            stage=review.stage,
        )
        if previous_status != review.status and review.status == LibraryTransfer.Status.COMPLETED:
            record_library_transfer_event(
                transfer=review,
                event_type=LibraryTransferEvent.Type.COMPLETED,
                from_status=previous_status,
                to_status=review.status,
                stage="completed",
            )
        return review, item


def select_transfer_candidate(
    *,
    profile,
    transfer_id,
    item_id,
    candidate_id,
    spotify_access,
    soundcloud_access,
    yandex_music_access=None,
    safe_candidate_url,
):
    """Apply a candidate through a durable two-phase external-operation journal.

    The operation intent is committed before the provider call. If the process
    dies after a remote mutation, a repeated request sees the journal entry and
    refuses to replay it. A confirmed result can be reused to finish local
    persistence without issuing another provider request.
    """
    operation_key = f"manual-match:{item_id}"
    with transaction.atomic():
        review, item = _locked_review_and_item(
            profile=profile,
            transfer_id=transfer_id,
            item_id=item_id,
        )
        _ensure_item_is_next(review, item)
        candidate = next(
            (entry for entry in item.candidates if entry.get("id") == candidate_id),
            None,
        )
        if not candidate:
            raise TransferError(
                "Выбранный вариант отсутствует в результатах поиска. Выполните поиск повторно."
            )
        if (
            review.target_provider == "spotify"
            and not candidate.get("uri")
        ):
            raise TransferError("Spotify не вернул URI выбранной композиции.")
        if review.target_provider == "yandex_music" and (
            not candidate_id.isdigit()
            or not str(candidate.get("album_id") or "").isdigit()
        ):
            raise TransferError("Яндекс Музыка не вернула корректный ID композиции и альбома.")

        operation = LibraryTransferOperation.objects.filter(
            transfer=review,
            operation_key=operation_key,
        ).first()
        if operation:
            if operation.status != LibraryTransferOperation.Status.SUCCEEDED:
                raise TransferError(
                    "Внешняя операция уже запускалась и требует сверки. "
                    "Повторная отправка заблокирована во избежание дубля."
                )
            if operation.result.get("candidate_id") != candidate_id:
                raise TransferError("Для этой композиции уже подтверждён другой вариант.")
            operation_result = operation.result
            execute_provider = False
        else:
            operation = LibraryTransferOperation.objects.create(
                transfer=review,
                item=item,
                operation_key=operation_key,
                operation_type=LibraryTransferOperation.Type.MANUAL_MATCH,
                status=LibraryTransferOperation.Status.IN_PROGRESS,
                result={
                    "candidate_id": candidate_id,
                    "stage": "intent_recorded",
                },
            )
            record_library_transfer_operation_event(
                operation=operation,
                event_type=LibraryTransferOperationEvent.Type.CREATED,
                to_status=operation.status,
                to_stage="intent_recorded",
            )
            operation_result = {}
            execute_provider = True

    if execute_provider:
        try:
            playlist_id, target_url = apply_review_candidate_to_provider(
                review=review,
                item=item,
                candidate=candidate,
                candidate_id=candidate_id,
                spotify_access=spotify_access,
                soundcloud_access=soundcloud_access,
                yandex_music_access=yandex_music_access,
                safe_candidate_url=safe_candidate_url,
                operation=operation,
            )
        except Exception as exc:
            update_library_transfer_operation(
                operation.pk,
                status=LibraryTransferOperation.Status.UNCERTAIN,
                error_message="Провайдер мог применить изменение; требуется сверка.",
            )
            logger.warning(
                "Manual provider operation became uncertain transfer_id=%s item_id=%s",
                transfer_id,
                item_id,
                exc_info=True,
            )
            if isinstance(exc, TransferError):
                raise
            raise TransferError(
                "Не удалось подтвердить результат у внешнего сервиса. "
                "Повторная отправка заблокирована до сверки."
            ) from exc

        operation.refresh_from_db()
        operation_result = {
            **operation.result,
            "candidate_id": candidate_id,
            "playlist_id": str(playlist_id),
            "target_url": target_url,
            "stage": "provider_confirmed",
        }
        update_library_transfer_operation(
            operation.pk,
            status=LibraryTransferOperation.Status.SUCCEEDED,
            result=operation_result,
            error_message="",
        )

    with transaction.atomic():
        review = LibraryTransfer.objects.select_for_update().get(
            pk=transfer_id,
            profile=profile,
        )
        review.provider_playlist_id = operation_result["playlist_id"]
        review.target_url = operation_result["target_url"]
        review.save(update_fields=["provider_playlist_id", "target_url"])

    review, item = _persist_selected_match(
        profile=profile,
        transfer_id=transfer_id,
        item_id=item_id,
        candidate=candidate,
        candidate_id=candidate_id,
    )
    logger.info(
        "Manual track match persisted transfer_id=%s item_id=%s",
        review.pk,
        item.pk,
    )
    return review, item, candidate


@transaction.atomic
def skip_transfer_item(*, profile, transfer_id, item_id):
    """Skip the next pending item and complete the review when nothing remains."""
    review, item = _locked_review_and_item(
        profile=profile,
        transfer_id=transfer_id,
        item_id=item_id,
    )
    _ensure_item_is_next(review, item)

    previous_status = review.status
    item.status = LibraryTransferItem.Status.SKIPPED
    item.save(update_fields=["status", "updated_at"])
    review.skipped += 1
    if not review.items.filter(
        status=LibraryTransferItem.Status.PENDING,
    ).exclude(pk=item.pk).exists():
        review.status = LibraryTransfer.Status.COMPLETED
        review.stage = "completed"
        review.stage_detail = "Все треки обработаны"
        review.progress = 100
        review.completed_at = timezone.now()
    review.save(update_fields=[
        "skipped", "status", "stage", "stage_detail", "progress", "completed_at",
    ])
    record_library_transfer_event(
        transfer=review,
        event_type=LibraryTransferEvent.Type.TRACK_SKIPPED,
        from_status=previous_status,
        to_status=review.status,
        stage=review.stage,
    )
    if previous_status != review.status and review.status == LibraryTransfer.Status.COMPLETED:
        record_library_transfer_event(
            transfer=review,
            event_type=LibraryTransferEvent.Type.COMPLETED,
            from_status=previous_status,
            to_status=review.status,
            stage="completed",
        )

    logger.info("Manual track skipped transfer_id=%s item_id=%s", review.pk, item.pk)
    return review, item


@transaction.atomic
def skip_all_pending_transfer_items(*, profile, transfer_id):
    """Skip every pending item in a review in one locked transaction."""
    try:
        review = LibraryTransfer.objects.select_for_update().get(
            pk=transfer_id,
            profile=profile,
        )
    except LibraryTransfer.DoesNotExist as exc:
        raise TransferError("Перенос не найден.") from exc

    if review.status != LibraryTransfer.Status.REVIEW:
        raise TransferError(
            "Все композиции можно пропустить только после завершения автоматического поиска."
        )

    items = list(
        LibraryTransferItem.objects.select_for_update()
        .filter(transfer=review, status=LibraryTransferItem.Status.PENDING)
        .select_related("source_track")
        .order_by("position")
    )
    if not items:
        raise TransferError("Нет композиций, ожидающих ручного сопоставления.")

    previous_status = review.status
    now = timezone.now()
    for item in items:
        item.status = LibraryTransferItem.Status.SKIPPED
        item.updated_at = now
    LibraryTransferItem.objects.bulk_update(items, ["status", "updated_at"])

    review.skipped += len(items)
    review.status = LibraryTransfer.Status.COMPLETED
    review.stage = "completed"
    review.stage_detail = "Все оставшиеся композиции пропущены"
    review.progress = 100
    review.completed_at = now
    review.save(update_fields=[
        "skipped", "status", "stage", "stage_detail", "progress", "completed_at",
    ])
    for item in items:
        record_library_transfer_event(
            transfer=review,
            event_type=LibraryTransferEvent.Type.TRACK_SKIPPED,
            from_status=previous_status,
            to_status=review.status,
            stage=review.stage,
        )
    record_library_transfer_event(
        transfer=review,
        event_type=LibraryTransferEvent.Type.COMPLETED,
        from_status=previous_status,
        to_status=review.status,
        stage="completed",
    )
    logger.info("All pending transfer items skipped transfer_id=%s count=%s", review.pk, len(items))
    return review, items
