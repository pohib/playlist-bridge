"""Review and finalize track matches for cross-provider library transfers."""

from django.contrib import messages
from django.db.models import Count
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET, require_POST

from .library_support import (
    _profile,
    _safe_candidate_url,
    _soundcloud_access,
    _spotify_access,
    _yandex_music_access,
)
from .services.common import TransferError
from .services.library_transfer_review import (
    select_transfer_candidate as apply_transfer_candidate,
)
from .services.library_transfer_review import (
    skip_transfer_item as skip_pending_transfer_item,
)
from .services.library_transfer_review_queries import (
    get_transfer_candidate_url,
    get_transfer_review_page,
    get_transfer_target_url,
)
from .services.library_transfer_review_search import search_pending_transfer_item
from .services.provider_catalog_access import get_catalog_access


@require_GET
def open_transfer_target(request, transfer_id):
    review, target_url = get_transfer_target_url(
        profile=_profile(request),
        transfer_id=transfer_id,
        safe_candidate_url=_safe_candidate_url,
    )
    if not target_url:
        messages.error(request, "Ссылка на целевой плейлист недоступна.")
        return redirect("transfer_review", transfer_id=review.pk)
    return redirect(target_url)


@require_GET
def open_transfer_candidate(request, transfer_id, item_id, candidate_id):
    review, candidate_url = get_transfer_candidate_url(
        profile=_profile(request),
        transfer_id=transfer_id,
        item_id=item_id,
        candidate_id=candidate_id,
        safe_candidate_url=_safe_candidate_url,
    )
    if not candidate_url:
        messages.error(request, "Ссылка на вариант недоступна.")
        return redirect("transfer_review", transfer_id=review.pk)
    return redirect(candidate_url)


@require_GET
def transfer_review(request, transfer_id):
    review, items, first_pending_id = get_transfer_review_page(
        profile=_profile(request),
        transfer_id=transfer_id,
    )
    status_counts = {
        row["status"]: row["total"]
        for row in review.items.values("status").annotate(total=Count("pk"))
    }
    matched_count = status_counts.get("matched", review.matched)
    pending_count = status_counts.get("pending", 0)
    skipped_count = status_counts.get("skipped", review.skipped)
    processed_count = matched_count + skipped_count
    if review.status in {review.Status.QUEUED, review.Status.RUNNING, review.Status.FAILED}:
        progress_percent = review.progress
    else:
        progress_percent = round(processed_count * 100 / review.total) if review.total else 100
    return render(request, "transfer/transfer_review.html", {
        "transfer": review,
        "items": items,
        "first_pending_id": first_pending_id,
        "matched_count": matched_count,
        "pending_count": pending_count,
        "skipped_count": skipped_count,
        "processed_count": processed_count,
        "progress_percent": progress_percent,
        "stage_labels": {
            "queued": "Ожидает запуска",
            "preparing": "Подготовка подключения",
            "matching": "Поиск совпадений",
            "publishing": "Создание плейлиста и добавление треков",
            "review": "Ожидает ручной проверки",
            "completed": "Завершено",
            "failed": "Ошибка",
        },
    })


@require_POST
def search_transfer_item(request, transfer_id, item_id):
    try:
        review, _item, candidates = search_pending_transfer_item(
            profile=_profile(request),
            transfer_id=transfer_id,
            item_id=item_id,
            query=(request.POST.get("query") or "").strip(),
            spotify_access=lambda: get_catalog_access("spotify"),
            soundcloud_access=lambda: get_catalog_access("soundcloud"),
            yandex_music_access=lambda: _yandex_music_access(request),
            safe_candidate_url=_safe_candidate_url,
        )
    except TransferError as exc:
        messages.error(request, str(exc))
        return redirect("transfer_review", transfer_id=transfer_id)

    messages.success(
        request,
        f"Найдено вариантов: {len(candidates)}. Выбери правильную композицию.",
    )
    return redirect("transfer_review", transfer_id=review.pk)


@require_POST
def select_transfer_candidate(request, transfer_id, item_id):
    try:
        review, item, candidate = apply_transfer_candidate(
            profile=_profile(request),
            transfer_id=transfer_id,
            item_id=item_id,
            candidate_id=(request.POST.get("candidate_id") or "").strip(),
            spotify_access=lambda: _spotify_access(request),
            soundcloud_access=lambda: _soundcloud_access(request),
            yandex_music_access=lambda: _yandex_music_access(request),
            safe_candidate_url=_safe_candidate_url,
        )
    except TransferError as exc:
        messages.error(request, str(exc))
        return redirect("transfer_review", transfer_id=transfer_id)

    messages.success(
        request,
        f"«{candidate.get('title') or item.source_track.title}» добавлен в целевой плейлист.",
    )
    return redirect("transfer_review", transfer_id=review.pk)


@require_POST
def skip_transfer_item(request, transfer_id, item_id):
    try:
        review, item = skip_pending_transfer_item(
            profile=_profile(request),
            transfer_id=transfer_id,
            item_id=item_id,
        )
    except TransferError as exc:
        messages.error(request, str(exc))
        return redirect("transfer_review", transfer_id=transfer_id)

    messages.info(request, f"«{item.source_track.title}» пропущен.")
    return redirect("transfer_review", transfer_id=review.pk)
