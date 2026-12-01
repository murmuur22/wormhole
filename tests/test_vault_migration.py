"""Migrate a real legacy schema and preserve both bytes and pending destination."""

import hashlib
import uuid

from django.conf import settings
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, override_settings

from tests.test_archive import ArchiveFixture


class VaultMigrationTests(ArchiveFixture, TransactionTestCase):
    def test_health_rejects_pre_personal_bucket_schema(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        previous = [("core", "0004_upload_vault_path_alter_upload_bucket_vault_and_more")]
        try:
            executor.migrate(previous)
            for surface in ("portal", "admin"):
                with self.subTest(surface=surface), override_settings(SURFACE=surface):
                    self.assertEqual(self.client.get("/health").status_code, 503)
        finally:
            MigrationExecutor(connection).migrate(latest)
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["schema"], 3)

    @override_settings(VAULT_ENABLED=True)
    def test_legacy_byte_equality_and_pending_destination_after_upgrade(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        old_target = [("core", "0003_loginwindow")]
        try:
            executor.migrate(old_target)
            apps = executor.loader.project_state(old_target).apps
            bucket = apps.get_model("core", "Bucket").objects.create(
                name="Legacy", folder="legacy"
            )
            apps.get_model("core", "Grant").objects.create(
                user_id=self.archivist.pk, bucket=bucket
            )
            content = b"synthetic legacy unchanged\x00\xff"
            legacy = settings.ARCHIVE_ROOT / "legacy"
            legacy.mkdir()
            (legacy / "old.bin").write_bytes(content)
            (legacy / "untracked.bin").write_bytes(b"never adopt")
            old = apps.get_model("core", "Upload").objects.create(
                user_id=self.archivist.pk,
                bucket=bucket,
                original_name="old.bin",
                size=len(content),
                state="complete",
                stored_name="old.bin",
            )
            pending_id = uuid.uuid4()
            apps.get_model("core", "Upload").objects.create(
                id=pending_id,
                user_id=self.archivist.pk,
                bucket=bucket,
                original_name="pending.bin",
                size=len(content),
                offset=len(content),
            )
            parts = settings.STATE_DIR / "parts"
            parts.mkdir()
            (parts / str(pending_id)).write_bytes(content)
            before = {p.name: p.read_bytes() for p in legacy.iterdir()}
            self.assertEqual(self.client.get("/health").status_code, 503)
            executor = MigrationExecutor(connection)
            executor.migrate(latest)
            from core.models import Upload, Vault

            migrated = Upload.objects.get(pk=old.pk)
            self.assertEqual(migrated.bucket_id, bucket.pk)
            self.assertIsNone(migrated.vault_id)
            self.assertFalse(Vault.objects.exists())
            self.assertEqual(before, {p.name: p.read_bytes() for p in legacy.iterdir()})
            self.client.force_login(self.archivist)
            self.assertEqual(self.client.get("/api/vault").json()["files"], [])
            self.assertEqual(
                self.post(f"/api/uploads/{pending_id}/finish", {}).status_code, 200
            )
            finished = Upload.objects.get(pk=pending_id)
            self.assertIsNone(finished.vault_id)
            self.assertEqual((legacy / finished.stored_name).read_bytes(), content)
            for name, data in before.items():
                self.assertEqual((legacy / name).read_bytes(), data)
            print(
                "Legacy fixture byte equality SHA256:",
                hashlib.sha256(content).hexdigest(),
            )
        finally:
            MigrationExecutor(connection).migrate(latest)
