"""Read-only provider reconciliation for uncertain manual track operations."""

from django.conf import settings
from django.db import transaction

from ..models import LibraryPlaylist, LibraryTransfer, LibraryTransferItem, LibraryTransferOperation
from .common import TransferError
from .credential_service import get_access_token, load_payload
from .library_transfer_events import update_library_transfer_operation
from .library_transfer_review import _persist_selected_match
from .soundcloud_client import SoundCloudClient
from .spotify_client import SpotifyClient
from .yandex_music_client import YandexMusicClient


def _fetch_provider_track_identities(transfer, playlist_id):
    fingerprint = transfer.profile.session_fingerprint
    if transfer.target_provider == LibraryPlaylist.Provider.SPOTIFY:
        client = SpotifyClient(
            settings.SPOTIFY_CLIENT_ID,
            settings.SPOTIFY_CLIENT_SECRET,
            settings.SPOTIFY_REDIRECT_URI,
        )
        token, _payload = get_access_token(fingerprint, "spotify", client)
        entries = client.get_playlist_items(token, playlist_id)
        identities = set()
        for entry in entries:
            track = entry.get("item") or entry.get("track") or {}
            if isinstance(track, dict) and track.get("id"):
                identities.add(str(track["id"]))
        return identities

    if transfer.target_provider == LibraryPlaylist.Provider.SOUNDCLOUD:
        client = SoundCloudClient(
            settings.SOUNDCLOUD_CLIENT_ID,
            settings.SOUNDCLOUD_CLIENT_SECRET,
            settings.SOUNDCLOUD_REDIRECT_URI,
        )
        token, _payload = get_access_token(fingerprint, "soundcloud", client)
        entries = client.playlist_tracks(token, playlist_id)
        return {
            str(track["id"])
            for track in entries
            if isinstance(track, dict) and track.get("id") is not None
        }

    if transfer.target_provider == LibraryPlaylist.Provider.YANDEX_MUSIC:
        _credential, payload = load_payload(fingerprint, "yandex_music")
        client = YandexMusicClient(payload["access_token"])
        playlist = client.get_playlist(client.account_uid, playlist_id)
        entries = client.playlist_tracks(playlist)
        return {
            (str(track["id"]), str(track["album_id"]))
            for track in entries
            if track.get("id") is not None and track.get("album_id") is not None
        }

    raise TransferError("Для этого целевого сервиса сверка не поддерживается.")


