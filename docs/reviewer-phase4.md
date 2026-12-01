# Incoming phase 4 — local Trash / retention / expiry candidate

This is isolated author development, not a deployment or an independent verdict.
The frozen approve/move predecessor is untouched. Its independent review remains
separate. Historical phase-3 documentation describes that predecessor.

## Default-closed control

`WORMHOLE_REVIEWER_TRASH_PIN` defaults to `{}`. An operator must independently
supply one separate Trash enrollment: `path` is the exact normalized absolute
root and `chain` lists `[st_dev, st_ino]` for `/`, every ancestor, and the root.
This has the same no-follow enrollment contract as phase 3, but is NOT a member
of `WORMHOLE_REVIEWER_DESTINATIONS`. It is never captured by an HTTP route.
The later intended host path `/library/Wormhole/trash/` is context only: no
hardwired path, automatic enrollment, creation, mount or permissions change.

The root must be disjoint from every published Bucket, all approved preset roots,
intake, account-private namespaces, state, application and system storage. Pinned
ancestry/physical identities are checked too. Trash requires the same device as
intake, an authenticated archive and the existing exclusive-writer attestation.
No cross-device or network transfer fallback exists. A path alone does not prove
local storage or durability: host/mount/ACL/network-filesystem qualification is
still an operator rollout gate. Do not enroll a fallback mountpoint directory.

The administrator selects the sole operator enum `trash` and enables it with
bounded retention in the standalone `/admin/reviewer/` settings. No path or label
is submitted. Forged fields/IDs, stale revisions, Authorization headers, ordinary
or staff-only accounts, non-session callers and portal routes cannot act. Normal
CSRF applies. Storage is not opened or enrolled by entering a form field. An
enabled policy is bound to the exact original pin. A changed pin cannot silently
rebind existing content; disablement retains the original pin. Identity changes
require offline preservation/reconciliation, not saving a new root over it.

## Trash protocol and original contracts

Both actions use `core.disposition.dispose`, one narrow reviewer lock, one
one-to-one ReviewDisposition attempt and the original safe staging, publication,
DB ownership and cleanup sequence. Approve remains a wrapper with its previous
signature, selection/revision checks and states. Trash has separate actor/policy
and target authority; it never rewrites destination selection, Upload state or
immutable receipt fields. No duplicate action or automated repair is permitted.
Only exact receipt bytes go to an exclusive target basename. Existing/unknown
entries are never replaced or swept. Source cleanup follows acknowledged durable
publication and verified source/target bytes. A failure does not compensate by
unlinking content or blindly retry an uncertain operation.

Trash states:

- `trashing` / reserved journal: stopped or in progress, possibly staged/published.
  Preserve all copies. No retention clock.
- `trash_pending_cleanup` / committed journal: logical Trash committed; intake
  cleanup unconfirmed. Preserve all copies, even if intake is absent. No clock.
- `trashed` / complete journal with `finished`: source unlink and directory sync
  completed and final DB completion persisted. Only these entries can expire.

As with the predecessor, a lost final DB/HTTP acknowledgement may return failure
although persisted readback proves completed disposition. Never infer completion
from an HTTP error, retry the move, or relabel its root.

## Retention semantics

Default 30 days, inclusive bound 1–3650 days. No row means no established policy
and no authority to expire. Settings persist with normal admin/session/CSRF and
optimistic revision checks under the shared writer fence. Current policy applies
to ALL completed Trash entries: `finished + timedelta(days=current_days)` is the
eligibility instant in UTC. Changing days changes existing eligibility; disabling
policy stops both new Trash and expiry without deleting content. A file is eligible
at the exact boundary, not one microsecond earlier. Neither mtime, receipt upload
time, original filename nor global folder age starts the clock.

UI displays completed Trash separately from stopped/cleanup-unconfirmed attempts,
current-policy eligibility and expiry journal state. Eligibility is not a promise
of deletion or an installed scheduler. No restore button or recovery workflow is
claimed.

## Explicit local expiry command

From an independently authorized deployment environment (not installed here):

    python manage.py expire_trash
    python manage.py expire_trash --dry-run --limit 50
    python manage.py expire_trash --apply --policy-revision <current-revision> --limit 50

Read-only is default; `--apply` and `--dry-run` conflict. Limit is 1–100, default
50. Apply requires explicit current policy revision. A stale policy, disabled
policy, changed enrollment or unqualified ownership closes the command. A dry run
does not create the reviewer lock or write policy/expiry records.

Only tracked complete Trash rows with conclusively retired intake and no previous
expiry attempt are considered. The original receipt must still match Upload,
current intake mapping, journal target and original separately pinned namespace.
The original disposition administrator must still be active and a superuser.
Revocation intentionally prevents expiry until independently reconciled; no new
account automatically inherits that deletion decision.

For each entry, under the same reviewer writer fence:

