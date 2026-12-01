# Incoming reviewer — bounded candidate slice

This is an unpublished destination-intent workspace, not the deployed file lifecycle.

Historical phase-2 contract below. The current phase-3 delta, operator storage gates,
interruption contract and replacement browser fixture are in `reviewer-phase3.md`.

## Implemented

- Admin listener: `/admin/reviewer/`, linked from `/admin/`, with its own queue/detail/settings layout. Oldest-first queue is paginated at 50 items. Selection is by upload UUID; invalid or out-of-intake IDs return 404.
- Dedicated `reviewer_required` policy currently permits active Wormhole superusers only. Ordinary/staff-only accounts and Authorization headers have no authority. Anonymous sessions return to the requested safe workspace URL after login using Django's existing same-host redirect validation. The portal has no reviewer route.
- Normal Django session/CSRF middleware remains enabled. Workspace is GET-only; separate POST-only destination configuration and item-selection forms use normal CSRF. No file-download endpoint exists; untrusted content is never embedded. Preset configuration has a distinct administrator-only guard from the future reviewer policy seam; both require active superusers now and reject Authorization headers, including alongside valid sessions.
- Additive migration `0006_reviewitem` snapshots filename, stored name, size, SHA-256, received time and shared intake alongside a protected one-to-one upload reference. The original upload receipt is unchanged. Uploader is displayed through the upload's protected user reference. Displayed received times explicitly use UTC.
- Enrollment occurs inside the same finalization transaction as the completed upload receipt. A duplicate completion returns the original receipt, without inserting another queue entry. No historical scan, filesystem adoption, personal enrollment or auto-publish occurs. Queue visibility is limited to the currently selected intake and completed shared uploads.

## Explicit intake opt-in (deployment instructions only)

An operator may set `WORMHOLE_REVIEWER_INTAKE_BUCKET_ID` to one positive ID of an existing shared Bucket. It defaults to disabled. Both listeners must receive the same value before admitting uploads. The candidate did not alter any external configuration or create any deployment directory. Missing/nonexistent selection displays an empty, disabled workspace; it never falls back to all shared uploads. Changing selection hides prior intake entries but preserves their receipts and bytes. Already completed uploads are never retroactively enrolled, including completion retries after enabling the feature.

Use existing explicit grants to make Movies the uploader's only shared choice. This slice does not revoke existing grants or change personal buckets. Its synthetic uploader is granted only Movies. It does not claim to enforce a global single-choice policy for accounts with other existing grants.

Future deployment paths have not been created, inspected or enrolled. Bucket helpers still use the existing archive-root constraints. Destination registry paths are inert operator configuration, not new mounts or filesystem authority in this slice.

## Operator destination registry and bounded forms

Set `WORMHOLE_REVIEWER_DESTINATIONS` outside the application to a JSON object mapping stable IDs to absolute operator-controlled root paths. Default `{}` offers no destinations. At most 32 IDs are allowed; IDs match `[a-z][a-z0-9_-]{0,47}`. Root strings are at most 1024 characters, absolute, without control characters, backslashes or `..` components. No root is created, opened or returned to HTTP. Preserve IDs as identity: do not repoint a saved ID to unrelated storage. Availability here means registered and administrator-enabled, not verified mounted storage. Mount identity/symlink and move-time verification remain later gates.

Registered IDs start disabled. Admin forms accept only destination ID, label, enabled (`0` or `1`), revision and optional normal CSRF field; duplicate/unknown fields and non-urlencoded bodies are rejected. Labels are 1–80 trimmed, printable characters without slashes, backslashes or angle brackets; no path field exists. Revision is a bounded decimal optimistic-concurrency token; stale saves return 409 instead of overwriting another operator's edits. Metadata is stored in `DestinationPreset`, never roots.

Each pending review item explicitly saves an enabled ID via its own POST form. Selections are changeable with an item-specific revision; no automatic first-option assignment occurs. Migration 0007 preserves existing receipts and adds blank destination intent. Renames resolve by stable ID. Disabled or removed IDs stop being options and reject forged saves; saved intent remains labeled Unavailable, not cleared/reassigned. Configuration changes do not update any item, grants or intake scope. Saved selection does not approve or move bytes.

Apply migrations only to an independently approved candidate/test database. No production migration or rollout was performed.

## Synthetic screenshot state and exact commands

From `/Users/admin/Desktop/evil egg/projects/wormhole/incoming-review-destinations/source`, first prepend `/opt/homebrew/bin` to PATH:

    python3 ../evidence/run_receipt.py fixture-seed uv run --offline python scripts/reviewer_fixture.py seed

Seed has already been executed in this candidate. It intentionally refuses to overwrite an existing fixture. Three synthetic text files were completed through the real chunk/finalization helpers; there is no media. Mutable state is confined to sibling `evidence/scratch/reviewer-browser`. Names/content and account setup are repeatable; generated receipt UUIDs and received timestamps are real, not fixed fake values. Two inert operator IDs (`films`, `series`) are labeled/enabled through authenticated CSRF-enforced forms and the first item's films intent is saved. `nonexistent` is refused. The `exercise` mode repeats only those form operations on existing synthetic state; `check` reads persisted settings/items in a new process and verifies source hashes.

Recheck the persisted fixture without reseeding:

    python3 ../evidence/run_receipt.py fixture-recheck uv run --offline python scripts/reviewer_fixture.py check

Launch the loopback server, with raw server output/exit recorded when stopped:

    python3 ../evidence/run_receipt.py reviewer-browser-server uv run --offline python scripts/reviewer_fixture.py serve

Open `http://127.0.0.1:8765/admin/reviewer/` and sign in as `reviewer` with password `synthetic-reviewer-password!`. These are synthetic-only credentials defined in the fixture, not an actual account. Login must return to the reviewer route. Capture at 1440 x 1000 (and optionally 390 x 844). Screenshot state: three awaiting-review items, Movies intake, first file selected with uploader, byte count, UTC receipt time and SHA-256, saved Feature films intent, enabled films/series dropdown, Save destination and two active Save preset forms. Trash/retention remain inactive. Click the second queue row to verify selection. No trash records or actual destination directories are seeded. Parent owns Chromium screenshot readback/visual acceptance on MacBook; rendered HTML alone is not screenshot qualification.

Stop the server with Ctrl-C. Evidence includes a standard-library loopback HTTP session probe which owns and stops its child server. This is HTTP qualification, NOT browser/screenshot qualification. No browser install or download is required for that probe.

## Deliberate blockers / not implemented

No approve/move/trash/restore/purge actions, download inspection, root-identity verification for new mounts, reviewer action audit, per-file trash deadlines or scheduled cleanup entry point exists. Destination settings and selection are working database-only controls. Cross-filesystem lifecycle is not represented as complete. Nothing in this slice deletes intake or archive bytes.

Before extending: agree the operator-pinned distinct mount-root/identity contract and crash recovery protocol. Then qualify a non-overwriting copy/publication/disposition state machine with fault injection at every sync, publication and database acknowledgement boundary. Preserve bytes whenever outcome is uncertain. Only after reversible tracked Trash exists should a bounded default-dry-run cleanup command and separately approved daily opt-in scheduling instructions be added. No scheduling command is offered now because there is no qualified cleanup command to invoke; no scheduler was installed.

The full feature contract remains incomplete. This slice is suitable for independent code/HTTP review and parent-run screenshot qualification only, not deployment or full feature acceptance.
