# Finite UTF-8 JSON admission

## Evidence and boundary

The existing validator accepted a Workflow extension containing NaN, and the
artifact encoder emitted a nonstandard NaN literal. An escaped unpaired
surrogate passed validation but failed later during UTF-8 encoding. Open-object
trigger input and HTTP JSON bodies also admitted nonfinite values even though
the existing preflight boundary already refused them.

This loop checks newly admitted JSON and final outbound body serialization.
It does not change DSL fields, version, graph authority, byte limits, query
conversion, historical data or general direct-executor context semantics.
The separately requested editor live HTTP guidance, local-font stack and
even notice borders are preserved and regression-tested, not redesigned here.

## Test-first proof

Before implementation, the new 11-method suite produces 59 failed assertions
and two test-harness errors. Fix the assertRaises/subTest nesting so missing
refusals do not cause secondary access errors. A focused four-method run also
proves missing installed-gate membership and encoder/trigger refusals. Its
positive mixed integer/string-key assumption is invalid: the original sorted
canonical encoder already rejects that shape. Correct the test to separate
supported numeric-only and Unicode-string-only mappings; do not widen production
key policy or mistake that assumption for a regression.

## Implementation

A private stdlib encoder uses allow_nan=False and actual UTF-8 encoding, with
fixed value-free errors. Workflow validation probes without mutating objects
and reuses root workflow_invalid, preserving earlier specific schema errors.
The CLI probes decoded values before reporting or initializing state. Trigger
copying keeps its original sorted compact canonical bytes and 1 MiB bound;
artifact encoding retains its unsorted pretty bytes and 2 MiB bound. Final
HTTP body encoding rejects nonfinite literal/mapped values before credentials
and transport, retaining its existing fixed ConnectorExecutionError text.

Require every JsonValueBoundaryTests method in installed qualification without
relaxing test-count, no-skip, process cleanup or existing execution deadlines.
No frontend code or new runtime dependency is needed for this JSON loop.

## Verification

Related source checks pass all 426 Python tests, including the compiler/editor
fixed-code inventory and presentation cases. The selected editor draft, HTTP
inspector/navigation, graph export and input-review suites pass all 183 Node
tests without skips. Original earlier tests and private failure evidence remain
separate; local passes do not establish remote CI completion.

Actual Python 3.10.19 passes 72 JSON/file/publication/startup/package cases.
Compilation and Python 3.9 grammar checks pass for the six changed runtime
modules; grammar is not an actual Python 3.9 runtime qualification.
Documentation navigation and diff checks pass.

Native installed Quickstart in `/tmp/skill2workflow-finite-json.zTwX5d/quickstart/`
passes all 22 checks, including the mandatory complete 11-method JSON class.
The private package capture records return code zero, zero stderr bytes, no
truncation and no capture error under the original 60-second deadline.
The actual installed console command, outside the repository with PYTHONPATH
removed, refuses both NaN and escaped-surrogate files for validation/publication
with fixed exit-one diagnostics, unchanged input and absent requested SQLite
state. Six installed runtime modules byte-match current source.

Full discovery starts only after native qualification terminates, under the
existing 240-second supervisor, and passes all 2,052 tests with status zero
and no timeout. The retained summary records zero failures, errors, skips,
unexpected successes, truncation or capture errors; the failure log is empty.
Evidence is `/tmp/skill2workflow-finite-json.zTwX5d/full-test-diagnostics/summary.json`.
Final documentation navigation, diff checks and example secret hygiene pass.
Owned qualification processes are terminal; earlier failures remain separate.
No remote CI is rerun or declared complete. This scoped loop is complete and
the broad product goal remains active.

## Limits

The decoder retains its existing finite numeric conversion; source spellings
are not made lossless. Numeric-looking strings remain strings. Unsupported
values are never coerced to null/zero or automatically repaired. Reading old
artifacts/state is not a migration or a replay guarantee; investigate unknown
past effects before retriggering. Direct executor callers retain their existing
validation responsibilities, and unrelated storage failure paths are unchanged.
