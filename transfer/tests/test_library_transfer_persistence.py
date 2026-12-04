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
from transfer.services.library_transfer_persistence import (
    initialize_library_transfer_items,
    persist_library_transfer,
    record_library_transfer_match_result,
)


class LibraryTransferPersistenceTests(TestCase):
    def setUp(self):
        self.profile = LibraryProfile.objects.create(session_fingerprint="p" * 64)
        self.source = LibraryPlaylist.objects.create(
            profile=self.profile,
            title="Source mix",
            provider=LibraryPlaylist.Provider.VK,
        )
        self.first = LibraryTrack.objects.create(
            playlist=self.source,
            title="Matched",
            artist="Artist",
            position=0,
        )
        self.second = LibraryTrack.objects.create(
            playlist=self.source,
            title="Pending",
            artist="Artist",
            position=1,
        )

    def test_persists_transfer_history_without_creating_a_library_playlist(self):
        candidate = {"id": "candidate-2", "title": "Pending"}
        playlist_count = LibraryPlaylist.objects.count()
        review = persist_library_transfer(
            playlist=self.source,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            tracks=[self.first, self.second],
            matched={
                self.first.pk: {
                    "id": "remote-1",
                    "url": "https://open.spotify.com/track/remote-1",
                },
            },
            unmatched=[(self.second, [candidate])],
            target_id="remote-playlist",
            target_url="https://open.spotify.com/playlist/remote-playlist",
        )

        self.assertEqual(review.status, LibraryTransfer.Status.REVIEW)
        self.assertEqual(review.total, 2)
        self.assertEqual(review.matched, 1)
        self.assertEqual(review.items.count(), 2)
        matched_item, pending_item = list(review.items.order_by("position"))
        self.assertEqual(matched_item.status, LibraryTransferItem.Status.MATCHED)
        self.assertEqual(matched_item.target_external_id, "remote-1")
        self.assertEqual(pending_item.status, LibraryTransferItem.Status.PENDING)
        self.assertEqual(pending_item.candidates, [candidate])
        self.assertEqual(
            list(review.events.values_list("event_type", flat=True)),
            [LibraryTransferEvent.Type.REVIEW_REQUIRED],
        )
        self.assertIsNone(review.target_playlist)
        self.assertEqual(LibraryPlaylist.objects.count(), playlist_count)

    def test_matching_results_are_persisted_before_remote_publish(self):
        import uuid

        review = LibraryTransfer.objects.create(
            profile=self.profile, source_playlist=self.source,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            status=LibraryTransfer.Status.RUNNING, stage="matching",
            dispatch_token=uuid.uuid4(),
        )
        initialize_library_transfer_items(
            review=review, tracks=[self.first, self.second],
            dispatch_token=review.dispatch_token,
        )
        self.assertEqual(
            set(review.items.values_list("status", flat=True)),
            {LibraryTransferItem.Status.MATCHING},
        )

        record_library_transfer_match_result(
            review=review, track=self.first,
            outcome={"matched": {"id": "remote-1"}, "candidates": []},
            dispatch_token=review.dispatch_token,
        )
        record_library_transfer_match_result(
            review=review, track=self.second,
            outcome={"matched": None, "candidates": [{"id": "candidate-2"}]},
            dispatch_token=review.dispatch_token,
        )
        first = review.items.get(source_track=self.first)
        second = review.items.get(source_track=self.second)
        self.assertEqual(first.status, LibraryTransferItem.Status.FOUND)
        self.assertEqual(second.status, LibraryTransferItem.Status.PENDING)
        self.assertEqual(second.candidates, [{"id": "candidate-2"}])
        self.assertEqual(review.status, LibraryTransfer.Status.RUNNING)

    def test_incremental_result_is_rejected_after_dispatch_token_rotation(self):
        import uuid
        from transfer.services import TransferError

        review = LibraryTransfer.objects.create(
            profile=self.profile, source_playlist=self.source,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            status=LibraryTransfer.Status.RUNNING, stage="matching",
            dispatch_token=uuid.uuid4(),
        )
        initialize_library_transfer_items(
            review=review, tracks=[self.first],
            dispatch_token=review.dispatch_token,
        )
        stale_token = review.dispatch_token
        LibraryTransfer.objects.filter(pk=review.pk).update(dispatch_token=uuid.uuid4())
        with self.assertRaisesMessage(TransferError, "больше не активна"):
            record_library_transfer_match_result(
                review=review, track=self.first,
                outcome={"matched": None, "candidates": []},
                dispatch_token=stale_token,
            )
        self.assertEqual(
            review.items.get(source_track=self.first).status,
            LibraryTransferItem.Status.MATCHING,
        )

    def test_final_persistence_promotes_found_rows_only_after_publish_confirmation(self):
        import uuid

        review = LibraryTransfer.objects.create(
            profile=self.profile, source_playlist=self.source,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            status=LibraryTransfer.Status.RUNNING, stage="publishing",
            dispatch_token=uuid.uuid4(),
        )
        initialize_library_transfer_items(
            review=review, tracks=[self.first, self.second],
            dispatch_token=review.dispatch_token,
        )
        record_library_transfer_match_result(
            review=review, track=self.first,
            outcome={"matched": {"id": "remote-1", "url": ""}, "candidates": []},
            dispatch_token=review.dispatch_token,
        )
        record_library_transfer_match_result(
            review=review, track=self.second,
            outcome={"matched": None, "candidates": [{"id": "candidate-2"}]},
            dispatch_token=review.dispatch_token,
        )

        persisted = persist_library_transfer(
            playlist=self.source, target_provider=LibraryPlaylist.Provider.SPOTIFY,
            tracks=[self.first, self.second],
            matched={self.first.pk: {"id": "remote-1", "url": ""}},
            unmatched=[(self.second, [{"id": "candidate-2"}])],
            target_id="remote-playlist", target_url="",
            review=review, dispatch_token=review.dispatch_token,
        )

        self.assertEqual(persisted.items.count(), 2)
        self.assertEqual(
            persisted.items.get(source_track=self.first).status,
            LibraryTransferItem.Status.MATCHED,
        )
        self.assertEqual(
            persisted.items.get(source_track=self.second).status,
            LibraryTransferItem.Status.PENDING,
        )
        self.assertEqual(persisted.status, LibraryTransfer.Status.REVIEW)

    def test_persistence_records_completion_from_running_worker(self):
        review = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.source,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.RUNNING,
            stage="matching",
        )

        persisted = persist_library_transfer(
            playlist=self.source,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            tracks=[self.first],
            matched={self.first.pk: {"id": "remote-1", "url": ""}},
            unmatched=[],
            target_id="remote-playlist",
            target_url="",
            review=review,
        )

        self.assertEqual(persisted.status, LibraryTransfer.Status.COMPLETED)
        event = persisted.events.get()
        self.assertEqual(event.event_type, LibraryTransferEvent.Type.COMPLETED)
        self.assertEqual(event.from_status, LibraryTransfer.Status.RUNNING)
        self.assertEqual(event.to_status, LibraryTransfer.Status.COMPLETED)

    def test_stale_worker_cannot_persist_result_after_dispatch_token_rotation(self):
        import uuid

        from transfer.services import TransferError

        original_token = uuid.uuid4()
        review = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.source,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.RUNNING,
            stage="matching",
            dispatch_token=uuid.uuid4(),
        )
        with self.assertRaisesMessage(TransferError, "Попытка переноса устарела"):
            persist_library_transfer(
                playlist=self.source,
                target_provider=LibraryPlaylist.Provider.SPOTIFY,
                tracks=[self.first],
                matched={self.first.pk: {"id": "remote-1", "url": ""}},
                unmatched=[],
                target_id="remote-playlist",
                target_url="",
                review=review,
                dispatch_token=original_token,
            )

        review.refresh_from_db()
        self.assertEqual(review.status, LibraryTransfer.Status.RUNNING)
        self.assertEqual(review.provider_playlist_id, "")
        self.assertFalse(review.items.exists())
        self.assertFalse(review.events.exists())

    def test_persistence_rolls_back_transfer_when_review_items_fail(self):
        before = LibraryPlaylist.objects.count()
        with (
            patch(
                "transfer.services.library_transfer_persistence.LibraryTransferItem.objects.bulk_create",
                side_effect=RuntimeError("database write failed"),
            ),
            self.assertRaisesMessage(RuntimeError, "database write failed"),
        ):
            persist_library_transfer(
                playlist=self.source,
                target_provider=LibraryPlaylist.Provider.SPOTIFY,
                tracks=[self.first],
                matched={},
                unmatched=[(self.first, [])],
                target_id="",
                target_url="",
            )

        self.assertEqual(LibraryPlaylist.objects.count(), before)
        self.assertFalse(LibraryTransfer.objects.exists())
