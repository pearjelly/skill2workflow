# Read-only local run discovery

If the initial Quickstart output is lost, the redacted local detail command
still needs a run ID. Existing local summary commands construct the control
plane and offer an unfiltered tail. Add a SQLite-only, read-only discovery
command that uses the existing run-list 0.2.0 contract and its exact status,
workflow-ID and cursor filters. Leave legacy commands and Quickstart argv
unchanged.

`control-run-page` opens only an existing current-layout runs database. It
uses compact summaries and a bounded cursor page, never opens the control
database, and refuses a response that exceeds 64 KiB as printed. Discovery
does not substitute for reviewing the gate or approving it.

The new WAL regression inserted a committed run after the total query and
before the grouped status query. Before the fix, the total was one but the
waiting count was two. The shared SQLite page query now reads totals, grouped
counts and rows in one snapshot. This protects each page, not a frozen series
of pages, and is not a database integrity check.

The tests cover exact filters, two pages, a missing/corrupt store, oversized
UTF-8 output, no control initialization, omitted business data and a real
Quickstart discovery-to-review handoff. Local, storage, dashboard and
authenticated page tests passed (77 cases); the installed-wheel Quickstart
drill passed all 22 checks in `/tmp/skill2workflow-local-run-page-20261111/`.
The installed console command also found the waiting run in the drill's
stopped workspace with source imports disabled.

Full local discovery passed 2,137 cases without failures, errors or skips
under the existing supervisor. The private summary is
`/tmp/skill2workflow-local-run-page-full-20261111/summary.json`.
Documentation navigation and whitespace checks passed. No remote CI or live
provider was used.
