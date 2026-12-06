"""Provider search workflow for pending manual transfer-review items."""

from ..models import LibraryPlaylist, LibraryTransfer, LibraryTransferItem
from .common import TransferError
from .library_transfer_search import (
    normalize_soundcloud_search_results,
    normalize_spotify_search_results,
    normalize_yandex_music_search_results,
)


def search_pending_transfer_item(
    *,
    profile,
    transfer_id,
    item_id,
    query,
    spotify_access,
    soundcloud_access,
    yandex_music_access=None,
    safe_candidate_url,
):
    """Search the configured provider and persist candidates only while review remains active."""
    if not query or len(query) > 180:
        raise TransferError("Введите поисковый запрос длиной до 180 символов.")

    # Lock and validate before making the external request, but do not hold a
    # database transaction open while waiting for the provider.
    from django.db import transaction

    with transaction.atomic():
        try:
            review = LibraryTransfer.objects.select_for_update().get(
                pk=transfer_id, profile=profile,
            )
        except LibraryTransfer.DoesNotExist as exc:
            raise TransferError("Перенос не найден.") from exc

        if review.status != LibraryTransfer.Status.REVIEW:
            raise TransferError(
                "Ручная проверка станет доступна после завершения автоматического поиска."
            )

        try:
            item = LibraryTransferItem.objects.select_for_update().select_related(
                "source_track",
            ).get(
                pk=item_id,
                transfer=review,
                status=LibraryTransferItem.Status.PENDING,
            )
        except LibraryTransferItem.DoesNotExist as exc:
            raise TransferError("Композиция уже обработана или не найдена.") from exc

        if review.items.filter(
            status=LibraryTransferItem.Status.PENDING,
            position__lt=item.position,
        ).exists():
            raise TransferError(
                "Сначала разберитесь с предыдущими треками, чтобы сохранить порядок."
            )
        provider_name = review.target_provider
        source_track_id = item.source_track_id

    if provider_name == LibraryPlaylist.Provider.SPOTIFY:
        client, token = spotify_access()
        results = client.search_tracks(token, query)
        candidates = normalize_spotify_search_results(results, safe_candidate_url)
    elif provider_name == LibraryPlaylist.Provider.SOUNDCLOUD:
        client, token = soundcloud_access()
        results = client.search_tracks(token, query)
        candidates = normalize_soundcloud_search_results(results, safe_candidate_url)
    elif provider_name == LibraryPlaylist.Provider.YANDEX_MUSIC:
        client = yandex_music_access()
        results = client.search_tracks(query)
        candidates = normalize_yandex_music_search_results(results, safe_candidate_url)
    else:
        raise TransferError("Неизвестный целевой музыкальный сервис.")

    # The transfer/item may have been completed or changed while the provider
    # request was in flight. Never attach stale candidates to a closed review.
    with transaction.atomic():
        try:
            review = LibraryTransfer.objects.select_for_update().get(
                pk=transfer_id, profile=profile,
            )
            item = LibraryTransferItem.objects.select_for_update().select_related(
                "source_track",
            ).get(
                pk=item_id,
                transfer=review,
                source_track_id=source_track_id,
                status=LibraryTransferItem.Status.PENDING,
            )
        except (
            LibraryTransfer.DoesNotExist,
            LibraryTransferItem.DoesNotExist,
        ) as exc:
            raise TransferError(
                "Состояние переноса изменилось во время поиска. Обновите страницу."
            ) from exc
        if review.status != LibraryTransfer.Status.REVIEW:
            raise TransferError(
                "Состояние переноса изменилось во время поиска. Обновите страницу."
            )
        item.candidates = candidates
        item.save(update_fields=["candidates", "updated_at"])
    return review, item, candidates
