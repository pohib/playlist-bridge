from datetime import timedelta
import uuid
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from transfer.models import LibraryPlaylist, LibraryProfile, LibraryTransfer, LibraryTransferEvent
from transfer.services.library_transfer_dispatch import dispatch_library_transfer, dispatch_pending_library_transfers


class LibraryTransferDispatchTests(TestCase):
    def setUp(self):
        self.profile = LibraryProfile.objects.create(session_fingerprint="library-dispatch-" + "a" * 47)
        self.playlist = LibraryPlaylist.objects.create(
            profile=self.profile, title="Dispatch source", provider=LibraryPlaylist.Provider.VK
        )

    def create_transfer(self, *, attempted_at=None, attempts=0):
        return LibraryTransfer.objects.create(
            profile=self.profile, source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY, provider_playlist_id="",
            status=LibraryTransfer.Status.QUEUED,
            dispatch_attempted_at=attempted_at, dispatch_attempts=attempts,
        )

    @patch("transfer.tasks.run_library_transfer.delay")
    def test_dispatch_acquires_database_lease_and_only_publishes_once(self, enqueue):
        transfer = self.create_transfer()
        self.assertTrue(dispatch_library_transfer(transfer.pk))
        self.assertFalse(dispatch_library_transfer(transfer.pk))
        transfer.refresh_from_db()
        self.assertEqual(transfer.status, LibraryTransfer.Status.QUEUED)
        self.assertEqual(transfer.dispatch_attempts, 1)
        self.assertIsNotNone(transfer.dispatch_attempted_at)
        self.assertIsNotNone(transfer.dispatch_token)
        self.assertEqual(transfer.stage_detail, "Задача отправлена; ожидает подтверждения worker")
        enqueue.assert_called_once_with(str(transfer.pk), str(transfer.dispatch_token))

    @patch("transfer.tasks.run_library_transfer.delay", side_effect=RuntimeError("Redis unavailable"))
    def test_broker_failure_keeps_transfer_queued_for_automatic_retry(self, enqueue):
        transfer = self.create_transfer()
        self.assertFalse(dispatch_library_transfer(transfer.pk))
        transfer.refresh_from_db()
        self.assertEqual(transfer.status, LibraryTransfer.Status.QUEUED)
        self.assertEqual(transfer.dispatch_attempts, 1)
        self.assertIsNotNone(transfer.dispatch_attempted_at)
        self.assertIsNotNone(transfer.dispatch_token)
        self.assertIn("автоматический повтор", transfer.stage_detail)
        self.assertTrue(transfer.events.filter(event_type=LibraryTransferEvent.Type.DISPATCH_FAILED).exists())
        enqueue.assert_called_once_with(str(transfer.pk), str(transfer.dispatch_token))


    @patch("transfer.tasks.run_library_transfer.delay")
    def test_old_successful_dispatch_cannot_overwrite_a_newer_lease(self, enqueue):
        transfer = self.create_transfer()

        def rotate_lease(*_args):
            LibraryTransfer.objects.filter(pk=transfer.pk).update(
                dispatch_token=uuid.uuid4(),
                stage_detail="Новая попытка отправки",
            )

        enqueue.side_effect = rotate_lease
        self.assertTrue(dispatch_library_transfer(transfer.pk))

        transfer.refresh_from_db()
        self.assertEqual(transfer.stage_detail, "Новая попытка отправки")

    @patch("transfer.tasks.run_library_transfer.delay")
    def test_old_failed_dispatch_cannot_record_failure_for_a_newer_lease(self, enqueue):
        transfer = self.create_transfer()

        def rotate_lease_then_fail(*_args):
            LibraryTransfer.objects.filter(pk=transfer.pk).update(
                dispatch_token=uuid.uuid4(),
                stage_detail="Новая попытка отправки",
            )
            raise RuntimeError("late broker error")

        enqueue.side_effect = rotate_lease_then_fail
        self.assertFalse(dispatch_library_transfer(transfer.pk))

        transfer.refresh_from_db()
        self.assertEqual(transfer.stage_detail, "Новая попытка отправки")
        self.assertFalse(
            transfer.events.filter(
                event_type=LibraryTransferEvent.Type.DISPATCH_FAILED
            ).exists()
        )

    @patch(
        "transfer.services.library_transfer_dispatch.record_library_transfer_event",
        side_effect=RuntimeError("event store unavailable"),
    )
    @patch("transfer.tasks.run_library_transfer.delay", side_effect=RuntimeError("Redis unavailable"))
    def test_dispatch_failure_event_and_detail_are_atomic(self, enqueue, record_event):
        transfer = self.create_transfer()

        with self.assertRaisesMessage(RuntimeError, "event store unavailable"):
            dispatch_library_transfer(transfer.pk)

        transfer.refresh_from_db()
        self.assertEqual(transfer.stage_detail, "")
        self.assertFalse(transfer.events.exists())
        record_event.assert_called_once()

    @patch("transfer.tasks.run_library_transfer.delay")
    def test_dispatcher_retries_only_expired_dispatch_leases(self, enqueue):
        retryable = self.create_transfer(attempted_at=timezone.now() - timedelta(minutes=5), attempts=1)
        recent = self.create_transfer(attempted_at=timezone.now() - timedelta(seconds=30), attempts=1)
        fresh = self.create_transfer()
        result = dispatch_pending_library_transfers(retry_after_seconds=120)
        self.assertEqual(result, {"eligible": 2, "dispatched": 2, "failed": 0})
        retryable.refresh_from_db()
        recent.refresh_from_db()
        fresh.refresh_from_db()
        self.assertEqual(retryable.dispatch_attempts, 2)
        self.assertNotEqual(retryable.dispatch_token, None)
        self.assertEqual(recent.dispatch_attempts, 1)
        self.assertEqual(fresh.dispatch_attempts, 1)
        enqueue.assert_any_call(str(retryable.pk), str(retryable.dispatch_token))
        enqueue.assert_any_call(str(fresh.pk), str(fresh.dispatch_token))
        self.assertEqual(enqueue.call_count, 2)

    @patch("transfer.tasks.run_library_transfer.delay")
    def test_dry_run_does_not_claim_or_publish(self, enqueue):
        transfer = self.create_transfer()
        result = dispatch_pending_library_transfers(dry_run=True)
        transfer.refresh_from_db()
        self.assertEqual(result, {"eligible": 1, "dispatched": 0, "failed": 0})
        self.assertEqual(transfer.dispatch_attempts, 0)
        self.assertIsNone(transfer.dispatch_attempted_at)
        enqueue.assert_not_called()

    def test_non_positive_dispatch_settings_are_rejected(self):
        with self.assertRaises(ValueError):
            dispatch_pending_library_transfers(retry_after_seconds=0)
        with self.assertRaises(ValueError):
            dispatch_pending_library_transfers(batch_size=0)
