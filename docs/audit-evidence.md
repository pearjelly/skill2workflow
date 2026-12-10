# Bounded Local Audit Evidence Export

`audit-evidence` creates one new, owner-only JSON file for a reviewed audit
window. It is for controlled evidence handoff from a self-hosted SQLite
runtime; it is not a backup, an audit archive, a remote download API, a
signature, or a claim of complete historical export.

## Preconditions and command

The command verifies the complete local SQLite audit chain and reads the
bounded page from the same read-only snapshot. A concurrent append cannot put
events newer than the verified chain head into that export. It writes nothing
if the chain is not `valid`; missing state and unsealed legacy chains are not
initialized or migrated by this command. JSON/JSONL state is intentionally
rejected. The snapshot describes one point in time, not later changes. Long
verification may delay writers depending on SQLite journal mode.

```bash
skill2workflow audit-evidence \
  --state-dir /var/lib/skill2workflow \
  --output /var/lib/skill2workflow-evidence/audit-window.json \
  --max-items 100
```

Use exact optional filters to minimize the handoff:

```bash
skill2workflow audit-evidence \
  --state-dir /var/lib/skill2workflow \
  --output /var/lib/skill2workflow-evidence/run-window.json \
  --max-items 25 \
  --workflow-id workflow_approval_flow \
  --workflow-version 0.1.0 \
  --run-id run_... \
  --event-type connector_failed
```

`--max-items` is mandatory-bounded to 1 through 100. The file contains the
fixed `skill2workflow-audit-evidence-0.1.0` envelope, a value-free audit-chain
integrity result, and the existing redacted
`skill2workflow-audit-event-list-0.1.0` page. Its `window.total`,
`window.returned`, `window.truncated`, and opaque `window.next_cursor` disclose
that it is only one page. Operators must not describe a truncated page as a
complete audit history.

The process stdout is intentionally smaller still: output path, event count,
truncation flag, and chain head digest. It never prints audit event values.

## Independent offline verification

The recipient can validate a received private file without access to the
runtime state directory:

```bash
skill2workflow audit-evidence-verify \
  /var/lib/skill2workflow-evidence/audit-window.json
```

The verifier accepts only an owner-only, regular non-symlink JSON file below
1 MiB. It checks the fixed allowlist, value-free valid-chain declaration,
bounded event fields, exact filter correspondence, ascending page sequence,
and cursor/truncation consistency. Its compact output contains only `valid`,
event count, truncation, and head digest. The public shape is published as
[`schemas/audit-evidence-0.1.0.schema.json`](reference.md#standalone-json-schemas "audit-evidence-0.1.0.schema.json").
Invalid UTF-8, JSON, or parser depth errors are reported with fixed text rather
than parser details. The file verifier compares exceptionally long JSON integer
tokens without converting them to arbitrary-precision integers. This preserves
the existing integer contract without depending on interpreter conversion
limits. The byte limit is not a time limit: run verification of untrusted files
under an operator-controlled time and resource limit when that matters; the
verifier does not impose one itself.

This is a structural/redaction check, not an authenticity signature, proof of
the exporting host, proof that the page was a complete history, or a fresh
verification of the source SQLite database. Keep the expected digest or use an
operator-approved authenticated channel when provenance matters.

To additionally check that the envelope is arithmetically consistent with a
first page from the declared chain, opt in:

```bash
skill2workflow audit-evidence-verify /path/to/audit-window.json --check-page-consistency
```

This checks the page total against the declared chain count, the expected
first-page length and truncation, and the cursor against the oldest returned
sequence. Filtered totals may be lower than the chain count; sequence numbers
may have gaps after retention. It cannot prove that the page came from the
declared chain or from one snapshot, and it is not an authenticity check.
Earlier `0.1.0` exporters read the chain and page separately, so concurrent
writes could produce a structurally valid file that fails this optional check.
The default verifier preserves that historical count behavior. As required
by the schema, a boolean `window.returned` is rejected even though older
verifiers could mistake it for an integer. New exports perform the optional
consistency check before writing the file.

## Sensitive-data and filesystem boundary

The page has the same allowlisted projection as the remote audit-event tail:
safe identifiers and lifecycle status may appear, but Workflow DSL, trigger
context, connector metadata/results, credential values, raw provider errors,
and arbitrary audit payload keys are excluded. Review the generated file before
sharing; redaction reduces exposure but does not transform operational IDs into
anonymous data.

The output must be a fresh path. The command rejects an existing regular file,
symbolic link, or non-regular target rather than overwriting it. It creates
missing parent directories as owner-only, rejects unsafe parent components, and
uses descriptor-anchored no-follow checks plus a private temporary file, fsync,
and atomic publish. Treat the resulting `0600` file as private business
evidence. Do not place it in the repository, issue tracker, or a shared public
directory.

An invalid chain, legacy JSON/JSONL state, unsupported local filesystem safety
primitives, malformed filters, or output failure leaves no export. The command
issues no SQL writes to the source database and does not repair its audit chain.
SQLite may nevertheless create or retain `-wal` and `-shm` sidecar files when
reading a WAL-mode database; read-only SQL does not promise zero filesystem
changes. The command does not retry connectors, acquire a scheduler lease,
upload evidence, sign/encrypt output, or reconcile provider outcomes. Use the
verified offline backup path for durable full-state retention.

## Evidence

```bash
PYTHONPATH=src python3 -m unittest \
  tests.test_audit_evidence \
  tests.test_audit_evidence_cli -v
```
