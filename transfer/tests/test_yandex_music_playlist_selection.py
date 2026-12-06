from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils.crypto import get_random_string

from transfer.credentials import get_session_fingerprint
from transfer.models import LibraryPlaylist, LibraryProfile
from transfer.services.common import TransferError
from transfer.services.library_import_yandex_music import (
    import_selected_yandex_music_playlists,
    list_yandex_music_playlists,
)


class YandexMusicPlaylistSelectionServiceTests(TestCase):
    def setUp(self):
        self.profile = LibraryProfile.objects.create(session_fingerprint="p" * 64)

    @staticmethod
    def resource(kind, title, uid="123"):
        return SimpleNamespace(
            kind=kind,
            title=title,
            uid=uid,
            owner=SimpleNamespace(uid=uid),
            tracks=[],
            track_count=3,
        )

    def test_lists_only_valid_account_playlists_and_marks_existing_entries(self):
        existing_url = "https://music.yandex.ru/users/123/playlists/1"
        LibraryPlaylist.objects.create(
            profile=self.profile,
            title="Already here",
            provider=LibraryPlaylist.Provider.YANDEX_MUSIC,
            external_url=existing_url,
        )
        client = Mock()
        client.account_uid = "123"
        client.liked_tracks.return_value = []
        client.my_playlists.return_value = [
            self.resource(1, "Already here"),
            self.resource(2, "New playlist"),
            self.resource("bad/id", "Invalid"),
        ]

        result = list_yandex_music_playlists(self.profile, client)

        self.assertEqual([item["kind"] for item in result], ["1", "2", "liked"])
        self.assertTrue(result[0]["already_imported"])
        self.assertFalse(result[1]["already_imported"])
        self.assertEqual(result[1]["track_count"], 3)
        self.assertEqual(result[-1]["title"], "Мне нравится")
        self.assertEqual(result[-1]["track_count"], 0)

    def test_imports_only_selected_playlists(self):
        client = Mock()
        client.account_uid = "123"
        client.my_playlists.return_value = [
            self.resource(1, "First"),
            self.resource(2, "Second"),
            self.resource(3, "Third"),
        ]
        client.playlist_tracks.side_effect = lambda resource: [{
            "id": str(resource.kind),
            "album_id": "90",
            "title": resource.title,
            "artists": ["Artist"],
        }]

        imported, track_count, skipped = import_selected_yandex_music_playlists(
            self.profile, client, ["2"],
        )

        self.assertEqual((imported, track_count, skipped), (1, 1, 0))
        self.assertEqual(
            list(self.profile.playlists.values_list("title", flat=True)),
            ["Second"],
        )
        client.playlist_tracks.assert_called_once_with(client.my_playlists.return_value[1])

    def test_imports_liked_tracks_as_dedicated_playlist(self):
        client = Mock()
        client.account_uid = "123"
        client.my_playlists.return_value = []
        client.liked_tracks.return_value = [
            {"id": "10", "album_id": "90", "title": "Liked track", "artists": ["Artist"]},
            {"id": "11", "album_id": "91", "title": "Second liked track", "artists": ["Artist"]},
        ]

        imported, track_count, skipped = import_selected_yandex_music_playlists(
            self.profile, client, ["liked"],
        )

        self.assertEqual((imported, track_count, skipped), (1, 2, 0))
        playlist = self.profile.playlists.get()
        self.assertEqual(playlist.title, "Мне нравится")
        self.assertEqual(playlist.tracks.count(), 2)
        self.assertEqual(
            playlist.external_url,
            "https://music.yandex.ru/users/123/playlists/3",
        )

    def test_does_not_duplicate_already_imported_liked_tracks(self):
        LibraryPlaylist.objects.create(
            profile=self.profile,
            title="Мне нравится",
            provider=LibraryPlaylist.Provider.YANDEX_MUSIC,
            external_url="https://music.yandex.ru/users/123/playlists/3",
        )
        client = Mock()
        client.account_uid = "123"
        client.my_playlists.return_value = []

        result = import_selected_yandex_music_playlists(self.profile, client, ["liked"])

        self.assertEqual(result, (0, 0, 1))
        client.liked_tracks.assert_not_called()

    def test_rejects_forged_playlist_id_before_loading_tracks(self):
        client = Mock()
        client.account_uid = "123"
        client.my_playlists.return_value = [self.resource(1, "Owned")]

        with self.assertRaises(TransferError):
            import_selected_yandex_music_playlists(self.profile, client, ["999"])

        client.playlist_tracks.assert_not_called()
        self.assertFalse(self.profile.playlists.exists())

    def test_rejects_empty_and_oversized_selections(self):
        client = Mock()
        with self.assertRaises(TransferError):
            import_selected_yandex_music_playlists(self.profile, client, [])
        with self.assertRaises(TransferError):
            import_selected_yandex_music_playlists(
                self.profile, client, [str(index) for index in range(1, 202)],
            )
        client.my_playlists.assert_not_called()


