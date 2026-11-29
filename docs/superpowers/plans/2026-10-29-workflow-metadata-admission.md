# Workflow metadata admission

## Evidence and scope

The previous graph-field loop made verified progress: 2,012 final Python tests,
388 Node tests and the native 22-check Quickstart passed, retaining its earlier
failed inventory-contract discovery. The broad product goal remains active.
This loop is backend-only and does not carry forward frontend design work.

Current validation checks only that `workflow` is an object. A real diagnostic
with object id, array name, boolean version and unknown status still returns
no errors. Publication's identity helper can coerce these values with `str`,
while execution retains their original types. A test-first real CLI run with
SQLite and an object id/version reaches `sqlite3.ProgrammingError` while
binding the state row. These are malformed against the existing versioned
metadata schema, not a new Workflow capability.

Enforce non-empty string id/name/version, the existing three status values,
and string description when declared. Keep extra metadata open, valid strings
literal, omitted description supported, report envelopes and the existing
`workflow_metadata_invalid` code unchanged. Do not add a SemVer grammar,
normalization, identity conversion, migration, dependency or execution feature.

## Test-first proof and implementation

The initial ten-test metadata run before compiler changes records 80 failed
assertions and two errors, including the actual SQLite binding failures. After
ensuring the missing-status subtest cannot hide later description cases, the
status/description test produces all 15 expected red cases. The installed-gate
membership check fails separately before adding the class (16 total failures
in that second two-test run). Valid literal metadata and successful-publication
controls are already green.

The validator now checks the five fixed fields immediately after the existing
metadata-object check. Findings retain a literal known code, fixed messages and
declared field paths. Status checks guard type before set membership. All
existing graph, connector, input-contract and policy rules remain. The complete
metadata class joins the existing installed boundary suite with exact-count,
no-skip and failure propagation checks; no earlier case or deadline is removed.

All 321 targeted metadata/graph/compiler/DSL/CLI/control/preflight/explanation/
package/concurrency/inventory tests pass. They include source preservation,
both run storage modes before state creation, preflight/explanation refusal,
JSON/SQLite publication without invalid artifacts/records/runs/audit and
successful exact Unicode identity/extension round-trips. Actual Python 3.10.19
passes all 87 metadata/graph/compiler/DSL/package/concurrency/startup/inventory
checks. Python compilation and Python 3.9 compiler grammar checks pass; grammar
qualification is not an actual Python 3.9 runtime test. Documentation navigation
and diff checks pass. Native installed Quickstart with private package capture
in `/tmp/skill2workflow-metadata.cIM0wV/quickstart/` passes all 22 checks, including
the entire metadata regression class, under the same 60-second package-stage
deadline. Its private package summary reports return code zero, zero stderr
bytes, no truncation and no capture error. The installed compiler byte-matches
current source.

Both the actual source `python -m` and installed console CLI refuse the public
object-id fixture's SQLite run with exit code one and the fixed metadata
message, without creating either requested state directory. Installed execution
runs outside the repository with `PYTHONPATH` removed. The final ten metadata
tests also pass again on actual Python 3.10.19 after narrowing only the schema
test's annotation assertions, so adding harmless schema descriptions does not
create a false regression.

Full discovery passes all 2,022 tests with zero failures, errors, skips,
unexpected successes, truncation or capture errors. The original 240-second
supervisor returns status zero with no timeout, and the retained failure log is
empty. Discovery starts only after native qualification and the installed checks
finish, without an independent wheel build overlap. Completed private evidence is
`/tmp/skill2workflow-metadata.cIM0wV/full-test-diagnostics/summary.json`.
The final documentation navigation and diff checks pass. Existing historical
failure records are unchanged; this local pass does not establish remote CI
completion or explain those earlier failures. The scoped metadata loop is
complete, while the broader product goal remains active.

## Compatibility and limits

Malformed legacy documents missing schema-required metadata, using implicit
scalar/container identity conversion or non-string descriptions now fail
explicitly. Correct source by review and publish a new immutable version when
needed; never rewrite a published artifact or stored run. Valid Unicode
identities, arbitrary string versions, extension metadata and publication's
copied status behavior are unchanged.

CLI run refusal precedes state-store creation. Control-plane construction may
still initialize an empty workspace before a rejected publication; this loop
does not claim zero constructor filesystem effects. Direct executor calls
retain their caller-validation responsibility. This is not complete JSON Schema
coverage, provider readiness, authorization, remote-path compatibility, a
publication-path-policy change, remote CI completion or a maturity/release gate.
