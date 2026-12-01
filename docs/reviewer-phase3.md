# Reviewer phase 3: bounded approve/move candidate

Status: author-qualified local approve/move slice; full phase-3 lifecycle INCOMPLETE.
Not deployed, independently approved, or qualified for Babel/Samba. Phase-2 notes in
`reviewer.md` are historical. No upload completion approves a file.

## What is available

An active superuser with a browser session can inspect one enrolled pending receipt
using an independent attachment-only GET, explicitly save an enabled operator enum
ID, then POST Approve and move. Both destination selection revision and current
preset revision must match. Normal Django CSRF is mandatory for the action. Agents,
Authorization headers (even with a valid session), ordinary/staff-only users and
portal routes have no reviewer authority. Download is application/octet-stream,
attachment, no-store and nosniff; no arbitrary content is rendered in the workspace.
Only pending items in the current shared intake are downloadable. This does not
add private-file, legacy shared-file, destination browsing or post-move download.

The destination basename is exactly the receipt's already-sanitized UUID-prefixed
stored name, not a submitted filename or host path. Existing files and symlinks are
never replaced. A repeat action is rejected (409), NOT reported as an idempotent
success. Changing the selected intake does not enroll or move historical files.
The original Upload and immutable ReviewItem intake/name/size/hash/time fields do
not change. Disposition status and a separate one-attempt journal track the move;
the old intake path is not reassigned to the destination.

## Operator gate, disabled by default

Keep the existing `WORMHOLE_REVIEWER_DESTINATIONS` mapping of stable IDs to exact
absolute deployment roots. Admin only manages labels/enablement and selection.
These application forms never create directories, choose arbitrary host paths,
enroll inodes, chmod storage, grant mount permissions or repoint a root.

Two additional settings are mandatory for movement and inspection:

- `WORMHOLE_REVIEWER_STORAGE_PINS`: operator-supplied JSON with `intake` and
  `destinations`. `intake` is an object with `path` (exact current archive-root plus
  configured Bucket folder) and `chain` (ordered `[st_dev, st_ino]` pairs for `/`,
  every ancestor, and the root itself). `destinations` maps configured enum IDs to
  the same path/chain shape. Missing, malformed or mismatching enrollment fails
  closed. No automatic first-use enrollment, mount fallback, marker-only adoption,
  root creation or HTTP enrollment endpoint exists.
- `WORMHOLE_REVIEWER_EXCLUSIVE_WRITER=1`: explicit OPERATOR ATTESTATION, default off.
  Only enable after proving that the pinned local state/lock namespace, storage
  ancestors, roots and receipt contents cannot be replaced or modified by other
  writers while this service performs disposition. All reviewer application
  writers share the stable local `reviewer.lock`; legacy/private upload locks and
  state machines are unchanged. Use the same state DB, lock directory, registry,
  pins and intake selection in every listener/worker. Do not run independent
  state/lock instances against these roots. Do not remove or replace the lock.

An enrollment must be captured independently on the intended mounted storage,
reviewed and installed outside the HTTP application while stopped. Pins must NOT
be regenerated from whatever happens to occupy a mountpoint after a failure. A
reboot, restore or mount that changes device/inode identity stops movement until
an operator independently requalifies it. Matching pins are not proof of correct
mounting if an operator captured fallback directories to begin with. Maintain
operator records/backups of enrollment; IDs must never be reused for other roots.

Each component is opened descriptor-relatively with O_DIRECTORY/O_NOFOLLOW and
checked against the entire pinned chain. The selected intake and destination must
be distinct physical directories, disjoint by path and pinned ancestry and on the
same device. Final roots writable by everyone are refused. Reopening at mutation
boundaries detects namespace replacement, not merely an open handle to an orphaned
old directory. The archive identity marker remains required too.

