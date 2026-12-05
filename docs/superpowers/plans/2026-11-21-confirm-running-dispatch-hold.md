# Confirm the running process loaded its recurring-dispatch hold

## Evidence and scope

The recurring-dispatch hold intentionally takes effect only at startup. A
same-workspace go-live check could still pass after an operator edited the
configuration to disable dispatch without restarting the process. Metrics
already expose the loaded mode, but the cutover command did not require it.

Add `--require-recurring-dispatch-held` only to configured-instance go-live
checks. Require both a locally disabled setting and an authenticated, matched
running process that confirms `held`. Preserve normal commands and their
reports when the option is absent. Do not pause, restart or mutate anything
on the operator's behalf.

The existing matched-workspace POST accepts one optional, true-only
`include_recurring_dispatch` field. It retains the challenge, path-identity
rechecks, 256-byte request bound and 16 KiB response bound. Only this request
selects the separate workspace-readiness `0.2.0` envelope, adding a fixed
`held`/`enabled` value. The default `0.1.0` envelope and ordinary GET readiness
are unchanged. The client requires the selected version, exact keys, matching
challenge, valid nested operational report and unchanged local directory.
There is no fallback to a weaker check on an older or unavailable service.

The go-live JSON adds only `recurring_dispatch.status`; its fixed text tells
the operator when a restart is needed. A required clean-audit scan is skipped
until the loaded hold has been confirmed. Ctrl+C does not publish a passing
report. These are point-in-time observations, not locks or a cluster-wide
pause; every possible standby still needs the intended setting.

## Acceptance

- A running enabled process is refused even after the local file changes to
  false. The workspace can still match; that alone must not produce a pass.
- Restarting with the held configuration allows the combined hold/audit check.
- A locally enabled configuration is refused before a network request, even
  if an older running process happens to be held.
- Missing, legacy, malformed or unsupported mode evidence fails closed after
  one request, without fallback, raw error disclosure or state mutation.
- Authentication, original workspace matching and default responses remain
  intact. Only literal `true` is accepted for the new request field.
- A real-process backup/restore drill checks both the loaded hold and the
  refusal of an enabled process after a deliberately file-only pause edit.

The first protocol regression returned `400` before implementation. Targeted
go-live, configuration and legacy compatibility tests pass. Native macOS and
Linux each pass the 15-check real-process backup/restore drill, including the
file-only pause refusal. Python 3.9.6 passes 35 go-live and backup checks;
Linux also passes all 18 configured-instance tests.

A fresh isolated 109-member wheel passes package qualification, SHA-256
`69af73063e2981536c7a3e134f0277568344fcfadb4034c2be8e0989c3c889d9`.
All four new cases additionally pass against that actual installed package.
The original full-suite attempt at
`/tmp/skill2workflow-confirmed-hold-full-20261121/` reaches the unchanged
240-second supervisor limit and exits `124`. It leaves an empty failure log
but no summary, so it does not prove the suite passed. Its cause is not
established by the targeted or package successes.

After the package and other owned qualification processes finish, a separate
full-suite run passes all 2,464 tests under the same 240-second supervisor,
with zero failures, errors or skips, an empty failure log, no capture error,
and no timeout. Its summary is
`/tmp/skill2workflow-confirmed-hold-serial-full-20261121/summary.json`.
The earlier timeout remains unexplained and independent; the later pass is
not a causal diagnosis of it. Documentation navigation and whitespace checks
also pass. This closes the scoped loaded-hold confirmation, not the broad
product goal. No live provider execution, remote deployment, release or
maturity change is authorized or claimed by this work.
