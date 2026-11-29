"""Application workflow for creating cross-provider library transfers."""

import logging

from django.utils import timezone

from ..models import LibraryPlaylist, LibraryTransferOperation
from .common import TransferError
from .library_transfer_matching import (
    match_soundcloud_tracks,
    match_spotify_tracks,
    match_yandex_music_tracks,
)
from .library_transfer_persistence import persist_library_transfer

logger = logging.getLogger(__name__)


def _run_journaled_publish(*, review, callback):
    """Persist an operation intent before any non-idempotent provider mutation."""
    if review is None:
        return None, callback(None)

    operation_key = "initial-publish"
    if LibraryTransferOperation.objects.filter(
        transfer=review,
        operation_key=operation_key,
    ).exists():
        raise TransferError(
            "Публикация этого переноса уже запускалась. "
            "Повторная отправка заблокирована до сверки результата."
        )

    operation = LibraryTransferOperation.objects.create(
        transfer=review,
        operation_key=operation_key,
        operation_type=LibraryTransferOperation.Type.INITIAL_PUBLISH,
        status=LibraryTransferOperation.Status.IN_PROGRESS,
    )
    try:
        result = callback(operation)
    except Exception:
        LibraryTransferOperation.objects.filter(pk=operation.pk).update(
            status=LibraryTransferOperation.Status.UNCERTAIN,
            error_message="Провайдер мог применить изменение; требуется сверка.",
            updated_at=timezone.now(),
        )
        logger.warning(
            "Initial provider publish became uncertain transfer_id=%s",
            review.pk,
            exc_info=True,
        )
        raise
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

    def matching_progress(done, total):
        progress = 10 + round(done * 65 / max(total, 1))
        report("matching", progress, f"Проверено {done} из {total} треков")

    report("matching", 8, "Подготавливаем поиск совпадений")
    operation = None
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

            def publish_spotify_playlist(operation_record):
                created_id = client.create_playlist(token, playlist.title)
                if operation_record is not None:
                    LibraryTransferOperation.objects.filter(pk=operation_record.pk).update(
                        result={"target_playlist_id": str(created_id)},
                        updated_at=timezone.now(),
                    )
                client.add_items(token, created_id, target_ids)
                return created_id

            operation, target_id = _run_journaled_publish(
                review=review,
                callback=publish_spotify_playlist,
            )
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
            operation, result = _run_journaled_publish(
                review=review,
                callback=lambda _operation: client.create_playlist(
                    token,
                    playlist.title,
                    target_ids,
                ),
            )
            target_id = str(result["id"])
            target_url = (
                safe_candidate_url(result.get("permalink_url"), "soundcloud")
                or "https://soundcloud.com"
            )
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

            def publish_yandex_playlist(operation_record):
                created = client.create_playlist(playlist.title)
                created_id = str(created["id"])
                if operation_record is not None:
                    LibraryTransferOperation.objects.filter(pk=operation_record.pk).update(
                        result={
                            "target_playlist_id": created_id,
                            "target_url": created["url"],
                        },
                        updated_at=timezone.now(),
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

            operation, (target_id, target_url) = _run_journaled_publish(
                review=review,
                callback=publish_yandex_playlist,
            )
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
    )
    if operation is not None:
        LibraryTransferOperation.objects.filter(pk=operation.pk).update(
            status=LibraryTransferOperation.Status.SUCCEEDED,
            result={
                "target_playlist_id": str(target_id),
                "target_url": target_url,
            },
            error_message="",
            updated_at=timezone.now(),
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
