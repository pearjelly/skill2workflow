# Name the input correction before creating a Quickstart workspace

## First-use problem

`quickstart --dry-run --format text` used the existing preflight text renderer
without its trusted local input schema. A missing required field or wrong type
therefore produced generic advice even though the same command had just
compiled the declaration that could identify the correction.

## Scoped change

Share Quickstart source admission and preparation between initialization and
preview. Give text preview the schema from that exact compilation, not a
second read of a file that could have changed. Reuse the existing checked
JSON Pointer renderer for declared fields, nested arrays, types and rules.
For unknown fields, name only a verified declared parent; retain generic
guidance when the location cannot be established safely.

Keep the default JSON report and `initialize_quickstart_workspace` result
unchanged. Do not export a schema copy, input values, unknown field names,
local paths or decision commands. Preview still creates no workspace, token,
publication, run or audit and performs no connector request or credential
resolution. Normal initialization retains its approval and location checks.
Workflow DSL, runtime dependencies and project maturity do not change.

## Acceptance

- Required, type and minimum corrections identify a declared nested array
  field, including Unicode and JSON Pointer escaping.
- Replacing the Skill after its accepted read cannot change the guidance;
  the source is read only once.
- Unknown input names and values remain absent. Default JSON remains the
  exact existing preflight 0.1.0 report, with the same ready/blocked exits.
- Unsafe pre-approval effects, missing input files and existing destinations
  remain refusals without provisioning or changing existing content.
- Related source tests, minimum-supported Python 3.9, actual installed-wheel
  qualification, the native Quickstart journey and the complete supervised
  discovery pass without weakening their existing limits.

## Evidence

The targeted regressions first reproduced generic guidance rather than checked
field locations. After the correction, the Quickstart handoff, preview, input
and initialization suites pass 75 tests. Python 3.9.6 passes 65 handoff,
preview, input and documentation tests; a separate documentation, package-gate
and CLI-startup suite passes 46 tests.

The native installed-wheel Quickstart drill passes all 22 existing checks,
including source imports disabled, waiting/resume, authenticated trigger,
readiness, input-preview no-write, and refusal/rejection without HTTP effects.
Its package stage qualifies the whole seven-test handoff class against the
actual installed runtime. Installed `quickstart.py` and `cli.py` byte-match
the source. The qualified 109-member wheel has SHA-256
`ad1315ced08ff01c4e989fc08b565f741c407443c983d3ae454ff04378a4d29e`;
its manifest is under
`/tmp/skill2workflow-preview-guidance.UMaP6k/native/package/`.

A fresh standalone complete discovery passes all 2,468 tests with zero
failures, errors, skips, capture errors or truncation. The original 240-second
supervisor returns status zero without a timeout; no deadline or qualification
membership was weakened. Its private summary is
`/tmp/skill2workflow-preview-guidance.UMaP6k/full/summary.json`.
Documentation navigation and whitespace checks also pass. This is local
qualification, not a remote CI, release or Production Baseline maturity claim.
