"""Provider API operations for manual transfer-review candidate selection."""

from ..models import LibraryPlaylist, LibraryTransferItem
from .common import TransferError


def apply_review_candidate_to_provider(
    *,
    review,
    item,
    candidate,
    candidate_id,
    spotify_access,
    soundcloud_access,
    yandex_music_access=None,
    safe_candidate_url,
    operation=None,
):
    """Apply one validated candidate remotely and return target playlist metadata."""
    if review.target_provider == LibraryPlaylist.Provider.SPOTIFY:
        client, token = spotify_access()
        if not candidate.get("uri"):
            raise TransferError("Spotify не вернул URI выбранной композиции.")

        playlist_id = review.provider_playlist_id
        target_url = review.target_url
        if not playlist_id:
            playlist_id = client.create_playlist(token, review.source_playlist.title)
            target_url = f"https://open.spotify.com/playlist/{playlist_id}"
            if operation is not None:
                operation.result = {
                    **operation.result,
                    "candidate_id": candidate_id,
                    "playlist_id": str(playlist_id),
                    "target_url": target_url,
                    "created_by_operation": True,
                    "stage": "playlist_created",
                }
                operation.save(update_fields=["result", "updated_at"])
            client.add_items(token, playlist_id, [candidate["uri"]])
        if operation is not None:
            operation.refresh_from_db()
            operation.result = {
                **operation.result,
                "candidate_id": candidate_id,
                "playlist_id": str(playlist_id),
                "target_url": target_url,
                "stage": "provider_mutation_pending",
            }
            operation.save(update_fields=["result", "updated_at"])

        if review.provider_playlist_id:
            insert_position = review.items.filter(
                status=LibraryTransferItem.Status.MATCHED,
                position__lt=item.position,
            ).count()
            client.add_items(
                token,
                playlist_id,
                [candidate["uri"]],
                position=insert_position,
            )
        return playlist_id, target_url

    if review.target_provider == LibraryPlaylist.Provider.SOUNDCLOUD:
        client, token = soundcloud_access()
        existing = list(
            review.items.filter(status=LibraryTransferItem.Status.MATCHED)
            .exclude(target_external_id="")
            .order_by("position")
            .values_list("position", "target_external_id")
        )
        ordered = sorted(
            existing + [(item.position, candidate_id)],
            key=lambda value: value[0],
        )
        ordered_ids = [track_id for _, track_id in ordered]

        playlist_id = review.provider_playlist_id
        target_url = review.target_url
        playlist_created_with_tracks = False
        if not playlist_id:
            result = client.create_playlist(
                token,
                review.source_playlist.title,
                [] if operation is not None else ordered_ids,
            )
            playlist_id = str(result["id"])
            target_url = (
                safe_candidate_url(result.get("permalink_url"), "soundcloud")
                or "https://soundcloud.com"
            )
            playlist_created_with_tracks = operation is None
            if operation is not None:
                operation.result = {
                    **(operation.result if isinstance(operation.result, dict) else {}),
                    "candidate_id": candidate_id,
                    "playlist_id": str(playlist_id),
                    "target_url": target_url,
                    "created_by_operation": True,
                    "stage": "playlist_created",
                }
                operation.save(update_fields=["result", "updated_at"])

        if operation is not None:
            operation.refresh_from_db()
            operation.result = {
                **(operation.result if isinstance(operation.result, dict) else {}),
                "candidate_id": candidate_id,
                "playlist_id": str(playlist_id),
                "target_url": target_url,
                "stage": "provider_mutation_pending",
            }
            operation.save(update_fields=["result", "updated_at"])

        if not playlist_created_with_tracks:
            client.update_playlist_tracks(token, playlist_id, ordered_ids)
        return playlist_id, target_url

    if review.target_provider == LibraryPlaylist.Provider.YANDEX_MUSIC:
        client = yandex_music_access()
        album_id = str(candidate.get("album_id") or "")
        if not candidate_id.isdigit() or not album_id.isdigit():
            raise TransferError("Яндекс Музыка не вернула корректный ID композиции и альбома.")
        playlist_id, target_url = review.provider_playlist_id, review.target_url
        if not playlist_id:
            created = client.create_playlist(review.source_playlist.title)
            playlist_id, target_url = str(created["id"]), created["url"]
            if operation is not None:
                operation.result = {
                    **operation.result,
                    "candidate_id": candidate_id,
                    "playlist_id": playlist_id,
                    "target_url": target_url,
                    "created_by_operation": True,
                    "stage": "playlist_created",
                }
                operation.save(update_fields=["result", "updated_at"])
        if operation is not None:
            operation.refresh_from_db()
            operation.result = {
                **operation.result,
                "candidate_id": candidate_id,
                "playlist_id": str(playlist_id),
                "target_url": target_url,
                "stage": "provider_mutation_pending",
            }
            operation.save(update_fields=["result", "updated_at"])
        insert_position = review.items.filter(
            status=LibraryTransferItem.Status.MATCHED, position__lt=item.position,
        ).count()
        client.add_track(playlist_id, candidate_id, album_id, insert_position)
        return playlist_id, target_url

    raise TransferError("Неизвестный целевой музыкальный сервис.")
