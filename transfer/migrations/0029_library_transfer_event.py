import django.db.models.deletion

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("transfer", "0028_library_transfer_stage_detail"),
    ]

    operations = [
        migrations.CreateModel(
            name="LibraryTransferEvent",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                (
                    "event_type",
                    models.CharField(
                        choices=[
                            ("queued", "Поставлен в очередь"),
                            ("started", "Обработка начата"),
                            ("stage_changed", "Этап изменён"),
                            ("review_required", "Требуется ручная проверка"),
                            ("completed", "Перенос завершён"),
                            ("failed", "Ошибка переноса"),
                            ("track_matched", "Трек сопоставлен"),
                            ("track_skipped", "Трек пропущен"),
                        ],
                        max_length=24,
                    ),
                ),
                ("from_status", models.CharField(blank=True, max_length=16)),
                ("to_status", models.CharField(blank=True, max_length=16)),
                ("stage", models.CharField(blank=True, max_length=24)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "transfer",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="events",
                        to="transfer.librarytransfer",
                    ),
                ),
            ],
            options={
                "ordering": ("created_at", "pk"),
                "indexes": [
                    models.Index(
                        fields=["transfer", "created_at"],
                        name="lib_transfer_event_time_idx",
                    ),
                ],
            },
        ),
    ]
