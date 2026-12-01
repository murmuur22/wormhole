"""Isolated phase-3 synthetic browser state and real two-surface HTTP probe.

No live paths, accounts, media or automatic re-enrollment. Seed refuses overwrite.
"""
import contextlib
import hashlib
from http.cookiejar import CookieJar
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import build_opener, HTTPCookieProcessor, Request

SOURCE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SOURCE))
ROOT = SOURCE.parent / "evidence" / "scratch" / "phase3-browser"
mode = sys.argv[1] if len(sys.argv) == 2 else ""
if mode not in {"seed", "check", "serve", "probe"}:
    raise SystemExit("Usage: phase3_fixture.py seed|check|serve|probe")
if any(p.is_symlink() for p in (ROOT / "state", ROOT / "archive", ROOT, *ROOT.parents)):
    raise SystemExit("Symlink fixture namespace refused")
if mode == "seed":
    ROOT.mkdir(parents=True, exist_ok=False)
    for name in ("state", "archive", "curated", "series"):
        (ROOT / name).mkdir()
    (ROOT / "archive" / ".wormhole-archive-id").write_text("4" * 32 + "\n")
elif not (ROOT / "pins.json").is_file():
    raise SystemExit("Run seed first; enrollment is never recreated by check or serve")
os.environ.update({
    "DJANGO_SETTINGS_MODULE": "wormhole.settings",
    "WORMHOLE_SECRET_KEY": "synthetic-phase3-only-not-for-deployment",
    "WORMHOLE_STATE_DIR": str(ROOT / "state"),
    "WORMHOLE_ARCHIVE_ROOT": str(ROOT / "archive"),
    "WORMHOLE_ARCHIVE_ID": "4" * 32,
    "WORMHOLE_SURFACE": "admin",
    "WORMHOLE_HOSTS": "127.0.0.1,localhost,testserver",
    "WORMHOLE_SECURE_COOKIES": "0",
    "WORMHOLE_VAULT_ENABLED": "0",
    "WORMHOLE_REVIEWER_INTAKE_BUCKET_ID": "1",
    "WORMHOLE_REVIEWER_DESTINATIONS": json.dumps({"films": str(ROOT / "curated"), "series": str(ROOT / "series")}),
    "WORMHOLE_REVIEWER_STORAGE_PINS": "{}" if mode == "seed" else (ROOT / "pins.json").read_text(),
    "WORMHOLE_REVIEWER_EXCLUSIVE_WRITER": "1",
})
import django  # noqa: E402

django.setup()
from django.conf import settings  # noqa: E402
from django.contrib.auth import get_user_model  # noqa: E402
from django.core.management import call_command  # noqa: E402
from django.db import connection  # noqa: E402
from django.test import Client  # noqa: E402
from core import storage  # noqa: E402
from core.models import Bucket, DestinationPreset, Grant, ReviewDisposition, ReviewItem, Upload  # noqa: E402


def post(client, url, data):
    return client.post(url, urlencode(data), content_type="application/x-www-form-urlencoded",
                       HTTP_X_CSRFTOKEN=client.cookies[settings.CSRF_COOKIE_NAME].value)


