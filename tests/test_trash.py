"""Synthetic phase-4 behavior; no real storage enrollment."""
from io import StringIO
from datetime import timedelta
import hashlib
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlencode

from django.conf import settings
from django.core.management import get_commands, call_command, CommandError
from django.test import override_settings
from django.db import connection, connections, OperationalError


from core.models import ReviewDisposition, TrashPolicy, TrashExpiry, Upload
from core import storage

from tests import test_disposition as inherited


@override_settings(ROOT_URLCONF="wormhole.urls_admin")
class TrashTests(inherited.DispositionTests):

    def enable_trash(self):
        self.trash_root = settings.ARCHIVE_ROOT.parent / "trash"
        self.trash_root.mkdir()
        self.trash_pin = {"path": str(self.trash_root), "chain": inherited.pin(self.trash_root)}
        config = override_settings(REVIEWER_TRASH_PIN=self.trash_pin)
        config.enable()
        self.addCleanup(config.disable)
        self.assertEqual(self.save_policy().status_code, 302)
        self.trash_url = f"/admin/reviewer/items/{self.item.upload_id}/trash/"

    def save_policy(self, **changes):
        data = {"revision": "0", "enabled": "1", "days": "30", "target_id": "trash"}
        data.update(changes)
        return self.post("/admin/reviewer/trash/settings/", data)

    def trash_action(self, **changes):
        data = {"revision": "1", "policy_revision": "1", "target_id": "trash"}
        data.update(changes)
        return self.post(self.trash_url, data)

    def completed_trash(self):
        self.enable_trash()
        snapshot = Upload.objects.values().get(pk=self.item.upload_id)
        self.assertEqual(self.trash_action().status_code, 302)
        self.assertEqual(Upload.objects.values().get(pk=self.item.upload_id), snapshot)
        self.journal = ReviewDisposition.objects.get(item=self.item)
        self.target = self.trash_root / self.item.stored_name
        self.assertEqual(self.target.read_bytes(), self.content)
        self.assertEqual(self.journal.action, "trash")
        self.assertFalse(self.source.exists())
        self.boundary = self.journal.finished + timedelta(days=30)

    def expiry(self, when=None, **options):
        output = StringIO()
        with patch("django.utils.timezone.now", return_value=when or self.boundary):
            call_command("expire_trash", stdout=output, **options)
        return output.getvalue()

    def post(self, url, data):
        return self.browser.post(url, urlencode(data), content_type="application/x-www-form-urlencoded",
                                 HTTP_X_CSRFTOKEN=self.browser.cookies[settings.CSRF_COOKIE_NAME].value)

    def test_admin_can_establish_trash_policy(self):
        response = self.post("/admin/reviewer/trash/settings/", {
            "revision": "0", "enabled": "0", "days": "30", "target_id": "trash"})
        self.assertEqual(response.status_code, 302)

    def test_trash_moves_receipt_bytes_to_separate_pin(self):
        root = settings.ARCHIVE_ROOT.parent / "trash"
        root.mkdir()
        with override_settings(REVIEWER_TRASH_PIN={"path": str(root), "chain": inherited.pin(root)}):
            self.assertEqual(self.post("/admin/reviewer/trash/settings/", {
                "revision": "0", "enabled": "1", "days": "30", "target_id": "trash"}).status_code, 302)
            response = self.post(f"/admin/reviewer/items/{self.item.upload_id}/trash/", {
                "revision": "1", "policy_revision": "1", "target_id": "trash"})
            self.assertEqual(response.status_code, 302)
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, "trashed")
        self.assertFalse(self.source.exists())
        self.assertEqual((root / self.item.stored_name).read_bytes(), self.content)

    def test_expiry_entrypoint_exists_and_defaults_read_only(self):
        self.assertIn("expire_trash", get_commands(), "Tracked Trash expiry entrypoint is missing")
        output = StringIO()
        call_command("expire_trash", stdout=output)
        self.assertIn("DRY RUN", output.getvalue())
        self.assertEqual(self.source.read_bytes(), self.content)

    def test_retention_exact_boundary_current_policy_and_repeat(self):
        self.completed_trash()
        unknown = self.trash_root / "untracked-old.bin"
        unknown.write_bytes(b"unknown bytes never enrolled")
        self.assertIn("examined=0", self.expiry(self.boundary - timedelta(microseconds=1), apply=True, policy_revision=1))
        self.assertEqual(self.target.read_bytes(), self.content)
        self.assertIn("eligible", self.expiry())
        self.assertFalse(TrashExpiry.objects.exists())
        self.assertEqual(self.target.read_bytes(), self.content)
        self.assertIn("purged", self.expiry(apply=True, policy_revision=1))
        self.assertFalse(self.target.exists())
        self.assertEqual(TrashExpiry.objects.get().phase, "purged")
        self.assertIn("examined=0", self.expiry(apply=True, policy_revision=1))
        self.assertEqual(unknown.read_bytes(), b"unknown bytes never enrolled")

    def test_current_policy_changes_existing_eligibility_and_stale_mutations_close(self):
        self.completed_trash()
        self.assertEqual(self.save_policy(revision="1", days="31").status_code, 302)
        self.assertEqual(self.save_policy(revision="1", days="1").status_code, 409)
        with self.assertRaises(CommandError):
            self.expiry(apply=True, policy_revision=1)
        self.assertIn("examined=0", self.expiry(apply=True, policy_revision=2))
        self.assertEqual(self.save_policy(revision="2", days="29").status_code, 302)
        self.assertIn("purged", self.expiry(apply=True, policy_revision=3))

    def test_policy_validation_and_trash_forgery_and_no_duplicate_action(self):
        self.enable_trash()
        for changes in ({"days": "0"}, {"days": "3651"}, {"days": "-1"}, {"days": "1.5"},
                        {"target_id": "films"}, {"path": str(self.dest)}, {"label": "trash"}):
            self.assertEqual(self.save_policy(revision="1", **changes).status_code, 400)
        for changes in ({"target_id": "films"}, {"revision": "0"}, {"policy_revision": "0"},
                        {"label": "trash"}, {"path": str(self.dest)}):
            self.assertIn(self.trash_action(**changes).status_code, {400, 409})
            self.assertEqual(self.source.read_bytes(), self.content)
        self.assertEqual(self.trash_action().status_code, 302)
        self.assertEqual(self.trash_action().status_code, 409)
        self.assertEqual(self.action().status_code, 409)

    def test_trash_roles_csrf_tokens_and_portal(self):
        self.enable_trash()
        self.assertEqual(self.browser.get(self.trash_url).status_code, 405)
        self.assertEqual(self.browser.post(self.trash_url, {}).status_code, 403)
        for user in (self.archivist,):
            self.browser.force_login(user)
            self.assertEqual(self.trash_action().status_code, 403)
            self.assertEqual(self.save_policy(revision="1").status_code, 403)
        self.browser.force_login(self.admin)
        type(self.archivist).objects.filter(pk=self.archivist.pk).update(is_staff=True)
        self.browser.force_login(self.archivist)
        self.assertEqual(self.trash_action().status_code, 403)
        self.browser.force_login(self.admin)
        self.assertEqual(self.browser.post(self.trash_url, {}, HTTP_AUTHORIZATION="Bearer synthetic").status_code, 403)
        with override_settings(ROOT_URLCONF="wormhole.urls_portal"):
            self.assertEqual(self.trash_action().status_code, 404)
            self.assertEqual(self.save_policy(revision="1").status_code, 404)
        self.assertEqual(self.source.read_bytes(), self.content)

    def test_changed_root_never_rebinds_stored_trash(self):
        self.completed_trash()
        changed = self.trash_root.with_name("new-trash")
        changed.mkdir()
        with override_settings(REVIEWER_TRASH_PIN={"path": str(changed), "chain": inherited.pin(changed)}):
            self.assertEqual(self.save_policy(revision="1").status_code, 409)
            with self.assertRaises(CommandError):
                self.expiry(apply=True, policy_revision=1)
        self.assertEqual(self.target.read_bytes(), self.content)
        self.assertEqual(list(changed.iterdir()), [])
        self.assertEqual(TrashPolicy.objects.get().target_pin, self.trash_pin)

    def test_expiry_replaced_same_bytes_or_symlink_not_deleted(self):
        self.completed_trash()
        original = self.target.with_suffix(".held")
        self.target.rename(original)
        self.target.write_bytes(self.content)
        with self.assertRaises(CommandError):
            self.expiry(apply=True, policy_revision=1)
        self.assertEqual(self.target.read_bytes(), self.content)
        self.assertFalse(TrashExpiry.objects.exists())
        self.target.unlink()
        self.target.symlink_to(original)
        with self.assertRaises(CommandError):
            self.expiry(apply=True, policy_revision=1)
        self.assertTrue(self.target.is_symlink())
        self.assertEqual(original.read_bytes(), self.content)

    def test_expiry_namespace_substitution_after_sync_never_marks_purged(self):
        from core.management.commands import expire_trash
        self.completed_trash()
        held = self.trash_root.with_name("trash-held")
        def replace(point):
            if point == "synced":
                self.trash_root.rename(held)
                self.trash_root.mkdir()
                (self.trash_root / self.item.stored_name).write_bytes(b"unknown replacement")
        with patch.object(expire_trash, "checkpoint", side_effect=replace):
            with self.assertRaises(CommandError):
                self.expiry(apply=True, policy_revision=1)
        self.assertEqual(TrashExpiry.objects.get().phase, "unlink_uncertain")
        self.assertEqual(self.target.read_bytes(), b"unknown replacement")

    def test_expiry_argument_bounds_and_control_revocation(self):
        self.completed_trash()
        for options in ({"apply": True}, {"limit": 0}, {"limit": 101},
                        {"apply": True, "dry_run": True, "policy_revision": 1}):
            with self.assertRaises(CommandError):
                self.expiry(**options)
        self.assertEqual(self.save_policy(revision="1", enabled="0").status_code, 302)
        with self.assertRaises(CommandError):
            self.expiry(apply=True, policy_revision=2)
        self.assertEqual(self.target.read_bytes(), self.content)
        self.assertFalse(TrashExpiry.objects.exists())

    def another_trash(self):
        begun = storage.begin(self.archivist, None, {"bucket_id": self.intake.pk,
                              "name": "younger.bin", "size": len(self.content)})
        storage.append(self.archivist, begun["id"], 0, self.content, hashlib.sha256(self.content).hexdigest())
        storage.finish(self.archivist, begun["id"])
        self.assertEqual(self.post(f"/admin/reviewer/items/{begun['id']}/trash/", {
            "target_id": "trash", "revision": "0", "policy_revision": "1"}).status_code, 302)
        return ReviewDisposition.objects.get(item__upload_id=begun["id"])

    def test_expiry_preserves_younger_then_enforces_run_bound(self):
        self.completed_trash()
        younger = self.another_trash()
        younger_path = self.trash_root / younger.target_name
        self.assertGreater(younger.finished, self.journal.finished)
        self.assertIn("examined=1", self.expiry(apply=True, policy_revision=1, limit=1))
        self.assertEqual(younger_path.read_bytes(), self.content)
        self.assertFalse(TrashExpiry.objects.filter(disposition=younger).exists())
        self.assertIn("examined=1", self.expiry(younger.finished + timedelta(days=30), apply=True, policy_revision=1))
        self.assertFalse(younger_path.exists())

    def test_expiry_unlink_ack_loss_preserves_uncertain_journal_and_unknown_replacement(self):
        self.completed_trash()
        unlink = os.unlink
        def ambiguous(name, **kwargs):
            unlink(name, **kwargs)
            if name == self.item.stored_name:
                raise OSError("unlink took effect; acknowledgement lost")
        with patch("core.management.commands.expire_trash.os.unlink", side_effect=ambiguous):
            with self.assertRaises(CommandError):
                self.expiry(apply=True, policy_revision=1)
        self.assertEqual(TrashExpiry.objects.get().phase, "unlink_uncertain")
        self.target.write_bytes(b"unknown after ambiguous deletion")
        self.assertIn("examined=0", self.expiry(apply=True, policy_revision=1))
        self.assertEqual(self.target.read_bytes(), b"unknown after ambiguous deletion")

    def test_expiry_bound_with_multiple_eligible_entries(self):
        self.completed_trash()
        younger = self.another_trash()
        now = younger.finished + timedelta(days=31)
        self.assertIn("examined=1", self.expiry(now, apply=True, policy_revision=1, limit=1))
        self.assertEqual(TrashExpiry.objects.count(), 1)
        self.assertFalse(self.target.exists())
        self.assertEqual((self.trash_root / younger.target_name).read_bytes(), self.content)
        self.assertIn("examined=1", self.expiry(now, apply=True, policy_revision=1, limit=1))
        self.assertEqual(TrashExpiry.objects.count(), 2)

    def test_expiry_sync_failure_never_marks_purged(self):
        self.completed_trash()
        with patch("core.management.commands.expire_trash.os.fsync", side_effect=OSError("directory sync failed")):
            with self.assertRaises(CommandError):
                self.expiry(apply=True, policy_revision=1)
        self.assertEqual(TrashExpiry.objects.get().phase, "unlink_uncertain")
        self.assertFalse(self.target.exists())

    def test_trash_commit_ack_loss_preserves_intake_and_exact_target_no_retention(self):
        self.enable_trash()
        original = connection.commit
        count = 0
        def ambiguous():
            nonlocal count
            count += 1
            original()
            if count == 2:
                raise OperationalError("Trash COMMIT succeeded; acknowledgement lost")
        with patch.object(connection, "commit", side_effect=ambiguous):
            self.assertEqual(self.trash_action().status_code, 409)
        self.assertEqual(self.source.read_bytes(), self.content)
        self.assertEqual((self.trash_root / self.item.stored_name).read_bytes(), self.content)
        journal = ReviewDisposition.objects.get(item=self.item)
        self.assertEqual(journal.phase, "committed")
        self.assertIsNone(journal.finished)
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, "trash_pending_cleanup")
        self.assertEqual(self.trash_action().status_code, 409)
        self.assertContains(self.browser.get("/admin/reviewer/"), "intake cleanup unconfirmed")

    def test_expiry_shared_writer_fence_and_duplicate_cannot_unlink_twice(self):
        from core.management.commands import expire_trash
        self.completed_trash()
        reserved, attempting = Event(), Event()
        def pause(point):
            if point == "intent":
                reserved.set()
                self.assertTrue(attempting.wait(3))
        def duplicate():
            self.assertTrue(reserved.wait(3))
            attempting.set()
            try:
                call_command("expire_trash", apply=True, policy_revision=1, stdout=StringIO())
                return "completed or skipped"
            except CommandError:
                return "closed"
            finally:
                connections.close_all()
        with patch("django.utils.timezone.now", return_value=self.boundary), ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(duplicate)
            with patch.object(expire_trash, "checkpoint", side_effect=pause):
                output = StringIO()
                call_command("expire_trash", apply=True, policy_revision=1, stdout=output)
                self.assertIn("purged", output.getvalue())
            self.assertIn(future.result(timeout=5), {"closed", "completed or skipped"})
        self.assertEqual(TrashExpiry.objects.count(), 1)
        self.assertEqual(TrashExpiry.objects.get().phase, "purged")
        self.assertFalse(self.target.exists())

    def test_expiry_revalidates_policy_at_mutation(self):
        from core.management.commands import expire_trash
        self.completed_trash()
        def revoke(point):
            if point == "before_unlink":
                TrashPolicy.objects.filter(pk=1).update(enabled=False, revision=2)
        with patch.object(expire_trash, "checkpoint", side_effect=revoke):
            with self.assertRaises(CommandError):
                self.expiry(apply=True, policy_revision=1)
        self.assertEqual(self.target.read_bytes(), self.content)
        self.assertEqual(TrashExpiry.objects.get().phase, "unlink_uncertain")

    def test_trash_overlap_and_missing_pin_close_without_movement(self):
        self.enable_trash()
        for root in (self.dest, self.source_root, settings.STATE_DIR, settings.ARCHIVE_ROOT,
                     settings.BASE_DIR, settings.ARCHIVE_ROOT / ".wormhole-users"):
            with override_settings(REVIEWER_TRASH_PIN={"path": str(root), "chain": self.trash_pin["chain"]}):
                self.assertIn(self.trash_action().status_code, {409, 503})
            self.assertEqual(self.source.read_bytes(), self.content)
        with override_settings(REVIEWER_TRASH_PIN={}):
            self.assertIn(self.trash_action().status_code, {409, 503})
        self.assertFalse(ReviewDisposition.objects.exists())

    def test_untracked_reserved_private_namespace_cannot_be_trash(self):
        from core.trash import qualified_pin
        root = settings.ARCHIVE_ROOT / (".wormhole-vault-" + "f" * 32)
        root.mkdir()
        (root / "unknown.bin").write_bytes(b"untracked private bytes")
        with override_settings(REVIEWER_TRASH_PIN={"path": str(root), "chain": inherited.pin(root)}):
            with self.assertRaises(storage.Rejected):
                qualified_pin()
        self.assertEqual((root / "unknown.bin").read_bytes(), b"untracked private bytes")

    def test_trash_physical_cross_device_refused_without_fallback(self):
        from core import disposition
        self.enable_trash()
        inode = self.trash_root.stat().st_ino
        self.trash_pin["chain"][-1][0] = 987654321
        TrashPolicy.objects.filter(pk=1).update(target_pin=self.trash_pin)
        original = disposition.os.fstat
        def other_device(fd):
            info = original(fd)
            if info.st_ino == inode:
                return SimpleNamespace(st_dev=987654321, st_ino=inode, st_mode=info.st_mode)
            return info
        with patch.object(disposition.os, "fstat", side_effect=other_device):
            self.assertEqual(self.trash_action().status_code, 503)
        self.assertEqual(self.source.read_bytes(), self.content)
        self.assertEqual(list(self.trash_root.iterdir()), [])
        self.assertFalse(ReviewDisposition.objects.exists())

    def test_trash_receipt_mismatch_and_unknown_target_preserved(self):
        self.enable_trash()
        target = self.trash_root / self.item.stored_name
        target.write_bytes(b"unknown bytes")
        self.assertEqual(self.trash_action().status_code, 409)
        self.assertEqual(target.read_bytes(), b"unknown bytes")
        target.unlink()
        Upload.objects.filter(pk=self.item.upload_id).update(sha256="a" * 64)
        self.assertEqual(self.trash_action().status_code, 409)
        self.assertEqual(self.source.read_bytes(), self.content)

    def trash_fault(self, point):
        from core import disposition
        self.enable_trash()
        def fail(current):
            if current == point:
                raise OSError("injected Trash " + point)
        with patch.object(disposition, "checkpoint", side_effect=fail):
            self.assertEqual(self.trash_action().status_code, 409)
        journal = ReviewDisposition.objects.get(item=self.item)
        self.assertIsNone(journal.finished)
        self.item.refresh_from_db()
        self.assertNotEqual(self.item.status, "trashed")
        if point != "removed":
            self.assertEqual(self.source.read_bytes(), self.content)
        if point in {"published", "committed", "before_unlink", "removed"}:
            self.assertEqual((self.trash_root / self.item.stored_name).read_bytes(), self.content)
        self.assertEqual(self.trash_action().status_code, 409)
        self.assertFalse(TrashExpiry.objects.exists())

    def expiry_fault(self, point):
        from core.management.commands import expire_trash
        self.completed_trash()
        def fail(current):
            if current == point:
                raise OSError("injected expiry " + point)
        with patch.object(expire_trash, "checkpoint", side_effect=fail):
            with self.assertRaises(CommandError):
                self.expiry(apply=True, policy_revision=1)
        self.assertEqual(TrashExpiry.objects.get().phase, "unlink_uncertain")
        if point in {"intent", "before_unlink"}:
            self.assertEqual(self.target.read_bytes(), self.content)
        else:
            self.assertFalse(self.target.exists())
        self.assertIn("examined=0", self.expiry(apply=True, policy_revision=1))

    def expiry_commit_fault(self, number, ack_loss):
        self.completed_trash()
        original = connection.commit
        count = 0
        def fail():
            nonlocal count
            count += 1
            if count == number and not ack_loss:
                raise OperationalError("expiry commit failed")
            original()
            if count == number and ack_loss:
                raise OperationalError("expiry committed; acknowledgement lost")
        with patch.object(connection, "commit", side_effect=fail):
            with self.assertRaises(CommandError):
                self.expiry(apply=True, policy_revision=1)
        if number == 1:
            self.assertEqual(self.target.read_bytes(), self.content)
            self.assertEqual(TrashExpiry.objects.exists(), ack_loss)
        else:
            self.assertFalse(self.target.exists())
            self.assertEqual(TrashExpiry.objects.get().phase, "unlink_uncertain")


def fault_test(method, point):
    def test(self):
        getattr(self, method)(point)
    return test


for point in ("reserved", "staged", "published", "committed", "before_unlink", "removed"):
    setattr(TrashTests, "test_trash_fault_" + point, fault_test("trash_fault", point))
for point in ("intent", "before_unlink", "unlinked", "synced", "acknowledged"):
    setattr(TrashTests, "test_expiry_fault_" + point, fault_test("expiry_fault", point))


def commit_fault_test(number, ack_loss):
    def test(self):
        self.expiry_commit_fault(number, ack_loss)
    return test


for number in (1, 2):
    for ack_loss in (False, True):
        setattr(TrashTests, f"test_expiry_commit_{number}_ack_loss_{ack_loss}", commit_fault_test(number, ack_loss))

TrashTests.test_expiry_terminal_commit_failure = commit_fault_test(3, False)
