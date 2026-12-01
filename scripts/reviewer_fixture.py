"""Reproducible synthetic reviewer fixture. No live storage or real accounts.

Run with uv run --offline python scripts/reviewer_fixture.py seed|exercise|check|serve.
Mutable data is restricted to sibling evidence/scratch/reviewer-browser.
"""
import hashlib
import os
from pathlib import Path
import sys
import json
from urllib.parse import urlencode

SOURCE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SOURCE))
ROOT = SOURCE.parent / "evidence" / "scratch" / "reviewer-browser"
if len(sys.argv) != 2 or sys.argv[1] not in {"seed", "exercise", "check", "serve"}:
    raise SystemExit("Usage: reviewer_fixture.py seed|exercise|check|serve")
mode = sys.argv[1]
# Check every existing ancestor before any fixture writes or database reads.
if any(path.is_symlink() for path in (ROOT / "state", ROOT / "archive", ROOT, *ROOT.parents)):
    raise SystemExit("Symlink fixture roots refused")
if mode == "seed":
    ROOT.mkdir(parents=True, exist_ok=False)
    (ROOT / "state").mkdir()
    (ROOT / "archive").mkdir()
    (ROOT / "archive" / ".wormhole-archive-id").write_text("3" * 32 + "\n")
elif not (ROOT / "state" / "accounts.sqlite3").is_file():
    raise SystemExit("Run seed first")
os.environ.update({
    "DJANGO_SETTINGS_MODULE": "wormhole.settings",
    "WORMHOLE_STATE_DIR": str(ROOT / "state"),
    "WORMHOLE_ARCHIVE_ROOT": str(ROOT / "archive"),
    "WORMHOLE_ARCHIVE_ID": "3" * 32,
    "WORMHOLE_SECRET_KEY": "synthetic-reviewer-fixture-secret-not-production",
    "WORMHOLE_SECURE_COOKIES": "0",
    "WORMHOLE_HOSTS": "127.0.0.1,localhost,testserver",
    "WORMHOLE_SURFACE": "admin",
    "WORMHOLE_REVIEWER_INTAKE_BUCKET_ID": "1",
    "WORMHOLE_VAULT_ENABLED": "0",
    # Configuration only: these roots are never created, mounted or inspected.
    "WORMHOLE_REVIEWER_DESTINATIONS": json.dumps({
        "films": str(ROOT / "operator-films"), "series": str(ROOT / "operator-series"),
    }),
})
import django  # noqa: E402

django.setup()
from django.contrib.auth import get_user_model  # noqa: E402
from django.core.management import call_command  # noqa: E402
from django.test import Client  # noqa: E402
from core.models import Bucket, Grant, ReviewItem, DestinationPreset  # noqa: E402
from core import storage  # noqa: E402

if mode == "seed":
    call_command("migrate", interactive=False, verbosity=0)
    get_user_model().objects.create_superuser("reviewer", password="synthetic-reviewer-password!")
    uploader = get_user_model().objects.create_user("synthetic-uploader")
    intake = Bucket.objects.create(id=1, name="Movies", folder="incoming/movies")
    Grant.objects.create(user=uploader, bucket=intake)
    for name in ("synthetic-feature-a.txt", "synthetic-feature-b.txt", "synthetic-feature-c.txt"):
        content = ("SYNTHETIC TEXT ONLY / " + name + "\n").encode()
        digest = hashlib.sha256(content).hexdigest()
        begun = storage.begin(uploader, None, {
            "bucket_id": intake.pk, "name": name, "size": len(content), "sha256": digest,
        })
        storage.append(uploader, begun["id"], 0, content, digest)
        receipt = storage.finish(uploader, begun["id"])
        print(f"Completed {receipt['id']} {receipt['name']} {receipt['size']} bytes SHA256={receipt['sha256']}")
if mode in {"seed", "exercise", "check"}:
    client = Client(enforce_csrf_checks=True)
    assert client.login(username="reviewer", password="synthetic-reviewer-password!")
    client.get("/admin/reviewer/")
    if mode in {"seed", "exercise"}:
        from django.conf import settings

        def post(url, data):
            return client.post(url, urlencode(data), content_type="application/x-www-form-urlencoded",
                               HTTP_X_CSRFTOKEN=client.cookies[settings.CSRF_COOKIE_NAME].value)

        for key, label in (("films", "Feature films"), ("series", "Series")):
            preset = DestinationPreset.objects.filter(pk=key).first()
            result = post("/admin/reviewer/destinations/", {
                "destination_id": key, "label": label, "enabled": "1",
                "revision": str(preset.revision if preset else 0),
            })
            assert result.status_code == 302, result.status_code
        result = post("/admin/reviewer/destinations/", {
            "destination_id": "nonexistent", "label": "Forged", "enabled": "1", "revision": "0",
        })
        assert result.status_code == 400
        item = ReviewItem.objects.order_by("received", "pk").first()
        result = post(f"/admin/reviewer/items/{item.upload_id}/destination/", {
            "destination_id": "films", "revision": str(item.destination_revision),
        })
        assert result.status_code == 302
        item.refresh_from_db()
        assert item.destination_id == "films" and item.status == "awaiting"
    response = client.get("/admin/reviewer/")
    assert response.status_code == 200, response.status_code
    assert ReviewItem.objects.count() == 3
    assert b"synthetic-feature-a.txt" in response.content
    assert b"3 awaiting review" in response.content
    assert b"Not available in this candidate" in response.content
    assert b'<option value="films"' in response.content
    assert b'<option value="series"' in response.content
    assert b"Feature films (films)" in response.content
    assert b"Save preset" in response.content and b"Save destination" in response.content
    assert str(ROOT).encode() not in response.content
    for item in ReviewItem.objects.select_related("upload", "intake"):
        data = (ROOT / "archive" / item.intake.folder / item.stored_name).read_bytes()
        assert hashlib.sha256(data).hexdigest() == item.sha256 == item.upload.sha256
        assert item.status == "awaiting" and item.upload.state == "complete"
    (ROOT / "workspace.html").write_bytes(response.content)
    print("Authenticated GET /admin/reviewer/ => 200; 3 durable queued synthetic uploads.")
    print("Browser URL: http://127.0.0.1:8765/admin/reviewer/")
    print("Login: reviewer / synthetic-reviewer-password! (synthetic fixture only)")
    print("Two enabled operator IDs; saved films intent. Nonexistent ID refused on seed/exercise.")
    print("All three source hashes and pending receipts unchanged. No move; Trash remains unavailable.")
    print("Rendered HTML saved to", ROOT / "workspace.html")
else:
    call_command("runserver", "127.0.0.1:8765", use_reloader=False)
