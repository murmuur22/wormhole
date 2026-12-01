import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0005_personal_buckets")]

    operations = [
        migrations.CreateModel(
            name="ReviewItem",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("original_name", models.CharField(max_length=240)),
                ("stored_name", models.CharField(max_length=300)),
                ("size", models.BigIntegerField()),
                ("sha256", models.CharField(max_length=64)),
                ("received", models.DateTimeField()),
                ("status", models.CharField(choices=[("awaiting", "Awaiting review")], default="awaiting", max_length=16)),
                ("intake", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to="core.bucket")),
                ("upload", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="review_item", to="core.upload")),
            ],
        ),
    ]
