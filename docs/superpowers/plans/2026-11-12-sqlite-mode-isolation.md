# Isolate mixed SQLite connection modes on the reproduced Apple build

The running-service gate reproduced scheduler I/O failure under macOS system
Python 3.9.6 with SQLite 3.54.0. A temporary one-table counter also failed with
two read-only and two writable connections. Uniform URI opening, explicit
`unix` or `unix-posix`, serializing open/close only, and persistent connections
did not resolve the observed failure. Read-only-only and writable-only trials
passed. This does not establish the upstream defect or qualify other builds.

Apply an in-process, per-database connection-mode gate only to the exact
reproduced Apple SQLite source ID. Preserve true `mode=ro` access and the
existing writable modes. Same-mode and separate-database connections can
overlap; a bounded FIFO wait prevents a new same-mode arrival from starving
an older opposite-mode waiter. Hold admission through commit/rollback and
close. Use the shared entrypoint for runtime stores, telemetry, and live
read-only diagnostics. Attached retention reads acquire run-state admission
before control-state admission. Offline backup retains its existing stopped
workspace protocol.

Do not switch the VFS or journal mode, suppress I/O failures, weaken lease
checks, or retry provider effects. SQLite documents that [incompatible VFS
locking modes](https://www.sqlite.org/vfs.html) may not see one another's
locks. The in-process gate is not a cross-process lock. Normal readiness and
recovery still determine whether the service can operate. The disposable
`sqlite-lock-probe` stays unmanaged to expose the underlying behavior.

Acceptance covers the exact-build predicate, independent database progress,
ordered reader/writer handoff, true read-only and existing-only opens, timeout
and exception cleanup, count and integrity checks, and simultaneous live
metrics, go-live and run writes. Installed qualification forces the policy
even where the build predicate would otherwise be false.

On the affected local build, 20 synthetic mode-gated trials completed 500
operations per worker and verified counts and integrity. In the paired live
comparison, each trial ran 16 metrics requests, eight go-live checks, and 12
waiting-run writes concurrently. With the policy disabled only in the test
harness, all 12 trials errored; the first error was `disk I/O error`. With
automatic detection active, all 12 passed. A separate three-cycle real-process
soak under system Python passed with eight triggers per cycle, idempotency
replay/conflict checks, audit consistency and integrity, graceful shutdown,
and persisted state continuity. These are scoped observations, not a claim
that the underlying system SQLite defect has been repaired.

A broader 293-case check on system Python passed 290 cases. Three WAL
snapshot fixtures failed; each also failed with isolation disabled, before
its simulated writer ran. One surfaced `unable to open database file` and
two surfaced the bounded local read refusal. This remains a separate
platform limitation; no read-only, WAL or snapshot assertions were bypassed.

Full supervised discovery on Python 3.14.2 passed 2,316 tests, including
installed-wheel qualification, with no errors, failures, skips, or timeout
under the existing 240-second deadline. Documentation navigation and
whitespace checks passed. The local full-suite summary is
`/tmp/skill2workflow-sqlite-mode-isolation-full-20261112/summary.json`.
No remote CI run, release, or change in project maturity is claimed.
