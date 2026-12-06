"""Small synchronous adapter for the unofficial Yandex Music API client."""
import hashlib
from urllib.parse import quote, urljoin, urlparse
from defusedxml import ElementTree

import requests

from .common import TransferError


class YandexMusicClient:
    """Yandex Music API adapter. The caller owns and securely stores the token."""

    def __init__(self, token):
        if not isinstance(token, str) or not token.strip():
            raise TransferError("Укажите действующий токен Яндекс Музыки.")
        try:
            from yandex_music import Client

            self.client = Client(token.strip(), language="ru").init()
            self.account_uid = self._account_uid()
            if not self.account_uid:
                raise ValueError("Account identifier is missing")
        except Exception as exc:
            raise TransferError(
                "Не удалось проверить токен Яндекс Музыки. Проверьте токен и попробуйте снова."
            ) from exc

    @staticmethod
    def _value(obj, name, default=None):
        if isinstance(obj, dict):
            return obj.get(name, default)
        return getattr(obj, name, default)

    def _account_uid(self):
        me = getattr(self.client, "me", None)
        account = self._value(me, "account", {})
        uid = self._value(account, "uid")
        if uid is None:
            status = self.client.account_status()
            uid = self._value(self._value(status, "account", {}), "uid")
        return str(uid) if uid is not None else ""

    @staticmethod
    def _artists(track):
        artists = YandexMusicClient._value(track, "artists", []) or []
        return [
            str(YandexMusicClient._value(artist, "name", "") or "")
            for artist in artists
            if YandexMusicClient._value(artist, "name")
        ]

    @staticmethod
    def _cover_url(value):
        if not value:
            return ""
        value = str(value).replace("%%", "400x400").strip()
        if not value:
            return ""
        if not value.startswith(("https://", "http://")):
            value = "https://" + value.lstrip("/")
        return value[:2048]

    @staticmethod
    def _track_payload(track):
        albums = YandexMusicClient._value(track, "albums", []) or []
        album = albums[0] if albums else None
        track_id = YandexMusicClient._value(track, "id")
        album_id = YandexMusicClient._value(album, "id")
        if track_id is None or album_id is None:
            return None
        cover_uri = (
            YandexMusicClient._value(track, "cover_uri")
            or YandexMusicClient._value(album, "cover_uri")
            or YandexMusicClient._value(track, "og_image")
            or YandexMusicClient._value(album, "og_image")
        )
        cover_uri = YandexMusicClient._cover_url(cover_uri)
        return {
            "id": str(track_id),
            "album_id": str(album_id),
            "title": str(YandexMusicClient._value(track, "title", "") or "")[:180],
            "artists": YandexMusicClient._artists(track),
            "duration_ms": YandexMusicClient._value(track, "duration_ms"),
            "cover": str(cover_uri)[:2048],
            "album": str(YandexMusicClient._value(album, "title", "") or "")[:180],
            "url": f"https://music.yandex.ru/album/{quote(str(album_id))}/track/{quote(str(track_id))}",
        }

    def search_tracks(self, query):
        try:
            response = self.client.search(query, type_="track")
            tracks = self._value(self._value(response, "tracks", {}), "results", []) or []
            return [
                payload for track in tracks
                if (payload := self._track_payload(track)) is not None
            ][:10]
        except Exception as exc:
            raise TransferError("Не удалось выполнить поиск в Яндекс Музыке.") from exc

    def get_playlist(self, owner_id, kind):
        try:
            playlist = (
                self.client.playlist(kind)
                if owner_id is None
                else self.client.users_playlists(kind, user_id=owner_id)
            )
            if playlist is None:
                raise ValueError("Playlist not found")
            return playlist
        except Exception as exc:
            raise TransferError(
                "Не удалось получить плейлист Яндекс Музыки. Проверьте ссылку и доступность плейлиста."
            ) from exc

    def playlist_tracks(self, playlist):
        try:
            entries = self._value(playlist, "tracks", []) or []
            if not entries:
                kind = self._value(playlist, "kind")
                owner_id = self._value(playlist, "uid") or self.account_uid
                if kind is not None:
                    # Account playlist listings can contain summaries without tracks.
                    full_playlist = self.client.users_playlists(kind, user_id=owner_id)
                    entries = self._value(full_playlist, "tracks", []) or []
            track_ids = []
            for entry in entries:
                raw = self._value(entry, "track", entry)
                track_id = self._value(raw, "id")
                album_id = self._value(raw, "album_id")
                if track_id is not None and album_id is not None:
                    track_ids.append(f"{track_id}:{album_id}")
            full_tracks = self.client.tracks(track_ids) if track_ids else []
            payloads = [
                payload for track in full_tracks
                if (payload := self._track_payload(track)) is not None
            ]
            if payloads:
                return payloads
            return [
                payload for entry in entries
                if (payload := self._track_payload(self._value(entry, "track", entry))) is not None
            ]
        except Exception as exc:
            raise TransferError("Не удалось загрузить композиции плейлиста Яндекс Музыки.") from exc

    @staticmethod
    def _is_yandex_cdn_url(value):
        parsed = urlparse(str(value or ""))
        host = (parsed.hostname or "").lower()
        try:
            port = parsed.port
        except ValueError:
            return False
        return (
            parsed.scheme == "https"
            and not parsed.username
            and not parsed.password
            and port in (None, 443)
            and (
                host == "yandex.net"
                or host == "yandex.ru"
                or host.endswith((".yandex.net", ".yandex.ru"))
            )
        )

    def _request_yandex_url(self, url, headers, *, stream, timeout):
        """Follow only HTTPS redirects that remain on Yandex-controlled hosts."""
        current_url = str(url or "")
        for _ in range(6):
            if not self._is_yandex_cdn_url(current_url):
                raise ValueError("Unexpected Yandex CDN URL")
            response = requests.get(
                current_url,
                headers=headers,
                stream=stream,
                timeout=timeout,
                allow_redirects=False,
            )
            if response.status_code in {301, 302, 303, 307, 308}:
                location = response.headers.get("Location")
                response.close()
                if not location:
                    raise ValueError("Yandex CDN returned an invalid redirect")
                current_url = urljoin(current_url, location)
                continue
            return response
        raise ValueError("Too many Yandex CDN redirects")

    def _resolve_download_url(self, variant):
        """Build the signed MP3 URL using the same XML flow as the iOS player."""
        info_url = self._value(variant, "download_info_url")
        if not info_url:
            direct_link = self._value(variant, "direct_link")
            return direct_link or variant.get_direct_link()

        response = self._request_yandex_url(
            info_url,
            {"User-Agent": "Yandex-Music-API"},
            stream=False,
            timeout=(8, 20),
        )
        if response.status_code != 200:
            response.close()
            raise ValueError("Yandex did not return download information")
        try:
            content_length = response.headers.get("Content-Length", "")
            if content_length.isdigit() and int(content_length) > 1024 * 1024:
                raise ValueError("Yandex download information is too large")
            xml_data = response.content
            if len(xml_data) > 1024 * 1024:
                raise ValueError("Yandex download information is too large")
        finally:
            response.close()

        root = ElementTree.fromstring(xml_data)
        values = {}
        for element in root.iter():
            name = element.tag.rsplit("}", 1)[-1]
            if name in {"host", "path", "ts", "s"}:
                values[name] = (element.text or "").strip()
        host = values.get("host", "")
        path = values.get("path", "")
        timestamp = values.get("ts", "")
        salt = values.get("s", "")
        if not host or not path.startswith("/") or not timestamp or not salt:
            raise ValueError("Yandex returned an unsupported download-info document")
        if not self._is_yandex_cdn_url("https://" + host):
            raise ValueError("Yandex returned an unexpected audio host")

        # Keep this salt byte-for-byte aligned with Sources/Yandex.swift.
        signature_input = "XGRlBW9FXlekgbPrRHuSi" + path[1:] + salt
        signature = hashlib.md5(
            signature_input.encode("utf-8"), usedforsecurity=False,
        ).hexdigest()
        return f"https://{host}/get-mp3/{signature}/{timestamp}{path}"

    def open_track_audio(self, track_id, range_header=""):
        """Resolve a fresh authorized MP3 link and open a bounded CDN response."""
        try:
            variants = self.client.tracks_download_info(str(track_id), get_direct_links=False) or []
            available = [
                item for item in variants
                if str(self._value(item, "codec", "")).lower() == "mp3"
                and not self._value(item, "preview", False)
            ]
            if not available:
                raise ValueError("No full MP3 stream")
            variant = max(
                available,
                key=lambda item: int(self._value(item, "bitrate_in_kbps", 0) or 0),
            )
            direct_url = self._resolve_download_url(variant)
            headers = {"Accept": "audio/mpeg,*/*;q=0.8", "User-Agent": "PlaylistBridge/1.0"}
            if range_header:
                headers["Range"] = range_header
            response = self._request_yandex_url(
                direct_url,
                headers,
                stream=True,
                timeout=(8, 45),
            )
            if response.status_code not in {200, 206}:
                response.close()
                raise ValueError("Yandex CDN rejected the audio request")
            if response.status_code == 206 and not response.headers.get("Content-Range"):
                response.close()
                raise ValueError("Yandex CDN returned an invalid byte range")
            content_type = str(response.headers.get("Content-Type", "")).lower()
            if "text/html" in content_type or "application/json" in content_type:
                response.close()
                raise ValueError("Yandex CDN returned a non-audio response")
            return response
        except Exception as exc:
            raise TransferError(
                "Не удалось получить аудиопоток Яндекс Музыки. Проверьте подписку и доступность композиции."
            ) from exc

    def get_track(self, track_id, album_id):
        try:
            tracks = self.client.tracks([f"{track_id}:{album_id}"])
            if not tracks:
                raise ValueError("Track not found")
            payload = self._track_payload(tracks[0])
            if not payload:
                raise ValueError("Track metadata is incomplete")
            return payload
        except Exception as exc:
            raise TransferError("Не удалось получить композицию Яндекс Музыки.") from exc

    def my_playlists(self):
        try:
            return self.client.users_playlists_list() or []
        except Exception as exc:
            raise TransferError("Не удалось получить список плейлистов Яндекс Музыки.") from exc

    def liked_tracks(self):
        """Return full metadata for tracks in the connected account's liked collection."""
        try:
            response = self.client.users_likes_tracks()
            entries = self._value(response, "tracks", []) or []
            references = []
            for entry in entries:
                track = self._value(entry, "track", entry)
                track_id = self._value(track, "id")
                album_id = self._value(track, "album_id")
                if album_id is None:
                    albums = self._value(track, "albums", []) or []
                    album_id = self._value(albums[0], "id") if albums else None
                if track_id is not None and album_id is not None:
                    references.append(f"{track_id}:{album_id}")
            full_tracks = self.client.tracks(references) if references else []
            return [payload for track in full_tracks if (payload := self._track_payload(track)) is not None]
        except Exception as exc:
            raise TransferError("Не удалось загрузить композиции из раздела «Мне нравится» Яндекс Музыки.") from exc

    def create_playlist(self, title):
        try:
            playlist = self.client.users_playlists_create(
                str(title)[:120], visibility="private", user_id=self.account_uid
            )
            kind = self._value(playlist, "kind")
            if kind is None:
                raise ValueError("Created playlist has no kind")
            return {
                "id": str(kind),
                "url": f"https://music.yandex.ru/users/{quote(self.account_uid)}/playlists/{quote(str(kind))}",
            }
        except Exception as exc:
            raise TransferError("Не удалось создать плейлист в Яндекс Музыке.") from exc

    def add_tracks(
        self, playlist_id, tracks, *, start_position=0, progress_callback=None
    ):
        """Insert tracks in bounded revision-aware batches, preserving their order."""
        normalized = []
        for track in tracks:
            track_id = str((track or {}).get("id", ""))
            album_id = str((track or {}).get("album_id", ""))
            if not track_id.isdigit() or not album_id.isdigit():
                raise TransferError("Яндекс Музыка вернула некорректный идентификатор композиции.")
            normalized.append({"id": track_id, "album_id": album_id})

        if not normalized:
            return 0

        try:
            from yandex_music.utils.difference import Difference

            batch_size = 100
            for offset in range(0, len(normalized), batch_size):
                playlist = self.client.users_playlists(
                    playlist_id, user_id=self.account_uid,
                )
                revision = self._value(playlist, "revision", 1) or 1
                batch = normalized[offset:offset + batch_size]
                diff = Difference().add_insert(
                    max(0, int(start_position)) + offset, batch,
                ).to_json()
                self.client.users_playlists_change(
                    playlist_id, diff, revision=revision,
                    user_id=self.account_uid,
                )
                if progress_callback:
                    progress_callback(
                        min(offset + len(batch), len(normalized)),
                        len(normalized),
                    )
        except TransferError:
            raise
        except Exception as exc:
            raise TransferError(
                "Не удалось добавить композиции в плейлист Яндекс Музыки."
            ) from exc
        return len(normalized)

    def delete_playlist(self, playlist_id):
        """Delete a newly created remote playlist when its transfer cannot finish."""
        try:
            self.client.users_playlists_delete(
                playlist_id, user_id=self.account_uid,
            )
        except Exception as exc:
            raise TransferError(
                "Не удалось удалить незавершённый плейлист Яндекс Музыки."
            ) from exc

    def add_track(self, playlist_id, track_id, album_id, position):
        return self.add_tracks(
            playlist_id,
            [{"id": track_id, "album_id": album_id}],
            start_position=position,
        )
