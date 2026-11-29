from django.conf import settings
import django.db.models.deletion

from django.db import migrations, models


def install_audit_guards(apps, schema_editor):
    connection = schema_editor.connection
    table = schema_editor.quote_name("transfer_adminauditevent")
    if connection.vendor == "sqlite":
        with connection.cursor() as cursor:
            cursor.execute(
                f"CREATE TRIGGER transfer_adminaudit_no_update "
                f"BEFORE UPDATE ON {table} "
                "BEGIN SELECT RAISE(ABORT, 'admin audit events are immutable'); END"
            )
            cursor.execute(
                f"CREATE TRIGGER transfer_adminaudit_no_delete "
                f"BEFORE DELETE ON {table} "
                "BEGIN SELECT RAISE(ABORT, 'admin audit events are immutable'); END"
            )
    elif connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute(
                "CREATE FUNCTION transfer_adminaudit_reject_mutation() "
                "RETURNS trigger LANGUAGE plpgsql AS $$ "
                "BEGIN RAISE EXCEPTION 'admin audit events are immutable'; END; $$"
            )
            cursor.execute(
                f"CREATE TRIGGER transfer_adminaudit_immutable "
                f"BEFORE UPDATE OR DELETE ON {table} "
                "FOR EACH ROW EXECUTE FUNCTION transfer_adminaudit_reject_mutation()"
            )


def remove_audit_guards(apps, schema_editor):
    connection = schema_editor.connection
    table = schema_editor.quote_name("transfer_adminauditevent")
    with connection.cursor() as cursor:
        if connection.vendor == "sqlite":
            cursor.execute("DROP TRIGGER IF EXISTS transfer_adminaudit_no_update")
            cursor.execute("DROP TRIGGER IF EXISTS transfer_adminaudit_no_delete")
        elif connection.vendor == "postgresql":
            cursor.execute(f"DROP TRIGGER IF EXISTS transfer_adminaudit_immutable ON {table}")
            cursor.execute("DROP FUNCTION IF EXISTS transfer_adminaudit_reject_mutation()")


class Migration(migrations.Migration):
    dependencies = [
        ("transfer", "0024_yandex_music_provider"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AlterField(
            model_name="adminauditevent",
            name="actor",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="playlist_bridge_admin_events",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.RunPython(install_audit_guards, remove_audit_guards),
    ]