There is no way to make path-based unlink atomic with an inode/content predicate
against a hostile concurrent host writer. Accordingly exclusive namespace/content
ownership is a HARD deployment prerequisite, not something a superuser HTTP
request supplies or the Boolean magically establishes. Group permissions, ACLs,
share writers, bind mounts and network filesystem durability require operator
qualification. If a curated root requires more filesystem permissions, that is an
operator rollout gate, not permission to extend route authority. The synthetic
fixture qualifies only local filesystem behavior. Cross-filesystem moves are
explicitly refused; the test simulates that rejection, not cross-device success.
The contextual live layout has not been hardcoded, inspected, created or enrolled.

## Byte and commit protocol

1. Under reviewer-only writer ownership, validate current actor, enrollment,
   completed shared upload, exact immutable receipt, intake, enabled preset,
   selection and both revisions. Open a single-link regular source with NOFOLLOW;
   verify size and SHA-256 using bounded reads and stable inode/size/mtime/ctime.
   Reject an existing final target before reservation.
2. Commit a one-to-one journal and `moving` status BEFORE any destination mutation.
   Journal includes actor, enum ID, both revisions, source identity, final basename
   and generated temporary basename. Only one attempt is permitted per receipt.
3. Exclusively create a descriptor-relative temporary file in the destination.
   Copy at most the receipt size in bounded chunks. Independently hash staged
   bytes and rehash source bytes; verify size, identity and no extra source byte.
   Sync staged bytes and directory. No long copy occurs in a SQLite transaction.
4. Revalidate authority, roots, source entry and staged identity at publication.
   Publish using hard-link creation without replacement; sync the target root.
   Revalidate linked inode, remove only our temporary link and sync. Record staged
   identity and logical approval as `approved_pending_cleanup`/journal `committed`
   in an acknowledged durable database transaction. A failed/ambiguous commit
   never enters intake cleanup, even if COMMIT actually succeeded.
5. Read back the committed journal/status; rehash source and final destination,
   sync final bytes, reopen pinned roots and revalidate exact entries. Only now
   acquire a narrow database writer fence and recheck live authority immediately
   before unlinking the exact intake basename and syncing intake. Revalidate final
   storage and commit `approved`/journal `complete`. Only this state is displayed
   as moved. Publication uses the same database writer-before-authority fence.

SQLite's fixture reports synchronous=2 (FULL), journal_mode=delete. File/directory
fsync qualification is local only, not a power-cut or storage-appliance guarantee.
A generic filesystem error does not trigger rollback-by-deletion or source cleanup.

## Stopped/recovery contract (intentionally no automated repair)

There is no resume, reset, retry, compensation or cleanup endpoint for a reserved
attempt. A re-POST is rejected. A stale page cannot act twice. Current-intake
stopped attempts and recent completed moves are visible in bounded lists (50/20).
The SQLite journal is the full audit inventory, not just those bounded lists.

- No durable reservation: intake unchanged, no destination bytes created. Reload
  only after the operator confirms there is no persisted attempt; do not infer
  this solely from an HTTP failure.
- `moving`/`reserved`: stop. Intake is retained; a partial/exact temporary file or
  an already published target may also exist. In particular a publication can
  succeed before an error or transaction rollback. Preserve ALL entries.
- `approved_pending_cleanup`/`committed`: logical approval committed, but movement
  is NOT confirmed complete. Before unlink both copies are retained. At/after
  unlink the intake name can be present or absent, including after sync, final
  commit or acknowledgement failure. The verified destination remains. Never
  infer successful intake deletion merely from status or retry the action.
- `approved`/`complete`: final disposition committed after confirmed intake unlink
  and directory sync. A lost final HTTP/DB acknowledgement may still return an
  error even though readback proves completion. No second action is allowed.

Recovery is a deliberate STOP for an operator, not a command promised for later.
Quiesce all workers and storage writers, preserve a consistent state/storage
backup and all byte copies, inspect the journal plus original receipt, validate
original pinned namespaces and each exact basename/inode/size/hash, and record a
reviewed recovery decision. Do not delete unknown, replaced, untracked or
ambiguous entries; do not reset status to awaiting or reassign the immutable
receipt path. No automated/destructive recovery procedure is qualified here.

