from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("transfer", "0034_library_transfer_dispatch_token")]

    operations = [
        migrations.AlterField(
            model_name="librarytransferitem",
            name="status",
            field=models.CharField(
                choices=[
                    ("matching", "Ищем совпадение"),
                    ("found", "Совпадение найдено"),
                    ("pending", "Требует сопоставления"),
                    ("matched", "Добавлен"),
                    ("skipped", "Пропущен"),
                ], default="pending", max_length=12,
            ),
        ),
    ]
