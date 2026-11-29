# Guide the first waiting run from a terminal

The bundled first run correctly pauses for approval. Its existing JSON result
is useful to automation, but a person must extract and quote paths and IDs
before moving from the first waiting result to inspection and a decision.

Add an opt-in POSIX-shell handoff with `quickstart --format text`. Use the
existing exact redacted inspection and initial guarded approval argv, present
rejection separately, and provide a read-only refresh for a later gate. Label
the separate business review and service-stopped decision boundary. Print
service checks and start commands without running them. The README uses this
format for the first interactive journey.

Leave default JSON, its schema, exit statuses, approval guards, and Workflow
DSL unchanged. Preview can show the existing readiness summary in text and
still does not create a workspace or emit follow-up commands. Refuse unsafe
resolved paths or paths that the requested output encoding cannot represent
before provisioning rather than losing the handoff after creating a run.

Acceptance covers real POSIX argument parsing, redacted inspection, separate
approval and rejection, fresh guarded commands, token and input-value omission,
source-free pre-bootstrap refusal, and matching ready/blocked preview exits.
The installed package runs the same tests.

The final supervised discovery passed 2,306 tests, including installed-wheel
qualification, with no failures, errors, skips, or timeout under the existing
240-second limit. The focused Quickstart, package, and documentation suite
passed 98 tests, and the Python 3.9.6 Quickstart suite passed 41. A separate
source CLI run confirmed that the printed inspection and service-doctor
commands returned `waiting` and `ready`. Documentation navigation and
whitespace checks passed. The local full-suite summary is
`/tmp/skill2workflow-quickstart-terminal-handoff-full-20261112/summary.json`.
No remote CI run, release, or maturity change is claimed.
