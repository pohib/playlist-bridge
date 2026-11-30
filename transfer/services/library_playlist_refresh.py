"""Refresh an imported library playlist with tracks missing from its provider source."""

from django.db import transaction
from django.db.models import Max

from ..models import LibraryPlaylist, LibraryTrack
from .common import TransferError
from .library_import_spotify import spotify_resource_id
from .library_import_yandex_music import yandex_playlist_reference


def _value(item, key, default=None):
    if isinstance(item, dict):
        return item.get(key, default)
    return getattr(item, key, default)


def _duration(value, *, seconds=False):
    try:
        if isinstance(value, bool):
            return None
        parsed = int(value)
        if seconds:
            parsed *= 1000
        return parsed if 0 <= parsed <= 86_400_000 else None
    except (TypeError, ValueError, OverflowError):
        return None


def _provider_rows(provider, items):
    rows = []
    for item in items:
        if provider == LibraryPlaylist.Provider.VK:
            owner_id = _value(item, "owner_id")
            track_id = _value(item, "track_id")
            external_id = _value(item, "audio_id") or (
                f"{owner_id}_{track_id}" if owner_id is not None and track_id is not None else ""
            )
            title = _value(item, "title")
            artist = _value(item, "artist")
            duration = _duration(_value(item, "duration"), seconds=True)
            cover = _value(item, "cover_url") or ""
            external_url = (
                f"https://vk.ru/audio{owner_id}_{track_id}"
                if owner_id is not None and track_id is not None else ""
            )
            album = ""
        elif provider == LibraryPlaylist.Provider.SPOTIFY:
            track = _value(item, "item") or _value(item, "track") or {}
            if _value(track, "type") not in (None, "track"):
                continue
            external_id = str(_value(track, "id") or "")
            title = _value(track, "name")
            artists = _value(track, "artists", []) or []
            artist = ", ".join(
                str(_value(value, "name", "") or "")
                for value in artists if _value(value, "name")
            )
            album_data = _value(track, "album", {}) or {}
            album = _value(album_data, "name", "") or ""
            duration = _duration(_value(track, "duration_ms"))
            images = _value(album_data, "images", []) or []
            cover = _value(images[0], "url", "") if images else ""
            external_url = _value(_value(track, "external_urls", {}) or {}, "spotify", "") or ""
        elif provider == LibraryPlaylist.Provider.SOUNDCLOUD:
            external_id = str(_value(item, "id") or "")
            title = _value(item, "title")
            user = _value(item, "user", {}) or {}
            artist = _value(item, "metadata_artist") or _value(user, "username") or ""
            album = ""
            duration = _duration(_value(item, "duration"))
            cover = _value(item, "artwork_url") or ""
            external_url = _value(item, "permalink_url") or ""
        else:
            external_id = f"{_value(item, 'id', '')}:{_value(item, 'album_id', '')}"
            title = _value(item, "title")
            artists = _value(item, "artists", []) or []
            artist = ", ".join(str(value) for value in artists if value)
            album = _value(item, "album") or ""
            duration = _duration(_value(item, "duration_ms"))
            cover = _value(item, "cover") or ""
            external_url = _value(item, "url") or ""

        external_id = str(external_id or "").strip()
        title = str(title or "").strip()
        artist = str(artist or "").strip()
        if not external_id or not title or not artist:
            continue
        rows.append({
            "title": title[:180],
            "artist": artist[:180],
            "album": str(album or "")[:180],
            "duration_ms": duration,
            "cover_url": str(cover or "")[:2048],
            "external_id": external_id[:200],
            "external_url": str(external_url or "")[:2048],
            "source_provider": provider,
        })
    return rows


def _fetch_source_tracks(playlist, *, vk_client=None, spotify_client=None,
                         spotify_token=None, soundcloud_client=None,
                         soundcloud_token=None, yandex_client=None):
    provider = playlist.provider
    if provider == LibraryPlaylist.Provider.VK:
        _title, items = vk_client.fetch_playlist(playlist.external_url)
    elif provider == LibraryPlaylist.Provider.SPOTIFY:
        playlist_id = spotify_resource_id(playlist.external_url, "playlist")
        spotify_client.api("playlist_details", spotify_token, playlist_id=playlist_id)
        items = spotify_client.get_playlist_items(spotify_token, playlist_id)
    elif provider == LibraryPlaylist.Provider.SOUNDCLOUD:
        resource = soundcloud_client.resolve(soundcloud_token, playlist.external_url)
        if resource.get("kind") != "playlist" and "tracks" not in resource:
            raise TransferError("Ссылка больше не ведёт на плейлист SoundCloud.")
        resource_id = resource.get("id")
        items = (
            soundcloud_client.playlist_tracks(soundcloud_token, resource_id)
            if resource_id else resource.get("tracks", [])
        )
    elif provider == LibraryPlaylist.Provider.YANDEX_MUSIC:
        owner_id, kind, _normalized_url = yandex_playlist_reference(playlist.external_url)
        resource = yandex_client.get_playlist(owner_id, kind)
        items = yandex_client.playlist_tracks(resource)
    else:
        raise TransferError("Обновление доступно только для импортированных плейлистов VK, Spotify, SoundCloud и Яндекс Музыки.")
    if not items:
        raise TransferError("Источник не вернул композиции. Локальный плейлист не изменён.")
    return _provider_rows(provider, items)


def refresh_library_playlist(playlist, **clients):
    """Append source tracks absent locally; never remove or reorder existing tracks."""
    if not playlist.external_url:
        raise TransferError("У этого плейлиста нет ссылки на исходный источник.")
    rows = _fetch_source_tracks(playlist, **clients)
    if not rows:
        raise TransferError("Не удалось получить пригодные композиции. Локальный плейлист не изменён.")

    with transaction.atomic():
        locked = LibraryPlaylist.objects.select_for_update().get(pk=playlist.pk)
        existing_ids = set(
            locked.tracks.exclude(external_id="")
            .values_list("external_id", flat=True)
        )
        next_position = (
            locked.tracks.aggregate(last_position=Max("position"))["last_position"] or -1
        ) + 1
        new_tracks = []
        seen = set(existing_ids)
        for row in rows:
            external_id = row["external_id"]
            if external_id in seen:
                continue
            seen.add(external_id)
            new_tracks.append(LibraryTrack(
                playlist=locked,
                position=next_position + len(new_tracks),
                **row,
            ))
        if new_tracks:
            LibraryTrack.objects.bulk_create(new_tracks)
            locked.save(update_fields=["updated_at"])
    return len(new_tracks), len(rows)
