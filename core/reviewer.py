"""Administrator reviewer workspace and explicitly gated disposition."""
from functools import wraps
from uuid import UUID

from django.conf import settings
from django.contrib.auth.views import redirect_to_login
from django.http import Http404, HttpResponseForbidden, HttpResponseBadRequest, HttpResponse, FileResponse
from django.shortcuts import render, redirect
from django.views.decorators.http import require_GET, require_POST
from django.db import transaction, IntegrityError, DatabaseError

from core.models import Bucket, ReviewItem, DestinationPreset, TrashPolicy, ReviewDisposition
from core.destinations import form_values, valid_label


def reviewer_required(view):
    """Separate policy seam: currently active Wormhole administrators only."""
    @wraps(view)
    def guarded(request, *args, **kwargs):
        # Never treat an agent credential as reviewer authority, even alongside
        # an otherwise valid browser session.
        if request.headers.get("Authorization"):
            return HttpResponseForbidden("Reviewer requires a browser session")
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path(), "/login/")
        if not (request.user.is_active and request.user.is_superuser):
            return HttpResponseForbidden("Reviewer administrator access required")
        return view(request, *args, **kwargs)
    return guarded


def enroll(upload):
    """Called inside finalization's publication transaction; retries don't enroll."""
    if (
        settings.REVIEWER_INTAKE_BUCKET_ID is not None
        and upload.bucket_id == settings.REVIEWER_INTAKE_BUCKET_ID
        and upload.vault_id is None
        and upload.state == "complete"
    ):
        ReviewItem.objects.create(
            upload=upload, intake_id=upload.bucket_id,
            original_name=upload.original_name, stored_name=upload.stored_name,
            size=upload.size, sha256=upload.sha256, received=upload.completed,
        )


@reviewer_required
@require_GET
def workspace(request):
    intake = Bucket.objects.filter(pk=settings.REVIEWER_INTAKE_BUCKET_ID).first()
    items = ReviewItem.objects.select_related("upload__user").filter(
        intake=intake, upload__bucket=intake, upload__vault__isnull=True,
        upload__state="complete", status="awaiting",
    ).order_by("received", "pk") if intake else ReviewItem.objects.none()
    # Bounded page, oldest first, with an explicit count and navigation.
    from django.core.paginator import Paginator

    page = Paginator(items, 50).get_page(request.GET.get("page"))
    selected = None
    if "item" in request.GET:
        try:
            uid = UUID(request.GET["item"])
        except (ValueError, AttributeError):
            raise Http404("Unknown review item") from None
        selected = items.filter(upload_id=uid).first()
        if selected is None:
            raise Http404("Unknown review item")
    elif page.object_list:
        selected = page.object_list[0]
    policy = TrashPolicy.objects.filter(pk=1).first()
    trashed = list(ReviewDisposition.objects.select_related("item").filter(
        action="trash", phase="complete", item__status="trashed", finished__isnull=False,
    ).order_by("-finished")[:50])
    from core.trash import eligible_at
    for journal in trashed:
        journal.eligible = eligible_at(journal, policy) if policy else None
    saved = {preset.pk: preset for preset in DestinationPreset.objects.all()}
    presets = [saved.get(key) or DestinationPreset(id=key, label=key, revision=0)
               for key in settings.REVIEWER_DESTINATIONS]
    available = [preset for preset in presets if preset.enabled]
    destination_label = "Not selected"
    selected_preset = None
    if selected and selected.destination_id:
        preset = saved.get(selected.destination_id)
        selected_preset = preset
        label = preset.label if preset else selected.destination_id
        destination_label = f"{label} ({selected.destination_id})"
        if selected.destination_id not in settings.REVIEWER_DESTINATIONS or not preset or not preset.enabled:
            destination_label = "Unavailable: " + destination_label
    return render(request, "reviewer.html", {
        "queue": page.object_list, "page": page, "selected": selected, "intake": intake,
        "presets": presets, "destinations": available, "destination_label": destination_label,
        "selected_preset": selected_preset,
        "trash_policy": policy, "trashed": trashed,
        "can_approve": bool(selected and selected_preset and selected_preset.enabled
                            and selected.destination_id in settings.REVIEWER_DESTINATIONS),
        "stopped": ReviewItem.objects.select_related("disposition").filter(
            intake=intake, upload__bucket=intake, upload__vault__isnull=True,
            upload__state="complete", status__in=["moving", "approved_pending_cleanup", "trashing", "trash_pending_cleanup"],
            disposition__isnull=False,
        ).order_by("pk")[:50],
        "recent": ReviewItem.objects.select_related("disposition").filter(
            intake=intake, upload__bucket=intake, upload__vault__isnull=True,
            upload__state="complete", status="approved", disposition__phase="complete",
        ).order_by("-pk")[:20],
    })


