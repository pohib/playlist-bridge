from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("transfer", "0032_library_transfer_operation_event"),
    ]

    operations = [
        migrations.AlterField(
            model_name="usersecurityevent",
            name="event_type",
            field=models.CharField(
                choices=[
                    ("login_succeeded", "Успешный вход"),
                    ("login_failed", "Неудачная попытка входа"),
                    ("login_throttled", "Вход заблокирован ограничителем"),
                    ("user_activity", "Действие пользователя"),
                    ("access_blocked", "Доступ заблокирован"),
                ],
                db_index=True,
                max_length=32,
            ),
        ),
    ]
