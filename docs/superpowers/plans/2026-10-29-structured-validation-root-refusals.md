# Structured validation root refusals

## Evidence and scope

The previous offline CLI dependency iteration made concrete progress: seven
authoring commands load only their fixed dependencies, all 2,000 tests and
the native 22-check Quickstart passed, and diagnostic records were retained.
This iteration checks the first-use validation boundary, not frontend design
or a new execution capability. The broad open-source product goal stays active.

Current source already returns the structured `workflow_not_object` validator
error for a non-object JSON root. The text CLI handles it correctly, but the
JSON CLI then calls `workflow.get("schema_version")` unconditionally while
building its envelope. This escapes as `AttributeError`, including for array,
null, string, boolean, integer and float roots.

The test-first run of the two new CLI methods produced seven JSON-mode
subtest errors at that exact access; all text cases and object-report
compatibility cases passed. The installed-gate membership test separately
failed before the cases were added to the gate.

## Change

Guard only the envelope's schema-version lookup: for non-object roots it is
`null`. Keep the validator, report keys, error code/message/path/severity,
object-root schema projection, text output, file decoder and exit status
unchanged. Do not catch arbitrary `AttributeError` at the CLI boundary.

Regression tests cover empty and non-empty arrays plus every scalar JSON type
in both formats, checking exact output, refusal status, no root-value echo,
unchanged input bytes and no new files in the input directory. Valid,
missing-schema and unsupported-schema object roots must exactly match the
existing structured validator's results. Both methods join the existing
installed-runtime boundary gate without replacing an old check or relaxing
any limit. Installed qualification proves installed imports, not merely
source-file membership.

## Verification

All 180 related CLI/startup/DSL-contract/package/concurrency checks pass.
Python 3.10.19 passes the 39 targeted validation/startup/DSL/package checks.
Python compilation and Python 3.9 CLI grammar checks pass; the latter is not
an actual Python 3.9 runtime qualification.

Native Quickstart passes all 22 checks, including the installed boundary's two
new methods, under the original 60-second package-stage limit. Its source-free
private package summary records status passed, return code zero, zero stderr
bytes, no truncation and no capture error:
`/tmp/skill2workflow-validation-roots.dGoIHo/quickstart/package-diagnostics/summary.json`.
The installed CLI file byte-matches current source. Source `python -m` and the
actual installed console executable both reject public array and null fixtures
with the exact expected JSON report, no stderr and exit status one. Installed
commands run outside the checkout with `PYTHONPATH` removed.

Full discovery passes all 2,002 tests with zero failures, errors, skips,
unexpected successes, truncation or capture errors. The original 240-second
supervisor returns status zero with no timeout; the retained failure log is
empty. Discovery starts only after native qualification finishes, without
another wheel build in parallel. Its completed private evidence is
`/tmp/skill2workflow-validation-roots.dGoIHo/full-test-diagnostics/summary.json`.
The final documentation navigation and diff checks also pass.

No release, remote CI completion, maturity-gate advance, DSL revision or new
runtime dependency is claimed by this local loop. Historical failures remain
in their original directories; a later local pass does not explain them.
