import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("transfer", "0031_library_transfer_dispatch_state"),
    ]

    operations = [
        migrations.CreateModel(
            name="LibraryTransferOperationEvent",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "event_type",
                    models.CharField(
                        choices=[
                            ("created", "Операция создана"),
                            ("status_changed", "Статус изменён"),
                            ("stage_changed", "Этап изменён"),
                        ],
                        max_length=24,
                    ),
                ),
                ("from_status", models.CharField(blank=True, max_length=16)),
                ("to_status", models.CharField(blank=True, max_length=16)),
                ("from_stage", models.CharField(blank=True, max_length=48)),
                ("to_stage", models.CharField(blank=True, max_length=48)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "operation",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="events",
                        to="transfer.librarytransferoperation",
                    ),
                ),
            ],
            options={"ordering": ("created_at", "pk")},
        ),
        migrations.AddIndex(
            model_name="librarytransferoperationevent",
            index=models.Index(
                fields=["operation", "created_at"],
                name="lib_xfer_op_event_time_idx",
            ),
        ),
    ]
