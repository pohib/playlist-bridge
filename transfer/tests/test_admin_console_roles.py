from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.db import DatabaseError
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from transfer.models import AdminAuditEvent, TransferJob


@override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class AdminConsoleRoleManagementTests(TestCase):
    def setUp(self):
        self.user_model = get_user_model()
        self.operator = self.user_model.objects.create_user(
            username="role-operator", password="test-password", is_staff=True
        )
        self.target = self.user_model.objects.create_user(
            username="role-target", password="test-password"
        )
        group_type = ContentType.objects.get_for_model(Group)
        user_type = ContentType.objects.get_for_model(self.user_model)
        self.operator.user_permissions.add(
            Permission.objects.get(content_type=group_type, codename="view_group"),
            Permission.objects.get(content_type=group_type, codename="change_group"),
            Permission.objects.get(content_type=group_type, codename="add_group"),
            Permission.objects.get(content_type=group_type, codename="delete_group"),
            Permission.objects.get(content_type=user_type, codename="view_user"),
            Permission.objects.get(content_type=user_type, codename="change_user"),
        )
        job_type = ContentType.objects.get_for_model(TransferJob)
        self.safe_permission = Permission.objects.get(
            content_type=job_type, codename="view_transferjob"
        )
        self.dangerous_permission = Permission.objects.get(
            content_type=user_type, codename="change_user"
        )
        self.safe_group = Group.objects.create(name="Операторы")
        self.safe_group.permissions.add(self.safe_permission)
        self.dangerous_group = Group.objects.create(name="Привилегированная роль")
        self.dangerous_group.permissions.add(self.dangerous_permission)
        self.client.force_login(self.operator)

    def test_safe_role_can_be_edited_and_change_is_audited(self):
        response = self.client.post(
            reverse("admin_console_update_group", args=[self.safe_group.pk]),
            {"name": "Новые операторы", "permissions": []},
        )
        self.assertEqual(response.status_code, 302)
        self.safe_group.refresh_from_db()
        self.assertEqual(self.safe_group.name, "Новые операторы")
        self.assertFalse(self.safe_group.permissions.exists())
        event = AdminAuditEvent.objects.get(action="role.updated")
        self.assertEqual(event.actor, self.operator)
        self.assertEqual(event.target_id, str(self.safe_group.pk))
        self.assertEqual(event.metadata["before"]["name"], "Операторы")
        self.assertEqual(event.metadata["after"]["name"], "Новые операторы")

    def test_unchanged_role_update_does_not_write_duplicate_audit_event(self):
        response = self.client.post(
            reverse("admin_console_update_group", args=[self.safe_group.pk]),
            {
                "name": self.safe_group.name,
                "permissions": [str(self.safe_permission.pk)],
            },
        )
        self.assertEqual(response.status_code, 302)
        self.safe_group.refresh_from_db()
        self.assertEqual(self.safe_group.name, "Операторы")
        self.assertEqual(
            list(self.safe_group.permissions.values_list("pk", flat=True)),
            [self.safe_permission.pk],
        )
        self.assertFalse(AdminAuditEvent.objects.filter(action="role.updated").exists())

    def test_role_editor_rejects_non_allowlisted_permissions(self):
        response = self.client.post(
            reverse("admin_console_update_group", args=[self.safe_group.pk]),
            {"name": "Операторы", "permissions": [str(self.dangerous_permission.pk)]},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            list(self.safe_group.permissions.values_list("pk", flat=True)),
            [self.safe_permission.pk],
        )
        self.assertFalse(AdminAuditEvent.objects.filter(action="role.updated").exists())

    def test_role_with_dangerous_permissions_cannot_be_edited(self):
        response = self.client.post(
            reverse("admin_console_update_group", args=[self.dangerous_group.pk]),
            {"name": "Попытка", "permissions": [str(self.safe_permission.pk)]},
        )
        self.assertEqual(response.status_code, 403)

    def test_group_edit_requires_change_group_permission(self):
        self.operator.user_permissions.remove(
            Permission.objects.get(
                content_type=ContentType.objects.get_for_model(Group),
                codename="change_group",
            )
        )
        response = self.client.post(
            reverse("admin_console_update_group", args=[self.safe_group.pk]),
            {"name": "Запрещено"},
        )
        self.assertEqual(response.status_code, 403)

    def test_group_edit_is_post_only(self):
        response = self.client.get(
            reverse("admin_console_update_group", args=[self.safe_group.pk])
        )
        self.assertEqual(response.status_code, 405)

    def test_user_can_receive_safe_group_and_change_is_audited(self):
        response = self.client.post(
            reverse("admin_console_update_user_groups", args=[self.target.pk]),
            {"groups": [str(self.safe_group.pk)]},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(list(self.target.groups.all()), [self.safe_group])
        event = AdminAuditEvent.objects.get(action="user.groups_updated")
        self.assertEqual(event.actor, self.operator)
        self.assertEqual(event.target_id, str(self.target.pk))
        self.assertEqual(event.metadata["before"], [])
        self.assertEqual(event.metadata["after"][0]["name"], self.safe_group.name)

    def test_unchanged_group_assignment_does_not_write_duplicate_audit_event(self):
        self.target.groups.add(self.safe_group)
        response = self.client.post(
            reverse("admin_console_update_user_groups", args=[self.target.pk]),
            {"groups": [str(self.safe_group.pk)]},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(list(self.target.groups.all()), [self.safe_group])
        self.assertFalse(AdminAuditEvent.objects.filter(action="user.groups_updated").exists())

    def test_user_cannot_receive_group_with_dangerous_permissions(self):
        response = self.client.post(
            reverse("admin_console_update_user_groups", args=[self.target.pk]),
            {"groups": [str(self.dangerous_group.pk)]},
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(self.target.groups.exists())
        self.assertFalse(AdminAuditEvent.objects.filter(action="user.groups_updated").exists())

    def test_operator_cannot_change_own_groups(self):
        response = self.client.post(
            reverse("admin_console_update_user_groups", args=[self.operator.pk]),
            {"groups": [str(self.safe_group.pk)]},
        )
        self.assertEqual(response.status_code, 403)

    def test_superuser_groups_cannot_be_changed(self):
        superuser = self.user_model.objects.create_superuser(
            username="protected-root", email="root@example.test", password="test-password"
        )
        response = self.client.post(
            reverse("admin_console_update_user_groups", args=[superuser.pk]),
            {"groups": [str(self.safe_group.pk)]},
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(superuser.groups.exists())

    def test_group_assignment_requires_both_permissions(self):
        self.operator.user_permissions.remove(
            Permission.objects.get(
                content_type=ContentType.objects.get_for_model(Group),
                codename="view_group",
            )
        )
        response = self.client.post(
            reverse("admin_console_update_user_groups", args=[self.target.pk]),
            {"groups": [str(self.safe_group.pk)]},
        )
        self.assertEqual(response.status_code, 403)

    def test_group_assignment_enforces_csrf(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.operator)
        response = csrf_client.post(
            reverse("admin_console_update_user_groups", args=[self.target.pk]),
            {"groups": [str(self.safe_group.pk)]},
        )
        self.assertEqual(response.status_code, 403)


    def test_groups_table_heading_is_inside_a_dedicated_heading_wrapper(self):
        response = self.client.get(reverse("admin_console_groups"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="admin-panel-heading"')
        self.assertContains(response, 'class="admin-table admin-groups-table"')

    def test_role_creation_audit_records_exact_permission_snapshot(self):
        content_type = ContentType.objects.get_for_model(Group)
        self.operator.user_permissions.add(
            Permission.objects.get(content_type=content_type, codename="add_group")
        )
        response = self.client.post(
            reverse("admin_console_create_group"),
            {"name": "Снимок роли", "permissions": [str(self.safe_permission.pk)]},
        )
        self.assertEqual(response.status_code, 302)
        group = Group.objects.get(name="Снимок роли")
        event = AdminAuditEvent.objects.get(action="role.created", target_id=str(group.pk))
        self.assertIsNone(event.metadata["before"])
        self.assertEqual(
            event.metadata["after"],
            {
                "name": "Снимок роли",
                "permissions": [f"{self.safe_permission.content_type.app_label}.{self.safe_permission.codename}"],
            },
        )


    def test_role_creation_requires_csrf(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.operator)
        response = csrf_client.post(
            reverse("admin_console_create_group"),
            {"name": "CSRF роль", "permissions": [str(self.safe_permission.pk)]},
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Group.objects.filter(name="CSRF роль").exists())
        self.assertFalse(AdminAuditEvent.objects.filter(action="role.created").exists())

    def test_role_update_requires_csrf(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.operator)
        response = csrf_client.post(
            reverse("admin_console_update_group", args=[self.safe_group.pk]),
            {"name": "Изменённая роль", "permissions": []},
        )
        self.assertEqual(response.status_code, 403)
        self.safe_group.refresh_from_db()
        self.assertEqual(self.safe_group.name, "Операторы")
        self.assertTrue(self.safe_group.permissions.filter(pk=self.safe_permission.pk).exists())
        self.assertFalse(AdminAuditEvent.objects.filter(action="role.updated").exists())

    def test_role_deletion_requires_csrf(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.operator)
        response = csrf_client.post(
            reverse("admin_console_delete_group", args=[self.safe_group.pk])
        )
        self.assertEqual(response.status_code, 403)
        self.assertTrue(Group.objects.filter(pk=self.safe_group.pk).exists())
        self.assertFalse(AdminAuditEvent.objects.filter(action="role.deleted").exists())

    def test_role_creation_rolls_back_when_audit_write_fails(self):
        with (
            patch(
                "transfer.admin_console_views.AdminAuditEvent.objects.create",
                side_effect=DatabaseError("audit storage unavailable"),
            ),
            self.assertRaises(DatabaseError),
        ):
            self.client.post(
                reverse("admin_console_create_group"),
                {"name": "Не сохранится", "permissions": [str(self.safe_permission.pk)]},
            )
        self.assertFalse(Group.objects.filter(name="Не сохранится").exists())

    def test_role_update_rolls_back_when_audit_write_fails(self):
        with (
            patch(
                "transfer.admin_console_views.AdminAuditEvent.objects.create",
                side_effect=DatabaseError("audit storage unavailable"),
            ),
            self.assertRaises(DatabaseError),
        ):
            self.client.post(
                reverse("admin_console_update_group", args=[self.safe_group.pk]),
                {"name": "Не применится", "permissions": []},
            )
        self.safe_group.refresh_from_db()
        self.assertEqual(self.safe_group.name, "Операторы")
        self.assertTrue(self.safe_group.permissions.filter(pk=self.safe_permission.pk).exists())

    def test_role_deletion_rolls_back_when_audit_write_fails(self):
        with (
            patch(
                "transfer.admin_console_views.AdminAuditEvent.objects.create",
                side_effect=DatabaseError("audit storage unavailable"),
            ),
            self.assertRaises(DatabaseError),
        ):
            self.client.post(
                reverse("admin_console_delete_group", args=[self.safe_group.pk])
            )
        self.assertTrue(Group.objects.filter(pk=self.safe_group.pk).exists())

    def test_group_assignment_rolls_back_when_audit_write_fails(self):
        with (
            patch(
                "transfer.admin_console_views.AdminAuditEvent.objects.create",
                side_effect=DatabaseError("audit storage unavailable"),
            ),
            self.assertRaises(DatabaseError),
        ):
            self.client.post(
                reverse("admin_console_update_user_groups", args=[self.target.pk]),
                {"groups": [str(self.safe_group.pk)]},
            )
        self.target.refresh_from_db()
        self.assertFalse(self.target.groups.exists())

    def test_role_deletion_audit_preserves_permission_snapshot(self):
        root = self.user_model.objects.create_superuser(
            username="role-snapshot-root", email="snapshot-root@example.test",
            password="test-password",
        )
        role = Group.objects.create(name="Удаляемая роль")
        role.permissions.add(self.safe_permission)
        self.client.force_login(root)
        response = self.client.post(
            reverse("admin_console_delete_group", args=[role.pk])
        )
        self.assertEqual(response.status_code, 302)
        event = AdminAuditEvent.objects.get(action="role.deleted", target_id=str(role.pk))
        self.assertEqual(event.metadata["before"]["name"], "Удаляемая роль")
        self.assertEqual(
            event.metadata["before"]["permissions"],
            [f"{self.safe_permission.content_type.app_label}.{self.safe_permission.codename}"],
        )
        self.assertIsNone(event.metadata["after"])

    def test_role_creation_rejects_duplicate_permission_ids(self):
        response = self.client.post(
            reverse("admin_console_create_group"),
            {
                "name": "Повторяющиеся права",
                "permissions": [
                    str(self.safe_permission.pk),
                    str(self.safe_permission.pk),
                ],
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Group.objects.filter(name="Повторяющиеся права").exists())
        self.assertFalse(AdminAuditEvent.objects.filter(action="role.created").exists())

    def test_role_update_rejects_duplicate_permission_ids_without_mutation(self):
        response = self.client.post(
            reverse("admin_console_update_group", args=[self.safe_group.pk]),
            {
                "name": "Изменение с дублем",
                "permissions": [
                    str(self.safe_permission.pk),
                    str(self.safe_permission.pk),
                ],
            },
        )
        self.assertEqual(response.status_code, 302)
        self.safe_group.refresh_from_db()
        self.assertEqual(self.safe_group.name, "Операторы")
        self.assertEqual(
            list(self.safe_group.permissions.values_list("pk", flat=True)),
            [self.safe_permission.pk],
        )
        self.assertFalse(AdminAuditEvent.objects.filter(action="role.updated").exists())

    def test_role_creation_locks_name_namespace_before_duplicate_check(self):
        with patch(
            "transfer.admin_console_views._lock_group_name_namespace",
            wraps=__import__("transfer.admin_console_views", fromlist=["_lock_group_name_namespace"])._lock_group_name_namespace,
        ) as lock_namespace:
            response = self.client.post(
                reverse("admin_console_create_group"),
                {"name": "Новая роль", "permissions": [str(self.safe_permission.pk)]},
            )
        self.assertEqual(response.status_code, 302)
        lock_namespace.assert_called_once_with()
        self.assertTrue(Group.objects.filter(name="Новая роль").exists())

    def test_role_update_locks_name_namespace_before_duplicate_check(self):
        with patch(
            "transfer.admin_console_views._lock_group_name_namespace",
            wraps=__import__("transfer.admin_console_views", fromlist=["_lock_group_name_namespace"])._lock_group_name_namespace,
        ) as lock_namespace:
            response = self.client.post(
                reverse("admin_console_update_group", args=[self.safe_group.pk]),
                {"name": "Переименованные операторы", "permissions": [str(self.safe_permission.pk)]},
            )
        self.assertEqual(response.status_code, 302)
        lock_namespace.assert_called_once_with()
        self.safe_group.refresh_from_db()
        self.assertEqual(self.safe_group.name, "Переименованные операторы")

    def test_role_creation_rejects_case_insensitive_duplicate_name(self):
        response = self.client.post(
            reverse("admin_console_create_group"),
            {"name": "операторы", "permissions": [str(self.safe_permission.pk)]},
        )
        self.assertEqual(response.status_code, 302)
        matching_groups = [
            group for group in Group.objects.only("name")
            if group.name.casefold() == "операторы"
        ]
        self.assertEqual(len(matching_groups), 1)
        self.assertFalse(AdminAuditEvent.objects.filter(action="role.created").exists())

    def test_role_update_rejects_case_insensitive_duplicate_name(self):
        other = Group.objects.create(name="Редакторы")
        response = self.client.post(
            reverse("admin_console_update_group", args=[self.safe_group.pk]),
            {"name": "редакторы", "permissions": [str(self.safe_permission.pk)]},
        )
        self.assertEqual(response.status_code, 302)
        self.safe_group.refresh_from_db()
        self.assertEqual(self.safe_group.name, "Операторы")
        self.assertEqual(other.name, "Редакторы")
        self.assertFalse(AdminAuditEvent.objects.filter(action="role.updated").exists())
