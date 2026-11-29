import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("transfer", "0029_library_transfer_event"),
    ]

    operations = [
        migrations.CreateModel(
            name="LibraryTransferOperation",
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
                ("operation_key", models.CharField(max_length=64)),
                (
                    "operation_type",
                    models.CharField(
                        choices=[
                            ("initial_publish", "Первичная публикация плейлиста"),
                            ("manual_match", "Ручное добавление трека"),
                        ],
                        max_length=32,
                    ),
                ),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("in_progress", "Выполняется"),
                            ("succeeded", "Подтверждено"),
                            ("uncertain", "Требует сверки"),
                        ],
                        default="in_progress",
                        max_length=16,
                    ),
                ),
                ("result", models.JSONField(blank=True, default=dict)),
                ("error_message", models.CharField(blank=True, max_length=200)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "item",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="operations",
                        to="transfer.librarytransferitem",
                    ),
                ),
                (
                    "transfer",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="operations",
                        to="transfer.librarytransfer",
                    ),
                ),
            ],
            options={"ordering": ("created_at", "pk")},
        ),
        migrations.AddConstraint(
            model_name="librarytransferoperation",
            constraint=models.UniqueConstraint(
                fields=("transfer", "operation_key"),
                name="unique_library_transfer_operation_key",
            ),
        ),
        migrations.AddIndex(
            model_name="librarytransferoperation",
            index=models.Index(
                fields=["transfer", "status"],
                name="lib_xfer_op_status_idx",
            ),
        ),
    ]
