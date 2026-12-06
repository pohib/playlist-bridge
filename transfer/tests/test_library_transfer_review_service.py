from unittest.mock import Mock

from django.test import TestCase

from transfer.models import (
    LibraryPlaylist,
    LibraryProfile,
    LibraryTrack,
    LibraryTransfer,
    LibraryTransferEvent,
    LibraryTransferItem,
    LibraryTransferOperation,
)
from transfer.services import TransferError
from transfer.services.library_transfer_review import (
    select_transfer_candidate,
    skip_all_pending_transfer_items,
    skip_transfer_item,
)


class LibraryTransferReviewServiceTests(TestCase):
    def setUp(self):
        self.profile = LibraryProfile.objects.create(session_fingerprint="v" * 64)
        self.other_profile = LibraryProfile.objects.create(session_fingerprint="w" * 64)
        self.source = LibraryPlaylist.objects.create(
            profile=self.profile,
            title="Source",
            provider=LibraryPlaylist.Provider.VK,
        )
        self.target = LibraryPlaylist.objects.create(
            profile=self.profile,
            title="Target",
            provider=LibraryPlaylist.Provider.SPOTIFY,
        )
        self.track = LibraryTrack.objects.create(
            playlist=self.source,
            title="Track",
            artist="Artist",
            duration_ms=120000,
            position=0,
        )
        self.review = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.source,
            target_playlist=self.target,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            total=1,
        )
        self.item = LibraryTransferItem.objects.create(
            transfer=self.review,
            source_track=self.track,
            position=0,
            candidates=[{
                "id": "A" * 22,
                "uri": "spotify:track:" + "A" * 22,
                "title": "Track",
                "url": "https://open.spotify.com/track/" + "A" * 22,
            }],
        )
        self.spotify = Mock()
        self.spotify.create_playlist.return_value = "new-playlist"
        self.safe_url = lambda value, provider: (
            value if isinstance(value, str) and value.startswith("https://") else ""
        )

    def _select(self, *, profile=None, candidate_id=None, spotify=None):
        return select_transfer_candidate(
            profile=profile or self.profile,
            transfer_id=self.review.pk,
            item_id=self.item.pk,
            candidate_id=candidate_id or "A" * 22,
            spotify_access=lambda: (spotify or self.spotify, "token"),
            soundcloud_access=Mock(),
            safe_candidate_url=self.safe_url,
        )

    def test_manual_actions_are_blocked_until_automatic_matching_finishes(self):
        self.review.status = LibraryTransfer.Status.RUNNING
        self.review.save(update_fields=["status"])

        with self.assertRaisesMessage(TransferError, "после завершения автоматического поиска"):
            self._select()
        with self.assertRaisesMessage(TransferError, "после завершения автоматического поиска"):
            skip_transfer_item(
                profile=self.profile,
                transfer_id=self.review.pk,
                item_id=self.item.pk,
            )

        self.spotify.create_playlist.assert_not_called()
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, LibraryTransferItem.Status.PENDING)

    def test_selection_updates_provider_and_local_review_state(self):
        review, item, candidate = self._select()

        self.assertEqual(candidate["id"], "A" * 22)
        self.assertEqual(review.provider_playlist_id, "new-playlist")
        self.assertEqual(review.matched, 1)
        self.assertEqual(item.status, LibraryTransferItem.Status.MATCHED)
        self.assertEqual(item.target_external_id, "A" * 22)
        self.assertEqual(review.status, LibraryTransfer.Status.COMPLETED)
        self.assertEqual(review.stage, "completed")
        self.assertEqual(
            list(review.events.values_list("event_type", flat=True)),
            [
                LibraryTransferEvent.Type.TRACK_MATCHED,
                LibraryTransferEvent.Type.COMPLETED,
            ],
        )
        self.spotify.create_playlist.assert_called_once_with("token", "Source")
        self.spotify.add_items.assert_called_once_with(
            "token",
            "new-playlist",
            ["spotify:track:" + "A" * 22],
        )
        self.assertFalse(self.target.tracks.exists())


    def test_uncertain_provider_mutation_is_never_replayed(self):
        self.spotify.add_items.side_effect = TransferError("provider timeout")

        with self.assertRaisesMessage(TransferError, "provider timeout"):
            self._select()

        operation = LibraryTransferOperation.objects.get(
            transfer=self.review,
            operation_key=f"manual-match:{self.item.pk}",
        )
        self.assertEqual(operation.status, LibraryTransferOperation.Status.UNCERTAIN)
        self.assertEqual(self.spotify.create_playlist.call_count, 1)
        self.assertEqual(self.spotify.add_items.call_count, 1)

        with self.assertRaisesMessage(TransferError, "Повторная отправка заблокирована"):
            self._select()

        self.assertEqual(self.spotify.create_playlist.call_count, 1)
        self.assertEqual(self.spotify.add_items.call_count, 1)
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, LibraryTransferItem.Status.PENDING)

    def test_confirmed_provider_operation_can_finish_local_persistence_without_replay(self):
        from unittest.mock import patch

        from transfer.services import library_transfer_review as review_service

        persist_match = review_service._persist_selected_match
        calls = 0

        def fail_once(**kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("local database unavailable")
            return persist_match(**kwargs)

        with patch(
            "transfer.services.library_transfer_review._persist_selected_match",
            side_effect=fail_once,
        ):
            with self.assertRaisesMessage(RuntimeError, "local database unavailable"):
                self._select()

            operation = LibraryTransferOperation.objects.get(
                transfer=self.review,
                operation_key=f"manual-match:{self.item.pk}",
            )
            self.assertEqual(operation.status, LibraryTransferOperation.Status.SUCCEEDED)

            review, item, _candidate = self._select()

        self.assertEqual(item.status, LibraryTransferItem.Status.MATCHED)
        self.assertEqual(review.provider_playlist_id, "new-playlist")
        self.spotify.create_playlist.assert_called_once_with("token", "Source")
        self.spotify.add_items.assert_called_once()

    def test_selection_rejects_another_profiles_transfer(self):
        with self.assertRaises(TransferError):
            self._select(profile=self.other_profile)

        self.spotify.create_playlist.assert_not_called()
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, LibraryTransferItem.Status.PENDING)

    def test_selection_rejects_candidate_not_returned_by_search(self):
        with self.assertRaises(TransferError):
            self._select(candidate_id="not-a-candidate")

        self.spotify.create_playlist.assert_not_called()
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, LibraryTransferItem.Status.PENDING)

    def test_selection_rejects_later_pending_item(self):
        self.item.position = 1
        self.item.save(update_fields=["position"])
        earlier_track = LibraryTrack.objects.create(
            playlist=self.source,
            title="Earlier",
            artist="Artist",
            position=1,
        )
        LibraryTransferItem.objects.create(
            transfer=self.review,
            source_track=earlier_track,
            position=0,
        )

        with self.assertRaises(TransferError):
            self._select()

        self.spotify.create_playlist.assert_not_called()

    def test_skip_marks_last_item_and_completes_review(self):
        review, item = skip_transfer_item(
            profile=self.profile,
            transfer_id=self.review.pk,
            item_id=self.item.pk,
        )

        self.assertEqual(item.status, LibraryTransferItem.Status.SKIPPED)
        self.assertEqual(review.skipped, 1)
        self.assertEqual(review.status, LibraryTransfer.Status.COMPLETED)
        self.assertEqual(review.stage, "completed")
        self.assertEqual(
            list(review.events.values_list("event_type", flat=True)),
            [
                LibraryTransferEvent.Type.TRACK_SKIPPED,
                LibraryTransferEvent.Type.COMPLETED,
            ],
        )
        self.assertIsNotNone(review.completed_at)

    def test_skip_rejects_another_profiles_transfer(self):
        with self.assertRaises(TransferError):
            skip_transfer_item(
                profile=self.other_profile,
                transfer_id=self.review.pk,
                item_id=self.item.pk,
            )

        self.item.refresh_from_db()
        self.assertEqual(self.item.status, LibraryTransferItem.Status.PENDING)


    def test_skip_all_marks_every_pending_item_and_completes_review(self):
        second_track = LibraryTrack.objects.create(
            playlist=self.source, title="Second track", artist="Artist",
            duration_ms=130000, position=1,
        )
        LibraryTransferItem.objects.create(
            transfer=self.review, source_track=second_track, position=1,
        )
        review, items = skip_all_pending_transfer_items(
            profile=self.profile, transfer_id=self.review.pk,
        )
        self.assertEqual(len(items), 2)
        self.assertEqual(
            list(review.items.order_by("position").values_list("status", flat=True)),
            [LibraryTransferItem.Status.SKIPPED, LibraryTransferItem.Status.SKIPPED],
        )
        self.assertEqual(review.skipped, 2)
        self.assertEqual(review.status, LibraryTransfer.Status.COMPLETED)
        self.assertEqual(review.progress, 100)
        self.assertIsNotNone(review.completed_at)
        self.assertEqual(
            list(review.events.values_list("event_type", flat=True)),
            [
                LibraryTransferEvent.Type.TRACK_SKIPPED,
                LibraryTransferEvent.Type.TRACK_SKIPPED,
                LibraryTransferEvent.Type.COMPLETED,
            ],
        )

    def test_skip_all_is_rejected_before_review_or_for_another_profile(self):
        self.review.status = LibraryTransfer.Status.RUNNING
        self.review.save(update_fields=["status"])
        with self.assertRaisesMessage(TransferError, "после завершения автоматического поиска"):
            skip_all_pending_transfer_items(profile=self.profile, transfer_id=self.review.pk)
        with self.assertRaises(TransferError):
            skip_all_pending_transfer_items(profile=self.other_profile, transfer_id=self.review.pk)
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, LibraryTransferItem.Status.PENDING)
