# Value-free local approval result

The generated Quickstart inspection command omits business input, but the
previously generated approval command printed the entire resumed run state.
That state may contain business input and retained connector results. Add an
opt-in `resume-published --summary` success projection and use it in newly
generated approval argv. Keep unflagged output, decision semantics, existing
guards, state and Workflow DSL unchanged; existing saved argv is not rewritten.

The fixed `skill2workflow-resume-summary-0.1.0` projection contains only a
schema version and normalized status. It is computed from the returned state
without a second read after the decision and does not expose identifiers,
input, events, results or provider text. Unknown status becomes `other` rather
than causing a new post-decision error. It does not redact error messages,
files, storage or other commands. A missing response after a decision is an
unknown outcome, not evidence of failure or permission to retry blindly.

Tests cover unchanged legacy output, status normalization and value exclusion,
both decisions across the real two-gate loopback journey, stale-command refusal,
generated argv and its installed-wheel execution. The initial focused tests
failed before the option and new argv were implemented. The installed
Quickstart smoke passes all 22 checks in
`/tmp/skill2workflow-resume-summary-20261111/`. No live provider was called.

Full local discovery passes 2,133 cases with no failures, errors, skips or
diagnostic capture errors under the existing supervisor; the private summary
is `/tmp/skill2workflow-resume-summary-full-20261111/summary.json`. The
documentation checker and whitespace check pass. This does not establish
remote CI, provider readiness or a new Workflow DSL contract.