def reconcile_uncertain_manual_match(operation_id):
    """Confirm a manual match only when a read-only provider snapshot contains it.

    A missing item is deliberately inconclusive: provider pagination or access
    restrictions may hide entries, so absence must never trigger a retry.
    """
    try:
        operation = (
            LibraryTransferOperation.objects.select_related(
                "transfer__profile", "item",
            )
            .get(pk=operation_id)
        )
    except LibraryTransferOperation.DoesNotExist as exc:
        raise TransferError("Операция не найдена.") from exc

    if (
        operation.status != LibraryTransferOperation.Status.UNCERTAIN
        or operation.operation_type != LibraryTransferOperation.Type.MANUAL_MATCH
        or operation.item_id is None
    ):
        raise TransferError(
            "Автоматическая сверка доступна только для неопределённого ручного добавления трека."
        )

    result = operation.result if isinstance(operation.result, dict) else {}
    target_provider = operation.transfer.target_provider
    playlist_id = (
        result.get("playlist_id")
        or result.get("target_playlist_id")
        or operation.transfer.provider_playlist_id
    )
    candidate_id = str(result.get("candidate_id") or "")
    if not playlist_id or not candidate_id:
        return {
            "outcome": "inconclusive",
            "message": "Не хватает контрольных данных для безопасной проверки. Требуется ручная сверка.",
        }

    candidate = next(
        (
            item for item in (operation.item.candidates or [])
            if str(item.get("id", "")) == candidate_id
        ),
        None,
    )
    if candidate is None:
        raise TransferError(
            "Сохранённый вариант композиции не найден; автоматическая сверка остановлена."
        )

    try:
        remote_identities = _fetch_provider_track_identities(
            operation.transfer,
            str(playlist_id),
        )
    except TransferError as exc:
        raise TransferError(
            "Не удалось получить полный доступный снимок плейлиста у провайдера. "
            "Результат оставлен неопределённым."
        ) from exc

    if operation.transfer.target_provider == LibraryPlaylist.Provider.YANDEX_MUSIC:
        expected_identity = (candidate_id, str(candidate.get("album_id") or ""))
    else:
        expected_identity = candidate_id

    if expected_identity not in remote_identities:
        return {
            "outcome": "inconclusive",
            "message": (
                "Композиция не обнаружена в полученном снимке. Это не доказывает, "
                "что провайдер не применил изменение; повторная отправка запрещена."
            ),
        }

    if not result.get("created_by_operation"):
        return {
            "outcome": "inconclusive",
            "message": (
                "Композиция найдена в существующем плейлисте, но без снимка до операции "
                "нельзя доказать, что её добавил именно этот запрос. Статус не изменён."
            ),
        }

    with transaction.atomic():
        # Keep the same lock order as manual matching: transfer -> item -> operation.
        # This prevents a reconciliation request and a normal selection request
        # from deadlocking while each holds a different row lock.
        transfer = LibraryTransfer.objects.select_for_update().get(
            pk=operation.transfer_id,
        )
        item = LibraryTransferItem.objects.select_for_update().get(
            pk=operation.item_id,
            transfer=transfer,
        )
        locked_operation = LibraryTransferOperation.objects.select_for_update().get(
            pk=operation_id,
            transfer=transfer,
            item=item,
        )
        if locked_operation.status != LibraryTransferOperation.Status.UNCERTAIN:
            raise TransferError(
                "Статус операции изменился во время сверки. Обновите карточку переноса."
            )
        locked_result = (
            locked_operation.result
            if isinstance(locked_operation.result, dict)
            else {}
        )
        if locked_result != result:
            raise TransferError(
                "Контрольные данные операции изменились во время сверки. Повторите проверку."
            )

        if transfer.target_provider != target_provider:
            raise TransferError(
                "Целевой сервис изменился во время сверки. Повторите проверку."
            )
        current_playlist_id = (
            locked_result.get("playlist_id")
            or locked_result.get("target_playlist_id")
            or transfer.provider_playlist_id
        )
        if not current_playlist_id or str(current_playlist_id) != str(playlist_id):
            raise TransferError(
                "Контрольный плейлист изменился во время сверки. Повторите проверку."
            )

        locked_candidate = next(
            (
                entry for entry in (item.candidates or [])
                if str(entry.get("id", "")) == candidate_id
            ),
            None,
        )
        if locked_candidate != candidate:
            raise TransferError(
                "Сохранённый вариант композиции изменился во время сверки. Повторите проверку."
            )
        if item.status == LibraryTransferItem.Status.MATCHED:
            if item.target_external_id != candidate_id:
                raise TransferError("Композиция уже сопоставлена с другим вариантом.")
        elif item.status != LibraryTransferItem.Status.PENDING:
            raise TransferError(
                "Состояние композиции изменилось; автоматическая сверка остановлена."
            )

        transfer.provider_playlist_id = str(playlist_id)
        transfer.target_url = (
            result.get("target_url")
            or transfer.target_url
            or candidate.get("playlist_url", "")
        )
        transfer.save(
            update_fields=["provider_playlist_id", "target_url"]
        )
        if item.status == LibraryTransferItem.Status.PENDING:
            _persist_selected_match(
                profile=transfer.profile,
                transfer_id=transfer.pk,
                item_id=item.pk,
                candidate=candidate,
                candidate_id=candidate_id,
            )

        update_library_transfer_operation(
            locked_operation.pk,
            status=LibraryTransferOperation.Status.SUCCEEDED,
            result={
                **(locked_operation.result if isinstance(locked_operation.result, dict) else {}),
                "playlist_id": str(playlist_id),
                "candidate_id": candidate_id,
                "stage": "provider_confirmed_by_read_only_reconciliation",
            },
            error_message="",
        )

    return {
        "outcome": "confirmed_present",
        "message": (
            "Композиция найдена у провайдера. Локальная запись переноса "
            "восстановлена без повторного добавления."
        ),
    }
