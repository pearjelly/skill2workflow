# Deadline sweep observability

Existing readiness and in-flight metrics did not show pending deadlines or
whether a sweep was making progress. Add fixed, authenticated gauges for
eligible due work (one sweep batch plus one at most) and monotonic time since
the last successful expiry-and-audit sweep, or startup. Read the same compact
candidate query as expiry without loading run documents or modifying state.
Omit the due gauge when an older database does not have the index.

Gate the starter alert on scheduler lease ownership and a sustained condition:
either more than one batch is due, or some work is due and no sweep has
completed for over ten seconds. This is a diagnostic signal, not permission
to retry, cancel, or replay work. Use monotonic time for local poll cadence
without changing persisted UTC deadline semantics or lease timestamps.
Existing versioned support-bundle JSON does not change.

Focused tests cover cap, eligibility, missing legacy index, redaction,
monotonic age, failure not marking completion, authenticated metrics and
installed test registration. The real-process observability drill and
repository starter-rule structural check passed. Prometheus is not deployed
by this work; validate the rule with target-version `promtool` before reload.

The installed-wheel Quickstart passed 22 checks in
`/tmp/skill2workflow-deadline-metrics-20261111/`. Full local discovery passed
2,151 tests with no failures, errors, or skips under the existing supervisor;
the private summary is
`/tmp/skill2workflow-deadline-metrics-full-20261111/summary.json`.
Documentation navigation, dashboard smoke and whitespace checks passed.
No live provider or remote CI was used.
