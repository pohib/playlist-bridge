from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("transfer", "0025_admin_audit_immutable"),
    ]

    operations = [
        migrations.AddField(
            model_name="adminauditevent",
            name="request_id",
            field=models.UUIDField(blank=True, db_index=True, null=True),
        ),
    ]
