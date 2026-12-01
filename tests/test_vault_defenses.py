import hashlib
import uuid
from unittest.mock import patch

from django.conf import settings
from django.test import Client, TestCase, override_settings

from core.models import ApiToken, Upload, Vault
from core.vault import root_name
from tests.test_archive import ArchiveFixture
from tests import test_vault as flow


@override_settings(
    VAULT_ENABLED=True,
    VAULT_DEFAULT_FOLDERS=["Documents", "Photos"],
    VAULT_QUOTA_BYTES=1024,
)
class VaultDefenseTests(ArchiveFixture, TestCase):
    upload = flow.VaultFlowTests.upload

    def test_lazy_defaults_custom_case_mapping_and_no_adoption(self):
        self.client.force_login(self.archivist)
        self.assertEqual(self.client.get("/api/vault").json()["files"], [])
        self.assertFalse(Vault.objects.exists())
        uid, _ = self.upload(folder="Photos/Case")
        vault = Vault.objects.get(user=self.archivist)
        root = settings.ARCHIVE_ROOT / root_name(vault)
        self.assertTrue((root / ("d-" + b"Documents".hex())).is_dir())
        (root / "untracked-secret").write_bytes(b"not adopted")
        other_uid, _ = self.upload(folder="Photos/case")
        self.assertNotEqual(uid, other_uid)
        self.assertEqual(len(self.client.get("/api/vault").json()["files"]), 2)
        for name in [b"Case", b"case"]:
            self.assertTrue(
                (root / ("d-" + b"Photos".hex()) / ("d-" + name.hex())).is_dir()
            )

    def test_traversal_and_symlink_guards(self):
        self.client.force_login(self.archivist)
        for folder in [
            "../x",
            "/absolute",
            "a//b",
            "a/./b",
            "a\\b",
            "a/..",
            "a\x00b",
            "a/",
        ]:
            self.assertEqual(
                self.post(
                    "/api/vault/uploads", {"name": "x", "size": 0, "folder": folder}
                ).status_code,
                400,
            )
        uid, _ = self.upload(folder="Documents")
        upload = Upload.objects.get(pk=uid)
        root = settings.ARCHIVE_ROOT / root_name(upload.vault)
        file = root / ("d-" + b"Documents".hex()) / upload.stored_name
        outside = settings.STATE_DIR / "synthetic-outside"
        outside.write_bytes(b"outside")
        file.unlink()
        file.symlink_to(outside)
        self.assertEqual(self.client.get(f"/api/vault/files/{uid}").status_code, 503)
        self.assertEqual(outside.read_bytes(), b"outside")
        file.unlink()
        folder = file.parent
        folder.rmdir()
        folder.symlink_to(settings.STATE_DIR, target_is_directory=True)
        self.assertEqual(self.client.get(f"/api/vault/files/{uid}").status_code, 503)
        pending = self.post(
            "/api/vault/uploads", {"name": "x", "size": 0, "folder": "Documents"}
        ).json()["id"]
        self.assertEqual(
            self.post(f"/api/uploads/{pending}/finish", {}).status_code, 503
        )
        self.assertFalse((settings.STATE_DIR / (pending + "-x")).exists())

    def test_preexisting_root_is_not_adopted(self):
        identity = uuid.UUID("12345678-1234-1234-1234-123456789abc")
        existing = settings.ARCHIVE_ROOT / (".wormhole-vault-" + identity.hex)
        existing.mkdir()
        (existing / "arbitrary").write_bytes(b"keep")
        self.client.force_login(self.archivist)
        with patch.object(Vault._meta.pk, "_get_default", return_value=identity):
            self.assertEqual(
                self.post("/api/vault/uploads", {"name": "x", "size": 0}).status_code,
                503,
            )
        self.assertFalse(Vault.objects.exists())
        self.assertEqual((existing / "arbitrary").read_bytes(), b"keep")

    @override_settings(VAULT_QUOTA_BYTES=20)
    def test_retained_plus_inflight_quota_and_cancellation(self):
        self.upload(content=b"1234567890")
        pending = self.post("/api/vault/uploads", {"name": "x", "size": 10})
        self.assertEqual(pending.status_code, 201)
        self.assertEqual(
            self.post("/api/vault/uploads", {"name": "x", "size": 1}).status_code, 413
        )
        self.assertEqual(self.client.get("/api/vault").json()["charged_bytes"], 20)
        self.assertEqual(
            self.client.delete("/api/uploads/" + pending.json()["id"]).status_code, 200
        )
        self.assertEqual(self.client.get("/api/vault").json()["charged_bytes"], 10)
        self.assertEqual(
            self.post("/api/vault/uploads", {"name": "x", "size": 10}).status_code, 201
        )

    def test_tokens_disabled_switch_csrf_and_missing_marker_fail_closed(self):
        uid, _ = self.upload()
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.archivist)
        self.assertEqual(
            csrf.post(
                "/api/vault/uploads", {}, content_type="application/json"
            ).status_code,
            403,
        )
        raw = "s" * 43
        ApiToken.objects.create(
            user=self.archivist,
            label="synthetic",
            digest=hashlib.sha256(raw.encode()).hexdigest(),
        )
        headers = {"HTTP_AUTHORIZATION": "Bearer " + raw}
        self.assertEqual(self.client.get("/api/vault", **headers).status_code, 403)
        self.assertEqual(
            self.client.get(f"/api/vault/files/{uid}", **headers).status_code, 403
        )
        self.assertEqual(
            self.client.post(
                "/api/vault/uploads",
                '{"name":"x","size":0}',
                content_type="application/json",
                **headers,
            ).status_code,
            403,
        )
        with override_settings(VAULT_ENABLED=False):
            self.assertEqual(self.client.get("/api/vault").status_code, 404)
            self.assertEqual(
                self.client.get(f"/api/vault/files/{uid}").status_code, 404
            )
        (settings.ARCHIVE_ROOT / ".wormhole-archive-id").unlink()
        self.assertEqual(self.client.get(f"/api/vault/files/{uid}").status_code, 503)

    def test_vault_metadata_is_not_in_cross_user_admin_state(self):
        uid, _ = self.upload()
        self.client.force_login(self.admin)
        with override_settings(ROOT_URLCONF="wormhole.urls_admin"):
            response = self.client.get("/admin/api/state")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(uid, [row["id"] for row in response.json()["uploads"]])

    def test_publication_never_overwrites_and_uncertainty_stays_charged(self):
        from core.vault import vault_directory

        self.client.force_login(self.archivist)
        response = self.post("/api/vault/uploads", {"name": "empty", "size": 1})
        uid = response.json()["id"]
        self.client.put(
            f"/api/uploads/{uid}/chunk?offset=0",
            b"x",
            content_type="application/octet-stream",
            HTTP_X_CHUNK_SHA256=hashlib.sha256(b"x").hexdigest(),
        )
        upload = Upload.objects.get(pk=uid)
        with vault_directory(upload.vault) as fd:
            import os

            file = os.open(
                uid + "-empty", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=fd
            )
            with os.fdopen(file, "wb") as target:
                target.write(b"keep existing")
        self.assertEqual(self.post(f"/api/uploads/{uid}/finish", {}).status_code, 409)
        self.assertEqual(self.client.get("/api/vault").json()["charged_bytes"], 1)
        self.assertEqual(self.client.delete(f"/api/uploads/{uid}").status_code, 409)
        root = settings.ARCHIVE_ROOT / root_name(upload.vault)
        self.assertEqual((root / (uid + "-empty")).read_bytes(), b"keep existing")
