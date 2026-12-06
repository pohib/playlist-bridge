from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, transaction
from django.test import TestCase

from transfer.models import AdminAuditEvent


class AdminAuditIntegrityTests(TestCase):
    def setUp(self):
        self.event = AdminAuditEvent.objects.create(
            action="security.test",
            target_type="account",
            target_id="42",
            metadata={"source": "unit-test"},
        )

    def test_model_save_rejects_mutating_existing_event(self):
        self.event.action = "security.tampered"
        with self.assertRaises(ValidationError):
            self.event.save()
        self.event.refresh_from_db()
        self.assertEqual(self.event.action, "security.test")

    def test_model_delete_rejects_event_removal(self):
        with self.assertRaises(ValidationError):
            self.event.delete()
        self.assertTrue(AdminAuditEvent.objects.filter(pk=self.event.pk).exists())

    def test_queryset_update_is_blocked_by_database_guard(self):
        with self.assertRaises(DatabaseError), transaction.atomic():
            AdminAuditEvent.objects.filter(pk=self.event.pk).update(action="security.tampered")
        self.event.refresh_from_db()
        self.assertEqual(self.event.action, "security.test")

    def test_queryset_delete_is_blocked_by_database_guard(self):
        with self.assertRaises(DatabaseError), transaction.atomic():
            AdminAuditEvent.objects.filter(pk=self.event.pk).delete()
        self.assertTrue(AdminAuditEvent.objects.filter(pk=self.event.pk).exists())

    def test_raw_sql_update_is_blocked_by_database_guard(self):
        table = connection.ops.quote_name(AdminAuditEvent._meta.db_table)
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute(
                        f"UPDATE {table} SET action = %s WHERE id = %s",
                        ["security.tampered", self.event.pk.hex],
                    )
        self.event.refresh_from_db()
        self.assertEqual(self.event.action, "security.test")

    def test_raw_sql_delete_is_blocked_by_database_guard(self):
        table = connection.ops.quote_name(AdminAuditEvent._meta.db_table)
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute(
                        f"DELETE FROM {table} WHERE id = %s",
                        [self.event.pk.hex],
                    )
        self.assertTrue(AdminAuditEvent.objects.filter(pk=self.event.pk).exists())