def administrator_required(view):
    """Preset configuration stays administrator-only if reviewer policy expands."""
    @wraps(view)
    def guarded(request, *args, **kwargs):
        if not (request.user.is_authenticated and request.user.is_active and request.user.is_superuser):
            return HttpResponseForbidden("Administrator access required")
        return view(request, *args, **kwargs)
    return reviewer_required(guarded)


def reviewer_writer(view):
    """Fence metadata/selection writers against an in-flight disposition."""
    @wraps(view)
    def guarded(request, *args, **kwargs):
        from core.disposition import reviewer_lock
        from core.storage import Rejected
        try:
            with reviewer_lock():
                return view(request, *args, **kwargs)
        except Rejected as exc:
            return HttpResponse(exc.message, status=exc.status)
        except OSError:
            return HttpResponse("Reviewer lock unavailable", status=503)
    return guarded


@administrator_required
@require_POST
@reviewer_writer
def configure_destination(request):
    try:
        data = form_values(request, {"destination_id", "label", "enabled", "revision", "csrfmiddlewaretoken"}
                           if "csrfmiddlewaretoken" in request.POST else
                           {"destination_id", "label", "enabled", "revision"})
        key = data["destination_id"]
        if key not in settings.REVIEWER_DESTINATIONS or not valid_label(data["label"]) or data["enabled"] not in {"0", "1"}:
            raise ValueError("Invalid destination metadata")
    except ValueError:
        return HttpResponseBadRequest("Invalid destination metadata")
    with transaction.atomic():
        values = {"label": data["label"], "enabled": data["enabled"] == "1"}
        revision = int(data["revision"])
        if revision == 0:
            try:
                with transaction.atomic():
                    DestinationPreset.objects.create(id=key, **values)
            except IntegrityError:
                return HttpResponse("Settings changed; reload before saving", status=409)
        elif not DestinationPreset.objects.filter(pk=key, revision=revision).update(**values, revision=revision + 1):
            return HttpResponse("Settings changed; reload before saving", status=409)
    return redirect("/admin/reviewer/")


@administrator_required
@require_POST
@reviewer_writer
def configure_trash(request):
    from core.storage import Rejected
    from core.trash import qualified_pin
    try:
        fields = {"revision", "enabled", "days", "target_id"}
        if "csrfmiddlewaretoken" in request.POST:
            fields.add("csrfmiddlewaretoken")
        data = form_values(request, fields)
        if (data["target_id"] != "trash" or data["enabled"] not in {"0", "1"}
                or not data["days"].isascii() or not data["days"].isdigit()
                or len(data["days"]) > 4 or not 1 <= int(data["days"]) <= 3650):
            raise ValueError("Invalid Trash policy")
        enabled, revision = data["enabled"] == "1", int(data["revision"])
        pin = qualified_pin() if enabled else None
        with transaction.atomic(durable=True):
            policy = TrashPolicy.objects.filter(pk=1).first()
            if (policy is None and revision != 0) or (policy is not None and policy.revision != revision):
                return HttpResponse("Trash settings changed; reload", status=409)
            if policy is not None and pin and policy.target_pin and policy.target_pin != pin:
                return HttpResponse("Stored Trash identity cannot be rebound; preserve content", status=409)
            if policy is None:
                TrashPolicy.objects.create(id=1, enabled=enabled, days=int(data["days"]), target_pin=pin or {})
            else:
                policy.enabled, policy.days = enabled, int(data["days"])
                policy.revision += 1
                if pin:
                    policy.target_pin = pin
                policy.save()
    except ValueError:
        return HttpResponseBadRequest("Invalid Trash settings")
    except Rejected as exc:
        return HttpResponse(exc.message, status=exc.status)
    except (OSError, DatabaseError):
        return HttpResponse("Trash settings unavailable; reload", status=409)
    return redirect("/admin/reviewer/")


