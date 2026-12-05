# Give live-service operators fresh guarded decision commands

The offline approval review removed manual ordinal extraction for Quickstart
but left service operators copying an event number from `service-show`.
Add `service-approval-review` on the existing authenticated redacted
run-detail route. The review sends one GET and does not decide or advance a
run. It uses the same normalized origin and token-file path for inspection
and the generated guarded decision commands.

Check that the window count agrees with the summary and that the event tail
is complete for its window and contiguous. A missing or superseded gate
event, a node mismatch, or a display ID at the truncation boundary cannot
produce a decision command. The run-detail client refuses duplicate JSON
object keys; normal responses and their schema do not change. POSIX shell
output safely quotes the arguments, and JSON has a separate additive
contract. Neither report includes the token value or business payloads.

The threaded-service tests use synthetic state on loopback: authentication
failure yields no commands, review makes no decisions, stale commands
conflict, and a fresh approve or reject affects only its reviewed gate.
An isolated HTTP fixture confirms the review uses only GET and refuses an
ambiguous last-wins JSON response. Local review, Workflow DSL, the service
routes, the guarded mutation behavior and the state layout stay compatible.

The focused suite passed 138 tests, Python 3.9 passed the four new cases,
and the isolated Linux container passed all 19 approval cases. The package
qualification admits the same service review class. Documentation navigation
and whitespace checks passed. No real provider or deployment was used.

Full local discovery passed all 2,193 tests, including installed-wheel
Quickstart, with no failures, errors, or skips. The private summary is
`/tmp/skill2workflow-service-approval-review-full-20261111/summary.json`.
No remote CI was dispatched.
