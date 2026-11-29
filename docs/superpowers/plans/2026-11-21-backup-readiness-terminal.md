# Explain offline backup readiness in the terminal

## Evidence and scope

The Docker recovery follow-up passes 18 real container checks and 2,494 full
tests. The roadmap still selects first-use and real recovery handoffs; project
maturity remains Self-hosted Beta. Browser access is rechecked and still
unavailable, so no new editor interaction pass is claimed.

The local `backup-readiness` command already performs a read-only SQLite
preflight without starting a service. Its JSON exposes a lease observation and
counts, but provides no terminal explanation for an operator recovering after
a crash. Add optional `--format text`, retaining default/explicit JSON, the
existing report and exit statuses: ready 0, blocked 1, unavailable 2, Ctrl+C 130.
Do not change the remote API or command, schemas, Workflow DSL, lease timing,
state admission, backup execution or dependencies.

Render only the same trusted report, once. Text distinguishes READY/BLOCKED,
fixed counts, active-lease waiting and explicit backup/verification next steps.
Say that a ready observation is not proof of process exit, a writer lock or a
clean run audit, and no backup was created. Never remove a lease or imply a
guessed expiry time. Legacy missing scheduler state remains unsynthesized by
the check, with an upgrade-before-service warning. No local paths, workflow
identities, business values, owner identities or raw errors appear.

## Test-first evidence

Three new backup tests fail before implementation because the parser refuses
the format option. They cover real held/released leases with durable byte
comparisons, value-free refusal and interruption, and default/explicit JSON
equality plus unsynthesized legacy state. The documentation test first fails
on the missing command example. The installed-suite membership guard also
fails before all three new behavior cases are added to the unchanged isolated
qualification command. Help and invalid-format checks retain lazy startup.

## Qualification

All 97 related source tests pass. Actual Python 3.9.6 passes all 73 backup,
documentation and lazy-startup cases. The original 15-check real-process
backup/restore drill passes without changing its checks or behavior.

A fresh 109-member isolated wheel passes package qualification, including all
three new installed text behavior tests without skipping existing members.
Its SHA-256 is
`eb689c602bb35df2643deb14b1be31b779506f1de6b279a80dbcbdff084e69d8`.
Evidence and the installed environment are under
`/tmp/skill2workflow-backup-terminal.QB3uVR/`.

The first standalone installed-console check incorrectly expects a
never-started Quickstart state to be backup-ready. That fixture lacks the
scheduler database and the existing check correctly refuses it with exit 2;
this is not a text-mode defect or a passing qualification. Complete only the
owned fixture's SQLite boundary through the existing scheduler adapter before
testing initialized-state readiness. Do not relax state admission or let the
preflight initialize missing databases to make the test pass.

The corrected actual installed-console check passes ready (0), active lease
(1), missing and incompletely initialized state (2), and byte-identical
default/explicit JSON output. It exports no path or lease-owner value. The
three new behavior cases also pass in the native Linux VM. Installed
`backup.py` and `cli.py` byte-match source.

After package and recovery qualification terminate, full discovery passes all
2,498 tests under the original 240-second supervisor. Exit status is zero,
with no timeout, failure, error, skip, unexpected success, capture error or
truncation; the failure log is empty. The authoritative local summary is
`/tmp/skill2workflow-backup-terminal.QB3uVR/full/summary.json`.
Documentation navigation and final whitespace checks pass.

This closes the scoped terminal handoff, not the broad objective. Local success
is not a release, remote CI or maturity claim. Runtime/default JSON, remote
behavior, Workflow DSL and all original qualification members remain intact.
The broad project goal remains active, and the separate editor interaction
review still requires a working browser connection.

The subsequent [pre-service Quickstart backup follow-up](2026-11-21-quickstart-pre-service-backup.md)
addresses that first-use initialization gap only for new workspaces. The
historical incomplete-fixture refusal above remains accurate for this wheel
and does not authorize constructing missing databases in old state.
