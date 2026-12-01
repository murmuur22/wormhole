"""Disposable file-backed SQLite: production-like locking for concurrent intake."""

from tests.settings import *  # noqa: F403

DATABASES["default"]["TEST"] = {"NAME": TEST_ROOT / "candidate-test.sqlite3"}  # noqa: F405