if mode == "seed":
    call_command("migrate", interactive=False, verbosity=0)
    get_user_model().objects.create_superuser("reviewer", password="synthetic-reviewer-password!")
    uploader = get_user_model().objects.create_user("synthetic-uploader", password="synthetic-uploader-password!")
    intake = Bucket.objects.create(pk=1, name="Movies", folder="incoming/movies")
    Grant.objects.create(user=uploader, bucket=intake)
    for suffix in ("a", "b", "c"):
        name = f"synthetic-phase3-{suffix}.txt"
        content = ("SYNTHETIC TEXT ONLY / " + name + "\n").encode()
        digest = hashlib.sha256(content).hexdigest()
        begun = storage.begin(uploader, None, {"bucket_id": intake.pk, "name": name, "size": len(content)})
        storage.append(uploader, begun["id"], 0, content, digest)
        receipt = storage.finish(uploader, begun["id"])
        print("ENROLLED", json.dumps(receipt))
    def enrollment(path):
        return {"path": str(path), "chain": [[p.stat().st_dev, p.stat().st_ino]
                for p in [*reversed(path.parents), path]]}
    pins = {"intake": enrollment(ROOT / "archive" / intake.folder),
            "destinations": {key: enrollment(Path(path)) for key, path in settings.REVIEWER_DESTINATIONS.items()}}
    (ROOT / "pins.json").write_text(json.dumps(pins, indent=2) + "\n")
    settings.REVIEWER_STORAGE_PINS = pins
    browser = Client(enforce_csrf_checks=True)
    assert browser.login(username="reviewer", password="synthetic-reviewer-password!")
    browser.get("/admin/reviewer/")
    for key, label in (("films", "Feature films"), ("series", "Series")):
        assert post(browser, "/admin/reviewer/destinations/", {
            "destination_id": key, "label": label, "enabled": "1", "revision": "0",
        }).status_code == 302
    for item in ReviewItem.objects.all():
        assert post(browser, f"/admin/reviewer/items/{item.upload_id}/destination/", {
            "destination_id": "films", "revision": "0",
        }).status_code == 302
    print("Seeded exactly three synthetic pending receipts; storage pins enrolled once.")


