# Recover a saved trigger receipt without another trigger

An unconfirmed trigger response does not tell the operator whether admission
or a connector effect already occurred. A same-key submission can start a run
if the original never arrived; it also depends on the version or alias still
being eligible. Reproduced the missing lookup with real SQLite service tests
before adding the route and client flag.

`service-trigger --receipt-only` matches the existing bounded SQLite claim
by workflow, original requested version/alias and key, then validates its
fingerprint against the same source and canonical input. It never looks up the
current workflow, claims a key, runs a connector, or changes run/audit state.
Keep the original compact response and its historical run status. Refuse
unknown, conflicting, unresolved and corrupt evidence without suggesting a
new key or resubmitting. Unsupported servers have no fallback write.

The bounded POST body keeps the input and key out of URLs. Authentication,
strict object shape, JSON uniqueness, safe path components, byte limits and
`no-store` apply. Compact transport keeps a saved receipt at the existing
64 KiB ledger boundary readable. Telemetry uses one fixed route label without
expanding the support-bundle schema or recording input values. No Workflow
DSL, SQLite schema, default execution or maturity changes are required.

The real loopback service checks an unconfirmed response, alias removal and
version deprecation, missing/pending/conflicting/malformed receipts, strict
request admission, and the exact receipt byte boundary. It observes no
additional run, claim or audit event. The client unit test checks that an
unsupported route does not cause a fallback request.
The focused suite passed 124 cases; Python 3.9.6 passed 21 trigger, receipt
and telemetry cases. Documentation navigation, whitespace and example secret
hygiene checks passed. The installed wheel gate runs the new cases in its
isolated trigger/recovery batch.

Final supervised discovery passed all 2,221 cases, including installed
Quickstart and its wheel gate, with zero failures, errors, skips, capture
errors, or timeouts. The private summary is
`/tmp/skill2workflow-trigger-receipt-full-20261111/summary.json`. This is local
qualification, not a remote CI or release verdict.
