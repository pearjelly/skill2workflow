# Fence remote schedule writes at lease takeover

A remote operator request could pass readiness, pause while reading the body,
and write after a replacement obtained the same scheduler database's lease.
Real authenticated HTTP tests reproduced successful writes after takeover
for create, update, patch, prefix repair, enable, retirement and explicit
uncertain-dispatch review. A past readiness check is not a write fence.

Capture the recovery generation before readiness. On every remote scheduler
write, obtain the SQLite writer lock, then check that the captured recovery
generation is still current and that the persisted lease still belongs to
the service and has not expired. This shares the serialization boundary
with acquisition by a replacement. A guarded refusal returns the existing
not-ready response, without scheduler mutation or success audit. Existing
read-only routes, local writes, wire schemas, Workflow DSL, and provider
request semantics are unchanged.

Acceptance covers all affected write paths, takeover with the writer lock
already held, expiry with no replacement, same-process recovery, a fresh
post-recovery request, and a successful already-admitted write during
graceful shutdown with the lease intact. Source and installed package tests
exercise the same boundary. This does not advance project maturity or publish
a release.

The focused suites passed 90 tests; the full service module passed 126, and
Python 3.9.6 passed 44 schedule tests. Supervised full discovery passed all
2,259 tests, including installed Quickstart and wheel qualification, without
failures, errors, skips, diagnostic capture errors, or a timeout under the
unchanged 240-second deadline. The private summary is
`/tmp/skill2workflow-scheduler-write-lease-full-20261111/summary.json`.
Documentation navigation and whitespace checks passed. This is local
evidence, not a new remote CI or release verdict.
