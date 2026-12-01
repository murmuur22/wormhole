"""Tracked-only local expiry. Dry by default; never install a scheduler."""
import os
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, transaction
from django.utils import timezone

from core import disposition as d
from core.models import ReviewDisposition, TrashExpiry
from core.storage import Rejected
from core.trash import current_policy, eligible_at


def checkpoint(point):
    """Fault-injection seam."""


def decision(pk, revision, now):
    policy = current_policy(revision)
    journal = ReviewDisposition.objects.select_related("item", "actor").get(pk=pk)
    item = d.receipt_item(journal.item.upload_id)
    if (journal.action != "trash" or journal.phase != "complete" or item.status != "trashed"
            or journal.target_pin != policy.target_pin or journal.target_name != item.stored_name
            or journal.destination_id != "trash" or journal.finished is None
            or journal.committed is None or journal.finished < journal.committed
            or eligible_at(journal, policy) > now
            or not journal.actor.is_active or not journal.actor.is_superuser):
        raise Rejected("No current conclusive eligible Trash decision", 409)
    return policy, journal, item


def expire(pk, revision, now, apply):
    policy, journal, item = decision(pk, revision, now)
    if TrashExpiry.objects.filter(disposition=journal).exists():
        raise Rejected("Expiry already attempted; preserve uncertainty", 409)
    with d.pinned_directory(Path(policy.target_pin["path"]), policy.target_pin) as root:
        with d.open_regular(root, journal.target_name) as file:
            expected = d.verify_bytes(file, item)
            if expected != journal.staged_identity:
                raise Rejected("Tracked Trash identity changed", 409)
            d.verify_entry(root, journal.target_name, expected)
            if not apply:
                return "eligible"
            # Acknowledged intent is required before ANY irreversible action.
            with transaction.atomic(durable=True):
                policy, journal, item = decision(pk, revision, now)
                attempt = TrashExpiry.objects.create(disposition=journal, policy_revision=revision,
                    target_pin=policy.target_pin, expected_identity=expected, phase="unlink_uncertain")
            checkpoint("intent")
            with transaction.atomic(durable=True):
                if not TrashExpiry.objects.filter(pk=attempt.pk, phase="unlink_uncertain").update(phase="unlink_uncertain"):
                    raise Rejected("Expiry state changed", 409)
                policy, journal, item = decision(pk, revision, timezone.now())
                if attempt.target_pin != policy.target_pin:
                    raise Rejected("Expiry identity changed", 409)
                with d.pinned_directory(Path(policy.target_pin["path"]), policy.target_pin) as current:
                    if d.identity(os.fstat(root)) != d.identity(os.fstat(current)):
                        raise Rejected("Trash namespace changed", 409)
                if d.verify_bytes(file, item) != expected:
                    raise Rejected("Trash bytes changed", 409)
                d.verify_entry(root, journal.target_name, expected)
                checkpoint("before_unlink")
                # Revalidate after the fault/race seam as well.
                decision(pk, revision, timezone.now())
                with d.pinned_directory(Path(policy.target_pin["path"]), policy.target_pin):
                    d.verify_entry(root, journal.target_name, expected)
                    os.unlink(journal.target_name, dir_fd=root)
                    checkpoint("unlinked")
                    os.fsync(root)
                    checkpoint("synced")
                # A synced descriptor is not proof that its namespace is still
                # the enrolled one. Refuse terminal marking after substitution.
                decision(pk, revision, timezone.now())
                with d.pinned_directory(Path(policy.target_pin["path"]), policy.target_pin) as current:
                    if d.identity(os.fstat(root)) != d.identity(os.fstat(current)):
                        raise Rejected("Trash namespace changed after unlink", 409)
                # No terminal marking in the unlink transaction: loss of its
                # COMMIT acknowledgement leaves durable unlink_uncertain.
            checkpoint("acknowledged")
            with transaction.atomic(durable=True):
                decision(pk, revision, timezone.now())
                if not TrashExpiry.objects.filter(pk=attempt.pk, phase="unlink_uncertain").update(
                        phase="purged", finished=timezone.now()):
                    raise Rejected("Expiry terminal state changed", 409)
            return "purged"


class Command(BaseCommand):
    help = "Read-only tracked Trash expiry; --apply requires explicit current --policy-revision."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", default=False)
        parser.add_argument("--dry-run", action="store_true", default=False)
        parser.add_argument("--limit", type=int, default=50)
        parser.add_argument("--policy-revision", type=int)

    def handle(self, *args, **options):
        apply = options["apply"]
        if not 1 <= options["limit"] <= 100 or (apply and options["dry_run"]):
            raise CommandError("Limit must be 1..100; --apply conflicts with --dry-run")
        self.stdout.write("APPLY" if apply else "DRY RUN — no filesystem or database mutations")
        if apply and options["policy_revision"] is None:
            raise CommandError("--apply requires current --policy-revision")
        try:
            # Default/dry run is genuinely read-only: do not create the fence.
            # Application of each bounded plan uses the shared writer fence.
            policy = current_policy(options["policy_revision"])
            now = timezone.now()
            uncertain = TrashExpiry.objects.filter(disposition__action="trash", phase="unlink_uncertain").count()
            self.stdout.write(f"in_doubt={uncertain} (excluded; operator reconciliation only)")
            from datetime import timedelta
            ids = list(ReviewDisposition.objects.filter(action="trash", phase="complete",
                item__status="trashed", finished__lte=now - timedelta(days=policy.days),
                expiry__isnull=True).order_by("finished", "pk").values_list("pk", flat=True)[:options["limit"]])
            for pk in ids:
                try:
                    if apply:
                        with d.reviewer_lock():
                            result = expire(pk, policy.revision, now, True)
                    else:
                        result = expire(pk, policy.revision, now, False)
                    self.stdout.write(f"disposition={pk} {result}")
                except (Rejected, OSError, DatabaseError) as exc:
                    self.stdout.write(f"disposition={pk} NOT CONFIRMED; preserve and reconcile: {exc}")
                    raise CommandError("Expiry stopped; no automatic retry of uncertain entries") from exc
            self.stdout.write(f"examined={len(ids)}")
        except (Rejected, OSError, DatabaseError) as exc:
            if apply:
                raise CommandError(f"Expiry closed: {exc}") from exc
            self.stdout.write(f"CLOSED: {exc}")
