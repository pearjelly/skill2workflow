# Validate schedule keys before writing new work

The one-shot and recurring authoring paths previously accepted effective keys
that the trigger boundary would reject. The new tests reproduce over-budget
defaults, non-ASCII prefixes, invalid explicit values and unsafe legacy
activation. Share the runtime's nonempty ASCII key check; check the normalized
one-shot key and reserve 26 bytes for recurring occurrence suffixes.

New one-shot writes, recurring creation and full updates reject an unusable
key before mutation. A recurring enable or patch that leaves an old definition
enabled validates its existing prefix. Persisted reads stay compatible,
including list, due selection, disable and full repair with the same cursor.
No existing key is regenerated, no historic state is rewritten, and no
duplicate-trigger or automatic retry semantics change. Keep valid explicit
keys for schedules whose ID cannot supply the default. Raw service refusals
are fixed and value-free; authoring clients fail before network requests.

The compatibility drill found an additional repair blocker: a previously
stored Unicode schedule ID caused the client to fail ASCII HTTP path encoding.
Quote one identifier component in the client and strictly decode it once in
the service before checking the existing safe alphabet and length. A real
service test disables and repairs the Unicode record without resetting its
cursor; encoded delimiters and invalid UTF-8 remain refused.

Focused scheduling, authoring, client and documentation checks pass. The
post-compatibility client/admission suite passed 89 tests and Python 3.9.6
passed 74 scheduler and admission tests. Existing 102-byte default and
prefix dispatch tests still reach the exact 128-byte runtime boundary. The
isolated installed-wheel gate includes the new local and service cases.

Final supervised discovery passed all 2,244 tests, including installed
Quickstart and the wheel gate, without failures, errors, skips, capture
errors or timeouts. The private report is
`/tmp/skill2workflow-schedule-trigger-key-admission-full-20261111/summary.json`.
This is local verification, not a new remote CI or release verdict.
