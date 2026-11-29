from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase, TestCase

from transfer.models import LibraryPlaylist, LibraryProfile
from transfer.services.common import TransferError
from transfer.services.library_import_yandex_music import (
    import_yandex_music_library,
    import_yandex_music_playlist,
    import_yandex_music_track,
    save_yandex_music_playlist,
    yandex_playlist_reference,
    yandex_track_reference,
)
from transfer.services.library_transfer_matching import match_yandex_music_tracks
from transfer.services.library_transfer_search import normalize_yandex_music_search_results


class YandexMusicReferenceTests(SimpleTestCase):
    def test_accepts_playlist_and_track_links(self):
        self.assertEqual(
            yandex_playlist_reference("https://music.yandex.ru/users/demo/playlists/123"),
            ("demo", "123", "https://music.yandex.ru/users/demo/playlists/123"),
        )
        self.assertEqual(
            yandex_track_reference("https://music.yandex.ru/album/456/track/789"),
            ("789", "456", "https://music.yandex.ru/album/456/track/789"),
        )

    def test_accepts_shared_uuid_playlist_links_and_discards_tracking_query(self):
        playlist_uuid = "a142c2de-cd79-3a99-b3f1-9e3fd6e03a5a"
        self.assertEqual(
            yandex_playlist_reference(
                f"https://music.yandex.ru/playlists/{playlist_uuid}?utm_source=web&utm_medium=copy_link"
            ),
            (None, playlist_uuid, f"https://music.yandex.ru/playlists/{playlist_uuid}"),
        )

    def test_rejects_untrusted_hosts_and_malformed_paths(self):
        for value in (
            "https://music.yandex.ru.attacker.example/users/demo/playlists/1",
            "http://music.yandex.ru/users/demo/playlists/1",
            "https://music.yandex.ru:8443/users/demo/playlists/1",
            "https://music.yandex.ru/users/demo/playlists/not-a-number",
            "https://music.yandex.ru/playlists/not-a-uuid",
            "https://music.yandex.ru/album/1/track/2?next=https://attacker.example",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                yandex_playlist_reference(value)


class YandexMusicImportTests(TestCase):
    def setUp(self):
        self.profile = LibraryProfile.objects.create(session_fingerprint="y" * 64)

    def test_saves_playlist_tracks_with_provider_metadata_and_order(self):
        playlist, count = save_yandex_music_playlist(
            self.profile, {"title": "Yandex list"},
            [
                {"id": "10", "album_id": "20", "title": "First", "artists": ["Artist"], "duration_ms": 120000,
                 "url": "https://music.yandex.ru/album/20/track/10"},
                {"id": "11", "album_id": "21", "title": "Second", "artists": ["Artist"], "duration_ms": 90000},
            ],
            "https://music.yandex.ru/users/demo/playlists/123",
        )
        saved = list(playlist.tracks.all())
        self.assertEqual(count, 2)
        self.assertEqual(playlist.provider, LibraryPlaylist.Provider.YANDEX_MUSIC)
        self.assertEqual([item.position for item in saved], [0, 1])
        self.assertEqual(saved[0].external_id, "10:20")
        self.assertEqual(saved[0].source_provider, LibraryPlaylist.Provider.YANDEX_MUSIC)

    def test_empty_playlist_rolls_back(self):
        before = self.profile.playlists.count()
        with self.assertRaises(TransferError):
            save_yandex_music_playlist(
                self.profile, {"title": "Empty"}, [],
                "https://music.yandex.ru/users/demo/playlists/1",
            )
        self.assertEqual(self.profile.playlists.count(), before)

    def test_imports_single_track_into_an_existing_playlist(self):
        playlist = LibraryPlaylist.objects.create(
            profile=self.profile,
            title="Existing",
            provider=LibraryPlaylist.Provider.MANUAL,
        )
        client = Mock()
        client.get_track.return_value = {
            "id": "10", "album_id": "20", "title": "Track",
            "artists": ["Artist"], "duration_ms": 100000,
            "url": "https://music.yandex.ru/album/20/track/10",
        }
        result = import_yandex_music_track(
            self.profile, client,
            "https://music.yandex.ru/album/20/track/10",
            playlist=playlist,
        )
        self.assertEqual(result.pk, playlist.pk)
        saved = playlist.tracks.get()
        self.assertEqual(saved.source_provider, LibraryPlaylist.Provider.YANDEX_MUSIC)
        self.assertEqual(saved.external_id, "10:20")

    def test_imports_shared_uuid_playlist(self):
        playlist_uuid = "a142c2de-cd79-3a99-b3f1-9e3fd6e03a5a"
        client = Mock()
        client.get_playlist.return_value = SimpleNamespace(title="Shared")
        client.playlist_tracks.return_value = [{
            "id": "1", "album_id": "2", "title": "Track", "artists": ["Artist"],
        }]
        playlist, count = import_yandex_music_playlist(
            self.profile, client,
            f"https://music.yandex.ru/playlists/{playlist_uuid}?utm_source=web&utm_medium=copy_link",
        )
        client.get_playlist.assert_called_once_with(None, playlist_uuid)
        self.assertEqual(count, 1)
        self.assertEqual(playlist.external_url, f"https://music.yandex.ru/playlists/{playlist_uuid}")

    def test_import_uses_validated_owner_and_playlist_id(self):
        client = Mock()
        client.get_playlist.return_value = SimpleNamespace(title="Imported")
        client.playlist_tracks.return_value = [{
            "id": "1", "album_id": "2", "title": "Track", "artists": ["Artist"],
        }]
        playlist, count = import_yandex_music_playlist(
            self.profile, client, "https://music.yandex.ru/users/demo/playlists/3"
        )
        client.get_playlist.assert_called_once_with("demo", "3")
        self.assertEqual(count, 1)
        self.assertEqual(playlist.title, "Imported")

    def test_imports_all_account_playlists_without_a_thirty_playlist_cap(self):
        resources = [
            SimpleNamespace(kind=index, owner=SimpleNamespace(uid="demo"), title=f"List {index}")
            for index in range(1, 33)
        ]
        client = Mock()
        client.account_uid = "demo"
        client.my_playlists.return_value = resources
        client.playlist_tracks.return_value = [{
            "id": "1", "album_id": "2", "title": "Track", "artists": ["Artist"],
        }]

        imported, track_count = import_yandex_music_library(self.profile, client)

        self.assertEqual(imported, 32)
        self.assertEqual(track_count, 32)
        self.assertEqual(self.profile.playlists.filter(
            provider=LibraryPlaylist.Provider.YANDEX_MUSIC
        ).count(), 32)

    def test_account_library_import_does_not_duplicate_existing_playlists(self):
        existing_url = "https://music.yandex.ru/users/demo/playlists/1"
        LibraryPlaylist.objects.create(
            profile=self.profile,
            title="Already imported",
            provider=LibraryPlaylist.Provider.YANDEX_MUSIC,
            external_url=existing_url,
        )
        resource = {"kind": 1, "owner": {"uid": "demo"}, "title": "Already imported"}
        client = Mock()
        client.account_uid = "demo"
        client.my_playlists.return_value = [resource]

        imported, track_count = import_yandex_music_library(self.profile, client)

        self.assertEqual((imported, track_count), (0, 0))
        client.playlist_tracks.assert_not_called()
        self.assertEqual(self.profile.playlists.count(), 1)

    def test_account_library_import_uses_playlist_uid_when_owner_is_not_nested(self):
        resource = {"kind": 7, "uid": 987654, "title": "My playlist"}
        client = Mock()
        client.account_uid = "123456"
        client.my_playlists.return_value = [resource]
        client.playlist_tracks.return_value = [{
            "id": "1", "album_id": "2", "title": "Track", "artists": ["Artist"],
        }]
        imported, track_count = import_yandex_music_library(self.profile, client)
        self.assertEqual((imported, track_count), (1, 1))
        self.assertEqual(
            self.profile.playlists.get().external_url,
            "https://music.yandex.ru/users/987654/playlists/7",
        )

    def test_account_library_import_keeps_empty_playlists(self):
        resource = SimpleNamespace(kind=1, owner=SimpleNamespace(uid="demo"), title="Empty")
        client = Mock()
        client.account_uid = "demo"
        client.my_playlists.return_value = [resource]
        client.playlist_tracks.return_value = []

        imported, track_count = import_yandex_music_library(self.profile, client)

        self.assertEqual((imported, track_count), (1, 0))
        playlist = self.profile.playlists.get()
        self.assertEqual(playlist.title, "Empty")
        self.assertEqual(playlist.tracks.count(), 0)



class YandexMusicTransferTests(SimpleTestCase):
    def test_normalizes_candidates_with_album_identifier(self):
        safe_url = lambda value, provider: value if provider == "yandex_music" else ""
        candidates = normalize_yandex_music_search_results([{
            "id": "10", "album_id": "20", "title": "Track", "artists": ["Artist"],
            "duration_ms": 123000, "url": "https://music.yandex.ru/album/20/track/10",
        }], safe_url)
        self.assertEqual(candidates[0]["id"], "10")
        self.assertEqual(candidates[0]["album_id"], "20")

    @patch("transfer.services.library_transfer_matching.score_candidate", return_value=0.99)
    def test_matches_yandex_track_and_preserves_album_id(self, _score):
        track = SimpleNamespace(pk=1, title="Track", artist="Artist", duration_ms=123000)
        client = Mock()
        client.search_tracks.return_value = [{
            "id": "10", "album_id": "20", "title": "Track", "artists": ["Artist"],
            "duration_ms": 123000, "url": "https://music.yandex.ru/album/20/track/10",
        }]
        matched, unmatched = match_yandex_music_tracks(
            [track], client=client, safe_candidate_url=lambda value, provider: value,
        )
        self.assertEqual(matched[1]["id"], "10")
        self.assertEqual(matched[1]["album_id"], "20")
        self.assertEqual(unmatched, [])
