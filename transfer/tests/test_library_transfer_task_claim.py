import uuid
from unittest.mock import patch

from django.test import TestCase

from transfer.models import (
    LibraryPlaylist,
    LibraryProfile,
    LibraryTransfer,
    LibraryTransferEvent,
)
from transfer.tasks import run_library_transfer


class LibraryTransferTaskClaimTests(TestCase):
    def setUp(self):
        self.profile = LibraryProfile.objects.create(
            session_fingerprint="library-task-" + "a" * 51,
        )
        self.playlist = LibraryPlaylist.objects.create(
            profile=self.profile,
            title="Task source",
            provider=LibraryPlaylist.Provider.VK,
        )
        self.transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.QUEUED,
            dispatch_token=uuid.uuid4(),
        )

    @patch("transfer.services.library_transfer_workflow.create_library_transfer_workflow")
    def test_worker_rejects_message_from_previous_dispatch_attempt(self, workflow):
        stale_token = uuid.uuid4()
        run_library_transfer.run(str(self.transfer.pk), str(stale_token))

        self.transfer.refresh_from_db()
        self.assertEqual(self.transfer.status, LibraryTransfer.Status.QUEUED)
        self.assertFalse(
            self.transfer.events.filter(event_type=LibraryTransferEvent.Type.STARTED).exists()
        )
        workflow.assert_not_called()

    @patch("transfer.tasks.record_library_transfer_event", side_effect=RuntimeError("event store unavailable"))
    def test_worker_start_rolls_back_if_start_event_cannot_be_recorded(self, record_event):
        with self.assertRaisesMessage(RuntimeError, "event store unavailable"):
            run_library_transfer.run(str(self.transfer.pk), str(self.transfer.dispatch_token))

        self.transfer.refresh_from_db()
        self.assertEqual(self.transfer.status, LibraryTransfer.Status.QUEUED)
        record_event.assert_called_once()

    @patch("transfer.services.library_transfer_workflow.create_library_transfer_workflow")
    def test_worker_claims_transfer_only_with_current_dispatch_token(self, workflow):
        current_token = self.transfer.dispatch_token
        run_library_transfer.run(str(self.transfer.pk), str(current_token))

        self.transfer.refresh_from_db()
        self.assertEqual(self.transfer.status, LibraryTransfer.Status.RUNNING)
        self.assertEqual(
            list(self.transfer.events.values_list("event_type", flat=True)),
            [LibraryTransferEvent.Type.STARTED],
        )
        workflow.assert_called_once()
