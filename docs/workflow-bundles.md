# Workflow Bundles

Workflow bundles provide a small, portable way to share and review one
Workflow DSL artifact. A bundle is a deterministic ZIP archive containing
exactly two files:

- `workflow.json`: the validated Workflow DSL document;
- `manifest.json`: the fixed `skill2workflow-workflow-bundle-0.1.0` manifest,
  including the workflow digest, size, status, and connector IDs.

The bundle is a distribution format, not a second execution authority. The
runtime still validates and executes Workflow DSL, and a bundle never contains
credentials, resolved connector values, run state, or audit history.

## Create, verify, and publish

Create a bundle from a local Workflow DSL file:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli bundle-create \
  examples/workflows/approval-flow.workflow.json \
  --output /tmp/approval-flow.s2w
```

Creation validates the workflow and runs the repository's secret-hygiene
scanner. Even if two authors start with the same free filename, only one
default write can succeed. The other command exits non-zero with “already
exists” and leaves the winner's complete archive intact. This also applies
to `authoring-bundle`. Choose a different name for a separate review;
use `--force` only to deliberately replace an existing regular file.
The archive is staged in the output directory before publication.
Creation also rejects an absolute POSIX, Windows, or `file://` node source
reference before writing, so a portable Bundle cannot carry a caller's local
filesystem path. Bundle verification repeats that check with a fixed redacted
error code. Relative logical source references and line mapping remain intact.

For a workflow that came directly from `authoring-export`, prefer
`authoring-bundle <authoring-directory> --output <bundle>` instead of manually
passing its `workflow.json`. It first performs complete authoring-artifact
verification against the same descriptor-bound bytes, then uses this Bundle
writer. See [`authoring.md`](authoring.md).

If the verified authoring set and the control plane are on the same trusted
machine, `authoring-publish <authoring-directory> --state-dir <state-dir>`
publishes the same verified bytes directly without creating a Bundle. It does
not trigger or execute a workflow; use this Bundle path when the artifact must
cross a review or distribution boundary.

Verify a bundle before importing or reviewing it:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli bundle-verify \
  /tmp/approval-flow.s2w
```

Verification is read-only and does not extract files. It checks the regular
file/no-follow boundary, an 8 MiB archive limit, a 2 MiB member limit, a 4 MiB
total uncompressed limit, exact member names, ZIP symlink/path safety, manifest
digests, Workflow DSL validation, and secret-like values. Invalid bundles
return a stable redacted report and a non-zero exit code.

Both JSON members must use unique field names within every object. Repeated
names, including equivalent JSON escape spellings and equal repeated values,
receive the existing `invalid_json` code even when the file digests match.
Verification never chooses the last value or repairs the archive. Recreate an
ambiguous Bundle from reviewed, unambiguous Workflow DSL; valid Bundle bytes,
digests and report schemas are unchanged.

Publish a verified bundle into one explicit local control plane:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli bundle-publish \
  /tmp/approval-flow.s2w \
  --state-dir /tmp/skill2workflow-control \
  --storage sqlite
```

`bundle-publish` performs the same complete in-memory verification first, then
passes the validated Workflow DSL to the normal immutable publication path.
It never runs the workflow, resolves credentials, calls a connector, or
overwrites a different published artifact. A repeated identical publication
is idempotent under the existing control-plane contract; a different document
for the same workflow/version is rejected as an immutable-artifact conflict.

Bundle verification and CLI DSL admission complete before state initialization;
invalid source leaves a new destination absent and an existing destination
untouched. Ordinary `publish` and `authoring-publish` share this admission
ordering. The normal control plane still revalidates and enforces publication
rules; failures after admission retain existing cleanup/transaction limits.

