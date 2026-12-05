# Back up the first waiting Quickstart run before service startup

## Evidence and scope

The backup terminal follow-up passes 2,498 full tests. Its actual installed
CLI check exposes a reproducible first-use gap: a fresh Quickstart has a valid
published workflow and waiting run, but no scheduler database. Local backup
readiness exits 2, and backup refuses the incomplete current layout. Starting
a service solely to finish initialization is an unnecessary first-backup step.

Complete only a newly provisioned Quickstart's SQLite boundary by initializing
the existing recurring schedule store and making its empty database owner-only
before publication. Verify the pinned workspace around initialization and
permission changes. Do not acquire a lease, create schedules/dispatches, start
a worker/service, decide a gate or claim the service initialized marker. Keep
dry-run, first-run input, generated commands, JSON, Workflow DSL and execution
semantics unchanged. Do not repair historical workspaces or relax backup's
missing-database refusal. Failure retains the existing verified cleanup and
unconfirmed-root warning.

## Test-first evidence

Four behavior tests fail before implementation: both default and explicit
input workspaces report unavailable readiness; guarded backup fails for the
missing database; the scheduler initialization failure and replacement hooks
are never called. Documentation and installed-inventory guards also fail
before their matching updates. The first implementation passes backup/restore
and failure guards, but two assertions expose the scheduler file's default
group/other read bits. Limit the new file to 0600 and retain root identity
checks before/after that operation; do not change global SQLite creation.

Acceptance covers an empty scheduler/lease/dispatch inventory, false service
initialized marker, one waiting run, retained input/workflow/events, verified
guarded restore without source byte changes, failed-init cleanup and refusal
to publish into an observed replacement root. Dry-run additionally proves it
never initializes the scheduler. All four behavior cases remain mandatory in
the isolated installed-package suite, without removing prior members.

## Qualification

The initializer/preview/package/migration group passes 82 checks, and the
documentation/handoff/approval/backup group passes 93. Actual Python 3.9.6
passes 70 targeted checks, and native Linux passes all four new behavior
cases. Documentation navigation and whitespace checks pass.

The original native installed Quickstart journey passes all 22 checks under
its unchanged package supervisor and retains all prior package members. Its
private package diagnostic summary records return code zero, zero stderr
bytes, no truncation and no capture error. The isolated 109-member wheel has
SHA-256 `a4438ccf959b3349c48070debdc4f37874fa045affe38adbc4d59b23950fa018`,
and installed `quickstart.py` byte-matches source. Evidence is under
`/tmp/skill2workflow-quickstart-backup.UhOvBE/`.

A separate actual installed-CLI-only exercise creates another unused
Quickstart workspace, without a scheduler helper or service. JSON and text
preflight are ready; backup and verification cover three databases; guarded
restore preserves the exact waiting run and events. The original remains
waiting without a decision, and operator-command keys are unchanged. The
earlier incomplete-workspace reproduction remains the before-fix evidence.

After all other owned qualification processes terminate, full discovery
passes all 2,503 tests under the original 240-second supervisor. Exit status
is zero without a timeout; failures, errors, skips and unexpected successes
are zero. There is no truncation or capture error, and the failure log is
empty. The authoritative local summary is
`/tmp/skill2workflow-quickstart-backup.UhOvBE/full/summary.json`.
Final documentation navigation and whitespace checks pass.

This closes the new-workspace pre-service backup gap without rewriting old
state. Do not infer release, remote CI or Production Baseline maturity from
local results. The broad goal remains active, with browser interaction review
independently blocked by its unavailable connection.
