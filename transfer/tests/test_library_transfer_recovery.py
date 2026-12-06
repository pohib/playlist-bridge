import uuid
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from transfer.models import (
    LibraryPlaylist,
    LibraryProfile,
    LibraryTransfer,
    LibraryTransferEvent,
    LibraryTransferOperation,
)
from transfer.services.library_transfer_dispatch import dispatch_pending_library_transfers
from transfer.services.library_transfer_recovery import recover_stale_library_transfers


class LibraryTransferRecoveryTests(TestCase):
    def setUp(self):
        self.profile = LibraryProfile.objects.create(
            session_fingerprint="library-recovery-" + "a" * 46,
        )
        self.playlist = LibraryPlaylist.objects.create(
            profile=self.profile,
            title="Recovery source",
            provider=LibraryPlaylist.Provider.VK,
        )

    def create_transfer(
        self,
        *,
        heartbeat_age=timedelta(hours=1),
        target_provider=LibraryPlaylist.Provider.SPOTIFY,
    ):
        return LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=target_provider,
            provider_playlist_id="",
            status=LibraryTransfer.Status.RUNNING,
            stage="matching",
            progress=42,
            heartbeat_at=timezone.now() - heartbeat_age if heartbeat_age else None,
            dispatch_token=uuid.uuid4(),
        )

    def create_operation(self, transfer, status, *, result=None):
        return LibraryTransferOperation.objects.create(
            transfer=transfer,
            operation_key="initial-publish",
            operation_type=LibraryTransferOperation.Type.INITIAL_PUBLISH,
            status=status,
            result=result or {},
        )

    @patch("transfer.tasks.run_library_transfer.delay")
    def test_stale_worker_without_external_operation_is_requeued_and_dispatched(
        self, enqueue
    ):
        transfer = self.create_transfer()
        old_token = transfer.dispatch_token

        recovery = recover_stale_library_transfers()
        dispatch = dispatch_pending_library_transfers()

        transfer.refresh_from_db()
        self.assertEqual(
            recovery,
            {"checked": 1, "requeued": 1, "blocked": 0, "skipped": 0},
        )
        self.assertEqual(dispatch["dispatched"], 1)
        self.assertEqual(transfer.status, LibraryTransfer.Status.QUEUED)
        self.assertEqual(transfer.progress, 0)
        self.assertIsNone(transfer.heartbeat_at)
        self.assertNotEqual(transfer.dispatch_token, old_token)
        self.assertEqual(
            list(transfer.events.values_list("event_type", flat=True)),
            [LibraryTransferEvent.Type.QUEUED],
        )
        enqueue.assert_called_once_with(str(transfer.pk), str(transfer.dispatch_token))

    def test_stale_worker_with_confirmed_publish_is_requeued_without_changing_journal(self):
        transfer = self.create_transfer()
        operation = self.create_operation(
            transfer,
            LibraryTransferOperation.Status.SUCCEEDED,
            result={"provider_result": "playlist-123", "stage": "provider_confirmed"},
        )

        result = recover_stale_library_transfers()

        transfer.refresh_from_db()
        operation.refresh_from_db()
        self.assertEqual(result["requeued"], 1)
        self.assertEqual(transfer.status, LibraryTransfer.Status.QUEUED)
        self.assertEqual(operation.status, LibraryTransferOperation.Status.SUCCEEDED)
        self.assertEqual(operation.result["provider_result"], "playlist-123")


    def test_confirmed_publish_with_valid_soundcloud_and_yandex_results_is_requeued(self):
        cases = (
            (
                LibraryPlaylist.Provider.SOUNDCLOUD,
                {"id": "soundcloud-playlist-123", "permalink_url": "https://soundcloud.com/user/sets/mix"},
            ),
            (
                LibraryPlaylist.Provider.YANDEX_MUSIC,
                ["12345", "https://music.yandex.ru/users/user/playlists/12345"],
            ),
        )
        transfers = []
        operations = []
        for provider, provider_result in cases:
            with self.subTest(provider=provider):
                transfer = self.create_transfer(target_provider=provider)
                operation = self.create_operation(
                    transfer,
                    LibraryTransferOperation.Status.SUCCEEDED,
                    result={"provider_result": provider_result, "stage": "provider_confirmed"},
                )
                transfers.append(transfer)
                operations.append(operation)

        result = recover_stale_library_transfers()

        self.assertEqual(result["checked"], len(cases))
        self.assertEqual(result["requeued"], len(cases))
        self.assertEqual(result["blocked"], 0)
        for transfer, operation, (_provider, provider_result) in zip(transfers, operations, cases):
            transfer.refresh_from_db()
            operation.refresh_from_db()
            self.assertEqual(transfer.status, LibraryTransfer.Status.QUEUED)
            self.assertEqual(operation.status, LibraryTransferOperation.Status.SUCCEEDED)
            self.assertEqual(operation.result["provider_result"], provider_result)

    def test_confirmed_publish_with_invalid_provider_result_is_blocked(self):
        cases = (
            (LibraryPlaylist.Provider.SPOTIFY, None),
            (LibraryPlaylist.Provider.SOUNDCLOUD, {"permalink_url": "https://soundcloud.com"}),
            (LibraryPlaylist.Provider.YANDEX_MUSIC, ["", "https://music.yandex.ru"]),
        )
        transfers = []
        for provider, provider_result in cases:
            with self.subTest(provider=provider):
                transfer = self.create_transfer(target_provider=provider)
                transfers.append(transfer)
                self.create_operation(
                    transfer,
                    LibraryTransferOperation.Status.SUCCEEDED,
                    result={"provider_result": provider_result},
                )

        result = recover_stale_library_transfers()

        self.assertEqual(result["checked"], len(cases))
        self.assertEqual(result["blocked"], len(cases))
        for transfer in transfers:
            transfer.refresh_from_db()
            self.assertEqual(transfer.status, LibraryTransfer.Status.RUNNING)

    def test_stale_worker_with_in_progress_publish_is_blocked(self):
        transfer = self.create_transfer()
        self.create_operation(transfer, LibraryTransferOperation.Status.IN_PROGRESS)

        result = recover_stale_library_transfers()

        transfer.refresh_from_db()
        self.assertEqual(result["blocked"], 1)
        self.assertEqual(transfer.status, LibraryTransfer.Status.RUNNING)

    def test_stale_worker_with_uncertain_publish_is_blocked(self):
        transfer = self.create_transfer()
        self.create_operation(transfer, LibraryTransferOperation.Status.UNCERTAIN)

        result = recover_stale_library_transfers()

        transfer.refresh_from_db()
        self.assertEqual(result["blocked"], 1)
        self.assertEqual(transfer.status, LibraryTransfer.Status.RUNNING)

    def test_fresh_worker_is_not_requeued(self):
        transfer = self.create_transfer(heartbeat_age=timedelta(seconds=30))

        result = recover_stale_library_transfers()

        transfer.refresh_from_db()
        self.assertEqual(result["checked"], 0)
        self.assertEqual(transfer.status, LibraryTransfer.Status.RUNNING)

    @patch(
        "transfer.services.library_transfer_recovery.record_library_transfer_event",
        side_effect=RuntimeError("event store unavailable"),
    )
    def test_event_failure_rolls_back_recovery(self, record_event):
        transfer = self.create_transfer()

        with self.assertRaisesMessage(RuntimeError, "event store unavailable"):
            recover_stale_library_transfers()

        transfer.refresh_from_db()
        self.assertEqual(transfer.status, LibraryTransfer.Status.RUNNING)
        self.assertEqual(transfer.progress, 42)
        record_event.assert_called_once()

    def test_invalid_recovery_limits_are_rejected(self):
        with self.assertRaises(ValueError):
            recover_stale_library_transfers(stale_after_seconds=0)
        with self.assertRaises(ValueError):
            recover_stale_library_transfers(batch_size=0)
