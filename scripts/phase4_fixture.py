"""Isolated synthetic phase-4 state; seed never overwrites or reenrolls."""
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
ROOT = SOURCE.parent / "evidence" / "scratch" / "phase4-browser"
mode = sys.argv[1] if len(sys.argv) == 2 else ""
if mode not in {"seed", "check", "probe", "serve"}:
    raise SystemExit("Usage: phase4_fixture.py seed|check|probe|serve")
if any(p.is_symlink() for p in (ROOT / "state", ROOT / "archive", ROOT / "trash", ROOT, *ROOT.parents)):
    raise SystemExit("Symlink fixture namespace refused")
if mode == "seed":
    ROOT.mkdir(parents=True, exist_ok=False)
    for name in ("state", "archive", "curated", "trash"):
        (ROOT / name).mkdir()
    (ROOT / "archive" / ".wormhole-archive-id").write_text("5" * 32 + "\n")
elif not (ROOT / "pins.json").is_file():
    raise SystemExit("Run seed first; check/probe/serve never reenroll")
pins = {} if mode == "seed" else json.loads((ROOT / "pins.json").read_text())
os.environ.update({
    "DJANGO_SETTINGS_MODULE": "wormhole.settings",
    "WORMHOLE_SECRET_KEY": "synthetic-phase4-only-not-for-deployment",
    "WORMHOLE_STATE_DIR": str(ROOT / "state"), "WORMHOLE_ARCHIVE_ROOT": str(ROOT / "archive"),
    "WORMHOLE_ARCHIVE_ID": "5" * 32, "WORMHOLE_SURFACE": "admin",
    "WORMHOLE_HOSTS": "127.0.0.1,localhost,testserver", "WORMHOLE_SECURE_COOKIES": "0",
    "WORMHOLE_VAULT_ENABLED": "0", "WORMHOLE_REVIEWER_INTAKE_BUCKET_ID": "1",
    "WORMHOLE_REVIEWER_DESTINATIONS": json.dumps({"films": str(ROOT / "curated")}),
    "WORMHOLE_REVIEWER_STORAGE_PINS": json.dumps(pins.get("reviewer", {})),
    "WORMHOLE_REVIEWER_TRASH_PIN": json.dumps(pins.get("trash", {})),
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
from core.models import Bucket, Grant, ReviewItem, TrashPolicy, Upload  # noqa: E402


def snapshot():
    return json.loads(json.dumps(list(Upload.objects.order_by("pk").values()), default=str))


if mode == "seed":
    call_command("migrate", interactive=False, verbosity=0)
    get_user_model().objects.create_superuser("reviewer", password="synthetic-reviewer-password!")
    uploader = get_user_model().objects.create_user("synthetic-uploader", password="synthetic-uploader-password!")
    staff = get_user_model().objects.create_user("synthetic-staff", password="synthetic-staff-password!", is_staff=True)
    intake = Bucket.objects.create(pk=1, name="Movies", folder="incoming/movies")
    Grant.objects.create(user=uploader, bucket=intake)
    for suffix in ("a", "b", "c"):
        name = "synthetic-phase4-" + suffix + ".bin"
        content = ("SYNTHETIC ONLY / " + name).encode() + b"\x00\xff\n"
        begun = storage.begin(uploader, None, {"bucket_id": 1, "name": name, "size": len(content)})
        storage.append(uploader, begun["id"], 0, content, hashlib.sha256(content).hexdigest())
        print("ENROLLED", storage.finish(uploader, begun["id"]))
    def enrollment(path):
        return {"path": str(path), "chain": [[p.stat().st_dev, p.stat().st_ino]
                for p in [*reversed(path.parents), path]]}
    pins = {"reviewer": {"intake": enrollment(ROOT / "archive" / intake.folder),
             "destinations": {"films": enrollment(ROOT / "curated")}}, "trash": enrollment(ROOT / "trash")}
    (ROOT / "pins.json").write_text(json.dumps(pins, indent=2) + "\n")
    settings.REVIEWER_STORAGE_PINS, settings.REVIEWER_TRASH_PIN = pins["reviewer"], pins["trash"]
    (ROOT / "receipts.json").write_text(json.dumps(snapshot(), indent=2) + "\n")
    (ROOT / "trash" / "unknown-preserve.bin").write_bytes(b"UNTRACKED SYNTHETIC BYTES")
    assert not TrashPolicy.objects.exists()


@contextlib.contextmanager
def server(surface):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    log_path = ROOT / (surface + f"-http-{time.time_ns()}.log")
    with log_path.open("w") as log:
        proc = subprocess.Popen([sys.executable, "manage.py", "runserver", f"127.0.0.1:{port}", "--noreload"],
            cwd=SOURCE, env=dict(os.environ, WORMHOLE_SURFACE=surface), stdout=log, stderr=subprocess.STDOUT)
        try:
            origin = f"http://127.0.0.1:{port}"
            for _ in range(100):
                if proc.poll() is not None:
                    raise RuntimeError("Server exited; inspect " + str(log_path))
                try:
                    response = build_opener().open(origin + "/health", timeout=1)
                    assert response.status == 200 and json.load(response)["surface"] == surface
                    break
                except URLError:
                    time.sleep(0.05)
            else:
                raise RuntimeError("Loopback readiness timeout")
            yield origin
        finally:
            proc.terminate()
            try:
                code = proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                code = proc.wait(timeout=5)
            print("SERVER EXIT", surface, code, log_path)


def http(opener, origin, path, data=None, headers=None):
    request = Request(origin + path, data=urlencode(data).encode() if data is not None else None, headers=headers or {})
    try:
        response = opener.open(request, timeout=15)
    except HTTPError as error:
        response = error
    body = response.read()
    print("HTTP", request.get_method(), path, response.status, response.url)
    return response, body


def login(origin, username, password):
    jar = CookieJar()
    opener = build_opener(HTTPCookieProcessor(jar))
    assert http(opener, origin, "/login/")[0].status == 200
    csrf = next(c.value for c in jar if c.name == "wh_csrf_admin")
    response, _ = http(opener, origin, "/login/", {"username": username, "password": password,
        "csrfmiddlewaretoken": csrf, "next": "/admin/reviewer/"})
    assert response.status == (200 if username == "reviewer" else 403)
    return opener, next(c.value for c in jar if c.name == "wh_csrf_admin")


if mode == "probe":
    item = ReviewItem.objects.filter(status="awaiting").order_by("pk").first()
    assert item is not None
    base = f"/admin/reviewer/items/{item.upload_id}/"
    source = ROOT / "archive" / item.intake.folder / item.stored_name
    before = source.read_bytes()
    with server("admin") as origin:
        opener, csrf = login(origin, "reviewer", "synthetic-reviewer-password!")
        policy = {"target_id": "trash", "revision": "0", "enabled": "1", "days": "30"}
        assert http(opener, origin, "/admin/reviewer/trash/settings/", policy)[0].status == 403
        assert http(opener, origin, "/admin/reviewer/trash/settings/", dict(policy, csrfmiddlewaretoken=csrf))[0].status == 200
        assert http(opener, origin, "/admin/reviewer/trash/settings/", dict(policy, csrfmiddlewaretoken=csrf))[0].status == 409
        action = {"target_id": "trash", "revision": str(item.destination_revision), "policy_revision": "1"}
        assert http(opener, origin, base + "trash/", action)[0].status == 403
        assert http(opener, origin, base + "trash/", dict(action, target_id="films", csrfmiddlewaretoken=csrf))[0].status == 400
        assert http(opener, origin, base + "trash/", dict(action, policy_revision="0", csrfmiddlewaretoken=csrf))[0].status == 409
        for user in ("synthetic-uploader", "synthetic-staff"):
            regular, token = login(origin, user, user + "-password!")
            assert http(regular, origin, base + "trash/", dict(action, csrfmiddlewaretoken=token))[0].status == 403
        assert http(opener, origin, base + "trash/", dict(action, csrfmiddlewaretoken=csrf),
                    {"Authorization": "Bearer synthetic"})[0].status == 403
        assert http(opener, origin, base + "download/")[1] == before
        assert http(opener, origin, base + "trash/", dict(action, csrfmiddlewaretoken=csrf))[0].status == 200
        item.refresh_from_db()
        assert item.status == "trashed" and not source.exists()
        assert (ROOT / "trash" / item.stored_name).read_bytes() == before
        assert http(opener, origin, base + "trash/", dict(action, csrfmiddlewaretoken=csrf))[0].status == 409
        response, html = http(opener, origin, "/admin/reviewer/")
        assert b"eligible to expire" in html and str(ROOT).encode() not in html
        (ROOT / "workspace.html").write_bytes(html)
    with server("portal") as origin:
        for path in ("/admin/reviewer/", "/admin/reviewer/trash/settings/", base + "trash/"):
            assert http(build_opener(), origin, path)[0].status == 404

if mode in {"seed", "check", "probe"}:
    assert snapshot() == json.loads((ROOT / "receipts.json").read_text())
    assert ReviewItem.objects.count() == 3
    for item in ReviewItem.objects.select_related("upload", "intake"):
        assert all(getattr(item, key) == getattr(item.upload, key) for key in ("stored_name", "original_name", "sha256", "size"))
        assert item.received == item.upload.completed
        if item.status == "trashed":
            journal = item.disposition
            assert journal.action == "trash" and journal.phase == "complete" and journal.finished is not None
            assert journal.target_pin == pins["trash"]
            path = ROOT / "trash" / item.stored_name
            assert not (ROOT / "archive" / item.intake.folder / item.stored_name).exists()
        else:
            assert item.status == "awaiting"
            path = ROOT / "archive" / item.intake.folder / item.stored_name
        assert hashlib.sha256(path.read_bytes()).hexdigest() == item.sha256
        print("PERSISTED", item.upload_id, item.status, item.size, item.sha256)
    assert (ROOT / "trash" / "unknown-preserve.bin").read_bytes() == b"UNTRACKED SYNTHETIC BYTES"
    with connection.cursor() as cursor:
        for pragma in ("synchronous", "journal_mode"):
            cursor.execute("PRAGMA " + pragma)
            print("SQLite", pragma, cursor.fetchone()[0])
    browser = Client(enforce_csrf_checks=True)
    assert browser.login(username="reviewer", password="synthetic-reviewer-password!")
    response = browser.get("/admin/reviewer/")
    assert response.status_code == 200
    (ROOT / "workspace.html").write_bytes(response.content)
    print("Browser http://127.0.0.1:8766/admin/reviewer/ reviewer / synthetic-reviewer-password!")
    print("No scheduler installed. Probe/check/seed leave no server running. Serve explicitly; Ctrl-C to stop.")
elif mode == "serve":
    call_command("runserver", "127.0.0.1:8766", use_reloader=False)
