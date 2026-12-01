"""Bounded same-filesystem reviewer disposition; interrupted attempts never retry.

Requires operator-pinned directory chains and exclusive namespace/content writers.
No path enrollment, mkdir, recursive removal, cross-device fallback or compensation.
"""
import contextlib
import fcntl
import hashlib
import os
from pathlib import Path
import re
import stat
import time
from uuid import uuid4

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from core.models import DestinationPreset, ReviewDisposition, ReviewItem
from core.storage import Rejected, verify_archive, directory


def checkpoint(point):
    """Fault-injection seam. Production deliberately does nothing."""


@contextlib.contextmanager
def reviewer_lock():
    """Stable local-state lock, separate from legacy/private upload ownership."""
    with directory(settings.STATE_DIR) as state:
        fd = os.open("reviewer.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                     0o600, dir_fd=state)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise Rejected("Reviewer lock unavailable", 503)
            deadline = time.monotonic() + 5
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise Rejected("Reviewer busy; reload later", 503)
                    time.sleep(0.02)
            yield
        finally:
            os.close(fd)


def identity(info):
    return [info.st_dev, info.st_ino]


def file_identity(info):
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


@contextlib.contextmanager
def pinned_directory(path, enrollment):
    if (not isinstance(enrollment, dict) or set(enrollment) != {"path", "chain"}
            or enrollment["path"] != str(path) or not path.is_absolute()
            or str(path) != os.path.normpath(str(path))):
        raise Rejected("Storage enrollment unavailable", 503)
    chain = enrollment["chain"]
    if (not isinstance(chain, list) or len(chain) != len(path.parts)
            or any(not isinstance(pair, list) or len(pair) != 2
                   or any(type(n) is not int or n < 0 for n in pair) for pair in chain)):
        raise Rejected("Storage identity unavailable", 503)
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if identity(os.fstat(fd)) != chain[0]:
            raise Rejected("Storage namespace changed", 503)
        for index, part in enumerate(path.parts[1:], 1):
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
            if identity(os.fstat(fd)) != chain[index]:
                raise Rejected("Storage namespace changed", 503)
        # Enrollment is not permission elevation; writable untrusted directories
        # must be fixed by the operator, not chmodded by an HTTP route.
        if os.fstat(fd).st_mode & stat.S_IWOTH:
            raise Rejected("Untrusted storage permissions", 503)
        yield fd
    finally:
        os.close(fd)


def receipt_item(upload_id):
    item = ReviewItem.objects.select_related("upload", "intake").filter(upload_id=upload_id).first()
    if item is None:
        raise Rejected("Review receipt unavailable", 409)
    upload = item.upload
    if (item.intake_id != settings.REVIEWER_INTAKE_BUCKET_ID or upload.bucket_id != item.intake_id
            or upload.vault_id is not None or upload.state != "complete"
            or any(getattr(item, key) != getattr(upload, key)
                   for key in ("stored_name", "original_name", "size", "sha256"))
            or item.received != upload.completed
            or item.stored_name != str(upload.pk) + "-" + re.sub(r"[^a-zA-Z0-9._-]", "_", item.original_name)[:180]
            or not 1 <= len(item.stored_name) <= 255
            or any(ord(c) < 32 or c in "/\\" for c in item.stored_name)
            or not re.fullmatch("[0-9a-f]{64}", item.sha256)
            or not 0 <= item.size <= settings.MAX_FILE_BYTES):
        raise Rejected("Review receipt no longer eligible", 409)
    return item


def intake_path(item):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}(?:/[a-zA-Z0-9_-]{1,64}){0,14}", item.intake.folder):
        raise Rejected("Intake mapping unavailable", 503)
    return settings.ARCHIVE_ROOT / item.intake.folder


@contextlib.contextmanager
def source_directory(item):
    if not settings.REVIEWER_EXCLUSIVE_WRITER or not isinstance(settings.REVIEWER_STORAGE_PINS, dict):
        raise Rejected("Operator storage qualification required", 503)
    with directory(settings.ARCHIVE_ROOT) as archive:
        verify_archive(archive)
    with pinned_directory(intake_path(item), settings.REVIEWER_STORAGE_PINS.get("intake")) as source:
        yield source


