# Updates and rollback

## 0.2.1 personal-buckets upgrade draft — not deployment authorization

The 0.2.0 to 0.2.1 candidate migration `0005` adds assignment and root metadata without moving existing files. Both surfaces must report version 0.2.1 and schema 3 after migration. Keep vaults off for the initial legacy smoke test. Before enabling them on a managed-root installation, inventory existing vault rows: the app refuses to configure a managed root over an existing unmanaged vault. Do not delete or remap existing vaults as a workaround. If activating a fresh managed root, keep incoming traffic paused until the root is configured and checked, so a user cannot create an unmanaged vault in the interim.

### Recover an interrupted first bucket assignment

If an initial grant failed and retries still refuse the destination, stop both surfaces and any other archive writers. Save a matched backup of state and archive first. With the correct archive mounted and its identity verified, run `python manage.py quarantine_personal_bucket USER_ID BUCKET_ID` in a one-off 0.2.1 container using the existing persistent paths and vaults enabled. Use exact IDs from the admin panel. The command moves only an empty directory with no corresponding assignment (active or revoked) or upload record into a new private quarantine sibling. It does not delete files, adopt the entry, or grant access. After successful quarantine, retain the reported path and retry the grant normally. If the command refuses, or a sync or DB error leaves the result uncertain, preserve both paths and inspect offline before retrying. Never move data or marker files to force a grant. This command is not a remedy for an interrupted initial root activation.

For a rollback, use the matching quiesced backup of image, configuration, state and complete archive together. Verify samples against completed receipts and account for newer acknowledged uploads separately. The archive/root markers identify storage, not backup points in time.

## Historical 0.2.0 candidate upgrade draft

Read [vault-candidate.md](vault-candidate.md) for settings, ownership, token/CLI limits and failure semantics. Keep archive/state paths, archive identity, secret and UID/GID unchanged. Do not combine this with moving `/library/Wormhole`. Preserve a coordinated, protected database/state backup and archive snapshot. Drain intake and stop BOTH surfaces before migrating. Do not apply migrations while 0.1.0 is serving.

On a disposable candidate fixture first, run `python manage.py migrate --noinput` using the candidate image and the same explicit operator settings/mounts. Migration 0004 adds vault metadata without scanning or rewriting files; it changes the bucket column to nullable for new vault uploads. Health now requires schema 2 and reports version 0.2.0. Start with `WORMHOLE_VAULT_ENABLED=0`, exercise legacy login/upload, then explicitly enable vaults on both surfaces and test two ordinary users' uploads, owner attachments, cross-user denials and quota. Defaults do not grant access. Legacy uploads already in flight remain in their original bucket destinations. No old files become private entries automatically.

Candidate Compose uses the local image name `wormhole:0.2.0-candidate`; no registry version is promised. The tmpfs comma is quoted in source. Actual Compose parsing remains a qualification requirement; do not infer it passed from the YAML edit. Review the evidence before selecting any artifact.

Rollback after applying 0004 is NOT an unconditional image-only operation. Once any Vault exists or vault Upload is admitted, old code does not understand null bucket/vault rows and its admin listing/cleanup semantics are unsuitable. Disabling vaults is a containment option in 0.2.0, not a schema rollback: it hides/refuses vault retrieval and mutations but leaves all files, rows and charges intact. Do not start 0.1.0 cleanup or admin against that database, reverse 0004, delete rows to satisfy NOT NULL, or restore a pre-upgrade database over acknowledged newer uploads. Drain/stop, retain evidence and backups, and agree a coordinated recovery/data plan. Restoring old state requires matching archive state and explicit treatment of every newer acknowledged write. Even before first vault provisioning, old-binary-on-upgraded-schema rollback is a separate rehearsal gate; do not claim it from forward migration byte equality alone.

## Uncertain publication or database commit

Restrict archive writes to Wormhole during normal operation. Before mounting, unmounting, moving, or editing the archive from outside Wormhole, pause intake and stop both services. A path or file identity check is not a lock against external writers. Pause scheduled cleanup before inspecting an uncertain transfer. Keep a matched, private copy of the database, parts and archive. On a read-only copy, identify the upload UUID, its database status, destination and receipt fields. Verify the archive marker, then compare the recorded size and digest with the archive file and local part. A complete record with verified bytes can retain its receipt. A finalizing or reconcile record, unreadable database, missing file or inconsistent bytes require operator review. Do not delete, overwrite, retry as a fresh upload, or release the reservation based on a failed response alone. This procedure inventories evidence; it does not automate repair.

The existing procedure below describes the prior release's deployment pattern, not a passed rollback rehearsal for this candidate.

Wormhole 0.1.0 uses the same operator-controlled **versioned Docker image + persistent bind mounts** pattern as the other WE services. The earlier experimental source-directory updater is not part of this release. There is no privileged updater endpoint, Docker socket in the app, automatic image pull, or service self-update.

## Update deliberately

1. Read the target release notes and schema compatibility. Record the currently running image **digest/image ID**, not only a mutable tag, using `docker compose images` and `docker inspect`. Download/verify the release artifact or pull the explicitly selected image. A supplied checksum establishes artifact integrity, not independent publisher authenticity.
2. Close intake at the outer gateway and wait for active transfers to finish before stopping. Containers have a 120-second stop grace period, but this is not a guarantee that a slow NAS copy will drain. An interrupted copy may retain a `finalizing` row and reserved quota until explicit operator reconciliation; do not retry or clear uncertain files blindly. Stop **both** surfaces: `docker compose stop portal admin`. Take a protected backup of the local state directory and operator configuration, and a coordinated NAS snapshot/backup as required. Keep the old image locally. Backup files include password/session/token hashes and must remain private.
3. Verify the Babel mount and archive marker again. Change only `WORMHOLE_IMAGE` in the operator's private `.env` to the selected version/digest. Leave all data paths, secret, archive ID and UID/GID unchanged. Do not move the database into the image or share.
4. Apply migrations only when explicitly required and documented by that release. There is no automatic migration on container startup. A schema-changing update needs its own tested rollback/data plan.
5. Recreate the containers: `docker compose up -d --no-deps --force-recreate portal admin`. Read both `/health` endpoints and require `status: ok`, the expected version/schema, and respectively `surface: portal` and `surface: admin`. Check login and a synthetic upload through the real entrypoint before announcing success.

## Rollback

Stop both surfaces, restore the previous image reference in `.env`, recreate them, and repeat both health checks plus a synthetic upload. An app-only rollback is safe only when the previous image understands the current database schema. **Do not restore an old account/upload database over newer acknowledged writes** merely to make old code boot. Retain the failed image, logs and backups; use a separately agreed recovery plan when schemas differ.

Updating the containers does not configure Relay targets/grants, Samba, DNS, certificates, mounts or firewall policy. Those remain independent operator actions.
