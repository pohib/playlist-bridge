"""Yandex Music playlist and track import workflows."""
import re
from urllib.parse import urlparse

from django.db import transaction

from ..models import LibraryPlaylist, LibraryTrack
from .common import TransferError
from .library_track_management import append_provider_track

_ALLOWED_HOSTS = {
    "music.yandex.ru", "music.yandex.com", "music.yandex.kz",
    "music.yandex.by", "music.yandex.uz",
}


def _validated_url(value):
    parsed = urlparse((value or "").strip())
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Укажите корректную HTTPS-ссылку на Яндекс Музыку.") from exc
    if parsed.scheme != "https" or parsed.hostname not in _ALLOWED_HOSTS or port not in (None, 443) or parsed.username or parsed.password:
        raise ValueError("Укажите корректную HTTPS-ссылку на Яндекс Музыку.")
    return parsed


def yandex_playlist_reference(value):
    parsed = _validated_url(value)
    parts = [part for part in parsed.path.split("/") if part]
    normalized_url = parsed._replace(query="", fragment="").geturl()
    if (
        len(parts) == 2 and parts[0] == "playlists"
        and re.fullmatch(
            r"(?:[a-z]{2}\.)?[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
            parts[1],
        )
    ):
        return None, parts[1], normalized_url
    if (
        len(parts) == 4 and parts[0] == "users" and parts[2] == "playlists"
        and parts[1] and re.fullmatch(r"[0-9]{1,20}", parts[3])
    ):
        return parts[1], parts[3], normalized_url
    raise ValueError(
        "Не удалось распознать ссылку. Подойдут ссылки вида "
        "https://music.yandex.ru/playlists/UUID или /users/пользователь/playlists/ID."
    )


def yandex_track_reference(value):
    parsed = _validated_url(value)
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) != 4 or parts[0] != "album" or parts[2] != "track" or not re.fullmatch(r"[0-9]{1,20}", parts[1]) or not re.fullmatch(r"[0-9]{1,20}", parts[3]):
        raise ValueError("Ссылка должна вести на трек Яндекс Музыки вида /album/ID/track/ID.")
    return parts[3], parts[1], parsed.geturl()


def _duration(value):
    try:
        parsed = int(value)
        return parsed if 0 <= parsed <= 2_147_483_647 else None
    except (TypeError, ValueError, OverflowError):
        return None


def _track_rows(playlist, tracks):
    rows = []
    for index, track in enumerate(tracks):
        if not isinstance(track, dict) or not track.get("id") or not track.get("album_id") or not track.get("title"):
            continue
        artist = ", ".join(str(item) for item in (track.get("artists") or []) if item) or "Неизвестный исполнитель"
        rows.append(LibraryTrack(
            playlist=playlist, title=str(track["title"])[:180], artist=artist[:180],
            album=str(track.get("album") or "")[:180], duration_ms=_duration(track.get("duration_ms")),
            cover_url=str(track.get("cover") or "")[:2048],
            external_id=f"{track['id']}:{track['album_id']}"[:200],
            external_url=str(track.get("url") or "")[:2048],
            source_provider=LibraryPlaylist.Provider.YANDEX_MUSIC, position=index,
        ))
    return rows


def save_yandex_music_playlist(profile, resource, tracks, source_url, *, allow_empty=False):
    title = resource.get("title") if isinstance(resource, dict) else getattr(resource, "title", None)
    with transaction.atomic():
        playlist = LibraryPlaylist.objects.create(
            profile=profile, title=str(title or "Яндекс Музыка")[:120],
            provider=LibraryPlaylist.Provider.YANDEX_MUSIC, external_url=source_url,
            description=f"Импортировано из Яндекс Музыки · {len(tracks)} композиций",
        )
        rows = _track_rows(playlist, tracks)
        if not rows and not allow_empty:
            raise TransferError("Яндекс Музыка не вернула доступные композиции плейлиста.")
        LibraryTrack.objects.bulk_create(rows)
    return playlist, len(rows)


def import_yandex_music_playlist(profile, client, source_url):
    owner_id, kind, normalized_url = yandex_playlist_reference(source_url)
    resource = client.get_playlist(owner_id, kind)
    tracks = client.playlist_tracks(resource)
    return save_yandex_music_playlist(profile, resource, tracks, normalized_url)


def import_yandex_music_track(profile, client, source_url, *, playlist=None):
    track_id, album_id, normalized_url = yandex_track_reference(source_url)
    track = client.get_track(track_id, album_id)
    if playlist is None:
        playlist, _count = save_yandex_music_playlist(
            profile, {"title": f"Яндекс Музыка — {track['title']}"}, [track], normalized_url
        )
        return playlist
    append_provider_track(
        playlist, title=track["title"],
        artist=", ".join(track.get("artists") or []) or "Неизвестный исполнитель",
        album=track.get("album") or "", provider=LibraryPlaylist.Provider.YANDEX_MUSIC,
        external_id=f"{track_id}:{album_id}", external_url=track.get("url") or normalized_url,
        duration_ms=track.get("duration_ms"), cover_url=track.get("cover") or "",
    )
    return playlist


def _resource_value(resource, name, default=None):
    if isinstance(resource, dict):
        return resource.get(name, default)
    return getattr(resource, name, default)


