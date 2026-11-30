from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import DatabaseError
from django.http import HttpResponse
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from transfer.models import AdminAuditEvent


@override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class AdminConsolePrivilegeTests(TestCase):
    def setUp(self):
        self.user_model = get_user_model()
        self.root = self.user_model.objects.create_superuser(
            username="privilege-root", email="root@example.test", password="root-password"
        )
        self.staff = self.user_model.objects.create_user(
            username="privilege-staff", password="staff-password", is_staff=True
        )
        self.client.force_login(self.root)

    def test_privilege_page_is_superuser_only(self):
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")):
            self.assertEqual(self.client.get(reverse("admin_console_privileges")).status_code, 200)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(reverse("admin_console_privileges")).status_code, 403)

    def test_privilege_list_filters_by_query_role_and_active_state(self):
        inactive_staff = self.user_model.objects.create_user(
            username="inactive-operator", email="inactive@example.test",
            password="inactive-password", is_staff=True, is_active=False,
        )
        matching_user = self.user_model.objects.create_user(
            username="search-target", email="target@example.test",
            password="target-password",
        )
        response = self.client.get(
            reverse("admin_console_privileges"),
            {"q": "target", "role": "user", "active": "active"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [account.pk for account in response.context["page"].object_list],
            [matching_user.pk],
        )
        self.assertEqual(response.context["page"].paginator.count, 1)
        self.assertEqual(response.context["query"], "target")
        self.assertEqual(response.context["role"], "user")
        self.assertEqual(response.context["active"], "active")
        self.assertNotIn(inactive_staff.pk, [
            account.pk for account in response.context["page"].object_list
        ])

    def test_privilege_list_ignores_invalid_filter_values(self):
        ordinary = self.user_model.objects.create_user(
            username="filter-ordinary", password="ordinary-password",
        )
        response = self.client.get(
            reverse("admin_console_privileges"),
            {"role": "execute-arbitrary", "active": "unknown"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["role"], "all")
        self.assertEqual(response.context["active"], "all")
        self.assertIn(ordinary, response.context["page"].object_list)

    def test_privilege_list_preserves_filters_in_pagination(self):
        for index in range(30):
            self.user_model.objects.create_user(
                username=f"filtered-user-{index:02d}", password="test-password",
            )
        response = self.client.get(
            reverse("admin_console_privileges"),
            {"role": "user", "active": "active", "page": "2"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["page"].number, 2)
        self.assertIn("role=user", response.context["pagination_query"])
        self.assertIn("active=active", response.context["pagination_query"])

    def test_regular_user_can_be_promoted_to_staff(self):
        ordinary = self.user_model.objects.create_user(username="ordinary-user", password="ordinary-password")
        response = self.client.post(reverse("admin_console_update_privilege", args=[ordinary.pk]), {
            "privilege": "staff", "enabled": "true", "password": "root-password",
        })
        self.assertEqual(response.status_code, 302)
        ordinary.refresh_from_db()
        self.assertTrue(ordinary.is_staff)

    def test_staff_cannot_change_privileges_even_with_superuser_password(self):
        target = self.user_model.objects.create_user(
            username="protected-target", password="target-password",
        )
        self.client.force_login(self.staff)
        response = self.client.post(
            reverse("admin_console_update_privilege", args=[target.pk]),
            {
                "privilege": "superuser",
                "enabled": "true",
                "password": "root-password",
                "confirmation": "ПОДТВЕРЖДАЮ",
            },
        )
        self.assertEqual(response.status_code, 403)
        target.refresh_from_db()
        self.assertFalse(target.is_staff)
        self.assertFalse(target.is_superuser)
        self.assertFalse(AdminAuditEvent.objects.filter(action="privilege.updated").exists())
        rejected = AdminAuditEvent.objects.get(action="privilege.change_rejected")
        self.assertEqual(rejected.actor, self.staff)
        self.assertEqual(rejected.target_id, str(target.pk))
        self.assertEqual(rejected.metadata["reason"], "actor_not_superuser")
        self.assertNotIn("root-password", str(rejected.metadata))

    def test_privilege_update_rejects_get_requests(self):
        response = self.client.get(
            reverse("admin_console_update_privilege", args=[self.staff.pk]),
        )
        self.assertEqual(response.status_code, 405)
        self.staff.refresh_from_db()
        self.assertTrue(self.staff.is_staff)
        self.assertFalse(AdminAuditEvent.objects.filter(action="privilege.updated").exists())

    def test_privilege_update_requires_csrf_token(self):
        target = self.user_model.objects.create_user(
            username="csrf-protected-target", password="target-password",
        )
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.root)
        response = csrf_client.post(
            reverse("admin_console_update_privilege", args=[target.pk]),
            {
                "privilege": "superuser",
                "enabled": "true",
                "password": "root-password",
                "confirmation": "ПОДТВЕРЖДАЮ",
            },
        )
        self.assertEqual(response.status_code, 403)
        target.refresh_from_db()
        self.assertFalse(target.is_staff)
        self.assertFalse(target.is_superuser)
        self.assertFalse(AdminAuditEvent.objects.filter(action="privilege.updated").exists())

    def test_privilege_change_rolls_back_when_audit_write_fails(self):
        target = self.user_model.objects.create_user(
            username="atomic-privilege-target", password="target-password",
        )
        with (
            patch(
                "transfer.admin_console_views.AdminAuditEvent.objects.create",
                side_effect=DatabaseError("audit storage unavailable"),
            ),
            self.assertRaises(DatabaseError),
        ):
            self.client.post(
                reverse("admin_console_update_privilege", args=[target.pk]),
                {
                    "privilege": "superuser",
                    "enabled": "true",
                    "password": "root-password",
                    "confirmation": "ПОДТВЕРЖДАЮ",
                },
            )
        target.refresh_from_db()
        self.assertFalse(target.is_staff)
        self.assertFalse(target.is_superuser)
        self.assertFalse(AdminAuditEvent.objects.filter(
            action="privilege.updated", target_id=str(target.pk)
        ).exists())

    def test_staff_privilege_change_requires_password_and_is_audited(self):
        url = reverse("admin_console_update_privilege", args=[self.staff.pk])
        response = self.client.post(url, {
            "privilege": "staff", "enabled": "false", "password": "root-password",
        })
        self.assertEqual(response.status_code, 302)
        self.staff.refresh_from_db()
        self.assertFalse(self.staff.is_staff)
        event = AdminAuditEvent.objects.get(action="privilege.updated")
        self.assertEqual(event.actor, self.root)
        self.assertEqual(event.target_id, str(self.staff.pk))
        self.assertTrue(event.metadata["before"]["is_staff"])
        self.assertFalse(event.metadata["after"]["is_staff"])
        self.assertEqual(event.metadata["privilege"], "staff")
        self.assertNotIn("password", event.metadata)
        self.assertNotIn("root-password", str(event.metadata))

    def test_superuser_grant_requires_explicit_phrase_and_sets_staff(self):
        url = reverse("admin_console_update_privilege", args=[self.staff.pk])
        response = self.client.post(url, {
            "privilege": "superuser", "enabled": "true", "password": "root-password",
            "confirmation": "ПОДТВЕРЖДАЮ",
        })
        self.assertEqual(response.status_code, 302)
        self.staff.refresh_from_db()
        self.assertTrue(self.staff.is_superuser)
        self.assertTrue(self.staff.is_staff)

    def test_invalid_password_and_missing_phrase_are_audited_without_credentials(self):
        url = reverse("admin_console_update_privilege", args=[self.staff.pk])
        for payload in (
            {"privilege": "staff", "enabled": "true", "password": "wrong"},
            {"privilege": "superuser", "enabled": "true", "password": "root-password"},
        ):
            self.client.post(url, payload)
            self.staff.refresh_from_db()
            self.assertFalse(self.staff.is_superuser)
        rejected = list(
            AdminAuditEvent.objects.filter(action="privilege.change_rejected")
            .order_by("created_at")
        )
        self.assertEqual(
            [event.metadata["reason"] for event in rejected],
            ["password_confirmation_failed", "explicit_confirmation_missing"],
        )
        self.assertNotIn("wrong", str([event.metadata for event in rejected]))
        self.assertNotIn("root-password", str([event.metadata for event in rejected]))
        self.assertFalse(AdminAuditEvent.objects.filter(action="privilege.updated").exists())

    def test_cannot_change_own_privileges_and_another_superuser_can_be_demoted_safely(self):
        own_url = reverse("admin_console_update_privilege", args=[self.root.pk])
        self.client.post(own_url, {
            "privilege": "superuser", "enabled": "false", "password": "root-password",
            "confirmation": "ПОДТВЕРЖДАЮ",
        })
        self.root.refresh_from_db()
        self.assertTrue(self.root.is_superuser)
        self.assertTrue(AdminAuditEvent.objects.filter(
            action="privilege.change_rejected",
            target_id=str(self.root.pk),
            metadata__reason="self_modification",
        ).exists())

        other = self.user_model.objects.create_superuser(
            username="other-root", email="other@example.test", password="other-password"
        )
        other_url = reverse("admin_console_update_privilege", args=[other.pk])
        self.client.post(other_url, {
            "privilege": "superuser", "enabled": "false", "password": "root-password",
            "confirmation": "ПОДТВЕРЖДАЮ",
        })
        other.refresh_from_db()
        self.assertFalse(other.is_superuser)
        self.assertTrue(other.is_staff)
        self.assertTrue(self.user_model.objects.filter(is_superuser=True, is_active=True).exists())

    def test_cannot_remove_staff_flag_while_user_is_superuser(self):
        other = self.user_model.objects.create_superuser(
            username="other-root", email="other@example.test", password="other-password"
        )
        response = self.client.post(reverse("admin_console_update_privilege", args=[other.pk]), {
            "privilege": "staff", "enabled": "false", "password": "root-password",
        })
        self.assertEqual(response.status_code, 302)
        other.refresh_from_db()
        self.assertTrue(other.is_staff)
        self.assertTrue(other.is_superuser)

    def test_invalid_privilege_choice_is_audited(self):
        target = self.user_model.objects.create_user(
            username="invalid-privilege-target", password="target-password",
        )
        response = self.client.post(
            reverse("admin_console_update_privilege", args=[target.pk]),
            {
                "privilege": "permissions",
                "enabled": "true",
                "password": "root-password",
            },
        )
        self.assertEqual(response.status_code, 302)
        target.refresh_from_db()
        self.assertFalse(target.is_staff)
        self.assertFalse(target.is_superuser)
        event = AdminAuditEvent.objects.get(action="privilege.change_rejected")
        self.assertEqual(event.target_id, str(target.pk))
        self.assertEqual(event.metadata["reason"], "invalid_privilege")
        self.assertEqual(event.metadata["privilege"], "unknown")
        self.assertNotIn("root-password", str(event.metadata))

    def test_cannot_remove_staff_flag_from_superuser_and_audits_rejection(self):
        other = self.user_model.objects.create_superuser(
            username="staff-required-root",
            email="staff-required@example.test",
            password="other-password",
        )
        response = self.client.post(
            reverse("admin_console_update_privilege", args=[other.pk]),
            {
                "privilege": "staff",
                "enabled": "false",
                "password": "root-password",
            },
        )
        self.assertEqual(response.status_code, 302)
        other.refresh_from_db()
        self.assertTrue(other.is_staff)
        self.assertTrue(other.is_superuser)
        event = AdminAuditEvent.objects.get(
            action="privilege.change_rejected",
            target_id=str(other.pk),
        )
        self.assertEqual(event.metadata["reason"], "superuser_requires_staff")
