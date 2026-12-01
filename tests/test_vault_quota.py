import json
import threading

from django.db import connection, connections
from django.test import Client, TransactionTestCase, override_settings

from core.models import Upload
from tests.test_archive import ArchiveFixture


@override_settings(VAULT_ENABLED=True, VAULT_QUOTA_BYTES=10)
class VaultQuotaConcurrencyTests(ArchiveFixture, TransactionTestCase):
    def test_simultaneous_reservations_cannot_exceed_quota(self):
        clients = [Client(), Client()]
        for client in clients:
            client.force_login(self.archivist)
        barrier = threading.Barrier(2)
        results, errors = [], []

        def begin(client):
            try:
                barrier.wait(timeout=10)
                response = client.post(
                    "/api/vault/uploads",
                    json.dumps({"name": "race", "size": 7}),
                    content_type="application/json",
                )
                results.append(response.status_code)
            except Exception as exc:
                errors.append(str(exc))
            finally:
                connections.close_all()

        threads = [threading.Thread(target=begin, args=(client,)) for client in clients]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(15)
            self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        if "mode=memory" in str(connection.settings_dict["NAME"]):
            # Shared-cache in-memory SQLite can reject a competing auth read
            # while a writer holds the table. That is fail-closed, not admission.
            self.assertIn(sorted(results), ([201, 413], [201, 503]))
        else:
            self.assertEqual(sorted(results), [201, 413])
        retry = clients[0].post(
            "/api/vault/uploads",
            json.dumps({"name": "retry", "size": 7}),
            content_type="application/json",
        )
        self.assertEqual(retry.status_code, 413)
        self.assertEqual(list(Upload.objects.values_list("size", flat=True)), [7])
