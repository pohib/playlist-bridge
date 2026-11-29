from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("transfer", "0026_admin_audit_request_id"),
    ]

    operations = [
        migrations.AlterField(
            model_name="librarytransfer",
            name="status",
            field=models.CharField(
                choices=[
                    ("queued", "В очереди"),
                    ("running", "Выполняется"),
                    ("review", "Требует проверки"),
                    ("completed", "Завершён"),
                    ("failed", "Ошибка"),
                ],
                db_index=True,
                default="review",
                max_length=16,
            ),
        ),
        migrations.AddField(
            model_name="librarytransfer",
            name="stage",
            field=models.CharField(default="review", max_length=24),
        ),
        migrations.AddField(
            model_name="librarytransfer",
            name="progress",
            field=models.PositiveSmallIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="librarytransfer",
            name="error",
            field=models.CharField(blank=True, max_length=500),
        ),
        migrations.AddField(
            model_name="librarytransfer",
            name="heartbeat_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
