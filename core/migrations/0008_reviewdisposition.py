import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0007_destinationpreset_reviewitem_destination_id_and_more"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AlterField(
            model_name="reviewitem", name="status",
            field=models.CharField(max_length=24, default="awaiting", choices=[
                ("awaiting", "Awaiting review"), ("moving", "Stopped or in progress"),
                ("approved_pending_cleanup", "Approved; intake cleanup unconfirmed"),
                ("approved", "Approved and moved"),
            ]),
        ),
        migrations.CreateModel(
            name="ReviewDisposition",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("destination_id", models.CharField(max_length=48)),
                ("preset_revision", models.PositiveIntegerField()),
                ("source_revision", models.PositiveIntegerField()),
                ("target_name", models.CharField(max_length=300)),
                ("temporary_name", models.CharField(max_length=80)),
                ("source_identity", models.JSONField()),
                ("staged_identity", models.JSONField(default=list)),
                ("phase", models.CharField(default="reserved", max_length=16)),
                ("started", models.DateTimeField(auto_now_add=True)),
                ("committed", models.DateTimeField(null=True)),
                ("finished", models.DateTimeField(null=True)),
                ("actor", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
                ("item", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="disposition", to="core.reviewitem")),
            ],
        ),
    ]
