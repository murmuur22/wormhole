import hashlib

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TransactionTestCase, override_settings

from tests.test_archive import ArchiveFixture


@override_settings(VAULT_ENABLED=True, VAULT_DEFAULT_FOLDERS=[])
class PersonalBucketTests(ArchiveFixture, TransactionTestCase):
    # Closing a streaming FileResponse ends a real request and can close its
    # file-backed SQLite connection. Do not hold TestCase's wrapping transaction
    # across that boundary; subsequent requests must be able to reopen it.
    root_url = "/admin/api/personal/root"
    bucket_url = "/admin/api/personal/buckets"
    assignment_url = "/admin/api/personal/assignments"

    def configure(self):
        self.client.force_login(self.admin)
        with override_settings(ROOT_URLCONF="wormhole.urls_admin"):
            self.assertEqual(self.post(self.root_url, {"folder": "Wormhole"}).status_code, 201)
            response = self.post(self.bucket_url, {"folder": "Photos"})
            self.assertEqual(response.status_code, 201, response.content)
            bucket_id = response.json()["id"]
            self.assertEqual(self.assign(bucket_id, True).status_code, 200)
        return bucket_id

    def assign(self, bucket_id, allowed):
        return self.post(self.assignment_url, {
            "bucket_id": bucket_id, "user_id": self.archivist.pk, "allowed": allowed,
        })

    def test_assignment_upload_download_and_owner_isolation(self):
        bucket_id = self.configure()
        self.client.force_login(self.archivist)
        tree = self.client.get("/api/vault").json()
        self.assertEqual(tree["destinations"], ["Photos"])
        self.assertEqual(tree["folders"], ["Photos"])
        owner_dir = settings.ARCHIVE_ROOT / ".wormhole-users" / "Wormhole" / tree["namespace"]
        self.assertTrue((owner_dir / "Photos").is_dir())
        body = b"synthetic bytes\x00\xff"
        digest = hashlib.sha256(body).hexdigest()
        request = {"folder": "Photos", "name": "photo.bin", "size": len(body)}
        begin = self.post("/api/vault/uploads", request)
        self.assertEqual(begin.status_code, 201, begin.content)
        url = f'/api/uploads/{begin.json()["id"]}'
        chunk = self.client.put(
            url + "/chunk?offset=0", body, content_type="application/octet-stream",
            HTTP_X_CHUNK_SHA256=digest,
        )
        self.assertEqual(chunk.status_code, 200)
        response = self.post(url + "/finish", {})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(next((owner_dir / "Photos").iterdir()).read_bytes(), body)
        download = f'/api/vault/files/{begin.json()["id"]}'
        response = self.client.get(download)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), body)
        response.close()
        pending = self.post("/api/vault/uploads", {**request, "size": 0})
        self.assertEqual(pending.status_code, 201)
        self.client.force_login(self.admin)
        with override_settings(ROOT_URLCONF="wormhole.urls_admin"):
            self.assertEqual(self.assign(bucket_id, False).status_code, 200)
        self.client.force_login(self.archivist)
        self.assertEqual(self.post("/api/vault/uploads", request).status_code, 403)
        self.assertEqual(self.post(f'/api/uploads/{pending.json()["id"]}/finish', {}).status_code, 403)
        tree = self.client.get("/api/vault").json()
        self.assertEqual(tree["destinations"], [])
        self.assertEqual(tree["folders"], ["Photos"])
        response = self.client.get(download)
        self.assertEqual(response.status_code, 200)
        response.close()
        other = get_user_model().objects.create_user("other")
        self.client.force_login(other)
        self.assertEqual(self.client.get("/api/vault").json()["files"], [])
        self.assertEqual(self.client.get(download).status_code, 404)
        self.assertEqual(self.post("/api/vault/uploads", request).status_code, 403)
        self.assertEqual(self.post("/api/vault/uploads", {**request, "folder": "", "size": 0}).status_code, 201)

    def test_completed_file_remains_readable_after_archive_restore(self):
        from shutil import copytree

        self.configure()
        self.client.force_login(self.archivist)
        body = b"fixture to restore\x00\xff"
        begin = self.post("/api/vault/uploads", {"folder": "Photos", "name": "restore.bin", "size": len(body)})
        self.assertEqual(begin.status_code, 201, begin.content)
        upload_id = begin.json()["id"]
        url = f"/api/uploads/{upload_id}"
        response = self.client.put(
            url + "/chunk?offset=0", body, content_type="application/octet-stream",
            HTTP_X_CHUNK_SHA256=hashlib.sha256(body).hexdigest(),
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.post(url + "/finish", {}).status_code, 200)
        download = f"/api/vault/files/{upload_id}"
        response = self.client.get(download)
        self.addCleanup(response.close)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), body)
        response.close()
        restored = settings.ARCHIVE_ROOT.parent / "restored-archive"
        copytree(settings.ARCHIVE_ROOT, restored)
        root = ".wormhole-users/Wormhole"
        self.assertNotEqual((restored / root).stat().st_ino, (settings.ARCHIVE_ROOT / root).stat().st_ino)
        with override_settings(ARCHIVE_ROOT=restored):
            response = self.client.get(download)
            self.addCleanup(response.close)
            self.assertEqual(response.status_code, 200, getattr(response, "content", None))
            self.assertEqual(b"".join(response.streaming_content), body)

    def test_failed_assignment_sync_can_be_retried(self):
        import errno
        import os
        from unittest.mock import patch

        from core.models import PersonalAssignment, Vault

        self.configure()
        vault = Vault.objects.get(user=self.archivist)
        dest = settings.ARCHIVE_ROOT / ".wormhole-users/Wormhole" / ("@user-" + vault.pk.hex) / "Letters"
        actual_fsync = os.fsync
        injected = []

        def fail_destination(fd):
            if dest.exists() and os.path.samestat(os.fstat(fd), dest.stat()):
                injected.append(True)
                raise OSError(errno.EIO, "test destination sync failure")
            actual_fsync(fd)

        with override_settings(ROOT_URLCONF="wormhole.urls_admin"):
            created = self.post(self.bucket_url, {"folder": "Letters"})
            self.assertEqual(created.status_code, 201)
            bucket_id = created.json()["id"]
            with patch("core.personal.os.fsync", fail_destination):
                self.assertEqual(self.assign(bucket_id, True).status_code, 503)
            self.assertEqual(injected, [True])
            self.assertFalse(PersonalAssignment.objects.filter(bucket_id=bucket_id).exists())
            self.assertEqual(self.assign(bucket_id, True).status_code, 200)
            self.assertTrue(dest.is_dir())

    def test_failed_assignment_preserves_replaced_directory(self):
        import errno
        import os
        from unittest.mock import patch

        from core.models import PersonalAssignment, Vault

        self.configure()
        vault = Vault.objects.get(user=self.archivist)
        owner = settings.ARCHIVE_ROOT / ".wormhole-users/Wormhole" / ("@user-" + vault.pk.hex)
        dest, moved = owner / "Letters", owner / "saved-original"
        actual_fsync = os.fsync
        injected = []

        def replace_destination(fd):
            if dest.exists() and os.path.samestat(os.fstat(fd), dest.stat()):
                dest.rename(moved)
                dest.mkdir()
                injected.append(True)
                raise OSError(errno.EIO, "test destination replacement")
            actual_fsync(fd)

        with override_settings(ROOT_URLCONF="wormhole.urls_admin"):
            created = self.post(self.bucket_url, {"folder": "Letters"})
            self.assertEqual(created.status_code, 201)
            bucket_id = created.json()["id"]
            with patch("core.personal.os.fsync", replace_destination):
                self.assertEqual(self.assign(bucket_id, True).status_code, 503)
            self.assertEqual(injected, [True])
            self.assertTrue(moved.is_dir())
            self.assertTrue(dest.is_dir())
            self.assertEqual(self.assign(bucket_id, True).status_code, 503)
            self.assertFalse(PersonalAssignment.objects.filter(bucket_id=bucket_id).exists())

    def test_health_rejects_unusable_enabled_personal_root(self):
        self.configure()
        marker = settings.ARCHIVE_ROOT / ".wormhole-users/Wormhole/.wormhole-root-id"
        original = marker.read_bytes()
        for surface in ("portal", "admin"):
            with self.subTest(surface=surface), override_settings(SURFACE=surface):
                try:
                    self.assertEqual(self.client.get("/health").status_code, 200)
                    marker.unlink()
                    self.assertEqual(self.client.get("/health").status_code, 503)
                    marker.write_bytes(b"unexpected identity\n")
                    self.assertEqual(self.client.get("/health").status_code, 503)
                    with override_settings(VAULT_ENABLED=False):
                        self.assertEqual(self.client.get("/health").status_code, 200)
                finally:
                    marker.write_bytes(original)
                self.assertEqual(self.client.get("/health").status_code, 200)

    def test_root_cannot_escape_or_be_repointed(self):
        self.client.force_login(self.archivist)
        with override_settings(ROOT_URLCONF="wormhole.urls_admin"):
            self.assertEqual(self.post(self.root_url, {"folder": "Wormhole"}).status_code, 403)
        self.client.force_login(self.admin)
        with override_settings(ROOT_URLCONF="wormhole.urls_admin"):
            for folder in ("/etc", "../other", "a/b", ""):
                self.assertEqual(self.post(self.root_url, {"folder": folder}).status_code, 400)
            self.assertEqual(self.post(self.root_url, {"folder": "Wormhole"}).status_code, 201)
            self.assertEqual(self.post(self.root_url, {"folder": "Different"}).status_code, 409)
            self.assertEqual(self.client.get("/admin/api/state").json()["personal"]["root"], "Wormhole")
