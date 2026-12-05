# Indexed SQLite stable workflow aliases

A stable-alias lookup decoded 12 registry records in the same-workflow
fixture, even though only one record held the alias. Promotion also decoded
unrelated versions. Keep exact version precedence and locate alias holders
through a compact SQLite index. A normal lookup now decodes one record; an
ambiguous lookup stops at two. Promotion reads the target and current holders.

The index and registry rows are maintained in the same transaction for
publication, promotion, deprecation, and replacement. A lookup verifies the
selected registry record and still relies on immutable artifact verification
for execution. Audit failure rolls back the alias move. The exact lookup and
alias lookup share one read snapshot, verified against a concurrent WAL
cutover that introduces an exact version and changes the alias target.

Older current-layout state can be read without mutation and is indexed on
first writable open. A failed backfill rolls back. The optional table is
recognized in backups; no state-layout version, Workflow DSL, or wire format
changes. Mixed old and new writers are not supported.

The focused suite passed 288 tests, including alias replay and concurrent
promotion. An actual SQLite query plan confirmed a lookup by workflow ID and
alias followed by a primary-key registry lookup. The backup/restore drill
passed all eight checks; documentation and whitespace checks passed.
Local restore probes triggered the expected version by alias with and without
the index present in the backup. The installed-wheel Quickstart passed 22
checks. The first full run found an outdated documentation assertion for the
old scan wording; the test now checks indexed selection and the unchanged
artifact verification boundary.

The final full local suite passed 2,160 tests with no failures, errors or
skips under the existing supervisor; the private summary is
`/tmp/skill2workflow-alias-index-verified-20261111/summary.json`. No live
provider or remote CI was used.
