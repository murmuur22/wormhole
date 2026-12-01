# ruff: noqa: E402
# Django imports and app resolution must follow isolated fixture configuration.
import os
import sys
import json
import hashlib
import time
import subprocess
import http.client
from pathlib import Path
from urllib.parse import urlencode
from http.cookies import SimpleCookie

sys.path.insert(0, "/app")
F = Path("/fixture")


def pin(p):
    return {
        "path": str(p),
        "chain": [
            [x.stat().st_dev, x.stat().st_ino] for x in [*reversed(p.parents), p]
        ],
    }


os.environ.update(
    DJANGO_SETTINGS_MODULE="wormhole.settings",
    WORMHOLE_STATE_DIR="/fixture/state",
    WORMHOLE_ARCHIVE_ROOT="/fixture/archive",
    WORMHOLE_ARCHIVE_ID="3" * 32,
    WORMHOLE_SECRET_KEY="synthetic-qualification-only-not-production-secret",
    WORMHOLE_REVIEWER_INTAKE_BUCKET_ID="1",
    WORMHOLE_REVIEWER_DESTINATIONS=json.dumps({"films": "/fixture/curated"}),
    WORMHOLE_REVIEWER_STORAGE_PINS=json.dumps(
        {
            "intake": pin(F / "archive/incoming/movies"),
            "destinations": {"films": pin(F / "curated")},
        }
    ),
    WORMHOLE_REVIEWER_TRASH_PIN=json.dumps(pin(F / "trash")),
    WORMHOLE_REVIEWER_EXCLUSIVE_WRITER="1",
)
import django

django.setup()
from django.conf import settings
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.core.management import call_command
from django.contrib.auth import get_user_model
from core.models import (
    ApiToken,
    ReviewItem,
    ReviewDisposition,
    TrashPolicy,
    TrashExpiry,
    Upload,
)

assert os.getuid() == os.getgid() == 10001
assert (
    settings.BASE_DIR == Path("/app")
    and settings.SESSION_COOKIE_SECURE
    and settings.CSRF_COOKIE_SECURE
)
assert (
    settings.SESSION_COOKIE_HTTPONLY
    and settings.SESSION_COOKIE_SAMESITE == "Strict"
    and settings.X_FRAME_OPTIONS == "DENY"
)
import core.storage
import core.disposition
import core.trash
import core.reviewer

for mod in (core.storage, core.disposition, core.trash, core.reviewer):
    assert mod.__file__.startswith("/app/")
inv = json.loads(Path("/qualification/source-inventory.json").read_text())
count = 0
for r in inv["files"]:
    if r["path"].split("/")[0] in {"core", "wormhole", "static", "templates"} or r[
        "path"
    ] in {"manage.py", "pyproject.toml", "uv.lock"}:
        b = (Path("/app") / r["path"]).read_bytes()
        assert len(b) == r["bytes"] and hashlib.sha256(b).hexdigest() == r["sha256"]
        count += 1
print(
    "PASS nonroot 10001:10001; production imports /app; secure defaults; readable exact app inputs",
    count,
    flush=True,
)
procs = []


def request(port, path, method="GET", data=None, headers=None, cookies=None):
    h = dict(headers or {})
    if cookies:
        h["Cookie"] = "; ".join(k + "=" + v for k, v in cookies.items())
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    c.request(method, path, data, h)
    r = c.getresponse()
    body = r.read()
    hs = dict(r.getheaders())
    status = r.status
    if cookies is not None:
        for k, v in r.getheaders():
            if k.lower() == "set-cookie":
                sc = SimpleCookie()
                sc.load(v)
                for key, m in sc.items():
                    cookies[key] = m.value
    c.close()
    return status, hs, body


