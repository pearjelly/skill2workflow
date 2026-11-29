# Cross-check compact approval evidence

The tail ordinal check does not detect valid JSON whose node/type/timestamp no
longer agrees with indexed event metadata, or a run summary whose identity,
status or current node disagrees with the corresponding run row. A reviewer
could therefore see contradictory evidence even though the rows are contiguous.
Before implementation, two focused tests reproduce thirteen local/service
failures, including both orphan directions. Private synthetic diagnostics are at
`/var/folders/2c/k3qrmr910nz40_qrg8ts5xrm0000gn/T/skill2workflow-projection-red-8bln2i7d/results/`.

Read and compare the redundant fields within the existing SQLite read snapshot,
without loading full state JSON. Reuse the event writer's normalization for
metadata comparisons. Missing summary with an existing run, an orphan summary,
or a mismatch is unavailable; a genuinely missing run stays not found. Existing
fixed local/503 service errors, event bound, schemas and valid state behavior
remain unchanged. This detects disagreement, not a coordinated database attack,
a full-history fault or a mismatch against the complete state document.

The 186-case local/service, storage and WAL group passes after the change. The
new cases belong to the existing whole-class installed-wheel qualification.
The documentation/package/roadmap group passes 34 checks. Final full discovery
at `/tmp/skill2workflow-projection-consistency.qCVFCv/full/` passes all 2,130
tests with no failures, errors, skips, timeout, unexpected successes, capture
error or truncation; the failure log is empty. The full class runs in the
existing installed-wheel gate. No independent wheel build overlaps discovery,
and no source or test edit follows its start. Only documentation closure and
read-only/syntax checks follow. No production-maturity change or automatic
database repair is claimed.
