# Two-stage HTTP example

Provide a source-first example with two distinct approval gates and two mapped
HTTP actions. Keep Workflow DSL authoritative; do not change execution or
approval semantics. Reserved `.invalid` origins require explicit replacement
before real use. Neither approval nor replay protection establishes exactly-once
delivery, a distributed-ownership guarantee, or business-outcome verification.

The regression compiles a temporary copy against an owned loopback receiver,
checks both approval and rejection at the second gate, and verifies that replayed
first-gate approve and reject commands cannot decide the second gate. It checks
actual request bodies and decision audit events, then shuts down the receiver.
The installed-wheel qualification admits the full regression class.

The first installed quickstart smoke failed because the new workflow and graph
fixtures were absent from the explicit wheel-data allowlist. Evidence is retained
in `/tmp/skill2workflow-two-stage-http-20261111/package-diagnostics/`. A focused
regression demonstrated the missing entries, which were then added without
relaxing the allowlist. The subsequent installed quickstart smoke passed all 22
checks in `/tmp/skill2workflow-two-stage-http-fixed-20261111/`.

The first full discovery ran 2,132 cases and failed three: two correctly caught
that the static UI inventory had not yet admitted the two new wheel fixtures;
the third captured a SQLite `ResourceWarning` during an unrelated quickstart
preview error assertion. That warning's allocation source was not identified.
The full failure log remains at
`/tmp/skill2workflow-two-stage-http-full-20261111/failures.log`. The static
inventory was updated to match the strict release allowlist; no exposure of
neighboring paths or relaxation of that allowlist is intended.

The second full discovery passed the inventory tests but reproduced the same
resource warning. Its log is at
`/tmp/skill2workflow-two-stage-http-full-fixed-20261111/failures.log`. A focused
Python 3.14 run with allocation tracing and explicit collection identified a
direct SQLite connection in the existing local-review test: the connection
context committed its transaction but did not close it. The test now closes it
explicitly; the same traced reproduction completes without the warning. This
is a test-fixture cleanup, not a runtime behavior change.

Final local qualification: all 2,132 Python tests pass with no failures,
errors, skips or diagnostic capture errors under the unchanged supervisor;
the private summary is
`/tmp/skill2workflow-two-stage-http-full-final-20261111/summary.json`. The
final installed-wheel quickstart smoke passes all 22 checks at
`/tmp/skill2workflow-two-stage-http-final-20261111/`. Example fixture sync,
documentation navigation, workflow secret hygiene and whitespace checks also
pass. This is local evidence, not a remote CI or provider qualification.

## Installed gallery follow-up (2026-11-27)

The fixture was shipped and served but absent from the editor picker. **Two
Approvals** now opens the same bundled DSL through the existing Load Example
action. Every offered option is regression-tested against its expected
relative URL and workflow. An unrecognized option leaves the draft untouched
instead of silently opening Approval Flow. No fixture, schema, connector or
approval semantics changed.

In the installed Chrome UI, detailed input review accepted
`{"case_id":"demo-001"}`; `{}` identified the missing field and both affected
actions. DSL validation still passed independently. Only loopback resources
were observed, with no browser warnings/errors. The final narrow-screen check
at 390 px showed the complete label and `1 field · 1 required`. Installed
Quickstart dry-run with the same input reported both mappings ready and
created no workspace. See [the user-facing walkthrough](../../examples.md#two-stage-http-action).
