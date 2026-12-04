"""Tests for safe, read-only reconciliation of uncertain manual operations."""

from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase

from transfer.models import (
    LibraryPlaylist,
    LibraryProfile,
    LibraryTrack,
    LibraryTransfer,
    LibraryTransferEvent,
    LibraryTransferItem,
    LibraryTransferOperation,
    LibraryTransferOperationEvent,
)
from transfer.services.library_transfer_reconciliation import reconcile_uncertain_manual_match


class LibraryTransferReconciliationTests(TestCase):
    def setUp(self):
        owner_profile = LibraryProfile.objects.create(
            session_fingerprint="reconciliation-test-fingerprint",
        )
        playlist = LibraryPlaylist.objects.create(
            profile=owner_profile,
            title="Source playlist",
            provider=LibraryPlaylist.Provider.VK,
        )
        track = LibraryTrack.objects.create(
            playlist=playlist,
            title="Track",
            artist="Artist",
            external_id="source-track-id",
        )
        self.transfer = LibraryTransfer.objects.create(
            profile=owner_profile,
            source_playlist=playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="spotify-playlist-id",
            target_url="https://open.spotify.com/playlist/spotify-playlist-id",
            status=LibraryTransfer.Status.REVIEW,
            total=1,
            matched=0,
        )
        self.item = LibraryTransferItem.objects.create(
            transfer=self.transfer,
            source_track=track,
            position=0,
            status=LibraryTransferItem.Status.PENDING,
            candidates=[{
                "id": "spotify-track-id",
                "uri": "spotify:track:spotify-track-id",
                "title": "Track",
                "url": "https://open.spotify.com/track/spotify-track-id",
            }],
        )
        self.operation = LibraryTransferOperation.objects.create(
            transfer=self.transfer,
            item=self.item,
            operation_key=f"manual-match:{self.item.pk}",
            operation_type=LibraryTransferOperation.Type.MANUAL_MATCH,
            status=LibraryTransferOperation.Status.UNCERTAIN,
            result={
                "candidate_id": "spotify-track-id",
                "playlist_id": "spotify-playlist-id",
                "target_url": self.transfer.target_url,
                "created_by_operation": True,
                "stage": "provider_mutation_pending",
            },
        )

    def test_event_journals_reject_queryset_mutations(self):
        transfer_event = LibraryTransferEvent.objects.create(
            transfer=self.transfer,
            event_type=LibraryTransferEvent.Type.QUEUED,
            to_status=LibraryTransfer.Status.QUEUED,
            stage="queued",
        )
        operation_event = LibraryTransferOperationEvent.objects.create(
            operation=self.operation,
            event_type=LibraryTransferOperationEvent.Type.CREATED,
            to_status=LibraryTransferOperation.Status.UNCERTAIN,
            to_stage="provider_mutation_pending",
        )

        for queryset, event, field in (
            (LibraryTransferEvent.objects.filter(pk=transfer_event.pk), transfer_event, "stage"),
            (
                LibraryTransferOperationEvent.objects.filter(pk=operation_event.pk),
                operation_event,
                "to_stage",
            ),
        ):
            with (
                self.subTest(model=event._meta.label, operation="update"),
                self.assertRaises(ValidationError),
            ):
                queryset.update(**{field: "tampered"})
            with (
                self.subTest(model=event._meta.label, operation="delete"),
                self.assertRaises(ValidationError),
            ):
                queryset.delete()
            with (
                self.subTest(model=event._meta.label, operation="bulk_update"),
                self.assertRaises(ValidationError),
            ):
                setattr(event, field, "tampered")
                type(event).objects.bulk_update([event], [field])

        transfer_event.refresh_from_db()
        operation_event.refresh_from_db()
        self.assertEqual(transfer_event.stage, "queued")
        self.assertEqual(operation_event.to_stage, "provider_mutation_pending")

    @patch("transfer.services.library_transfer_reconciliation._fetch_provider_track_identities")
    def test_confirmed_remote_track_restores_local_match_without_replaying_mutation(self, fetch_tracks):
        fetch_tracks.return_value = {"spotify-track-id"}

        result = reconcile_uncertain_manual_match(self.operation.pk)

        self.assertEqual(result["outcome"], "confirmed_present")
        self.operation.refresh_from_db()
        self.item.refresh_from_db()
        self.transfer.refresh_from_db()
        self.assertEqual(self.operation.status, LibraryTransferOperation.Status.SUCCEEDED)
        transition = self.operation.events.get(
            event_type=LibraryTransferOperationEvent.Type.STATUS_CHANGED,
        )
        self.assertEqual(transition.from_status, LibraryTransferOperation.Status.UNCERTAIN)
        self.assertEqual(transition.to_status, LibraryTransferOperation.Status.SUCCEEDED)
        self.assertEqual(
            self.operation.result["stage"],
            "provider_confirmed_by_read_only_reconciliation",
        )
        self.assertEqual(self.item.status, LibraryTransferItem.Status.MATCHED)
        self.assertEqual(self.item.target_external_id, "spotify-track-id")
        self.assertEqual(self.transfer.matched, 1)
        fetch_tracks.assert_called_once_with(self.transfer, "spotify-playlist-id")

    @patch("transfer.services.library_transfer_reconciliation._fetch_provider_track_identities")
    def test_missing_remote_track_stays_uncertain_and_never_retries(self, fetch_tracks):
        fetch_tracks.return_value = set()

        result = reconcile_uncertain_manual_match(self.operation.pk)

        self.assertEqual(result["outcome"], "inconclusive")
        self.operation.refresh_from_db()
        self.item.refresh_from_db()
        self.assertEqual(self.operation.status, LibraryTransferOperation.Status.UNCERTAIN)
        self.assertEqual(self.item.status, LibraryTransferItem.Status.PENDING)
        self.assertEqual(self.transfer.items.count(), 1)
        fetch_tracks.assert_called_once()

    def test_operation_without_provider_checkpoint_is_not_sent_to_provider(self):
        self.operation.result = {"candidate_id": "spotify-track-id"}
        self.operation.save(update_fields=["result"])
        self.transfer.provider_playlist_id = ""
        self.transfer.save(update_fields=["provider_playlist_id"])

        with patch(
            "transfer.services.library_transfer_reconciliation._fetch_provider_track_identities"
        ) as fetch_tracks:
            result = reconcile_uncertain_manual_match(self.operation.pk)

        self.assertEqual(result["outcome"], "inconclusive")
        fetch_tracks.assert_not_called()
        self.operation.refresh_from_db()
        self.assertEqual(self.operation.status, LibraryTransferOperation.Status.UNCERTAIN)

    @patch("transfer.services.library_transfer_reconciliation.get_access_token")
    @patch("transfer.services.library_transfer_reconciliation.SpotifyClient")
    def test_spotify_snapshot_uses_only_playlist_read_endpoint(self, spotify_client, get_token):
        from transfer.services.library_transfer_reconciliation import (
            _fetch_provider_track_identities,
        )

        self.transfer.target_provider = LibraryPlaylist.Provider.SPOTIFY
        get_token.return_value = ("access-token", {})
        spotify_client.return_value.get_playlist_items.return_value = [
            {"item": {"id": "spotify-track-id"}},
            {"track": {"id": "another-track-id"}},
        ]

        identities = _fetch_provider_track_identities(
            self.transfer,
            "spotify-playlist-id",
        )

        self.assertEqual(identities, {"spotify-track-id", "another-track-id"})
        spotify_client.return_value.get_playlist_items.assert_called_once_with(
            "access-token",
            "spotify-playlist-id",
        )
        spotify_client.return_value.add_items.assert_not_called()
        spotify_client.return_value.create_playlist.assert_not_called()

    @patch("transfer.services.library_transfer_reconciliation.get_access_token")
    @patch("transfer.services.library_transfer_reconciliation.SoundCloudClient")
    def test_soundcloud_snapshot_uses_only_playlist_read_endpoint(self, soundcloud_client, get_token):
        from transfer.services.library_transfer_reconciliation import (
            _fetch_provider_track_identities,
        )

        self.transfer.target_provider = LibraryPlaylist.Provider.SOUNDCLOUD
        get_token.return_value = ("access-token", {})
        soundcloud_client.return_value.playlist_tracks.return_value = [
            {"id": 123},
            {"id": "456"},
        ]

        identities = _fetch_provider_track_identities(
            self.transfer,
            "soundcloud-playlist-id",
        )

        self.assertEqual(identities, {"123", "456"})
        soundcloud_client.return_value.playlist_tracks.assert_called_once_with(
            "access-token",
            "soundcloud-playlist-id",
        )
        soundcloud_client.return_value.update_playlist_tracks.assert_not_called()
        soundcloud_client.return_value.create_playlist.assert_not_called()

    @patch("transfer.services.library_transfer_reconciliation.load_payload")
    @patch("transfer.services.library_transfer_reconciliation.YandexMusicClient")
    def test_yandex_snapshot_matches_track_and_album_ids_without_mutation(
        self,
        yandex_client,
        load_payload_mock,
    ):
        from transfer.services.library_transfer_reconciliation import (
            _fetch_provider_track_identities,
        )

        self.transfer.target_provider = LibraryPlaylist.Provider.YANDEX_MUSIC
        load_payload_mock.return_value = (None, {"access_token": "yandex-access-token"})
        playlist_snapshot = object()
        yandex_client.return_value.get_playlist.return_value = playlist_snapshot
        yandex_client.return_value.playlist_tracks.return_value = [
            {"id": "track-1", "album_id": "album-1"},
            {"id": "track-2", "album_id": "album-2"},
        ]

        identities = _fetch_provider_track_identities(
            self.transfer,
            "yandex-playlist-id",
        )

        self.assertEqual(
            identities,
            {("track-1", "album-1"), ("track-2", "album-2")},
        )
        yandex_client.return_value.get_playlist.assert_called_once_with(
            yandex_client.return_value.account_uid,
            "yandex-playlist-id",
        )
        yandex_client.return_value.add_track.assert_not_called()
        yandex_client.return_value.add_tracks.assert_not_called()

    @patch("transfer.services.library_transfer_reconciliation._fetch_provider_track_identities")
    def test_existing_playlist_presence_is_not_mistaken_for_operation_success(self, fetch_tracks):
        self.operation.result = {
            **self.operation.result,
            "created_by_operation": False,
        }
        self.operation.save(update_fields=["result"])
        fetch_tracks.return_value = {"spotify-track-id"}

        result = reconcile_uncertain_manual_match(self.operation.pk)

        self.assertEqual(result["outcome"], "inconclusive")
        self.assertIn("нельзя доказать", result["message"])
        self.operation.refresh_from_db()
        self.item.refresh_from_db()
        self.assertEqual(self.operation.status, LibraryTransferOperation.Status.UNCERTAIN)
        self.assertEqual(self.item.status, LibraryTransferItem.Status.PENDING)

    def test_missing_saved_candidate_stops_before_provider_snapshot(self):
        self.item.candidates = []
        self.item.save(update_fields=["candidates"])

        from transfer.services.common import TransferError

        with (
            patch(
                "transfer.services.library_transfer_reconciliation._fetch_provider_track_identities"
            ) as fetch_tracks,
            self.assertRaises(TransferError),
        ):
            reconcile_uncertain_manual_match(self.operation.pk)

        fetch_tracks.assert_not_called()
        self.operation.refresh_from_db()
        self.item.refresh_from_db()
        self.assertEqual(self.operation.status, LibraryTransferOperation.Status.UNCERTAIN)
        self.assertEqual(self.item.status, LibraryTransferItem.Status.PENDING)

    def test_provider_snapshot_error_keeps_operation_uncertain(self):
        from transfer.services.common import TransferError

        with (
            patch(
                "transfer.services.library_transfer_reconciliation._fetch_provider_track_identities",
                side_effect=TransferError("provider unavailable"),
            ),
            self.assertRaisesRegex(TransferError, "Не удалось получить полный"),
        ):
            reconcile_uncertain_manual_match(self.operation.pk)

        self.operation.refresh_from_db()
        self.item.refresh_from_db()
        self.transfer.refresh_from_db()
        self.assertEqual(self.operation.status, LibraryTransferOperation.Status.UNCERTAIN)
        self.assertEqual(self.item.status, LibraryTransferItem.Status.PENDING)
        self.assertEqual(self.transfer.matched, 0)

    def test_operation_status_change_during_snapshot_prevents_local_recovery(self):
        from transfer.services.common import TransferError

        def change_status_then_return_snapshot(*_args):
            LibraryTransferOperation.objects.filter(pk=self.operation.pk).update(
                status=LibraryTransferOperation.Status.SUCCEEDED,
            )
            return {"spotify-track-id"}

        with (
            patch(
                "transfer.services.library_transfer_reconciliation._fetch_provider_track_identities",
                side_effect=change_status_then_return_snapshot,
            ),
            self.assertRaisesRegex(TransferError, "Статус операции изменился"),
        ):
            reconcile_uncertain_manual_match(self.operation.pk)

        self.operation.refresh_from_db()
        self.item.refresh_from_db()
        self.transfer.refresh_from_db()
        self.assertEqual(self.operation.status, LibraryTransferOperation.Status.SUCCEEDED)
        self.assertEqual(self.item.status, LibraryTransferItem.Status.PENDING)
        self.assertEqual(self.transfer.matched, 0)

    def test_operation_result_change_during_snapshot_prevents_stale_recovery(self):
        from transfer.services.common import TransferError

        def change_result_then_return_snapshot(*_args):
            LibraryTransferOperation.objects.filter(pk=self.operation.pk).update(
                result={
                    **self.operation.result,
                    "candidate_id": "replacement-track-id",
                },
            )
            return {"spotify-track-id"}

        with (
            patch(
                "transfer.services.library_transfer_reconciliation._fetch_provider_track_identities",
                side_effect=change_result_then_return_snapshot,
            ),
            self.assertRaisesRegex(TransferError, "Контрольные данные операции изменились"),
        ):
            reconcile_uncertain_manual_match(self.operation.pk)

        self.operation.refresh_from_db()
        self.item.refresh_from_db()
        self.assertEqual(self.operation.status, LibraryTransferOperation.Status.UNCERTAIN)
        self.assertEqual(self.operation.result["candidate_id"], "replacement-track-id")
        self.assertEqual(self.item.status, LibraryTransferItem.Status.PENDING)

    def test_candidate_change_during_snapshot_prevents_stale_recovery(self):
        from transfer.services.common import TransferError

        def change_candidates_then_return_snapshot(*_args):
            LibraryTransferItem.objects.filter(pk=self.item.pk).update(
                candidates=[{"id": "replacement-track-id"}],
            )
            return {"spotify-track-id"}

        with (
            patch(
                "transfer.services.library_transfer_reconciliation._fetch_provider_track_identities",
                side_effect=change_candidates_then_return_snapshot,
            ),
            self.assertRaisesRegex(TransferError, "Сохранённый вариант композиции изменился"),
        ):
            reconcile_uncertain_manual_match(self.operation.pk)

        self.operation.refresh_from_db()
        self.item.refresh_from_db()
        self.assertEqual(self.operation.status, LibraryTransferOperation.Status.UNCERTAIN)
        self.assertEqual(self.item.candidates, [{"id": "replacement-track-id"}])
        self.assertEqual(self.item.status, LibraryTransferItem.Status.PENDING)

    @patch("transfer.services.library_transfer_reconciliation._fetch_provider_track_identities")
    def test_already_matched_item_only_repairs_transfer_checkpoint(self, fetch_tracks):
        self.item.status = LibraryTransferItem.Status.MATCHED
        self.item.target_external_id = "spotify-track-id"
        self.item.save(update_fields=["status", "target_external_id"])
        self.transfer.provider_playlist_id = ""
        self.transfer.target_url = ""
        self.transfer.save(update_fields=["provider_playlist_id", "target_url"])
        fetch_tracks.return_value = {"spotify-track-id"}

        result = reconcile_uncertain_manual_match(self.operation.pk)

        self.assertEqual(result["outcome"], "confirmed_present")
        self.item.refresh_from_db()
        self.transfer.refresh_from_db()
        self.operation.refresh_from_db()
        self.assertEqual(self.item.status, LibraryTransferItem.Status.MATCHED)
        self.assertEqual(self.transfer.provider_playlist_id, "spotify-playlist-id")
        self.assertEqual(
            self.transfer.target_url,
            "https://open.spotify.com/playlist/spotify-playlist-id",
        )
        self.assertEqual(self.operation.status, LibraryTransferOperation.Status.SUCCEEDED)

