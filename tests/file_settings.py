"""Focused real SQLite commits; do not substitute for the direct standard suite."""
from tests.settings import *  # noqa: F403

DATABASES["default"]["TEST"] = {"NAME": TEST_ROOT / "focused-tests.sqlite3"}  # noqa: F405