@contextlib.contextmanager
def roots(item, key):
    if key not in settings.REVIEWER_DESTINATIONS:
        raise Rejected("Destination unavailable", 409)
    target_path = Path(settings.REVIEWER_DESTINATIONS[key])
    source_path = intake_path(item)
    if (source_path == target_path or source_path in target_path.parents
            or target_path in source_path.parents):
        raise Rejected("Storage roots must be distinct and disjoint", 503)
    pins = settings.REVIEWER_STORAGE_PINS
    destinations = pins.get("destinations", {}) if isinstance(pins, dict) else {}
    if not isinstance(destinations, dict):
        raise Rejected("Storage enrollment unavailable", 503)
    with source_directory(item) as source, pinned_directory(target_path, destinations.get(key)) as target:
        src, dst = os.fstat(source), os.fstat(target)
        # A physical alias or a bind-mounted overlapping namespace is also unsafe.
        if (identity(src) in destinations[key]["chain"]
                or identity(dst) in pins["intake"]["chain"] or src.st_dev != dst.st_dev):
            raise Rejected("Distinct same-filesystem storage required", 503)
        yield source, target


def revalidate_roots(item, key, source, target):
    with roots(item, key) as (current_source, current_target):
        if (identity(os.fstat(source)) != identity(os.fstat(current_source))
                or identity(os.fstat(target)) != identity(os.fstat(current_target))):
            raise Rejected("Storage namespace changed", 503)


def open_regular(root, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=root)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        os.close(fd)
        raise Rejected("Receipt storage is not an exclusive regular file", 409)
    return os.fdopen(fd, "rb")


def verify_bytes(file, item):
    before = file_identity(os.fstat(file.fileno()))
    if before[2] != item.size:
        raise Rejected("Receipt size changed", 409)
    file.seek(0)
    digest, remaining = hashlib.sha256(), item.size
    while remaining:
        block = file.read(min(1024 * 1024, remaining))
        if not block:
            raise Rejected("Receipt bytes truncated", 409)
        digest.update(block)
        remaining -= len(block)
    if (file.read(1) or digest.hexdigest() != item.sha256
            or file_identity(os.fstat(file.fileno())) != before):
        raise Rejected("Receipt bytes changed", 409)
    file.seek(0)
    return before