1. Validate established current policy, complete authoritative disposition,
   eligibility, immutable receipt, pin, exact exclusive no-follow regular entry,
   device/inode/size/mtime/ctime and SHA-256 bytes. Dry run stops here.
2. Durably create one `TrashExpiry` row in `unlink_uncertain` BEFORE unlink. Intent
   COMMIT acknowledgement is mandatory. No row retry/reset is supplied.
3. Acquire DB writer ownership before revalidating the live decision and exact
   namespace/entry/bytes. Unlink exactly the tracked basename, fsync its root,
   revalidate current policy and namespace, and acknowledge the mutation
   transaction. No terminal marking occurs inside that unlink transaction.
4. Only after that acknowledgement, durably mark `purged` in a separate terminal
   transaction. A terminal COMMIT failure leaves uncertainty. A terminal COMMIT
   whose acknowledgement is lost can persist `purged`; in that case deletion and
   sync were already conclusively acknowledged BEFORE terminal marking, and exact
   DB readback is needed rather than a success claim from the failing invocation.

Any unlink/sync/mutation-COMMIT uncertainty stays `unlink_uncertain`, even when
bytes are already absent. Repeated commands exclude all attempted rows, report
in-doubt inventory, never infer success from missing files and never touch a new
unknown entry at the same name. Errors stop the bounded run. Preserve state and
storage backups together. There is no automated uncertainty resolution or restore.

Exclusive namespace/content ownership is indispensable: no POSIX path unlink can
atomically assert an inode/hash predicate against arbitrary hostile host writers.
The attestation does not establish permissions or remote-filesystem guarantees.
No scheduler is installed. A DAILY invocation of the dry-run command could be
reviewed later; installing any apply invocation requires separate authorization,
exact-package approval and Linux/Babel no-live rehearsal first. Do not copy an
example into a host timer before those gates are decided.

## Local qualification and synthetic browser

Raw commands/output/exits and reconciled gate state are in sibling `evidence`.
`phase4-red.log` is a failed fixture harness, NOT RED. The corrected
`phase4-behavioral-red.log` records actual missing settings/Trash/expiry assertions
before implementation. `expiry-substitution-red.log` records a genuine post-sync
namespace substitution failure before its production fix. Expanded regressions
cover exact boundary, current policy changes, unknown/younger/replaced bytes,
identity changes, shared writer concurrency, staging/publication/source cleanup
faults, real failed COMMIT and COMMIT-then-lost-ack, and expiry irreversible faults.

`tests.test_trash` intentionally inherits the qualified approve tests as regression
coverage, not as additional new Trash-specific cases. Direct standard suite and
focused real-file-backed suite are reported separately. Personal tests are
unchanged. The earlier six-error full file-backed PersonalBucket variant is NOT
adjudicated or claimed fixed by the passing focused matrix. No live media or
network filesystem was used. SQLite local sync is not a power-cut guarantee.

All synthetic mutable state is under sibling evidence. Use the evidence runner
so both TMPDIR and WORMHOLE_TEST_TMPDIR stay there:

    .venv/bin/python ../evidence/run.py browser-seed-new .venv/bin/python scripts/phase4_fixture.py seed
    .venv/bin/python ../evidence/run.py browser-http-new .venv/bin/python scripts/phase4_fixture.py probe
    .venv/bin/python ../evidence/run.py browser-check-new .venv/bin/python scripts/phase4_fixture.py check
    .venv/bin/python ../evidence/run.py browser-show .venv/bin/python scripts/phase4_fixture.py serve

Seed refuses overwrite. The existing `evidence/scratch/phase4-browser` is already
seeded/exercised: one completed Trash item, two pending receipts, default 30-day
policy enabled ONLY FOR THIS SYNTHETIC FIXTURE, and an unknown file preserved in
Trash. Check is readback; probe consumes a pending item and is not a read-only
check. Do not rerun seed over existing state or regenerate its stored pins.

Serve listens only on http://127.0.0.1:8766/admin/reviewer/ . Sign in as `reviewer`
with `synthetic-reviewer-password!` (synthetic only). Inspect pending selection,
Trash/settings, completed eligibility, and no restore control at desktop 1440×1000
and mobile 390×844. Stop explicitly with Ctrl-C. The fixture's saved workspace.html
is a rendered artifact, not screenshot/visual acceptance. Seed/check/probe leave
no server running; probe uses temporary loopback admin and portal processes and
records their raw server logs and exits. Separate-process check verifies original
Upload snapshots, matched receipt hashes, actual bytes and journal/root identity.

## Remaining gates

Local tests do not authorize rollout. Independent frozen-predecessor review,
independent review of THIS source inventory, browser visual acceptance,
exact-package approval, Linux/Babel no-live rehearsal, mount/permissions/exclusive
writer qualification, scheduling decision and explicit authorization remain open.
No publish, push, release packaging, real-data cleanup, remote access, installed
timer or deployment has occurred. Reviewer and retention changes are not deployed.
