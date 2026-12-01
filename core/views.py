import tomllib
from pathlib import Path
from django.http import JsonResponse
from core.http import api
from core.models import Bucket
from django.views.decorators.http import require_GET
from django.contrib.auth.decorators import login_required, user_passes_test
from django.shortcuts import render
from django.http import FileResponse, Http404

VERSION = tomllib.loads(
    (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text()
)["project"]["version"]
SCHEMA_VERSION = 3


def health(request):
    from django.conf import settings
    from django.db import DatabaseError
    from core.personal import root_directory
    from core.storage import verify_archive, Rejected
    from core.models import (
        DestinationPreset, PersonalAssignment, PersonalBucket, PersonalRoot,
        ReviewItem, ReviewDisposition, TrashPolicy, TrashExpiry, Upload, Vault,
    )

    try:
        verify_archive()
        # Probe additive schema too: old-schema startup must not claim health.
        ReviewItem.objects.first()
        DestinationPreset.objects.first()
        ReviewDisposition.objects.first()
        TrashPolicy.objects.first()
        TrashExpiry.objects.first()
        Upload.objects.values("vault_id", "vault_path", "personal_generation").first()
        Vault.objects.values("personal_root_id").first()
        personal_root = PersonalRoot.objects.first()
        PersonalBucket.objects.values("folder", "folder_key").first()
        PersonalAssignment.objects.values("user_id", "bucket_id", "active", "generation").first()
        if settings.VAULT_ENABLED and personal_root is not None:
            with root_directory(personal_root):
                pass
    except (OSError, Rejected, DatabaseError):
        return JsonResponse(
            {
                "status": "unavailable",
                "version": VERSION,
                "schema": SCHEMA_VERSION,
                "surface": settings.SURFACE,
            },
            status=503,
        )
    return JsonResponse(
        {"status": "ok", "version": VERSION, "schema": SCHEMA_VERSION, "surface": settings.SURFACE}
    )


@login_required(login_url="/login/")
def portal(request):
    from django.conf import settings

    return render(request, "portal.html", {"vault_enabled": settings.VAULT_ENABLED})


@user_passes_test(
    lambda user: user.is_active and user.is_superuser, login_url="/login/"
)
def dashboard(request):
    return render(request, "admin.html")


def asset(request, name):
    allowed = {
        "app.css",
        "forms.css",
        "portal.js",
        "admin.js",
        "reviewer.css",
        "vendor/three.module.js",
        "vendor/three.core.js",
        "vendor/THREE-LICENSE.txt",
    }
    if name not in allowed:
        raise Http404
    mime = (
        "text/css"
        if name.endswith(".css")
        else "text/javascript"
        if name.endswith(".js")
        else "text/plain"
    )
    return FileResponse(
        (Path(__file__).resolve().parent.parent / "static" / name).open("rb"),
        content_type=mime,
    )


@require_GET
@api()
def buckets(request):
    visible = (
        Bucket.objects.filter(grant__user=request.user)
        .select_related("parent")
        .order_by("id")
    )
    if getattr(request, "api_token", None):
        visible = visible.filter(apitoken=request.api_token)
    return JsonResponse({"buckets": [{"id": b.pk, "name": b.label()} for b in visible]})