def verify_entry(root, name, expected):
    info = os.stat(name, dir_fd=root, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or file_identity(info) != expected or info.st_nlink != 1:
        raise Rejected("Storage entry replaced or changed", 409)


def authority(actor_id, upload_id, key, revision, preset_revision, status):
    if not get_user_model().objects.filter(pk=actor_id, is_active=True, is_superuser=True).exists():
        raise Rejected("Administrator authority changed", 403)
    item = receipt_item(upload_id)
    if (item.status != status or item.destination_id != key or item.destination_revision != revision
            or key not in settings.REVIEWER_DESTINATIONS
            or not DestinationPreset.objects.filter(pk=key, enabled=True, revision=preset_revision).exists()):
        raise Rejected("Review state changed; reload. Interrupted attempts require operator reconciliation", 409)
    return item


def approve(actor_id, upload_id, key, revision, preset_revision):
    return dispose(actor_id, upload_id, key, revision, preset_revision)


def dispose(actor_id, upload_id, key, revision, preset_revision, *, control=None):
    if control is None:
        control = ApproveControl()
    # Local seams share the algorithm without sharing action authority.
    authority = control.authority
    roots = control.roots
    revalidate_roots = control.revalidate
    moving, pending, complete = control.states
    # One narrow writer per reviewer namespace, across both application processes.
    # Never share the per-upload receipt's legacy lifecycle state or retry logic.
    with reviewer_lock(), contextlib.ExitStack() as stack:
        item = authority(actor_id, upload_id, key, revision, preset_revision, "awaiting")
        if ReviewDisposition.objects.filter(item=item).exists():
            raise Rejected("Attempt already exists; operator reconciliation required", 409)
        source, target = stack.enter_context(roots(item, key))
        source_file = stack.enter_context(open_regular(source, item.stored_name))
        source_id = verify_bytes(source_file, item)
        verify_entry(source, item.stored_name, source_id)
        try:
            os.stat(item.stored_name, dir_fd=target, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise Rejected("Destination already exists", 409)
        # Durable intent BEFORE touching destination storage. No retry, even if
        # the connection cannot tell whether this transaction committed.
        with transaction.atomic(durable=True):
            item = authority(actor_id, upload_id, key, revision, preset_revision, "awaiting")
            if not ReviewItem.objects.filter(pk=item.pk, status="awaiting", destination_revision=revision).update(status=moving):
                raise Rejected("Concurrent review action", 409)
            journal = ReviewDisposition.objects.create(
                item=item, actor_id=actor_id, destination_id=key, preset_revision=preset_revision,
                source_revision=revision, target_name=item.stored_name,
                temporary_name=".review-" + uuid4().hex, source_identity=source_id,
                action=control.action, target_pin=control.pin,
            )
        checkpoint("reserved")
        revalidate_roots(item, key, source, target)
        stage = os.open(journal.temporary_name, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                        0o600, dir_fd=target)
        with os.fdopen(stage, "w+b") as staged:
            remaining = item.size
            while remaining:
                block = source_file.read(min(1024 * 1024, remaining))
                if not block:
                    raise Rejected("Receipt bytes truncated", 409)
                staged.write(block)
                remaining -= len(block)
            staged.flush()
            os.fsync(staged.fileno())
            verify_bytes(staged, item)
            if verify_bytes(source_file, item) != source_id:
                raise Rejected("Receipt source changed", 409)
            stage_id = file_identity(os.fstat(staged.fileno()))
            os.fsync(target)
            checkpoint("staged")
            with transaction.atomic(durable=True):
                # Acquire the SQLite writer before reading live authority, so
                # even non-reviewer account writers cannot revoke mid-publication.
                if not ReviewDisposition.objects.filter(pk=journal.pk, phase="reserved").update(phase="reserved"):
                    raise Rejected("Disposition state changed", 409)
                item = authority(actor_id, upload_id, key, revision, preset_revision, moving)
                revalidate_roots(item, key, source, target)
                verify_entry(source, item.stored_name, source_id)
                verify_entry(target, journal.temporary_name, stage_id)
                os.link(journal.temporary_name, item.stored_name, src_dir_fd=target,
                        dst_dir_fd=target, follow_symlinks=False)
                os.fsync(target)
                checkpoint("published")
                revalidate_roots(item, key, source, target)
                # Only our own temporary link; intake still untouched.
                linked = os.stat(item.stored_name, dir_fd=target, follow_symlinks=False)
                if identity(linked) != identity(os.fstat(staged.fileno())) or linked.st_nlink != 2:
                    raise Rejected("Published entry changed", 409)
                os.unlink(journal.temporary_name, dir_fd=target)
                os.fsync(target)
                published_id = file_identity(os.fstat(staged.fileno()))
                verify_entry(target, item.stored_name, published_id)
                journal.phase, journal.staged_identity, journal.committed = "committed", published_id, timezone.now()
                journal.save(update_fields=["phase", "staged_identity", "committed"])
                ReviewItem.objects.filter(pk=item.pk, status=moving).update(status=pending)
        # COMMIT acknowledgement is mandatory. Exceptions above never reach any
        # intake unlink, even if commit really succeeded before the exception.
        checkpoint("committed")
        item = authority(actor_id, upload_id, key, revision, preset_revision, pending)
        persisted = ReviewDisposition.objects.get(pk=journal.pk)
        if (persisted.phase != "committed" or persisted.staged_identity != published_id
                or persisted.source_identity != source_id):
            raise Rejected("Disposition acknowledgement uncertain", 409)
        with open_regular(target, item.stored_name) as published:
            if verify_bytes(published, item) != published_id or verify_bytes(source_file, item) != source_id:
                raise Rejected("Committed bytes changed", 409)
            os.fsync(published.fileno())
        checkpoint("before_unlink")
        with transaction.atomic(durable=True):
            if not ReviewDisposition.objects.filter(pk=journal.pk, phase="committed").update(phase="committed"):
                raise Rejected("Disposition state changed", 409)
            item = authority(actor_id, upload_id, key, revision, preset_revision, pending)
            revalidate_roots(item, key, source, target)
            verify_entry(target, item.stored_name, published_id)
            verify_entry(source, item.stored_name, source_id)
            os.unlink(item.stored_name, dir_fd=source)
            os.fsync(source)
            checkpoint("removed")
            revalidate_roots(item, key, source, target)
            verify_entry(target, item.stored_name, published_id)
            if not ReviewDisposition.objects.filter(pk=journal.pk, phase="committed").update(phase="complete", finished=timezone.now()):
                raise Rejected("Disposition state changed", 409)
            if not ReviewItem.objects.filter(pk=item.pk, status=pending).update(status=complete):
                raise Rejected("Disposition state changed", 409)


class ApproveControl:
    action = "approve"
    pin = {}
    states = ("moving", "approved_pending_cleanup", "approved")
    authority = staticmethod(authority)
    roots = staticmethod(roots)
    revalidate = staticmethod(revalidate_roots)
