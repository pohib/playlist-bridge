from unittest.mock import Mock

from django.test import TestCase

from transfer.models import (
    LibraryPlaylist,
    LibraryProfile,
    LibraryTrack,
    LibraryTransfer,
    LibraryTransferItem,
    LibraryTransferOperation,
)
from transfer.services import TransferError
from transfer.services.library_transfer_creation import create_library_transfer


class LibraryTransferCreationServiceTests(TestCase):
    def setUp(self):
        self.profile = LibraryProfile.objects.create(session_fingerprint="f" * 64)
        self.playlist = LibraryPlaylist.objects.create(
            profile=self.profile,
            title="Source mix",
            provider=LibraryPlaylist.Provider.VK,
        )
        self.first = LibraryTrack.objects.create(
            playlist=self.playlist,
            title="Matched track",
            artist="Artist",
            duration_ms=180000,
            position=0,
        )
        self.second = LibraryTrack.objects.create(
            playlist=self.playlist,
            title="Review track",
            artist="Artist",
            duration_ms=190000,
            position=1,
        )
        self.safe_url = lambda value, provider: (
            value if isinstance(value, str) and value.startswith("https://") else ""
        )

    def test_spotify_transfer_persists_matched_and_pending_items(self):
        client = Mock()
        client.search.side_effect = [
            [{
                "id": "A" * 22,
                "uri": "spotify:track:" + "A" * 22,
                "name": "Matched track",
                "artists": [{"name": "Artist"}],
                "duration_ms": 180000,
                "external_urls": {
                    "spotify": "https://open.spotify.com/track/" + "A" * 22,
                },
            }],
            [],
        ]
        client.create_playlist.return_value = "B" * 22
        progress = Mock()

        review, matched, unmatched = create_library_transfer(
            playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            tracks=[self.first, self.second],
            client=client,
            token="access-token",
            safe_candidate_url=self.safe_url,
            progress_callback=progress,
        )

        matching_details = [
            call.args[2]
            for call in progress.call_args_list
            if call.args[0] == "matching"
        ]
        self.assertIn("Проверено 1 из 2: Artist — Matched track", matching_details)
        self.assertEqual(len(matched), 1)
        self.assertEqual(len(unmatched), 1)
        self.assertEqual(review.status, LibraryTransfer.Status.REVIEW)
        self.assertEqual(review.total, 2)
        self.assertEqual(review.matched, 1)
        items = list(review.items.order_by("position"))
        self.assertEqual(
            [item.status for item in items],
            [
                LibraryTransferItem.Status.MATCHED,
                LibraryTransferItem.Status.PENDING,
            ],
        )
        self.assertEqual(items[0].target_external_id, "A" * 22)
        self.assertIsNone(review.target_playlist)
        self.assertEqual(LibraryPlaylist.objects.filter(profile=self.profile).count(), 1)
        client.create_playlist.assert_called_once_with("access-token", "Source mix")
        client.add_items.assert_called_once_with(
            "access-token",
            "B" * 22,
            ["spotify:track:" + "A" * 22],
        )


    def test_stale_worker_cannot_start_initial_publish_after_lease_rotation(self):
        import uuid

        client = Mock()
        client.search.return_value = [{
            "id": "A" * 22,
            "uri": "spotify:track:" + "A" * 22,
            "name": "Matched track",
            "artists": [{"name": "Artist"}],
            "duration_ms": 180000,
            "external_urls": {"spotify": "https://open.spotify.com/track/" + "A" * 22},
        }]
        client.create_playlist.return_value = "B" * 22
        review = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.RUNNING,
            stage="matching",
            dispatch_token=uuid.uuid4(),
        )

        with self.assertRaisesMessage(TransferError, "Попытка переноса устарела"):
            create_library_transfer(
                playlist=self.playlist,
                target_provider=LibraryPlaylist.Provider.SPOTIFY,
                tracks=[self.first],
                client=client,
                token="access-token",
                safe_candidate_url=self.safe_url,
                review=review,
                dispatch_token=uuid.uuid4(),
            )

        client.create_playlist.assert_not_called()
        self.assertFalse(LibraryTransferOperation.objects.filter(transfer=review).exists())

    def test_initial_spotify_publish_records_uncertain_remote_mutation(self):
        client = Mock()
        client.search.return_value = [{
            "id": "A" * 22,
            "uri": "spotify:track:" + "A" * 22,
            "name": "Matched track",
            "artists": [{"name": "Artist"}],
            "duration_ms": 180000,
            "external_urls": {"spotify": "https://open.spotify.com/track/" + "A" * 22},
        }]
        client.create_playlist.return_value = "B" * 22
        client.add_items.side_effect = TransferError("provider timeout")
        review = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.RUNNING,
            stage="publishing",
        )

        with self.assertRaisesMessage(TransferError, "provider timeout"):
            create_library_transfer(
                playlist=self.playlist,
                target_provider=LibraryPlaylist.Provider.SPOTIFY,
                tracks=[self.first],
                client=client,
                token="access-token",
                safe_candidate_url=self.safe_url,
                review=review,
            )

        operation = LibraryTransferOperation.objects.get(
            transfer=review,
            operation_key="initial-publish",
        )
        self.assertEqual(operation.operation_type, LibraryTransferOperation.Type.INITIAL_PUBLISH)
        self.assertEqual(operation.status, LibraryTransferOperation.Status.UNCERTAIN)
        client.create_playlist.assert_called_once()
        client.add_items.assert_called_once()
        self.assertEqual(list(review.items.values_list("status", flat=True)), [LibraryTransferItem.Status.FOUND])

    def test_successful_initial_publish_is_journaled(self):
        client = Mock()
        client.search.return_value = [{
            "id": "A" * 22,
            "uri": "spotify:track:" + "A" * 22,
            "name": "Matched track",
            "artists": [{"name": "Artist"}],
            "duration_ms": 180000,
            "external_urls": {"spotify": "https://open.spotify.com/track/" + "A" * 22},
        }]
        client.create_playlist.return_value = "B" * 22
        review = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.RUNNING,
            stage="publishing",
        )

        persisted, _matched, _unmatched = create_library_transfer(
            playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            tracks=[self.first],
            client=client,
            token="access-token",
            safe_candidate_url=self.safe_url,
            review=review,
        )

        operation = LibraryTransferOperation.objects.get(
            transfer=review,
            operation_key="initial-publish",
        )
        self.assertEqual(persisted.status, LibraryTransfer.Status.COMPLETED)
        self.assertEqual(operation.status, LibraryTransferOperation.Status.SUCCEEDED)
        self.assertEqual(operation.result["target_playlist_id"], "B" * 22)


    def test_confirmed_initial_publish_resumes_local_persistence_without_provider_replay(self):
        client = Mock()
        client.search.return_value = [{
            "id": "C" * 22,
            "uri": "spotify:track:" + "C" * 22,
            "name": "Matched track",
            "artists": [{"name": "Artist"}],
            "duration_ms": 180000,
            "external_urls": {"spotify": "https://open.spotify.com/track/" + "A" * 22},
        }]
        review = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.RUNNING,
            stage="publishing",
        )
        operation = LibraryTransferOperation.objects.create(
            transfer=review,
            operation_key="initial-publish",
            operation_type=LibraryTransferOperation.Type.INITIAL_PUBLISH,
            status=LibraryTransferOperation.Status.SUCCEEDED,
            result={
                "provider": LibraryPlaylist.Provider.SPOTIFY,
                "intended_track_ids": ["spotify:track:" + "A" * 22],
                "provider_result": "B" * 22,
                "target_playlist_id": "B" * 22,
                "matching_snapshot": {
                    str(self.first.pk): {
                        "matched": {
                            "id": "A" * 22,
                            "uri": "spotify:track:" + "A" * 22,
                            "url": "https://open.spotify.com/track/" + "C" * 22,
                        },
                        "candidates": [],
                    }
                },
                "stage": "provider_confirmed",
            },
        )

        persisted, _matched, _unmatched = create_library_transfer(
            playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            tracks=[self.first],
            client=client,
            token="access-token",
            safe_candidate_url=self.safe_url,
            review=review,
        )

        self.assertEqual(persisted.status, LibraryTransfer.Status.COMPLETED)
        self.assertEqual(persisted.provider_playlist_id, "B" * 22)
        restored_item = persisted.items.get(source_track=self.first)
        self.assertEqual(restored_item.status, LibraryTransferItem.Status.MATCHED)
        self.assertEqual(restored_item.target_external_id, "A" * 22)
        operation.refresh_from_db()
        self.assertEqual(operation.status, LibraryTransferOperation.Status.SUCCEEDED)
        client.create_playlist.assert_not_called()
        client.add_items.assert_not_called()

    def test_confirmed_publish_rejects_malformed_matching_snapshots(self):
        malformed_snapshots = (
            {
                str(self.first.pk): {
                    "matched": "not-an-object",
                    "candidates": [],
                }
            },
            {
                str(self.first.pk): {
                    "matched": {
                        "id": "A" * 22,
                        "uri": "spotify:track:" + "B" * 22,
                        "url": "",
                    },
                    "candidates": [],
                }
            },
            {
                str(self.first.pk): {
                    "matched": None,
                    "candidates": {"not": "a-list"},
                }
            },
            {
                str(self.first.pk): {
                    "matched": None,
                    "candidates": ["not-an-object"],
                }
            },
        )
        for snapshot in malformed_snapshots:
            with self.subTest(snapshot=snapshot):
                review = LibraryTransfer.objects.create(
                    profile=self.profile,
                    source_playlist=self.playlist,
                    target_provider=LibraryPlaylist.Provider.SPOTIFY,
                    provider_playlist_id="",
                    status=LibraryTransfer.Status.RUNNING,
                    stage="publishing",
                )
                LibraryTransferOperation.objects.create(
                    transfer=review,
                    operation_key="initial-publish",
                    operation_type=LibraryTransferOperation.Type.INITIAL_PUBLISH,
                    status=LibraryTransferOperation.Status.SUCCEEDED,
                    result={
                        "provider": LibraryPlaylist.Provider.SPOTIFY,
                        "intended_track_ids": [],
                        "provider_result": "B" * 22,
                        "matching_snapshot": snapshot,
                    },
                )
                client = Mock()
                client.search.return_value = [{
                    "id": "A" * 22,
                    "uri": "spotify:track:" + "A" * 22,
                    "name": "Matched track",
                    "artists": [{"name": "Artist"}],
                    "duration_ms": 180000,
                    "external_urls": {
                        "spotify": "https://open.spotify.com/track/" + "A" * 22,
                    },
                }]

                with self.assertRaises(TransferError):
                    create_library_transfer(
                        playlist=self.playlist,
                        target_provider=LibraryPlaylist.Provider.SPOTIFY,
                        tracks=[self.first],
                        client=client,
                        token="access-token",
                        safe_candidate_url=self.safe_url,
                        review=review,
                    )

                client.create_playlist.assert_not_called()
                client.add_items.assert_not_called()

    def test_confirmed_soundcloud_publish_restores_original_track_mapping(self):
        review = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SOUNDCLOUD,
            provider_playlist_id="",
            status=LibraryTransfer.Status.RUNNING,
            stage="publishing",
        )
        LibraryTransferOperation.objects.create(
            transfer=review,
            operation_key="initial-publish",
            operation_type=LibraryTransferOperation.Type.INITIAL_PUBLISH,
            status=LibraryTransferOperation.Status.SUCCEEDED,
            result={
                "provider": LibraryPlaylist.Provider.SOUNDCLOUD,
                "intended_track_ids": ["123456789"],
                "provider_result": {
                    "id": "987654321",
                    "permalink_url": "https://soundcloud.com/user/sets/mix",
                },
                "matching_snapshot": {
                    str(self.first.pk): {
                        "matched": {
                            "id": "123456789",
                            "url": "https://soundcloud.com/artist/original-track",
                        },
                        "candidates": [],
                    }
                },
            },
        )
        client = Mock()
        client.search_tracks.return_value = [{
            "id": "222222222",
            "title": "Matched track",
            "metadata_artist": "Artist",
            "duration": 180000,
            "permalink_url": "https://soundcloud.com/artist/new-search-result",
        }]

        from unittest.mock import patch

        with patch(
            "transfer.services.library_transfer_matching.score_candidate",
            return_value=0.99,
        ):
            persisted, matched, unmatched = create_library_transfer(
                playlist=self.playlist,
                target_provider=LibraryPlaylist.Provider.SOUNDCLOUD,
                tracks=[self.first],
                client=client,
                token="access-token",
                safe_candidate_url=self.safe_url,
                review=review,
            )

        self.assertEqual(persisted.provider_playlist_id, "987654321")
        self.assertEqual(matched[self.first.pk]["id"], "123456789")
        self.assertEqual(unmatched, [])
        self.assertEqual(
            persisted.items.get(source_track=self.first).target_external_id,
            "123456789",
        )
        client.create_playlist.assert_not_called()

    def test_confirmed_yandex_publish_restores_original_track_mapping(self):
        review = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.YANDEX_MUSIC,
            provider_playlist_id="",
            status=LibraryTransfer.Status.RUNNING,
            stage="publishing",
        )
        LibraryTransferOperation.objects.create(
            transfer=review,
            operation_key="initial-publish",
            operation_type=LibraryTransferOperation.Type.INITIAL_PUBLISH,
            status=LibraryTransferOperation.Status.SUCCEEDED,
            result={
                "provider": LibraryPlaylist.Provider.YANDEX_MUSIC,
                "intended_track_ids": ["9001"],
                "provider_result": [
                    "123",
                    "https://music.yandex.ru/users/user/playlists/123",
                ],
                "matching_snapshot": {
                    str(self.first.pk): {
                        "matched": {
                            "id": "9001",
                            "album_id": "8001",
                            "url": "https://music.yandex.ru/album/8001/track/9001",
                        },
                        "candidates": [],
                    }
                },
            },
        )
        client = Mock()
        client.search_tracks.return_value = [{
            "id": "9002",
            "album_id": "8002",
            "title": "Matched track",
            "artists": ["Artist"],
            "duration_ms": 180000,
            "url": "https://music.yandex.ru/album/8002/track/9002",
        }]

        from unittest.mock import patch

        with patch(
            "transfer.services.library_transfer_matching.score_candidate",
            return_value=0.99,
        ):
            persisted, matched, unmatched = create_library_transfer(
                playlist=self.playlist,
                target_provider=LibraryPlaylist.Provider.YANDEX_MUSIC,
                tracks=[self.first],
                client=client,
                token=None,
                safe_candidate_url=self.safe_url,
                review=review,
            )

        self.assertEqual(persisted.provider_playlist_id, "123")
        self.assertEqual(matched[self.first.pk]["id"], "9001")
        self.assertEqual(unmatched, [])
        self.assertEqual(
            persisted.items.get(source_track=self.first).target_external_id,
            "9001",
        )
        client.create_playlist.assert_not_called()
        client.add_tracks.assert_not_called()

    def test_confirmed_legacy_publish_without_snapshot_is_blocked(self):
        review = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.RUNNING,
            stage="publishing",
        )
        LibraryTransferOperation.objects.create(
            transfer=review,
            operation_key="initial-publish",
            operation_type=LibraryTransferOperation.Type.INITIAL_PUBLISH,
            status=LibraryTransferOperation.Status.SUCCEEDED,
            result={
                "provider": LibraryPlaylist.Provider.SPOTIFY,
                "intended_track_ids": ["spotify:track:" + "A" * 22],
                "provider_result": "B" * 22,
            },
        )
        client = Mock()
        client.search.return_value = [{
            "id": "A" * 22,
            "uri": "spotify:track:" + "A" * 22,
            "name": "Matched track",
            "artists": [{"name": "Artist"}],
            "duration_ms": 180000,
            "external_urls": {
                "spotify": "https://open.spotify.com/track/" + "A" * 22,
            },
        }]

        with self.assertRaisesMessage(TransferError, "снимка сопоставлений"):
            create_library_transfer(
                playlist=self.playlist,
                target_provider=LibraryPlaylist.Provider.SPOTIFY,
                tracks=[self.first],
                client=client,
                token="access-token",
                safe_candidate_url=self.safe_url,
                review=review,
            )

        client.create_playlist.assert_not_called()
        client.add_items.assert_not_called()

    def test_uncertain_initial_publish_is_not_replayed(self):
        client = Mock()
        client.search.return_value = [{
            "id": "A" * 22,
            "uri": "spotify:track:" + "A" * 22,
            "name": "Matched track",
            "artists": [{"name": "Artist"}],
            "duration_ms": 180000,
            "external_urls": {"spotify": "https://open.spotify.com/track/" + "A" * 22},
        }]
        review = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.RUNNING,
            stage="publishing",
        )
        LibraryTransferOperation.objects.create(
            transfer=review,
            operation_key="initial-publish",
            operation_type=LibraryTransferOperation.Type.INITIAL_PUBLISH,
            status=LibraryTransferOperation.Status.UNCERTAIN,
            result={"stage": "playlist_created", "target_playlist_id": "B" * 22},
        )

        with self.assertRaisesMessage(TransferError, "повторная отправка заблокирована"):
            create_library_transfer(
                playlist=self.playlist,
                target_provider=LibraryPlaylist.Provider.SPOTIFY,
                tracks=[self.first],
                client=client,
                token="access-token",
                safe_candidate_url=self.safe_url,
                review=review,
            )

        client.create_playlist.assert_not_called()
        client.add_items.assert_not_called()
        self.assertEqual(
            list(review.items.values_list("status", flat=True)),
            [LibraryTransferItem.Status.FOUND],
        )

    def test_soundcloud_transfer_without_matches_does_not_create_remote_playlist(self):
        client = Mock()
        client.search_tracks.return_value = []

        review, matched, unmatched = create_library_transfer(
            playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SOUNDCLOUD,
            tracks=[self.first],
            client=client,
            token="access-token",
            safe_candidate_url=self.safe_url,
        )

        self.assertEqual(matched, {})
        self.assertEqual(len(unmatched), 1)
        self.assertEqual(review.status, LibraryTransfer.Status.REVIEW)
        self.assertEqual(review.provider_playlist_id, "")
        self.assertEqual(review.items.get().status, LibraryTransferItem.Status.PENDING)
        client.create_playlist.assert_not_called()

    def test_yandex_transfer_persists_matches_after_batch_insert(self):
        client = Mock()
        client.search_tracks.return_value = [{
            "id": "9001",
            "album_id": "8001",
            "title": "Matched track",
            "artists": ["Artist"],
            "duration_ms": 180000,
            "url": "https://music.yandex.ru/album/8001/track/9001",
        }]
        client.create_playlist.return_value = {"id": "123", "url": "https://music.yandex.ru/users/1/playlists/123"}

        from unittest.mock import patch

        with patch(
            "transfer.services.library_transfer_matching.score_candidate",
            return_value=0.99,
        ):
            review, matched, unmatched = create_library_transfer(
                playlist=self.playlist,
                target_provider=LibraryPlaylist.Provider.YANDEX_MUSIC,
                tracks=[self.first],
                client=client,
                token=None,
                safe_candidate_url=self.safe_url,
            )

        self.assertEqual(len(matched), 1)
        self.assertEqual(unmatched, [])
        self.assertEqual(review.status, LibraryTransfer.Status.COMPLETED)
        self.assertIsNone(review.target_playlist)
        self.assertEqual(LibraryPlaylist.objects.filter(profile=self.profile).count(), 1)
        client.add_tracks.assert_called_once_with(
            "123", [{"id": "9001", "album_id": "8001"}],
        )
        client.add_track.assert_not_called()

    def test_yandex_partial_batch_failure_does_not_issue_unjournaled_delete(self):
        client = Mock()
        client.search_tracks.return_value = [{
            "id": "9001",
            "album_id": "8001",
            "title": "Matched track",
            "artists": ["Artist"],
            "duration_ms": 180000,
            "url": "https://music.yandex.ru/album/8001/track/9001",
        }]
        client.create_playlist.return_value = {
            "id": "123",
            "url": "https://music.yandex.ru/users/1/playlists/123",
        }
        client.add_tracks.side_effect = TransferError("batch failed")

        from unittest.mock import patch

        with (
            patch(
                "transfer.services.library_transfer_matching.score_candidate",
                return_value=0.99,
            ),
            self.assertRaisesMessage(TransferError, "batch failed"),
        ):
            create_library_transfer(
                playlist=self.playlist,
                target_provider=LibraryPlaylist.Provider.YANDEX_MUSIC,
                tracks=[self.first],
                client=client,
                token=None,
                safe_candidate_url=self.safe_url,
            )

        client.delete_playlist.assert_not_called()
        transfer = LibraryTransfer.objects.get(source_playlist=self.playlist)
        operation = LibraryTransferOperation.objects.get(
            transfer=transfer,
            operation_key="initial-publish",
        )
        self.assertEqual(operation.status, LibraryTransferOperation.Status.UNCERTAIN)
        self.assertEqual(operation.result["target_playlist_id"], "123")
        self.assertEqual(
            LibraryPlaylist.objects.filter(
                profile=self.profile,
                provider=LibraryPlaylist.Provider.YANDEX_MUSIC,
            ).count(),
            0,
        )

    def test_unknown_provider_is_rejected_without_persistence(self):
        before = LibraryPlaylist.objects.count()

        with self.assertRaises(TransferError):
            create_library_transfer(
                playlist=self.playlist,
                target_provider="unknown",
                tracks=[self.first],
                client=Mock(),
                token="access-token",
                safe_candidate_url=self.safe_url,
            )

        self.assertEqual(LibraryPlaylist.objects.count(), before)
        self.assertFalse(LibraryTransfer.objects.exists())
