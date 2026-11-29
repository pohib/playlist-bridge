import uuid
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils.crypto import get_random_string

from transfer.credentials import get_session_fingerprint
from transfer.models import (
    LibraryPlaylist,
    LibraryProfile,
    LibraryTrack,
    LibraryTransfer,
    LibraryTransferItem,
)


TEST_STORAGE_SETTINGS = {
    "STORAGES": {
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    },
    "WHITENOISE_MANIFEST_STRICT": False,
}


@override_settings(**TEST_STORAGE_SETTINGS)
class LibraryTransferLauncherTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(
            username="transfer-launcher",
            password=get_random_string(32),
        )
        self.client.force_login(user)
        self.profile, _ = LibraryProfile.objects.get_or_create(
            user=user,
            defaults={"session_fingerprint": get_session_fingerprint(self.client)},
        )
        self.playlist = LibraryPlaylist.objects.create(
            profile=self.profile,
            title="Road trip",
            provider=LibraryPlaylist.Provider.VK,
        )
        LibraryTrack.objects.create(
            playlist=self.playlist,
            title="Track one",
            artist="Artist",
        )

    def test_library_page_has_transfer_menu_with_source_and_destination(self):
        response = self.client.get(reverse("library"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'action="/library/transfer/"')
        self.assertContains(response, 'name="playlist_id"')
        self.assertContains(response, 'name="target_provider"')
        self.assertContains(response, "Начать перенос")
        self.assertNotContains(response, "library-card-transfer")

    @patch("transfer.library_transfer_create_views.create_library_transfer_workflow")
    def test_library_launcher_starts_transfer_for_owned_playlist(self, create_workflow):
        transfer_id = uuid.uuid4()
        create_workflow.return_value = (
            SimpleNamespace(pk=transfer_id, total=1),
            {"track": {"id": "matched"}},
            [],
        )

        response = self.client.post(
            reverse("library_transfer_from_library"),
            {"playlist_id": str(self.playlist.pk), "target_provider": "spotify"},
        )

        self.assertRedirects(
            response,
            reverse("transfer_review", kwargs={"transfer_id": transfer_id}),
            fetch_redirect_response=False,
        )
        create_workflow.assert_called_once()
        self.assertEqual(create_workflow.call_args.kwargs["playlist"], self.playlist)
        self.assertEqual(create_workflow.call_args.kwargs["target_provider"], "spotify")

    def test_library_launcher_rejects_malformed_playlist_id(self):
        response = self.client.post(
            reverse("library_transfer_from_library"),
            {"playlist_id": "not-a-uuid", "target_provider": "spotify"},
        )
        self.assertEqual(response.status_code, 404)

    def test_library_launcher_cannot_transfer_another_profiles_playlist(self):
        from django.contrib.auth import get_user_model

        other = get_user_model().objects.create_user(
            username="foreign-transfer-owner",
            password=get_random_string(32),
        )
        other_profile = LibraryProfile.objects.create(
            user=other,
            session_fingerprint="x" * 64,
        )
        foreign = LibraryPlaylist.objects.create(
            profile=other_profile,
            title="Private playlist",
            provider=LibraryPlaylist.Provider.VK,
        )

        response = self.client.post(
            reverse("library_transfer_from_library"),
            {"playlist_id": str(foreign.pk), "target_provider": "spotify"},
        )
        self.assertEqual(response.status_code, 404)

    def test_playlist_detail_keeps_its_contextual_transfer_action(self):
        response = self.client.get(
            reverse("playlist_detail", kwargs={"playlist_id": self.playlist.pk}),
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="playlist-transfer"')
        self.assertContains(response, "Найти треки и перенести")


@override_settings(**TEST_STORAGE_SETTINGS)
class TransferStatusPresentationTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(
            username="transfer-status-user",
            password=get_random_string(32),
        )
        self.client.force_login(user)
        self.profile, _ = LibraryProfile.objects.get_or_create(
            user=user,
            defaults={"session_fingerprint": get_session_fingerprint(self.client)},
        )
        self.source = LibraryPlaylist.objects.create(
            profile=self.profile,
            title="Status source",
            provider=LibraryPlaylist.Provider.VK,
        )
        self.transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.source,
            target_provider=LibraryPlaylist.Provider.YANDEX_MUSIC,
            provider_playlist_id="123",
            total=3,
            matched=1,
            skipped=1,
            status=LibraryTransfer.Status.REVIEW,
        )
        for position, status in enumerate((
            LibraryTransferItem.Status.MATCHED,
            LibraryTransferItem.Status.PENDING,
            LibraryTransferItem.Status.SKIPPED,
        )):
            track = LibraryTrack.objects.create(
                playlist=self.source,
                title=f"Track {position + 1}",
                artist="Artist",
                position=position,
            )
            LibraryTransferItem.objects.create(
                transfer=self.transfer,
                source_track=track,
                position=position,
                status=status,
            )

    def test_status_page_shows_progress_and_all_track_states(self):
        response = self.client.get(
            reverse("transfer_review", kwargs={"transfer_id": self.transfer.pk}),
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["matched_count"], 1)
        self.assertEqual(response.context["pending_count"], 1)
        self.assertEqual(response.context["skipped_count"], 1)
        self.assertEqual(response.context["processed_count"], 2)
        self.assertEqual(response.context["progress_percent"], 67)
        self.assertContains(response, "Перенесено")
        self.assertContains(response, "Нужно сопоставить")
        self.assertContains(response, "Пропущено")
        self.assertContains(response, "Track 1")
        self.assertContains(response, "Track 2")
        self.assertContains(response, "Track 3")
