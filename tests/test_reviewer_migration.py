"""Readiness rejects a partially migrated Incoming Reviewer database."""

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, override_settings

from core.models import Bucket
from tests.test_archive import ArchiveFixture


class ReviewerMigrationTests(ArchiveFixture, TransactionTestCase):
    def assert_readiness(self, expected, bucket_id):
        for surface in ("portal", "admin"):
            for intake in (None, bucket_id):
                with self.subTest(surface=surface, intake=intake), override_settings(
                    SURFACE=surface,
                    ROOT_URLCONF=f"wormhole.urls_{surface}",
                    REVIEWER_INTAKE_BUCKET_ID=intake,
                ):
                    response = self.client.get("/health")
                    self.assertEqual(response.status_code, expected)
                    self.assertEqual(response.json()["surface"], surface)

    def assert_migration_required(self, previous):
        intake = Bucket.objects.create(name="Movies", folder="incoming/movies")
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        try:
            executor.migrate([("core", previous)])
            self.assert_readiness(503, intake.pk)
        finally:
            MigrationExecutor(connection).migrate(latest)
        self.assert_readiness(200, intake.pk)

    def test_health_refuses_schema_without_reviewer_table(self):
        self.assert_migration_required("0005_personal_buckets")

    def test_health_refuses_schema_without_preset_table_and_selection_columns(self):
        self.assert_migration_required("0006_reviewitem")

    def test_health_refuses_schema_without_disposition_journal(self):
        self.assert_migration_required("0007_destinationpreset_reviewitem_destination_id_and_more")

    def test_health_refuses_schema_without_trash_policy_and_expiry(self):
        self.assert_migration_required("0008_reviewdisposition")
