# Changelog

## Unreleased

- Phase 4 local candidate: separately operator-pinned, administrator/session/CSRF-controlled Trash target and persisted revisioned retention (30 days default, 1–3650 days). Reuse the one-attempt durable disposition algorithm with distinct Trash authority and states; preserve original receipts, unknown entries and all uncertain copies. Never rebind stored Trash to changed root identities.
- Add tracked-only `expire_trash`: read-only by default, explicit `--apply --policy-revision`, bounded count, current policy and receipt revalidation, shared reviewer writer fence, exact no-follow regular byte/identity verification, durable pre-unlink uncertainty journal and acknowledged unlink/sync transaction before terminal marking. No retries of in-doubt attempts, directory sweep, restore UI, installed scheduler or deployment. Current policy changes eligibility of existing conclusively completed Trash entries. See `docs/reviewer-phase4.md` and sibling evidence for local qualification and remaining review/rollout gates.
- Require migration 0009 for healthy portal and admin startup, including new disposition fields and Trash policy/expiry tables; retain 0005→0008 pre/post readiness regressions. Historical phase-3 scope notes below describe the predecessor, not phase-4 availability.

- Phase 3 bounded candidate: add administrator/session/CSRF approve-and-move for an explicitly selected enabled destination, separately authorized attachment-only inspection, an additive one-attempt disposition journal, and visible stopped/cleanup-unconfirmed states. Preserve the immutable intake/upload receipts. No authority flows from upload completion.
- Require separate operator-pinned physical directory chains, disjoint same-filesystem roots and explicit exclusive-writer qualification at move time. Use descriptor-relative exclusive staging, bounded copy, source/staged SHA-256 and size verification, synced non-overwriting publication and acknowledged logical commit before intake removal. Stop on uncertainty without compensation or blind retry. Add real-commit/fault/readback and loopback qualification.
- This phase does not implement Trash movement, retention configuration, expiry, restore or cleanup. The intended 30-day per-file clock remains a gate, not an active policy. No scheduler, deployment or independent approval is implied. See `docs/reviewer-phase3.md`; earlier destination-intent entries below describe phase 2.

- Add a standalone, session-authenticated administrator reviewer workspace at `/admin/reviewer/`, linked from Admin with a dark green queue, selected intake receipt and bounded destination intent/settings controls. The portal listener does not route it.
- Opt in to one existing shared intake using `WORMHOLE_REVIEWER_INTAKE_BUCKET_ID`. Only newly completed uploads enroll, in the same transaction as their receipt; historical shared files, personal files and unfinished transfers are not adopted. Receipt identity and bytes remain unchanged.
- Add operator-configured destination IDs/roots via `WORMHOLE_REVIEWER_DESTINATIONS`; administrators may label and enable registered IDs, never save roots through HTTP. Pending items explicitly save a stable destination ID without approval or byte movement. Disabled/deconfigured references remain visibly unavailable. Revision checks reject stale settings and selection writes.
- Add additive review-receipt/destination migrations, session/CSRF/isolation regressions, commit-uncertainty qualification and a reproducible synthetic fixture with active destination controls. Moves, inspection downloads, Trash, restore, configurable per-item expiry (intended default 30 days) and cleanup remain later gates. No publication, deployment, independent review or exact-package acceptance is implied.

## 0.2.1 candidate (unpublished)

- When personal buckets are enabled, health checks now reject a missing or mismatched configured personal-root marker.
- A failed directory sync during a first bucket assignment can be retried when the app can verify and remove its own empty directory. Unknown or replaced entries still fail closed.
- Add an offline recovery command for interrupted first assignments: preserve an empty untracked directory in quarantine and refuse any directory with an assignment, upload record, or content.

- Add admin-managed personal roots and per-account bucket assignments, plus a right-hand portal explorer with owner-only file downloads. Removing an assignment blocks new and unfinished writes to that bucket without deleting completed files. Existing shared intake keeps its grants and destinations.
- Personal root activation is permanent through the UI and refuses to remap existing old-format vaults. Back up state and archive together, including both identity markers; do not copy an identity marker alone to an unrelated directory.

## 0.2.0 candidate (unpublished)

- Opt-in owner-only personal vaults, immutable UUID-based `@user-` identity independent of usernames, lazy provisioning, operator-defined default folders and custom relative upload folders.
- Isolated storage namespace, case-safe encoded folder mapping, explicit no-adoption, attachment-only owner retrieval and retained-plus-in-flight transactional quota reservation.
- Preserve legacy Toss, granted-bucket CLI and scoped tokens; bearer tokens have no vault authority. Exclude private vault metadata from shared admin transfer listing. Bulk export/scraping deferred; no export permission or cross-user route added.
- Additive migration and legacy byte-equality/in-flight destination tests, cross-user denials, traversal/symlink/non-overwrite and concurrent quota tests. Health checks the new schema.
- Bound retry of macOS guarded lock-file creation race without changing security flags. Quote Compose tmpfs comma; actual Compose regression still requires its runtime prerequisite.
- Sync archive parent entries for vault provisioning and nested vault or legacy bucket destinations before acknowledging uploads, including on retries after a failed sync.
- Preserve local parts and quota charges for reconciliation after ambiguous archive entry operations or unverified cleanup. Allow ordinary retries only when the failed attempt left no uncertain entries and any required cleanup was synced.
- Reopen the verified archive destination without creating directories before publication and before acknowledging completion; retain the upload for reconciliation on an identity mismatch.
- Keep published bytes and the upload part when the database commit outcome is uncertain. Completed records retain their receipts; unresolved transfers stay reserved for operator reconciliation.
- Check the staged file's identity before publishing or removing an archive entry. Preserve unrelated entries and keep uncertain transfers reserved.
- Candidate-only version plumbing, local image default, manual nonpublishing qualification workflow and operator upgrade/rollback draft. Author-run evidence is not independent review or final artifact acceptance.

## 0.1.0

- Authenticated full-viewport green ASCII wormhole portal, real file selection/drop, explicit destination grants and server-confirmed absorption animation.
- Separate administration listener for accounts, buckets/sub-buckets, upload permissions, revocable scoped agent tokens and bounded transfer activity.
- JSON agent CLI using the same chunked upload and exact-byte/SHA256 receipt contract.
- Bounded local temporary storage, UUID-prefixed non-overwriting archive names, CSRF/session authentication, login throttling and token-scope rechecks on mutations.
- Archive identity marker, unavailable-share health refusal, filesystem capability probe, temporary-part cleanup and database-commit compensation.
- Intake finalization uses per-transfer locks and copies to the archive outside SQLite writer transactions; live authority is rechecked before short, non-overwriting publication. Per-account reservation caps avoid one account consuming the global pending budget.
- Username-normalized login throttling prevents whitespace/Unicode variant bypasses; 120-second container shutdown grace and explicit intake-drain instructions.
- Separate per-account/per-surface login throttles avoid treating Relay's shared proxy address as a global login lockout.
- Non-root/read-only Linux amd64 Docker packaging, separate persistent local state/archive mounts, operator bundle, versioned image updates and documented rollback.
- Automated backend/CLI safety tests, real-browser workflows, and actual-container qualification. Live Babel Samba behavior and installed Relay integration require owner installation checks.
