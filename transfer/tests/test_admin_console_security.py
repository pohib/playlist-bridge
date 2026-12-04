from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.db import DatabaseError
from django.http import HttpResponse
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from transfer.models import AdminAuditEvent, UserIPBan, UserSecurityEvent


@override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class AdminConsoleSecurityTests(TestCase):
    def setUp(self):
        self.user_model = get_user_model()
        self.target = self.user_model.objects.create_user(username="security-target", password="test-password")
        self.staff = self.user_model.objects.create_user(username="security-staff", password="test-password", is_staff=True)
        user_type = ContentType.objects.get_for_model(self.user_model)
        self.staff.user_permissions.add(Permission.objects.get(content_type=user_type, codename="view_user"))
        self.superuser = self.user_model.objects.create_superuser(username="security-root", email="root@example.test", password="test-password")


    def test_ip_ban_registry_is_superuser_only(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(reverse("admin_console_ip_bans")).status_code, 403)
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("admin_console_ip_bans"))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(
            AdminAuditEvent.objects.filter(
                actor=self.superuser, action="security.ip_bans_viewed"
            ).exists()
        )

    def test_ip_ban_creation_normalizes_address_and_records_audit(self):
        self.client.force_login(self.superuser)
        response = self.client.post(reverse("admin_console_create_ip_ban"), {
            "ip_address": "2001:0db8:0:0:0:0:0:1",
            "reason": "  Abuse report  ",
            "duration_hours": "24",
        })
        self.assertRedirects(response, reverse("admin_console_ip_bans"))
        ban = UserIPBan.objects.get()
        self.assertEqual(ban.ip_address, "2001:db8::1")
        self.assertEqual(ban.reason, "Abuse report")
        self.assertEqual(ban.created_by, self.superuser)
        self.assertIsNotNone(ban.expires_at)
        event = AdminAuditEvent.objects.get(action="security.ip_banned")
        self.assertEqual(event.actor, self.superuser)
        self.assertEqual(event.target_id, str(ban.pk))
        self.assertEqual(event.metadata["after"]["ip_address"], "2001:db8::1")

    def test_ip_ban_creation_rejects_invalid_address_and_missing_reason(self):
        self.client.force_login(self.superuser)
        endpoint = reverse("admin_console_create_ip_ban")
        for payload in (
            {"ip_address": "not-an-ip", "reason": "Abuse"},
            {"ip_address": "203.0.113.9", "reason": "   "},
        ):
            response = self.client.post(endpoint, payload)
            self.assertRedirects(response, reverse("admin_console_ip_bans"))
        self.assertFalse(UserIPBan.objects.exists())
        self.assertFalse(AdminAuditEvent.objects.filter(action="security.ip_banned").exists())

    def test_ip_ban_revocation_is_audited_and_cannot_be_repeated(self):
        ban = UserIPBan.objects.create(
            ip_address="203.0.113.90", reason="Abuse", created_by=self.superuser
        )
        self.client.force_login(self.superuser)
        endpoint = reverse("admin_console_revoke_ip_ban_global", args=[ban.pk])
        response = self.client.post(endpoint)
        self.assertRedirects(response, reverse("admin_console_ip_bans"))
        ban.refresh_from_db()
        self.assertEqual(ban.revoked_by, self.superuser)
        self.assertIsNotNone(ban.revoked_at)
        event = AdminAuditEvent.objects.get(action="security.ip_ban_revoked")
        self.assertEqual(event.target_id, str(ban.pk))
        self.assertEqual(event.metadata["before"]["active"], True)
        self.assertEqual(event.metadata["after"]["active"], False)
        self.assertEqual(self.client.post(endpoint).status_code, 404)
        self.assertEqual(AdminAuditEvent.objects.filter(action="security.ip_ban_revoked").count(), 1)

    def test_ip_ban_mutations_require_csrf(self):
        ban = UserIPBan.objects.create(
            ip_address="203.0.113.91", reason="CSRF test", created_by=self.superuser
        )
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.superuser)
        create_response = csrf_client.post(reverse("admin_console_create_ip_ban"), {
            "ip_address": "203.0.113.92", "reason": "CSRF create",
        })
        revoke_response = csrf_client.post(
            reverse("admin_console_revoke_ip_ban_global", args=[ban.pk])
        )
        self.assertEqual(create_response.status_code, 403)
        self.assertEqual(revoke_response.status_code, 403)
        self.assertEqual(UserIPBan.objects.count(), 1)
        ban.refresh_from_db()
        self.assertIsNone(ban.revoked_at)
        self.assertFalse(AdminAuditEvent.objects.filter(
            action__in=("security.ip_banned", "security.ip_ban_revoked")
        ).exists())


    def test_ip_ban_registry_filters_states_and_searches_without_leaking_to_staff(self):
        expired = UserIPBan.objects.create(
            ip_address="203.0.113.101",
            reason="expired abuse report",
            created_by=self.superuser,
            expires_at=timezone.now() - timedelta(hours=1),
        )
        UserIPBan.objects.create(
            ip_address="203.0.113.102",
            reason="active abuse report",
            created_by=self.superuser,
        )
        revoked = UserIPBan.objects.create(
            ip_address="203.0.113.103",
            reason="revoked abuse report",
            created_by=self.superuser,
            revoked_at=timezone.now(),
            revoked_by=self.superuser,
        )
        self.client.force_login(self.superuser)
        with patch(
            "transfer.admin_console_views.render", return_value=HttpResponse("ok")
        ) as renderer:
            response = self.client.get(
                reverse("admin_console_ip_bans"),
                {"status": "expired", "q": "expired abuse"},
            )
        self.assertEqual(response.status_code, 200)
        context = renderer.call_args.args[2]
        self.assertEqual(list(context["page"].object_list), [expired])
        self.assertEqual(context["status"], "expired")
        self.assertEqual(context["query"], "expired abuse")
        self.assertEqual(context["active_count"], 1)
        self.assertEqual(context["expired_count"], 1)
        self.assertEqual(context["revoked_count"], 1)
        self.assertNotIn(revoked, context["page"].object_list)

    def test_ip_ban_registry_pagination_preserves_active_filters(self):
        for index in range(31):
            UserIPBan.objects.create(
                ip_address=f"198.51.100.{index + 1}",
                reason="pagination-case",
                created_by=self.superuser,
            )
        self.client.force_login(self.superuser)
        response = self.client.get(
            reverse("admin_console_ip_bans"),
            {"q": "pagination-case", "status": "active", "page": "2"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Страница 2 из 2")
        self.assertContains(response, "q=pagination-case")
        self.assertContains(response, "status=active")

    def test_ip_ban_mutations_are_post_only_and_superuser_only(self):
        ban = UserIPBan.objects.create(
            ip_address="203.0.113.104", reason="method test", created_by=self.superuser
        )
        self.client.force_login(self.superuser)
        self.assertEqual(
            self.client.get(reverse("admin_console_create_ip_ban")).status_code, 405
        )
        self.assertEqual(
            self.client.get(
                reverse("admin_console_revoke_ip_ban_global", args=[ban.pk])
            ).status_code,
            405,
        )
        self.client.force_login(self.staff)
        self.assertEqual(
            self.client.post(reverse("admin_console_create_ip_ban"), {
                "ip_address": "203.0.113.105", "reason": "staff attempt",
            }).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                reverse("admin_console_revoke_ip_ban_global", args=[ban.pk])
            ).status_code,
            403,
        )
        ban.refresh_from_db()
        self.assertIsNone(ban.revoked_at)
        self.assertEqual(UserIPBan.objects.count(), 1)

    def test_ip_ban_creation_rolls_back_when_audit_write_fails(self):
        self.client.force_login(self.superuser)
        with (
            patch(
                "transfer.admin_console_views.AdminAuditEvent.objects.create",
                side_effect=DatabaseError("audit storage unavailable"),
            ),
            self.assertRaises(DatabaseError),
        ):
            self.client.post(reverse("admin_console_create_ip_ban"), {
                "ip_address": "203.0.113.93", "reason": "Atomic create",
            })
        self.assertFalse(UserIPBan.objects.exists())

    def test_ip_ban_revocation_rolls_back_when_audit_write_fails(self):
        ban = UserIPBan.objects.create(
            ip_address="203.0.113.94", reason="Atomic revoke", created_by=self.superuser
        )
        self.client.force_login(self.superuser)
        with (
            patch(
                "transfer.admin_console_views.AdminAuditEvent.objects.create",
                side_effect=DatabaseError("audit storage unavailable"),
            ),
            self.assertRaises(DatabaseError),
        ):
            self.client.post(reverse("admin_console_revoke_ip_ban_global", args=[ban.pk]))
        ban.refresh_from_db()
        self.assertIsNone(ban.revoked_at)
        self.assertIsNone(ban.revoked_by)

    def test_only_superuser_sees_security_history_on_user_detail(self):
        UserSecurityEvent.objects.create(user=self.target, username_snapshot=self.target.get_username(), event_type=UserSecurityEvent.EventType.LOGIN_SUCCEEDED, ip_address="203.0.113.8", user_agent="Test browser")
        self.client.force_login(self.staff)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(reverse("admin_console_user_detail", args=[self.target.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(renderer.call_args.args[2]["can_view_security"])
        self.assertEqual(renderer.call_args.args[2]["security_events"], [])
        self.assertIsNone(renderer.call_args.args[2]["latest_ip_event"])
        self.assertIsNone(renderer.call_args.args[2]["latest_activity_event"])
        self.assertFalse(AdminAuditEvent.objects.filter(action="security.user_events_viewed").exists())

    def test_superuser_sees_security_history_and_access_is_audited(self):
        event = UserSecurityEvent.objects.create(user=self.target, username_snapshot=self.target.get_username(), event_type=UserSecurityEvent.EventType.LOGIN_SUCCEEDED, ip_address="203.0.113.8", user_agent="Test browser")
        self.client.force_login(self.superuser)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(reverse("admin_console_user_detail", args=[self.target.pk]))
        self.assertEqual(response.status_code, 200)
        context = renderer.call_args.args[2]
        self.assertTrue(context["can_view_security"])
        self.assertEqual(list(context["security_events"]), [event])
        self.assertEqual(context["latest_ip_event"], event)
        self.assertIsNone(context["latest_activity_event"])
        audit = AdminAuditEvent.objects.get(action="security.user_events_viewed")
        self.assertEqual(audit.actor, self.superuser)
        self.assertEqual(audit.target_id, str(self.target.pk))

    def test_user_activity_filters_are_applied_only_for_superuser(self):
        UserSecurityEvent.objects.create(
            user=self.target, username_snapshot=self.target.get_username(),
            event_type=UserSecurityEvent.EventType.LOGIN_FAILED,
            ip_address="198.51.100.10",
        )
        matching = UserSecurityEvent.objects.create(
            user=self.target, username_snapshot=self.target.get_username(),
            event_type=UserSecurityEvent.EventType.USER_ACTIVITY,
            ip_address="203.0.113.44", route_name="library_import_vk",
        )
        self.client.force_login(self.superuser)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(
                reverse("admin_console_user_detail", args=[self.target.pk]),
                {"activity_type": "user_activity", "activity_ip": "203.0.113.44"},
            )
        self.assertEqual(response.status_code, 200)
        context = renderer.call_args.args[2]
        self.assertEqual(context["security_events"], [matching])
        self.assertEqual(context["security_filters"]["activity_count"], 1)
        self.assertEqual(context["security_filters"]["activity_ip"], "203.0.113.44")
        self.client.force_login(self.staff)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            self.client.get(
                reverse("admin_console_user_detail", args=[self.target.pk]),
                {"activity_type": "user_activity", "activity_ip": "203.0.113.44"},
            )
        staff_context = renderer.call_args.args[2]
        self.assertEqual(staff_context["security_events"], [])
        self.assertIsNone(staff_context["security_page"])
        self.assertFalse(staff_context["can_view_security"])


    def test_user_activity_method_filter_includes_blocked_requests(self):
        matching = UserSecurityEvent.objects.create(
            user=self.target,
            username_snapshot=self.target.get_username(),
            event_type=UserSecurityEvent.EventType.ACCESS_BLOCKED,
            http_method="POST",
            route_name="library_import_vk",
            response_status=403,
        )
        UserSecurityEvent.objects.create(
            user=self.target,
            username_snapshot=self.target.get_username(),
            event_type=UserSecurityEvent.EventType.USER_ACTIVITY,
            http_method="GET",
            route_name="library",
            response_status=200,
        )
        self.client.force_login(self.superuser)

        with patch(
            "transfer.admin_console_views.render", return_value=HttpResponse("ok")
        ) as renderer:
            response = self.client.get(
                reverse("admin_console_user_detail", args=[self.target.pk]),
                {"activity_method": " post "},
            )

        self.assertEqual(response.status_code, 200)
        context = renderer.call_args.args[2]
        self.assertEqual(context["security_events"], [matching])
        self.assertEqual(context["security_filters"]["activity_method"], "POST")

    def test_user_activity_route_and_status_filters_and_30_day_summary(self):
        UserSecurityEvent.objects.create(
            user=self.target, username_snapshot=self.target.get_username(),
            event_type=UserSecurityEvent.EventType.LOGIN_SUCCEEDED,
        )
        UserSecurityEvent.objects.create(
            user=self.target, username_snapshot=self.target.get_username(),
            event_type=UserSecurityEvent.EventType.LOGIN_FAILED,
        )
        matching = UserSecurityEvent.objects.create(
            user=self.target, username_snapshot=self.target.get_username(),
            event_type=UserSecurityEvent.EventType.USER_ACTIVITY,
            http_method="POST", route_name="library_import_vk", response_status=422,
        )
        UserSecurityEvent.objects.create(
            user=self.target, username_snapshot=self.target.get_username(),
            event_type=UserSecurityEvent.EventType.USER_ACTIVITY,
            http_method="POST", route_name="library_import_vk", response_status=200,
        )
        UserSecurityEvent.objects.create(
            user=self.target, username_snapshot=self.target.get_username(),
            event_type=UserSecurityEvent.EventType.USER_ACTIVITY,
            http_method="GET", route_name="library", response_status=500,
        )
        self.client.force_login(self.superuser)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(
                reverse("admin_console_user_detail", args=[self.target.pk]),
                {"activity_route": "library_import_vk", "activity_status": "422"},
            )
        self.assertEqual(response.status_code, 200)
        context = renderer.call_args.args[2]
        self.assertEqual(context["security_events"], [matching])
        self.assertEqual(context["security_filters"]["activity_route"], "library_import_vk")
        self.assertEqual(context["security_filters"]["activity_status"], "422")
        self.assertEqual(context["security_summary"], {
            "successful_logins": 1,
            "failed_logins": 1,
            "throttled_logins": 0,
            "user_actions": 3,
            "failed_requests": 2,
            "server_errors": 1,
        })

    def test_invalid_user_activity_status_is_ignored(self):
        self.client.force_login(self.superuser)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(
                reverse("admin_console_user_detail", args=[self.target.pk]),
                {"activity_status": "999"},
            )
        self.assertEqual(response.status_code, 200)
        context = renderer.call_args.args[2]
        self.assertEqual(context["security_filters"]["activity_status"], "")
        self.assertEqual(context["security_filters"]["activity_count"], 0)


    def test_dashboard_exposes_operational_error_analytics_only_to_superuser(self):
        UserSecurityEvent.objects.create(
            user=self.target, username_snapshot=self.target.get_username(),
            event_type=UserSecurityEvent.EventType.USER_ACTIVITY,
            route_name="library_import_vk", http_method="POST", response_status=422,
        )
        UserSecurityEvent.objects.create(
            user=self.target, username_snapshot=self.target.get_username(),
            event_type=UserSecurityEvent.EventType.USER_ACTIVITY,
            route_name="library_import_vk", http_method="POST", response_status=503,
        )
        UserSecurityEvent.objects.create(
            user=self.target, username_snapshot=self.target.get_username(),
            event_type=UserSecurityEvent.EventType.ACCESS_BLOCKED,
            route_name="library_import_vk", http_method="POST", response_status=403,
        )
        self.client.force_login(self.superuser)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(reverse("admin_console"))
        self.assertEqual(response.status_code, 200)
        root_context = renderer.call_args.args[2]
        self.assertTrue(root_context["can_view_operational_analytics"])
        self.assertEqual(root_context["request_error_counts"], {
            "total_24h": 3, "server_24h": 1, "total_7d": 3, "server_7d": 1,
        })
        self.assertEqual(root_context["top_error_routes"], [{"route_name": "library_import_vk", "total": 3}])
        self.assertEqual(len(root_context["recent_request_errors"]), 3)

        self.client.force_login(self.staff)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(reverse("admin_console_user_detail", args=[self.target.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(renderer.call_args.args[2]["can_view_security"])
        self.assertEqual(renderer.call_args.args[2]["security_events"], [])

    def test_audit_metadata_redacts_secrets_for_superusers_and_network_for_staff(self):
        AdminAuditEvent.objects.create(
            actor=self.superuser, action="user.updated", target_type="account",
            target_id="42",
            metadata={
                "before": {"email": "old@example.test", "ip_address": "203.0.113.8"},
                "after": {
                    "email": "new@example.test",
                    "access_token": "top-secret-token",
                    "vk_token": "vk-private-token",
                    "api_token": "api-private-token",
                    "provider_secret": "provider-private-secret",
                    "token_count": 3,
                    "nested": {"authorization": "Bearer abc.def.ghi"},
                    "note": "vk_token=another-secret",
                    "callback": "https://provider.example/callback?vk_token=query-secret",
                },
            },
        )
        self.client.force_login(self.superuser)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            self.client.get(reverse("admin_console_audit"))
        root_metadata = renderer.call_args.args[2]["page"].object_list[0].display_metadata
        self.assertEqual(root_metadata["before"]["ip_address"], "203.0.113.8")
        self.assertEqual(root_metadata["after"]["access_token"], "[скрыто]")
        self.assertEqual(root_metadata["after"]["vk_token"], "[скрыто]")
        self.assertEqual(root_metadata["after"]["api_token"], "[скрыто]")
        self.assertEqual(root_metadata["after"]["provider_secret"], "[скрыто]")
        self.assertEqual(root_metadata["after"]["token_count"], 3)
        self.assertEqual(root_metadata["after"]["nested"]["authorization"], "[скрыто]")
        self.assertNotIn("another-secret", root_metadata["after"]["note"])
        self.assertNotIn("query-secret", root_metadata["after"]["callback"])

        self.client.force_login(self.staff)
        audit_permission = Permission.objects.get(
            content_type=ContentType.objects.get_for_model(AdminAuditEvent),
            codename="view_adminauditevent",
        )
        self.staff.user_permissions.add(audit_permission)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            self.client.get(reverse("admin_console_audit"))
        staff_metadata = renderer.call_args.args[2]["page"].object_list[0].display_metadata
        self.assertEqual(staff_metadata["before"]["ip_address"], "[скрыто]")
        self.assertEqual(staff_metadata["after"]["access_token"], "[скрыто]")

    def test_audit_log_superuser_can_search_metadata(self):
        matching = AdminAuditEvent.objects.create(
            actor=self.superuser, action="user.updated", target_type="account",
            target_id="42", metadata={"after": {"email": "searchable@example.test"}},
        )
        AdminAuditEvent.objects.create(
            actor=self.superuser, action="user.updated", target_type="account",
            target_id="43", metadata={"after": {"email": "other@example.test"}},
        )
        self.client.force_login(self.superuser)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(
                reverse("admin_console_audit"), {"q": "searchable@example.test"}
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(renderer.call_args.args[2]["page"].object_list), [matching])

    def test_staff_audit_search_does_not_match_hidden_network_metadata(self):
        AdminAuditEvent.objects.create(
            actor=self.superuser, action="security.ip_banned", target_type="security",
            target_id="1", metadata={"ip_address": "203.0.113.77"},
        )
        audit_permission = Permission.objects.get(
            content_type=ContentType.objects.get_for_model(AdminAuditEvent),
            codename="view_adminauditevent",
        )
        self.staff.user_permissions.add(audit_permission)
        self.client.force_login(self.staff)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(
                reverse("admin_console_audit"), {"q": "203.0.113.77"}
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(renderer.call_args.args[2]["page"].paginator.count, 0)

    def test_audit_log_filters_by_operator_and_target_type(self):
        operator = self.user_model.objects.create_user(
            username="audit-operator", password="test-password", is_staff=True
        )
        matching = AdminAuditEvent.objects.create(
            actor=operator, action="role.updated", target_type="auth.Group",
            target_id="12", metadata={"name": "Support"},
        )
        AdminAuditEvent.objects.create(
            actor=self.superuser, action="user.activated", target_type="auth.User",
            target_id=str(self.target.pk), metadata={},
        )
        self.client.force_login(self.superuser)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(reverse("admin_console_audit"), {
                "actor": "audit-oper", "target_type": "auth.Group",
            })
        self.assertEqual(response.status_code, 200)
        context = renderer.call_args.args[2]
        self.assertEqual(list(context["page"].object_list), [matching])
        self.assertEqual(context["actor"], "audit-oper")
        self.assertEqual(context["target_type"], "auth.Group")
        self.assertIn("auth.Group", context["target_types"])

    def test_audit_log_links_user_targets_to_user_detail(self):
        AdminAuditEvent.objects.create(
            actor=self.superuser, action="user.activated",
            target_type=self.user_model._meta.label,
            target_id=str(self.target.pk), metadata={},
        )
        self.client.force_login(self.superuser)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(reverse("admin_console_audit"))
        self.assertEqual(response.status_code, 200)
        event = renderer.call_args.args[2]["page"].object_list[0]
        self.assertEqual(event.target_url, reverse("admin_console_user_detail", args=[self.target.pk]))

    def test_audit_log_links_request_id_to_security_search_for_superuser(self):
        from uuid import uuid4

        request_id = uuid4()
        AdminAuditEvent.objects.create(
            actor=self.superuser, action="user.activated",
            target_type=self.user_model._meta.label,
            target_id=str(self.target.pk), request_id=request_id, metadata={},
        )
        self.client.force_login(self.superuser)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(reverse("admin_console_audit"))
        self.assertEqual(response.status_code, 200)
        event = renderer.call_args.args[2]["page"].object_list[0]
        self.assertEqual(
            event.request_id_url,
            f"{reverse('admin_console_security')}?q={request_id}",
        )

    def test_audit_log_search_matches_request_id(self):
        from uuid import uuid4

        request_id = uuid4()
        matching = AdminAuditEvent.objects.create(
            actor=self.superuser, action="user.activated",
            target_type=self.user_model._meta.label,
            target_id=str(self.target.pk), request_id=request_id, metadata={},
        )
        AdminAuditEvent.objects.create(
            actor=self.superuser, action="user.deactivated",
            target_type=self.user_model._meta.label,
            target_id=str(self.target.pk), metadata={},
        )
        self.client.force_login(self.superuser)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(reverse("admin_console_audit"), {"q": str(request_id)})
        self.assertEqual(response.status_code, 200)
        page = renderer.call_args.args[2]["page"]
        self.assertEqual(list(page.object_list), [matching])

    def test_security_activity_links_to_related_admin_audit_events(self):
        from uuid import uuid4

        request_id = uuid4()
        UserSecurityEvent.objects.create(
            user=self.superuser, username_snapshot=self.superuser.get_username(),
            event_type=UserSecurityEvent.EventType.USER_ACTIVITY,
            route_name="admin_console_user_toggle", request_id=request_id,
        )
        self.client.force_login(self.superuser)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(reverse("admin_console_security"))
        self.assertEqual(response.status_code, 200)
        event = renderer.call_args.args[2]["page"].object_list[0]
        self.assertEqual(event.audit_url, f"{reverse('admin_console_audit')}?q={request_id}")

    def test_audit_log_does_not_expose_request_id_link_to_staff(self):
        from uuid import uuid4

        request_id = uuid4()
        AdminAuditEvent.objects.create(
            actor=self.superuser, action="user.activated",
            target_type=self.user_model._meta.label,
            target_id=str(self.target.pk), request_id=request_id, metadata={},
        )
        audit_permission = Permission.objects.get(
            content_type=ContentType.objects.get_for_model(AdminAuditEvent),
            codename="view_adminauditevent",
        )
        self.staff.user_permissions.add(audit_permission)
        self.client.force_login(self.staff)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(reverse("admin_console_audit"))
        self.assertEqual(response.status_code, 200)
        event = renderer.call_args.args[2]["page"].object_list[0]
        self.assertEqual(event.request_id_url, "")

    def test_audit_log_ignores_unknown_target_type_filter(self):
        AdminAuditEvent.objects.create(
            actor=self.superuser, action="user.activated", target_type="auth.User",
            target_id=str(self.target.pk), metadata={},
        )
        self.client.force_login(self.superuser)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(reverse("admin_console_audit"), {
                "target_type": "not-a-real-model",
            })
        self.assertEqual(response.status_code, 200)
        context = renderer.call_args.args[2]
        self.assertEqual(context["target_type"], "")
        self.assertEqual(context["page"].paginator.count, 1)

    def test_security_overview_is_superuser_only(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(reverse("admin_console_security")).status_code, 403)
        self.client.force_login(self.superuser)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")):
            response = self.client.get(reverse("admin_console_security"))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(AdminAuditEvent.objects.filter(action="security.events_viewed").exists())

    def test_security_filters_search_by_ip_and_event_type(self):
        UserSecurityEvent.objects.create(
            user=self.target, username_snapshot=self.target.get_username(),
            event_type=UserSecurityEvent.EventType.LOGIN_SUCCEEDED,
            ip_address="203.0.113.8", user_agent="Desktop browser",
        )
        UserSecurityEvent.objects.create(
            user=self.target, username_snapshot=self.target.get_username(),
            event_type=UserSecurityEvent.EventType.LOGIN_FAILED,
            ip_address="198.51.100.4", user_agent="Mobile browser",
        )
        self.client.force_login(self.superuser)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(reverse("admin_console_security"), {
                "q": "198.51.100.4", "event_type": "login_failed",
            })
        self.assertEqual(response.status_code, 200)
        context = renderer.call_args.args[2]
        self.assertEqual(context["page"].paginator.count, 1)
        self.assertEqual(context["page"].object_list[0].ip_address, "198.51.100.4")
        self.assertEqual(context["event_type"], "login_failed")


    def test_security_search_can_filter_user_activity_by_route(self):
        UserSecurityEvent.objects.create(
            user=self.target,
            username_snapshot=self.target.get_username(),
            event_type=UserSecurityEvent.EventType.USER_ACTIVITY,
            http_method="POST",
            route_name="library_import_vk",
            response_status=422,
            request_id="12345678-1234-5678-1234-567812345678",
        )
        self.client.force_login(self.superuser)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(reverse("admin_console_security"), {"q": "library_import_vk"})
        self.assertEqual(response.status_code, 200)
        page = renderer.call_args.args[2]["page"]
        self.assertEqual(page.paginator.count, 1)
        self.assertEqual(page.object_list[0].route_name, "library_import_vk")


    def test_global_security_search_matches_http_method_and_numeric_status(self):
        post_event = UserSecurityEvent.objects.create(
            user=self.target,
            username_snapshot=self.target.get_username(),
            event_type=UserSecurityEvent.EventType.ACCESS_BLOCKED,
            http_method="POST",
            route_name="library_import_vk",
            response_status=403,
        )
        UserSecurityEvent.objects.create(
            user=self.target,
            username_snapshot=self.target.get_username(),
            event_type=UserSecurityEvent.EventType.USER_ACTIVITY,
            http_method="GET",
            route_name="library",
            response_status=200,
        )
        self.client.force_login(self.superuser)

        for query in ("POST", "403"):
            with self.subTest(query=query), patch(
                "transfer.admin_console_views.render", return_value=HttpResponse("ok")
            ) as renderer:
                response = self.client.get(reverse("admin_console_security"), {"q": query})
            self.assertEqual(response.status_code, 200)
            page = renderer.call_args.args[2]["page"]
            self.assertEqual(list(page.object_list), [post_event])

    def test_global_security_timeline_filters_by_http_status(self):
        matching = UserSecurityEvent.objects.create(
            user=self.target, username_snapshot=self.target.get_username(),
            event_type=UserSecurityEvent.EventType.USER_ACTIVITY,
            route_name="library_import_vk", response_status=422,
        )
        UserSecurityEvent.objects.create(
            user=self.target, username_snapshot=self.target.get_username(),
            event_type=UserSecurityEvent.EventType.USER_ACTIVITY,
            route_name="library_import_vk", response_status=200,
        )
        UserSecurityEvent.objects.create(
            user=self.target, username_snapshot=self.target.get_username(),
            event_type=UserSecurityEvent.EventType.LOGIN_FAILED,
        )
        self.client.force_login(self.superuser)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(reverse("admin_console_security"), {"response_status": "422"})
        self.assertEqual(response.status_code, 200)
        context = renderer.call_args.args[2]
        self.assertEqual(list(context["page"].object_list), [matching])
        self.assertEqual(context["response_status"], "422")


    @override_settings(STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    })
    def test_global_security_pagination_preserves_search_and_status_filters(self):
        for index in range(51):
            UserSecurityEvent.objects.create(
                user=self.target, username_snapshot=self.target.get_username(),
                event_type=UserSecurityEvent.EventType.USER_ACTIVITY,
                route_name="library_import_vk", response_status=422,
                object_id=str(index),
            )
        self.client.force_login(self.superuser)
        response = self.client.get(
            reverse("admin_console_security"),
            {"q": "library_import_vk", "response_status": "422"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Страница 1 из 2")
        self.assertContains(response, "response_status=422")
        self.assertContains(response, "q=library_import_vk")

    def test_global_security_timeline_ignores_invalid_http_status(self):
        self.client.force_login(self.superuser)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(reverse("admin_console_security"), {"response_status": "700"})
        self.assertEqual(response.status_code, 200)
        context = renderer.call_args.args[2]
        self.assertEqual(context["response_status"], "")



    def test_user_detail_security_highlights_select_latest_ip_and_activity(self):
        older_ip = UserSecurityEvent.objects.create(
            user=self.target, username_snapshot=self.target.get_username(),
            event_type=UserSecurityEvent.EventType.LOGIN_SUCCEEDED,
            ip_address="198.51.100.10",
        )
        latest_ip = UserSecurityEvent.objects.create(
            user=self.target, username_snapshot=self.target.get_username(),
            event_type=UserSecurityEvent.EventType.USER_ACTIVITY,
            ip_address="203.0.113.44", http_method="POST",
            route_name="library_import_vk", response_status=422,
        )
        latest_activity = UserSecurityEvent.objects.create(
            user=self.target, username_snapshot=self.target.get_username(),
            event_type=UserSecurityEvent.EventType.USER_ACTIVITY,
            http_method="GET", route_name="library", response_status=200,
        )
        self.assertNotEqual(older_ip, latest_ip)
        self.client.force_login(self.superuser)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(reverse("admin_console_user_detail", args=[self.target.pk]))
        self.assertEqual(response.status_code, 200)
        context = renderer.call_args.args[2]
        self.assertEqual(context["latest_ip_event"], latest_ip)
        self.assertEqual(context["latest_activity_event"], latest_activity)

    def test_user_activity_can_be_filtered_by_user_agent(self):
        matching = UserSecurityEvent.objects.create(
            user=self.target, username_snapshot=self.target.get_username(),
            event_type=UserSecurityEvent.EventType.USER_ACTIVITY,
            http_method="GET", route_name="library",
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/154.0",
        )
        UserSecurityEvent.objects.create(
            user=self.target, username_snapshot=self.target.get_username(),
            event_type=UserSecurityEvent.EventType.USER_ACTIVITY,
            user_agent="Mozilla/5.0 (iPhone; CPU iPhone OS)",
        )
        self.client.force_login(self.superuser)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(
                reverse("admin_console_user_detail", args=[self.target.pk]),
                {"activity_user_agent": "Chrome/154"},
            )
        self.assertEqual(response.status_code, 200)
        context = renderer.call_args.args[2]
        self.assertEqual(context["security_events"], [matching])
        self.assertEqual(context["security_filters"]["activity_user_agent"], "Chrome/154")

    @override_settings(STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    })
    def test_user_activity_pagination_preserves_user_agent_filter(self):
        for index in range(21):
            UserSecurityEvent.objects.create(
                user=self.target, username_snapshot=self.target.get_username(),
                event_type=UserSecurityEvent.EventType.USER_ACTIVITY,
                user_agent=f"Chrome/154 test-client-{index}",
            )
        self.client.force_login(self.superuser)
        response = self.client.get(
            reverse("admin_console_user_detail", args=[self.target.pk]),
            {"activity_user_agent": "Chrome/154"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Страница 1 из 2")
        self.assertContains(response, "activity_user_agent=Chrome/154")

    def test_user_activity_can_be_filtered_by_request_id(self):
        request_id = "12345678-1234-5678-1234-567812345678"
        matching = UserSecurityEvent.objects.create(
            user=self.target, username_snapshot=self.target.get_username(),
            event_type=UserSecurityEvent.EventType.USER_ACTIVITY,
            http_method="POST", route_name="library_import_vk",
            request_id=request_id, response_status=422,
        )
        UserSecurityEvent.objects.create(
            user=self.target, username_snapshot=self.target.get_username(),
            event_type=UserSecurityEvent.EventType.USER_ACTIVITY,
            request_id="87654321-4321-8765-4321-876543218765",
        )
        self.client.force_login(self.superuser)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(
                reverse("admin_console_user_detail", args=[self.target.pk]),
                {"activity_request_id": request_id},
            )
        self.assertEqual(response.status_code, 200)
        context = renderer.call_args.args[2]
        self.assertEqual(context["security_events"], [matching])
        self.assertEqual(context["security_filters"]["activity_request_id"], request_id)

    def test_invalid_user_activity_request_id_is_ignored(self):
        self.client.force_login(self.superuser)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(
                reverse("admin_console_user_detail", args=[self.target.pk]),
                {"activity_request_id": "not-a-uuid"},
            )
        self.assertEqual(response.status_code, 200)
        context = renderer.call_args.args[2]
        self.assertEqual(context["security_filters"]["activity_request_id"], "")
        self.assertEqual(context["security_filters"]["activity_count"], 0)

    def test_user_detail_rejects_reversed_activity_date_range(self):
        UserSecurityEvent.objects.create(
            user=self.target, username_snapshot=self.target.get_username(),
            event_type=UserSecurityEvent.EventType.LOGIN_SUCCEEDED,
        )
        self.client.force_login(self.superuser)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(reverse("admin_console_user_detail", args=[self.target.pk]), {
                "activity_date_from": "2026-11-29", "activity_date_to": "2026-11-01",
            })
        self.assertEqual(response.status_code, 200)
        context = renderer.call_args.args[2]
        self.assertEqual(context["security_filters"]["activity_count"], 0)

    def test_invalid_user_activity_dates_are_cleared(self):
        self.client.force_login(self.superuser)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(reverse("admin_console_user_detail", args=[self.target.pk]), {
                "activity_date_from": "2026-99-99", "activity_date_to": "invalid",
            })
        self.assertEqual(response.status_code, 200)
        context = renderer.call_args.args[2]
        self.assertEqual(context["security_filters"]["activity_date_from"], "")
        self.assertEqual(context["security_filters"]["activity_date_to"], "")

    def test_user_detail_security_page_is_not_cacheable(self):
        self.client.force_login(self.superuser)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")):
            response = self.client.get(reverse("admin_console_user_detail", args=[self.target.pk]))
        self.assertIn("no-store", response["Cache-Control"])

    def test_security_views_are_not_cacheable(self):
        self.client.force_login(self.superuser)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")):
            response = self.client.get(reverse("admin_console_security"))
        self.assertIn("no-store", response["Cache-Control"])

    def test_malformed_date_filters_do_not_break_security_timeline(self):
        self.client.force_login(self.superuser)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(reverse("admin_console_security"), {
                "date_from": "2026-99-99", "date_to": "not-a-date",
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(renderer.call_args.args[2]["page"].paginator.count, 0)

    def test_security_timeline_rejects_reversed_date_range(self):
        UserSecurityEvent.objects.create(
            user=self.target, username_snapshot=self.target.get_username(),
            event_type=UserSecurityEvent.EventType.LOGIN_SUCCEEDED,
        )
        self.client.force_login(self.superuser)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(reverse("admin_console_security"), {
                "date_from": "2026-11-29", "date_to": "2026-11-01",
            })
        self.assertEqual(response.status_code, 200)
        context = renderer.call_args.args[2]
        self.assertEqual(context["page"].paginator.count, 0)
        self.assertEqual(context["date_from"], "2026-11-29")
        self.assertEqual(context["date_to"], "2026-11-01")

    def test_invalid_security_dates_are_cleared_from_filter_form(self):
        self.client.force_login(self.superuser)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(reverse("admin_console_security"), {
                "date_from": "2026-99-99", "date_to": "invalid",
            })
        self.assertEqual(response.status_code, 200)
        context = renderer.call_args.args[2]
        self.assertEqual(context["date_from"], "")
        self.assertEqual(context["date_to"], "")

    def test_access_blocked_events_are_searchable_and_rendered_as_blocked_requests(self):
        from uuid import uuid4

        request_id = uuid4()
        event = UserSecurityEvent.objects.create(
            user=self.target,
            username_snapshot=self.target.get_username(),
            event_type=UserSecurityEvent.EventType.ACCESS_BLOCKED,
            ip_address="203.0.113.77",
            user_agent="Blocked test client",
            http_method="GET",
            route_name="library",
            response_status=403,
            request_id=request_id,
        )
        self.client.force_login(self.superuser)

        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(
                reverse("admin_console_security"),
                {"response_status": "403"},
            )

        self.assertEqual(response.status_code, 200)
        context = renderer.call_args.args[2]
        self.assertEqual(list(context["page"].object_list), [event])
        rendered_event = context["page"].object_list[0]
        self.assertEqual(
            rendered_event.audit_url,
            f"{reverse('admin_console_audit')}?q={request_id}",
        )

