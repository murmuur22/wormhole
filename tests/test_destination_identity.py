import os
import stat
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase, override_settings

from core.models import Bucket, Grant, Upload
from core.vault import root_name
from tests.test_archive import ArchiveFixture


@override_settings(VAULT_ENABLED=True, VAULT_DEFAULT_FOLDERS=[])
class DestinationIdentityTests(ArchiveFixture, TestCase):
    def test_changed_destination_retains_reservation_without_a_receipt(self):
        self.client.force_login(self.archivist)
        root = settings.ARCHIVE_ROOT
        bucket = Bucket.objects.create(name="Legacy", folder="bucket")
        Grant.objects.create(user=self.archivist, bucket=bucket)
        sync = os.fsync
        for vault in (False, True):
            with self.subTest(vault=vault):
                route = "/api/vault/uploads" if vault else "/api/uploads"
                fields = {"folder": "sub"} if vault else {"bucket_id": bucket.pk}
                response = self.post(route, {"name": "probe", "size": 0, **fields})
                self.assertEqual(response.status_code, 201)
                upload = Upload.objects.get(pk=response.json()["id"])
                dest = (
                    root / root_name(upload.vault) / "d-737562"
                    if vault
                    else root / "bucket"
                )
                held = dest.with_name("former")
                changed = False

                def sync_fixture(fd):
                    nonlocal changed
                    sync(fd)
                    if not changed and stat.S_ISREG(os.fstat(fd).st_mode):
                        dest.rename(held)
                        dest.mkdir()
                        (dest / "existing").write_bytes(b"keep")
                        changed = True

                finish = f"/api/uploads/{upload.pk}/finish"
                with patch("os.fsync", side_effect=sync_fixture):
                    result = self.post(finish, {})
                self.assertTrue(changed)
                self.assertEqual(result.status_code, 503)
                upload.refresh_from_db()
                self.assertEqual(upload.state, "reconcile")
                self.assertFalse(upload.stored_name)
                self.assertTrue(
                    (settings.STATE_DIR / "parts" / str(upload.pk)).is_file()
                )
                self.assertEqual(list(held.iterdir()), [])
                self.assertEqual(list(dest.iterdir()), [dest / "existing"])
                self.assertEqual((dest / "existing").read_bytes(), b"keep")
                self.assertEqual(self.post(finish, {}).status_code, 409)

    def test_unchanged_destination_still_publishes(self):
        self.client.force_login(self.archivist)
        response = self.post("/api/vault/uploads", {"name": "probe", "size": 0})
        self.assertEqual(response.status_code, 201)
        result = self.post(f"/api/uploads/{response.json()['id']}/finish", {})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["state"], "complete")
