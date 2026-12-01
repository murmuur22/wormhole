import errno
import hashlib
import os
from datetime import timedelta
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase, override_settings
from django.utils import timezone

from core import storage
from core.models import Bucket, Grant, Upload
from core.vault import root_name
from tests.test_archive import ArchiveFixture


CONTENT = b"synthetic publication bytes"
DIGEST = hashlib.sha256(CONTENT).hexdigest()


@override_settings(
    VAULT_ENABLED=True,
    VAULT_DEFAULT_FOLDERS=[],
    VAULT_QUOTA_BYTES=len(CONTENT),
    MAX_PENDING_BYTES=len(CONTENT),
)
class PublicationReconcileTests(ArchiveFixture, TestCase):
    def prepare(self, *, vault=True, checksum=DIGEST):
        self.client.force_login(self.archivist)
        self.begin_url = "/api/vault/uploads" if vault else "/api/uploads"
        self.data = {"name": "payload.bin", "size": len(CONTENT), "sha256": checksum}
        if not vault:
            bucket = Bucket.objects.create(name="Legacy", folder="legacy")
            Grant.objects.create(user=self.archivist, bucket=bucket)
            self.data["bucket_id"] = bucket.pk
        response = self.post(self.begin_url, self.data)
        self.assertEqual(response.status_code, 201)
        self.uid = response.json()["id"]
        self.url = f"/api/uploads/{self.uid}"
        self.upload = Upload.objects.get(pk=self.uid)
        self.leaf = settings.ARCHIVE_ROOT / (root_name(self.upload.vault) if vault else "legacy")
        self.incoming = self.leaf / (".incoming-" + self.uid)
        self.stored = self.leaf / (self.uid + "-payload.bin")
        self.part = settings.STATE_DIR / "parts" / self.uid
        self.assertEqual(
            self.client.put(
                self.url + "/chunk?offset=0",
                CONTENT,
                content_type="application/octet-stream",
                HTTP_X_CHUNK_SHA256=DIGEST,
            ).status_code,
            200,
        )

    def finish(self):
        return self.post(self.url + "/finish", {})

    def assert_retained(self):
        self.assertEqual(self.client.delete(self.url).status_code, 409)
        self.assertEqual(self.finish().status_code, 409)
        Upload.objects.filter(pk=self.uid).update(
            created=timezone.now() - timedelta(seconds=settings.UPLOAD_TTL_SECONDS + 1)
        )
        self.assertEqual(storage.cleanup_expired(), 0)
        self.upload.refresh_from_db()
        self.assertEqual(self.upload.state, "reconcile")
        self.assertEqual(self.part.read_bytes(), CONTENT)
        self.assertEqual(self.post(self.begin_url, self.data).status_code, 429)
        if self.upload.vault_id:
            tree = self.client.get("/api/vault").json()
            self.assertEqual(tree["charged_bytes"], len(CONTENT))
            self.assertEqual(tree["files"], [])

    def test_exclusive_create_takes_effect_then_reports_error(self):
        self.prepare(vault=False)
        real_open = os.open

        def create_then_fail(path, *args, **kwargs):
            fd = real_open(path, *args, **kwargs)
            if path == self.incoming.name:
                os.close(fd)
                raise OSError(errno.EIO, "synthetic lost create result")
            return fd

        with patch("os.open", side_effect=create_then_fail):
            self.assertEqual(self.finish().status_code, 503)
        self.assertEqual(self.incoming.read_bytes(), b"")
        self.assertFalse(self.stored.exists())
        self.assert_retained()
        self.assertTrue(self.incoming.is_file())

    def test_link_takes_effect_then_reports_error(self):
        self.prepare()
        real_link = os.link

        def link_then_fail(source, destination, **kwargs):
            real_link(source, destination, **kwargs)
            raise OSError(errno.EIO, "synthetic lost link result")

        with patch("os.link", side_effect=link_then_fail):
            self.assertEqual(self.finish().status_code, 503)
        self.assert_retained()
        self.assertEqual(self.stored.read_bytes(), CONTENT)
        self.assertFalse(self.incoming.exists())

    def test_destination_probe_cannot_confirm_absence(self):
        self.prepare()
        self.stored.write_bytes(b"preexisting bytes")
        real_stat = os.stat

        def fail_probe(path, *args, **kwargs):
            if path == self.stored.name and kwargs.get("dir_fd") is not None:
                raise OSError(errno.EIO, "synthetic destination lookup failure")
            return real_stat(path, *args, **kwargs)

        with patch("os.stat", side_effect=fail_probe):
            self.assertEqual(self.finish().status_code, 503)
        self.assert_retained()
        self.assertEqual(self.stored.read_bytes(), b"preexisting bytes")

    def test_cleanup_unlink_takes_effect_then_reports_error(self):
        self.prepare(checksum="0" * 64)
        real_unlink = os.unlink

        def unlink_then_fail(path, **kwargs):
            real_unlink(path, **kwargs)
            if path == self.incoming.name:
                raise OSError(errno.EIO, "synthetic lost cleanup unlink result")

        with patch("os.unlink", side_effect=unlink_then_fail):
            self.assertEqual(self.finish().status_code, 409)
        self.assertFalse(self.incoming.exists())
        self.assert_retained()

    def test_cleanup_sync_failure_does_not_make_transfer_cancellable(self):
        self.prepare(checksum="0" * 64)
        real_fsync = os.fsync
        cleanup_attempted = []

        def fail_leaf_sync(fd):
            if os.path.samestat(os.fstat(fd), self.leaf.stat()):
                self.assertFalse(self.incoming.exists())
                cleanup_attempted.append(True)
                raise OSError(errno.EIO, "synthetic cleanup sync failure")
            real_fsync(fd)

        with patch("os.fsync", side_effect=fail_leaf_sync):
            self.assertEqual(self.finish().status_code, 409)
        self.assertEqual(cleanup_attempted, [True])
        self.assert_retained()

    def test_durably_compensated_publication_failure_can_retry(self):
        self.prepare()
        real_fsync = os.fsync
        leaf_syncs = []

        def fail_first_leaf_sync(fd):
            if os.path.samestat(os.fstat(fd), self.leaf.stat()):
                leaf_syncs.append(sorted(os.listdir(fd)))
                if len(leaf_syncs) == 1:
                    raise OSError(errno.EIO, "synthetic publication sync failure")
            real_fsync(fd)

        with patch("os.fsync", side_effect=fail_first_leaf_sync):
            self.assertEqual(self.finish().status_code, 503)
        self.assertEqual(leaf_syncs, [[self.stored.name], []])
        self.upload.refresh_from_db()
        self.assertEqual(self.upload.state, "pending")
        self.assertEqual(self.part.read_bytes(), CONTENT)
        receipt = self.finish()
        self.assertEqual(receipt.status_code, 200)
        self.assertEqual(receipt.json()["sha256"], DIGEST)
        self.assertEqual(self.stored.read_bytes(), CONTENT)
        self.assertFalse(self.part.exists())

    def test_compensation_preserves_replaced_archive_entry(self):
        self.prepare()
        real_fsync = os.fsync
        replaced = False

        def replace_fixture_entry(fd):
            nonlocal replaced
            if not replaced and os.path.samestat(os.fstat(fd), self.leaf.stat()):
                replaced = True
                self.stored.rename(self.leaf / "retained-original")
                self.stored.write_bytes(b"separate fixture file")
                raise OSError(errno.EIO, "synthetic publication sync failure")
            real_fsync(fd)

        with patch("os.fsync", side_effect=replace_fixture_entry):
            self.assertEqual(self.finish().status_code, 503)
        self.assertTrue(replaced)
        self.assertEqual(self.stored.read_bytes(), b"separate fixture file")
        self.assertEqual((self.leaf / "retained-original").read_bytes(), CONTENT)
        self.assert_retained()

    def test_durable_cleanup_after_checksum_refusal_leaves_pending(self):
        self.prepare(checksum="0" * 64)
        real_fsync = os.fsync
        leaf_syncs = []

        def record_leaf_sync(fd):
            if os.path.samestat(os.fstat(fd), self.leaf.stat()):
                leaf_syncs.append(os.listdir(fd))
            real_fsync(fd)

        with patch("os.fsync", side_effect=record_leaf_sync):
            self.assertEqual(self.finish().status_code, 409)
        self.assertEqual(leaf_syncs, [[]])
        self.upload.refresh_from_db()
        self.assertEqual(self.upload.state, "pending")
        self.assertEqual(self.part.read_bytes(), CONTENT)
        self.assertEqual(self.client.delete(self.url).status_code, 200)
        self.assertFalse(self.part.exists())
