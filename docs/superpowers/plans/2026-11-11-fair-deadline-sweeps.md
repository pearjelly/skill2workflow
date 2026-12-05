# Fair SQLite deadline expiry and audit repair

Three regressions reproduced on the old code: an expired waiting run behind
a future deadline was repeatedly missed; a nested input field with the same
key as the execution deadline could exclude the run; and a committed expiry
batch whose audit append failed never repaired entries beyond the first page.
The sweep could also duplicate an already-audited workflow timeout when the
original publisher and repair used different timestamps.

Continue each bounded scan by run ID, with an index for status and run ID.
Resolve expiry only from the decoded execution deadline, keep pending
cancellation precedence, and commit expiry before advancing the waiting
cursor. Give historical audit repair its own bounded page so new expiry
traffic cannot consume its budget. Advance the repair cursor only after a
successful audit attempt. Both scans wrap and restart from the beginning
when the process restarts; neither promises per-run latency.

Reuse the durable run-failure timestamp in the initial publisher and the
repair path. Preserve existing terminal audit records, including legacy
timestamps, and use the existing atomic append-if-missing path so repair
and publication can meet without duplicating the terminal record. The
changes do not replay work, reconstruct other audit history, or alter
Workflow DSL, state layout version, or public response schemas.

The focused control, storage, executor, service, and run review suite passed
303 cases. The independent repair budget and installed test registration
were checked separately. The five regression cases are also required by the
isolated wheel qualification.

The installed-wheel Quickstart passed 22 checks in
`/tmp/skill2workflow-fair-deadlines-20261111/`. Full local discovery passed
2,145 tests without failures, errors or skips under the existing supervisor;
the private summary is
`/tmp/skill2workflow-fair-deadlines-full-20261111/summary.json`.
Documentation navigation and whitespace checks passed. No live provider or
remote CI was used.
