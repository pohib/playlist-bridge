import json
import uuid
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from django.test import RequestFactory, TestCase
from django.utils import timezone

from transfer.library_transfer_review_views import transfer_status_api
from transfer.models import (
    LibraryPlaylist,
    LibraryProfile,
    LibraryTrack,
    LibraryTransfer,
    LibraryTransferItem,
)


class LibraryTransferLiveStatusApiTests(TestCase):
    def setUp(self):
        self.profile = LibraryProfile.objects.create(session_fingerprint="live-api-" + "x" * 55)
        self.playlist = LibraryPlaylist.objects.create(
            profile=self.profile,
            title="Live source",
            provider=LibraryPlaylist.Provider.VK,
        )
        self.tracks = [
            LibraryTrack.objects.create(
                playlist=self.playlist,
                title=f"Track {index}",
                artist="Artist",
                position=index,
            )
            for index in range(3)
        ]
        self.transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            status=LibraryTransfer.Status.RUNNING,
            stage="matching",
            total=3,
            dispatch_token=uuid.uuid4(),
        )
        for position, (track, status) in enumerate(zip(
            self.tracks,
            (
                LibraryTransferItem.Status.MATCHING,
                LibraryTransferItem.Status.FOUND,
                LibraryTransferItem.Status.PENDING,
            ),
        )):
            LibraryTransferItem.objects.create(
                transfer=self.transfer,
                source_track=track,
                position=position,
                status=status,
            )

    def test_transfer_review_live_updates_use_csp_compatible_external_script(self):
        template_path = (
            Path(__file__).resolve().parents[1]
            / "templates/transfer/transfer_review.html"
        )
        script_path = (
            Path(__file__).resolve().parents[1]
            / "static/transfer/js/transfer-review-live.js"
        )
        template = template_path.read_text(encoding="utf-8")
        script = script_path.read_text(encoding="utf-8")

        self.assertIn("transfer/js/transfer-review-live.js", template)
        self.assertNotIn("<script>\n", template)
        self.assertIn("const poll = async () =>", script)
        self.assertIn('cache: "no-store"', script)
        self.assertIn("forceFullSnapshot", script)

    def test_running_status_api_exposes_incremental_rows_and_separate_counts(self):
        request = RequestFactory().get("/api/transfers/status/")
        with patch(
            "transfer.library_transfer_review_views._profile",
            return_value=self.profile,
        ):
            response = transfer_status_api(request, self.transfer.pk)

        payload = json.loads(response.content)
        self.assertEqual(payload["status"], LibraryTransfer.Status.RUNNING)
        self.assertEqual(payload["matching"], 1)
        self.assertEqual(payload["found"], 1)
        self.assertEqual(payload["matched"], 0)
        self.assertEqual(payload["pending"], 1)
        self.assertEqual(
            [item["status"] for item in payload["items"]],
            ["matching", "found", "pending"],
        )
        self.assertIsNone(payload["first_pending_id"])

    def test_running_status_api_includes_rows_at_the_cursor_timestamp(self):
        cursor = self.transfer.items.order_by("-updated_at").values_list(
            "updated_at", flat=True
        ).first()
        item = self.transfer.items.get(source_track=self.tracks[1])
        LibraryTransferItem.objects.filter(pk=item.pk).update(updated_at=cursor)

        request = RequestFactory().get(
            "/api/transfers/status/",
            {"items_since": cursor.isoformat()},
        )
        with patch(
            "transfer.library_transfer_review_views._profile",
            return_value=self.profile,
        ):
            response = transfer_status_api(request, self.transfer.pk)

        payload = json.loads(response.content)
        self.assertIn(str(item.pk), [row["id"] for row in payload["items"]])

    def test_running_status_api_disables_response_caching(self):
        request = RequestFactory().get("/api/transfers/status/")
        with patch(
            "transfer.library_transfer_review_views._profile",
            return_value=self.profile,
        ):
            response = transfer_status_api(request, self.transfer.pk)

        self.assertIn("no-store", response["Cache-Control"])
        self.assertIn("private", response["Cache-Control"])

    def test_running_status_api_returns_only_items_changed_since_cursor(self):
        request = RequestFactory().get("/api/transfers/status/")
        with patch(
            "transfer.library_transfer_review_views._profile",
            return_value=self.profile,
        ):
            initial = json.loads(transfer_status_api(request, self.transfer.pk).content)

        cursor = initial["items_cursor"]
        self.assertTrue(cursor)
        later = timezone.now() + timedelta(seconds=1)
        LibraryTransferItem.objects.filter(
            transfer=self.transfer,
            source_track=self.tracks[1],
        ).update(updated_at=later)

        delta_request = RequestFactory().get(
            "/api/transfers/status/",
            {"items_since": cursor},
        )
        with patch(
            "transfer.library_transfer_review_views._profile",
            return_value=self.profile,
        ):
            delta = json.loads(transfer_status_api(delta_request, self.transfer.pk).content)

        changed_id = str(self.transfer.items.get(source_track=self.tracks[1]).pk)
        self.assertIn(changed_id, [item["id"] for item in delta["items"]])
        self.assertLessEqual(len(delta["items"]), 2)
        self.assertTrue(delta["items_cursor"])


    def test_review_template_exposes_bulk_skip_action_and_updates_it_from_live_state(self):
        template_path = Path(__file__).resolve().parents[1] / "templates/transfer/transfer_review.html"
        script_path = Path(__file__).resolve().parents[1] / "static/transfer/js/transfer-review-live.js"
        template = template_path.read_text(encoding="utf-8")
        script = script_path.read_text(encoding="utf-8")
        self.assertIn("skip_all_transfer_items", template)
        self.assertIn("transfer-skip-all-form", template)
        self.assertIn('data.status !== "review" || !data.pending', script)
        self.assertIn("window.confirm", script)
