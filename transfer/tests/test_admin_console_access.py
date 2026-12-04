from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.db import DatabaseError
from django.http import HttpResponse
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from transfer.models import (
    AdminAuditEvent,
    LibraryPlaylist,
    LibraryProfile,
    LibraryTransfer,
    TransferJob,
)


@override_settings(
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        },
    }
)
class AdminConsoleAccessTests(TestCase):
    def setUp(self):
        self.user_model = get_user_model()
        self.regular_user = self.user_model.objects.create_user(
            username="regular", password="test-password"
        )
        self.staff_without_permissions = self.user_model.objects.create_user(
            username="staff-limited", password="test-password", is_staff=True
        )
        self.staff_viewer = self.user_model.objects.create_user(
            username="staff-viewer", password="test-password", is_staff=True
        )
        permission = self.staff_viewer.user_permissions
        content_type = ContentType.objects.get_for_model(TransferJob)
        permission.add(Permission.objects.get(
            content_type=content_type, codename="view_transferjob"
        ))

    def test_anonymous_user_cannot_open_control_panel(self):
        response = self.client.get(reverse("admin_console"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response.url)

    def test_regular_authenticated_user_cannot_open_control_panel(self):
        self.client.force_login(self.regular_user)
        response = self.client.get(reverse("admin_console"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response.url)

    def test_staff_without_permissions_cannot_open_control_panel(self):
        self.client.force_login(self.staff_without_permissions)
        response = self.client.get(reverse("admin_console"))
        self.assertEqual(response.status_code, 403)

    def test_staff_with_scoped_permission_can_open_only_authorized_section(self):
        self.client.force_login(self.staff_viewer)
        with patch(
            "transfer.admin_console_views.render",
            return_value=HttpResponse("ok"),
        ) as render_view:
            response = self.client.get(reverse("admin_console"))
        self.assertEqual(response.status_code, 200)
        context = render_view.call_args.args[2]
        self.assertTrue(context["can_view_jobs"])
        self.assertFalse(context["can_view_users"])
        self.assertFalse(context["can_view_library"])
        self.assertFalse(context["can_view_audit"])

    def test_jobs_page_includes_library_transfer_queue_for_library_viewers(self):
        library_permission = Permission.objects.get(
            content_type=ContentType.objects.get_for_model(LibraryProfile),
            codename="view_libraryprofile",
        )
        self.staff_viewer.user_permissions.add(library_permission)
        profile = LibraryProfile.objects.create(session_fingerprint="l" * 64)
        playlist = LibraryPlaylist.objects.create(
            profile=profile,
            title="Admin library queue fixture",
            provider=LibraryPlaylist.Provider.VK,
        )
        LibraryTransfer.objects.create(
            profile=profile,
            source_playlist=playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.QUEUED,
            stage="queued",
            stage_detail="Ожидает свободного обработчика",
            total=3,
        )
        self.client.force_login(self.staff_viewer)

        response = self.client.get(reverse("admin_console_jobs"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Admin library queue fixture")
        self.assertTrue(response.context["can_view_library_transfers"])
        self.assertEqual(response.context["library_transfer_summary"]["queued"], 1)
        self.assertEqual(len(response.context["library_transfers"]), 1)

    def test_jobs_page_hides_library_transfers_without_library_permission(self):
        profile = LibraryProfile.objects.create(session_fingerprint="m" * 64)
        playlist = LibraryPlaylist.objects.create(
            profile=profile,
            title="Private library queue fixture",
            provider=LibraryPlaylist.Provider.VK,
        )
        LibraryTransfer.objects.create(
            profile=profile,
            source_playlist=playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.QUEUED,
            stage="queued",
            total=1,
        )
        self.client.force_login(self.staff_viewer)

        response = self.client.get(reverse("admin_console_jobs"))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Private library queue fixture")
        self.assertFalse(response.context["can_view_library_transfers"])
        self.assertEqual(response.context["library_transfers"], [])

    def test_user_list_filters_by_status_and_staff_access(self):
        content_type = ContentType.objects.get_for_model(self.user_model)
        self.staff_viewer.user_permissions.add(
            Permission.objects.get(content_type=content_type, codename="view_user")
        )
        self.user_model.objects.create_user(username="inactive-member", is_active=False)
        self.user_model.objects.create_user(username="active-member")
        self.client.force_login(self.staff_viewer)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(reverse("admin_console_users"), {
                "status": "active", "access": "users",
            })
        self.assertEqual(response.status_code, 200)
        page = renderer.call_args.args[2]["page"]
        self.assertEqual(page.paginator.count, 2)
        self.assertTrue(all(item.is_active and not item.is_staff for item in page.object_list))

    def test_user_list_can_filter_active_account_bans_separately(self):
        content_type = ContentType.objects.get_for_model(self.user_model)
        self.staff_viewer.user_permissions.add(
            Permission.objects.get(content_type=content_type, codename="view_user")
        )
        restricted = self.user_model.objects.create_user(username="restricted-member")
        self.user_model.objects.create_user(username="ordinary-member")
        from transfer.models import UserAccountBan
        UserAccountBan.objects.create(
            user=restricted, reason="Проверка", created_by=self.staff_viewer
        )
        self.client.force_login(self.staff_viewer)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(reverse("admin_console_users"), {"status": "banned"})
        self.assertEqual(response.status_code, 200)
        context = renderer.call_args.args[2]
        self.assertEqual(context["status"], "banned")
        self.assertEqual(context["page"].paginator.count, 1)
        account = context["page"].object_list[0]
        self.assertEqual(account.pk, restricted.pk)
        self.assertTrue(account.has_active_ban)

    def test_user_activation_rolls_back_when_audit_write_fails(self):
        root = self.user_model.objects.create_superuser(
            username="atomic-root", email="atomic-root@example.test", password="test-password"
        )
        target = self.user_model.objects.create_user(username="atomic-target", is_active=False)
        self.client.force_login(root)

        with (
            patch(
                "transfer.admin_console_views.AdminAuditEvent.objects.create",
                side_effect=DatabaseError("audit storage unavailable"),
            ),
            self.assertRaises(DatabaseError),
        ):
            self.client.post(reverse("admin_console_toggle_user", args=[target.pk]), {"is_active": "1"})

        target.refresh_from_db()
        self.assertFalse(target.is_active)
        self.assertFalse(AdminAuditEvent.objects.filter(
            action="user.activated", target_id=str(target.pk)
        ).exists())

    def test_account_ban_creation_rolls_back_when_audit_write_fails(self):
        from transfer.models import UserAccountBan

        root = self.user_model.objects.create_superuser(
            username="atomic-ban-root", email="atomic-ban-root@example.test", password="test-password"
        )
        target = self.user_model.objects.create_user(username="atomic-ban-target")
        self.client.force_login(root)

        with (
            patch(
                "transfer.admin_console_views.AdminAuditEvent.objects.create",
                side_effect=DatabaseError("audit storage unavailable"),
            ),
            self.assertRaises(DatabaseError),
        ):
            self.client.post(
                reverse("admin_console_create_account_ban", args=[target.pk]),
                {"reason": "Проверка целостности", "duration_hours": "24"},
            )

        self.assertFalse(UserAccountBan.objects.filter(user=target).exists())
        self.assertFalse(AdminAuditEvent.objects.filter(
            action="user.account_banned", target_id=str(target.pk)
        ).exists())

    def test_account_ban_revocation_rolls_back_when_audit_write_fails(self):
        from transfer.models import UserAccountBan

        root = self.user_model.objects.create_superuser(
            username="atomic-revoke-root", email="atomic-revoke-root@example.test",
            password="test-password",
        )
        target = self.user_model.objects.create_user(username="atomic-revoke-target")
        ban = UserAccountBan.objects.create(
            user=target, reason="Проверка отката", created_by=root
        )
        self.client.force_login(root)

        with (
            patch(
                "transfer.admin_console_views.AdminAuditEvent.objects.create",
                side_effect=DatabaseError("audit storage unavailable"),
            ),
            self.assertRaises(DatabaseError),
        ):
            self.client.post(
                reverse("admin_console_revoke_account_ban", args=[target.pk, ban.pk])
            )

        ban.refresh_from_db()
        self.assertIsNone(ban.revoked_at)
        self.assertIsNone(ban.revoked_by)
        self.assertFalse(AdminAuditEvent.objects.filter(
            action="user.account_ban_revoked", target_id=str(target.pk)
        ).exists())

    def test_user_detail_requires_user_view_permission(self):
        self.client.force_login(self.staff_viewer)
        response = self.client.get(reverse("admin_console_user_detail", args=[self.regular_user.pk]))
        self.assertEqual(response.status_code, 403)

    def test_user_detail_is_available_to_staff_with_user_view_permission(self):
        content_type = ContentType.objects.get_for_model(self.user_model)
        self.staff_viewer.user_permissions.add(
            Permission.objects.get(content_type=content_type, codename="view_user")
        )
        self.client.force_login(self.staff_viewer)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as render_view:
            response = self.client.get(reverse("admin_console_user_detail", args=[self.regular_user.pk]))
        self.assertEqual(response.status_code, 200)
        context = render_view.call_args.args[2]
        self.assertEqual(context["account"].pk, self.regular_user.pk)
        self.assertFalse(context["can_toggle_account"])


    def test_user_detail_uses_shared_human_readable_audit_action_labels(self):
        content_type = ContentType.objects.get_for_model(self.user_model)
        self.staff_viewer.user_permissions.add(
            Permission.objects.get(content_type=content_type, codename="view_user")
        )
        AdminAuditEvent.objects.create(
            actor=self.staff_viewer,
            action="events.acknowledged",
            target_type=self.user_model._meta.label,
            target_id=str(self.regular_user.pk),
        )
        AdminAuditEvent.objects.create(
            actor=self.staff_viewer,
            action="privilege.change_rejected",
            target_type=self.user_model._meta.label,
            target_id=str(self.regular_user.pk),
        )
        self.client.force_login(self.staff_viewer)

        with patch(
            "transfer.admin_console_views.render",
            return_value=HttpResponse("ok"),
        ) as renderer:
            response = self.client.get(
                reverse("admin_console_user_detail", args=[self.regular_user.pk])
            )

        self.assertEqual(response.status_code, 200)
        audit_events = {
            event.action: event.action_label
            for event in renderer.call_args.args[2]["audit_events"]
        }
        self.assertEqual(
            audit_events["privilege.change_rejected"],
            "Отклонена попытка изменения привилегий",
        )
        self.assertEqual(
            audit_events["events.acknowledged"],
            "Событие отмечено как проверенное",
        )

    def test_user_detail_rejects_regular_users(self):
        self.client.force_login(self.regular_user)
        response = self.client.get(reverse("admin_console_user_detail", args=[self.regular_user.pk]))
        self.assertEqual(response.status_code, 302)

    
    def test_user_group_assignment_rejects_self_and_superuser_targets(self):
        content_type = ContentType.objects.get_for_model(self.user_model)
        self.staff_viewer.user_permissions.add(
            Permission.objects.get(content_type=content_type, codename="change_user"),
            Permission.objects.get(
                content_type=ContentType.objects.get_for_model(Group), codename="view_group"
            ),
        )
        role = Group.objects.create(name="Read-only assignment role")
        self.client.force_login(self.staff_viewer)

        self_response = self.client.post(
            reverse("admin_console_update_user_groups", args=[self.staff_viewer.pk]),
            {"groups": [str(role.pk)]},
        )
        root = self.user_model.objects.create_superuser(
            username="protected-role-root", email="protected-role-root@example.test",
            password="test-password",
        )
        root_response = self.client.post(
            reverse("admin_console_update_user_groups", args=[root.pk]),
            {"groups": [str(role.pk)]},
        )

        self.assertEqual(self_response.status_code, 403)
        self.assertEqual(root_response.status_code, 403)
        self.assertFalse(self.staff_viewer.groups.filter(pk=role.pk).exists())
        self.assertFalse(root.groups.filter(pk=role.pk).exists())

    def test_user_group_assignment_rejects_roles_with_mutating_permissions(self):
        content_type = ContentType.objects.get_for_model(self.user_model)
        self.staff_viewer.user_permissions.add(
            Permission.objects.get(content_type=content_type, codename="change_user"),
            Permission.objects.get(
                content_type=ContentType.objects.get_for_model(Group), codename="view_group"
            ),
        )
        dangerous_role = Group.objects.create(name="Unsafe assignment role")
        dangerous_role.permissions.add(
            Permission.objects.get(content_type=content_type, codename="change_user")
        )
        self.client.force_login(self.staff_viewer)

        response = self.client.post(
            reverse("admin_console_update_user_groups", args=[self.regular_user.pk]),
            {"groups": [str(dangerous_role.pk)]},
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(self.regular_user.groups.filter(pk=dangerous_role.pk).exists())
        self.assertFalse(AdminAuditEvent.objects.filter(
            action="user.groups_updated", target_id=str(self.regular_user.pk)
        ).exists())

    def test_user_group_assignment_rolls_back_when_audit_write_fails(self):
        content_type = ContentType.objects.get_for_model(self.user_model)
        self.staff_viewer.user_permissions.add(
            Permission.objects.get(content_type=content_type, codename="change_user"),
            Permission.objects.get(
                content_type=ContentType.objects.get_for_model(Group), codename="view_group"
            ),
        )
        role = Group.objects.create(name="Atomic assignment role")
        self.client.force_login(self.staff_viewer)

        with (
            patch(
                "transfer.admin_console_views.AdminAuditEvent.objects.create",
                side_effect=DatabaseError("audit storage unavailable"),
            ),
            self.assertRaises(DatabaseError),
        ):
            self.client.post(
                reverse("admin_console_update_user_groups", args=[self.regular_user.pk]),
                {"groups": [str(role.pk)]},
            )

        self.assertFalse(self.regular_user.groups.filter(pk=role.pk).exists())
        self.assertFalse(AdminAuditEvent.objects.filter(
            action="user.groups_updated", target_id=str(self.regular_user.pk)
        ).exists())

    def test_groups_page_requires_group_view_permission(self):
        self.client.force_login(self.staff_viewer)
        self.assertEqual(self.client.get(reverse("admin_console_groups")).status_code, 403)

    def test_audit_view_permission_is_available_for_safe_roles(self):
        content_type = ContentType.objects.get_for_model(Group)
        self.staff_viewer.user_permissions.add(
            Permission.objects.get(content_type=content_type, codename="view_group"),
        )
        self.client.force_login(self.staff_viewer)

        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(reverse("admin_console_groups"))

        self.assertEqual(response.status_code, 200)
        safe_permissions = renderer.call_args.args[2]["safe_permissions"]
        audit_permission = next(
            item for item in safe_permissions if item.codename == "view_adminauditevent"
        )
        self.assertEqual(audit_permission.content_type.model, "adminauditevent")

    def test_group_creation_only_accepts_allowlisted_read_permissions(self):
        content_type = ContentType.objects.get_for_model(Group)
        self.staff_viewer.user_permissions.add(
            Permission.objects.get(content_type=content_type, codename="add_group"),
            Permission.objects.get(content_type=content_type, codename="view_group"),
        )
        self.client.force_login(self.staff_viewer)
        safe_permission = Permission.objects.get(
            content_type=ContentType.objects.get_for_model(TransferJob),
            codename="view_transferjob",
        )
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")):
            response = self.client.post(reverse("admin_console_create_group"), {
                "name": "Операторы очереди",
                "permissions": [str(safe_permission.pk)],
            })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], reverse("admin_console_groups"))
        group = Group.objects.get(name="Операторы очереди")
        self.assertEqual(list(group.permissions.values_list("pk", flat=True)), [safe_permission.pk])

    def test_group_creation_rejects_mutating_permissions(self):
        content_type = ContentType.objects.get_for_model(Group)
        self.staff_viewer.user_permissions.add(
            Permission.objects.get(content_type=content_type, codename="add_group"),
            Permission.objects.get(content_type=content_type, codename="view_group"),
        )
        self.client.force_login(self.staff_viewer)
        dangerous = Permission.objects.get(
            content_type=ContentType.objects.get_for_model(self.user_model),
            codename="change_user",
        )
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")):
            response = self.client.post(reverse("admin_console_create_group"), {
                "name": "Опасная роль",
                "permissions": [str(dangerous.pk)],
            })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], reverse("admin_console_groups"))
        self.assertFalse(Group.objects.filter(name="Опасная роль").exists())

    def test_group_creation_requires_add_group_permission(self):
        self.client.force_login(self.staff_viewer)
        response = self.client.post(reverse("admin_console_create_group"), {
            "name": "Нет доступа",
            "permissions": [],
        })
        self.assertEqual(response.status_code, 403)

    def test_staff_dashboard_does_not_expose_superuser_operational_analytics(self):
        self.client.force_login(self.staff_viewer)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(reverse("admin_console"))
        self.assertEqual(response.status_code, 200)
        context = renderer.call_args.args[2]
        self.assertFalse(context["can_view_operational_analytics"])
        self.assertIsNone(context["request_error_counts"])
        self.assertEqual(context["top_error_routes"], [])
        self.assertEqual(context["recent_request_errors"], [])

    def test_dashboard_uses_human_readable_audit_action_labels(self):
        permission = Permission.objects.get(
            content_type=ContentType.objects.get_for_model(AdminAuditEvent),
            codename="view_adminauditevent",
        )
        self.staff_viewer.user_permissions.add(permission)
        AdminAuditEvent.objects.create(
            actor=self.staff_viewer,
            action="privilege.change_rejected",
            target_type="auth.User",
            target_id="996",
        )
        self.client.force_login(self.staff_viewer)

        with patch(
            "transfer.admin_console_views.render",
            return_value=HttpResponse("ok"),
        ) as renderer:
            response = self.client.get(reverse("admin_console"))

        self.assertEqual(response.status_code, 200)
        event = renderer.call_args.args[2]["recent_events"][0]
        self.assertEqual(
            event.action_label,
            "Отклонена попытка изменения привилегий",
        )

    def test_staff_panel_responses_are_not_cacheable(self):
        self.client.force_login(self.staff_viewer)
        with patch(
            "transfer.admin_console_views.render",
            return_value=HttpResponse("ok"),
        ):
            response = self.client.get(reverse("admin_console"))
        self.assertIn("no-store", response["Cache-Control"])

    def test_audit_permission_displays_navigation_and_dashboard_link(self):
        permission = Permission.objects.get(
            content_type=ContentType.objects.get_for_model(AdminAuditEvent),
            codename="view_adminauditevent",
        )
        self.staff_viewer.user_permissions.add(permission)
        self.client.force_login(self.staff_viewer)

        with patch(
            "django.contrib.staticfiles.storage.staticfiles_storage.url",
            side_effect=lambda path: f"/static/{path}",
        ):
            response = self.client.get(reverse("admin_console"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse("admin_console_audit"), count=2)

    def test_audit_log_redacts_network_identifiers_from_staff_roles(self):
        permission = Permission.objects.get(
            content_type=ContentType.objects.get_for_model(AdminAuditEvent),
            codename="view_adminauditevent",
        )
        self.staff_viewer.user_permissions.add(permission)
        AdminAuditEvent.objects.create(
            actor=self.staff_viewer,
            action="security.ip_banned",
            target_type="transfer.UserIPBan",
            target_id="42",
            metadata={
                "ip_address": "203.0.113.77",
                "reason": "manual review",
                "nested": {"user_agent": "private browser"},
            },
        )

        self.client.force_login(self.staff_viewer)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(reverse("admin_console_audit"))
        self.assertEqual(response.status_code, 200)
        staff_event = renderer.call_args.args[2]["page"].object_list[0]
        self.assertEqual(staff_event.display_metadata["ip_address"], "[скрыто]")
        self.assertEqual(staff_event.display_metadata["nested"]["user_agent"], "[скрыто]")
        self.assertEqual(staff_event.display_metadata["reason"], "manual review")
        self.assertEqual(staff_event.action_label, "IP-адрес заблокирован")

        root = self.user_model.objects.create_superuser(
            username="audit-root", email="audit-root@example.test", password="test-password"
        )
        self.client.force_login(root)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(reverse("admin_console_audit"))
        self.assertEqual(response.status_code, 200)
        root_event = renderer.call_args.args[2]["page"].object_list[0]
        self.assertEqual(root_event.display_metadata["ip_address"], "203.0.113.77")
        self.assertEqual(root_event.display_metadata["nested"]["user_agent"], "private browser")
        self.assertIn('"ip_address": "203.0.113.77"', root_event.display_metadata_text)
        self.assertIn('"user_agent": "private browser"', root_event.display_metadata_text)

    def test_audit_metadata_redacts_secret_key_variants_for_every_admin_role(self):
        permission = Permission.objects.get(
            content_type=ContentType.objects.get_for_model(AdminAuditEvent),
            codename="view_adminauditevent",
        )
        self.staff_viewer.user_permissions.add(permission)
        secret_metadata = {
            "oauth_access_token": "access-secret",
            "refreshToken": "refresh-secret",
            "client-Secret": "client-secret",
            "apiKey": "api-secret",
            "nested": [
                {"Authorization": "Bearer private-secret"},
                {"session_id": "session-secret"},
                {"privateKey": "private-key-secret"},
            ],
            "x_forwarded_for": "198.51.100.10",
            "x-real-ip": "198.51.100.11",
            "provider_error": (
                "accessToken=access-inline refreshToken:refresh-inline "
                "apiKey=api-inline sessionId=session-inline privateKey=private-inline"
            ),
            "provider_url": (
                "https://provider.test/callback?refreshToken=query-refresh"
                "&privateKey=query-private&apiKey=query-api"
            ),
            "provider_error_aliases": (
                "token=plain-token secret=plain-secret api_token=api-token"
                " webhook_secret=webhook-secret signingKey=signing-secret"
            ),
            "provider_url_aliases": (
                "https://provider.test/callback?token=query-token"
                "&secret=query-secret&api_token=query-api-token"
            ),
        }
        event = AdminAuditEvent.objects.create(
            actor=self.staff_viewer,
            action="security.credentials_checked",
            target_type="security",
            target_id="credential-redaction",
            metadata=secret_metadata,
        )

        self.client.force_login(self.staff_viewer)
        with patch(
            "transfer.admin_console_views.render",
            return_value=HttpResponse("ok"),
        ) as renderer:
            response = self.client.get(reverse("admin_console_audit"), {"q": event.action})

        self.assertEqual(response.status_code, 200)
        staff_event = renderer.call_args.args[2]["page"].object_list[0]
        self.assertEqual(staff_event.display_metadata["oauth_access_token"], "[скрыто]")
        self.assertEqual(staff_event.display_metadata["refreshToken"], "[скрыто]")
        self.assertEqual(staff_event.display_metadata["client-Secret"], "[скрыто]")
        self.assertEqual(staff_event.display_metadata["apiKey"], "[скрыто]")
        self.assertEqual(staff_event.display_metadata["nested"][0]["Authorization"], "[скрыто]")
        self.assertEqual(staff_event.display_metadata["nested"][1]["session_id"], "[скрыто]")
        self.assertEqual(staff_event.display_metadata["nested"][2]["privateKey"], "[скрыто]")
        self.assertEqual(staff_event.display_metadata["x_forwarded_for"], "[скрыто]")
        self.assertEqual(staff_event.display_metadata["x-real-ip"], "[скрыто]")
        self.assertEqual(
            staff_event.display_metadata["provider_error"],
            "accessToken=[скрыто] refreshToken:[скрыто] apiKey=[скрыто] "
            "sessionId=[скрыто] privateKey=[скрыто]",
        )
        self.assertEqual(
            staff_event.display_metadata["provider_url"],
            "https://provider.test/callback?refreshToken=[скрыто]"
            "&privateKey=[скрыто]&apiKey=[скрыто]",
        )
        self.assertEqual(
            staff_event.display_metadata["provider_error_aliases"],
            "token=[скрыто] secret=[скрыто] api_token=[скрыто] "
            "webhook_secret=[скрыто] signingKey=[скрыто]",
        )
        self.assertEqual(
            staff_event.display_metadata["provider_url_aliases"],
            "https://provider.test/callback?token=[скрыто]"
            "&secret=[скрыто]&api_token=[скрыто]",
        )

        root = self.user_model.objects.create_superuser(
            username="credential-audit-root",
            email="credential-audit-root@example.test",
            password="test-password",
        )
        self.client.force_login(root)
        with patch(
            "transfer.admin_console_views.render",
            return_value=HttpResponse("ok"),
        ) as renderer:
            response = self.client.get(reverse("admin_console_audit"), {"q": event.action})

        self.assertEqual(response.status_code, 200)
        root_event = renderer.call_args.args[2]["page"].object_list[0]
        self.assertEqual(root_event.display_metadata["oauth_access_token"], "[скрыто]")
        self.assertEqual(root_event.display_metadata["nested"][0]["Authorization"], "[скрыто]")
        self.assertEqual(root_event.display_metadata["x_forwarded_for"], "198.51.100.10")
        self.assertIn("[скрыто]", root_event.display_metadata["provider_error"])
        self.assertNotIn("query-refresh", root_event.display_metadata["provider_url"])
        self.assertNotIn("query-private", root_event.display_metadata["provider_url"])
        self.assertNotIn("query-api", root_event.display_metadata["provider_url"])

    def test_audit_action_labels_cover_security_and_event_center_operations(self):
        permission = Permission.objects.get(
            content_type=ContentType.objects.get_for_model(AdminAuditEvent),
            codename="view_adminauditevent",
        )
        self.staff_viewer.user_permissions.add(permission)
        actions = {
            "security.ip_bans_viewed": "Просмотрен реестр IP-блокировок",
            "security.events_viewed": "Просмотрен журнал безопасности",
            "events.center_viewed": "Открыт центр событий",
            "events.acknowledged": "Событие отмечено как проверенное",
            "role.deleted": "Роль удалена",
        }
        AdminAuditEvent.objects.bulk_create([
            AdminAuditEvent(actor=self.staff_viewer, action=action)
            for action in actions
        ])
        self.client.force_login(self.staff_viewer)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(reverse("admin_console_audit"))
        self.assertEqual(response.status_code, 200)
        labels = {
            event.action: event.action_label
            for event in renderer.call_args.args[2]["page"].object_list
        }
        self.assertEqual(labels, actions)

    def test_audit_search_does_not_expose_metadata_search_to_staff(self):
        permission = Permission.objects.get(
            content_type=ContentType.objects.get_for_model(AdminAuditEvent),
            codename="view_adminauditevent",
        )
        self.staff_viewer.user_permissions.add(permission)
        AdminAuditEvent.objects.create(
            actor=self.staff_viewer,
            action="privilege.change_rejected",
            target_type="auth.User",
            target_id="991",
            metadata={"reason": "metadata-only-marker"},
        )
        self.client.force_login(self.staff_viewer)

        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(reverse("admin_console_audit"), {"q": "metadata-only-marker"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(renderer.call_args.args[2]["page"].paginator.count, 0)

        root = self.user_model.objects.create_superuser(
            username="audit-search-root", email="audit-search-root@example.test",
            password="test-password",
        )
        self.client.force_login(root)
        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(reverse("admin_console_audit"), {"q": "metadata-only-marker"})

        self.assertEqual(response.status_code, 200)
        page = renderer.call_args.args[2]["page"]
        self.assertEqual(page.paginator.count, 1)
        self.assertEqual(page.object_list[0].action_label, "Отклонена попытка изменения привилегий")

    def test_audit_filters_action_actor_target_and_date_range(self):
        permission = Permission.objects.get(
            content_type=ContentType.objects.get_for_model(AdminAuditEvent),
            codename="view_adminauditevent",
        )
        self.staff_viewer.user_permissions.add(permission)
        matching = AdminAuditEvent.objects.create(
            actor=self.staff_viewer,
            action="privilege.change_rejected",
            target_type="auth.User",
            target_id="992",
            metadata={"reason": "password_confirmation_failed"},
        )
        AdminAuditEvent.objects.create(
            actor=self.staff_viewer,
            action="role.created",
            target_type="auth.Group",
            target_id="993",
        )
        self.client.force_login(self.staff_viewer)
        matching_local_date = timezone.localtime(matching.created_at).date().isoformat()

        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(reverse("admin_console_audit"), {
                "action": "privilege.change_rejected",
                "actor": "staff-viewer",
                "target_type": "auth.User",
                "date_from": matching_local_date,
                "date_to": matching_local_date,
            })

        self.assertEqual(response.status_code, 200)
        context = renderer.call_args.args[2]
        self.assertEqual(context["page"].paginator.count, 1)
        self.assertEqual(context["page"].object_list[0].pk, matching.pk)
        self.assertEqual(context["action"], "privilege.change_rejected")
        self.assertEqual(context["target_type"], "auth.User")

    def test_audit_filter_action_options_use_human_readable_labels(self):
        permission = Permission.objects.get(
            content_type=ContentType.objects.get_for_model(AdminAuditEvent),
            codename="view_adminauditevent",
        )
        self.staff_viewer.user_permissions.add(permission)
        AdminAuditEvent.objects.create(
            actor=self.staff_viewer,
            action="privilege.change_rejected",
            target_type="auth.User",
            target_id="995",
        )
        self.client.force_login(self.staff_viewer)

        response = self.client.get(reverse("admin_console_audit"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            '<option value="privilege.change_rejected" >Отклонена попытка изменения привилегий</option>',
            html=False,
        )
        self.assertEqual(
            next(
                item for item in response.context["action_options"]
                if item["value"] == "privilege.change_rejected"
            )["label"],
            "Отклонена попытка изменения привилегий",
        )

    def test_audit_pagination_preserves_active_filters(self):
        permission = Permission.objects.get(
            content_type=ContentType.objects.get_for_model(AdminAuditEvent),
            codename="view_adminauditevent",
        )
        self.staff_viewer.user_permissions.add(permission)
        AdminAuditEvent.objects.bulk_create([
            AdminAuditEvent(
                actor=self.staff_viewer,
                action="role.created",
                target_type="auth.Group",
                target_id=str(index),
            )
            for index in range(51)
        ])
        self.client.force_login(self.staff_viewer)

        response = self.client.get(reverse("admin_console_audit"), {
            "action": "role.created",
            "actor": "staff-viewer",
            "target_type": "auth.Group",
            "date_from": "2026-01-01",
            "date_to": "2026-12-31",
        })

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["page"].has_next())
        self.assertContains(response, "?page=2")
        self.assertContains(response, "action=role.created")
        self.assertContains(response, "actor=staff-viewer")
        self.assertContains(response, "target_type=auth.Group")
        self.assertContains(response, "date_from=2026-01-01")
        self.assertContains(response, "date_to=2026-12-31")

    def test_audit_invalid_date_range_returns_empty_page_without_error(self):
        permission = Permission.objects.get(
            content_type=ContentType.objects.get_for_model(AdminAuditEvent),
            codename="view_adminauditevent",
        )
        self.staff_viewer.user_permissions.add(permission)
        AdminAuditEvent.objects.create(
            actor=self.staff_viewer,
            action="role.created",
            target_type="auth.Group",
            target_id="994",
        )
        self.client.force_login(self.staff_viewer)

        with patch("transfer.admin_console_views.render", return_value=HttpResponse("ok")) as renderer:
            response = self.client.get(reverse("admin_console_audit"), {
                "date_from": "2026-12-02",
                "date_to": "2026-12-01",
            })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(renderer.call_args.args[2]["page"].paginator.count, 0)

    def test_empty_safe_role_can_be_deleted_and_audited(self):
        root = self.user_model.objects.create_superuser(
            username="role-delete-root", email="role-delete-root@example.test", password="test-password"
        )
        role = Group.objects.create(name="Empty safe role")
        self.client.force_login(root)

        response = self.client.post(reverse("admin_console_delete_group", args=[role.pk]))

        self.assertEqual(response.status_code, 302)
        self.assertFalse(Group.objects.filter(pk=role.pk).exists())
        self.assertTrue(AdminAuditEvent.objects.filter(
            actor=root,
            action="role.deleted",
            target_id=str(role.pk),
            metadata__before__name="Empty safe role",
        ).exists())

    def test_role_with_members_cannot_be_deleted(self):
        root = self.user_model.objects.create_superuser(
            username="role-member-root", email="role-member-root@example.test", password="test-password"
        )
        role = Group.objects.create(name="Assigned safe role")
        member = self.user_model.objects.create_user(username="role-member")
        member.groups.add(role)
        self.client.force_login(root)

        response = self.client.post(reverse("admin_console_delete_group", args=[role.pk]))

        self.assertEqual(response.status_code, 302)
        self.assertTrue(Group.objects.filter(pk=role.pk).exists())
        self.assertFalse(AdminAuditEvent.objects.filter(
            action="role.deleted", target_id=str(role.pk)
        ).exists())

    def test_role_deletion_rolls_back_when_audit_write_fails(self):
        root = self.user_model.objects.create_superuser(
            username="role-audit-root", email="role-audit-root@example.test", password="test-password"
        )
        role = Group.objects.create(name="Audit protected role")
        self.client.force_login(root)

        with (
            patch(
                "transfer.admin_console_views.AdminAuditEvent.objects.create",
                side_effect=DatabaseError("audit storage unavailable"),
            ),
            self.assertRaises(DatabaseError),
        ):
            self.client.post(reverse("admin_console_delete_group", args=[role.pk]))

        self.assertTrue(Group.objects.filter(pk=role.pk).exists())
        self.assertFalse(AdminAuditEvent.objects.filter(
            action="role.deleted", target_id=str(role.pk)
        ).exists())


    def test_account_ban_endpoints_are_post_only_and_permission_scoped(self):
        from transfer.models import UserAccountBan

        root = self.user_model.objects.create_superuser(
            username="ban-endpoint-root", email="ban-endpoint-root@example.test",
            password="test-password",
        )
        target = self.user_model.objects.create_user(username="ban-endpoint-target")
        ban = UserAccountBan.objects.create(
            user=target, reason="Endpoint guard", created_by=root
        )
        self.client.force_login(root)

        create_url = reverse("admin_console_create_account_ban", args=[target.pk])
        revoke_url = reverse(
            "admin_console_revoke_account_ban", args=[target.pk, ban.pk]
        )
        self.assertEqual(self.client.get(create_url).status_code, 405)
        self.assertEqual(self.client.get(revoke_url).status_code, 405)

        limited_staff = self.user_model.objects.create_user(
            username="ban-limited-staff", is_staff=True
        )
        self.client.force_login(limited_staff)
        self.assertEqual(
            self.client.post(create_url, {"reason": "Unauthorized"}).status_code,
            403,
        )
        self.assertEqual(self.client.post(revoke_url).status_code, 403)

        ban.refresh_from_db()
        self.assertIsNone(ban.revoked_at)
        self.assertFalse(UserAccountBan.objects.filter(
            user=target, reason="Unauthorized"
        ).exists())

    def test_account_ban_endpoints_require_csrf_tokens(self):
        from transfer.models import UserAccountBan

        root = self.user_model.objects.create_superuser(
            username="ban-csrf-root", email="ban-csrf-root@example.test",
            password="test-password",
        )
        target = self.user_model.objects.create_user(username="ban-csrf-target")
        ban = UserAccountBan.objects.create(
            user=target, reason="CSRF guard", created_by=root
        )
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(root)

        create_response = csrf_client.post(
            reverse("admin_console_create_account_ban", args=[target.pk]),
            {"reason": "Forged request"},
        )
        revoke_response = csrf_client.post(
            reverse("admin_console_revoke_account_ban", args=[target.pk, ban.pk])
        )

        self.assertEqual(create_response.status_code, 403)
        self.assertEqual(revoke_response.status_code, 403)
        self.assertFalse(UserAccountBan.objects.filter(
            user=target, reason="Forged request"
        ).exists())
        ban.refresh_from_db()
        self.assertIsNone(ban.revoked_at)
        self.assertFalse(AdminAuditEvent.objects.filter(
            action__in=["user.account_banned", "user.account_ban_revoked"],
            target_id=str(target.pk),
        ).exists())

    def test_account_ban_cannot_target_actor_or_superuser(self):
        from transfer.models import UserAccountBan

        root = self.user_model.objects.create_superuser(
            username="ban-protected-root", email="ban-protected-root@example.test",
            password="test-password",
        )
        other_root = self.user_model.objects.create_superuser(
            username="ban-protected-other", email="ban-protected-other@example.test",
            password="test-password",
        )
        self.client.force_login(root)

        for protected_target in (root, other_root):
            response = self.client.post(
                reverse("admin_console_create_account_ban", args=[protected_target.pk]),
                {"reason": "Must be rejected"},
            )
            self.assertEqual(response.status_code, 403)

        self.assertFalse(UserAccountBan.objects.exists())
        self.assertFalse(AdminAuditEvent.objects.filter(
            action="user.account_banned"
        ).exists())

    def test_account_ban_validation_rejects_blank_reason_and_invalid_duration(self):
        from transfer.models import UserAccountBan

        root = self.user_model.objects.create_superuser(
            username="ban-validation-root", email="ban-validation-root@example.test",
            password="test-password",
        )
        target = self.user_model.objects.create_user(username="ban-validation-target")
        self.client.force_login(root)
        url = reverse("admin_console_create_account_ban", args=[target.pk])

        for payload in (
            {"reason": "   ", "duration_hours": "24"},
            {"reason": "Invalid duration", "duration_hours": "8761"},
            {"reason": "Invalid duration", "duration_hours": "1.5"},
            {"reason": "Invalid duration", "duration_hours": "-1"},
        ):
            response = self.client.post(url, payload)
            self.assertEqual(response.status_code, 302)

        self.assertFalse(UserAccountBan.objects.filter(user=target).exists())
        self.assertFalse(AdminAuditEvent.objects.filter(
            action="user.account_banned", target_id=str(target.pk)
        ).exists())


    def test_account_activation_request_is_idempotent_and_does_not_duplicate_audit(self):
        root = self.user_model.objects.create_superuser(
            username="idempotent-activation-root", email="idempotent-root@example.test",
            password="test-password",
        )
        target = self.user_model.objects.create_user(
            username="idempotent-activation-target", is_active=False
        )
        self.client.force_login(root)
        url = reverse("admin_console_toggle_user", args=[target.pk])

        first = self.client.post(url, {"is_active": "1"})
        second = self.client.post(url, {"is_active": "1"})

        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 302)
        target.refresh_from_db()
        self.assertTrue(target.is_active)
        self.assertEqual(
            AdminAuditEvent.objects.filter(
                action="user.activated", target_id=str(target.pk)
            ).count(),
            1,
        )

    def test_account_activation_rejects_missing_or_invalid_target_state(self):
        root = self.user_model.objects.create_superuser(
            username="invalid-activation-root", email="invalid-activation@example.test",
            password="test-password",
        )
        target = self.user_model.objects.create_user(
            username="invalid-activation-target", is_active=False
        )
        self.client.force_login(root)
        url = reverse("admin_console_toggle_user", args=[target.pk])

        for payload in ({}, {"is_active": "true"}, {"is_active": "2"}):
            response = self.client.post(url, payload)
            self.assertEqual(response.status_code, 302)
            target.refresh_from_db()
            self.assertFalse(target.is_active)

        self.assertFalse(
            AdminAuditEvent.objects.filter(target_id=str(target.pk)).exists()
        )

    def test_account_activation_endpoint_is_post_only_and_permission_scoped(self):
        root = self.user_model.objects.create_superuser(
            username="toggle-endpoint-root", email="toggle-endpoint-root@example.test",
            password="test-password",
        )
        target = self.user_model.objects.create_user(
            username="toggle-endpoint-target", is_active=False
        )
        self.client.force_login(root)
        url = reverse("admin_console_toggle_user", args=[target.pk])
        self.assertEqual(self.client.get(url).status_code, 405)

        limited_staff = self.user_model.objects.create_user(
            username="toggle-limited-staff", is_staff=True
        )
        self.client.force_login(limited_staff)
        self.assertEqual(self.client.post(url).status_code, 403)

        target.refresh_from_db()
        self.assertFalse(target.is_active)
        self.assertFalse(AdminAuditEvent.objects.filter(
            action="user.activated", target_id=str(target.pk)
        ).exists())

    def test_account_activation_endpoint_requires_csrf_token(self):
        root = self.user_model.objects.create_superuser(
            username="toggle-csrf-root", email="toggle-csrf-root@example.test",
            password="test-password",
        )
        target = self.user_model.objects.create_user(
            username="toggle-csrf-target", is_active=False
        )
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(root)

        response = csrf_client.post(
            reverse("admin_console_toggle_user", args=[target.pk])
        )

        self.assertEqual(response.status_code, 403)
        target.refresh_from_db()
        self.assertFalse(target.is_active)
        self.assertFalse(AdminAuditEvent.objects.filter(
            action="user.activated", target_id=str(target.pk)
        ).exists())

    def test_account_activation_cannot_target_actor_or_superuser(self):
        root = self.user_model.objects.create_superuser(
            username="toggle-protected-root", email="toggle-protected-root@example.test",
            password="test-password",
        )
        other_root = self.user_model.objects.create_superuser(
            username="toggle-protected-other", email="toggle-protected-other@example.test",
            password="test-password",
        )
        self.client.force_login(root)

        for protected_target in (root, other_root):
            response = self.client.post(
                reverse("admin_console_toggle_user", args=[protected_target.pk])
            )
            self.assertEqual(response.status_code, 403)

        root.refresh_from_db()
        other_root.refresh_from_db()
        self.assertTrue(root.is_active)
        self.assertTrue(other_root.is_active)
        self.assertFalse(AdminAuditEvent.objects.filter(
            action__in=["user.activated", "user.deactivated"]
        ).exists())
