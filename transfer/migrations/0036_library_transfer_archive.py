from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("transfer", "0035_library_transfer_incremental_item_states")]
    operations = [migrations.AddField(
        model_name="librarytransfer", name="archived_at",
        field=models.DateTimeField(blank=True, db_index=True, null=True),
    )]
