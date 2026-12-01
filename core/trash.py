"""Separately pinned, default-closed Trash authority. Never enroll host paths."""
import contextlib
import copy
import os
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model

from core import disposition as d
from core.models import Bucket, ReviewDisposition, TrashPolicy, Vault
from core.storage import Rejected


def disjoint(a, b):
    return a != b and a not in b.parents and b not in a.parents


def qualified_pin():
    pin = settings.REVIEWER_TRASH_PIN
    if not isinstance(pin, dict) or not isinstance(pin.get("path"), str):
        raise Rejected("Separate operator Trash pin required", 503)
    path = Path(pin["path"])
    if path.is_relative_to(settings.ARCHIVE_ROOT):
        relative = path.relative_to(settings.ARCHIVE_ROOT)
        if relative.parts and relative.parts[0].startswith(".wormhole-"):
            raise Rejected("Reserved private/system namespace cannot be Trash", 503)
    forbidden = [settings.STATE_DIR, settings.BASE_DIR, settings.ARCHIVE_ROOT / ".wormhole-users"]
    system = [Path(root) for root in ("/System", "/etc", "/usr", "/bin", "/sbin",
                                      "/private", "/dev", "/proc", "/sys")]
    forbidden += [settings.ARCHIVE_ROOT / (".wormhole-vault-" + vault.pk.hex) for vault in Vault.objects.all()]
    forbidden += [settings.ARCHIVE_ROOT / bucket.folder for bucket in Bucket.objects.all()]
    forbidden += [Path(root) for root in settings.REVIEWER_DESTINATIONS.values()]
    # The archive itself and ancestors cannot be designated as Trash.
    if path == settings.ARCHIVE_ROOT or path in settings.ARCHIVE_ROOT.parents:
        raise Rejected("Trash cannot own the archive namespace", 503)
    if any(not disjoint(path, root) for root in forbidden + system):
        raise Rejected("Trash must be disjoint from library, intake, private and system storage", 503)
    if not settings.REVIEWER_EXCLUSIVE_WRITER:
        raise Rejected("Operator exclusive-writer qualification required", 503)
    with d.pinned_directory(path, pin) as target:
        target_id = d.identity(os.fstat(target))
        # Reject physical aliases/overlap represented by the independent pins.
        pins = settings.REVIEWER_STORAGE_PINS
        if not isinstance(pins, dict):
            raise Rejected("Storage pins unavailable", 503)
        others = [pins.get("intake", {})]
        destinations = pins.get("destinations", {})
        if not isinstance(destinations, dict):
            raise Rejected("Destination pins unavailable", 503)
        others += list(destinations.values())
        for other in others:
            if isinstance(other, dict) and other.get("chain"):
                if target_id in other["chain"] or other["chain"][-1] in pin["chain"]:
                    raise Rejected("Trash storage aliases another root", 503)
        # Existing protected roots are checked for physical identity too; never mkdir.
        for root in forbidden:
            if root.exists():
                with d.directory(root) as protected:
                    if d.identity(os.fstat(protected)) in pin["chain"]:
                        raise Rejected("Trash storage aliases protected storage", 503)
    return copy.deepcopy(pin)


def current_policy(revision=None):
    policy = TrashPolicy.objects.filter(pk=1).first()
    if (policy is None or not policy.enabled or not 1 <= policy.days <= 3650
            or (revision is not None and policy.revision != revision)
            or not policy.target_pin or policy.target_pin != qualified_pin()):
        raise Rejected("Trash policy or storage identity changed; preserve content", 409)
    return policy


def eligible_at(journal, policy):
    return journal.finished + timedelta(days=policy.days) if journal.finished else None


class TrashControl:
    action = "trash"
    states = ("trashing", "trash_pending_cleanup", "trashed")

    def __init__(self):
        self.pin = None

    def authority(self, actor_id, upload_id, key, revision, policy_revision, status):
        if not get_user_model().objects.filter(pk=actor_id, is_active=True, is_superuser=True).exists():
            raise Rejected("Administrator authority changed", 403)
        policy = current_policy(policy_revision)
        if self.pin is not None and self.pin != policy.target_pin:
            raise Rejected("Trash identity changed", 409)
        self.pin = policy.target_pin
        item = d.receipt_item(upload_id)
        if key != "trash" or item.status != status or item.destination_revision != revision:
            raise Rejected("Trash receipt changed; reload, do not retry stopped attempts", 409)
        if status != "awaiting":
            journal = ReviewDisposition.objects.get(item=item)
            if (journal.action != "trash" or journal.target_pin != self.pin
                    or journal.preset_revision != policy_revision):
                raise Rejected("Trash journal identity changed", 409)
        return item

    @contextlib.contextmanager
    def roots(self, item, key):
        if key != "trash" or self.pin != qualified_pin():
            raise Rejected("Trash identity changed", 409)
        with d.source_directory(item) as source, d.pinned_directory(Path(self.pin["path"]), self.pin) as target:
            src, dst = os.fstat(source), os.fstat(target)
            if (src.st_dev != dst.st_dev or d.identity(src) in self.pin["chain"]
                    or d.identity(dst) in settings.REVIEWER_STORAGE_PINS["intake"]["chain"]):
                raise Rejected("Distinct same-device Trash required", 503)
            yield source, target

    def revalidate(self, item, key, source, target):
        with self.roots(item, key) as (src, dst):
            if (d.identity(os.fstat(src)) != d.identity(os.fstat(source))
                    or d.identity(os.fstat(dst)) != d.identity(os.fstat(target))):
                raise Rejected("Trash namespace changed", 503)
