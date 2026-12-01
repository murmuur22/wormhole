"""Real-commit, synthetic-byte qualification of the bounded reviewer move."""
import hashlib
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

from unittest.mock import patch
from urllib.parse import urlencode

from django.conf import settings
from django.db import connection, connections, OperationalError
from django.test import Client, TransactionTestCase, override_settings

from core import storage
from core.models import Bucket, DestinationPreset, Grant, ReviewDisposition, ReviewItem, Upload
from tests.test_archive import ArchiveFixture


def pin(path):
    """Synthetic operator enrollment, never run by an HTTP route."""
    return [[p.stat().st_dev, p.stat().st_ino] for p in [*reversed(path.parents), path]]


@override_settings(ROOT_URLCONF="wormhole.urls_admin")
class DispositionTests(ArchiveFixture, TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.intake = Bucket.objects.create(name="Movies", folder="incoming/movies")
        Grant.objects.create(user=self.archivist, bucket=self.intake)
        self.dest = settings.ARCHIVE_ROOT.parent / "curated"
        self.dest.mkdir()
        self.content = b"Synthetic reviewer bytes only.\x00\xff\n"
        self.config = override_settings(REVIEWER_INTAKE_BUCKET_ID=self.intake.pk,
                                        REVIEWER_DESTINATIONS={"films": str(self.dest)})
        self.config.enable()
        self.addCleanup(self.config.disable)
        begun = storage.begin(self.archivist, None, {"bucket_id": self.intake.pk,
                              "name": "synthetic.bin", "size": len(self.content)})
        storage.append(self.archivist, begun["id"], 0, self.content, hashlib.sha256(self.content).hexdigest())
        storage.finish(self.archivist, begun["id"])
        self.item = ReviewItem.objects.get(upload_id=begun["id"])
        self.source_root = settings.ARCHIVE_ROOT / self.intake.folder
        self.source = self.source_root / self.item.stored_name
        DestinationPreset.objects.create(id="films", label="Films", enabled=True)
        ReviewItem.objects.filter(pk=self.item.pk).update(destination_id="films", destination_revision=1)
        self.item.refresh_from_db()
        self.enrollment = {"intake": {"path": str(self.source_root), "chain": pin(self.source_root)},
                           "destinations": {"films": {"path": str(self.dest), "chain": pin(self.dest)}}}
        safety = override_settings(REVIEWER_STORAGE_PINS=self.enrollment,
                                   REVIEWER_EXCLUSIVE_WRITER=True)
        safety.enable()
        self.addCleanup(safety.disable)
        self.browser = Client(enforce_csrf_checks=True)
        self.browser.force_login(self.admin)
        self.browser.get("/admin/reviewer/")
        self.url = f"/admin/reviewer/items/{self.item.upload_id}/approve/"

    def action(self, **changes):
        data = {"destination_id": "films", "revision": "1", "preset_revision": "1"}
        data.update(changes)
        return self.browser.post(self.url, urlencode(data), content_type="application/x-www-form-urlencoded",
                                 HTTP_X_CSRFTOKEN=self.browser.cookies[settings.CSRF_COOKIE_NAME].value)

    def assert_bytes_held(self):
        self.assertEqual(self.source.read_bytes(), self.content)
        self.item.refresh_from_db()
        self.assertNotEqual(self.item.status, "approved")

    def test_approve_moves_exact_bytes_preserves_receipt_and_rejects_repeat(self):
        snapshot = Upload.objects.values().get(pk=self.item.upload_id)
        self.assertEqual(self.action().status_code, 302)
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, "approved")
        self.assertFalse(self.source.exists())
        self.assertEqual((self.dest / self.item.stored_name).read_bytes(), self.content)
        self.assertEqual(Upload.objects.values().get(pk=self.item.upload_id), snapshot)
        self.assertEqual(self.item.stored_name, snapshot["stored_name"])
        self.assertEqual(self.action().status_code, 409)

    def test_requires_explicit_enabled_current_selection_and_revision(self):
        for changes in ({"destination_id": "../films"}, {"destination_id": "other"},
                        {"revision": "0"}, {"preset_revision": "0"}, {"root": str(self.dest)}):
            self.assertIn(self.action(**changes).status_code, {400, 409})
            self.assert_bytes_held()
        DestinationPreset.objects.filter(pk="films").update(enabled=False)
        self.assertEqual(self.action().status_code, 409)
        self.assert_bytes_held()

    def test_safety_gates_fail_closed(self):
        for config in ({"REVIEWER_STORAGE_PINS": {}}, {"REVIEWER_EXCLUSIVE_WRITER": False},
                       {"REVIEWER_INTAKE_BUCKET_ID": None},
                       {"REVIEWER_DESTINATIONS": {"films": str(self.source_root)}}):
            with override_settings(**config):
                self.assertIn(self.action().status_code, {409, 503})
                self.assert_bytes_held()
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_download_is_authorized_attachment_only_and_exact(self):
        url = f"/admin/reviewer/items/{self.item.upload_id}/download/"
        response = self.browser.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Disposition"].startswith("attachment;"))
        self.assertEqual(response["Content-Type"], "application/octet-stream")
        self.assertEqual(b"".join(response.streaming_content), self.content)
        self.browser.force_login(self.archivist)
        self.assertEqual(self.browser.get(url).status_code, 403)

    def test_roles_csrf_method_token_and_portal_guards(self):
        self.assertEqual(self.browser.get(self.url).status_code, 405)
        self.assertEqual(self.browser.post(self.url, {}).status_code, 403)
        self.assertEqual(self.browser.get(f"/admin/reviewer/items/{self.item.upload_id}/download/",
                                         HTTP_AUTHORIZATION="Bearer synthetic").status_code, 403)
        self.browser.force_login(self.archivist)
        self.assertEqual(self.action().status_code, 403)
        self.browser.force_login(self.admin)
        with override_settings(ROOT_URLCONF="wormhole.urls_portal"):
            self.assertEqual(self.action().status_code, 404)
        self.assert_bytes_held()

    def test_source_replacement_hash_symlink_and_existing_destination(self):
        self.source.write_bytes(b"X" * len(self.content))
        self.assertEqual(self.action().status_code, 409)
        self.source.write_bytes(self.content)
        original = self.source.with_suffix(".held")
        self.source.rename(original)
        self.source.symlink_to(original)
        self.assertIn(self.action().status_code, {409, 503})
        self.source.unlink()
        original.rename(self.source)
        target = self.dest / self.item.stored_name
        target.write_bytes(b"Unknown existing bytes")
        self.assertEqual(self.action().status_code, 409)
        self.assertEqual(target.read_bytes(), b"Unknown existing bytes")
        self.assert_bytes_held()

    def test_replaced_directory_namespace_rejected(self):
        held = self.dest.with_name("held-curated")
        self.dest.rename(held)
        self.dest.mkdir()
        self.assertEqual(self.action().status_code, 503)
        self.assert_bytes_held()
        self.assertEqual(list(self.dest.iterdir()), [])

    def fault_boundary(self, boundary):
        from core import disposition
        def fail(point):
            if point == boundary:
                raise OSError("injected " + point)
        with patch.object(disposition, "checkpoint", side_effect=fail):
            self.assertEqual(self.action().status_code, 409)
        self.assert_bytes_held()
        target = self.dest / self.item.stored_name
        if boundary in {"published", "committed"}:
            self.assertEqual(target.read_bytes(), self.content)
        self.assertEqual(self.action().status_code, 409)

    def test_fault_reserved(self):
        self.fault_boundary("reserved")

    def test_fault_staged(self):
        self.fault_boundary("staged")

    def test_fault_published(self):
        self.fault_boundary("published")

    def test_fault_committed(self):
        self.fault_boundary("committed")

    def test_actual_commit_failure_keeps_both_copies(self):
        original = connection.commit
        count = 0
        def fail_commit():
            nonlocal count
            count += 1
            if count == 2:
                raise OperationalError("injected disposition commit failure")
            return original()
        with patch.object(connection, "commit", side_effect=fail_commit):
            self.assertEqual(self.action().status_code, 409)
        self.assert_bytes_held()
        self.assertEqual((self.dest / self.item.stored_name).read_bytes(), self.content)
        self.assertEqual(self.action().status_code, 409)

    def test_commit_succeeds_then_loses_acknowledgement(self):
        original = connection.commit
        count = 0
        def ambiguous():
            nonlocal count
            count += 1
            original()
            if count == 2:
                raise OSError("injected after actual successful COMMIT")
        with patch.object(connection, "commit", side_effect=ambiguous):
            self.assertEqual(self.action().status_code, 409)
        self.assert_bytes_held()
        journal = ReviewDisposition.objects.get(item=self.item)
        self.assertEqual(journal.phase, "committed")
        self.assertEqual((self.dest / self.item.stored_name).read_bytes(), self.content)
        self.assertEqual(self.item.status, "approved_pending_cleanup")
        self.assertEqual(self.action().status_code, 409)
        print("Actual commit/ack loss: source and target SHA256", hashlib.sha256(self.source.read_bytes()).hexdigest(),
              hashlib.sha256((self.dest / self.item.stored_name).read_bytes()).hexdigest(), "journal", journal.phase)

    def test_initial_commit_failure_never_stages(self):
        with patch.object(connection, "commit", side_effect=OperationalError("injected intent commit failure")):
            self.assertEqual(self.action().status_code, 409)
        self.assert_bytes_held()
        self.assertEqual(list(self.dest.iterdir()), [])
        self.assertFalse(ReviewDisposition.objects.filter(item=self.item).exists())

    def test_intent_committed_then_acknowledgement_lost_never_retries(self):
        original = connection.commit
        def ambiguous():
            original()
            raise OperationalError("intent committed before acknowledgement loss")
        with patch.object(connection, "commit", side_effect=ambiguous):
            self.assertEqual(self.action().status_code, 409)
        self.assert_bytes_held()
        self.assertEqual(self.item.status, "moving")
        self.assertEqual(ReviewDisposition.objects.get(item=self.item).phase, "reserved")
        self.assertEqual(list(self.dest.iterdir()), [])
        self.assertEqual(self.action().status_code, 409)

    def test_actor_revocation_before_publication_stops(self):
        from core import disposition
        def revoke(point):
            if point == "staged":
                type(self.admin).objects.filter(pk=self.admin.pk).update(is_superuser=False)
        with patch.object(disposition, "checkpoint", side_effect=revoke):
            self.assertEqual(self.action().status_code, 403)
        self.assert_bytes_held()
        self.assertFalse((self.dest / self.item.stored_name).exists())

    def test_actor_revocation_at_cleanup_boundary_keeps_both_copies(self):
        from core import disposition
        def revoke(point):
            if point == "before_unlink":
                type(self.admin).objects.filter(pk=self.admin.pk).update(is_superuser=False)
        with patch.object(disposition, "checkpoint", side_effect=revoke):
            self.assertEqual(self.action().status_code, 403)
        self.assert_bytes_held()
        self.assertEqual((self.dest / self.item.stored_name).read_bytes(), self.content)

    def test_preset_revision_change_during_copy_stops(self):
        from core import disposition
        def revise(point):
            if point == "staged":
                DestinationPreset.objects.filter(pk="films").update(revision=2)
        with patch.object(disposition, "checkpoint", side_effect=revise):
            self.assertEqual(self.action().status_code, 409)
        self.assert_bytes_held()
        self.assertFalse((self.dest / self.item.stored_name).exists())

    def test_final_commit_failure_is_not_reported_complete_or_retried(self):
        original = connection.commit
        count = 0
        def fail():
            nonlocal count
            count += 1
            if count == 3:
                raise OperationalError("injected final commit failure")
            original()
        with patch.object(connection, "commit", side_effect=fail):
            self.assertEqual(self.action().status_code, 409)
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, "approved_pending_cleanup")
        self.assertFalse(self.source.exists())
        self.assertEqual((self.dest / self.item.stored_name).read_bytes(), self.content)
        self.assertEqual(ReviewDisposition.objects.get(item=self.item).phase, "committed")
        self.assertEqual(self.action().status_code, 409)
        self.assertContains(self.browser.get("/admin/reviewer/"), "intake cleanup unconfirmed")

    def test_preunlink_failure_keeps_both_copies(self):
        self.fault_boundary("before_unlink")
        self.assertEqual((self.dest / self.item.stored_name).read_bytes(), self.content)

    def test_interruption_after_unlink_never_falsely_completes(self):
        from core import disposition
        def fail(point):
            if point == "removed":
                raise OSError("injected interruption after removal")
        with patch.object(disposition, "checkpoint", side_effect=fail):
            self.assertEqual(self.action().status_code, 409)
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, "approved_pending_cleanup")
        self.assertFalse(self.source.exists())
        self.assertEqual((self.dest / self.item.stored_name).read_bytes(), self.content)
        self.assertEqual(self.action().status_code, 409)

    def test_stage_replacement_is_never_published(self):
        from core import disposition
        def replace(point):
            if point == "staged":
                temp = next(self.dest.glob(".review-*"))
                temp.unlink()
                temp.write_bytes(b"externally replaced")
        with patch.object(disposition, "checkpoint", side_effect=replace):
            self.assertEqual(self.action().status_code, 409)
        self.assert_bytes_held()
        self.assertFalse((self.dest / self.item.stored_name).exists())
        self.assertEqual(next(self.dest.glob(".review-*")).read_bytes(), b"externally replaced")

    def test_source_change_during_copy_stops_publication(self):
        from core import disposition
        def replace(point):
            if point == "staged":
                self.source.write_bytes(b"X" * len(self.content))
        with patch.object(disposition, "checkpoint", side_effect=replace):
            self.assertEqual(self.action().status_code, 409)
        self.assertEqual(self.source.read_bytes(), b"X" * len(self.content))
        self.assertFalse((self.dest / self.item.stored_name).exists())

    def test_namespace_replacement_at_unlink_boundary_preserves_intake(self):
        from core import disposition
        held = self.dest.with_name("curated-before-replacement")
        def replace(point):
            if point == "before_unlink":
                self.dest.rename(held)
                self.dest.mkdir()
        with patch.object(disposition, "checkpoint", side_effect=replace):
            self.assertEqual(self.action().status_code, 503)
        self.assert_bytes_held()
        self.assertEqual((held / self.item.stored_name).read_bytes(), self.content)
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_external_target_replacement_before_unlink_preserves_source(self):
        from core import disposition
        def replace(point):
            if point == "before_unlink":
                target = self.dest / self.item.stored_name
                target.unlink()
                target.write_bytes(b"external replacement")
        with patch.object(disposition, "checkpoint", side_effect=replace):
            self.assertEqual(self.action().status_code, 409)
        self.assert_bytes_held()
        self.assertEqual((self.dest / self.item.stored_name).read_bytes(), b"external replacement")

    def test_destination_symlink_and_overlapping_root_rejected(self):
        held = self.dest.with_name("curated-real")
        self.dest.rename(held)
        self.dest.symlink_to(held, target_is_directory=True)
        self.assertEqual(self.action().status_code, 409)
        self.assert_bytes_held()
        with override_settings(REVIEWER_DESTINATIONS={"films": str(settings.ARCHIVE_ROOT)}):
            self.assertEqual(self.action().status_code, 503)
        self.assertEqual(list(held.iterdir()), [])

    def test_physical_cross_device_gate_no_fallback(self):
        from core import disposition
        original = disposition.os.fstat
        destination_inode = self.dest.stat().st_ino
        self.enrollment["destinations"]["films"]["chain"][-1][0] = 987654321
        def other_device(fd):
            info = original(fd)
            if info.st_ino == destination_inode:
                return SimpleNamespace(st_dev=987654321, st_ino=info.st_ino, st_mode=info.st_mode)
            return info
        with patch.object(disposition.os, "fstat", side_effect=other_device):
            self.assertEqual(self.action().status_code, 503)
        self.assert_bytes_held()
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_link_failure_never_removes_source(self):
        with patch("core.disposition.os.link", side_effect=OSError("injected exclusive link failure")):
            self.assertEqual(self.action().status_code, 409)
        self.assert_bytes_held()
        self.assertFalse((self.dest / self.item.stored_name).exists())

    def test_unlink_failure_preserves_both_committed_copies(self):
        original = os.unlink
        def fail(name, *, dir_fd=None):
            if name == self.item.stored_name:
                raise OSError("injected source unlink failure")
            return original(name, dir_fd=dir_fd)
        with patch("core.disposition.os.unlink", side_effect=fail):
            self.assertEqual(self.action().status_code, 409)
        self.assert_bytes_held()
        self.assertEqual((self.dest / self.item.stored_name).read_bytes(), self.content)

    def test_link_takes_effect_then_errors_no_compensation(self):
        original = os.link
        def ambiguous(*args, **kwargs):
            original(*args, **kwargs)
            raise OSError("link succeeded; acknowledgement lost")
        with patch("core.disposition.os.link", side_effect=ambiguous):
            self.assertEqual(self.action().status_code, 409)
        self.assert_bytes_held()
        self.assertEqual((self.dest / self.item.stored_name).read_bytes(), self.content)
        self.assertEqual(self.action().status_code, 409)

    def test_create_takes_effect_then_errors_leaves_stopped_journal(self):
        original = os.open
        def ambiguous(name, *args, **kwargs):
            fd = original(name, *args, **kwargs)
            if isinstance(name, str) and name.startswith(".review-"):
                os.close(fd)
                raise OSError("exclusive create succeeded; acknowledgement lost")
            return fd
        with patch("core.disposition.os.open", side_effect=ambiguous):
            self.assertEqual(self.action().status_code, 409)
        self.assert_bytes_held()
        self.assertEqual(len(list(self.dest.glob(".review-*"))), 1)
        self.assertEqual(self.action().status_code, 409)

    def test_unlink_takes_effect_then_errors_never_blindly_retries(self):
        original = os.unlink
        def ambiguous(name, **kwargs):
            original(name, **kwargs)
            if name == self.item.stored_name:
                raise OSError("source unlink succeeded; acknowledgement lost")
        with patch("core.disposition.os.unlink", side_effect=ambiguous):
            self.assertEqual(self.action().status_code, 409)
        self.assertFalse(self.source.exists())
        self.assertEqual((self.dest / self.item.stored_name).read_bytes(), self.content)
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, "approved_pending_cleanup")
        self.assertEqual(self.action().status_code, 409)

    def test_concurrent_duplicate_has_one_writer_and_one_move(self):
        from core import disposition
        reserved, attempting = Event(), Event()
        def pause(point):
            if point == "reserved":
                reserved.set()
                self.assertTrue(attempting.wait(3))
        def duplicate():
            self.assertTrue(reserved.wait(3))
            attempting.set()
            try:
                disposition.approve(self.admin.pk, self.item.upload_id, "films", 1, 1)
                return 302
            except storage.Rejected as exc:
                return exc.status
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(duplicate)
            with patch.object(disposition, "checkpoint", side_effect=pause):
                self.assertEqual(self.action().status_code, 302)
            self.assertEqual(future.result(timeout=5), 409)
        self.assertEqual(ReviewDisposition.objects.filter(item=self.item).count(), 1)
        self.assertEqual((self.dest / self.item.stored_name).read_bytes(), self.content)
        self.assertFalse(self.source.exists())

    def fsync_failure(self, failed_sync):
        original = os.fsync
        calls = 0
        def fail(fd):
            nonlocal calls
            calls += 1
            if calls == failed_sync:
                raise OSError("injected sync failure")
            return original(fd)
        with patch("core.disposition.os.fsync", side_effect=fail):
            self.assertEqual(self.action().status_code, 409)
        self.item.refresh_from_db()
        self.assertNotEqual(self.item.status, "approved")
        if failed_sync < 6:
            self.assertEqual(self.source.read_bytes(), self.content)
        if failed_sync >= 3:
            self.assertEqual((self.dest / self.item.stored_name).read_bytes(), self.content)
        self.assertEqual(self.action().status_code, 409)


def sync_test(number):
    def test(self):
        self.fsync_failure(number)
    return test


for number in range(1, 7):
    setattr(DispositionTests, f"test_fsync_boundary_{number}", sync_test(number))
