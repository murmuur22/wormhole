"""Fault qualification for atomic queue enrollment, not lifecycle move tests."""
import hashlib
from unittest.mock import patch

from django.conf import settings
from django.db import DatabaseError, connection
from django.test import TransactionTestCase, override_settings

from core import storage
from core.models import Bucket, Grant, ReviewItem, Upload
from tests.test_archive import ArchiveFixture


class ReviewerDurabilityTests(ArchiveFixture, TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.intake = Bucket.objects.create(name="Movies", folder="incoming/movies")
        Grant.objects.create(user=self.archivist, bucket=self.intake)
        config = override_settings(REVIEWER_INTAKE_BUCKET_ID=self.intake.pk)
        config.enable()
        self.addCleanup(config.disable)
        self.content = b"Synthetic atomic enrollment fixture, not media."
        digest = hashlib.sha256(self.content).hexdigest()
        self.uid = storage.begin(self.archivist, None, {
            "bucket_id": self.intake.pk, "name": "durable.txt",
            "size": len(self.content), "sha256": digest,
        })["id"]
        storage.append(self.archivist, self.uid, 0, self.content, digest)

    def test_rollback_does_not_queue_uncertain_publication(self):
        self.check_commit(False)

    def test_committed_receipt_and_queue_survive_unknown_acknowledgement(self):
        self.check_commit(True)

    def check_commit(self, commit_first):
        original = connection.commit
        count = 0

        def uncertain_commit():
            nonlocal count
            count += 1
            if count == 2:
                if commit_first:
                    original()
                raise DatabaseError("synthetic publication commit uncertainty")
            original()

        with patch.object(connection, "commit", side_effect=uncertain_commit):
            with self.assertRaises(DatabaseError):
                storage.finish(self.archivist, self.uid)
        self.assertEqual(ReviewItem.objects.filter(upload_id=self.uid).count(), int(commit_first))
        upload = Upload.objects.get(pk=self.uid)
        self.assertEqual(upload.state, "complete" if commit_first else "reconcile")
        published = settings.ARCHIVE_ROOT / self.intake.folder / f"{self.uid}-durable.txt"
        self.assertEqual(published.read_bytes(), self.content)
        self.assertEqual((settings.STATE_DIR / "parts" / str(self.uid)).read_bytes(), self.content)
        if commit_first:
            storage.finish(self.archivist, self.uid)
            self.assertEqual(ReviewItem.objects.filter(upload_id=self.uid).count(), 1)
        else:
            with self.assertRaises(storage.Rejected):
                storage.finish(self.archivist, self.uid)
            self.assertEqual(ReviewItem.objects.count(), 0)

    def test_enrollment_error_rolls_back_receipt_and_preserves_source(self):
        with patch("core.reviewer.ReviewItem.objects.create", side_effect=DatabaseError("synthetic enrollment failure")):
            with self.assertRaises(DatabaseError):
                storage.finish(self.archivist, self.uid)
        self.assertEqual(ReviewItem.objects.count(), 0)
        self.assertEqual(Upload.objects.get(pk=self.uid).state, "pending")
        self.assertEqual((settings.STATE_DIR / "parts" / str(self.uid)).read_bytes(), self.content)
        storage.finish(self.archivist, self.uid)
        self.assertEqual(ReviewItem.objects.filter(upload_id=self.uid).count(), 1)
