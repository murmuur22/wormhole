import hashlib

from django.conf import settings
from django.test import TestCase, override_settings

from core.models import Bucket, Grant, Upload, Vault
from tests.test_archive import ArchiveFixture


class ReviewerTests(ArchiveFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.intake = Bucket.objects.create(name="Movies", folder="incoming/movies")
        self.other = Bucket.objects.create(name="Existing archive", folder="existing")
        for bucket in (self.intake, self.other):
            Grant.objects.create(user=self.archivist, bucket=bucket)
        config = override_settings(REVIEWER_INTAKE_BUCKET_ID=self.intake.pk)
        config.enable()
        self.addCleanup(config.disable)
        self.client.force_login(self.archivist)

    def begin(self, bucket, name="synthetic-feature.txt"):
        data = b"Synthetic reviewer fixture. Not media.\n"
        response = self.post("/api/uploads", {
            "bucket_id": bucket.pk, "name": name, "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        })
        self.assertEqual(response.status_code, 201)
        uid = response.json()["id"]
        response = self.client.put(
            f"/api/uploads/{uid}/chunk?offset=0", data,
            content_type="application/octet-stream",
            HTTP_X_CHUNK_SHA256=hashlib.sha256(data).hexdigest(),
        )
        self.assertEqual(response.status_code, 200)
        return uid

    def finish(self, uid):
        response = self.post(f"/api/uploads/{uid}/finish", {})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def workspace(self, query=""):
        with override_settings(ROOT_URLCONF="wormhole.urls_admin"):
            return self.client.get("/admin/reviewer/" + query)

    def test_completed_selected_intake_only_and_receipt_preserved(self):
        # Pre-existing completed rows, even in the selected bucket, are not adopted.
        Upload.objects.create(user=self.archivist, bucket=self.intake,
                              original_name="old.txt", size=0, state="complete")
        personal = Vault.objects.create(user=self.archivist)
        Upload.objects.create(user=self.archivist, vault=personal,
                              original_name="private.txt", size=0, state="complete")
        unrelated = self.begin(self.other, "unrelated.txt")
        self.finish(unrelated)
        pending = self.begin(self.intake, "unfinished.txt")
        uid = self.begin(self.intake)
        receipt = self.finish(uid)
        self.assertEqual(self.finish(uid), receipt)
        self.client.force_login(self.admin)
        response = self.workspace()
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "reviewer.html")
        self.assertEqual([str(item.upload_id) for item in response.context["queue"]], [uid])
        self.assertContains(response, "synthetic-feature.txt")
        self.assertContains(response, "archivist")
        self.assertContains(response, "Awaiting review")
        self.assertContains(response, "Not available in this candidate")
        for name in ("private.txt", "old.txt", "unrelated.txt", "unfinished.txt"):
            self.assertNotContains(response, name)
        upload = Upload.objects.get(pk=uid)
        self.assertEqual(upload.review_item.sha256, receipt["sha256"])
        self.assertEqual(upload.review_item.stored_name, upload.stored_name)
        self.assertEqual(upload.review_item.received, upload.completed)
        self.assertEqual(Upload.objects.get(pk=pending).state, "pending")
        stored = settings.ARCHIVE_ROOT / self.intake.folder / upload.stored_name
        self.assertEqual(hashlib.sha256(stored.read_bytes()).hexdigest(), receipt["sha256"])

    def test_disabled_or_different_intake_does_not_enroll(self):
        uid = self.begin(self.intake)
        with override_settings(REVIEWER_INTAKE_BUCKET_ID=None):
            self.finish(uid)
        self.client.force_login(self.admin)
        response = self.workspace()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["queue"]), [])

    def test_receipt_time_is_really_utc_not_mislabeled_local_time(self):
        from django.utils import timezone

        uid = self.begin(self.intake)
        self.finish(uid)
        received = Upload.objects.get(pk=uid).completed
        self.client.force_login(self.admin)
        with timezone.override("Pacific/Honolulu"):
            self.assertContains(self.workspace(), received.strftime("%Y-%m-%d %H:%M:%S") + " UTC")

    def test_admin_link_and_portal_isolation(self):
        self.client.force_login(self.admin)
        with override_settings(ROOT_URLCONF="wormhole.urls_admin"):
            self.assertContains(self.client.get("/admin/"), 'href="/admin/reviewer/"')
        with override_settings(ROOT_URLCONF="wormhole.urls_portal"):
            self.assertEqual(self.client.get("/admin/reviewer/").status_code, 404)

    def test_guard_login_next_and_no_token_authority(self):
        self.client.logout()
        response = self.workspace("?item=00000000-0000-0000-0000-000000000000")
        self.assertEqual(response.status_code, 302)
        self.assertIn("next=/admin/reviewer/", response.url)
        self.client.force_login(self.archivist)
        self.assertEqual(self.workspace().status_code, 403)
        self.archivist.is_staff = True
        self.archivist.save()
        self.assertEqual(self.workspace().status_code, 403)
        self.client.logout()
        with override_settings(ROOT_URLCONF="wormhole.urls_admin"):
            self.assertEqual(self.client.get("/admin/reviewer/", HTTP_AUTHORIZATION="Bearer synthetic").status_code, 403)
        self.admin.is_active = False
        self.admin.save()
        self.client.force_login(self.admin)
        self.assertEqual(self.workspace().status_code, 302)

    def test_safe_next_preserved_and_external_next_refused(self):
        self.client.logout()
        with override_settings(ROOT_URLCONF="wormhole.urls_admin"):
            response = self.client.post("/login/?next=/admin/reviewer/", {
                "username": "operator", "password": "synthetic-password",
            })
            self.assertEqual(response.url, "/admin/reviewer/")
            self.client.logout()
            response = self.client.post("/login/?next=https://evil.invalid/", {
                "username": "operator", "password": "synthetic-password",
            })
            self.assertEqual(response.url, "/admin/")

    def test_workspace_is_read_only_csrf_and_forged_selection(self):
        from django.test import Client

        self.client.force_login(self.admin)
        self.assertEqual(self.workspace("?item=not-a-uuid").status_code, 404)
        self.assertEqual(self.workspace("?item=00000000-0000-0000-0000-000000000000").status_code, 404)
        with override_settings(ROOT_URLCONF="wormhole.urls_admin"):
            self.assertEqual(self.client.post("/admin/reviewer/", {"action": "trash"}).status_code, 405)
            csrf = Client(enforce_csrf_checks=True)
            csrf.force_login(self.admin)
            self.assertEqual(csrf.post("/admin/reviewer/", {"action": "publish"}).status_code, 403)
        self.assertEqual(self.workspace().headers["Cache-Control"], "no-store")
