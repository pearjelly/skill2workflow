# Upstream compatibility check: already-waiting approvals

**Decision: do not qualify an in-place upgrade of a run waiting at its second
gate on the basis of fresh-run tests.** The local editor example itself
round-trips; the mixed-version test below identified a separate persisted
approval/audit issue, since fixed and retested in the local candidate.
Neither branch was merged, published, or run against real service data.

## Fixture compatibility

The local working tree is based on `03aa8d114564e5f7aab09afa9ffa76953d90f24b`
with uncommitted changes. The remote main checked on 2026-11-27 was
`c09dda2f473ee47c9838cc088ebeb80b904ce428`. Each validator was run in a
separate process with its own source against each checkout's eight DSL examples:

| Fixture source | Local validator | Upstream validator |
| --- | ---: | ---: |
| Local | 8/8 | 4/8 |
| Upstream | 7/8 | 8/8 |

Upstream rejects the local sales, support, risk-review and operations fixtures
with `connector_request_missing`. Keep that upstream admission rule when
integrating; use an explicitly incomplete *draft* to test editor guidance,
not a publishable workflow with an invented endpoint. Local does not support
upstream's DSL 0.2 risk-routing example. Do not downgrade it to 0.1.
Both compilers produced the local two-stage example unchanged, and both
visualize/write-back journeys returned the original DSL (parsed JSON equality).

## Runtime and upgrade evidence

In a fresh private SQLite workspace, approval at the first gate sent exactly
one POST to an owned loopback receiver. Locally, rejecting the second gate
stopped there; approving it sent the second POST. On the upstream checkout
both second decisions instead returned a still-waiting run; no second POST or
decision audit appeared. Its unguarded resume API is not equivalent to the
local observed-waiting-sequence API.

The executor records `human_gate_waiting`. Upstream's resume audit projection
looked for `run_waiting` in the durable run, fell back to the current clock
and mistook a different timestamp for missing evidence. An isolated candidate
that used the durable timestamp passed both fresh loopback paths and 89
control-plane, decision, agent and example tests. That did **not** qualify
its upgrade behavior. Results **before** the local recovery fix:

| Writer → reader | Result after a single explicit rejection at gate two |
| --- | --- |
| Local → same local | Failed as intended; 2 decisions, 2 waits, clean audit |
| Base `03aa8d1` → pre-fix local | Still waiting; 1 decision, 3 waits, audit needs attention |
| Upstream → isolated timestamp fix | Same duplicate wait as base → local |
| Isolated fix → same fix | Failed as intended, clean audit |

Both JSON and SQLite reproduced each upgrade outcome. The old audit prefix was
preserved; it was the *additional* wait row that made the audit inconsistent.
A separate interruption before the old writer's decision audit append correctly
required a repair-only call. Treat that genuinely missing batch differently
from a complete legacy batch written with a different timestamp.

## Local fix and retest

With base `03aa8d1` as the writer and the updated local checkout as the
reader, one explicit rejection at the waiting second gate now ends the run
as `failed` on both JSON and SQLite. Both had exactly two waits, decisions
`[true, false]`, a clean audit, and the original rows in their original order.
The same handoff passed with the reader imported from the installed wheel.
The reader accepts the old UTC timestamp only on the last row of an otherwise
matching ordered decision batch at the expected position, never on the
decision or connector records. There is no migration or historical rewrite.

Regression tests distinguish a missing batch or suffix (an unguarded call
repairs only) from a contradiction encountered during recovery (no decision
or repair, HTTP 409). The guarded current-gate path can still approve and
continue. These results cover the tested local handoff, **not** an upgrade to
the divergent upstream service or a new DSL compatibility claim.

Initial qualification: 92 focused Python tests (DSL, examples, HTTP
preflight, approvals and packaging) passed, as did the installed package
gate. The first local full-suite run hit the existing 240-second limit without
a completed report. Its cause was not established.

Subsequent local qualification used the [private progress snapshot](../../production-baseline-evidence.md#private-unit-test-failure-diagnostics).
It exposed a separate test gap: the go-live audit fixture reported the expected
refusal even when its independent writer timed out without committing. The
fixture now uses WAL in its disposable workspace and checks both the committed
write and the second read page. With that correction the full Python unit
check finished in 226.94 seconds under the unchanged 240-second supervisor:
2,513 tests passed, no skips or capture errors. This is not a new remote CI
result or a pass of the entire 19-check production-baseline bundle.

## Reproduce without user data

Run from this checkout with trusted sources and Python 3.9+:

```bash
python3 scripts/two_gate_upgrade_smoke.py --baseline-checkout .
python3 scripts/two_gate_upgrade_smoke.py --baseline-checkout /path/to/old-checkout
```

The candidate defaults to the current script's checkout; override with
`--candidate-checkout /path/to/candidate`. Each stage starts a fresh isolated
interpreter using only its named project source for the runtime. The probe
creates temporary state with two manual gates, no external actions, and never
accepts an existing service state directory. It makes one legacy API decision,
does not retry, and checks the original audit prefix as read by the old writer.
Exit 0 means the tested handoff passed, 1 means the observed outcome differs,
and 2 means the probe could not run to a verdict. This is not a concurrency,
replay, production migration, or general backward-compatibility certificate.

## Integration order

1. When porting, preserve the durable timestamp and the local reader's
   distinction between complete, interrupted and contradictory evidence.
   Keep tests for both unguarded repair-only and guarded current-gate calls.
2. Repeat the mixed-version probe in addition to fresh approvals, interrupted
   audit writes and upstream's DSL 0.2 decision/Agent regressions before
   considering transfer of the editor gallery, loader and matching fixtures.
3. Port by capability on an isolated integration branch, not by replacing
   upstream modules. Of 113 overlapping literal paths in this comparison, 66
   merged as text, 29 had textual conflicts, 17 were locally edited paths
   removed upstream (including moves), and one configuration was independently
   added. Textual success says nothing about the stricter validator or runtime
   behavior above. The ordinary rename-aware tracked overlap was 107.
