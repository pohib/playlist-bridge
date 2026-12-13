import hashlib
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from transfer.models import LibraryPlaylist, LibraryProfile, LibraryTrack
from transfer.services.common import TransferError
from transfer.services.library_presentation import build_track_playback_data
from transfer.services.yandex_music_client import YandexMusicClient


class YandexMusicPlaybackViewTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(
            username="ym-playback", password="test-pass-123"
        )
        self.client.force_login(user)
        self.profile, _ = LibraryProfile.objects.get_or_create(
            user=user,
            defaults={"session_fingerprint": "m" * 64},
        )
        self.playlist = LibraryPlaylist.objects.create(
            profile=self.profile,
            title="Yandex",
            provider=LibraryPlaylist.Provider.YANDEX_MUSIC,
        )
        self.track = LibraryTrack.objects.create(
            playlist=self.playlist,
            title="Track",
            artist="Artist",
            external_id="12345:67890",
            source_provider=LibraryPlaylist.Provider.YANDEX_MUSIC,
        )

    @patch("transfer.library_yandex_music_playback_views._yandex_music_access")
    def test_resolve_returns_same_origin_proxy_without_exposing_provider_url(self, access):
        response = self.client.post(
            reverse("library_yandex_track_stream", kwargs={"track_id": self.track.pk})
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["url"],
            reverse("library_yandex_track_audio", kwargs={"track_id": self.track.pk}),
        )
        access.assert_not_called()

    @patch("transfer.library_yandex_music_playback_views._yandex_music_access")
    def test_audio_proxy_uses_track_id_and_forwards_range(self, access):
        upstream = Mock()
        upstream.status_code = 206
        upstream.headers = {
            "Content-Range": "bytes 0-3/4",
            "Content-Length": "4",
            "Accept-Ranges": "bytes",
        }
        upstream.iter_content.return_value = [b"test"]
        access.return_value.open_track_audio.return_value = upstream
        response = self.client.get(
            reverse("library_yandex_track_audio", kwargs={"track_id": self.track.pk}),
            HTTP_RANGE="bytes=0-3",
        )
        self.assertEqual(response.status_code, 206)
        access.return_value.open_track_audio.assert_called_once_with("12345", "bytes=0-3")
        self.assertEqual(b"".join(response.streaming_content), b"test")
        upstream.close.assert_called_once()

    @patch("transfer.library_yandex_music_playback_views._yandex_music_access")
    def test_audio_proxy_returns_safe_provider_error(self, access):
        access.return_value.open_track_audio.side_effect = TransferError("Поток недоступен.")
        response = self.client.get(
            reverse("library_yandex_track_audio", kwargs={"track_id": self.track.pk})
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"], "Поток недоступен.")

    def test_playback_payload_contains_yandex_same_origin_stream_routes(self):
        payload = build_track_playback_data(self.track, self.playlist)
        self.assertEqual(payload["provider"], "yandex_music")
        self.assertEqual(
            payload["stream_url"],
            reverse("library_yandex_track_audio", kwargs={"track_id": self.track.pk}),
        )
        self.assertEqual(
            payload["stream_resolve_url"],
            reverse("library_yandex_track_stream", kwargs={"track_id": self.track.pk}),
        )


    def test_playback_endpoints_reject_other_users_tracks(self):
        other = get_user_model().objects.create_user(
            username="ym-playback-other", password="test-pass-123"
        )
        other_profile = LibraryProfile.objects.create(
            user=other,
            session_fingerprint="n" * 64,
        )
        other_playlist = LibraryPlaylist.objects.create(
            profile=other_profile,
            title="Private Yandex",
            provider=LibraryPlaylist.Provider.YANDEX_MUSIC,
        )
        other_track = LibraryTrack.objects.create(
            playlist=other_playlist,
            title="Private track",
            artist="Private artist",
            external_id="98765:43210",
            source_provider=LibraryPlaylist.Provider.YANDEX_MUSIC,
        )

        resolve = self.client.post(
            reverse("library_yandex_track_stream", kwargs={"track_id": other_track.pk})
        )
        audio = self.client.get(
            reverse("library_yandex_track_audio", kwargs={"track_id": other_track.pk})
        )

        self.assertEqual(resolve.status_code, 404)
        self.assertEqual(audio.status_code, 404)

    def test_playback_endpoints_enforce_http_methods(self):
        resolve_url = reverse(
            "library_yandex_track_stream", kwargs={"track_id": self.track.pk}
        )
        audio_url = reverse(
            "library_yandex_track_audio", kwargs={"track_id": self.track.pk}
        )

        self.assertEqual(self.client.get(resolve_url).status_code, 405)
        self.assertEqual(self.client.post(audio_url).status_code, 405)


class YandexMusicAudioResolutionTests(TestCase):
    def test_track_payload_falls_back_to_album_artwork_and_expands_template(self):
        album = SimpleNamespace(
            id=67890,
            title="Album",
            cover_uri="avatars.yandex.net/get-music-content/abc/%%",
        )
        track = SimpleNamespace(
            id=12345,
            albums=[album],
            cover_uri="",
            title="Track",
            artists=[],
            duration_ms=180000,
        )

        payload = YandexMusicClient._track_payload(track)

        self.assertEqual(
            payload["cover"],
            "https://avatars.yandex.net/get-music-content/abc/400x400",
        )

    @patch("yandex_music.utils.difference.Difference")
    def test_add_tracks_uses_revision_aware_batches_of_one_hundred(self, difference):
        client = Mock()
        client.users_playlists.side_effect = [
            Mock(revision=10), Mock(revision=11), Mock(revision=12),
        ]
        adapter = YandexMusicClient.__new__(YandexMusicClient)
        adapter.client = client
        adapter.account_uid = "123"

        tracks = [
            {"id": str(index + 1), "album_id": "99"}
            for index in range(205)
        ]
        progress = []
        added = adapter.add_tracks(
            "456",
            tracks,
            progress_callback=lambda done, total: progress.append((done, total)),
        )

        self.assertEqual(added, 205)
        self.assertEqual(progress, [(100, 205), (200, 205), (205, 205)])
        self.assertEqual(client.users_playlists.call_count, 3)
        self.assertEqual(client.users_playlists_change.call_count, 3)
        self.assertEqual(
            [call.args[0] for call in difference.return_value.add_insert.call_args_list],
            [0, 100, 200],
        )
        self.assertEqual(
            [len(call.args[1]) for call in difference.return_value.add_insert.call_args_list],
            [100, 100, 5],
        )
        self.assertEqual(
            [call.kwargs["revision"] for call in client.users_playlists_change.call_args_list],
            [10, 11, 12],
        )

    def test_add_tracks_rejects_malformed_provider_identifiers(self):
        adapter = YandexMusicClient.__new__(YandexMusicClient)
        adapter.client = Mock()
        adapter.account_uid = "123"

        with self.assertRaises(TransferError):
            adapter.add_tracks("456", [{"id": "not-an-id", "album_id": "99"}])
        adapter.client.users_playlists.assert_not_called()

    @patch("requests.get")
    def test_uses_ios_compatible_signature_and_forwards_range(self, get):
        preview = Mock(codec="mp3", preview=True, bitrate_in_kbps=320)
        full = Mock(codec="mp3", preview=False, bitrate_in_kbps=192)
        full.download_info_url = "https://api.music.yandex.net/download-info.xml"
        xml = Mock(
            status_code=200,
            headers={"Content-Type": "application/xml"},
            content=b"<download-info><host>storage.yandex.net</host><path>/audio.mp3</path><ts>123</ts><s>salt</s></download-info>",
        )
        upstream = Mock(status_code=206, headers={"Content-Range": "bytes 0-10/100"})
        get.side_effect = [xml, upstream]
        client = Mock()
        client.tracks_download_info.return_value = [preview, full]
        adapter = YandexMusicClient.__new__(YandexMusicClient)
        adapter.client = client

        result = adapter.open_track_audio("12345", "bytes=0-10")

        signature = hashlib.md5(
            b"XGRlBW9FXlekgbPrRHuSi" + b"audio.mp3" + b"salt",
            usedforsecurity=False,
        ).hexdigest()
        self.assertIs(result, upstream)
        xml.close.assert_called_once()
        self.assertEqual(get.call_count, 2)
        self.assertEqual(
            get.call_args_list[0].args[0],
            "https://api.music.yandex.net/download-info.xml",
        )
        self.assertEqual(
            get.call_args_list[0].kwargs["headers"],
            {"User-Agent": "Yandex-Music-API"},
        )
        self.assertEqual(
            get.call_args_list[1].args[0],
            f"https://storage.yandex.net/get-mp3/{signature}/123/audio.mp3",
        )
        self.assertEqual(
            get.call_args_list[1].kwargs["headers"],
            {
                "Accept": "audio/mpeg,*/*;q=0.8",
                "User-Agent": "PlaylistBridge/1.0",
                "Range": "bytes=0-10",
            },
        )
        self.assertFalse(get.call_args_list[1].kwargs["allow_redirects"])
        full.get_direct_link.assert_not_called()

    @patch("requests.get")
    def test_follows_only_validated_yandex_cdn_redirects(self, get):
        xml = Mock(
            status_code=200,
            headers={},
            content=b"<download-info><host>storage.yandex.net</host><path>/audio.mp3</path><ts>123</ts><s>salt</s></download-info>",
        )
        redirect = Mock(
            status_code=302,
            headers={"Location": "https://storage.yandex.net/final-audio.mp3"},
        )
        upstream = Mock(status_code=200, headers={"Content-Type": "audio/mpeg"})
        get.side_effect = [xml, redirect, upstream]
        variant = Mock(codec="mp3", preview=False, bitrate_in_kbps=192)
        variant.download_info_url = "https://api.music.yandex.net/download-info.xml"
        client = Mock()
        client.tracks_download_info.return_value = [variant]
        adapter = YandexMusicClient.__new__(YandexMusicClient)
        adapter.client = client

        result = adapter.open_track_audio("12345", "bytes=0-10")

        self.assertIs(result, upstream)
        redirect.close.assert_called_once()
        self.assertEqual(get.call_count, 3)
        self.assertEqual(
            get.call_args_list[2].args[0],
            "https://storage.yandex.net/final-audio.mp3",
        )
        self.assertFalse(get.call_args_list[2].kwargs["allow_redirects"])
        self.assertEqual(get.call_args_list[2].kwargs["headers"]["Range"], "bytes=0-10")

    @patch("requests.get")
    def test_rejects_redirect_outside_yandex_cdn(self, get):
        xml = Mock(
            status_code=200,
            headers={},
            content=b"<download-info><host>storage.yandex.net</host><path>/audio.mp3</path><ts>123</ts><s>salt</s></download-info>",
        )
        redirect = Mock(
            status_code=302,
            headers={"Location": "https://attacker.example/audio.mp3"},
        )
        get.side_effect = [xml, redirect]
        variant = Mock(codec="mp3", preview=False, bitrate_in_kbps=192)
        variant.download_info_url = "https://api.music.yandex.net/download-info.xml"
        client = Mock()
        client.tracks_download_info.return_value = [variant]
        adapter = YandexMusicClient.__new__(YandexMusicClient)
        adapter.client = client

        with self.assertRaises(TransferError):
            adapter.open_track_audio("12345")

        redirect.close.assert_called_once()
        self.assertEqual(get.call_count, 2)

    def test_rejects_non_yandex_cdn_url(self):
        variant = Mock(codec="mp3", preview=False, bitrate_in_kbps=192)
        variant.download_info_url = None
        variant.direct_link = "https://attacker.example/audio.mp3"
        client = Mock()
        client.tracks_download_info.return_value = [variant]
        adapter = YandexMusicClient.__new__(YandexMusicClient)
        adapter.client = client

        with self.assertRaises(TransferError):
            adapter.open_track_audio("12345")
