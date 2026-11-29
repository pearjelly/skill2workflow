# Unambiguous JSON source admission

## Evidence and scope

After the installed editor mapping loop passes 2,056 tests, shared CLI JSON
files and incoming authoring/Bundle members still use ordinary last-wins JSON
decoding. A valid schema_version or graph setting can overwrite an earlier
conflicting declaration without a refusal. Existing Skill declarations and
editor preflight envelopes already reject duplicate fields.

Unify these new-source admission boundaries. Preserve unique-key decoding,
encoding/digests, byte limits, Workflow DSL, existing report codes and historical
runtime-state/artifact readers. Already-decoded dictionaries cannot recover lost
field declarations. This backend-only loop needs no frontend skill or runtime
dependency, and does not claim all other specialized JSON readers are changed.

## Test-first evidence

The first combined run exposes 15 failed assertions plus a secondary test-harness
error: assertRaises context was inspected after its enclosing subTest suppressed
a missing-refusal assertion. Correct that nesting. Also refresh both duplicated
Workflow digest references in the authoring manifest, so the test proves a
fully checksum-matched ambiguity rather than an ordinary integrity mismatch.
The corrected seven-method class then produces 18 failed assertions and zero
errors before implementation. Separately, the installed-membership assertion
fails before the new class is admitted to qualification.

## Implementation and limits

A private object_pairs_hook builds ordinary ordered dictionaries and refuses
an already-decoded key with fixed value-free text. Use it in the shared CLI
reader, both Bundle JSON members and all four authoring members. Existing
Bundle invalid_json and authoring artifact_json_invalid reports wrap the refusal.
CLI imports stay local to the source reader, retaining lightweight help and
authoring startup. No serializers or historical readers are changed.

Equal repeats and escaped-name equivalents are refused. Separate object scopes,
distinct Unicode normalization forms, numeric types and key order remain as
before. Rejected verification/publication never rewrites the source or creates
a new publication destination. Explicit authoring repair still rebuilds from a
trusted Skill, reports the old set invalid and preserves every old member byte
in its sibling backup; preview is non-mutating. This is not a canonical Unicode
policy, signature, automatic repair, transaction for late storage failures or
migration of stored run state.

## Qualification

The initial related reader/publication/finite-value/Bundle/authoring/startup/
package group passes all 93 tests. A broader CLI, authoring-journey, Bundle-doc
and preflight/value group passes 148 checks. Actual Python 3.10.19 passes 82
related cases; compilation and Python 3.9 grammar pass for all four runtime
files (grammar is not an actual 3.9 runtime qualification).

Native Quickstart in `/tmp/skill2workflow-unique-json.GwjgYa/quickstart/` passes
all 22 checks, including the complete mandatory seven-method class. The original
60-second package deadline and no-skip/exact-count conditions remain. Private
capture records return code zero, zero stderr bytes, no capture error and no
truncation. The actual installed console command, outside the checkout with
PYTHONPATH removed, refuses duplicate-file validation and JSON/SQLite publication
with exact fixed text, unchanged input and absent requested state. A valid
public example still validates. All four runtime files byte-match installation.

Full discovery begins after native qualification terminates under the original
240-second supervisor and passes all 2,063 tests with status zero and no timeout.
The retained summary records zero failures, errors, skips, unexpected successes,
truncation and capture errors, and its failure log is empty. Evidence is
`/tmp/skill2workflow-unique-json.GwjgYa/full-test-diagnostics/summary.json`.
Documentation navigation, whitespace and example secret-hygiene checks pass.
Owned qualification processes are terminal. Previous failed evidence remains
separate; no remote CI, release or commit is performed or claimed. This scoped
admission loop is complete and the broad product goal remains active.