@administrator_required
@require_POST
def trash_item(request, upload_id):
    from core.disposition import dispose
    from core.storage import Rejected
    from core.trash import TrashControl
    try:
        fields = {"revision", "policy_revision", "target_id"}
        if "csrfmiddlewaretoken" in request.POST:
            fields.add("csrfmiddlewaretoken")
        data = form_values(request, fields)
        if (data["target_id"] != "trash" or not data["policy_revision"].isascii()
                or not data["policy_revision"].isdigit() or len(data["policy_revision"]) > 10):
            raise ValueError("Invalid Trash action")
        dispose(request.user.pk, upload_id, "trash", int(data["revision"]),
                int(data["policy_revision"]), control=TrashControl())
    except ValueError:
        return HttpResponseBadRequest("Invalid Trash action")
    except Rejected as exc:
        return HttpResponse(exc.message, status=exc.status)
    except (OSError, DatabaseError):
        return HttpResponse("Trash not confirmed. Preserve all copies; operator reconciliation required. Do not retry.", status=409)
    return redirect("/admin/reviewer/")


@reviewer_required
@require_POST
@reviewer_writer
def select_destination(request, upload_id):
    try:
        fields = {"destination_id", "revision"}
        if "csrfmiddlewaretoken" in request.POST:
            fields.add("csrfmiddlewaretoken")
        data = form_values(request, fields)
        key = data["destination_id"]
        if key not in settings.REVIEWER_DESTINATIONS:
            raise ValueError("Unknown destination")
    except ValueError:
        return HttpResponseBadRequest("Invalid destination selection")
    with transaction.atomic():
        if not DestinationPreset.objects.filter(pk=key, enabled=True).exists():
            return HttpResponseBadRequest("Destination unavailable")
        items = ReviewItem.objects.filter(
            upload_id=upload_id, intake_id=settings.REVIEWER_INTAKE_BUCKET_ID,
            upload__bucket_id=settings.REVIEWER_INTAKE_BUCKET_ID,
            upload__vault__isnull=True, upload__state="complete", status="awaiting",
        )
        if not items.exists():
            raise Http404("Unknown pending item")
        revision = int(data["revision"])
        if not items.filter(destination_revision=revision).update(destination_id=key, destination_revision=revision + 1):
            return HttpResponse("Selection changed; reload before saving", status=409)
    return redirect(f"/admin/reviewer/?item={upload_id}")


@administrator_required
@require_POST
def approve_item(request, upload_id):
    from core.disposition import approve
    from core.storage import Rejected

    try:
        fields = {"destination_id", "revision", "preset_revision"}
        if "csrfmiddlewaretoken" in request.POST:
            fields.add("csrfmiddlewaretoken")
        data = form_values(request, fields)
        if (data["destination_id"] not in settings.REVIEWER_DESTINATIONS
                or not data["preset_revision"].isascii() or not data["preset_revision"].isdigit()
                or len(data["preset_revision"]) > 10):
            raise ValueError("Invalid approval")
    except ValueError:
        return HttpResponseBadRequest("Invalid approval form")
    try:
        approve(request.user.pk, upload_id, data["destination_id"], int(data["revision"]), int(data["preset_revision"]))
    except Rejected as exc:
        return HttpResponse(exc.message, status=exc.status)
    except (OSError, DatabaseError):
        # Never compensate, delete source or reset an attempt after uncertainty.
        return HttpResponse("Move not confirmed. Preserve all copies; reload and consult the operator. Do not retry.", status=409)
    return redirect("/admin/reviewer/")


@reviewer_required
@require_GET
def download_item(request, upload_id):
    from core.disposition import receipt_item, source_directory, open_regular, verify_bytes, verify_entry, reviewer_lock
    from core.storage import Rejected

    file = None
    try:
        with reviewer_lock():
            item = receipt_item(upload_id)
            if item.status != "awaiting":
                raise Rejected("Only pending intake inspection is available", 409)
            with source_directory(item) as source:
                file = open_regular(source, item.stored_name)
                pinned = verify_bytes(file, item)
                verify_entry(source, item.stored_name, pinned)
            response = FileResponse(file, as_attachment=True, filename=item.original_name,
                                    content_type="application/octet-stream")
            response["X-Content-Type-Options"] = "nosniff"
            return response
    except (Rejected, OSError, DatabaseError):
        if file is not None:
            file.close()
        return HttpResponse("Inspection unavailable; receipt or storage requires operator review", status=409)
