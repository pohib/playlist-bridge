from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("transfer", "0027_library_transfer_async_state"),
    ]

    operations = [
        migrations.AddField(
            model_name="librarytransfer",
            name="stage_detail",
            field=models.CharField(blank=True, max_length=180),
        ),
    ]
