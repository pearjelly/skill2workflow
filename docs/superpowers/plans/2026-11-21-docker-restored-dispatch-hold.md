# Review restored Docker state before enabling recurring dispatch

## Evidence and scope

The existing Linux Docker gate passes 14 checks, including private hardened
mounts, backup/restore admission and refusal, same-instance go-live, waiting-run
persistence and a guarded decision on the restored copy. It has no due schedule,
so it does not prove the existing recurring-dispatch hold inside a container.
The Docker guide also lacks copyable held-review commands.

Retain all 14 checks and add four. Only after the restored synthetic run has
completed, seed one effect-free due schedule in that isolated restored state.
Create separate owner-only, non-overwriting held/enabled configuration copies;
leave the normal service configuration unchanged. Confirm the actual loaded
hold with a matched configured instance and clean run audit. Across multiple
worker polls require unchanged definition/revision/cursor, no dispatch and no
new run. Stop/remove that container and start a separate enabled process. The
same due occurrence must dispatch once into a distinct human-waiting run while
preserving the original completed run and trigger receipt.

Finally edit only the enabled copy to false while its process is running. The
required hold check must refuse with the matched process still reporting
enabled, not with a generic error. Later operational/audit checks are skipped
by that intentional refusal. Keep original SQLite, nonempty WAL and workflow
artifact byte comparisons, selected restored-state mounts, read-only
configuration/credential mounts, non-root user and original daemon pinning.

This is contributor qualification and operational guidance, not a new runtime
feature. It changes no Workflow DSL, service default, connector capability or
project maturity. A hold is not read-only; recovery, deadlines and manual
actions remain possible. One synthetic dispatch is not an exactly-once
provider guarantee. No real credentials or provider requests are used.

## Test-first and retained failure evidence

New helper tests first fail because the drill helpers do not exist. Targeted
tests then cover private copies, loaded-mode evidence, unchanged held state,
bounded dispatch observation, distinct restarted containers, same occurrence
and waiting run, and restored-only offline fixture seeding. The guide test
fails separately on its missing held-review instructions before those are
added. Existing container boundary and go-live tests remain intact.

The first expanded real Linux drill fails its final file-only edit assertion:
the drill incorrectly expects operational readiness to have run after a loaded
enabled-mode refusal. The runtime intentionally returns not_checked there.
Correct the drill and mock expectation, not the runtime or guard. A subsequent
native Linux run passes all 18 checks. That earlier failure is retained as a
qualification failure, not described as a passing run or runtime defect.

## Final qualification

Current-checkout targeted checks pass all 61 Docker, configured-instance,
CI-membership and roadmap-preservation tests. Actual Python 3.9.6 passes all
27 Docker helper/boundary tests. The documentation checker passes with all
102 public guides reachable within two hops; all Docker guide Bash blocks and
the embedded configuration-copy Python snippet parse successfully.

The final native Linux Docker run terminates successfully with all 18 checks.
It runs inside the existing `annotation-qa` Linux VM as its non-root operator,
using the VM's native local Unix-socket Docker Engine. It does not use the
macOS Docker socket wrapper, switch daemon contexts, contact a provider or
leave a deployment running. The passed checks are:

```text
wheel_image, bootstrap, doctor, mount_boundary, configured_service_wait,
go_live, offline_backup_restore, restart_persistence,
restored_service_go_live, restored_workspace_mismatch,
waiting_run_persistence, restored_guarded_approval,
offline_restore_run_audit_guard, offline_restore_audit_gap_rejected,
restored_dispatch_hold_confirmed, held_due_schedule_unchanged,
restored_dispatch_resumed_once, edited_hold_requires_restart
```

After all other owned qualification processes finish, full discovery passes
all 2,494 tests under the unchanged 240-second supervisor. The process returns
zero without a timeout. Its final summary records zero failures, errors,
skips, expected failures or unexpected successes, no truncation/capture error,
and an empty failure log. The authoritative local summary is
`/tmp/skill2workflow-docker-hold-final.bOsagM/full/summary.json`.
Documentation navigation and the final whitespace check also pass.

This closes the scoped Docker qualification/runbook follow-up. Do not infer
remote CI, release status or Production Baseline maturity from these local
results. No runtime dependency, provider execution or deployment is added.
The broad goal remains active; the separate editor interaction review still
requires a working browser input connection.
