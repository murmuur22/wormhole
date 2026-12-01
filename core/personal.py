"""Managed, account-private directories inside the verified archive."""

import contextlib
import os
import re
import stat
import uuid

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import F
from django.http import JsonResponse
from django.views.decorators.http import require_POST

from core import storage as s
from core.http import api, payload
from core.models import PersonalAssignment, PersonalBucket, PersonalRoot, Vault

CONTAINER = ".wormhole-users"
MARKER = ".wormhole-root-id"
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def component(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value):
        raise s.Rejected("Expected one safe folder name (letters, digits, _ or -)")
    return value


def require_enabled():
    if not settings.VAULT_ENABLED:
        raise s.Rejected("Vault not enabled", 404)


@contextlib.contextmanager
def child(fd, name):
    opened = os.open(name, DIR_FLAGS, dir_fd=fd)
    try:
        yield opened
    finally:
        os.close(opened)


def namespace(vault):
    return "@user-" + vault.pk.hex


@contextlib.contextmanager
def root_directory(root):
    with s.directory(settings.ARCHIVE_ROOT) as archive:
        s.verify_archive(archive)
        with child(archive, CONTAINER) as parent, child(parent, component(root.folder)) as fd:
            source = os.open(MARKER, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            with os.fdopen(source, "rb") as marker:
                info = os.fstat(source)
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_nlink != 1
                    or marker.read(128) != identity(root)
                ):
                    raise s.Rejected("Personal root identity unavailable", 503)
            yield fd


def identity(root):
    # A matched archive+database backup must survive relocation to a new inode.
    # Like the archive marker, this nonce identifies trusted operator storage;
    # it is not protection against an operator copying markers independently.
    return f"{root.identity.hex}\n".encode("ascii")


def provision_bucket(owner, folder, *, new):
    if new:
        # Never adopt an untracked pre-existing folder.
        os.mkdir(folder, 0o700, dir_fd=owner)
    with child(owner, folder) as dest:
        try:
            os.fsync(dest)
            os.fsync(owner)
        except OSError:
            if new:
                # The assignment has not been written or committed yet. Only
                # remove this call's still-empty directory; preserve any
                # replacement or uncertain entry for offline reconciliation.
                try:
                    observed = os.stat(folder, dir_fd=owner, follow_symlinks=False)
                    if os.path.samestat(observed, os.fstat(dest)):
                        os.rmdir(folder, dir_fd=owner)
                        os.fsync(owner)
                except OSError:
                    pass
            raise


def ensure_vault(user, root, fd):
    vault = Vault.objects.filter(user=user).first()
    if vault:
        if vault.personal_root_id != root.pk:
            raise s.Rejected("Conflicting vault mapping", 503)
    else:
        vault = Vault.objects.create(user=user, personal_root=root)
        os.mkdir(namespace(vault), 0o700, dir_fd=fd)
        os.fsync(fd)
    return vault


@contextlib.contextmanager
def vault_directory(vault, folder):
    with root_directory(vault.personal_root) as root, child(root, namespace(vault)) as owner:
        if folder:
            with child(owner, component(folder)) as fd:
                yield fd
        else:
            yield owner


def assignments(user_id):
    return PersonalAssignment.objects.filter(user_id=user_id)


def write_assignment(user_id, folder):
    assignment = assignments(user_id).filter(bucket__folder=folder, active=True).first()
    if not assignment:
        raise s.Rejected("Personal bucket not assigned", 403)
    return assignment


def authorize_write(upload):
    if upload.vault.personal_root_id and upload.vault_path:
        assignment = write_assignment(upload.user_id, upload.vault_path)
        if assignment.generation != upload.personal_generation:
            raise s.Rejected("Personal bucket assignment changed", 403)


def admin_state():
    if not settings.VAULT_ENABLED:
        return None
    return {
        "root": PersonalRoot.objects.values_list("folder", flat=True).first(),
        "buckets": list(PersonalBucket.objects.order_by("folder_key").values("id", "folder")),
        "assignments": list(
            PersonalAssignment.objects.filter(active=True).values("user_id", "bucket_id")
        ),
    }


@require_POST
@api(admin=True)
def activate(request):
    require_enabled()
    folder = component(payload(request)["folder"])
    # The same flock guards ordinary vault reservation/creation in storage.begin.
    with s.upload_lock(), transaction.atomic():
        if PersonalRoot.objects.exists():
            raise s.Rejected("Personal root is already configured and cannot be changed", 409)
        if Vault.objects.exists():
            raise s.Rejected("Existing vaults prevent personal root activation", 409)
        root = PersonalRoot(folder=folder)
        with s.directory(settings.ARCHIVE_ROOT) as archive:
            s.verify_archive(archive)
            parent = s.open_archive_child(archive, CONTAINER, 0o700)
            try:
                try:
                    os.mkdir(folder, 0o700, dir_fd=parent)
                except FileExistsError:
                    raise s.Rejected("Personal root already exists; cannot adopt it", 409) from None
                with child(parent, folder) as fd:
                    marker = os.open(
                        MARKER, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                        0o600, dir_fd=fd,
                    )
                    with os.fdopen(marker, "wb") as file:
                        file.write(identity(root))
                        file.flush()
                        os.fsync(file.fileno())
                    os.fsync(fd)
                os.fsync(parent)
            finally:
                os.close(parent)
        # On ambiguous failure preserve the on-disk directory; never adopt it.
        root.save(force_insert=True)
    return JsonResponse({"root": folder}, status=201)


@require_POST
@api(admin=True)
def create_bucket(request):
    require_enabled()
    folder = component(payload(request)["folder"])
    root = PersonalRoot.objects.first()
    if not root:
        raise s.Rejected("Configure a personal root first", 409)
    with root_directory(root):
        try:
            with transaction.atomic():
                bucket = PersonalBucket.objects.create(folder=folder, folder_key=folder.lower())
        except IntegrityError:
            raise s.Rejected("Personal bucket name already exists", 409) from None
    return JsonResponse({"id": bucket.pk}, status=201)


@require_POST
@api(admin=True)
def change_assignment(request):
    require_enabled()
    data = payload(request)
    user_id, bucket_id, allowed = data["user_id"], data["bucket_id"], data["allowed"]
    if type(user_id) is not int or type(bucket_id) is not int or type(allowed) is not bool:
        raise s.Rejected("Invalid assignment")
    with s.upload_lock(), transaction.atomic():
        # Acquire the DB writer fence before reading authority. Finalization
        # rechecks the same assignment under its own writer fence after copying.
        if not PersonalRoot.objects.filter(pk=1).update(folder=F("folder")):
            raise s.Rejected("Configure a personal root first", 409)
        root = PersonalRoot.objects.get(pk=1)
        user = get_user_model().objects.filter(pk=user_id).first()
        bucket = PersonalBucket.objects.filter(pk=bucket_id).first()
        if not user or not bucket or (allowed and not user.is_active):
            raise s.Rejected("Unknown bucket or unavailable account")
        assignment = assignments(user_id).filter(bucket=bucket).first()
        if allowed:
            with root_directory(root) as fd:
                vault = ensure_vault(user, root, fd)
                with child(fd, namespace(vault)) as owner:
                    provision_bucket(owner, component(bucket.folder), new=assignment is None)
            if assignment is None:
                PersonalAssignment.objects.create(user=user, bucket=bucket)
            elif not assignment.active:
                assignment.active = True
                assignment.save(update_fields=["active"])
        elif assignment and assignment.active:
            assignment.active = False
            assignment.generation = uuid.uuid4()
            assignment.save(update_fields=["active", "generation"])
    return JsonResponse({"ok": True})
