"""Application workflow for creating cross-provider library transfers."""

import logging
import re

from django.db import transaction

from ..models import (
    LibraryPlaylist,
    LibraryTransfer,
    LibraryTransferOperation,
    LibraryTransferOperationEvent,
)
from .common import TransferError
from .library_transfer_events import (
    record_library_transfer_operation_event,
    update_library_transfer_operation,
)
from .library_transfer_matching import (
    match_soundcloud_tracks,
    match_spotify_tracks,
    match_yandex_music_tracks,
)
from .library_transfer_persistence import persist_library_transfer

logger = logging.getLogger(__name__)


def _ensure_operation_review(*, review, playlist, target_provider, tracks):
    if review is not None:
        return review
    return LibraryTransfer.objects.create(
        profile=playlist.profile,
        source_playlist=playlist,
        target_provider=target_provider,
        provider_playlist_id="",
        status=LibraryTransfer.Status.RUNNING,
        stage="publishing",
        stage_detail="Подготовка публикации у внешнего сервиса",
        total=len(tracks),
    )


def _matching_snapshot(tracks, matched, unmatched):
    """Capture the exact per-source-track decisions used for remote publication."""
    pending = {track.pk: candidates for track, candidates in unmatched}
    return {
        str(track.pk): {
            "matched": matched.get(track.pk),
            "candidates": pending.get(track.pk, []),
        }
        for track in tracks
    }


def _restore_matching_snapshot(*, operation, tracks):
    """Restore decisions from the confirmed operation, never from a fresh search."""
    operation_result = operation.result
    snapshot = (
        operation_result.get("matching_snapshot")
        if isinstance(operation_result, dict)
        else None
    )
    if not isinstance(snapshot, dict) or set(snapshot) != {str(track.pk) for track in tracks}:
        raise TransferError(
            "В журнале подтверждённой публикации нет полного снимка сопоставлений. "
            "Автоматическое восстановление остановлено для защиты истории переноса."
        )
    matched, unmatched = {}, []
    restored_ids = []
    provider = operation.transfer.target_provider
    for track in tracks:
        decision = snapshot[str(track.pk)]
        if not isinstance(decision, dict):
            raise TransferError("Снимок сопоставлений повреждён; восстановление остановлено.")
        result = decision.get("matched")
        candidates = decision.get("candidates")
        if candidates is None:
            candidates = []
        if not isinstance(candidates, list) or any(
            not isinstance(candidate, dict) for candidate in candidates
        ):
            raise TransferError("Список кандидатов в снимке повреждён; восстановление остановлено.")
        if result is not None:
            if not isinstance(result, dict):
                raise TransferError("Результат сопоставления в снимке повреждён; восстановление остановлено.")
            if candidates:
                raise TransferError("Снимок содержит одновременно совпадение и кандидатов; восстановление остановлено.")
            if provider == LibraryPlaylist.Provider.SPOTIFY:
                external_id = result.get("uri")
                valid_id = (
                    isinstance(result.get("id"), str)
                    and re.fullmatch(r"[A-Za-z0-9]{22}", result["id"])
                    and external_id == f"spotify:track:{result['id']}"
                )
            elif provider == LibraryPlaylist.Provider.SOUNDCLOUD:
                external_id = result.get("id")
                valid_id = isinstance(external_id, str) and re.fullmatch(r"[0-9]+", external_id)
            elif provider == LibraryPlaylist.Provider.YANDEX_MUSIC:
                external_id = result.get("id")
                valid_id = (
                    isinstance(external_id, str)
                    and external_id.isdigit()
                    and isinstance(result.get("album_id"), str)
                    and result["album_id"].isdigit()
                )
            else:
                valid_id = False
            if not valid_id:
                raise TransferError("Снимок содержит некорректный ID трека; восстановление остановлено.")
            restored_ids.append(external_id)
            matched[track.pk] = result
        else:
            unmatched.append((track, candidates))
    intended_ids = operation_result.get("intended_track_ids")
    if not isinstance(intended_ids, list) or intended_ids != restored_ids:
        raise TransferError(
            "Снимок сопоставлений не соответствует опубликованному набору треков. "
            "Автоматическое восстановление остановлено."
        )
    return matched, unmatched


