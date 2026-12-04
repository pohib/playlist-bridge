from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("transfer", "0033_usersecurityevent_access_blocked")]

    operations = [
        migrations.AddField(
            model_name="librarytransfer",
            name="dispatch_token",
            field=models.UUIDField(blank=True, editable=False, null=True),
        ),
    ]
