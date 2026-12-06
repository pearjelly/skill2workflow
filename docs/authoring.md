# Authoring Workflows

This guide describes the current authoring surface for `skill2workflow`.

Workflow DSL is the execution contract. The installed workspace bundles its
Preact topology editor and Dagre layout engine for offline use. It supports
example files, SKILL.md, Workflow DSL, and checked LiteGraph import/export.
The UI listener binds `localhost` to IPv4 `127.0.0.1`. Use `--host ::1` for
IPv6 loopback. See the [installed workspace guide](installed-ui.md).

## Compile an existing Skill with legacy inference

Use `skill2workflow compile SKILL.md --legacy-inference --review` to inspect a
draft built with the original substring rules for unannotated steps. For
example, “human-readable summary” becomes a manual approval and “Run the
pipeline command” becomes an HTTP tool placeholder. Provide a valid HTTP
request before publishing such a placeholder. Explicit annotations retain
their declared behavior. Normal compilation uses the current inference
rules. Published versions and waiting runs use their saved Workflow DSL.
The same flag is available on `explain` and `preflight` with `--skill` or
`--example` to review the resulting legacy draft in memory.

## Compile A Local SKILL.md

Starting with a colleague's `.s2w` instead? [Export its verified DSL and
open it with **Load JSON**](workflow-bundles.md#open-a-received-bundle-in-the-editor).

Need a starting file? The installed CLI can [copy a bundled example Skill](examples.md#copy-a-source-skill-from-an-installation)
into your own directory. You can edit it before compiling or opening it in the editor.

Common literal/folded frontmatter descriptions and scoped `metadata` maps are
supported without changing the workflow identity. Review the
[frontmatter string subset](skill-input-boundary.md#frontmatter-identity-and-text)
and newly compiled identity when importing existing Skills; unsupported YAML
is refused rather than flattened or interpreted as workflow instructions.

For an approval → HTTP call → result-check journey without manual binding
edits, see [Skill HTTP action declarations](skill-http-actions.md).
For workflow-level business input validation without editing generated JSON,
use [Skill trigger input declarations](skill-input-contracts.md).

When the editor is served by the installed `skill2workflow ui` command, choose
one local `SKILL.md` in **Open DSL or SKILL.md**. The loopback UI process parses
and compiles that one in-memory document into a draft Workflow DSL document.
If it found authored steps, the result opens in the editor for review.

If no steps were found, the current graph, unfinished HTTP fields and test
input stay in place. Choose **Keep current draft** to continue editing, or add
a list under `## Checklist`, choose the corrected Skill and compile again.
**Replace draft** opens the compiler's one progress-recording
step and clears the old test input. It uses the result already reviewed; it
does not compile again. Selecting a different file clears that choice. For builds that must reject a fallback, use
`skill2workflow compile SKILL.md --require-ordered-steps -o workflow.json`.

The bundled canvas can open at most **1,000 nodes**. A Skill with 997
ordered steps compiles to 1,000 nodes because the compiler also adds start,
failure and end. An import above the canvas limit keeps the current draft
and reports the node count. This is a display limit, not a DSL rule. For a
larger checklist, compile it and validate the saved file in the CLI; the
normal source and artifact byte limits still apply:

```bash
skill2workflow compile SKILL.md -o workflow.json
skill2workflow validate workflow.json --format json
```

To inspect what would actually run, use
`skill2workflow explain --skill SKILL.md --node-page 1 --format text`.
The [paged node review](workflow-explanation.md#review-a-workflow-too-large-for-the-canvas-or-a-full-plan)
points directly to approval waits, retrying tool calls and HTTP targets to repair.

If compilation is refused, the inline message identifies a supported safe reason
and approximate source line when available. An unclosed or mismatched code
fence must be closed with a matching fence and container. Correct the local file, choose it
again and compile explicitly. The active draft and its validation are preserved;
changing the selection or draft discards pending compile results. No source
values or exception text are displayed. See [compile recovery](skill-input-boundary.md#recover-from-a-compile-refusal).
For a numeric precision refusal, the same message points to the original
declaration and asks for an exact integer or a preservable decimal, without
echoing the value. Reducing precision is an author decision, never an automatic
correction. Reselect the corrected source and compile again; the rejected
attempt neither replaces the graph nor changes an existing Workflow DSL.

The request is bounded to 2 MiB and decoded from the selected file's bytes as
strict UTF-8. Invalid UTF-8 stops the import rather than replacing bytes with
look-alike characters. A single leading UTF-8 byte order mark is optional;
the editor and CLI read the same frontmatter and step lines with or without it.
If the file has multiple leading marks, re-save it as UTF-8 and select it again.
The successful compile response is streamed and limited
to 2 MiB of strict UTF-8 as well; a browser without streaming response support
must use the CLI. While a new Skill is being read, compilation is disabled.
If that read fails, the previous Skill remains staged and the error identifies
it as the input for the next compile; choose a corrected file to replace it.
If a draft edit cancels the read, the editor likewise identifies any previous
staged Skill and asks you to choose the new file again.
It has no filesystem output, does not access the runtime
state directory or a service token, and never executes, publishes, or persists
the result. The generated source reference is the fixed `SKILL.md`, not the
browser's local file path. The editor renders the returned Workflow DSL only
after its normal local validation. Use the CLI `compile` command when you need
a durable JSON artifact in a specified filesystem location.

When a compiled workflow is opened, the editor shows a source-free **SKILL Compile
Review**: inferred process, human-gate, verification, and hard-gate
declaration counts, plus fixed notices when a checklist, approval node, or
verification node was not inferred. Explicit
[Skill HTTP assertions](http-json-assertions.md#declare-a-check-in-skillmd) count
as verification nodes even though their executable DSL type is `tool_call`.
Ordinary steps and text-only verification nodes record progress; they do not
execute their described work or check results. A hard-gate declaration alone
does not pause a run: use a human gate for approval and an explicit connector
for an automated action or check. This is a conservative review aid, not a
proof of business safety or an execution policy. Review and edit the Workflow
DSL before publication; the summary neither changes the draft nor authorizes a
side effect.

The HTTP connector status in the validation area updates as the draft changes,
including when a URL is cleared or left incomplete. It applies to both
Skill-compiled drafts and imported workflows. Configure an HTTP(S) URL in each
`http` connector request when an HTTP call is intended, or revise the Skill and
compile it again. Inferred shell commands are not executed. This status checks
for a missing or incomplete URL or host. An omitted, `null` or empty URL is
missing. An imported number, boolean, array or object is present but is not
a text address. The URL field cannot display that value; the hint explains
the type error. Inspect the complete connector configuration to see the
original JSON. Enter a text URL for an action, or fix the source for a
read-only assertion. Inspection and unrelated node edits preserve the value.
If the address starts with `HTTPS://`,
change just the scheme to lowercase `https://` (likewise for `http://`); keep
the host, path and query as written. The full literal URL, including its query
and fragment, must fit in 16,384 **UTF-8 bytes**, not characters. The editor
flags an oversized address without truncating it. It also flags a username
or password before the host, and an explicit port
outside 0–65535 or not written in ASCII digits. Some older Python versions
accept spellings like `:+443`; the editor recommends `:443` for portability.
A port is optional; the colons
inside a bracketed IPv6 host are not port separators. The warning never
repeats the address. Use **Find HTTP request to correct** to locate the field.
This advice does not rewrite imported URLs, change export rules, or validate
endpoint availability, credentials, or execution. The compile counts and inferred notices
remain a snapshot of the original compilation, not later edits.
Spaces or tabs in a URL's unsent `#` fragment do not produce a missing-request
warning. The editor preserves the literal URL rather than stripping or
rewriting that fragment. Runtime URL checks and metadata-control refusals
remain unchanged; absence of this warning is not full request validation.

A long URL can wrap on screen. A **literal line break** is different: the
editor shows it in the URL field and asks you to remove it, even at the end of
a paste or in a fragment. It never joins the lines for you. Opening and
exporting an untouched HTTP action preserves its original URL, including
Windows line endings. A newly entered multiline address stays pending until
corrected. For a read-only assertion, make that correction in the source.

If a path contains spaces, control characters or non-ASCII text, the editor
points to the path. For example, change `/审批` to `/%E5%AE%A1%E6%89%B9`.
The same guidance applies to a literal query string. If the source request maps
input to a query key, however, the runtime encodes the query (including an
existing `?q=two words` or `?q=审批`), even when optional input is absent.
A literal tab in that query must still be written as `%09`. A body mapping
does not encode the query, and query mapping does not fix the path. These
hints never encode an address for you. Use **Check HTTP requests** for the
fuller static review.

When the selected HTTP node's URL is missing or incomplete, a short correction
hint also appears next to that field. It follows the field's current text;
the separate draft-wide status still reflects all HTTP nodes and any pending
invalid inspector edits. If another invalid field prevents an entered URL from
being applied to the graph, the draft-wide status keeps the missing-URL warning
and explains that an entered URL is pending. Correct all pending errors before
exporting; the field hint alone does not mean the request has been applied.
Clearing a URL after configuring the request restores the missing-URL status,
even when the empty text equals the original imported field and other pending
edits prevent the request from being changed. The last valid graph request is
retained until all inspector edits are valid; pending invalid edits block export.

When a request is missing, **Find missing HTTP request** selects and centers
the affected action and focuses its editable URL. If the next target is an
assertion, **Inspect HTTP assertion** focuses its read-only **Endpoint**: correct
`connector.request.url` in the source DSL and reload it, or update the Skill
and compile it again. Its [field hint](http-json-assertions.md) identifies the
reason and source location even when the draft-wide picker previews another
request. Repeated activation cycles through both kinds of
missing endpoint in graph order. After you repair a node in the middle,
the next activation continues from that node and wraps at the end. The
button disappears once none remain.
With two or more affected nodes, use **Request to inspect** to choose one
by title and Workflow node ID. Each option says whether the URL is missing or
needs correction and marks read-only assertions. Choosing a node previews its
URL hint and source location while the current form stays open. It does not
move focus, apply pending edits, or change the draft. Activate the button to
go there; the picker then returns to **Next affected node**. If you choose a node and continue
editing another, the picker keeps your choice as long as it still needs attention.
The notice counts missing or incomplete URLs separately from URLs that need a
correction. Fixing one node updates those counts without saving the draft.
An explicit choice gets its own source DSL pointer, such as
`/nodes/3/connector/request/url`. With no explicit choice, the details
describe the affected node in the inspector or the only remaining request.
When the compiler recorded an ordered-step line it also shows that line
number. It is a location in the Skill **at compilation**, not a live link
to the current file. No file name or step text is copied into the notice.
Graphs without embedded DSL and ambiguous or mismatched nodes do not get
a guessed source location.
When you switch nodes, the editor keeps the text visible in the outgoing
form, including autofill that has not yet sent an input event. Valid edits
update the draft; unfinished fields are restored when you return and still
block export. If an imported node's
source identity no longer matches, navigation focuses its read-only Workflow
ID instead of silently repairing or changing the connector. This action only
changes the selection and canvas framing; it does not edit the DSL, move nodes,
make a request or resolve credentials.

Invalid HTTP headers or body JSON is reported without copying the parser's
error or the draft contents into the validation list. Unfinished inspector
input is retained across node selection and blocks export until corrected or
explicitly discarded, including when it is first detected by a save action.

For a selected HTTP action, **Review complete connector configuration** shows
the current graph binding as read-only JSON, including response retention and
the exact-origin allowlist. Pending invalid form edits are not included until
they can be applied atomically. Imported graph changes to `response_mode` and
`allowed_origins` are written into the saved DSL, as in CLI write-back: review
them before exporting. An omitted response mode retains the runtime's existing
default; an omitted workflow allowlist does not add a per-workflow restriction.
Service-wide egress policy still applies independently. The review does not
resolve credentials or execute a request.

The read-only note below **Type** explains what the selected node does in the
built-in runtime: ordinary steps record progress, text verification does not
check business results, human gates wait for a decision, and tool calls use a
connector rather than executing shell/code instructions. Terminal completion
does not prove the described business work was done. The note follows the
selection and uses the source DSL's matching identity/type/connector; graph-only,
unsupported or mismatched nodes get fixed review guidance instead of a confident
execution claim. It checks no request, credential, provider or runtime policy.
Pending invalid fields are not applied or presented as readiness; the separate
HTTP request notice and validation still identify what needs correction.
This advisory text changes no graph data, exported DSL, publication or execution.

Selecting an explicit HTTP assertion node opens a read-only criteria panel
above the ordinary fields. It shows the endpoint, typed expected values,
source-DSL success/failure destinations, and expandable connector configuration.
When the graph contains source DSL, the panel reads the assertion binding
from that DSL. A URL present only in the visual graph cannot clear the
warning or change what **Save DSL** exports.
It does not execute the check or resolve credential handles. See
[editor assertion review](http-json-assertions.md#review-in-the-editor).

Numbered steps under an exact `Workflow` or `Steps` heading are also supported
when no Checklist section is recognized. Multiple populated process sections
must be consolidated before compilation. The [Skill input contract](skill-input-boundary.md#explicit-process-sections)
defines precedence, nesting, fences, and source mapping for both CLI and editor
compilation. The legacy `checklist_not_found` notice means no supported ordered
steps were found, not that a heading must literally be named Checklist.

The same review is available to local automation. To write the ordinary DSL
artifact while emitting only the source-free review on standard output:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli compile path/to/SKILL.md \
  -o /tmp/workflow.json --review > /tmp/skill-compile-review.json
```

Without `-o`, `compile --review` intentionally prints an explicit
`{"workflow": ..., "review": ...}` wrapper. Plain `compile` without
`--review` keeps its existing DSL-only output for compatibility.

### Stop a build when the Skill has no selected steps

For a read-only check, run `skill2workflow preflight --skill SKILL.md
--require-ordered-steps --http-request-checks`. If a build also needs a saved
candidate, compile it once and check **that same file** only on success:

```bash
skill2workflow compile SKILL.md --require-ordered-steps --atomic-output candidate.json &&
  skill2workflow preflight candidate.json --http-request-checks --format text
```

Without the flag, a narrative-only Skill compiles to a generated review step.
Its input/HTTP preflight can say `READY` because there is no request to check.
With the flag, missing steps cause exit 1 and a repair hint on stderr. No DSL
or review is printed and neither file-output mode touches the candidate. Use
`--atomic-output candidate.json`, **not** `> candidate.json`: the shell opens a redirection
before the CLI can refuse. Keep the `&&` so a failed build cannot accidentally
preflight a candidate left over from an earlier build. If you publish in a
later job, require this build **and** preflight to have succeeded.

If the hint points to an empty Checklist heading, add a list item there or
rename unused Checklist headings: even an empty Checklist takes precedence
over a numbered `## Steps` or `## Workflow`. The reported line comes from
the current Skill, not a generated DSL. For example, this selects an actual
approval wait:

```markdown
## Steps
1. Review the request <!-- skill2workflow: human_gate -->
```

On success the DSL, optional `--review` output and source locations are the
same as ordinary compilation. The flag proves only that at least one authored
item was selected; it does not require approval, prove the described work
is automated, or check HTTP readiness.

### Keep the last complete file if a write is interrupted

For generated artifacts in a directory your build controls, use
`--atomic-output FILE` instead of `-o FILE`. It works with `compile`,
`visualize`, and `write-back`. The JSON bytes are the same; `compile --review`
still prints only the review, after the output is installed. For example:

```bash
skill2workflow visualize candidate.json --atomic-output diagram.json &&
  skill2workflow write-back candidate.json diagram.json --atomic-output candidate.json
```

The CLI writes a sibling file, flushes and syncs it, closes it, then installs
it in one filesystem operation. A short write or sync failure does not empty
the previous candidate or expose a partial new one. Readers opening the final
name see either complete version. A new name that appears during staging is
never overwritten; if the filesystem supports neither hard links nor an
exclusive rename, creation fails rather than weakening that guarantee.
For an existing destination the CLI checks for observed
changes before replacement; this is **not a lock**. Serialize your builds
and keep the trusted parent directory stable.

This mode installs a new file, not an update to an inode. It refuses symlinks,
multiply linked files, directories and devices as destinations. A replacement
must be writable; on POSIX it must also be owned and readable by the current
user. POSIX staging and result permissions are at most `0600`; previous
sharing permissions, extended attributes and ACLs aren't copied. Use a
private directory with appropriate access controls, especially on Windows.
If you need normal direct-write permissions, a pipe, or to retain an existing
inode and its links, keep using `-o`: an I/O failure can leave that output
partial.

A killed process can leave a `.s2w-*` sibling; remove only a known leftover
after its writer has stopped. If the process died near replacement, **both
the old and new files can pass validation**. Before publishing, rerun the
build from the same reviewed inputs or check the candidate against an
independently reviewed checksum. A missing stdout review is not proof the
replacement failed. Atomic visibility is not a power-loss durability
guarantee, and stdout is not part of the file transaction.

For the next reviewed release of an edited Skill, declare its version in the
source with `<!-- skill2workflow: workflow_version 0.2.0 -->`. Compile, editor,
export, repair and custom quickstart then agree on the same `workflow.version`.
See [versioned Skill iteration](skill-workflow-versions.md) for two-version
review/publication without manually editing generated JSON. Omitting the
declaration still produces `0.1.0`; publication remains explicit and immutable.

## Compare two local drafts

If you have two revisions of a Skill, compare their compiled workflows
directly. No intermediate files or checkout are needed:

```bash
skill2workflow diff --skills before/SKILL.md after/SKILL.md --format text
```

For each affected step the text shows its source line on either side, what
the node does (records progress, waits for approval, or attempts an HTTP
action/assertion), and the dispatch limit per visit for HTTP nodes. A
renamed node is reported as removed and added; the comparison does not
guess whether two different IDs represent the same action. A generated
review step is flagged if either revision has no supported ordered steps.
This is a comparison of compiled DSL, not of every Markdown paragraph,
request readiness, or actual network traffic.

Copying a Skill to a different directory, or moving a step to a different
line, can change its recorded source location. Steps with **only** these
changes are counted together in the text. The JSON report and both candidate
checksums still cover the exact DSL, including those locations. To publish
the reviewed candidate, compile the unchanged file using the **same path**
as the second operand (including relative versus absolute spelling):

```bash
skill2workflow compile after/SKILL.md -o candidate.json
skill2workflow publish candidate.json --state-dir ./state --expected-candidate-checksum "$REVIEWED_CHECKSUM"
```

Use the `to.candidate_checksum` from the JSON diff for `REVIEWED_CHECKSUM`.
Comparison alone never publishes. Both `--skills` operands use the
compiler's 2 MiB UTF-8 Skill limit; the DSL each would write with `compile
-o` must fit the same 8 MiB limit as a saved draft. Omit the flag for two
saved DSL files.

Keep the source and generated files separate. With `-o`, `compile` refuses
to overwrite the input Skill, `visualize` refuses its workflow and optional
run-state inputs, and `write-back` refuses its input graph. A different name
that links to the same file is still the same file. Other existing output
files are replaced as before; keep a separate baseline if you want to compare
revisions. Use `-o` for this protection: shell redirection such as
`> SKILL.md` can truncate the file before the CLI starts.

Save a baseline before editing your Skill. Compile again from the **same
source path** so a moved source file does not add unrelated metadata changes:

```bash
skill2workflow compile SKILL.md -o before.json
# Edit SKILL.md, then:
skill2workflow compile SKILL.md -o after.json
skill2workflow diff before.json after.json --format text
```

You can also compare two **Save DSL** exports from the editor. Use Workflow DSL
JSON, not a LiteGraph view. Both files must be valid and have the same workflow
ID; they need not have different versions. No bundle, registry, service or
credentials are needed. Comparing does not publish, execute or modify either file.

For example, after editing just the body of an existing HTTP request:

```text
Changed node "call_api": connector.request
  HTTP request changed: body
```

Adding a URL to a previously absent request instead shows `HTTP request added: url`.
Only built-in request field names are shown; custom request fields are grouped
as `other`. Header names, mapping paths and body keys are never listed. A credential binding edit is
listed separately as `connector.credentials`; neither its handle nor the
request values are printed. Added and removed nodes and edges are listed by
ID. Unknown fields are grouped as `other` or `connector.other` rather than
printing their names. IDs and versions are visible, so review them before
sharing the report.

Omit `--format text` for the [JSON report](../schemas/draft-diff-0.1.0.schema.json).
`changes` uses the same structural comparison as verified Bundles and
published versions: objects ignore key order, nodes and edges match by ID,
and a change from JSON `true` to `1` counts. A version, status or node/edge
list reordering alone does not set `changed`. It is not a file equality test.
`to.candidate_checksum` uses the existing publication projection (status set
to `published`); it can pin the reviewed candidate on
[local publication](workflow-releases.md#publish-a-reviewed-local-draft) or
[service publication](api-reference.md#remote-workflow-release--publish-the-reviewed-candidate).
It is not a Bundle digest, release preflight, or approval.

Both changed and unchanged reviews exit zero. A refused comparison exits
nonzero without a partial report. The CLI uses its existing 8 MiB JSON file
limit per operand and limits the report to 64 KiB; it never truncates a change list.

## Keep The Current Draft During Imports

**Open DSL or SKILL.md** stages a parsed candidate. Select **Replace draft**
or **Keep current draft** when the workspace has pending edits. A failed
compile preserves the open workflow and displays the compiler diagnostic.

## Check Draft Input In The Editor

Paste test input or open a JSON file in **Topology**, select the check scope
and choose **Check input**. The result reflects the current workflow and test
data. Editing either clears the prior result. See [installed UI](installed-ui.md).

## Export A Reviewable Local Authoring Set

When an author needs durable review artifacts instead of an in-memory editor
draft, create a fresh destination directory in one command:

```bash
skill2workflow authoring-export path/to/SKILL.md \
  --output-dir /tmp/skill2workflow-authoring-set
```

The command refuses to replace an existing destination and creates the new
directory with owner-only permissions. Its files are also owner-only:

- `workflow.json` — the authoritative compiled Workflow DSL;
- `workflow.litegraph.json` — the derived LiteGraph inspection view;
- `compile-review.json` — the fixed source-free structural compile review;
- `manifest.json` — workflow identity plus byte counts and SHA-256 values.

The original `SKILL.md` is read for compilation but is never copied into this
set. The command does not publish or execute a workflow, resolve credentials,
or access runtime/service state. Review `workflow.json` and validate it before
using a separate publish or run command.

Node source mapping retains the compiled Skill's line and section information,
but the exported file reference is always the fixed `SKILL.md`. The local path
passed to the command is never written into an authoring set or a Bundle
created from it.

Before creating the directory, the compiler-generated Workflow DSL passes the
same conservative secret-hygiene scan used by portable Bundles. Obvious
secret-like values cause a fixed refusal and leave no output directory. This is
not a replacement for secret management or human review; do not put tokens,
customer data, or credentials in a Skill.

Before accepting a set from another local workspace or using it in CI, verify
the exact artifact names, owner-only permission boundary, file digests,
Workflow DSL validity, source-free review consistency, and that the graph is
still derived from that Workflow DSL:

```bash
skill2workflow authoring-verify /tmp/skill2workflow-authoring-set
```

The result is a value-free report with fixed error codes and a nonzero exit
status when verification fails. Hashes detect accidental or untrusted local
modification; they are not an authenticity signature. Protect the directory
and use an authenticated sharing channel when provenance matters.
Verification also rejects a Workflow DSL containing an obvious secret-like
value, including a historical set whose digests were rewritten after a manual
edit.

All four JSON members also require unique names within each object. Duplicate
names receive `artifact_json_invalid`, even with refreshed digests and equal
values; verification does not silently choose a winner. The fixed report never
echoes the rejected name or value. Re-export from a trusted Skill or use the
explicit source-based repair below: preview reports the old set invalid, and
real repair preserves its original ambiguous bytes in the requested backup.

## Repair A Local Authoring Set

If verification reports a damaged local set and the original `SKILL.md` is
available, rebuild it with an explicit sibling backup:

```bash
skill2workflow authoring-repair path/to/SKILL.md \
  /tmp/skill2workflow-authoring-set \
  --backup-dir /tmp/skill2workflow-authoring-set-before-repair
```

Before replacing anything, run the identical rebuild and verification path in
preflight mode:

```bash
skill2workflow authoring-repair path/to/SKILL.md \
  /tmp/skill2workflow-authoring-set \
  --backup-dir /tmp/skill2workflow-authoring-set-before-repair \
  --dry-run
```

`--dry-run` creates and removes only a private temporary candidate. It leaves
the selected authoring directory and requested backup path unchanged, while
checking the source can produce a fully verified replacement. Its `ready`
result includes only fixed status, prior validity, workflow identity, and
digest; use it to review repair readiness before running the mutating command.

The destination must already be a regular directory and the backup must be a
new directory in the same parent. The command first compiles and completely
verifies a fresh private replacement. Only then does it rename the old set to
the requested backup and place the verified replacement at the original path.
If compilation or replacement preparation fails, the existing set is left
unchanged; if the final replacement rename fails, it attempts to restore the
old set. The compact result reports only whether the prior set was valid, its
fixed verification error codes, and the new workflow identity/digest—never
Skill contents or verification values.

Repair is not an in-place edit, a merge, a provenance signature, or a way to
recover a lost source Skill. Review the preserved backup before deleting it;
publish and execute remain separate explicit actions.

To turn an unchanged, verified authoring set into the existing portable
Workflow Bundle without manually reopening `workflow.json`, use:

```bash
skill2workflow authoring-bundle /tmp/skill2workflow-authoring-set \
  --output /tmp/skill2workflow-authoring-set.s2w
```

This command reads the same descriptor-bound bytes that pass full
`authoring-verify`, then invokes the normal deterministic, secret-checked
Bundle writer. A modified or invalid authoring set cannot produce a Bundle;
the output file is not created. The result is still only a distribution
artifact. Use `bundle-verify` to inspect it and `bundle-publish` separately
when a deliberate immutable publication is appropriate.

## Publish A Verified Local Authoring Set

When the authoring set stays on the same trusted machine as the local control
plane, publish it directly without creating a transport Bundle:

```bash
skill2workflow authoring-publish /tmp/skill2workflow-authoring-set \
  --state-dir /srv/skill2workflow/control \
  --storage sqlite
```

`authoring-publish` reads only the same descriptor-bound Workflow DSL bytes
that pass full authoring-artifact verification, then uses the normal immutable
local publication path. A damaged or altered set is refused before the control
plane is initialized. Repeating an identical publication follows the existing
idempotent publication contract; a different document for the same workflow
version is rejected.

Source verification and DSL validation finish before JSON/SQLite state
initialization, including when the destination already exists. Refusal does
not repair the package or touch that destination. The control plane revalidates
on publication; failures after source admission retain its existing cleanup
limits rather than gaining a filesystem transaction. The same pre-initialization
admission now applies to ordinary `publish` and `bundle-publish`.
To catch a valid set regenerated after review, pass the
[reviewed candidate checksum](workflow-releases.md#publish-a-reviewed-local-draft)
to `authoring-publish`.

It only publishes. It does not trigger a run, resolve credentials, call a
connector, promote an alias, or approve a human gate. Use the separate
`trigger` or `run-published` command after reviewing the publication result.
Use `authoring-bundle` instead when the set must cross a workstation or review
handoff boundary.

## Preflight And Publish To A Self-Hosted Service

When the verified authoring set is local but the self-hosted control plane runs
behind its authenticated service boundary, preserve the same verified-read
contract for both remote steps:

```bash
skill2workflow authoring-service-release-preflight \
  /tmp/skill2workflow-authoring-set \
  --service-url https://workflow.example.internal \
  --auth-token-file /run/secrets/skill2workflow-ingress-token

skill2workflow authoring-service-release-target-review \
  /tmp/skill2workflow-authoring-set \
  --service-url https://workflow.example.internal \
  --auth-token-file /run/secrets/skill2workflow-ingress-token

skill2workflow authoring-service-publish \
  /tmp/skill2workflow-authoring-set \
  --service-url https://workflow.example.internal \
  --auth-token-file /run/secrets/skill2workflow-ingress-token
```

The first command performs only the existing remote release preflight; it does
not write an artifact or call a connector. The second reviews whether the
current `workflow_id@version` is `new`, safely `idempotent`, or already a
`conflict`, using recognition digests only. The third is the separate explicit
immutable publication action. All three refuse a damaged local set before they
read the token or make a network request. Remote publication still does not
trigger work, resolve credentials, promote an alias, or decide a human gate.
Both review responses are point-in-time advice, not authorization, a lock, or
a reservation on later publication; inspect the explicit publication receipt.
For HTTP workflows, add `--http-request-checks` to the first command to check
the verified candidate against the active deployment policy. Use `--input`
for optional non-secret trigger input and `--format text` for guidance.
If blocked, the text identifies declared input fields and required mapping
positions using the submitted candidate. It does not print input values or
undeclared field names.
See [candidate request preflight](api-reference.md#remote-workflow-release--http-request-check-before-publication).
Pass its `candidate_checksum` (or the target review's checksum) to the third
command as `--expected-candidate-checksum` to
[publish only the reviewed candidate](api-reference.md#remote-workflow-release--publish-the-reviewed-candidate).
If the authoring set is regenerated with different content, review the new
checksum before publishing it.

## Reproduce The Controlled Local Delivery Path

To exercise the complete safe handoff from a standard Skill through controlled
runtime completion, run:

```bash
python3 scripts/authoring_delivery_smoke.py \
  --work-dir /tmp/skill2workflow-authoring-delivery
```

The drill creates a private authoring set, deliberately damages it to prove
verification detection, repairs it from the original Skill with an explicit
backup, and then verifies and bundles the recovered set. It publishes the
resulting DSL to an isolated SQLite control plane and proves both human gate
outcomes: one run is explicitly approved to completion and an independent
second run is explicitly rejected to a safe `failed` terminal state. It writes
Bundle, verification, repair, run, audit, and snapshot evidence under the work
directory. It has no network listener, external connector, or credential; it
is a local contract drill rather than a business-workflow or live-provider
validation.

The source-checkout contributor demo (`scripts/demo_bootstrap.py`) and this
authoring-delivery drill both use dedicated-directory admission and a whole-run
exclusive local-process lease. Choose a new/empty directory or one already
marked by the same tool. Unmarked non-empty directories, home/repository paths
and their protected ancestors, target symlinks and invalid markers are refused
before artifact writes; `--no-reset` does not bypass admission or make outputs
read-only. The demo uses `.skill2workflow-demo-smoke`; authoring delivery uses
`.skill2workflow-authoring-delivery-smoke`. New/adopted directories are `0700`
and marker/lock files `0600` on POSIX.

Old unmarked outputs are preserved, not auto-adopted. Use a fresh path and
inspect old artifacts before manual cleanup; never stamp unrelated data to
force acceptance. `smoke work_dir is already in use` means wait for the owner.
Do not delete the retained lock file to force a retry. External output readers
must participate in the same lease or be kept separate from resets; do not
independently reuse a running drill's managed subdirectories. The protocol
coordinates cooperating local processes, not distributed/NFS users, manual
lock removal or hostile path replacement. See the shared
[evidence directory boundary](quickstart.md#evidence-work-directory-safety).

Successful demo JSON and the authoring-delivery evidence schema remain
unchanged. Guard refusals return a nonzero status with concise stderr, no
successful JSON and no traceback. The source authoring script defaults its
protected source root to this checkout; installed library callers can pass
`repo_root=` explicitly when excluding another checkout. None of these script
guards changes normal installed `quickstart`, Workflow DSL or published runs.

## Validate Before Download

Review the validation result in **Topology**. An incomplete draft can be saved
as DSL and repaired later. A graph export requires a valid Workflow DSL
document. See [the workspace guide](installed-ui.md#author-a-workflow).

## Example Gallery

Choose a workflow from **Workflow example** and select **Load example**.

## Run Overlay Inspection

Select **Control plane**, then open a live run to review the recorded events and
its published topology. Local and example snapshots provide a read-only review.

## Safe Write-Back

`write-back` preserves topology and execution identity:

- Node ids are not changed.
- Edges and transition targets are not changed.
- Source metadata, guards, policies, and connector identity are not changed.
- Connector `id` and `kind` are not changed by visual edits.
- Run overlay fields are ignored.

Allowlisted fields:

- Node `title`
- Node `description`
- `action.prompt` for `human_approval`
- `action.instruction` for instruction-like actions
- `retry.max_attempts`
- `retry.backoff_ms` (0..60000 milliseconds)
- HTTP `connector.request.method`
- HTTP `connector.request.url`
- HTTP `connector.request.headers`
- HTTP `connector.request.body`
- HTTP `connector.request.response_mode` (`full` or `metadata`)
- HTTP `connector.request.allowed_origins` (exact-origin list)
- HTTP `connector.request.timeout_ms`
- Node active timeout `timeout_ms` (0..86400000 milliseconds)

For retry counts and backoff, `null` in the graph means “inherit the workflow
default,” not zero. Resetting a numeric override this way removes it from the
exported DSL; an existing legacy `null` is left untouched. An omitted graph
field leaves the source field alone.
In the node inspector, clear **Retries after first attempt** or **Retry Backoff
(ms)** to inherit just that field. Enter `0` to disable retries or the delay
instead. If an imported graph omits a retry field, the inspector shows the
retained source DSL override, if any. Saving without editing it keeps that
field absent from the graph. Enter a whole non-negative number for a numeric override;
booleans and fractional edits are refused. See [runtime retry policy](runtime-policy.md).

Select an HTTP action or HTTP assertion to see its retry limit **per visit**
beside those two fields. For example, if the workflow allows two retries at
125 ms and you enter `1` for the count, the preview shows one initial attempt
plus at most one retry (node override), with 125 ms before that retry
(workflow default). Clear the count to inherit two retries; enter `0` and the
delay is unused. With no declaration at either level the runtime default is
zero. A retry can send an action's request again, or repeat an assertion's
GET and its checks.

This is a policy preview, not a prediction of network traffic. It does not
call the endpoint or write defaults into your DSL. Unfinished edits on this
node hide the limit until corrected or discarded; a graph without matching
source DSL cannot supply it. Invalid settings are flagged instead of being
presented as zero retries. To check the downloaded policy outside the
editor, run `skill2workflow explain saved.workflow.json --format json` and
inspect the node's `retry` object.

To set the first override on a tool call with no `retry` object, enter just
the count or delay you want to change. For example, entering a count of
`1` with no delay override gives the connector one retry using the workflow's
default delay. A retry may send the request again; check that repeating
the operation is appropriate. Leaving both fields empty keeps a missing or
null source policy as it was.

**Save DSL** uses the existing `retry` object format. **Save Graph** marks a
first declaration with `properties.declare_retry: true` so `write-back` can
apply it to the original workflow. Without that literal boolean, retry
values in an old graph still cannot introduce a policy absent from its
source DSL. When sharing with an older release, use **Save DSL**: older
write-back tools ignore first declarations in graphs.

Such an old graph can say `max_attempts: 0` while the DSL actually inherits,
for example, two retries. **Save Graph** keeps the original fields for recovery
and reports **Graph saved (unused retry fields)**. Choose **Download graph
without unused retries** for a separate copy of that export, with its layout
intact. Share the copy with **Save DSL** and run the
[export-pair check](#browser-graph-export). The copy drops only concrete,
unused `max_attempts` and `backoff_ms` fields; it does not change the open
draft, workflow defaults, declared overrides, or extension data. To actually
disable retries, explicitly enter `0` in the tool's inspector instead.

Unsupported visual edits should be rejected or ignored rather than silently changing execution semantics.

### Browser Graph Export

**Save graph** exports a LiteGraph document containing the current DSL and
visual nodes. **Save DSL** exports the editable workflow. Verify the pair with
`write-back --check-export` before handing it off.

### HTTP Inspector Editing

Select the HTTP node and open its JSON configuration, or use **Source** to
edit the request, mapping, retry and assertion fields. Apply the edit and
choose **HTTP requests** under **Check scope** to review readiness without
dispatching the request.

## Adding Node Types

When adding a node type:

1. Update `schemas/workflow.schema.json`.
2. Update `compile_ir_to_workflow()` if the parser/compiler can emit the node type.
3. Update `validate_workflow_structured()` with node-specific requirements.
4. Update `workflow_to_litegraph()` and `web/app.js` so the editor can render and inspect it.
5. Add tests before behavior changes.
6. Add or update an example workflow if the node type is user-facing.

## Adding Compiler Rules

For an author-declared approval, append `<!-- skill2workflow: human_gate -->`
to the selected Skill step. This supports Chinese and other titles without
approval keywords. See [explicit approvals](skill-input-boundary.md#explicit-human-approval)
for placement, rejection rules, and the durable decision behavior.

Compiler rules should stay conservative:

- Prefer explicit Skill IR signals over broad keyword matching.
- Preserve source mapping in `metadata.source`.
- Generate failure transitions for non-terminal executable nodes.
- Keep generated workflows valid under `validate_workflow_structured()`.
- Avoid adding runtime dependencies unless the rule directly supports a spec-backed capability.

Useful test targets:

```bash
PYTHONPATH=src python3 -m unittest tests.test_compiler tests.test_dsl_contract tests.test_visualizer -v
```


The deterministic compiler reads CommonMark block boundaries before selecting steps.
A single-line Setext heading such as `Steps` followed by `-----` selects the same
process as `## Steps`. Indented code blocks and literal HTML examples keep their
source positions in the document. Their contents stay outside the executable list.