def start():
    for surface, port in [("portal", 8000), ("admin", 8001)]:
        env = {**os.environ, "WORMHOLE_SURFACE": surface}
        p = subprocess.Popen(
            [
                "python",
                "-m",
                "gunicorn",
                "wormhole.wsgi:application",
                "--bind",
                f"127.0.0.1:{port}",
                "--workers",
                "2",
                "--threads",
                "2",
                "--timeout",
                "180",
                "--access-logfile",
                "-",
                "--error-logfile",
                "-",
            ],
            cwd="/app",
            env=env,
        )
        procs.append(p)
    for port in (8000, 8001):
        for _ in range(100):
            try:
                request(port, "/health")
                break
            except OSError:
                time.sleep(0.2)
        else:
            raise AssertionError("listener did not start")


def health(expected):
    for surface, port in [("portal", 8000), ("admin", 8001)]:
        status, hs, b = request(port, "/health")
        print("HEALTH", port, status, b.decode(), flush=True)
        assert status == expected
        j = json.loads(b)
        assert j["surface"] == surface and j["version"] == "0.2.1" and j["schema"] == 3
        assert (
            "frame-ancestors 'none'" in hs["Content-Security-Policy"]
            and hs["X-Frame-Options"] == "DENY"
        )


def post(path, data, cookies):
    status, h, b = request(
        8001,
        path,
        "POST",
        urlencode(data),
        {
            "Content-Type": "application/x-www-form-urlencoded",
            "X-CSRFToken": cookies["wh_csrf_admin"],
        },
        cookies,
    )
    print("POST", path, status, b[:200].decode(errors="replace"), flush=True)
    assert status == 302, (status, b)
    return status


def verify_persisted():
    facts = json.loads((F / "facts.json").read_text())
    for f in facts["files"]:
        p = F / f["path"]
        assert p.exists() == f["exists"], str(p)
        if p.exists():
            assert hashlib.sha256(p.read_bytes()).hexdigest() == f["sha256"]
    assert (
        list(ReviewItem.objects.order_by("pk").values_list("status", flat=True))
        == facts["statuses"]
    )
    assert TrashExpiry.objects.get().phase == "purged"
    assert (
        TrashPolicy.objects.get().days == 1 and TrashPolicy.objects.get().revision == 2
    )
    assert get_user_model().objects.filter(username="legacy-uploader").exists()
    print(
        "PASS fresh runtime persisted accounts, reviewer statuses, retention policy, expiry journal and exact retained/absent bytes",
        flush=True,
    )


