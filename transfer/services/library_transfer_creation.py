"""Application workflow for creating cross-provider library transfers."""

import logging

from ..models import LibraryPlaylist
from .common import TransferError
from .library_transfer_matching import (
    match_soundcloud_tracks,
    match_spotify_tracks,
    match_yandex_music_tracks,
)
from .library_transfer_persistence import persist_library_transfer

logger = logging.getLogger(__name__)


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
    """Match source tracks, create the provider playlist and persist review state.

    Provider calls happen before local persistence because a database transaction
    cannot roll back remote API side effects. The local mirror and review records
    are then written together in one transaction.
    """
    tracks = list(tracks)

    def report(stage, progress, detail=""):
        if progress_callback:
            progress_callback(stage, progress, detail)

    def matching_progress(done, total):
        progress = 10 + round(done * 65 / max(total, 1))
        report("matching", progress, f"Проверено {done} из {total} треков")

    report("matching", 8, "Подготавливаем поиск совпадений")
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
        target_id = client.create_playlist(token, playlist.title) if target_ids else ""
        if target_id:
            client.add_items(token, target_id, target_ids)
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
            result = client.create_playlist(token, playlist.title, target_ids)
            target_id = str(result["id"])
            target_url = (
                safe_candidate_url(result.get("permalink_url"), "soundcloud")
                or "https://soundcloud.com"
            )
        else:
            target_id = ""
            target_url = ""
    elif target_provider == LibraryPlaylist.Provider.YANDEX_MUSIC:
        matched, unmatched = match_yandex_music_tracks(
            tracks, client=client, safe_candidate_url=safe_candidate_url,
            progress_callback=matching_progress,
        )
        report("publishing", 80, "Совпадения найдены, готовим целевой плейлист")
        target_id = target_url = ""
        target_ids = [matched[track.pk] for track in tracks if track.pk in matched]
        if target_ids:
            created = client.create_playlist(playlist.title)
            target_id, target_url = str(created["id"]), created["url"]
            try:
                batch_tracks = [
                    {"id": candidate["id"], "album_id": candidate["album_id"]}
                    for candidate in target_ids
                ]
                if progress_callback:
                    client.add_tracks(
                        target_id,
                        batch_tracks,
                        progress_callback=lambda done, total: report(
                            "publishing",
                            82 + round(done * 17 / max(total, 1)),
                            f"Добавлено {done} из {total} найденных треков",
                        ),
                    )
                else:
                    client.add_tracks(target_id, batch_tracks)
            except TransferError:
                # The remote playlist is private and not yet persisted locally.
                # Remove it if a later batch fails, preventing partial orphan playlists.
                try:
                    client.delete_playlist(target_id)
                except TransferError:
                    logger.exception(
                        "Could not clean up incomplete Yandex playlist id=%s",
                        target_id,
                    )
                raise
    else:
        raise TransferError("Неизвестный целевой музыкальный сервис.")

    review = persist_library_transfer(
        playlist=playlist,
        target_provider=target_provider,
        tracks=tracks,
        matched=matched,
        unmatched=unmatched,
        target_id=target_id,
        target_url=target_url,
        review=review,
    )
    logger.info(
        "Library transfer created transfer_id=%s profile_id=%s total=%s matched=%s pending=%s",
        review.pk,
        playlist.profile_id,
        len(tracks),
        len(matched),
        len(unmatched),
    )
    return review, matched, unmatched