@contextlib.contextmanager
def server(surface):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = dict(os.environ, WORMHOLE_SURFACE=surface,
               WORMHOLE_REVIEWER_STORAGE_PINS=(ROOT / "pins.json").read_text())
    log_path = ROOT / (surface + f"-loopback-{time.time_ns()}.log")
    with log_path.open("w") as log:
        proc = subprocess.Popen([sys.executable, "manage.py", "runserver", f"127.0.0.1:{port}", "--noreload"],
                                cwd=SOURCE, env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            origin = f"http://127.0.0.1:{port}"
            for _ in range(100):
                if proc.poll() is not None:
                    raise RuntimeError("Server exited; inspect " + str(log_path))
                try:
                    response = build_opener().open(origin + "/health", timeout=1)
                    health = json.load(response)
                    assert response.status == 200 and health["surface"] == surface, health
                    print("HTTP", surface, "/health", response.status, json.dumps(health))
                    break
                except URLError:
                    time.sleep(0.05)
            else:
                raise RuntimeError("Loopback readiness timed out")
            yield origin
        finally:
            proc.terminate()
            try:
                code = proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                code = proc.wait(timeout=5)
            print("SERVER EXIT", surface, code, "raw log", log_path)


def http(opener, origin, path, data=None, headers=None):
    request = Request(origin + path, data=urlencode(data).encode() if data is not None else None,
                      headers=headers or {})
    try:
        response = opener.open(request, timeout=15)
    except HTTPError as error:
        response = error
    body = response.read()
    print("HTTP", request.get_method(), path, "=>", response.status)
    return response, body


def login(origin, username, password):
    jar = CookieJar()
    opener = build_opener(HTTPCookieProcessor(jar))
    assert http(opener, origin, "/login/")[0].status == 200
    csrf = next(cookie.value for cookie in jar if cookie.name == "wh_csrf_admin")
    response, _ = http(opener, origin, "/login/", {"username": username, "password": password,
                                                 "csrfmiddlewaretoken": csrf, "next": "/admin/reviewer/"})
    assert response.status == (200 if username == "reviewer" else 403) and response.url.endswith("/admin/reviewer/")
    csrf = next(cookie.value for cookie in jar if cookie.name == "wh_csrf_admin")
    return opener, csrf


if mode == "probe":
    item = ReviewItem.objects.filter(status="awaiting").order_by("pk").first()
    assert item is not None, "Probe needs a pending synthetic receipt"
    upload_snapshot = Upload.objects.values().get(pk=item.upload_id)
    receipt_snapshot = ReviewItem.objects.values().get(pk=item.pk)
    source = ROOT / "archive" / item.intake.folder / item.stored_name
    before = source.read_bytes()
    with server("admin") as origin:
        opener, csrf = login(origin, "reviewer", "synthetic-reviewer-password!")
        base = f"/admin/reviewer/items/{item.upload_id}/"
        response, body = http(opener, origin, base + "download/")
        assert response.status == 200 and body == before
        assert response.headers["Content-Disposition"].startswith("attachment;")
        assert response.headers["Content-Type"] == "application/octet-stream"
        assert http(opener, origin, base + "download/", headers={"Authorization": "Bearer synthetic"})[0].status == 403
        data = {"destination_id": "films", "revision": str(item.destination_revision),
                "preset_revision": str(DestinationPreset.objects.get(pk="films").revision)}
        assert http(opener, origin, base + "approve/", data)[0].status == 403
        stale = dict(data, revision="0", csrfmiddlewaretoken=csrf)
        assert http(opener, origin, base + "approve/", stale)[0].status == 409
        regular, regular_csrf = login(origin, "synthetic-uploader", "synthetic-uploader-password!")
        assert http(regular, origin, base + "approve/", dict(data, csrfmiddlewaretoken=regular_csrf))[0].status == 403
        assert http(regular, origin, base + "download/")[0].status == 403
        assert http(opener, origin, base + "approve/", dict(data, csrfmiddlewaretoken=csrf))[0].status == 200
        item.refresh_from_db()
        assert item.status == "approved" and not source.exists()
        target = ROOT / "curated" / item.stored_name
        assert target.read_bytes() == before
        assert Upload.objects.values().get(pk=item.upload_id) == upload_snapshot
        after = ReviewItem.objects.values().get(pk=item.pk)
        assert all(after[key] == value for key, value in receipt_snapshot.items() if key != "status")
        journal = ReviewDisposition.objects.get(item=item)
        assert journal.phase == "complete"
        print("BYTE READBACK", target, "size", target.stat().st_size, "SHA256", hashlib.sha256(target.read_bytes()).hexdigest())
        print("DB READBACK", item.upload_id, item.status, journal.phase, "intake absent", not source.exists(), "immutable receipt preserved")
        assert http(opener, origin, base + "approve/", dict(data, csrfmiddlewaretoken=csrf))[0].status == 409
    with server("portal") as origin:
        for endpoint in ("/admin/reviewer/", base + "download/", base + "approve/"):
            assert http(build_opener(), origin, endpoint)[0].status == 404

if mode in {"seed", "check", "probe"}:
    browser = Client(enforce_csrf_checks=True)
    assert browser.login(username="reviewer", password="synthetic-reviewer-password!")
    response = browser.get("/admin/reviewer/")
    assert response.status_code == 200 and str(ROOT).encode() not in response.content
    assert b"Approve and move" in response.content and b"attachment only" in response.content
    assert ReviewItem.objects.count() == 3
    for item in ReviewItem.objects.select_related("intake", "upload"):
        if item.status == "approved":
            path = ROOT / "curated" / item.stored_name
            assert item.disposition.phase == "complete"
            assert not (ROOT / "archive" / item.intake.folder / item.stored_name).exists()
        else:
            assert item.status == "awaiting"
            path = ROOT / "archive" / item.intake.folder / item.stored_name
        assert hashlib.sha256(path.read_bytes()).hexdigest() == item.sha256 == item.upload.sha256
        print("PERSISTED", item.upload_id, item.status, item.size, item.sha256)
    with connection.cursor() as cursor:
        cursor.execute("PRAGMA synchronous")
        print("SQLite synchronous", cursor.fetchone()[0])
        cursor.execute("PRAGMA journal_mode")
        print("SQLite journal_mode", cursor.fetchone()[0])
    (ROOT / "workspace.html").write_bytes(response.content)
    print("Browser: http://127.0.0.1:8765/admin/reviewer/ ; reviewer / synthetic-reviewer-password!")
    print("Serve explicitly with scripts/phase3_fixture.py serve. No server is left running by seed/check/probe.")
elif mode == "serve":
    call_command("runserver", "127.0.0.1:8765", use_reloader=False)
