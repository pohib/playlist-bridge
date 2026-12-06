from unittest.mock import patch

from django.test import Client, TestCase
from django.urls import reverse

from transfer.models import TransferJob


class TransferApiHttpOwnershipTests(TestCase):
    def _create_job(self, *, fingerprint, status=TransferJob.Status.QUEUED, result=None):
        return TransferJob.objects.create(
            session_fingerprint=fingerprint,
            source_url="https://vk.com/music/playlist/10_20",
            status=status,
            result=result or {},
        )

    @patch("transfer.api.transfer_views.get_session_fingerprint", return_value="session-owner")
    def test_detail_is_available_to_owning_session_and_is_not_cacheable(self, _fingerprint):
        job = self._create_job(fingerprint="session-owner")

        response = self.client.get(
            reverse("api_transfer_detail", args=[job.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["job"]["id"], str(job.pk))
        self.assertIn("no-store", response["Cache-Control"])
        self.assertNotIn("session_fingerprint", response.json()["job"])

    @patch("transfer.api.transfer_views.get_session_fingerprint", return_value="different-session")
    def test_detail_hides_job_from_another_session(self, _fingerprint):
        job = self._create_job(fingerprint="original-session")

        response = self.client.get(
            reverse("api_transfer_detail", args=[job.pk])
        )

        self.assertEqual(response.status_code, 404)
        self.assertNotIn(str(job.pk), response.content.decode())

    @patch("transfer.api.transfer_views.get_session_fingerprint", return_value="session-owner")
    def test_report_is_available_only_after_success(self, _fingerprint):
        pending = self._create_job(fingerprint="session-owner")
        succeeded = self._create_job(
            fingerprint="session-owner",
            status=TransferJob.Status.SUCCEEDED,
            result={"report": [{"status": "matched"}]},
        )

        pending_response = self.client.get(
            reverse("api_transfer_report", args=[pending.pk])
        )
        report_response = self.client.get(
            reverse("api_transfer_report", args=[succeeded.pk])
        )

        self.assertEqual(pending_response.status_code, 409)
        self.assertEqual(report_response.status_code, 200)
        self.assertEqual(report_response.json()["report"], [{"status": "matched"}])
        self.assertIn("no-store", report_response["Cache-Control"])

    def test_transfer_api_enforces_http_methods(self):
        job = self._create_job(fingerprint="method-session")

        self.assertEqual(
            self.client.get(reverse("api_create_transfer")).status_code,
            405,
        )
        self.assertEqual(
            self.client.post(reverse("api_transfer_detail", args=[job.pk])).status_code,
            405,
        )
        self.assertEqual(
            self.client.post(reverse("api_transfer_report", args=[job.pk])).status_code,
            405,
        )

    def test_transfer_creation_requires_csrf_token(self):
        csrf_client = Client(enforce_csrf_checks=True)

        response = csrf_client.post(
            reverse("api_create_transfer"),
            data='{"source_url":"https://vk.com/music/playlist/10_20"}',
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(TransferJob.objects.exists())