def _run_journaled_publish(
    *, review, callback, intended_ids, matching_snapshot, dispatch_token=None
):
    """Persist intent before mutation and reuse confirmed results after local failures."""
    if review is None:
        return None, callback(None)

    operation_key = "initial-publish"
    with transaction.atomic():
        locked_review = LibraryTransfer.objects.select_for_update().get(pk=review.pk)
        if dispatch_token is not None and (
            locked_review.status != LibraryTransfer.Status.RUNNING
            or str(locked_review.dispatch_token) != str(dispatch_token)
        ):
            raise TransferError("Попытка переноса устарела; публикация не запущена.")
        operation = LibraryTransferOperation.objects.select_for_update().filter(
            transfer=review,
            operation_key=operation_key,
        ).first()
        if operation:
            if operation.status == LibraryTransferOperation.Status.SUCCEEDED:
                if not operation.result.get("matching_snapshot"):
                    raise TransferError(
                        "Подтверждённая публикация не содержит снимка сопоставлений. "
                        "Повторная публикация заблокирована; требуется сверка."
                    )
                return operation, operation.result["provider_result"]
            raise TransferError(
                "Публикация этого переноса уже запускалась. "
                "Результат требует сверки; повторная отправка заблокирована."
            )
        operation = LibraryTransferOperation.objects.create(
            transfer=review,
            operation_key=operation_key,
            operation_type=LibraryTransferOperation.Type.INITIAL_PUBLISH,
            status=LibraryTransferOperation.Status.IN_PROGRESS,
            result={
                "provider": review.target_provider,
                "intended_track_ids": [str(value) for value in intended_ids],
                "matching_snapshot": matching_snapshot,
                "stage": "intent_recorded",
            },
        )
        record_library_transfer_operation_event(
            operation=operation,
            event_type=LibraryTransferOperationEvent.Type.CREATED,
            to_status=operation.status,
            to_stage="intent_recorded",
        )

    try:
        result = callback(operation)
    except Exception:
        update_library_transfer_operation(
            operation.pk,
            status=LibraryTransferOperation.Status.UNCERTAIN,
            error_message="Провайдер мог применить изменение; требуется сверка.",
        )
        logger.warning(
            "Initial provider publish became uncertain transfer_id=%s",
            review.pk,
            exc_info=True,
        )
        raise

    operation.refresh_from_db()
    operation = update_library_transfer_operation(
        operation.pk,
        status=LibraryTransferOperation.Status.SUCCEEDED,
        result={
            **operation.result,
            "provider_result": result,
            "stage": "provider_confirmed",
        },
        error_message="",
    )
    return operation, result