If you have two local DSL files instead of bundles, [compare the drafts
directly](authoring.md#compare-two-local-drafts); no packaging is needed.

Review two bundles before publication:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli bundle-diff \
  /tmp/approval-flow-old.s2w \
  /tmp/approval-flow-new.s2w
```

`bundle-diff` verifies both bundles before comparing them with the same
value-free structural semantics as the published `workflow-diff` command. The default JSON
reports only workflow identity, versions, digests, changed sections, and node
or edge IDs. Titles, descriptions, connector requests, trigger inputs, and
credentials never enter the report. Different workflow IDs fail closed rather
than producing a misleading comparison.

Each side's workflow digest and its changes come from the same verified read.
For example, changing an HTTP node's JSON body from `{"enabled":true}` to
`{"enabled":1}` lists the node ID under `changes.nodes.changed`; neither the
field name nor its values are printed. The report identifies **where** to
inspect, not whether the new request is safe to approve.

To check an editor correction in the terminal, run
`skill2workflow bundle-diff baseline.s2w corrected.s2w --format text`.
For a previously unconfigured HTTP node, `HTTP request added: url` means
the request now contains a URL field; it does **not** validate the URL.
Changing an existing body instead shows `HTTP request changed: body`.
Names outside the built-in request fields appear only as `other`. Header names,
body keys, mapping paths and request values are omitted. Text output is limited
to 64 KiB; exceeding it fails without a partial report. The default JSON and
its structural change lists do not gain these field notes.

### Compare the exact deliveries

If you already reviewed the baseline and just received a corrected Bundle,
use the **archive** digest from your baseline review:

```bash
skill2workflow bundle-diff baseline.s2w corrected.s2w \
  --expected-from-bundle-sha256 "$BASELINE_SHA" --include-archive-digests
```

The report separates two questions. `changed` describes the structural DSL
diff; `archive_changed` compares the complete archive bytes. A repackaged
ZIP can have `archive_changed: true` and `changed: false`. Within each
side, `sha256` still hashes the enclosed `workflow.json`; `bundle_sha256`
hashes the exact archive read for this comparison. After reviewing the
changes, use `to.bundle_sha256` as the `--expected-bundle-sha256` on the next
export or preflight. You need not reopen the file just to learn its digest.

If a colleague supplied an expected candidate digest, pass
`--expected-to-bundle-sha256 "$CANDIDATE_SHA"` too. Either pin can be used
independently. A mismatched pin identifies the side, exits non-zero, and
prints no comparison. Pins alone keep the default 0.1.0 report;
only `--include-archive-digests` selects the 0.2.0 report documented by
`workflow-bundle-diff-0.2.0.schema.json` in the [standalone schema export](reference.md#standalone-json-schemas). A digest
identifies bytes, not the sender or permission to execute.

Check a received bundle and optional trigger input without creating state or
calling a connector:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli bundle-preflight \
  /tmp/approval-flow.s2w \
  --input /tmp/approval-flow-input.json \
  --format text
```

`bundle-preflight` verifies the bundle in memory and reuses the fixed trigger
input, input-schema, and connector-mapping admission contract. Its report is
side-effect-free and value-free: it reports input keys/counts and mapping
status, never input values, credentials, connector calls, or run state. A
blocked report exits non-zero so it can gate a later `bundle-run` step.
In text mode, a blocked input names the declared field or required mapping
position. If the input passes its schema but omits a declared HTTP mapping
source, the verified bundle can identify its input pointer and type as well.
The same hint is available when `bundle-run` refuses the input before
execution. No trigger values are printed.

## Understand a received bundle before running it

If a colleague sends only a `.s2w` file, you can inspect its plan without
extracting it, obtaining credentials, or starting a run:

```bash
skill2workflow bundle-explain review.s2w --format text --execution-notes
```

The notes distinguish recorded steps, human decisions, and connector calls.
For an older bundle whose HTTP action omits `connector.request`, use
`skill2workflow bundle-explain review.s2w --draft-review`. Add
`--format text --execution-notes` to locate the missing request or
`--expected-bundle-sha256 HEX` to pin the reviewed archive. Draft review
checks the manifest and member digests against the original bytes and
prints a read-only plan. Ordinary verification reports `invalid_workflow`
and exits 1 for this bundle. Running or publishing it requires a corrected bundle.

Omit `--execution-notes` for a compact plan, or omit both options for the
same [JSON explanation](workflow-explanation.md#local-cli) as ordinary DSL.
The plan does not show request URLs, bodies, or credentials. If approval
depends on a particular destination or payload, review the corresponding DSL
as well. Use [HTTP preflight](#review-http-requests-in-a-received-bundle)
for input and request configuration.

## Open a received bundle in the editor

If you received only `review.s2w`, export its verified DSL into a **new**
file. To bind the export to an earlier review, use that review's top-level
`bundle_sha256` (omit the flag if you have no prior digest):

```bash
skill2workflow bundle-export-dsl review.s2w -o review.workflow.json \
  --expected-bundle-sha256 "$REVIEWED_SHA"
skill2workflow ui --port 4173
```

Open [the editor](http://127.0.0.1:4173/web/), choose **Load JSON**, and
select `review.workflow.json`. The file contains the exact `workflow.json`
member bytes, including its formatting. Its SHA-256 is the verification
report's `workflow.sha256`, not the digest of the archive. The terminal
prints the same report as `bundle-verify`, not request values. The exported
file itself **does** contain the full workflow: keep it in a trusted directory.

Export verifies the Bundle before writing anything. Use an existing output
directory. Both DSL export and default Bundle creation need either hard links
or an atomic rename that refuses an occupied name. If neither is available,
choose a different filesystem. The exported file is private
on POSIX; an existing name, including a symlink, is never replaced. No other
member is extracted, no state is created, and no connector is called.

After editing, use **Save DSL** and package the saved file under a new name:
`skill2workflow bundle-create edited.workflow.json -o edited.s2w`.
Verify and review the new archive before sharing it; the old digest does
not approve your changes. If the original version was already published,
choose a new workflow version before republishing changed contents.

## Review HTTP requests in a received bundle

For example, the author can save the **Two Approvals** draft as DSL and run
`skill2workflow bundle-create two-stage-http.workflow.json -o review.s2w`.
The reviewer needs only the resulting file and the installed CLI:

```bash
printf '%s\n' '{"case_id":"demo-001"}' | skill2workflow bundle-preflight review.s2w \
  --input-stdin --http-request-checks --format text
```

For the unmodified example, expect `HTTP requests: 2 checked; 2 configured`.
A missing request instead names its node, the DSL field to fix, and the
recorded Skill step line if available. The original Skill need not be present.
The command verifies the archive **before** reading the test input, does not
extract files, and does not send either connector request. Use `--input FILE`
instead for file input, or `--http-mapping-checks` instead of request checks
for the mapping-only report. See [preflight profiles and limits](workflow-preflight.md#http-request-check).

## Hand off the exact archive you reviewed

As the reviewer, run `skill2workflow bundle-verify review.s2w`. Check that it
exits successfully and reports `valid: true`. Copy the **top-level
`bundle_sha256`** (the archive digest, not `workflow.sha256`) into your review
record as `REVIEWED_SHA`. Inspect the behavior of *that* archive, then check
the intended input against it:

```bash
skill2workflow bundle-explain review.s2w --expected-bundle-sha256 "$REVIEWED_SHA" \
  --format text --execution-notes
skill2workflow bundle-preflight review.s2w --expected-bundle-sha256 "$REVIEWED_SHA" \
  --input input.json --http-request-checks --format text
```

If you approve it, send the digest with your decision through the team's
trusted review channel. The operator sets `REVIEWED_SHA` from **that decision**,
not by hashing the newly received file. For local publication:

```bash
skill2workflow bundle-publish review.s2w --expected-bundle-sha256 "$REVIEWED_SHA" --state-dir ./published
```

Or, for a local run instead of publication, require the same HTTP checks on
the input that will actually be used:

```bash
skill2workflow bundle-run review.s2w --expected-bundle-sha256 "$REVIEWED_SHA" \
  --input input.json --require-ready-http-request --state-dir ./runs
```

The value must be 64 lowercase hexadecimal characters. A mismatch exits
non-zero before reading test input, creating state, or calling a connector.
Matching identifies the archive bytes only: it does not authenticate the
reviewer, pin a separate input file or service policy, or grant
`--allow-side-effects`. Omitting the option keeps the existing behavior.

If your review also recorded a [publication candidate checksum](workflow-releases.md#publish-a-reviewed-local-draft),
add `--expected-candidate-checksum "$REVIEWED_CHECKSUM"` to `bundle-publish`.
With both options, both checks must pass. Do not use `bundle_sha256` or the
manifest's `workflow.sha256` as the publication candidate checksum.

## Review and publish a bundle to a service

When your colleague sends only `review.s2w`, you can check the workflow against
the target service without extracting the archive. Set `SERVICE_URL` and
`TOKEN_FILE` for that service; use `REVIEWED_SHA` from the trusted handoff above.

```bash
skill2workflow bundle-service-release-preflight review.s2w \
  --expected-bundle-sha256 "$REVIEWED_SHA" --http-request-checks --format text \
  --service-url "$SERVICE_URL" --auth-token-file "$TOKEN_FILE"
skill2workflow bundle-service-release-target-review review.s2w \
  --expected-bundle-sha256 "$REVIEWED_SHA" \
  --service-url "$SERVICE_URL" --auth-token-file "$TOKEN_FILE"
```

The first command checks empty input by default. To check an intended input,
add `--input input.json`; use non-secret test data since it goes to the
service. A workflow can pass local review but be blocked by the service's
HTTP origin policy. If input is missing, text mode uses the verified DSL
and the submitted input to identify declared fields or mapping sources to fix.
Neither check publishes or runs it. Inspect the target
state: `new` means the version was free at review time, `idempotent` means it
already matches, and `conflict` means the version contains different content.

If you decide to publish, set `REVIEWED_CHECKSUM` from the reviewed preflight's
`Candidate SHA-256` or the target review's `candidate_checksum`, **not**
from the archive digest. Then explicitly run:

```bash
skill2workflow bundle-service-publish review.s2w \
  --expected-bundle-sha256 "$REVIEWED_SHA" --expected-candidate-checksum "$REVIEWED_CHECKSUM" \
  --service-url "$SERVICE_URL" --auth-token-file "$TOKEN_FILE"
```

Each command verifies the archive again and uses the DSL from that same read.
The service never receives ZIP bytes or the manifest. The existing 1 MiB
request-envelope limit still applies to the DSL and optional test input.
Publishing does not promote an alias or start a run. If the receipt is
unconfirmed, repeat the read-only target review before deciding whether to
retry. See the [remote release contract](api-reference.md#remote-workflow-release).

## Run a reviewed bundle

Run a verified bundle through the normal local executor without publishing it:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli bundle-run \
  /tmp/approval-flow.s2w \
  --state-dir /tmp/skill2workflow-bundle-run \
  --storage sqlite
```

`bundle-run` verifies the bundle before creating run state, then uses the same
executor, storage, retry, timeout, and credential-file boundaries as `run`.
By default it requires the basic `bundle-preflight` admission report to be
ready. This checks input and required mapping sources; it does not establish
that an HTTP request is configured. When the report identifies connector
side effects, the operator must also pass the
explicit `--allow-side-effects` switch; without it the command exits before
creating state, resolving credentials, or making a network call. With
`--input`, the bounded input is stored under `context.input`. An authorized
run may execute explicitly requested connector side effects, but it does not
create a published version, promote an alias, or introduce a second execution
authority. Invalid bundles fail before the state directory is initialized.

### Require HTTP checks before creating a run

Add `--require-ready-http-request` to check the verified DSL and current
input with the same profile as `bundle-preflight --http-request-checks`.
A missing request on a later branch, an origin disallowed by the workflow,
or an invalid HTTP mapping can block the run **before its first node**. If
the report is blocked, the command exits 1 and returns the 0.3.0 preflight report
(or its text with `--format text`), not a run summary. Invalid archives,
unreadable input, or checks that exceed the preflight limits can be refused
without a report. None of these refusals creates run state, resolves
credentials or calls a connector.

Passing the check does **not** grant `--allow-side-effects`, resolve
credentials, test the endpoint, or apply a remote service's policy. Once
you separately authorize effects, the local executor can make real requests.
It uses the verified workflow and input already checked, not a saved report
or a second read from either file. A prior review of a different input does
not qualify the current input. A successful run summary has the usual format;
it is not a record of which preflight profile you selected.

### Admission failures and run summaries

Automation that needs a stable refusal contract can add `--format json`:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli bundle-run \
  /tmp/connector-flow.s2w \
  --format json \
  --state-dir /tmp/skill2workflow-bundle-run
```

When connector side effects are present and consent is missing, the command
returns exit code 1 and emits the value-free
`skill2workflow-workflow-bundle-run-0.1.0` report. It includes the workflow
identity, Bundle SHA-256, stable reason code, side-effecting node count, and
the `side_effect_consent_required` reason, plus false safety flags for state
creation, credential resolution, connector calls,
and raw values. The default invocation keeps the existing human-readable
stderr message.

For a successful run, add `--summary` when a script or handoff needs only
bounded status and provenance rather than the complete local run state:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli bundle-run \
  /tmp/approval-flow.s2w \
  --summary \
  --state-dir /tmp/skill2workflow-bundle-run
```

The value-free `skill2workflow-workflow-bundle-summary-0.1.0` output contains
the run identity, status counters, and the three `context.bundle_run` evidence
fields. It omits Workflow DSL, trigger input, node-result payloads, connector
responses, and credentials. Without `--summary`, the existing complete local
run-state output remains available for debugging.

To check the **same run** later, keep its `run_id` and query the same local
state directory. For example, after an operator has handled an approval:

```bash
skill2workflow show "$RUN_ID" --bundle-summary \
  --state-dir /tmp/skill2workflow-bundle-run
```

Set `RUN_ID` to the `run_id` in the initial summary. Add `--storage sqlite`
if that was the backend used to start the run (the default is JSON). This
returns the same summary format with the **current** saved status, node and
counts, including while a gate is still waiting. It does not start a new run,
approve a gate, open the archive or call a connector. Plain `show` still
prints the full state; use `--bundle-summary` when sharing a status update.

This read needs one existing run record. A missing workspace, an ordinary
non-Bundle run, or missing or malformed Bundle evidence produces exit code 1
without a summary. Inspection does not initialize a workspace or infer a
digest for older records. The reported digest comes from the trusted local
run state; this is not a fresh verification of the archive.

### Decide the gate you reviewed

For a standalone local Bundle run, save and inspect its summary before making
a decision. Use the same `RUN_ID`, state directory and storage backend throughout:

```bash
skill2workflow show "$RUN_ID" --bundle-summary --state-dir "$STATE_DIR" > gate-1.json
# Compare the two branches without submitting either decision.
skill2workflow resume "$RUN_ID" --reviewed-bundle-summary gate-1.json --state-dir "$STATE_DIR" --dry-run --format text
# If you approve, require this branch's local HTTP checks to pass before recording the decision:
skill2workflow resume "$RUN_ID" --reviewed-bundle-summary gate-1.json --state-dir "$STATE_DIR" --require-ready-http-request
```

Add `--reject` to the **decision** command to take the failure branch instead.
Add `--storage sqlite` to both commands for a SQLite workspace. The saved
output of `bundle-run --summary` works too. The check compares the entire
summary, including run ID, archive digest, current node and event count, to
the stored waiting run. Even a later visit to the same node is a new decision.
Success returns the updated Bundle summary, not the full run payload. Check
its `status`: the workflow may be completed, failed, or waiting again.

Reusing the first summary for another gate is refused. Save a new gate in a **different file**;
don't redirect the decision output over the review you are using. Unlike
`show`, approving or rejecting is an execution step: the selected branch
can call real connectors using the run's existing authorization. The summary
is a precondition, not a signature, permission grant, or decision audit log.
An identical copy or restored snapshot of a workspace is not distinguished
from the original. Do not use a saved summary as an exactly-once receipt
across copies or restores.

This is for trusted standalone evaluation workspaces on a local filesystem.
Reviewed decisions in one workspace take an OS lock; the empty
`.bundle-decision.lock` can remain after exit and should not be deleted
while the workspace is in use. Do not mix these decisions with unguarded
writers or live services. Ordinary `resume RUN_ID` still decides the
**current** gate and prints full state. For published workflows, use the
[published approval review](human-approval.md) instead.

### What does this approval cover?

The dry run above reads the saved DSL and checks that `gate-1.json` still
matches this exact waiting gate. It lists both choices; `--reject` highlights
the rejection branch but does not decide it. For the Two Approvals example,
the first approval can reach the first HTTP POST and the next human gate.
The second POST belongs to a **separate** decision. Rejection in this example
goes directly to failure, but a different workflow can run connectors on its
rejection branch.

Each branch starts at its declared target and stops at the next human gate or
terminal node. Connector failure follows `on_fallback` in preference to
`on_failure`; without either, it can stop as failed. A progress-only step
does not dispatch its connector metadata. Each connector node is listed once
per branch, with the attempt limit **per visit**. A cycle can revisit it.
The preview includes declared paths, not a prediction that any request will
be sent or succeed: missing HTTP targets are flagged; input, credentials,
runtime policies, deadlines and cancellation can prevent or change execution.

Use the default JSON output for automation ([preview schema](../schemas/bundle-gate-preview-0.1.0.schema.json)).
URLs, bodies, input values, credentials and provider responses are omitted;
review the trusted source separately if the destination or payload matters.
Neither format opens the archive, takes a decision lock, or loads a connector
fixture. An old summary or an invalid or oversized graph is refused rather
than rendered as an empty branch. The preview does not reserve the gate: the
actual decision rechecks the **original summary**, not the preview output.

**Will this gate's HTTP requests work with the saved input?** Add
`--http-request-checks` to the preview:

```bash
skill2workflow resume "$RUN_ID" --reviewed-bundle-summary gate-1.json \
  --state-dir "$STATE_DIR" --dry-run --http-request-checks --format text
```

For example, a POST with a valid URL can still be blocked by its workflow's
allowed origins, or a query mapping can point to an object instead of a
scalar. The check uses the input **already saved with this run**, not a new
input file. It evaluates the fixed request and input mappings of each distinct
HTTP action or HTTP assertion on either branch; one blocked node doesn't hide
the others. It doesn't check later approvals or change the declared paths.
“Passed” does not test credentials, deployment policy, provider availability
or assertion results. No decision, credential lookup or network call occurs.

For a blocked request, the text preview and checked-decision refusal point
into the **saved** DSL. For example, `input_mapping/1/to` identifies the
second mapping's target declaration, without printing the actual target or
input. If present, the recorded Skill line identifies the original step.
Changing the input file or rebuilding the Bundle will not repair this run;
review earlier effects before starting a replacement.

Omit `--format text` for the [detailed JSON schema](../schemas/bundle-gate-preview-0.2.0.schema.json):
`http_request_checks` lists each node ID with `passed` or `blocked` and a
fixed issue code (or `null` on pass). The exit code is **0 for a completed
preview**, even with blocked nodes; inspect the rows for the branch you
plan to choose. Stale evidence or an exceeded work/report limit fails without
a partial report. Without the flag, JSON stays at preview version 0.1.0.

### Stop a decision before a known HTTP failure

Use `--require-ready-http-request` on the **actual reviewed decision**.
Suppose one approval covers two HTTP actions: the first POST is configured,
but the second targets an origin the workflow does not allow. Ordinary
approval can send the first POST before the second fails. The guard checks
both before recording the choice, so neither request is sent in this case.

- Only the **chosen** branch is checked (approval by default, rejection with
  `--reject`). Possible fallback paths count, even if never taken. A broken
  approval branch does not prevent a rejection that goes straight to a stop.
  The stored graph itself must still be valid and within the review limits.
  Each later human gate needs its own summary and decision.
- The check uses the saved input and DSL under the existing decision lock,
  before opening credentials or connector fixtures. It does not trust a
  prior preview. A blocked request or exceeded check limit returns exit 1
  with a diagnostic on stderr and no decision summary. The run is unchanged;
  the workspace's empty decision lock file may remain.
- A pass submits the choice immediately and returns the usual Bundle summary.
  It is not a dry run or a transaction across external systems: a provider
  can fail after an earlier effect. External connectors and credential
  availability are not checked. The flag grants no additional permissions.

For a read-only comparison, use `--dry-run --http-request-checks` instead.
Omitting the guard keeps the existing decision behavior. It is not required
on `--outcome-only`; if retained, the lookup still only reads the outcome.

### Recover a decision when the terminal disconnects

If you didn't receive the decision result, add **`--outcome-only`** to the
original reviewed command. Keep its run ID, state directory, storage backend,
original summary file, and `--reject` if you chose rejection. For example,
to check whether you approved the first gate:

```bash
skill2workflow resume "$RUN_ID" --reviewed-bundle-summary gate-1.json \
  --state-dir "$STATE_DIR" --outcome-only
```

| `status` | Exit | Meaning |
| --- | --- | --- |
| `recorded` | 0 | The decision recorded immediately after this gate's waiting event matches your choice. |
| `different_decision` | 1 | That event records the opposite choice. Read `recorded_approved` to see which. |
| `unconfirmed` | 1 | The saved run doesn't establish a decision for that observation. Don't resubmit on this evidence. |

The lookup reads one bounded run record. It checks the Bundle identity and
the original gate occurrence, even after later decisions or repeat visits to
the same node. It doesn't take the decision lock, load credentials or connector
fixtures, execute a branch, or repair state. An unreadable or mismatched Bundle
identity fails without an outcome report. Existing JSON and SQLite runs need
no migration. The output uses the [approval outcome schema](reference.md#standalone-json-schemas "approval-outcome-0.1.0.schema.json").

Use `show --bundle-summary` to inspect **where the run is now**. Neither the
current status nor a recorded gate decision proves which operator submitted a
command or that an external request completed. If the writer may still be
running, repeat the **read-only** lookup before considering another action.

If the local reviewed decision receives **Ctrl+C**, the CLI exits with code
130. Before it releases its decision lock, it checks the last saved state:

| Last saved checkpoint | What Ctrl+C leaves behind |
| --- | --- |
| The original gate is still waiting | The gate is unchanged. If SQLite had claimed a ticket for this decision, the writer releases just that ticket. |
| The decision is recorded and its branch is running | The decision stays recorded. The run becomes `interrupted`, with one `run_interrupted` event at the last saved node. |
| The run already reached another gate or a terminal state | The newer checkpoint is preserved. |

This cleanup does **not** retry, cancel, or compensate a provider call. A
recorded approval and an interrupted run can both be correct. If an HTTP
request had started, check the provider's own records before taking action.
JSON replaces owned checkpoints as complete files; SQLite settles only this
invocation's ticket in a transaction. Neither backend scans other runs.

A hard kill, power loss, or unavailable storage can prevent cleanup. Even
after the process stops, `show --bundle-summary` may then report `running`;
it is the **saved** status, not a process liveness check. An outcome lookup
never changes this status or repairs old runs.

Every successful `bundle-run` also stores a compact `context.bundle_run`
metadata object with `bundle_verified`, `side_effects_authorized`, and the
lowercase SHA-256 digest of the exact verified archive in `bundle_sha256`.
This helps an operator distinguish an explicitly authorized local execution
from a side-effect guard rejection and identify the exact input artifact
without recording bundle values, paths, credentials, or provider payloads. The
digest is computed during the same bounded read that supplies the executable
Workflow DSL, avoiding a second path read. It is run-state evidence, not a
signed approval record or a replacement for the control-plane audit boundary.

The successful bundle verification report contains only workflow identity,
status, byte counts, archive/workflow SHA-256 digests, member count, and fixed
error fields. The
preflight report likewise exposes only bounded structural metadata and input
keys/counts. Neither report echoes workflow descriptions, trigger input values,
connector URLs, request bodies, credential values, or provider responses.

## Reproducibility and trust boundary

Bundle member order, JSON key order, ZIP timestamps, and file permissions are
fixed, so the same validated Workflow DSL produces identical bundle bytes.
The SHA-256 digest binds `workflow.json` to the manifest; it is an integrity
check, not a signature or a publisher identity proof. Reviewers should verify
the bundle through a trusted channel and still inspect the Workflow DSL before
publication.

The format intentionally excludes source `SKILL.md`, arbitrary attachments,
connector package code, and runtime state. Keep those materials in the normal
source-control or release process rather than smuggling them into a workflow
artifact.

The manifest contract is versioned at
[`schemas/workflow-bundle-0.1.0.schema.json`](reference.md#standalone-json-schemas "workflow-bundle-0.1.0.schema.json").
The value-free diff contract is versioned at
[`workflow-bundle-diff-0.1.0.schema.json`](reference.md#standalone-json-schemas "workflow-bundle-diff-0.1.0.schema.json").
The structured side-effect refusal contract is versioned at
[`schemas/workflow-bundle-run-0.1.0.schema.json`](../schemas/workflow-bundle-run-0.1.0.schema.json).
The value-free successful-run summary contract is versioned at
[`schemas/workflow-bundle-summary-0.1.0.schema.json`](reference.md#standalone-json-schemas "workflow-bundle-summary-0.1.0.schema.json").
The capability is local-only in this loop; it does not add remote upload,
marketplace discovery, hosted signing, or migration of published service state.
