"""Offline recovery of an empty, unassigned personal bucket directory."""

import os
import uuid

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, transaction
from django.db.models import F

from core import personal, storage
from core.models import PersonalAssignment, PersonalBucket, PersonalRoot, Upload, Vault


class Command(BaseCommand):
    help = "Quarantine an empty unassigned personal bucket. Stop both surfaces first."

    def add_arguments(self, parser):
        parser.add_argument("user_id", type=int)
        parser.add_argument("bucket_id", type=int)

    def handle(self, *args, **options):
        user_id, bucket_id = options["user_id"], options["bucket_id"]
        try:
            personal.require_enabled()
            with storage.upload_lock(), transaction.atomic():
                if not PersonalRoot.objects.filter(pk=1).update(folder=F("folder")):
                    raise CommandError("No configured personal root")
                root = PersonalRoot.objects.get(pk=1)
                vault = Vault.objects.filter(user_id=user_id, personal_root=root).first()
                bucket = PersonalBucket.objects.filter(pk=bucket_id).first()
                if vault is None or bucket is None:
                    raise CommandError("No matching managed vault or bucket")
                if PersonalAssignment.objects.filter(user_id=user_id, bucket=bucket).exists():
                    raise CommandError("An assignment exists; leave its directory in place")
                folder = personal.component(bucket.folder)
                if Upload.objects.filter(vault=vault, vault_path=folder).exists():
                    raise CommandError("An upload record exists; leave its directory in place")
                namespace = personal.namespace(vault)
                with personal.root_directory(root) as base, personal.child(base, namespace) as owner:
                    with personal.child(owner, folder) as dest:
                        with os.scandir(dest) as entries:
                            if next(entries, None) is not None:
                                raise CommandError("Directory is not empty; leave it in place")
                        quarantine = ".quarantine-" + uuid.uuid4().hex
                        os.mkdir(quarantine, 0o700, dir_fd=owner)
                        with personal.child(owner, quarantine) as target:
                            os.fsync(owner)
                            observed = os.stat(folder, dir_fd=owner, follow_symlinks=False)
                            if not os.path.samestat(observed, os.fstat(dest)):
                                raise CommandError("Directory changed during recovery; inspect offline")
                            os.rename(folder, folder, src_dir_fd=owner, dst_dir_fd=target)
                            observed = os.stat(folder, dir_fd=target, follow_symlinks=False)
                            if not os.path.samestat(observed, os.fstat(dest)):
                                raise CommandError("Quarantine identity uncertain; inspect offline")
                            os.fsync(target)
                            os.fsync(owner)
        except (OSError, DatabaseError, storage.Rejected) as exc:
            raise CommandError("Recovery not confirmed; inspect the original and quarantine offline") from exc
        self.stdout.write(str(settings.ARCHIVE_ROOT / personal.CONTAINER / root.folder / namespace / quarantine / folder))