## Qualification and synthetic browser handoff

Evidence is in sibling `evidence`: focused behavioral RED precedes production
edits, then GREEN, full suites, lint, migration drift and real HTTP/readbacks.
TransactionTestCase tests perform real SQLite commits and inject pre-commit DB
failure, successful COMMIT followed by acknowledgement loss, final-commit failure,
each fsync boundary, exclusive-create/link/unlink uncertainty, source/stage/target
replacement, root replacement immediately before unlink and concurrent duplicate
writers. Assertions read actual byte copies. Missing migrations are checked on
both listeners with intake enabled AND disabled, retaining the phase-2 R1 fix.

Final standard suite: 132 passing tests. The file-backed reviewer/real-commit/
concurrency/migration suite: 51 passing tests. An exploratory run of ALL tests
with `tests.vault_settings` is NOT green: six personal-bucket tests error after a
download response close leaves their class-level TestCase transaction using a
closed database. That separate matrix remains unresolved; the unchanged private
application/test code was not broadened or patched to hide it. See the retained
`file-backed-suite-frozen.log`, not just the passing subset. The supplied baseline
was verified with `tests.settings`, not this alternate full matrix, so no claim of
an independently proven pre-existing baseline defect is made.

For isolated reruns set both `TMPDIR` and `WORMHOLE_TEST_TMPDIR` to the absolute
sibling `evidence/scratch` directory before invoking tests. Final qualification
does so. Earlier default test fixtures used the process's OS temporary directory
and their registered teardown/atexit cleanup; that scope deviation is recorded
in evidence rather than represented as an all-in-evidence run.

Use the already seeded `evidence/scratch/phase3-browser`, not the historical phase-2
fixture. It contains three synthetic text receipts: two actually approved/moved
through loopback HTTP and one pending with an explicit films selection. `films` and
`series` are admin-enabled and operator-pinned; no Trash is seeded. The saved HTML
is a rendering receipt, NOT browser/screenshot acceptance. From this source root:

    .venv/bin/python ../evidence/run_receipt.py browser-check .venv/bin/python scripts/phase3_fixture.py check
    .venv/bin/python ../evidence/run_receipt.py browser-server .venv/bin/python scripts/phase3_fixture.py serve

Open http://127.0.0.1:8765/admin/reviewer/ and sign in as `reviewer` with
`synthetic-reviewer-password!` (synthetic-only). Capture desktop 1440x1000 and mobile
390x844, queue selection, enabled dropdown, attachment download, approval form,
recent moved entry and inactive Trash/retention. Stop the server explicitly with
Ctrl-C. Parent owns browser readback/visual acceptance; no server is left running
by the qualification probe. Clicking approve consumes one synthetic pending item;
`check` verifies either pending or conclusively completed fixture files. Do not
reseed over this state; seed deliberately refuses overwrite. `probe` performs a
real additional move and is not a read-only check.

## Gates deliberately retained

Trash root selection/movement, configurable 30-day-default per-file retention
starting at successful Trash disposition, restore and permanent cleanup are NOT
implemented. There is no expiration clock, purge CLI or automation. Admin cannot
select a Trash root yet. No files are represented as trashed. Do not interpret the
UI's intended 30-day text as active retention. A later slice must independently
qualify Trash disposition and every deletion/failure boundary before exposing a
bounded dry-run-by-default/apply-explicit cleanup CLI. Only after that should host
scheduling be documented separately and independently authorized; no scheduler was
installed or configured and no Babel command was run.

Independent code review, exact-package approval, parent browser/screenshot
acceptance, operator mount/permission/exclusive-writer enrollment, actual target
filesystem durability and all rollout/deployment approvals remain separate gates.
No publish, push, release package, remote command or deployment was performed.
