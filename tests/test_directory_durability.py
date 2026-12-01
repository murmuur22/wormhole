import errno
import os
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase, override_settings

from core.models import Bucket, Grant, Upload
from core.vault import root_name
from tests.test_archive import ArchiveFixture


@override_settings(VAULT_ENABLED=True, VAULT_DEFAULT_FOLDERS=[])
class DirectoryDurabilityTests(ArchiveFixture, TestCase):
    def test_vault_namespace_parent_synced_at_provisioning(self):
        self.client.force_login(self.archivist)
        archive = settings.ARCHIVE_ROOT
        synced = []
        real_fsync = os.fsync

        def record(fd):
            if os.path.samestat(os.fstat(fd), archive.stat()):
                synced.extend(archive.glob(".wormhole-vault-*"))
            real_fsync(fd)

        with patch("os.fsync", side_effect=record):
            response = self.post("/api/vault/uploads", {"name": "empty", "size": 0})
        self.assertEqual(response.status_code, 201)
        upload = Upload.objects.get(pk=response.json()["id"])
        self.assertEqual(synced, [archive / root_name(upload.vault)])

    def test_nested_destinations_resync_existing_entries_before_receipt(self):
        self.client.force_login(self.archivist)
        archive = settings.ARCHIVE_ROOT
        real_fsync = os.fsync
        for is_vault in (False, True):
            with self.subTest(vault=is_vault):
                data = {"name": "empty", "size": 0}
                if is_vault:
                    data["folder"] = "outer/inner"
                    response = self.post("/api/vault/uploads", data)
                else:
                    bucket = Bucket.objects.create(name="Legacy", folder="outer/inner")
                    Grant.objects.create(user=self.archivist, bucket=bucket)
                    data["bucket_id"] = bucket.pk
                    response = self.post("/api/uploads", data)
                self.assertEqual(response.status_code, 201)
                upload = Upload.objects.get(pk=response.json()["id"])
                parents = [archive]
                if is_vault:
                    parents.append(archive / root_name(upload.vault))
                    outer, inner = "d-" + b"outer".hex(), "d-" + b"inner".hex()
                else:
                    outer, inner = "outer", "inner"
                parents.append(parents[-1] / outer)
                leaf = parents[-1] / inner
                self.assertFalse(parents[-1].exists())
                synced = []
                fail = True

                def record(fd):
                    info = os.fstat(fd)
                    for path in [*parents, leaf]:
                        if path.exists() and os.path.samestat(info, path.stat()):
                            synced.append(path)
                            if path == parents[-1] and fail:
                                self.assertTrue(leaf.is_dir())
                                raise OSError(errno.EIO, "synthetic parent sync failure")
                            break
                    else:
                        synced.append("file")
                    real_fsync(fd)

                finish = f"/api/uploads/{upload.pk}/finish"
                with patch("os.fsync", side_effect=record):
                    refused = self.post(finish, {})
                    self.assertEqual(refused.status_code, 503)
                    self.assertEqual(synced, parents)
                    upload.refresh_from_db()
                    self.assertEqual(upload.state, "pending")
                    self.assertEqual(list(leaf.iterdir()), [])
                    self.assertTrue((settings.STATE_DIR / "parts" / str(upload.pk)).is_file())
                    synced.clear()
                    fail = False
                    receipt = self.post(finish, {})
                self.assertEqual(receipt.status_code, 200)
                self.assertEqual(receipt.json()["state"], "complete")
                self.assertEqual(synced, [*parents, "file", leaf])
