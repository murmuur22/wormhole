from io import StringIO
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import OperationalError, connection
from django.test import TransactionTestCase, override_settings

from core.models import PersonalAssignment, Vault
from tests.test_archive import ArchiveFixture


@override_settings(VAULT_ENABLED=True)
class PersonalRecoveryTests(ArchiveFixture, TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.admin)
        with override_settings(ROOT_URLCONF="wormhole.urls_admin"):
            self.assertEqual(self.post("/admin/api/personal/root", {"folder": "Wormhole"}).status_code, 201)
            r = self.post("/admin/api/personal/buckets", {"folder": "Letters"})
            self.assertEqual(r.status_code, 201)
            self.bucket = r.json()["id"]
        self.client.force_login(self.archivist)
        # Create a real owner namespace before simulating an interrupted grant.
        r = self.post("/api/vault/uploads", {"folder": "", "name": "root-item", "size": 0})
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.post(f'/api/uploads/{r.json()["id"]}/finish', {}).status_code, 200)
        vault = Vault.objects.get(user=self.archivist)
        self.dest = settings.ARCHIVE_ROOT / ".wormhole-users/Wormhole" / ("@user-" + vault.pk.hex) / "Letters"

    def grant(self, allowed=True, *, login=True):
        if login:
            self.client.force_login(self.admin)
        with override_settings(ROOT_URLCONF="wormhole.urls_admin"):
            return self.post("/admin/api/personal/assignments", {
                "bucket_id": self.bucket, "user_id": self.archivist.pk, "allowed": allowed,
            })

    def recover(self):
        out = StringIO()
        call_command("quarantine_personal_bucket", self.archivist.pk, self.bucket, stdout=out)
        return Path(out.getvalue().strip())

    def test_interrupted_grant_can_be_retried_after_quarantine(self):
        # mkdir persisted but SQLite never committed the assignment.
        self.dest.mkdir()
        before = self.dest.stat()
        self.assertEqual(self.grant().status_code, 503)
        moved = self.recover()
        self.assertFalse(self.dest.exists())
        self.assertEqual(moved.stat().st_ino, before.st_ino)
        self.assertEqual(list(moved.iterdir()), [])
        self.assertFalse(PersonalAssignment.objects.filter(bucket_id=self.bucket).exists())
        self.assertEqual(self.grant().status_code, 200)
        self.assertNotEqual(self.dest.stat().st_ino, before.st_ino)
        self.assertEqual(moved.stat().st_ino, before.st_ino)

    def test_persisted_grant_even_if_revoked_is_never_quarantined(self):
        self.assertEqual(self.grant().status_code, 200)
        for allowed in (True, False):
            with self.subTest(allowed=allowed):
                if not allowed:
                    self.assertEqual(self.grant(False).status_code, 200)
                with self.assertRaisesMessage(CommandError, "assignment exists"):
                    self.recover()
                self.assertTrue(self.dest.is_dir())

    def test_unknown_files_are_never_moved_or_adopted(self):
        self.dest.mkdir()
        original = self.dest / "untracked.bin"
        original.write_bytes(b"unknown bytes")
        with self.assertRaisesMessage(CommandError, "not empty"):
            self.recover()
        self.assertEqual(original.read_bytes(), b"unknown bytes")
        self.assertEqual(self.grant().status_code, 503)

    def test_commit_failure_leaves_empty_directory_recoverable(self):
        self.client.force_login(self.admin)
        with patch.object(connection, "commit", side_effect=OperationalError("synthetic commit failure")) as commit:
            self.assertEqual(self.grant(login=False).status_code, 503)
        commit.assert_called_once()
        self.assertTrue(self.dest.is_dir())
        self.assertFalse(PersonalAssignment.objects.filter(bucket_id=self.bucket).exists())
        self.assertTrue(self.recover().is_dir())
        self.assertEqual(self.grant().status_code, 200)

    def test_commit_that_raises_after_durability_is_not_quarantined(self):
        self.client.force_login(self.admin)
        commit = connection.commit

        def commit_then_fail():
            commit()
            raise OperationalError("synthetic lost commit result")

        with patch.object(connection, "commit", side_effect=commit_then_fail) as injected:
            self.assertEqual(self.grant(login=False).status_code, 503)
        injected.assert_called_once()
        self.assertTrue(PersonalAssignment.objects.filter(bucket_id=self.bucket, active=True).exists())
        with self.assertRaisesMessage(CommandError, "assignment exists"):
            self.recover()
        self.assertTrue(self.dest.is_dir())
        self.assertEqual(self.grant().status_code, 200)
