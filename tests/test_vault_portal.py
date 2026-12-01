from django.test import TestCase, override_settings

from tests.test_archive import ArchiveFixture


class VaultPortalTests(ArchiveFixture, TestCase):
    def test_vault_controls_are_opt_in_and_toss_remains(self):
        self.client.force_login(self.archivist)
        with override_settings(VAULT_ENABLED=False):
            self.assertNotContains(self.client.get("/"), 'id="vault-panel"')
        with override_settings(VAULT_ENABLED=True):
            response = self.client.get("/")
            self.assertContains(response, 'id="vault-panel"')
            self.assertContains(response, 'id="vault-folder"')
            self.assertContains(response, 'id="toss"')
            self.assertContains(response, 'value="vault" selected')
