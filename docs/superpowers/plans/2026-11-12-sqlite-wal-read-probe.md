# Distinguish cold WAL access from live read-only snapshots

The system Apple SQLite 3.54.0 build refused a true read-only query on a
temporary WAL-mode database before either sidecar existed, despite a writable
parent directory. SQLite 3.51.3 on the same host created its native sidecars
and read successfully. Both builds read committed values from a live WAL
writer in a separate process. This observation does not prove a general
storage fault or imply that a live WAL database should be opened immutable.

Add `sqlite-lock-probe --wal-read`, a separate, value-free report for cold
access and a true `mode=ro` live snapshot. Use only disposable databases; the
writer creates native sidecars, commits while the reader's snapshot is pinned,
and exits after a fresh read confirms the commit and database integrity.
Bound the worker handshake and cleanup. Keep the original probe report and
exit convention, with the new profile reporting both phases independently.

Make the workflow-alias, run-list, run-detail, approval and audit evidence
fixtures commit from an independent WAL writer, rather than reopening the
same database writable from the reader's process. Keep assertions for the
old snapshot, the new committed view and the actual application decision.
No product read path gets a writable or immutable fallback. Keep existing
service-state, journal-mode, Workflow DSL, and backup boundaries.

Acceptance covers both CLI entrypoints, cold failure with a live success,
argument and setup refusal, temporary directory cleanup, installed wheel
qualification, and the formerly failing snapshot checks on the system build.

In the same-file comparison, the system SQLite build created a disposable WAL
database and closed it without either sidecar. Its `mode=ro` query failed. The
SQLite 3.51.3 interpreter queried that same file successfully with `mode=ro`,
and the main database bytes were unchanged after each check. The installed
probe still reports a cold failure on the system build, independently of the
passing live check. It does not mask or repair that platform limitation.

The focused system Python 3.9.6 suite passed 144 tests, including the three
formerly failing snapshots. Six cross-process application snapshot cases
passed ten repetitions (60 cases). Probe, package contract, CLI startup, and
documentation checks passed 52 tests on the default interpreter.

The broader system Python suite that previously failed three snapshots now
passed all 293 cases. The initial full run exposed one installed-wheel
failure: the audit launcher used synthetic module names that a spawned
writer could not import. The launcher now imports the real test modules
under isolated Python with only the repository test root on its path.

Final supervised discovery on Python 3.14.2 passed all 2,320 tests, including
installed-wheel qualification, with no failures, errors, skips, or timeout
under the existing 240-second deadline. Documentation navigation and
whitespace checks passed. The final local summary is
`/tmp/skill2workflow-sqlite-wal-read-probe-final-20261112/summary.json`.
No remote CI run, release, or maturity change is claimed.
