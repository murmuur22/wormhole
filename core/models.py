import uuid
from django.conf import settings
from django.db import models


class LoginWindow(models.Model):
    key = models.CharField(max_length=64, unique=True)
    started = models.DateTimeField()
    hits = models.PositiveIntegerField(default=0)


class Bucket(models.Model):
    name = models.CharField(max_length=120)
    folder = models.CharField(max_length=400, unique=True)
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT)

    def label(self):
        names, node = [], self
        for _ in range(16):
            if node is None:
                return " / ".join(reversed(names))
            names.append(node.name)
            node = node.parent
        raise ValueError("Bucket hierarchy too deep")


class Grant(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    bucket = models.ForeignKey(Bucket, on_delete=models.CASCADE)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "bucket"], name="unique_upload_grant"
            )
        ]


class ApiToken(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    digest = models.CharField(max_length=64, unique=True)
    label = models.CharField(max_length=120)
    buckets = models.ManyToManyField(Bucket)
    active = models.BooleanField(default=True)
    created = models.DateTimeField(auto_now_add=True)


class Vault(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    folders = models.JSONField(default=list)
    personal_root = models.ForeignKey(
        "PersonalRoot", null=True, on_delete=models.PROTECT
    )


class PersonalRoot(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    folder = models.CharField(max_length=64)
    identity = models.UUIDField(default=uuid.uuid4, editable=False)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(id=1), name="single_personal_root")]


class PersonalBucket(models.Model):
    folder = models.CharField(max_length=64)
    folder_key = models.CharField(max_length=64, unique=True)


class PersonalAssignment(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    bucket = models.ForeignKey(PersonalBucket, on_delete=models.PROTECT)
    active = models.BooleanField(default=True)
    generation = models.UUIDField(default=uuid.uuid4, editable=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "bucket"], name="unique_personal_assignment")
        ]


class Upload(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    token = models.ForeignKey(ApiToken, null=True, on_delete=models.PROTECT)
    bucket = models.ForeignKey(Bucket, null=True, on_delete=models.PROTECT)
    vault = models.ForeignKey(Vault, null=True, on_delete=models.PROTECT)
    vault_path = models.CharField(max_length=400, blank=True)
    personal_generation = models.UUIDField(null=True, editable=False)
    original_name = models.CharField(max_length=240)
    size = models.BigIntegerField()
    offset = models.BigIntegerField(default=0)
    expected_sha256 = models.CharField(max_length=64, blank=True)
    sha256 = models.CharField(max_length=64, blank=True)
    state = models.CharField(max_length=16, default="pending")
    stored_name = models.CharField(max_length=300, blank=True)
    created = models.DateTimeField(auto_now_add=True)
    completed = models.DateTimeField(null=True)


class ReviewItem(models.Model):
    """Immutable intake receipt, enrolled only by successful finalization."""

    upload = models.OneToOneField(Upload, on_delete=models.PROTECT, related_name="review_item")
    intake = models.ForeignKey(Bucket, on_delete=models.PROTECT)
    original_name = models.CharField(max_length=240)
    stored_name = models.CharField(max_length=300)
    size = models.BigIntegerField()
    sha256 = models.CharField(max_length=64)
    received = models.DateTimeField()
    status = models.CharField(max_length=24, default="awaiting", choices=[
        ("awaiting", "Awaiting review"), ("moving", "Stopped or in progress"),
        ("approved_pending_cleanup", "Approved; intake cleanup unconfirmed"),
        ("approved", "Approved and moved"),
        ("trashing", "Trash stopped or in progress"),
        ("trash_pending_cleanup", "Trash committed; intake cleanup unconfirmed"),
        ("trashed", "Trashed and intake retired"),
    ])
    destination_id = models.CharField(max_length=48, blank=True)
    destination_revision = models.PositiveIntegerField(default=0)


class DestinationPreset(models.Model):
    """Administrator metadata only; operator roots never enter application state."""

    id = models.CharField(primary_key=True, max_length=48)
    label = models.CharField(max_length=80)
    enabled = models.BooleanField(default=False)
    revision = models.PositiveIntegerField(default=1)


class ReviewDisposition(models.Model):
    """One attempt only. Non-complete journals require offline reconciliation."""

    item = models.OneToOneField(ReviewItem, on_delete=models.PROTECT, related_name="disposition")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    destination_id = models.CharField(max_length=48)
    preset_revision = models.PositiveIntegerField()
    source_revision = models.PositiveIntegerField()
    target_name = models.CharField(max_length=300)
    temporary_name = models.CharField(max_length=80)
    source_identity = models.JSONField()
    staged_identity = models.JSONField(default=list)
    phase = models.CharField(max_length=16, default="reserved")
    started = models.DateTimeField(auto_now_add=True)
    committed = models.DateTimeField(null=True)
    finished = models.DateTimeField(null=True)
    action = models.CharField(max_length=16, default="approve")
    target_pin = models.JSONField(default=dict)


class TrashPolicy(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    enabled = models.BooleanField(default=False)
    days = models.PositiveSmallIntegerField(default=30)
    revision = models.PositiveIntegerField(default=1)
    target_pin = models.JSONField(default=dict)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(id=1), name="single_trash_policy"),
            models.CheckConstraint(condition=models.Q(days__gte=1, days__lte=3650), name="bounded_trash_days"),
        ]


class TrashExpiry(models.Model):
    disposition = models.OneToOneField(ReviewDisposition, on_delete=models.PROTECT, related_name="expiry")
    policy_revision = models.PositiveIntegerField()
    target_pin = models.JSONField()
    expected_identity = models.JSONField()
    # Persist uncertainty BEFORE unlink. Any interrupted attempt is never retried.
    phase = models.CharField(max_length=24, default="unlink_uncertain")
    started = models.DateTimeField(auto_now_add=True)
    finished = models.DateTimeField(null=True)
