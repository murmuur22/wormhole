"""Synthetic, real HTTP upload/retrieval proof before any vault UI."""

import hashlib

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from tests.test_archive import ArchiveFixture


@override_settings(
    VAULT_ENABLED=True,
    VAULT_DEFAULT_FOLDERS=["Documents", "Photos"],
    VAULT_QUOTA_BYTES=1024,
)
class VaultFlowTests(ArchiveFixture, TestCase):
    def upload(self, content=b"private synthetic\x00\xff", folder="Documents/custom"):
        self.client.force_login(self.archivist)
        response = self.post(
            "/api/vault/uploads",
            {
                "name": "private.html",
                "size": len(content),
                "folder": folder,
                "sha256": hashlib.sha256(content).hexdigest(),
            },
        )
        self.assertEqual(response.status_code, 201, response.content)
        uid = response.json()["id"]
        response = self.client.put(
            f"/api/uploads/{uid}/chunk?offset=0",
            content,
            content_type="application/octet-stream",
            HTTP_X_CHUNK_SHA256=hashlib.sha256(content).hexdigest(),
        )
        self.assertEqual(response.status_code, 200, response.content)
        response = self.post(f"/api/uploads/{uid}/finish", {})
        self.assertEqual(response.status_code, 200, response.content)
        return uid, content

    def test_real_upload_two_users_owner_tree_and_attachment_denials(self):
        uid, content = self.upload()
        tree = self.client.get("/api/vault")
        self.assertEqual(tree.status_code, 200)
        self.assertEqual(tree.json()["files"][0]["id"], uid)
        self.assertIn("Documents/custom", tree.json()["folders"])
        namespace = tree.json()["namespace"]
        self.assertTrue(namespace.startswith("@user-"))
        response = self.client.get(f"/api/vault/files/{uid}")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Disposition"].startswith("attachment;"))
        self.assertEqual(response["Content-Type"], "application/octet-stream")
        self.assertEqual(b"".join(response.streaming_content), content)
        self.archivist.username = "Renamed"
        self.archivist.save()
        self.assertEqual(self.client.get("/api/vault").json()["namespace"], namespace)
        other = get_user_model().objects.create_user("ARCHIVIST")
        self.client.force_login(other)
        tree = self.client.get("/api/vault")
        self.assertEqual(tree.status_code, 200)
        self.assertEqual(tree.json()["files"], [])
        self.assertIsNone(tree.json()["namespace"])
        self.assertEqual(self.client.get(f"/api/vault/files/{uid}").status_code, 404)
        self.assertEqual(
            self.client.get(f"/api/vault?user_id={self.archivist.pk}").status_code, 400
        )
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(f"/api/vault/files/{uid}").status_code, 404)

    def test_case_variant_accounts_have_distinct_vaults_and_own_defaults(self):
        from core.models import Vault

        first, _ = self.upload(content=b"first")
        first_namespace = self.client.get("/api/vault").json()["namespace"]
        other = get_user_model().objects.create_user("ARCHIVIST")
        self.client.force_login(other)
        response = self.post(
            "/api/vault/uploads", {"name": "empty", "size": 0, "folder": "Documents"}
        )
        self.assertEqual(response.status_code, 201)
        second = response.json()["id"]
        self.assertEqual(
            self.post(f"/api/uploads/{second}/finish", {}).status_code, 200
        )
        tree = self.client.get("/api/vault").json()
        self.assertNotEqual(tree["namespace"], first_namespace)
        self.assertIn("Photos", tree["folders"])
        self.assertEqual([file["id"] for file in tree["files"]], [second])
        self.assertEqual(Vault.objects.count(), 2)
        self.assertEqual(self.client.get(f"/api/vault/files/{first}").status_code, 404)
        self.client.force_login(self.archivist)
        self.assertEqual(self.client.get(f"/api/vault/files/{second}").status_code, 404)