@override_settings(
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    },
    WHITENOISE_MANIFEST_STRICT=False,
)
class YandexMusicPlaylistSelectionViewTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(
            username="yandex-selection-user",
            password=get_random_string(32),
        )
        self.client.force_login(user)
        self.profile, _ = LibraryProfile.objects.get_or_create(
            user=user,
            defaults={"session_fingerprint": get_session_fingerprint(self.client)},
        )

    @staticmethod
    def resource(kind, title):
        return SimpleNamespace(
            kind=kind,
            title=title,
            uid="123",
            owner=SimpleNamespace(uid="123"),
            tracks=[],
            track_count=12,
        )

    def test_selection_page_shows_account_playlists(self):
        provider = Mock()
        provider.account_uid = "123"
        provider.liked_tracks.return_value = []
        provider.my_playlists.return_value = [
            self.resource(1, "Road trip"),
            self.resource(2, "Favorites"),
        ]

        with patch(
            "transfer.library_yandex_music_import_views._yandex_music_access",
            return_value=provider,
        ):
            response = self.client.get(reverse("yandex_music_playlist_selection"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Road trip")
        self.assertContains(response, "Favorites")
        self.assertContains(response, 'name="playlist_ids"')
        self.assertContains(response, "Выбрать все доступные")
        self.assertContains(response, "Мне нравится")
        self.assertContains(response, 'value="liked"')

    def test_post_imports_only_ids_selected_by_user(self):
        provider = Mock()
        provider.account_uid = "123"
        provider.my_playlists.return_value = [
            self.resource(1, "Road trip"),
            self.resource(2, "Favorites"),
        ]
        provider.playlist_tracks.return_value = [{
            "id": "10", "album_id": "20", "title": "Track", "artists": ["Artist"],
        }]

        with patch(
            "transfer.library_yandex_music_import_views._yandex_music_access",
            return_value=provider,
        ):
            response = self.client.post(
                reverse("library_import_selected_yandex_music_playlists"),
                {"playlist_ids": ["2"]},
            )

        self.assertRedirects(response, reverse("library"))
        self.assertEqual(
            list(self.profile.playlists.values_list("title", flat=True)),
            ["Favorites"],
        )
        provider.playlist_tracks.assert_called_once_with(provider.my_playlists.return_value[1])

    def test_post_cannot_import_playlist_not_owned_by_connected_account(self):
        provider = Mock()
        provider.account_uid = "123"
        provider.my_playlists.return_value = [self.resource(1, "Owned")]

        with patch(
            "transfer.library_yandex_music_import_views._yandex_music_access",
            return_value=provider,
        ):
            response = self.client.post(
                reverse("library_import_selected_yandex_music_playlists"),
                {"playlist_ids": ["999"]},
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("yandex_music_playlist_selection"))
        self.assertFalse(self.profile.playlists.exists())
        provider.playlist_tracks.assert_not_called()
