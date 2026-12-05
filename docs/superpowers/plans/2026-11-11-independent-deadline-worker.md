# Independent SQLite deadline worker

A loopback HTTP test reproduced a waiting workflow missing its deadline
while a recurring connector awaited its response. Both operations previously
ran in the same scheduler thread.

Move periodic expiry to one separate worker. Preserve the initial forced
recovery sweep and serialize it with the worker; recheck the active lease
and recovery generation at admission. No deadline pass invokes a connector
or starts a successor. A stale lease probe must not clear a newer recovery
generation. Stop admission at drain and join the deadline and dispatch
workers before stopping heartbeat renewal and releasing the healthy lease.
Partial worker startup must not admit recurring dispatch. Sweep failures
still close readiness and follow the existing fail-closed lease behavior.

The loopback regression now observes the unrelated run and its timeout audit
before the recurring response is released, and verifies that exactly one
recurring request completes. Other regressions cover standby/stale admission,
late lease observations, drain and worker startup failure. The 140 focused
service, telemetry and qualification tests passed, as did the real-process
observability and repository alert-rule checks.

The installed-wheel Quickstart passed all 22 checks. The three-cycle service
soak preserved all 18 triggered runs through four starts; the interrupted
recovery drill recorded one provider attempt and no successor attempt.
Full local discovery passed 2,156 tests with no failures, errors or skips;
the private summary is
`/tmp/skill2workflow-deadline-worker-full-20261111/summary.json`.
Documentation navigation and whitespace checks passed. No remote CI or live
provider was used.
