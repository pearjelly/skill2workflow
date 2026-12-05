# Reviewable Workflow Releases

Loop 71 adds a bounded review step between publishing an immutable workflow
version and moving a stable trigger alias. The control plane can compare two
published versions without copying their titles, instructions, connector
requests, input values, or other workflow content into the diff output.

## Structural Diff

Bundle and published-version comparisons distinguish JSON values even inside
nested arrays and objects: a boolean `true`, an integer `1`, and a decimal
`1.0` are different in the parsed DSL. Object key order is ignored. Nodes
and edges are matched by ID, but array order inside a node (such as a request
body) is significant. This is a structural comparison, not a prediction that
every change will alter the business outcome.

For unpublished DSL files, use [`diff BEFORE AFTER`](authoring.md#compare-two-local-drafts)
instead. It does not require a version bump or a registry.
For two Markdown revisions, `diff --skills BEFORE AFTER` returns those same
checksums without writing either DSL file. Compile from the same candidate
path before using its reviewed checksum below.

### Publish a reviewed local draft

When reviewing a draft, save `to.candidate_checksum` from the diff report
with your decision. Use that recorded value when publishing the file:

```bash
skill2workflow publish after.json --state-dir ./control --storage sqlite \
  --expected-candidate-checksum "$REVIEWED_CHECKSUM"
```

Do not calculate a new checksum from the incoming file at publish time. If
someone edited it after review, the command exits nonzero without opening
the state directory or appending an audit event. Compare the revised draft
and review the change before trying again. JSON formatting and the source
`workflow.status` do not change the candidate; the published status is always
`published`. A matching pin does not replace an existing immutable version,
authorize publication, or trigger a run.

`authoring-publish` and `bundle-publish` accept the same option. They still
verify their entire source first. For a Bundle, the candidate checksum
identifies the DSL that will be published; [the archive digest](workflow-bundles.md#hand-off-the-exact-archive-you-reviewed)
identifies the exact bytes handed over. You can require both. Omitting
`--expected-candidate-checksum` preserves existing publication behavior.

### Compare published versions

Run the diff against exact published versions:

```bash
skill2workflow workflow-diff workflow_approval_flow \
  --from-version 0.1.0 \
  --to-version 0.2.0 \
  --state-dir /var/lib/skill2workflow \
  --storage sqlite
```

From a source checkout, prefix the command with
`PYTHONPATH=src python3 -m skill2workflow.cli`.

The output contract is
`skill2workflow-workflow-diff-0.1.0`, published at
[`schemas/workflow-diff-0.1.0.schema.json`](../schemas/workflow-diff-0.1.0.schema.json).
It contains the two immutable version records (status, checksum, and aliases),
the changed sections, and added/removed/changed node and edge identifiers. It
contains no node titles, descriptions, connector URLs, request bodies,
credentials, trigger inputs, or arbitrary field values. Both artifacts are
integrity-checked before the diff is produced.

`changed: false` is a valid result when the parsed Workflow DSL values are
equivalent. Version numbers and publication metadata are intentionally not
counted as workflow-content changes.

## Compare-And-Swap Promotion

When multiple operators may be preparing a release, protect the alias move
with the version observed during review:

```bash
skill2workflow promote workflow_approval_flow \
  --version 0.2.0 \
  --alias production \
  --expected-current-version 0.1.0 \
  --state-dir /var/lib/skill2workflow \
  --storage sqlite
```

The promotion succeeds only when the alias still points to exactly the
expected published version. A missing, ambiguous, or different current target
returns the fixed error:

```text
workflow alias precondition failed: <workflow_id>@<alias>
```

The failed operation does not mutate aliases or append a promotion audit event.
Omitting `--expected-current-version` preserves the original explicit
single-operator promotion behavior. The target artifact is still integrity
checked before any alias metadata changes.

For SQLite-backed self-hosted state, the compare-and-swap check, alias updates,
and `workflow_promoted` audit row are committed by one `BEGIN IMMEDIATE`
transaction. If two operators review the same current version concurrently,
exactly one matching promotion can commit; the other observes the new alias
target and receives the fixed precondition error. A failed transaction leaves
both the alias registry and the audit chain unchanged. This is the production
concurrency contract; JSON storage remains the dependency-light local
evaluation mode and does not provide cross-process transaction coordination.

SQLite promotion reads the target directly and looks up only the records
holding the selected alias. It does not decode unrelated versions, even
those belonging to the same workflow. Registry updates, alias index changes,
and the audit append commit together; a failed audit write does not move
the alias. The index does not replace target artifact verification.

## Atomic Publication and Deprecation

SQLite publication inserts one immutable workflow registry record and its
`workflow_published` audit row in one transaction. Concurrent publication of
different versions therefore preserves both records instead of allowing a
stale full-index write to erase one. Concurrent publication of the same
version is idempotent when the artifact checksum matches; different content
for an existing version fails with the immutable-version error.

Deprecation uses the same single-record transaction. Removing aliases, marking
the version deprecated, and writing `workflow_deprecated` either all commit or
none commit. A failed audit append leaves the registry status unchanged, and a
retry can safely complete publication or deprecation.

Use [`workflow-artifacts.md`](workflow-artifacts.md) after a failed publication,
manual state copy, or crash to inspect the separate filesystem half of the
publication boundary. The report is bounded and value-free; it does not
repair or delete artifacts.

## Boundary

This is an operator review aid and a SQLite-backed local optimistic-concurrency
guard. It is not a policy engine, approval workflow, semantic business-risk
analyzer, automatic canary, health-based rollout, rollback controller,
signature, or multi-tenant release service. Operators remain responsible for
reviewing the published diff and choosing the target version. JSON registry
writes remain the dependency-light local evaluation mode and do not claim
cross-process transaction coordination.
