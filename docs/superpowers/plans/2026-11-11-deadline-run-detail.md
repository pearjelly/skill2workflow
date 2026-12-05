# Correct deadline flags in redacted run detail

The executor and service sweeper persist a terminal `run_failed` event with
a fixed deadline code and no raw error string. Redacted detail previously
looked only for error text, so both the event and its node could report
`has_error: false`. Actual workflow, execution and node deadline runs
reproduced this in SQLite and JSON detail; the authenticated read after
a service sweep reproduced it too.

Recognize the three fixed codes only on failure events in the selected tail,
and set the existing flags for the event and its matching node. Do not return
the codes, timeout values or raw payloads; do not alter execution, storage,
approval or response contracts. A recorded rejection and arbitrary stored
codes are not classified as deadline failures.

The focused suite passed 55 tests covering the three deadline types, ordinary
rejection, the authenticated service sweep, and earlier approval and redaction
regressions. Documentation navigation and whitespace checks also passed.

The installed-wheel Quickstart passed all 22 checks in
`/tmp/skill2workflow-deadline-detail-20261111/`. Full local discovery passed
2,140 tests without failures, errors or skips under the existing supervisor;
the private summary is
`/tmp/skill2workflow-deadline-detail-full-20261111/summary.json`.
No live provider or remote CI was used.
