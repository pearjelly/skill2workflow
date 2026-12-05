# Guide unconfirmed triggers to recovery, not a fresh key

The SQLite unresolved-claim conflict told operators to use a new key. That
key would be a different request even when the earlier effect already happened.
Replace that advice with a fixed instruction to inspect existing evidence;
retain the `409`, error object, status/reason, fingerprint and execution fence.

The CLI prints a read-only `--receipt-only` next step on stderr when a trigger
attempt yields no trustworthy receipt. It neither claims that an operation
ran nor treats absent evidence as proof that it did not. Preserve the original
safe error and status, known pre-admission refusals, guarded preflight's
`trigger not sent` state and read-only receipt-query behavior. No fallback
request, workflow change, new storage contract, or credential disclosure.

The client now checks complete declared response length and refuses conflicting
HTTP framing. Trigger receipt parsing rejects duplicate object fields on every
mode. Malformed HTTP exceptions translate to fixed errors, not response text.
Tests before the fix reproduce acceptance of truncated JSON prefixes, duplicate
fields, conflicting framing, and an uncaught malformed status line. The real
loopback drill injects receipt-storage failure after a connector receives its
request, then verifies one effect and one run across same-key and receipt-only
recovery. Installed-wheel qualification includes the drill.

The focused post-fix suite passed all 112 cases, and Python 3.9.6 passed the
15 trigger, guarded-submission and receipt-recovery cases. Documentation
navigation and whitespace checks passed.

Final supervised discovery passed all 2,225 cases, including installed
Quickstart and its wheel gate, with no failures, errors, skips, capture
errors or timeouts. The private summary is
`/tmp/skill2workflow-trigger-outcome-full-20261111/summary.json`. This is local
verification; it does not change the release or remote CI status.
