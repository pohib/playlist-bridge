import uuid
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import get_random_string

from transfer.credentials import get_session_fingerprint
from transfer.models import (
    LibraryPlaylist,
    LibraryProfile,
    LibraryTrack,
    LibraryTransfer,
    LibraryTransferEvent,
    LibraryTransferItem,
    LibraryTransferOperation,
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
        self.assertContains(response, "в том числе импортированный из VK")
        self.assertNotContains(response, "library-card-transfer")

    @patch("transfer.library_transfer_create_views.dispatch_library_transfer", return_value=True)
    def test_archiving_failed_transfer_hides_history_and_allows_safe_retry(self, enqueue):
        previous = LibraryTransfer.objects.create(
            profile=self.profile, source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY, provider_playlist_id="",
            status=LibraryTransfer.Status.FAILED, stage="failed",
        )
        response = self.client.post(reverse("archive_library_transfer", kwargs={"transfer_id": previous.pk}))
        self.assertEqual(response.status_code, 302)
        previous.refresh_from_db()
        self.assertIsNotNone(previous.archived_at)
        history = self.client.get(reverse("transfers"))
        self.assertNotContains(history, str(previous.pk))
        retry = self.client.post(reverse("library_transfer_from_library"), {
            "playlist_id": str(self.playlist.pk), "target_provider": "spotify",
        })
        self.assertEqual(retry.status_code, 302)
        self.assertEqual(LibraryTransfer.objects.filter(source_playlist=self.playlist).count(), 2)
        enqueue.assert_called_once()

    def test_archiving_active_transfer_is_rejected(self):
        active = LibraryTransfer.objects.create(
            profile=self.profile, source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY, provider_playlist_id="",
            status=LibraryTransfer.Status.RUNNING, stage="matching",
        )
        self.client.post(reverse("archive_library_transfer", kwargs={"transfer_id": active.pk}))
        active.refresh_from_db()
        self.assertIsNone(active.archived_at)

    @patch("transfer.library_transfer_create_views.dispatch_library_transfer", return_value=True)
    def test_library_launcher_queues_transfer_for_owned_playlist(self, enqueue):
        response = self.client.post(
            reverse("library_transfer_from_library"),
            {"playlist_id": str(self.playlist.pk), "target_provider": "spotify"},
        )

        self.assertEqual(response.status_code, 302)
        review = LibraryTransfer.objects.get(source_playlist=self.playlist)
        self.assertRedirects(
            response,
            reverse("transfer_review", kwargs={"transfer_id": review.pk}),
            fetch_redirect_response=False,
        )
        self.assertEqual(review.status, LibraryTransfer.Status.QUEUED)
        self.assertEqual(review.source_playlist.provider, LibraryPlaylist.Provider.VK)
        self.assertEqual(review.stage, "queued")
        self.assertEqual(review.total, 1)
        self.assertEqual(
            list(review.events.values_list("event_type", flat=True)),
            [LibraryTransferEvent.Type.QUEUED],
        )
        enqueue.assert_called_once_with(review.pk)


    @patch("transfer.library_transfer_create_views.dispatch_library_transfer", return_value=True)
    def test_archived_confirmed_publish_does_not_block_a_new_transfer(self, enqueue):
        previous = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="remote-playlist",
            status=LibraryTransfer.Status.COMPLETED,
            stage="completed",
            archived_at=timezone.now(),
        )
        LibraryTransferOperation.objects.create(
            transfer=previous,
            operation_key="initial-publish",
            operation_type=LibraryTransferOperation.Type.INITIAL_PUBLISH,
            status=LibraryTransferOperation.Status.SUCCEEDED,
            result={"target_playlist_id": "remote-playlist"},
        )

        response = self.client.post(
            reverse("library_transfer_from_library"),
            {"playlist_id": str(self.playlist.pk), "target_provider": "spotify"},
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            LibraryTransfer.objects.filter(source_playlist=self.playlist).count(),
            2,
        )
        enqueue.assert_called_once()

    def test_cancel_running_transfer_invalidates_worker_lease(self):
        transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.RUNNING,
            stage="publishing",
            dispatch_token=uuid.uuid4(),
        )
        operation = LibraryTransferOperation.objects.create(
            transfer=transfer,
            operation_key="initial-publish",
            operation_type=LibraryTransferOperation.Type.INITIAL_PUBLISH,
            status=LibraryTransferOperation.Status.IN_PROGRESS,
        )
        old_token = transfer.dispatch_token

        response = self.client.post(
            reverse("cancel_library_transfer", kwargs={"transfer_id": transfer.pk}),
        )

        transfer.refresh_from_db()
        operation.refresh_from_db()
        self.assertRedirects(
            response,
            reverse("transfer_review", kwargs={"transfer_id": transfer.pk}),
            fetch_redirect_response=False,
        )
        self.assertEqual(transfer.status, LibraryTransfer.Status.FAILED)
        self.assertNotEqual(transfer.dispatch_token, old_token)
        self.assertEqual(operation.status, LibraryTransferOperation.Status.UNCERTAIN)

    @patch("transfer.library_transfer_create_views.dispatch_library_transfer", return_value=True)
    def test_repeated_submission_reuses_existing_active_transfer(self, enqueue):
        first = self.client.post(
            reverse("library_transfer_from_library"),
            {"playlist_id": str(self.playlist.pk), "target_provider": "spotify"},
        )
        existing = LibraryTransfer.objects.get(source_playlist=self.playlist)

        second = self.client.post(
            reverse("library_transfer_from_library"),
            {"playlist_id": str(self.playlist.pk), "target_provider": "spotify"},
        )

        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 302)
        self.assertRedirects(
            second,
            reverse("transfer_review", kwargs={"transfer_id": existing.pk}),
            fetch_redirect_response=False,
        )
        self.assertEqual(
            LibraryTransfer.objects.filter(source_playlist=self.playlist).count(),
            1,
        )
        enqueue.assert_called_once_with(existing.pk)

    @patch("transfer.library_transfer_create_views.dispatch_library_transfer", return_value=True)
    def test_uncertain_previous_provider_operation_blocks_new_transfer(self, enqueue):
        previous = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.FAILED,
            stage="failed",
        )
        item = LibraryTransferItem.objects.create(
            transfer=previous,
            source_track=self.playlist.tracks.get(),
            position=0,
        )
        LibraryTransferOperation.objects.create(
            transfer=previous,
            item=item,
            operation_key=f"manual-match:{item.pk}",
            operation_type=LibraryTransferOperation.Type.MANUAL_MATCH,
            status=LibraryTransferOperation.Status.UNCERTAIN,
        )

        response = self.client.post(
            reverse("library_transfer_from_library"),
            {"playlist_id": str(self.playlist.pk), "target_provider": "spotify"},
        )

        self.assertEqual(response.status_code, 302)
        self.assertRedirects(
            response,
            reverse("transfer_review", kwargs={"transfer_id": previous.pk}),
            fetch_redirect_response=False,
        )
        self.assertEqual(
            LibraryTransfer.objects.filter(source_playlist=self.playlist).count(),
            1,
        )
        enqueue.assert_not_called()


    @patch("transfer.library_transfer_create_views.dispatch_library_transfer", return_value=True)
    def test_confirmed_publish_with_failed_local_state_blocks_new_transfer(self, enqueue):
        previous = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.FAILED,
            stage="failed",
        )
        LibraryTransferOperation.objects.create(
            transfer=previous,
            operation_key="initial-publish",
            operation_type=LibraryTransferOperation.Type.INITIAL_PUBLISH,
            status=LibraryTransferOperation.Status.SUCCEEDED,
            result={"target_playlist_id": "remote-playlist"},
        )

        response = self.client.post(
            reverse("library_transfer_from_library"),
            {"playlist_id": str(self.playlist.pk), "target_provider": "spotify"},
        )

        self.assertEqual(response.status_code, 302)
        self.assertRedirects(
            response,
            reverse("transfer_review", kwargs={"transfer_id": previous.pk}),
            fetch_redirect_response=False,
        )
        self.assertEqual(
            LibraryTransfer.objects.filter(source_playlist=self.playlist).count(),
            1,
        )
        enqueue.assert_not_called()


    @patch("transfer.library_transfer_create_views.dispatch_library_transfer", return_value=True)
    def test_confirmed_manual_mutation_with_pending_item_blocks_new_transfer(self, enqueue):
        previous = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="remote-playlist",
            status=LibraryTransfer.Status.REVIEW,
            stage="review",
        )
        item = LibraryTransferItem.objects.create(
            transfer=previous,
            source_track=self.playlist.tracks.get(),
            position=0,
        )
        LibraryTransferOperation.objects.create(
            transfer=previous,
            item=item,
            operation_key=f"manual-match:{item.pk}",
            operation_type=LibraryTransferOperation.Type.MANUAL_MATCH,
            status=LibraryTransferOperation.Status.SUCCEEDED,
            result={"candidate_id": "remote-track", "playlist_id": "remote-playlist"},
        )

        response = self.client.post(
            reverse("library_transfer_from_library"),
            {"playlist_id": str(self.playlist.pk), "target_provider": "spotify"},
        )

        self.assertEqual(response.status_code, 302)
        self.assertRedirects(
            response,
            reverse("transfer_review", kwargs={"transfer_id": previous.pk}),
            fetch_redirect_response=False,
        )
        self.assertEqual(
            LibraryTransfer.objects.filter(source_playlist=self.playlist).count(),
            1,
        )
        enqueue.assert_not_called()


    @patch("transfer.library_transfer_create_views.dispatch_library_transfer", return_value=True)
    def test_confirmed_manual_mutation_blocks_republication_after_local_persistence(self, enqueue):
        previous = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="remote-playlist",
            status=LibraryTransfer.Status.COMPLETED,
            stage="completed",
        )
        item = LibraryTransferItem.objects.create(
            transfer=previous,
            source_track=self.playlist.tracks.get(),
            position=0,
            status=LibraryTransferItem.Status.MATCHED,
            target_external_id="remote-track",
        )
        LibraryTransferOperation.objects.create(
            transfer=previous,
            item=item,
            operation_key=f"manual-match:{item.pk}",
            operation_type=LibraryTransferOperation.Type.MANUAL_MATCH,
            status=LibraryTransferOperation.Status.SUCCEEDED,
            result={"candidate_id": "remote-track", "playlist_id": "remote-playlist"},
        )

        response = self.client.post(
            reverse("library_transfer_from_library"),
            {"playlist_id": str(self.playlist.pk), "target_provider": "spotify"},
        )

        self.assertEqual(response.status_code, 302)
        self.assertRedirects(
            response,
            reverse("transfer_review", kwargs={"transfer_id": previous.pk}),
            fetch_redirect_response=False,
        )
        self.assertEqual(
            LibraryTransfer.objects.filter(source_playlist=self.playlist).count(),
            1,
        )
        enqueue.assert_not_called()

    @patch("transfer.library_transfer_create_views.dispatch_library_transfer", return_value=True)
    def test_existing_review_without_provider_operation_blocks_duplicate_transfer(self, enqueue):
        previous = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.REVIEW,
            stage="review",
        )
        LibraryTransferItem.objects.create(
            transfer=previous,
            source_track=self.playlist.tracks.get(),
            position=0,
            status=LibraryTransferItem.Status.PENDING,
        )

        response = self.client.post(
            reverse("library_transfer_from_library"),
            {"playlist_id": str(self.playlist.pk), "target_provider": "spotify"},
        )

        self.assertEqual(response.status_code, 302)
        self.assertRedirects(
            response,
            reverse("transfer_review", kwargs={"transfer_id": previous.pk}),
            fetch_redirect_response=False,
        )
        self.assertEqual(
            LibraryTransfer.objects.filter(source_playlist=self.playlist).count(),
            1,
        )
        enqueue.assert_not_called()

    @patch("transfer.library_transfer_create_views.dispatch_library_transfer", return_value=True)
    def test_successful_initial_publish_cannot_be_submitted_again(self, enqueue):
        previous = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="remote-playlist",
            status=LibraryTransfer.Status.COMPLETED,
            stage="completed",
        )
        LibraryTransferOperation.objects.create(
            transfer=previous,
            operation_key="initial-publish",
            operation_type=LibraryTransferOperation.Type.INITIAL_PUBLISH,
            status=LibraryTransferOperation.Status.SUCCEEDED,
            result={"target_playlist_id": "remote-playlist"},
        )

        response = self.client.post(
            reverse("library_transfer_from_library"),
            {"playlist_id": str(self.playlist.pk), "target_provider": "spotify"},
        )

        self.assertEqual(response.status_code, 302)
        self.assertRedirects(
            response,
            reverse("transfer_review", kwargs={"transfer_id": previous.pk}),
            fetch_redirect_response=False,
        )
        self.assertEqual(
            LibraryTransfer.objects.filter(source_playlist=self.playlist).count(),
            1,
        )
        enqueue.assert_not_called()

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

    def test_running_status_uses_worker_progress_without_page_refresh(self):
        self.transfer.status = LibraryTransfer.Status.RUNNING
        self.transfer.stage = "matching"
        self.transfer.stage_detail = "Проверено 2 из 3 треков"
        self.transfer.progress = 46
        self.transfer.heartbeat_at = timezone.now()
        self.transfer.save(update_fields=["status", "stage", "stage_detail", "progress", "heartbeat_at"])

        response = self.client.get(
            reverse("transfer_review", kwargs={"transfer_id": self.transfer.pk}),
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["progress_percent"], 46)
        self.assertNotContains(response, 'http-equiv="refresh"')
        live_script = (Path(__file__).resolve().parents[1] / "static/transfer/js/transfer-review-live.js").read_text(encoding="utf-8")
        self.assertContains(response, "transfer/js/transfer-review-live.js")
        self.assertIn("fetch(url.toString()", live_script)
        self.assertContains(response, "data-status-url")
        self.assertContains(response, "Поиск совпадений")
        self.assertContains(response, "Проверено 2 из 3 треков")
        self.assertContains(response, "46%")
        self.assertContains(response, 'id="transfer-live-connection"')
        self.assertContains(response, 'data-search-url=')
        self.assertIn("fetch(form.action", live_script)
        rendered = response.content.decode()
        live_script_end = rendered.index("poll();\n})();\n</script>")
        self.assertLess(live_script_end, rendered.index("</main>"))
        self.assertContains(response, "lastItemsSignature")


    def test_live_status_endpoint_returns_current_progress(self):
        self.transfer.status = LibraryTransfer.Status.RUNNING
        self.transfer.stage = "publishing"
        self.transfer.stage_detail = "Добавлено 2 из 3 треков"
        self.transfer.progress = 72
        self.transfer.save(update_fields=["status", "stage", "stage_detail", "progress"])

        response = self.client.get(
            reverse("transfer_status_api", kwargs={"transfer_id": self.transfer.pk}),
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["status"], "running")
        self.assertEqual(payload["stage"], "publishing")
        self.assertEqual(payload["stage_detail"], "Добавлено 2 из 3 треков")
        self.assertEqual(payload["progress"], 72)
        self.assertTrue(payload["is_active"])
        self.assertEqual(len(payload["items"]), 3)
        self.assertEqual([item["status"] for item in payload["items"]], ["matched", "pending", "skipped"])

    def test_transfer_history_exposes_live_status_endpoint(self):
        self.transfer.status = LibraryTransfer.Status.RUNNING
        self.transfer.save(update_fields=["status"])
        response = self.client.get(reverse("transfers"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="transfer-history"')
        self.assertContains(response, 'data-status-url=')
        self.assertContains(response, 'data-transfer-summary')
        self.assertContains(response, "<title>Переносы</title>")
        rendered = response.content.decode()
        self.assertLess(rendered.index('id="transfer-history"'), rendered.index('const rows ='))

    def test_review_status_endpoint_returns_track_details_and_candidates(self):
        item = self.transfer.items.get(status=LibraryTransferItem.Status.PENDING)
        item.candidates = [{"id": "candidate-1", "title": "Matched title", "artist": "Matched artist"}]
        item.save(update_fields=["candidates"])
        response = self.client.get(
            reverse("transfer_status_api", kwargs={"transfer_id": self.transfer.pk}),
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["first_pending_id"], str(item.pk))
        self.assertEqual(payload["items"][1]["candidates"][0]["id"], "candidate-1")
        self.assertEqual(payload["items"][1]["title"], "Track 2")

    def test_live_status_endpoint_does_not_expose_another_profiles_transfer(self):
        other = get_user_model().objects.create_user(
            username="other-status-user",
            password=get_random_string(32),
        )
        other_profile = LibraryProfile.objects.create(
            user=other,
            session_fingerprint="y" * 64,
        )
        foreign_source = LibraryPlaylist.objects.create(
            profile=other_profile,
            title="Foreign status",
            provider=LibraryPlaylist.Provider.VK,
        )
        foreign_transfer = LibraryTransfer.objects.create(
            profile=other_profile,
            source_playlist=foreign_source,
            target_provider=LibraryPlaylist.Provider.YANDEX_MUSIC,
            provider_playlist_id="456",
            status=LibraryTransfer.Status.RUNNING,
        )

        response = self.client.get(
            reverse("transfer_status_api", kwargs={"transfer_id": foreign_transfer.pk}),
        )

        self.assertEqual(response.status_code, 404)

    @patch("transfer.services.library_transfer_workflow.create_library_transfer_workflow")
    def test_background_worker_persists_progress_and_review_state(self, workflow):
        from transfer.tasks import run_library_transfer

        self.transfer.status = LibraryTransfer.Status.QUEUED
        self.transfer.stage = "queued"
        self.transfer.progress = 0
        self.transfer.dispatch_token = uuid.uuid4()
        self.transfer.save(update_fields=["status", "stage", "progress", "dispatch_token"])

        def finish_workflow(**kwargs):
            kwargs["progress_callback"]("matching", 48, "Проверено 2 из 3 треков")
            review = kwargs["review"]
            review.status = LibraryTransfer.Status.REVIEW
            review.stage = "review"
            review.progress = 100
            review.save(update_fields=["status", "stage", "progress"])

        workflow.side_effect = finish_workflow
        with patch("transfer.library_support._safe_candidate_url", return_value=""):
            run_library_transfer.run(str(self.transfer.pk), str(self.transfer.dispatch_token))

        self.transfer.refresh_from_db()
        self.assertEqual(self.transfer.status, LibraryTransfer.Status.REVIEW)
        self.assertEqual(self.transfer.stage, "review")
        self.assertEqual(self.transfer.stage_detail, "Проверено 2 из 3 треков")
        self.assertEqual(self.transfer.progress, 100)
        self.assertEqual(
            list(self.transfer.events.values_list("event_type", flat=True)),
            [
                LibraryTransferEvent.Type.STARTED,
                LibraryTransferEvent.Type.STAGE_CHANGED,
                LibraryTransferEvent.Type.REVIEW_REQUIRED,
            ],
        )
        self.assertEqual(workflow.call_args.kwargs["review"].pk, self.transfer.pk)