def create_library_transfer(
    *,
    playlist,
    target_provider,
    tracks,
    client,
    token,
    safe_candidate_url,
    review=None,
    progress_callback=None,
    dispatch_token=None,
):
    """Match tracks, publish remotely, and persist the review state.

    Provider calls happen before local persistence because a database transaction
    cannot roll back remote API side effects. A durable operation intent is
    committed before publishing, so a process crash cannot silently replay a
    potentially completed remote mutation.
    """
    tracks = list(tracks)

    def report(stage, progress, detail=""):
        if progress_callback:
            progress_callback(stage, progress, detail)

    def matching_progress(done, total, track, outcome):
        if review is not None:
            from .library_transfer_persistence import record_library_transfer_match_result

            record_library_transfer_match_result(
                review=review, track=track, outcome=outcome,
                dispatch_token=dispatch_token,
            )
        progress = 10 + round(done * 65 / max(total, 1))
        report(
            "matching", progress,
            f"Проверено {done} из {total}: {track.artist} — {track.title}",
        )

    report("matching", 8, "Подготавливаем поиск совпадений")
    target_id = ""
    target_url = ""

    if target_provider == LibraryPlaylist.Provider.SPOTIFY:
        matched, unmatched = match_spotify_tracks(
            tracks,
            client=client,
            token=token,
            safe_candidate_url=safe_candidate_url,
            progress_callback=matching_progress,
        )
        report("publishing", 80, "Совпадения найдены, готовим целевой плейлист")
        target_ids = [
            matched[track.pk]["uri"]
            for track in tracks
            if track.pk in matched and matched[track.pk].get("uri")
        ]
        if target_ids:
            review = _ensure_operation_review(
                review=review,
                playlist=playlist,
                target_provider=target_provider,
                tracks=tracks,
            )

            def publish_spotify_playlist(operation_record):
                created_id = client.create_playlist(token, playlist.title)
                if operation_record is not None:
                    operation_record.refresh_from_db()
                    update_library_transfer_operation(
                        operation_record.pk,
                        result={
                            **operation_record.result,
                            "target_playlist_id": str(created_id),
                            "stage": "playlist_created",
                        },
                    )
                client.add_items(token, created_id, target_ids)
                return created_id

            snapshot = _matching_snapshot(tracks, matched, unmatched)
            _operation, target_id = _run_journaled_publish(
                review=review,
                callback=publish_spotify_playlist,
                intended_ids=target_ids,
                matching_snapshot=snapshot,
                dispatch_token=dispatch_token,
            )
            if _operation is not None and _operation.result.get("matching_snapshot"):
                matched, unmatched = _restore_matching_snapshot(operation=_operation, tracks=tracks)
        target_url = (
            f"https://open.spotify.com/playlist/{target_id}" if target_id else ""
        )
    elif target_provider == LibraryPlaylist.Provider.SOUNDCLOUD:
        matched, unmatched = match_soundcloud_tracks(
            tracks,
            client=client,
            token=token,
            safe_candidate_url=safe_candidate_url,
            progress_callback=matching_progress,
        )
        report("publishing", 80, "Совпадения найдены, готовим целевой плейлист")
        target_ids = [
            matched[track.pk]["id"]
            for track in tracks
            if track.pk in matched and matched[track.pk].get("id")
        ]
        if target_ids:
            review = _ensure_operation_review(
                review=review,
                playlist=playlist,
                target_provider=target_provider,
                tracks=tracks,
            )

            def publish_soundcloud_playlist(_operation):
                result = client.create_playlist(token, playlist.title, target_ids)
                return {
                    "id": str(result["id"]),
                    "permalink_url": safe_candidate_url(
                        result.get("permalink_url"),
                        "soundcloud",
                    ),
                }

            snapshot = _matching_snapshot(tracks, matched, unmatched)
            _operation, result = _run_journaled_publish(
                review=review,
                callback=publish_soundcloud_playlist,
                intended_ids=target_ids,
                matching_snapshot=snapshot,
                dispatch_token=dispatch_token,
            )
            if _operation is not None and _operation.result.get("matching_snapshot"):
                matched, unmatched = _restore_matching_snapshot(operation=_operation, tracks=tracks)
            target_id = str(result["id"])
            target_url = result["permalink_url"] or "https://soundcloud.com"
    elif target_provider == LibraryPlaylist.Provider.YANDEX_MUSIC:
        matched, unmatched = match_yandex_music_tracks(
            tracks,
            client=client,
            safe_candidate_url=safe_candidate_url,
            progress_callback=matching_progress,
        )
        report("publishing", 80, "Совпадения найдены, готовим целевой плейлист")
        target_ids = [matched[track.pk] for track in tracks if track.pk in matched]
        if target_ids:
            review = _ensure_operation_review(
                review=review,
                playlist=playlist,
                target_provider=target_provider,
                tracks=tracks,
            )

            def publish_yandex_playlist(operation_record):
                created = client.create_playlist(playlist.title)
                created_id = str(created["id"])
                if operation_record is not None:
                    operation_record.refresh_from_db()
                    update_library_transfer_operation(
                        operation_record.pk,
                        result={
                            **operation_record.result,
                            "target_playlist_id": created_id,
                            "target_url": created["url"],
                            "stage": "playlist_created",
                        },
                    )
                batch_tracks = [
                    {"id": candidate["id"], "album_id": candidate["album_id"]}
                    for candidate in target_ids
                ]
                if progress_callback:
                    client.add_tracks(
                        created_id,
                        batch_tracks,
                        progress_callback=lambda done, total: report(
                            "publishing",
                            82 + round(done * 17 / max(total, 1)),
                            f"Добавлено {done} из {total} найденных треков",
                        ),
                    )
                else:
                    client.add_tracks(created_id, batch_tracks)
                return created_id, created["url"]

            snapshot = _matching_snapshot(tracks, matched, unmatched)
            _operation, (target_id, target_url) = _run_journaled_publish(
                review=review,
                callback=publish_yandex_playlist,
                intended_ids=[
                    candidate["id"] for candidate in target_ids
                ],
                matching_snapshot=snapshot,
                dispatch_token=dispatch_token,
            )
            if _operation is not None and _operation.result.get("matching_snapshot"):
                matched, unmatched = _restore_matching_snapshot(operation=_operation, tracks=tracks)
    else:
        raise TransferError("Неизвестный целевой музыкальный сервис.")

    persisted_review = persist_library_transfer(
        playlist=playlist,
        target_provider=target_provider,
        tracks=tracks,
        matched=matched,
        unmatched=unmatched,
        target_id=target_id,
        target_url=target_url,
        review=review,
        dispatch_token=dispatch_token,
    )
    logger.info(
        "Library transfer created transfer_id=%s profile_id=%s total=%s matched=%s pending=%s",
        persisted_review.pk,
        playlist.profile_id,
        len(tracks),
        len(matched),
        len(unmatched),
    )
    return persisted_review, matched, unmatched
