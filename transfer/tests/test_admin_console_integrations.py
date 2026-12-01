from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from transfer.models import AdminAuditEvent, ProviderIntegrationEvent, TransferJob
from transfer.services.integration_event_recorder import (
    classify_integration_error,
    record_transfer_failure,
    record_worker_failure,
    sanitize_integration_message,
)


@override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class AdminConsoleIntegrationEventTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.staff = user_model.objects.create_user(
            username="integration-staff", password="test-password", is_staff=True
        )
        self.superuser = user_model.objects.create_superuser(
            username="integration-root", email="root@example.test", password="test-password"
        )
        self.job = TransferJob.objects.create(
            session_fingerprint="integration-event-fingerprint",
            source_url="https://vk.com/music/playlist/1_2",
        )

    def test_staff_cannot_view_integration_diagnostics(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("admin_console_integrations"))
        self.assertEqual(response.status_code, 403)

    def test_superuser_can_filter_integration_events(self):
        ProviderIntegrationEvent.objects.create(
            provider=ProviderIntegrationEvent.Provider.SPOTIFY,
            operation="run_transfer",
            category=ProviderIntegrationEvent.Category.AUTH,
            message="Spotify authorization failed",
            transfer_job=self.job,
        )
        ProviderIntegrationEvent.objects.create(
            provider=ProviderIntegrationEvent.Provider.VK,
            operation="run_transfer",
            category=ProviderIntegrationEvent.Category.NETWORK,
            message="VK connection timed out",
            transfer_job=self.job,
        )
        self.client.force_login(self.superuser)

        response = self.client.get(
            reverse("admin_console_integrations"),
            {"provider": "spotify", "category": "auth"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["page"].paginator.count, 1)
        self.assertEqual(response.context["page"].object_list[0].provider, "spotify")
        self.assertContains(response, "Spotify authorization failed")
        self.assertNotContains(response, "VK connection timed out")

    def test_superuser_can_filter_integration_events_by_severity_and_http_status(self):
        ProviderIntegrationEvent.objects.create(
            provider=ProviderIntegrationEvent.Provider.SPOTIFY,
            operation="search",
            category=ProviderIntegrationEvent.Category.AUTH,
            severity=ProviderIntegrationEvent.Severity.ERROR,
            status_code=401,
            message="Spotify authorization rejected",
        )
        ProviderIntegrationEvent.objects.create(
            provider=ProviderIntegrationEvent.Provider.VK,
            operation="audio_search",
            category=ProviderIntegrationEvent.Category.RATE_LIMIT,
            severity=ProviderIntegrationEvent.Severity.WARNING,
            status_code=429,
            message="VK rate limit reached",
        )
        self.client.force_login(self.superuser)

        response = self.client.get(reverse("admin_console_integrations"), {
            "severity": "warning",
            "status_code": "429",
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["page"].paginator.count, 1)
        event = response.context["page"].object_list[0]
        self.assertEqual(event.provider, ProviderIntegrationEvent.Provider.VK)
        self.assertEqual(event.status_code, 429)
        self.assertEqual(response.context["severity"], "warning")
        self.assertEqual(response.context["status_code"], "429")
        self.assertNotContains(response, "Spotify authorization rejected")

    def test_integration_filter_ignores_out_of_range_http_status(self):
        ProviderIntegrationEvent.objects.create(
            provider=ProviderIntegrationEvent.Provider.VK,
            operation="audio_search",
            category=ProviderIntegrationEvent.Category.NETWORK,
            message="VK timed out",
        )
        self.client.force_login(self.superuser)

        response = self.client.get(reverse("admin_console_integrations"), {
            "status_code": "999",
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["page"].paginator.count, 1)
        self.assertEqual(response.context["status_code"], "")

    def test_integration_event_view_redacts_legacy_secret_values(self):
        ProviderIntegrationEvent.objects.create(
            provider=ProviderIntegrationEvent.Provider.VK,
            operation="audio_stream",
            category=ProviderIntegrationEvent.Category.AUTH,
            message=(
                "VK request failed: Authorization: Bearer legacy-bearer-secret "
                "access_token=legacy-access-secret "
                "https://api.vk.com/method?refresh_token=legacy-refresh-secret"
            ),
        )
        self.client.force_login(self.superuser)

        response = self.client.get(reverse("admin_console_integrations"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "VK request failed")
        self.assertContains(response, "[скрыто]")
        self.assertNotContains(response, "legacy-bearer-secret")
        self.assertNotContains(response, "legacy-access-secret")
        self.assertNotContains(response, "legacy-refresh-secret")

    def test_integration_event_summary_is_global_not_filter_dependent(self):
        ProviderIntegrationEvent.objects.create(
            provider=ProviderIntegrationEvent.Provider.SPOTIFY,
            operation="run_transfer",
            category=ProviderIntegrationEvent.Category.AUTH,
            message="Spotify authorization failed",
        )
        ProviderIntegrationEvent.objects.create(
            provider=ProviderIntegrationEvent.Provider.VK,
            operation="run_transfer",
            category=ProviderIntegrationEvent.Category.NETWORK,
            message="VK connection timed out",
        )
        self.client.force_login(self.superuser)
        response = self.client.get(
            reverse("admin_console_integrations"), {"provider": "spotify"}
        )
        self.assertEqual(response.context["summary"]["total"], 2)
        self.assertEqual(response.context["summary"]["spotify"], 1)
        self.assertEqual(response.context["summary"]["vk"], 1)

    def test_provider_activity_summary_shows_latest_recorded_status_per_service(self):
        ProviderIntegrationEvent.objects.create(
            provider=ProviderIntegrationEvent.Provider.SPOTIFY,
            operation="search_catalog",
            category=ProviderIntegrationEvent.Category.PROVIDER,
            severity=ProviderIntegrationEvent.Severity.ERROR,
            message="Spotify returned an error access_token=provider-secret",
        )
        ProviderIntegrationEvent.objects.create(
            provider=ProviderIntegrationEvent.Provider.VK,
            operation="audio_search_failed",
            category=ProviderIntegrationEvent.Category.NETWORK,
            severity=ProviderIntegrationEvent.Severity.ERROR,
            message="VK request timed out",
        )
        ProviderIntegrationEvent.objects.create(
            provider=ProviderIntegrationEvent.Provider.VK,
            operation="audio_search",
            category=ProviderIntegrationEvent.Category.UNKNOWN,
            severity=ProviderIntegrationEvent.Severity.INFO,
            message="VK request completed",
        )
        self.client.force_login(self.superuser)

        response = self.client.get(reverse("admin_console_integrations"))

        self.assertEqual(response.status_code, 200)
        health = {
            item["value"]: item for item in response.context["provider_health"]
        }
        self.assertEqual(health["spotify"]["total"], 1)
        self.assertEqual(health["spotify"]["errors_24h"], 1)
        self.assertEqual(health["spotify"]["latest_severity"], "error")
        self.assertEqual(health["spotify"]["latest_operation"], "search_catalog")
        self.assertEqual(health["spotify"]["latest_error_operation"], "search_catalog")
        self.assertIn("[скрыто]", health["spotify"]["latest_error_message"])
        self.assertNotIn("provider-secret", health["spotify"]["latest_error_message"])
        self.assertEqual(health["vk"]["latest_severity"], "info")
        self.assertEqual(health["vk"]["latest_operation"], "audio_search")
        self.assertEqual(health["vk"]["latest_error_operation"], "audio_search_failed")
        self.assertEqual(health["vk"]["latest_error_message"], "VK request timed out")
        self.assertIsNotNone(health["vk"]["latest_error_at"])
        self.assertEqual(health["soundcloud"]["total"], 0)
        self.assertIsNone(health["soundcloud"]["latest_at"])
        self.assertContains(response, "Активность сервисов")
        self.assertContains(response, "не активная проверка доступности API")
        self.assertContains(response, "Последняя ошибка")
        self.assertContains(response, "audio_search_failed")
        self.assertNotContains(response, "provider-secret")

    def test_failure_recorder_redacts_secrets_and_classifies_provider(self):
        error = RuntimeError(
            "Spotify API failed: Authorization: Bearer very-secret-token "
            "access_token=second-secret https://api.spotify.test/path?client_secret=url-secret"
        )
        event = record_transfer_failure(job=self.job, error=error)

        self.assertIsNotNone(event)
        self.assertEqual(event.provider, ProviderIntegrationEvent.Provider.SPOTIFY)
        self.assertEqual(event.category, ProviderIntegrationEvent.Category.AUTH)
        self.assertNotIn("very-secret-token", event.message)
        self.assertNotIn("second-secret", event.message)
        self.assertNotIn("url-secret", event.message)
        self.assertIn("[скрыто]", event.message)
        self.assertIn("[параметры скрыты]", event.message)

    def test_worker_failure_is_recorded_with_sanitized_message(self):
        event = record_worker_failure(
            job_id=self.job.pk,
            error=RuntimeError("Redis connection failed with password=worker-secret"),
            operation="dispatch_transfer_job",
        )

        self.assertEqual(event.category, ProviderIntegrationEvent.Category.WORKER)
        self.assertEqual(event.provider, ProviderIntegrationEvent.Provider.TRANSFER)
        self.assertEqual(event.transfer_job_id, self.job.pk)
        self.assertNotIn("worker-secret", event.message)

    def test_message_sanitizer_redacts_json_credential_values(self):
        safe = sanitize_integration_message(
            '{"access_token": "json-access-secret", "client_secret": "json-client-secret"}'
        )
        self.assertNotIn("json-access-secret", safe)
        self.assertNotIn("json-client-secret", safe)
        self.assertIn("[скрыто]", safe)

    def test_network_errors_are_classified(self):
        error = TimeoutError("Spotify request timed out")
        self.assertEqual(
            classify_integration_error(error),
            ProviderIntegrationEvent.Category.NETWORK,
        )

    def test_message_sanitizer_removes_bearer_and_query_credentials(self):
        safe = sanitize_integration_message(
            "Authorization: Bearer bearer-secret https://vk.com/api?access_token=query-secret"
        )
        self.assertNotIn("bearer-secret", safe)
        self.assertNotIn("query-secret", safe)

    def test_malformed_date_filters_do_not_break_integration_diagnostics(self):
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("admin_console_integrations"), {
            "date_from": "2026-99-99", "date_to": "not-a-date",
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["page"].paginator.count, 0)

    def test_integration_filter_rejects_reversed_date_range(self):
        ProviderIntegrationEvent.objects.create(
            provider=ProviderIntegrationEvent.Provider.SPOTIFY,
            operation="run_transfer",
            category=ProviderIntegrationEvent.Category.AUTH,
            message="Must not be returned",
        )
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("admin_console_integrations"), {
            "date_from": "2026-11-29", "date_to": "2026-11-01",
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["page"].paginator.count, 0)
        self.assertEqual(response.context["date_from"], "2026-11-29")
        self.assertEqual(response.context["date_to"], "2026-11-01")

    def test_audit_filter_rejects_reversed_date_range_and_clears_invalid_dates(self):
        AdminAuditEvent.objects.create(actor=self.superuser, action="test.audit")
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("admin_console_audit"), {
            "date_from": "2026-11-29", "date_to": "2026-11-01",
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["page"].paginator.count, 0)
        self.assertEqual(response.context["date_from"], "2026-11-29")
        self.assertEqual(response.context["date_to"], "2026-11-01")

        invalid = self.client.get(reverse("admin_console_audit"), {
            "date_from": "2026-99-99", "date_to": "invalid",
        })
        self.assertEqual(invalid.status_code, 200)
        self.assertEqual(invalid.context["date_from"], "")
        self.assertEqual(invalid.context["date_to"], "")