try:
    if sys.argv[1] == "fresh":
        start()
        health(200)
        verify_persisted()
    else:
        # Historical migration-state fixture: actual 0005 tables and a pre-review upload.
        executor = MigrationExecutor(connection)
        target = [("core", "0005_personal_buckets")]
        executor.migrate(target)
        apps = executor.loader.project_state(target).apps
        U = apps.get_model("auth", "User")
        u = U.objects.create(username="legacy-uploader", is_active=True)
        B = apps.get_model("core", "Bucket")
        bucket = B.objects.create(
            id=1, name="Synthetic intake", folder="incoming/movies"
        )
        apps.get_model("core", "Grant").objects.create(
            user_id=u.pk, bucket_id=bucket.pk
        )
        import uuid
        from django.utils import timezone

        legacy_id = uuid.uuid4()
        legacy = b"SYNTHETIC PRE-0006 RECEIPT ONLY\n"
        legacy_name = str(legacy_id) + "-legacy.txt"
        apps.get_model("core", "Upload").objects.create(
            id=legacy_id,
            user_id=u.pk,
            bucket_id=1,
            original_name="legacy.txt",
            stored_name=legacy_name,
            size=len(legacy),
            offset=len(legacy),
            sha256=hashlib.sha256(legacy).hexdigest(),
            state="complete",
            completed=timezone.now(),
        )
        (F / "archive/incoming/movies" / legacy_name).write_bytes(legacy)
        start()
        health(503)
        call_command("migrate", interactive=False, verbosity=1)
        health(200)
        assert (
            Upload.objects.get(pk=legacy_id).sha256
            == hashlib.sha256(legacy).hexdigest()
            and ReviewItem.objects.count() == 0
        )
        assert (F / "archive/incoming/movies" / legacy_name).read_bytes() == legacy
        print(
            "PASS upgrade from actual 0005 fixture preserves legacy receipt/bytes and does not adopt historical uploads",
            flush=True,
        )
        admin = get_user_model().objects.create_superuser(
            "synthetic-reviewer", password="synthetic-password-only!"
        )
        import secrets

        token = secrets.token_urlsafe(32)
        t = ApiToken.objects.create(
            user_id=u.pk,
            label="Synthetic",
            digest=hashlib.sha256(token.encode()).hexdigest(),
        )
        t.buckets.add(1)
        cookies = {}
        s, h, b = request(8001, "/login/", cookies=cookies)
        assert s == 200
        csrf = SimpleCookie()
        csrf.load(h["Set-Cookie"])
        assert (
            csrf["wh_csrf_admin"]["secure"]
            and csrf["wh_csrf_admin"]["samesite"] == "Lax"
        )
        # Explicit wire client forwards Secure cookies over container-internal loopback only.
        # This is not a browser/TLS deployment test and does not alter application defaults.
        s, h, b = request(
            8001,
            "/login/",
            "POST",
            urlencode(
                {
                    "username": "synthetic-reviewer",
                    "password": "synthetic-password-only!",
                }
            ),
            {
                "Content-Type": "application/x-www-form-urlencoded",
                "X-CSRFToken": cookies["wh_csrf_admin"],
            },
            cookies,
        )
        assert s == 302, (s, b)
        jar = SimpleCookie()
        jar.load(h["Set-Cookie"])
        session = jar["wh_admin"]
        assert (
            session["secure"]
            and session["httponly"]
            and session["samesite"] == "Strict"
        )
        print(
            "PASS real Secure CSRF cookie and Secure HttpOnly Strict session cookie",
            flush=True,
        )
        s, h, b = request(8001, "/admin/reviewer/", cookies=cookies)
        assert s == 200
        s, h, b = request(
            8001, "/admin/reviewer/trash/settings/", "POST", b"", cookies=cookies
        )
        assert s == 403
        post(
            "/admin/reviewer/destinations/",
            {
                "destination_id": "films",
                "label": "Synthetic films",
                "enabled": "1",
                "revision": "0",
            },
            cookies,
        )
        post(
            "/admin/reviewer/trash/settings/",
            {"target_id": "trash", "enabled": "1", "days": "30", "revision": "0"},
            cookies,
        )
        records = []
        for action in ("approve", "trash-old", "trash-young"):
            payload = (
                b"SYNTHETIC NON-MEDIA QUALIFICATION " + action.encode() + b"\x00\xff\n"
            ) * 20000
            digest = hashlib.sha256(payload).hexdigest()
            auth = {
                "Authorization": "Bearer " + token,
                "Content-Type": "application/json",
            }
            s, h, b = request(
                8000,
                "/api/uploads",
                "POST",
                json.dumps(
                    {
                        "bucket_id": 1,
                        "name": action + ".bin",
                        "size": len(payload),
                        "sha256": digest,
                    }
                ),
                auth,
            )
            assert s == 201, (s, b)
            uid = json.loads(b)["id"]
            for offset in range(0, len(payload), settings.CHUNK_BYTES):
                chunk = payload[offset : offset + settings.CHUNK_BYTES]
                s, h, b = request(
                    8000,
                    f"/api/uploads/{uid}/chunk?offset={offset}",
                    "PUT",
                    chunk,
                    {
                        "Authorization": "Bearer " + token,
                        "Content-Type": "application/octet-stream",
                        "X-Chunk-SHA256": hashlib.sha256(chunk).hexdigest(),
                    },
                )
                assert s == 200, (s, b)
            s, h, b = request(
                8000,
                f"/api/uploads/{uid}/finish",
                "POST",
                b"",
                {"Authorization": "Bearer " + token},
            )
            assert s == 200, (s, b)
            receipt = json.loads(b)
            assert receipt["sha256"] == digest
            item = ReviewItem.objects.get(upload_id=uid)
            source = F / "archive/incoming/movies" / item.stored_name
            assert source.read_bytes() == payload
            snapshot = Upload.objects.values().get(pk=uid)
            if action == "approve":
                post(
                    f"/admin/reviewer/items/{uid}/destination/",
                    {"destination_id": "films", "revision": "0"},
                    cookies,
                )
                post(
                    f"/admin/reviewer/items/{uid}/approve/",
                    {
                        "destination_id": "films",
                        "revision": "1",
                        "preset_revision": "1",
                    },
                    cookies,
                )
                target = F / "curated" / item.stored_name
            else:
                post(
                    f"/admin/reviewer/items/{uid}/trash/",
                    {"target_id": "trash", "revision": "0", "policy_revision": "1"},
                    cookies,
                )
                target = F / "trash" / item.stored_name
            item.refresh_from_db()
            assert item.status == ("approved" if action == "approve" else "trashed")
            assert not source.exists() and target.read_bytes() == payload
            assert Upload.objects.values().get(pk=uid) == snapshot
            records.append((action, item, target, source, digest))
            print(
                "PASS actual HTTP intake and disposition",
                action,
                uid,
                len(payload),
                digest,
                flush=True,
            )
        # Age ONLY the explicitly owned synthetic disposition fixture; no clock/mock substitution.
        from datetime import timedelta

        old = ReviewDisposition.objects.get(item=records[1][1])
        aged = timezone.now() - timedelta(days=2)
        ReviewDisposition.objects.filter(pk=old.pk).update(
            committed=aged, finished=aged
        )
        print(
            "FIXTURE aged synthetic disposition committed/finished by two days; actual expiry uses real current time",
            flush=True,
        )
        call_command("expire_trash", verbosity=1)
        assert records[1][2].exists() and not TrashExpiry.objects.exists()
        post(
            "/admin/reviewer/trash/settings/",
            {"target_id": "trash", "enabled": "1", "days": "1", "revision": "1"},
            cookies,
        )
        assert TrashPolicy.objects.get().days == 1
        unknown = F / "trash/untracked-synthetic.bin"
        unknown.write_bytes(b"UNTRACKED SYNTHETIC PRESERVE\n")
        from io import StringIO

        dry = StringIO()
        call_command("expire_trash", dry_run=True, stdout=dry)
        print(dry.getvalue(), flush=True)
        assert (
            "eligible" in dry.getvalue()
            and not TrashExpiry.objects.exists()
            and records[1][2].exists()
        )
        from django.core.management import CommandError

        try:
            call_command("expire_trash", apply=True)
        except CommandError as e:
            print(
                "PASS unauthorized apply missing policy revision refused:",
                e,
                flush=True,
            )
        else:
            raise AssertionError("expiry authorization absent")
        call_command("expire_trash", apply=True, policy_revision=2)
        assert (
            not records[1][2].exists()
            and records[2][2].exists()
            and unknown.read_bytes() == b"UNTRACKED SYNTHETIC PRESERVE\n"
        )
        assert TrashExpiry.objects.get().phase == "purged"
        facts = {
            "files": [],
            "statuses": list(
                ReviewItem.objects.order_by("pk").values_list("status", flat=True)
            ),
        }
        for action, item, target, source, digest in records:
            facts["files"].extend(
                [
                    {
                        "path": str(target.relative_to(F)),
                        "exists": action != "trash-old",
                        "sha256": digest,
                    },
                    {
                        "path": str(source.relative_to(F)),
                        "exists": False,
                        "sha256": digest,
                    },
                ]
            )
        for p in (unknown, F / "archive/incoming/movies" / legacy_name):
            facts["files"].append(
                {
                    "path": str(p.relative_to(F)),
                    "exists": True,
                    "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
                }
            )
        (F / "facts.json").write_text(json.dumps(facts, indent=2) + "\n")
        verify_persisted()
        health(200)
        print(
            "PASS qualification behavior checks; TLS/browser/real storage/independent review not claimed",
            flush=True,
        )
finally:
    for p in procs:
        p.terminate()
    for p in procs:
        try:
            p.wait(timeout=20)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
