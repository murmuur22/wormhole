# Personal vault candidate (0.2.0) — operator draft, not a release

This checkout is a candidate for Robbie. Do not deploy it based only on this document. Consult the retained qualification receipts and outstanding gates. Nothing here authorizes publication or changes to a live host, Relay, Samba, `/library/Wormhole`, credentials or mounts.

## Compatibility and deliberate enablement

Legacy behavior remains the default: `WORMHOLE_VAULT_ENABLED=0`. Apply migration 0004 even when vaults are disabled; health schema 2 fails closed against an unmigrated database. This migration adds a Vault table and Upload vault/path columns, and permits a null legacy bucket for vault rows. It performs no archive scan, import, move, rename or content rewrite. Existing Upload rows retain bucket IDs, stored names and states. Legacy pending uploads remain legacy destinations when resumed after enabling vaults. Bucket grants and token scopes retain their existing meaning.

On a disposable installation first, explicitly set these operator settings on both candidate surfaces:

    WORMHOLE_VAULT_ENABLED=1
    WORMHOLE_VAULT_DEFAULT_FOLDERS=["Documents","Photos"]
    WORMHOLE_VAULT_QUOTA_BYTES=10737418240

Folders are a JSON list (at most 100); the quota is an integer byte limit per user, default 10 GiB. Defaults are copied at first admitted upload, not dynamically imposed on existing vaults. They confer no grants. The app deliberately does not repurpose shared buckets as private folders. Changing defaults does not migrate existing vaults. Custom folder paths allow ASCII letters, digits, `_` and `-`, at most 64 characters per component, 15 components and 400 characters overall; empty means the vault root. Dot segments, separators other than `/`, empty components, spaces and Unicode folders are rejected, not silently normalized. Original filenames have the existing broader upload validation.

No private archive directories or Vault rows are created by login or listing. The first admitted upload provisions a server-owned immutable namespace `@user-<UUID hex>`. The namespace is not a username: account rename and case variants do not change or alias storage identity. There is no reassignment/rename API for vault identity. Separate accounts always receive separate UUIDs. Keep account and Vault records together in backups; do not repoint or recreate identities manually.

Storage lives under `ARCHIVE_ROOT/.wormhole-vault-<UUID hex>`, outside every legal legacy bucket path (legacy bucket components cannot start with a dot). Each logical folder component is UTF-8/ASCII byte hex prefixed by `d-`, preserving case distinctions even on case-insensitive filesystems. Stored files retain UUID-prefixed non-overwriting names. Provisioning exclusively creates the root; a preexisting root is refused, never adopted. Listing reads only database-acknowledged completed private entries. Arbitrary files, legacy uploads and unacknowledged publications are never discovered as vault entries. A failed provisioning transaction can leave an unregistered directory; preserve it for operator reconciliation, do not adopt it or repeatedly retry to clean it up. This is not encrypted storage: host/database/NAS operators remain trusted.

## Owner access, Toss and tokens

When enabled, the portal defaults Toss to “My private vault,” supports a relative folder input and owner file tree with attachment links, and retains an explicit “Legacy shared intake” choice. When disabled, the legacy portal remains unchanged in behavior. Vault uploads reuse the existing bounded chunk, hash, cancellation, TTL and publication contract. The begin response contains the same upload ID/chunk contract; the final receipt has `bucket_id: null` for a vault upload.

Session-authenticated portal API only:

- `GET /api/vault`: current owner only, no user/namespace/query selectors. Empty before first upload. Includes namespace, folders, completed file receipts, charged bytes and quota. No arbitrary archive browsing.
- `POST /api/vault/uploads`: CSRF protected; name, size, optional sha256 and optional folder. No owner selector or user-supplied namespace mapping.
- Existing upload UUID chunk/finish/cancel routes: recheck account, ownership and vault enablement on every mutation and after archive copy.
- `GET /api/vault/files/<upload UUID>`: completed current-owner vault entries only. Always `application/octet-stream`, `Content-Disposition: attachment`, `nosniff`, and private/no-store; never inline. Streamed, not loaded whole. No range support or content preview.

