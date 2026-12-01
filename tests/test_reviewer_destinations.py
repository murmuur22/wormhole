"""Destination regressions: session + normal CSRF, no path authority."""
from urllib.parse import urlencode
import hashlib
from django.conf import settings
from django.test import Client, TestCase, override_settings

from core.models import ApiToken, Bucket, Grant, ReviewItem, Upload
from core.destinations import validate_registry
from tests import test_reviewer
from tests.test_archive import ArchiveFixture


@override_settings(ROOT_URLCONF="wormhole.urls_admin", REVIEWER_DESTINATIONS={
    "films": "/operator/private/films", "series": "/operator/private/series",
})
class DestinationTests(ArchiveFixture, TestCase):
    begin = test_reviewer.ReviewerTests.begin
    finish = test_reviewer.ReviewerTests.finish

    def setUp(self):
        super().setUp()
        self.intake = Bucket.objects.create(name="Movies", folder="incoming/movies")
        self.other = Bucket.objects.create(name="Other", folder="other")
        Grant.objects.create(user=self.archivist, bucket=self.intake)
        config = override_settings(REVIEWER_INTAKE_BUCKET_ID=self.intake.pk)
        config.enable()
        self.addCleanup(config.disable)
        self.client.force_login(self.archivist)
        with override_settings(ROOT_URLCONF="wormhole.urls_portal"):
            uid = self.begin(self.intake)
            self.receipt = self.finish(uid)
        self.item = ReviewItem.objects.get(upload_id=uid)
        self.browser = Client(enforce_csrf_checks=True)
        self.assertTrue(self.browser.login(username="operator", password="synthetic-password"))
        self.browser.get("/admin/reviewer/")
        self.raw_token = "synthetic-active-superuser-api-token"
        Grant.objects.create(user=self.admin, bucket=self.intake)
        token = ApiToken.objects.create(user=self.admin, label="Synthetic reviewer denial",
                                        digest=hashlib.sha256(self.raw_token.encode()).hexdigest())
        token.buckets.add(self.intake)

    def post_form(self, url, data, browser=None):
        browser = browser or self.browser
        return browser.post(url, urlencode(data), content_type="application/x-www-form-urlencoded",
                            HTTP_X_CSRFTOKEN=browser.cookies[settings.CSRF_COOKIE_NAME].value)

    def preset(self, **changes):
        data = {"destination_id": "films", "label": "Feature films", "enabled": "1", "revision": "0"}
        data.update(changes)
        return self.post_form("/admin/reviewer/destinations/", data)

    def choose(self, **changes):
        data = {"destination_id": "films", "revision": "0"}
        data.update(changes)
        return self.post_form(f"/admin/reviewer/items/{self.item.upload_id}/destination/", data)

    def test_settings_durable_bounded_and_no_paths(self):
        self.assertEqual(self.preset().status_code, 302)
        fresh = Client()
        fresh.force_login(self.admin)
        response = fresh.get("/admin/reviewer/")
        self.assertContains(response, "Feature films")
        self.assertContains(response, "series")
        self.assertNotContains(response, "/operator/private")
        for changes in ({"destination_id": "missing"}, {"destination_id": "../films"},
                        {"label": "x" * 81}, {"label": "bad\nlabel"}, {"label": "/tmp/path"},
                        {"enabled": "yes"}, {"root": "/tmp/forged"}):
            self.assertEqual(self.preset(**changes).status_code, 400, changes)
        self.assertEqual(self.preset(label="Stale").status_code, 409)
        self.assertContains(fresh.get("/admin/reviewer/"), "Feature films")

    def test_selection_rename_disable_deconfigure_and_receipt_unchanged(self):
        upload = Upload.objects.get(pk=self.item.upload_id)
        source = settings.ARCHIVE_ROOT / self.intake.folder / upload.stored_name
        before = source.read_bytes()
        snapshot = ReviewItem.objects.values().get(pk=self.item.pk)
        self.assertEqual(self.preset().status_code, 302)
        self.assertEqual(self.choose().status_code, 302)
        self.item.refresh_from_db()
        self.assertEqual(self.item.destination_id, "films")
        self.assertEqual(self.choose(destination_id="series").status_code, 400)
        self.assertEqual(self.preset(label="Cinema", revision="1").status_code, 302)
        self.assertContains(self.browser.get("/admin/reviewer/"), "Cinema")
        self.assertEqual(self.preset(label="Cinema", enabled="0", revision="2").status_code, 302)
        response = self.browser.get("/admin/reviewer/")
        self.assertContains(response, "Unavailable: Cinema (films)")
        self.assertNotContains(response, '<option value="films">')
        self.assertEqual(self.choose(revision="1").status_code, 400)
        with override_settings(REVIEWER_DESTINATIONS={"series": "/operator/private/series"}):
            self.assertContains(self.browser.get("/admin/reviewer/"), "Unavailable: Cinema (films)")
            self.assertEqual(self.preset(revision="3").status_code, 400)
        after = ReviewItem.objects.values().get(pk=self.item.pk)
        for key in snapshot.keys() - {"destination_id", "destination_revision"}:
            self.assertEqual(after[key], snapshot[key], key)
        upload.refresh_from_db()
        self.assertEqual(upload.state, "complete")
        self.assertEqual(source.read_bytes(), before)
        self.assertEqual(upload.sha256, self.receipt["sha256"])

    def test_selection_can_change_but_stale_intent_and_wrong_intake_denied(self):
        self.assertEqual(self.preset().status_code, 302)
        self.assertEqual(self.preset(destination_id="series", label="Series").status_code, 302)
        self.assertEqual(self.choose().status_code, 302)
        self.assertEqual(self.choose(destination_id="series").status_code, 409)
        self.assertEqual(self.choose(destination_id="series", revision="1").status_code, 302)
        with override_settings(REVIEWER_INTAKE_BUCKET_ID=self.other.pk):
            self.assertEqual(self.choose(revision="2").status_code, 404)
        self.item.refresh_from_db()
        self.assertEqual(self.item.destination_id, "series")

    def test_mutation_guards_csrf_roles_tokens_and_portal(self):
        urls = ["/admin/reviewer/destinations/", f"/admin/reviewer/items/{self.item.upload_id}/destination/"]
        for url in urls:
            self.assertEqual(self.browser.post(url, {}).status_code, 403)
            self.assertEqual(self.browser.get(url).status_code, 405)
            token = self.browser.cookies[settings.CSRF_COOKIE_NAME].value
            self.assertEqual(self.browser.post(url, {}, HTTP_X_CSRFTOKEN=token,
                                              HTTP_AUTHORIZATION=f"Bearer {self.raw_token}").status_code, 403)
            for user in (self.archivist,):
                self.browser.force_login(user)
                self.assertEqual(self.post_form(url, {}).status_code, 403)
            self.browser.force_login(self.admin)
            with override_settings(ROOT_URLCONF="wormhole.urls_portal"):
                self.assertEqual(self.post_form(url, {}).status_code, 404)

    def test_anonymous_inactive_staff_and_token_only_cannot_mutate(self):
        urls = ["/admin/reviewer/destinations/", f"/admin/reviewer/items/{self.item.upload_id}/destination/"]
        for url in urls:
            self.browser.logout()
            self.browser.get("/login/")
            self.assertEqual(self.post_form(url, {}).status_code, 302)
            token = self.browser.cookies[settings.CSRF_COOKIE_NAME].value
            self.assertEqual(self.browser.post(url, {}, HTTP_X_CSRFTOKEN=token,
                                              HTTP_AUTHORIZATION=f"Bearer {self.raw_token}").status_code, 403)
            self.archivist.is_staff = True
            self.archivist.save()
            self.browser.force_login(self.archivist)
            self.assertEqual(self.post_form(url, {}).status_code, 403)
            self.admin.is_active = False
            self.admin.save()
            self.browser.force_login(self.admin)
            self.assertEqual(self.post_form(url, {}).status_code, 302)
        self.assertEqual(self.item.destination_id, "")

    def test_duplicate_fields_unknown_selection_and_nonpending_are_rejected(self):
        self.assertEqual(self.preset().status_code, 302)
        self.assertEqual(self.choose(destination_id="nonexistent").status_code, 400)
        self.assertEqual(self.choose(destination_id="/operator/private/films").status_code, 400)
        self.assertEqual(self.choose(revision="-1").status_code, 400)
        token = self.browser.cookies[settings.CSRF_COOKIE_NAME].value
        url = "/admin/reviewer/destinations/"
        response = self.browser.post(url, "destination_id=films&destination_id=series&label=Forged&enabled=1&revision=1",
                                     content_type="application/x-www-form-urlencoded", HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, 400)
        ReviewItem.objects.filter(pk=self.item.pk).update(status="later-gate")
        self.assertEqual(self.choose().status_code, 404)
        self.assertNotContains(self.browser.get("/admin/reviewer/"), self.item.original_name)

    def test_operator_registry_contract_without_filesystem_access(self):
        self.assertEqual(validate_registry({"films": "/not-created/films"}), {"films": "/not-created/films"})
        for invalid in ([], {"../films": "/root"}, {"films": "relative"}, {"films": "/root/../other"},
                        {"films": "/root\n"}, {"films": 1}, {f"id{i}": "/root" for i in range(33)}):
            with self.assertRaises(ValueError):
                validate_registry(invalid)
