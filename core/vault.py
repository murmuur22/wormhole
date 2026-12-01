"""Owner-only, opt-in vaults. Never discover/adopt archive files by enumeration."""

import contextlib
import os
import re
import stat

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db.models import Sum
from django.http import FileResponse, JsonResponse
from django.views.decorators.http import require_GET, require_POST

from core import personal
from core import storage as s
from core.http import api, payload
from core.models import PersonalRoot, Upload, Vault


CHARGED_STATES = ["pending", "finalizing", "reconcile", "complete"]


def authorize(user_id, token_id=None):
    if not settings.VAULT_ENABLED:
        raise s.Rejected("Vault not enabled", 404)
    if token_id:
        raise s.Rejected("Tokens have no vault authority", 403)
    if not get_user_model().objects.filter(pk=user_id, is_active=True).exists():
        raise s.Rejected("Account disabled", 403)


def relative_path(value):
    if (
        not isinstance(value, str)
        or len(value) > 400
        or (
            value
            and not re.fullmatch(
                r"[A-Za-z0-9_-]{1,64}(?:/[A-Za-z0-9_-]{1,64}){0,14}", value
            )
        )
    ):
        raise s.Rejected("Invalid relative folder")
    return value


def root_name(vault):
    # Leading dot is forbidden in every legacy bucket mapping. UUID, not username,
    # is the storage identity. Hex components also distinguish case on macOS.
    return ".wormhole-vault-" + vault.pk.hex


@contextlib.contextmanager
def vault_directory(vault, folder="", create=False):
    relative_path(folder)
    if vault.personal_root_id:
        with personal.vault_directory(vault, folder) as fd:
            yield fd
        return
    with s.directory(settings.ARCHIVE_ROOT) as root:
        s.verify_archive(root)
        fd = os.open(
            root_name(vault), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root
        )
        try:
            if create:
                # Also sync the namespace entry for previously provisioned vaults.
                os.fsync(root)
            for part in folder.split("/") if folder else []:
                name = "d-" + part.encode("ascii").hex()
                if create:
                    child = s.open_archive_child(fd, name, 0o700)
                else:
                    child = os.open(
                        name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd
                    )
                os.close(fd)
                fd = child
            yield fd
        finally:
            os.close(fd)


def reserve(user, token, data, size):
    """Called only under storage's admission flock AND database transaction.

    The Upload row is the reservation. Completion keeps the charge; cancellation
    and expiry release it. Uncertain publications remain charged until reconciled.
    """
    authorize(user.pk, token.pk if token else None)
    folder = relative_path(data.get("folder", ""))
    used = (
        Upload.objects.filter(vault__user=user, state__in=CHARGED_STATES).aggregate(
            total=Sum("size")
        )["total"]
        or 0
    )
    if used + size > settings.VAULT_QUOTA_BYTES:
        raise s.Rejected("Vault quota exceeded", 413)
    root = PersonalRoot.objects.first()
    if root:
        generation = None
        if folder:
            personal.component(folder)
            generation = personal.write_assignment(user.pk, folder).generation
        with personal.root_directory(root) as fd:
            vault = personal.ensure_vault(user, root, fd)
        with vault_directory(vault, folder):
            pass
        return vault, folder, generation
    vault = Vault.objects.filter(user=user).first()
    if vault is None:
        defaults = settings.VAULT_DEFAULT_FOLDERS
        if not isinstance(defaults, list) or len(defaults) > 100:
            raise s.Rejected("Invalid default folder configuration", 503)
        defaults = [relative_path(item) for item in defaults]
        vault = Vault.objects.create(user=user, folders=defaults)
        with s.directory(settings.ARCHIVE_ROOT) as root:
            s.verify_archive(root)
            # Exclusive creation: an arbitrary preexisting directory is NOT ours.
            os.mkdir(root_name(vault), 0o700, dir_fd=root)
            os.fsync(root)
        for default in defaults:
            with vault_directory(vault, default, create=True):
                pass
    return vault, folder, None


@require_POST
@api()
def begin(request):
    return JsonResponse(
        s.begin(request.user, request.api_token, payload(request), vault=True),
        status=201,
    )


@require_GET
@api()
def tree(request):
    authorize(request.user.pk, request.api_token.pk if request.api_token else None)
    if request.GET:
        raise s.Rejected("Owner-only tree accepts no selectors")
    vault = Vault.objects.filter(user=request.user).first()
    files, folders, charged = [], set(), 0
    root = PersonalRoot.objects.first()
    destinations = []
    if root:
        with personal.root_directory(root):
            pass
        destinations = sorted(
            personal.assignments(request.user.pk).filter(active=True)
            .values_list("bucket__folder", flat=True)
        )
        folders.update(destinations)
    if vault:
        folders.update(vault.folders)
        for upload in Upload.objects.filter(
            vault=vault, user=request.user, state__in=CHARGED_STATES
        ).order_by("created", "id"):
            charged += upload.size
            if upload.state != "complete":
                continue
            parts = upload.vault_path.split("/") if upload.vault_path else []
            folders.update("/".join(parts[:i]) for i in range(1, len(parts) + 1))
            files.append({**s.receipt(upload), "folder": upload.vault_path})
    response = JsonResponse(
        {
            "namespace": "@user-" + vault.pk.hex if vault else None,
            "folders": sorted(folders),
            "files": files,
            **({"destinations": destinations, "root": root.folder} if root else {}),
            "charged_bytes": charged,
            "quota_bytes": settings.VAULT_QUOTA_BYTES,
        }
    )
    response["Cache-Control"] = "private, no-store"
    return response


@require_GET
@api()
def download(request, upload_id):
    authorize(request.user.pk, request.api_token.pk if request.api_token else None)
    upload = (
        Upload.objects.select_related("vault")
        .filter(
            pk=upload_id,
            user=request.user,
            vault__user=request.user,
            state="complete",
        )
        .first()
    )
    if upload is None:
        raise s.Rejected("File not found", 404)
    if not re.fullmatch(r"[0-9a-f-]{36}-[A-Za-z0-9._-]{1,180}", upload.stored_name):
        raise s.Rejected("Invalid vault mapping", 503)
    with vault_directory(upload.vault, upload.vault_path) as fd:
        source = os.open(
            upload.stored_name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd
        )
        file = os.fdopen(source, "rb")
        info = os.fstat(source)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_size != upload.size
        ):
            file.close()
            raise s.Rejected("Vault storage invalid", 503)
    response = FileResponse(
        file,
        as_attachment=True,
        filename=upload.original_name,
        content_type="application/octet-stream",
    )
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response