def list_yandex_music_playlists(profile, client):
    """Return safe, display-ready metadata for playlists owned by the connected account."""
    playlists = []
    imported_urls = set(LibraryPlaylist.objects.filter(
        profile=profile,
        provider=LibraryPlaylist.Provider.YANDEX_MUSIC,
    ).values_list("external_url", flat=True))
    for resource in client.my_playlists() or []:
        kind = _resource_value(resource, "kind")
        if kind is None:
            continue
        kind = str(kind)
        if not re.fullmatch(r"[0-9]{1,20}", kind):
            continue
        owner_data = _resource_value(resource, "owner", {}) or {}
        owner = _resource_value(resource, "uid")
        if owner is None:
            owner = _resource_value(owner_data, "uid", client.account_uid)
        if owner is None:
            owner = client.account_uid
        if not isinstance(owner, (str, int)) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", str(owner)):
            continue
        source_url = f"https://music.yandex.ru/users/{owner}/playlists/{kind}"
        tracks = _resource_value(resource, "tracks", []) or []
        track_count = _resource_value(resource, "track_count")
        if track_count is None:
            track_count = _resource_value(resource, "tracks_count")
        if track_count is None:
            track_count = len(tracks)
        try:
            track_count = max(0, min(int(track_count), 1_000_000))
        except (TypeError, ValueError, OverflowError):
            track_count = 0
        playlists.append({
            "kind": kind,
            "title": str(_resource_value(resource, "title", "") or "Без названия")[:120],
            "track_count": track_count,
            "source_url": source_url,
            "already_imported": source_url in imported_urls,
        })
    liked_tracks = client.liked_tracks()
    liked_url = f"https://music.yandex.ru/users/{client.account_uid}/playlists/3"
    playlists.append({"kind":"liked","title":"Мне нравится","track_count":len(liked_tracks) if isinstance(liked_tracks,(list,tuple)) else 0,"source_url":liked_url,"already_imported":liked_url in imported_urls})
    return playlists


def import_selected_yandex_music_playlists(profile, client, selected_ids):
    """Import only IDs present in the connected account's freshly fetched playlist list."""
    selected = []
    seen = set()
    for raw_id in selected_ids:
        value = str(raw_id or "").strip()
        if value != "liked" and not re.fullmatch(r"[0-9]{1,20}", value):
            raise TransferError("Список плейлистов содержит некорректный идентификатор.")
        if value not in seen:
            selected.append(value)
            seen.add(value)
    if not selected:
        raise TransferError("Отметьте хотя бы один плейлист для импорта.")
    if len(selected) > 200:
        raise TransferError("За один раз можно выбрать не более 200 плейлистов.")

    resources_by_kind = {}
    for resource in client.my_playlists() or []:
        kind = _resource_value(resource, "kind")
        if kind is not None:
            resources_by_kind.setdefault(str(kind), resource)
    unavailable = [kind for kind in selected if kind != "liked" and kind not in resources_by_kind]
    if unavailable:
        raise TransferError(
            "Некоторые плейлисты больше недоступны в аккаунте. Обновите список и выберите их заново."
        )

    imported = track_count = skipped = 0
    for kind in selected:
        if kind == "liked":
            source_url = f"https://music.yandex.ru/users/{client.account_uid}/playlists/3"
            if LibraryPlaylist.objects.filter(profile=profile,provider=LibraryPlaylist.Provider.YANDEX_MUSIC,external_url=source_url).exists():
                skipped += 1
                continue
            tracks = client.liked_tracks()
            _playlist, count = save_yandex_music_playlist(profile,{"title":"Мне нравится"},tracks,source_url,allow_empty=True)
            imported += 1
            track_count += count
            continue
        resource = resources_by_kind[kind]
        owner_data = _resource_value(resource, "owner", {}) or {}
        owner = _resource_value(resource, "uid")
        if owner is None:
            owner = _resource_value(owner_data, "uid", client.account_uid)
        if owner is None:
            owner = client.account_uid
        if not isinstance(owner, (str, int)) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", str(owner)):
            raise TransferError("Яндекс Музыка вернула некорректного владельца плейлиста.")
        source_url = f"https://music.yandex.ru/users/{owner}/playlists/{kind}"
        if LibraryPlaylist.objects.filter(
            profile=profile,
            provider=LibraryPlaylist.Provider.YANDEX_MUSIC,
            external_url=source_url,
        ).exists():
            skipped += 1
            continue
        tracks = client.playlist_tracks(resource)
        _playlist, count = save_yandex_music_playlist(
            profile, resource, tracks, source_url, allow_empty=True,
        )
        imported += 1
        track_count += count
    return imported, track_count, skipped


def import_yandex_music_library(profile, client):
    """Import every available account playlist once, without an arbitrary cap."""
    imported = track_count = 0
    for resource in client.my_playlists() or []:
        kind = _resource_value(resource, "kind")
        if kind is None:
            continue
        owner_data = _resource_value(resource, "owner", {}) or {}
        owner = _resource_value(resource, "uid")
        if owner is None:
            owner = _resource_value(owner_data, "uid", client.account_uid)
        if owner is None:
            owner = client.account_uid
        if not isinstance(owner, (str, int)) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", str(owner)):
            continue
        source_url = f"https://music.yandex.ru/users/{owner}/playlists/{kind}"
        if LibraryPlaylist.objects.filter(
            profile=profile,
            provider=LibraryPlaylist.Provider.YANDEX_MUSIC,
            external_url=source_url,
        ).exists():
            continue

        tracks = client.playlist_tracks(resource)
        _playlist, count = save_yandex_music_playlist(
            profile, resource, tracks, source_url, allow_empty=True,
        )
        imported += 1
        track_count += count
    return imported, track_count
