from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("transfer", "0030_library_transfer_operation")]
    operations = [
        migrations.AddField(
            model_name="librarytransfer", name="dispatch_attempted_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="librarytransfer", name="dispatch_attempts",
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.AlterField(
            model_name="librarytransferevent", name="event_type",
            field=models.CharField(
                choices=[
                    ("queued", "Поставлен в очередь"),
                    ("dispatch_failed", "Не удалось отправить в очередь"),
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
    ]
