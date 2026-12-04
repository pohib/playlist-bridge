import uuid
from unittest.mock import patch

from django.test import TestCase

from transfer.models import (
    LibraryPlaylist,
    LibraryProfile,
    LibraryTrack,
    LibraryTransfer,
    LibraryTransferEvent,
    LibraryTransferItem,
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
        self.track = LibraryTrack.objects.create(
            playlist=self.playlist, title="Live track", artist="Artist", position=0,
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

    @patch("transfer.tasks.record_library_transfer_event")
    @patch("transfer.services.library_transfer_workflow.create_library_transfer_workflow")
    def test_worker_failure_rolls_back_if_failure_event_cannot_be_recorded(
        self, workflow, record_event
    ):
        from transfer.services import TransferError

        def record(**kwargs):
            if kwargs.get("event_type") == LibraryTransferEvent.Type.FAILED:
                raise RuntimeError("event store unavailable")

        record_event.side_effect = record
        workflow.side_effect = TransferError("provider rejected operation")

        with self.assertRaisesMessage(RuntimeError, "event store unavailable"):
            run_library_transfer.run(str(self.transfer.pk), str(self.transfer.dispatch_token))

        self.transfer.refresh_from_db()
        self.assertEqual(self.transfer.status, LibraryTransfer.Status.RUNNING)
        self.assertFalse(
            self.transfer.events.filter(event_type=LibraryTransferEvent.Type.FAILED).exists()
        )

    @patch("transfer.services.library_transfer_workflow.create_library_transfer_workflow")
    def test_old_worker_cannot_update_progress_after_dispatch_token_rotation(self, workflow):
        original_token = self.transfer.dispatch_token

        def rotate_token(**kwargs):
            LibraryTransfer.objects.filter(pk=self.transfer.pk).update(
                dispatch_token=uuid.uuid4()
            )
            kwargs["progress_callback"]("matching", 48, "Старый worker")

        workflow.side_effect = rotate_token
        run_library_transfer.run(str(self.transfer.pk), str(original_token))

        self.transfer.refresh_from_db()
        self.assertEqual(self.transfer.status, LibraryTransfer.Status.RUNNING)
        self.assertNotEqual(self.transfer.dispatch_token, original_token)
        # The current worker's initial preparing update is allowed before its lease is rotated.
        self.assertEqual(self.transfer.progress, 5)
        self.assertFalse(
            self.transfer.events.filter(event_type=LibraryTransferEvent.Type.STAGE_CHANGED).exists()
        )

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
        self.assertEqual(
            self.transfer.items.get(source_track=self.track).status,
            LibraryTransferItem.Status.MATCHING,
        )
