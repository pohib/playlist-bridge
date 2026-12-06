from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse


@override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class AdminConsoleSystemTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.staff = user_model.objects.create_user(
            username="system-staff", password="test-password", is_staff=True
        )
        self.superuser = user_model.objects.create_superuser(
            username="system-root", email="root@example.test", password="test-password"
        )

    def test_regular_staff_cannot_view_system_diagnostics(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("admin_console_system"))
        self.assertEqual(response.status_code, 403)

    def test_superuser_diagnostics_identify_active_database_backend(self):
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("admin_console_system"))
        self.assertEqual(response.status_code, 200)
        from django.db import connection

        expected_backend = {
            "postgresql": "PostgreSQL",
            "sqlite": "SQLite",
        }.get(connection.vendor, connection.vendor)
        self.assertEqual(response.context["database_backend"], expected_backend)
        self.assertEqual(
            response.context["database_backend_is_sqlite"],
            connection.vendor == "sqlite",
        )

    def test_provider_catalog_configuration_is_reported_without_exposing_credentials(self):
        with override_settings(
            SPOTIFY_CLIENT_ID="spotify-client-id",
            SPOTIFY_CLIENT_SECRET="spotify-client-secret",
            SOUNDCLOUD_CLIENT_ID="",
            SOUNDCLOUD_CLIENT_SECRET="",
        ):
            self.client.force_login(self.superuser)
            response = self.client.get(reverse("admin_console_system"))

        self.assertEqual(response.status_code, 200)
        integrations = {item["name"]: item for item in response.context["integrations"]}
        self.assertEqual(integrations["Spotify · поиск по каталогу"]["state_label"], "Реквизиты заданы")
        self.assertEqual(integrations["SoundCloud · поиск по каталогу"]["state_label"], "Не настроено")
        self.assertEqual(integrations["Яндекс Музыка"]["state_label"], "Вход через Device Flow")
        self.assertTrue(integrations["Яндекс Музыка"]["configured"])
        self.assertEqual(integrations["YouTube Music"]["state_label"], "Только ссылка")
        self.assertEqual(integrations["Apple Music"]["state_label"], "Только ссылка")
        self.assertNotContains(response, "spotify-client-secret")

    @patch("transfer.admin_console_views._system_check_celery_workers", return_value={
        "status": "warning", "label": "Celery workers", "detail": "Нет активных worker."
    })
    @patch("transfer.admin_console_views._system_check_celery_broker", return_value={
        "status": "ok", "label": "Celery broker", "detail": "Брокер доступен."
    })
    @patch("transfer.admin_console_views._system_check_cache", return_value={
        "status": "ok", "label": "Redis / кэш", "detail": "Кэш доступен."
    })
    @patch("transfer.admin_console_views._system_check_database", return_value={
        "status": "ok", "label": "База данных", "detail": "База доступна."
    })
    def test_superuser_can_view_system_diagnostics_without_secret_values(self, *_mocks):
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("admin_console_system"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "База данных")
        self.assertContains(response, "Spotify")
        self.assertContains(response, "SoundCloud")
        self.assertNotContains(response, "TOKEN_ENCRYPTION_KEY")
        self.assertNotContains(response, "root@example.test")

    @override_settings(
        DEBUG=False,
        SECURE_SSL_REDIRECT=True,
        SESSION_COOKIE_SECURE=True,
        CSRF_COOKIE_SECURE=True,
        SECURE_HSTS_SECONDS=31536000,
        SECURE_CONTENT_TYPE_NOSNIFF=True,
        X_FRAME_OPTIONS="DENY",
    )
    def test_deployment_security_diagnostics_report_hardened_configuration(self):
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("admin_console_system"), secure=True)

        self.assertEqual(response.status_code, 200)
        checks = {item["label"]: item for item in response.context["deployment_checks"]}
        self.assertEqual(len(checks), 7)
        self.assertTrue(all(item["status"] == "ok" for item in checks.values()))
        self.assertContains(response, "Secure cookie сессии")
        self.assertContains(response, "Secure cookie CSRF")
        self.assertContains(response, "HSTS")

    @override_settings(
        DEBUG=True,
        SECURE_SSL_REDIRECT=False,
        SESSION_COOKIE_SECURE=False,
        CSRF_COOKIE_SECURE=False,
        SECURE_HSTS_SECONDS=0,
        SECURE_CONTENT_TYPE_NOSNIFF=False,
        X_FRAME_OPTIONS="ALLOW",
    )
    def test_deployment_security_diagnostics_flag_weak_configuration(self):
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("admin_console_system"), secure=True)

        self.assertEqual(response.status_code, 200)
        checks = {item["label"]: item for item in response.context["deployment_checks"]}
        self.assertEqual(checks["DEBUG"]["status"], "error")
        self.assertTrue(all(
            checks[label]["status"] == "warning"
            for label in (
                "Принудительный HTTPS",
                "Secure cookie сессии",
                "Secure cookie CSRF",
                "HSTS",
                "Защита MIME-типа",
                "Защита от clickjacking",
            )
        ))

    def test_yandex_music_diagnostics_do_not_expose_oauth_token_values(self):
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("admin_console_system"))
        self.assertEqual(response.status_code, 200)
        yandex = next(item for item in response.context["integrations"] if item["name"] == "Яндекс Музыка")
        self.assertIn("Device Flow", yandex["state_label"])
        self.assertNotIn("access_token", yandex["detail"])
        self.assertNotIn("refresh_token", yandex["detail"])
        self.assertNotContains(response, "YANDEX_MUSIC_OAUTH_CLIENT_ID")