Another user, including a superuser, gets 404 for an owner's download. A user-selector list request gets 400. Legacy admin transfer activity excludes vault metadata, not an administrator override into private trees. Maintenance of uncertain vault transfers is offline trusted-operator work, not a new cross-user route. Disabled accounts cannot retrieve data.

All existing bearer tokens are explicitly unprivileged for vaults: tree, begin and download return 403 (404 if vaults are disabled), and tokens cannot mutate session-created vault uploads. A malformed explicit authorization header is never ignored in favor of a cookie session. Tokens remain legacy intake-only: effective authority is the intersection of the token's selected bucket IDs and the live user's explicit grants, rechecked on each operation. They cannot list archive contents, download old files or administer accounts. The unchanged CLI supports only `buckets` and `upload FILE --bucket ID`; it cannot select/upload to a vault or retrieve files. A valid token with no effective grant lists no buckets and cannot upload. Legacy CLI limits remain 2 GiB/file, at most 512 KiB chunks, 64 KiB response bound, HTTPS except loopback, no redirects or ambient proxies.

Export is NOT enabled or implemented in this candidate. There is no bulk exporter/scraper, token export privilege, cross-user export route or hidden opt-in endpoint. A future export capability must require explicit owner opt-in and its own tests/review; none is implied by enabling vaults. Individual owner attachment downloads are ordinary retrieval, not bulk export.

## Quota and failure semantics

The Upload row is a transactional reservation for the declared full size. Admission is serialized using the existing local process-shared admission flock plus SQLite transaction. Sum `pending`, `finalizing`, `reconcile` and `complete` rows for that vault; retained plus reserved bytes must remain within the operator limit. Completion retains the charge, cancellation releases pending charge, and cleanup expires old pending rows and removes parts. `finalizing`/`reconcile` stay charged until explicitly reconciled. A lowered quota blocks new positive-size admissions rather than deleting retained files. There is no completed-file deletion API. Zero-byte uploads still count against pending transfer count.

The existing additional intake bounds apply across legacy and vault uploads: four pending uploads/account, 2 GiB pending/account, 8 GiB pending globally, 24-hour pending TTL. Expired pending reservations remain charged until `cleanup_uploads` runs. Do not clear uncertain rows to regain quota: the file may exist. Declared-byte quota is not a filesystem allocation quota: local parts, archive incoming copies, backups, filesystem overhead, untracked files and orphan artifacts can occupy extra disk. Cancellation may briefly leave a part until unlink completes. Monitor real storage independently. SQLite and locks must remain on one local state filesystem, not shared between independent app hosts.

The existing archive identity marker, descriptor-relative no-symlink walks, regular-file/single-link/size checks and exclusive non-overwriting publication remain enforced. Concurrent guarded creation of the same new lock on this Mac reproduced ENOENT; admission retries that open once with exactly the same flags and descriptor, otherwise fails closed. No fallback path or relaxed flags are used.

The file tree currently returns all acknowledged owner entries; it is not paginated and is intended for small personal vaults. A quota limits bytes, not accumulated zero-byte entry count. Large-tree scalability, owner-managed empty-folder creation/rename/delete, per-user quota overrides, retained-file deletion, encryption, content scanning and bulk export are not implemented.

## Qualification and unpassed gates

Read `../evidence/HANDOFF.md` and `../evidence/result.json` for actual commands/exits and inventory. Native Docker on this Mac is Linux aarch64; a native candidate image is not an amd64 artifact. Browser and Compose prerequisites must be satisfied before claiming their gates. Quoting the tmpfs comma fixes the source form; only `scripts/check_compose.py` against a real Compose installation can pass its regression gate. Independent review and final artifact acceptance are separate from author-run tests. Publication is not a gate to wait on and is not authorized.
