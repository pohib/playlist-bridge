from types import SimpleNamespace
from unittest.mock import Mock

from django.test import TestCase

from transfer.models import LibraryPlaylist, LibraryProfile, LibraryTrack
from transfer.services.common import TransferError
from transfer.services.library_playlist_refresh import refresh_library_playlist


class LibraryPlaylistRefreshTests(TestCase):
    def setUp(self):
        self.profile = LibraryProfile.objects.create(session_fingerprint="r" * 64)

    def playlist(self, provider, url):
        return LibraryPlaylist.objects.create(
            profile=self.profile, title="Imported", provider=provider, external_url=url,
        )

    def test_vk_refresh_adds_only_missing_tracks_and_preserves_existing_order(self):
        playlist = self.playlist("vk", "https://vk.ru/music/playlist/10_20")
        LibraryTrack.objects.create(
            playlist=playlist, title="Existing", artist="Artist",
            external_id="10_1", source_provider="vk", position=7,
        )
        client = Mock()
        client.fetch_playlist.return_value = ("Updated", [
            SimpleNamespace(owner_id=10, track_id=1, audio_id="10_1", title="Existing", artist="Artist", duration=90, cover_url=""),
            SimpleNamespace(owner_id=10, track_id=2, audio_id="10_2", title="New", artist="Artist", duration=120, cover_url=""),
            SimpleNamespace(owner_id=10, track_id=2, audio_id="10_2", title="New", artist="Artist", duration=120, cover_url=""),
        ])

        added, source_count = refresh_library_playlist(playlist, vk_client=client)

        self.assertEqual((added, source_count), (1, 3))
        self.assertEqual(list(playlist.tracks.order_by("position").values_list("external_id", flat=True)), ["10_1", "10_2"])
        self.assertEqual(playlist.tracks.get(external_id="10_2").position, 8)
        client.fetch_playlist.assert_called_once_with(playlist.external_url)

    def test_spotify_refresh_uses_existing_source_and_skips_duplicate_ids(self):
        playlist_id = "A" * 22
        playlist = self.playlist("spotify", f"https://open.spotify.com/playlist/{playlist_id}")
        LibraryTrack.objects.create(
            playlist=playlist, title="Existing", artist="Artist",
            external_id="existing", position=0,
        )
        client = Mock()
        client.get_playlist_items.return_value = [
            {"item": {"id": "existing", "name": "Existing", "artists": [{"name": "Artist"}]}},
            {"item": {"id": "new", "name": "New", "artists": [{"name": "Artist"}]}},
        ]

        added, source_count = refresh_library_playlist(
            playlist, spotify_client=client, spotify_token="token",
        )

        self.assertEqual((added, source_count), (1, 2))
        client.api.assert_called_once_with("playlist_details", "token", playlist_id=playlist_id)
        self.assertTrue(playlist.tracks.filter(external_id="new", source_provider="spotify").exists())

    def test_soundcloud_refresh_fetches_playlist_and_appends_only_missing(self):
        playlist = self.playlist("soundcloud", "https://soundcloud.com/user/playlist")
        client = Mock()
        client.resolve.return_value = {"kind": "playlist", "id": 55}
        client.playlist_tracks.return_value = [
            {"id": 1, "title": "New", "user": {"username": "Artist"}, "duration": 1200},
        ]

        added, source_count = refresh_library_playlist(
            playlist, soundcloud_client=client, soundcloud_token="token",
        )

        self.assertEqual((added, source_count), (1, 1))
        self.assertEqual(playlist.tracks.get().external_id, "1")
        client.playlist_tracks.assert_called_once_with("token", 55)

    def test_yandex_refresh_uses_source_reference_and_stores_provider_identity(self):
        playlist = self.playlist(
            "yandex_music", "https://music.yandex.ru/users/123/playlists/45",
        )
        client = Mock()
        resource = object()
        client.get_playlist.return_value = resource
        client.playlist_tracks.return_value = [
            {"id": "7", "album_id": "8", "title": "New", "artists": ["Artist"]},
        ]

        added, source_count = refresh_library_playlist(playlist, yandex_client=client)

        self.assertEqual((added, source_count), (1, 1))
        self.assertTrue(playlist.tracks.filter(external_id="7:8").exists())
        client.get_playlist.assert_called_once_with("123", "45")
        client.playlist_tracks.assert_called_once_with(resource)

    def test_empty_source_response_does_not_change_local_playlist(self):
        playlist = self.playlist("vk", "https://vk.ru/music/playlist/10_20")
        existing = LibraryTrack.objects.create(
            playlist=playlist, title="Keep", artist="Artist", external_id="10_1",
        )
        client = Mock()
        client.fetch_playlist.return_value = ("Empty", [])

        with self.assertRaises(TransferError):
            refresh_library_playlist(playlist, vk_client=client)

        self.assertEqual(list(playlist.tracks.values_list("pk", flat=True)), [existing.pk])

    def test_manual_playlist_cannot_be_refreshed(self):
        playlist = self.playlist("manual", "https://example.com/playlist")

        with self.assertRaises(TransferError):
            refresh_library_playlist(playlist)

        self.assertFalse(playlist.tracks.exists())
