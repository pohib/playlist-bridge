from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("transfer", "0023_alter_providerintegrationevent_provider"),
    ]

    operations = [
        migrations.AlterField(
            model_name="oauthcredential",
            name="provider",
            field=models.CharField(
                choices=[
                    ("vk", "VK"),
                    ("spotify", "Spotify"),
                    ("soundcloud", "SoundCloud"),
                    ("yandex_music", "Яндекс Музыка"),
                ],
                max_length=16,
            ),
        ),
        migrations.AlterField(
            model_name="libraryplaylist",
            name="provider",
            field=models.CharField(
                choices=[
                    ("vk", "ВКонтакте"),
                    ("spotify", "Spotify"),
                    ("soundcloud", "SoundCloud"),
                    ("yandex_music", "Яндекс Музыка"),
                    ("youtube_music", "YouTube Music"),
                    ("apple_music", "Apple Music"),
                    ("manual", "Локальная коллекция"),
                ],
                default="manual",
                max_length=24,
            ),
        ),
        migrations.AlterField(
            model_name="librarytrack",
            name="source_provider",
            field=models.CharField(
                blank=True,
                choices=[
                    ("vk", "ВКонтакте"),
                    ("spotify", "Spotify"),
                    ("soundcloud", "SoundCloud"),
                    ("yandex_music", "Яндекс Музыка"),
                    ("youtube_music", "YouTube Music"),
                    ("apple_music", "Apple Music"),
                    ("manual", "Локальная коллекция"),
                ],
                max_length=24,
            ),
        ),
        migrations.AlterField(
            model_name="librarytransfer",
            name="target_provider",
            field=models.CharField(
                choices=[
                    ("vk", "ВКонтакте"),
                    ("spotify", "Spotify"),
                    ("soundcloud", "SoundCloud"),
                    ("yandex_music", "Яндекс Музыка"),
                    ("youtube_music", "YouTube Music"),
                    ("apple_music", "Apple Music"),
                    ("manual", "Локальная коллекция"),
                ],
                max_length=24,
            ),
        ),
        migrations.AlterField(
            model_name="providerintegrationevent",
            name="provider",
            field=models.CharField(
                choices=[
                    ("transfer", "Перенос"),
                    ("spotify", "Spotify"),
                    ("vk", "VK"),
                    ("soundcloud", "SoundCloud"),
                    ("deezer", "Deezer"),
                    ("itunes", "Apple Music / iTunes"),
                    ("youtube_music", "YouTube Music"),
                    ("yandex_music", "Яндекс Музыка"),
                    ("system", "Система"),
                ],
                db_index=True,
                max_length=16,
            ),
        ),
    ]
