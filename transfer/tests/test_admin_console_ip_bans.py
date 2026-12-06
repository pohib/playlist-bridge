from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from transfer.models import AdminAuditEvent, UserIPBan


@override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class AdminConsoleIPBanRegistryTests(TestCase):
    def setUp(self):
        self.user_model = get_user_model()
        self.staff = self.user_model.objects.create_user(
            username="ip-registry-staff", password="test-password", is_staff=True
        )
        self.root = self.user_model.objects.create_superuser(
            username="ip-registry-root", email="root@example.test", password="test-password"
        )

    def test_registry_is_superuser_only(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(reverse("admin_console_ip_bans")).status_code, 403)
        self.client.force_login(self.root)
        self.assertEqual(self.client.get(reverse("admin_console_ip_bans")).status_code, 200)

    def test_registry_filters_active_expired_and_revoked_bans(self):
        active = UserIPBan.objects.create(
            ip_address="203.0.113.1", reason="Активная", created_by=self.root
        )
        expired = UserIPBan.objects.create(
            ip_address="203.0.113.2", reason="Истекшая", created_by=self.root,
            expires_at=timezone.now() - timedelta(hours=1),
        )
        revoked = UserIPBan.objects.create(
            ip_address="203.0.113.3", reason="Снятая", created_by=self.root,
            revoked_at=timezone.now(), revoked_by=self.root,
        )
        self.client.force_login(self.root)
        for status, expected in (
            ("active", active), ("expired", expired), ("revoked", revoked),
        ):
            response = self.client.get(reverse("admin_console_ip_bans"), {"status": status})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(list(response.context["page"].object_list), [expected])

    def test_registry_searches_ip_reason_and_creator(self):
        ban = UserIPBan.objects.create(
            ip_address="198.51.100.77", reason="Подозрительная активность", created_by=self.root
        )
        self.client.force_login(self.root)
        response = self.client.get(reverse("admin_console_ip_bans"), {"q": "198.51.100.77"})
        self.assertEqual(response.context["page"].paginator.count, 1)
        self.assertEqual(response.context["page"].object_list[0], ban)

    def test_create_ip_ban_validates_input_and_audits(self):
        self.client.force_login(self.root)
        invalid = self.client.post(reverse("admin_console_create_ip_ban"), {
            "ip_address": "not-an-ip", "reason": "Тест",
        })
        self.assertEqual(invalid.status_code, 302)
        self.assertFalse(UserIPBan.objects.exists())
        response = self.client.post(reverse("admin_console_create_ip_ban"), {
            "ip_address": "203.0.113.25", "reason": "Подозрительная активность",
            "duration_hours": "24",
        })
        self.assertEqual(response.status_code, 302)
        ban = UserIPBan.objects.get(ip_address="203.0.113.25")
        self.assertEqual(ban.created_by, self.root)
        self.assertGreater(ban.expires_at, timezone.now())
        event = AdminAuditEvent.objects.get(
            actor=self.root, action="security.ip_banned", target_id=str(ban.pk)
        )
        self.assertIsNone(event.metadata["before"])
        self.assertEqual(event.metadata["after"]["ip_address"], "203.0.113.25")
        self.assertEqual(event.metadata["after"]["reason"], "Подозрительная активность")
        self.assertTrue(event.metadata["after"]["active"])
        self.assertEqual(event.metadata["after"]["created_by_id"], self.root.pk)

    def test_revoke_ip_ban_records_actor_and_timestamp(self):
        ban = UserIPBan.objects.create(
            ip_address="203.0.113.55", reason="Тест", created_by=self.root
        )
        self.client.force_login(self.root)
        response = self.client.post(
            reverse("admin_console_revoke_ip_ban_global", args=[ban.pk])
        )
        self.assertEqual(response.status_code, 302)
        ban.refresh_from_db()
        self.assertEqual(ban.revoked_by, self.root)
        self.assertIsNotNone(ban.revoked_at)
        event = AdminAuditEvent.objects.get(
            actor=self.root, action="security.ip_ban_revoked", target_id=str(ban.pk)
        )
        self.assertTrue(event.metadata["before"]["active"])
        self.assertFalse(event.metadata["after"]["active"])
        self.assertEqual(event.metadata["before"]["reason"], "Тест")
        self.assertEqual(event.metadata["after"]["revoked_by_id"], self.root.pk)

    def test_ip_ban_creation_rolls_back_when_audit_write_fails(self):
        self.client.force_login(self.root)
        with (
            patch(
                "transfer.admin_console_views.AdminAuditEvent.objects.create",
                side_effect=RuntimeError("audit storage unavailable"),
            ),
            self.assertRaises(RuntimeError),
        ):
            self.client.post(reverse("admin_console_create_ip_ban"), {
                "ip_address": "203.0.113.201",
                "reason": "Проверка отката",
            })
        self.assertFalse(UserIPBan.objects.filter(ip_address="203.0.113.201").exists())

    def test_ip_ban_revocation_rolls_back_when_audit_write_fails(self):
        ban = UserIPBan.objects.create(
            ip_address="203.0.113.202", reason="Проверка отката", created_by=self.root
        )
        self.client.force_login(self.root)
        with (
            patch(
                "transfer.admin_console_views.AdminAuditEvent.objects.create",
                side_effect=RuntimeError("audit storage unavailable"),
            ),
            self.assertRaises(RuntimeError),
        ):
            self.client.post(
                reverse("admin_console_revoke_ip_ban_global", args=[ban.pk])
            )
        ban.refresh_from_db()
        self.assertIsNone(ban.revoked_at)
        self.assertIsNone(ban.revoked_by)

    def test_staff_cannot_create_or_revoke_ip_bans(self):
        ban = UserIPBan.objects.create(
            ip_address="203.0.113.99", reason="Тест", created_by=self.root
        )
        self.client.force_login(self.staff)
        self.assertEqual(self.client.post(reverse("admin_console_create_ip_ban"), {
            "ip_address": "203.0.113.100", "reason": "Тест",
        }).status_code, 403)
        self.assertEqual(self.client.post(
            reverse("admin_console_revoke_ip_ban_global", args=[ban.pk])
        ).status_code, 403)
        ban.refresh_from_db()
        self.assertIsNone(ban.revoked_at)



    def test_postgres_ip_ban_lock_is_stable_per_address(self):
        import hashlib

        expected_key = int.from_bytes(
            hashlib.sha256(b"203.0.113.44").digest()[:8],
            byteorder="big",
            signed=True,
        )
        with patch("transfer.admin_console_views.connection") as db_connection:
            db_connection.vendor = "postgresql"
            cursor = db_connection.cursor.return_value.__enter__.return_value

            from transfer.admin_console_views import _lock_ip_ban_address
            _lock_ip_ban_address("203.0.113.44")

        cursor.execute.assert_called_once_with(
            "SELECT pg_advisory_xact_lock(%s)", [expected_key]
        )

    def test_non_postgres_ip_ban_lock_does_not_issue_database_specific_sql(self):
        with patch("transfer.admin_console_views.connection") as db_connection:
            db_connection.vendor = "sqlite"
            from transfer.admin_console_views import _lock_ip_ban_address
            _lock_ip_ban_address("203.0.113.45")

        db_connection.cursor.assert_not_called()

    def test_duplicate_active_ip_ban_is_rejected_without_creating_a_second_record(self):
        existing = UserIPBan.objects.create(
            ip_address="203.0.113.26",
            reason="Действующая блокировка",
            created_by=self.root,
        )
        self.client.force_login(self.root)

        response = self.client.post(reverse("admin_console_create_ip_ban"), {
            "ip_address": "203.0.113.26",
            "reason": "Повторная причина",
            "duration_hours": "12",
        })

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            UserIPBan.objects.filter(ip_address="203.0.113.26").count(),
            1,
        )
        existing.refresh_from_db()
        self.assertIsNone(existing.revoked_at)
        self.assertEqual(existing.reason, "Действующая блокировка")
        self.assertEqual(
            AdminAuditEvent.objects.filter(
                action="security.ip_banned",
                target_id=str(existing.pk),
            ).count(),
            0,
        )

    def test_expired_ip_ban_allows_a_new_active_ban_for_same_address(self):
        previous = UserIPBan.objects.create(
            ip_address="203.0.113.27",
            reason="Истёкшая блокировка",
            created_by=self.root,
            expires_at=timezone.now() - timedelta(minutes=1),
        )
        self.client.force_login(self.root)

        response = self.client.post(reverse("admin_console_create_ip_ban"), {
            "ip_address": "203.0.113.27",
            "reason": "Новая блокировка",
            "duration_hours": "12",
        })

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            UserIPBan.objects.filter(ip_address="203.0.113.27").count(),
            2,
        )
        previous.refresh_from_db()
        self.assertIsNone(previous.revoked_at)
        current = UserIPBan.objects.exclude(pk=previous.pk).get()
        self.assertTrue(current.is_active)
        self.assertEqual(current.reason, "Новая блокировка")
        self.assertEqual(
            AdminAuditEvent.objects.filter(
                action="security.ip_banned",
                target_id=str(current.pk),
            ).count(),
            1,
        )

    def test_repeated_ip_ban_keeps_previous_history(self):
        previous = UserIPBan.objects.create(
            ip_address="203.0.113.25",
            reason="Первоначальная причина",
            created_by=self.root,
            revoked_at=timezone.now(),
            revoked_by=self.root,
        )
        self.client.force_login(self.root)
        response = self.client.post(reverse("admin_console_create_ip_ban"), {
            "ip_address": "203.0.113.25",
            "reason": "Повторная блокировка",
            "duration_hours": "12",
        })
        self.assertEqual(response.status_code, 302)
        bans = UserIPBan.objects.filter(ip_address="203.0.113.25").order_by("created_at")
        self.assertEqual(bans.count(), 2)
        previous.refresh_from_db()
        self.assertEqual(previous.reason, "Первоначальная причина")
        self.assertIsNotNone(previous.revoked_at)
        current = bans.latest("created_at")
        self.assertEqual(current.reason, "Повторная блокировка")
        self.assertIsNone(current.revoked_at)
        self.assertEqual(
            AdminAuditEvent.objects.filter(
                actor=self.root, action="security.ip_banned",
                target_id=str(current.pk),
            ).count(),
            1,
        )

    def test_deactivated_account_session_is_rejected_on_next_request(self):
        target = self.user_model.objects.create_user(
            username="account-ban-target", password="test-password"
        )
        operator = self.user_model.objects.create_user(
            username="account-ban-operator", password="test-password", is_staff=True
        )
        user_type = ContentType.objects.get_for_model(self.user_model)
        operator.user_permissions.add(
            Permission.objects.get(content_type=user_type, codename="change_user")
        )
        target_client = self.client_class()
        target_client.force_login(target)
        operator_client = self.client_class()
        operator_client.force_login(operator)

        response = operator_client.post(
            reverse("admin_console_toggle_user", args=[target.pk]),
            {"is_active": "0"},
        )
        self.assertEqual(response.status_code, 302)
        target.refresh_from_db()
        self.assertFalse(target.is_active)

        protected_response = target_client.get(reverse("profile"))
        self.assertEqual(protected_response.status_code, 302)
        self.assertIn(reverse("login"), protected_response.url)



    def test_ip_ban_management_is_only_available_in_the_global_registry(self):
        target = self.user_model.objects.create_user(
            username="ip-ban-detail-target", password="test-password"
        )
        UserIPBan.objects.create(
            ip_address="203.0.113.240",
            reason="Глобальная блокировка",
            created_by=self.root,
        )
        self.client.force_login(self.root)

        response = self.client.get(
            reverse("admin_console_user_detail", args=[target.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("ip_bans", response.context)
        self.assertNotContains(response, "Блокировка IP-адресов")
        self.assertNotContains(response, "203.0.113.240")
        self.assertNotIn("admin_console_ban_ip", response.context)

    def test_registry_filter_form_is_present_and_uses_named_controls(self):
        self.client.force_login(self.root)
        response = self.client.get(reverse("admin_console_ip_bans"))
        self.assertContains(response, 'class="admin-ip-ban-filter"')
        self.assertContains(response, 'name="q"')
        self.assertContains(response, 'name="status"')
        self.assertContains(response, "admin-console.css")
        self.assertContains(response, "20261206-01")
        self.assertContains(response, "admin-console-tables.css?v=20261206-03")
        self.assertContains(response, "admin-console-transfers.css?v=20261206-04")

    def test_expired_ip_ban_cannot_be_revoked_as_an_active_ban(self):
        ban = UserIPBan.objects.create(
            ip_address="203.0.113.203",
            reason="Истёкшая блокировка",
            created_by=self.root,
            expires_at=timezone.now() - timedelta(minutes=1),
        )
        self.client.force_login(self.root)

        response = self.client.post(
            reverse("admin_console_revoke_ip_ban_global", args=[ban.pk])
        )

        self.assertEqual(response.status_code, 404)
        ban.refresh_from_db()
        self.assertIsNone(ban.revoked_at)
        self.assertIsNone(ban.revoked_by)
        self.assertFalse(AdminAuditEvent.objects.filter(
            action="security.ip_ban_revoked", target_id=str(ban.pk)
        ).exists())
