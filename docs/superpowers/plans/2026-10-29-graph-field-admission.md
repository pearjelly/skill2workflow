# Graph-field admission before topology

## Basis and scope

The previous iteration fixed non-object JSON report generation and finished
with all 2,002 tests and the native 22-check Quickstart passing. It is concrete
progress, not a wait. The next first-use gap is inside object-root Workflow
documents: graph-field arrays/objects reach sets and dictionaries before their
type is checked. This produces `TypeError` in CLI validation and preflight,
and only a generic local-editor refusal. Invalid scalar identifiers can also
be accidentally accepted or fail later during sorting/joining.

Versioned `schemas/workflow.schema.json` already requires non-empty string
node/edge ids, entry and endpoints, plus string node types and connector ids.
Add structural admission before graph indexing, without adding fields, a DSL
revision, coercion, dependencies or executable node types. Retain literal
string extension ids, Unicode and punctuation, optional null transitions,
existing empty-string transition diagnostics and missing/null/empty connector
binding errors. This is not full JSON Schema implementation.

## Test-first evidence and implementation

The first nine new tests run before compiler edits: 52 failed assertions and
63 errors, including actual unhashable-key exceptions in the validator/CLI,
preflight/publication failures and a generic HTTP 400 rather than located
editor findings. The original well-shaped topology/string compatibility
checks remain useful controls. The installed-gate membership test separately
fails before adding the new class.

A fixed helper now checks entry, each object node's id/type/declared target/
connector id, then each object edge's id/endpoints. If there are shape errors,
return already-collected root/input-contract findings plus all shape findings
before topology. Otherwise the prior uniqueness, transition, reachability,
connector and policy checks are unchanged. No broad TypeError catch, key
coercion, source mutation or runtime fallback is added.

The new class covers container/scalar values, missing/null/empty required
fields, aggregate source ordering, literal strings/extensions/nulls, prior
topology messages, both CLI formats and file preservation, both preflight
versions before credential/transport calls, JSON/SQLite publication with no
new artifacts/records/runs/audit, and a real loopback source-free validation
response with node ordinals. A tenth contract check confirms the schema
already declares the string requirements. It is not claimed as a pre-edit
failure. The entire class is required in installed qualification, with the
existing exact-count/no-skip/failure propagation gate preserved.

## Verification

The initial 33 structure/compiler/DSL tests pass after implementation. The
broader 326 CLI/preflight/control/UI/visualizer/example tests pass, as do the
76 final package/concurrency/structure/compiler/DSL/startup checks. Actual
Python 3.10.19 passes the 67 package/concurrency/structure/compiler/DSL checks.
Compilation and Python 3.9 compiler grammar checks pass; the grammar check
does not qualify an actual Python 3.9 interpreter. Documentation navigation
and diff checks pass. Example secret hygiene also passes with no findings.

Native installed Quickstart passes all 22 checks, including every one of the
ten structure cases. Its private package summary in
`/tmp/skill2workflow-graph-shapes.CCJKMQ/quickstart/package-diagnostics/summary.json`
records a pass, return code zero, zero stderr bytes, no truncation and no
capture error under the unchanged package deadline. The installed compiler
byte-matches source. Source `python -m` and the actual installed console
executable both return the exact `node_id_invalid` report at
`["nodes", 0, "id"]` with exit status one and no traceback for a public
array-id fixture. The installed console runs outside the checkout with
`PYTHONPATH` removed.

First full discovery runs under the original 240-second supervisor, only
after native qualification finishes and without an independent wheel build
in parallel. Its private evidence directory is
`/tmp/skill2workflow-graph-shapes.CCJKMQ/full-test-diagnostics/`.

That first discovery is **failed**: 2,012 tests, one failure, no errors/skips,
truncation or capture error. Preserve `full-test-diagnostics/`. The failing
test is the compiler-to-editor error-code allowlist contract, which requires
every `_validation_error` code to be a literal. The initial helper's generic
code argument cannot satisfy that static contract, and the seven new codes
are absent from the browser's fixed allowlist. Refactor only the helper's
finding construction to literal code call sites; retain the static test
unchanged. It then fails with precisely those seven missing browser codes.
A new browser-module case separately fails before the allowlist edit, proving
that validate/save refusals otherwise show generic fallback instead of the
known structural reasons. Add only the fixed codes to the existing allowlist;
unknown server codes must remain generic, and failures must block export.

This small frontend compatibility follow-up uses Impeccable harden/polish and
the existing Operate surface. Current source was inspected in an owned hidden
in-app browser before the edit. Preserve CSS, markup, copy patterns, fonts,
layout and all unknown-code guards. Missing global design files are existing
drift and remain outside this narrow task. No original failure is cleared by
the earlier native pass; the final installed wheel and full suite need fresh
qualification after this correction.

After the correction, all 388 Node cases and the 65 targeted structural/API/
diagnostic/package Python tests pass. Fresh native Quickstart in
`quickstart-final/` passes all 22 checks with the unchanged package deadline;
private diagnostics again record return code zero and no stderr/capture error/
truncation. Its compiler and editor script byte-match current source. The
separate installed `--browser-module-tests` recovery drill passes all 30 cases,
12 diagnostic cases, two legacy cases and 11 CLI cases, plus all its browser
modules against actual served wheel assets, including the new validate/save
shape-code refusal and correction case.

One batched inspection on that actual installed editor confirms the real
array-edge-id refusal for Validate DSL and Save DSL, plus readable wrapping
and no page-width overflow at native 1280x720, 390x844 and 640x900. Existing
Avenir text is 13px/19.5px, with even 1px notice borders and measured contrast
5.75:1. Corrected source imported through the file chooser clears the error;
Enter on Validate DSL reaches Workflow valid with visible focus and no captured
console warnings/errors. These are synthetic QA captures, not shipping imagery:
`graph-shape-desktop.png`, `graph-shape-mobile.png`, `graph-shape-640.png` and
`graph-shape-corrected.png` in the iteration's private work directory.
No true 200% zoom or browser-download completion is claimed. Module assertions
prove invalid save produces no download and preserves the source/graph snapshot.
Viewport overrides are reset, the owned tab closed and both owned previews
terminated with their original process handles confirmed terminal.

The skill-requested single manual detector pass over `web/app.js` returns
`[]`, with no ignores added. The in-thread finish review finds no further
material visual changes necessary; preserve the incumbent typography, notice
pattern, unknown-code fallback and validation ownership. Actual Python 3.10.19
passes all 68 final structural/compiler/DSL/package/concurrency/inventory
checks. Final discovery in `full-test-diagnostics-final/` passes all 2,012 tests
with zero failures, errors, skips, unexpected successes, truncation or capture
errors. Its original 240-second supervisor returns status zero and no timeout;
the retained failure log is empty. It starts only after the final native/module/
browser checks finish, with no independent wheel build in parallel. The first
failed `full-test-diagnostics/` record remains unchanged. Final documentation
navigation and diff checks pass. This closes the scoped implementation loop,
not the broad product goal, a remote CI run or a release/maturity gate.

Existing malformed artifacts that relied on non-string/missing/empty ids now
fail explicitly when validated, preflighted or republished. This tightening
aligns with the existing public schema and requires manual correction/new
publication version, never automatic conversion or mutation of immutable
artifacts. It does not retrofit validation into direct executor calls or
rewrite historical stored runs. All public compatibility fixtures remain
valid. The broad product goal stays active; no release, remote CI completion
or maturity-gate advance is claimed.
