# Indexed SQLite deadline sweeps

The fair sweep previously decoded a page of waiting states even when most
were not due. Historical timeout reconciliation decoded whole states before
checking whether their audit event existed. A deterministic fixture measured
six full decodes for one due run.

Maintain an additive, derived index of waiting deadlines and terminal
workflow-timeout run IDs in the same SQLite transaction as state writes.
Select due rows by normalized microsecond deadline and run ID. Filter
pending cancellations first, and recheck the authoritative run state under
the existing immediate transaction. The audit page reads IDs first and loads
full state only to repair missing evidence. The same fixture now decodes one
run. SQLite query-plan inspection confirmed a due-index range search and a
timeout-index cursor search, without sorting all waiting runs.

Old current-layout databases build the index once on writable open. Test
backfill rollback and retry, timezone-equivalent instants, microsecond
ordering, future-deadline recheck and terminal transitions. Backups recognize
the optional table and retention removes its rows only from the retained
copy. Keep the state layout identity, wire formats, lease and approval rules
unchanged; stop old writers before using the upgraded workspace.

The targeted suite passed 213 cases, and documentation and whitespace checks
passed. The new tests are included in isolated wheel qualification.

The installed-wheel Quickstart passed 22 checks in
`/tmp/skill2workflow-deadline-index-20261111/`. The backup/restore and
retention smoke drills also passed (eight and seven checks). Full local
discovery passed 2,148 tests without failures, errors or skips under the
existing supervisor; the private summary is
`/tmp/skill2workflow-deadline-index-full-20261111/summary.json`. No live
provider or remote CI was used.
