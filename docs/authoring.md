# Authoring Workflows

This guide describes the current authoring surface for `skill2workflow`.

Workflow DSL remains the execution truth source. The LiteGraph editor is an inspection and editing surface that must round-trip back through Workflow DSL validation before a workflow is published or run.

The installed editor bundles its pinned LiteGraph JavaScript and stylesheet.
Opening it through `skill2workflow ui` therefore needs no CDN access, internet
egress, or browser-time dependency install. The version, MIT license, and
asset SHA-256 records live in `web/vendor/litegraph-0.7.18/` for review.
The UI listener binds `localhost` to IPv4 `127.0.0.1`; use `--host ::1`
for IPv6 loopback and connect to the matching address.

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
one local `SKILL.md` and select **Compile SKILL**. The loopback UI process parses
and compiles that one in-memory document into a draft Workflow DSL document.
If it found authored steps, the result opens in the editor for review.

If no steps were found, the current graph, unfinished HTTP fields and test
input stay in place. Choose **Keep current draft** to continue editing, or add
a list under `## Checklist`, choose the corrected Skill and compile again.
**Replace with generated step** opens the compiler's one progress-recording
step and clears the old test input. It uses the result already reviewed; it
does not compile again. A newer draft edit or file selection cancels that
choice. For builds that must reject a fallback, use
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

Starting **Load Example**, choosing a JSON file or staging a Skill immediately
retires older pending imports. A late response, file read, parse failure or
embedded-example fallback cannot replace or repaint a newer selection. Editing
node fields (including an uncommitted invalid edit) or connections also retires
pending work; layout changes are checked against the current graph snapshot.
The replacement prompt includes text already visible in the inspector, even
if autofill has not sent an input event. Confirming covers the draft as it
stands then: if you edit it again while the file or compilation is loading,
the newer edit stays and the replacement is cancelled.
Retry the intended import explicitly after editing. Cancellation is best-effort;
revision/snapshot checks still protect the draft when a fetch cannot be aborted.
Local JSON and Skill file reads also have a 60-second browser waiting deadline.
If a read times out, the current draft and any previously staged Skill remain
available; choose the file again to retry. Retiring or timing out a read does
not guarantee that the browser's underlying file operation has stopped, and a
busy browser can delay the deadline callback or synchronous parsing.
Built-in examples are streamed as strict UTF-8 and limited to 8 MiB, matching
the installed UI's static asset limit. Their request and streamed response have
a 60-second browser deadline; timeouts preserve the current draft, or open the
identified embedded example on initial startup only. A busy browser can delay
the deadline callback, and cancellation does not guarantee server work stopped.
This does not add a size limit to
manually selected Workflow DSL or LiteGraph files.

**Load JSON** reads the selected file as strict UTF-8. It accepts a single
leading UTF-8 byte order mark and keeps a real `�` (U+FFFD) inside a string.
If a byte sequence is invalid, even inside an HTTP request body, the editor
refuses the whole import instead of substituting `�` and changing the DSL.
Reopen the original in its known encoding, save a UTF-8 copy, and choose that
copy. The active draft and any staged Skill are kept. A browser without a
byte reader and UTF-8 decoder cannot import the file via a lossy text fallback.

A JSON read, parse, or graph-construction failure shows fixed correction and
reselection guidance beside the toolbar without echoing parser text, private
values or filenames. The loaded graph, unfinished inputs and separate
validation are retained. Choose a corrected Workflow DSL or LiteGraph JSON file
to recover. A failed example or JSON import retains a previously staged Skill
for compilation. Starting an import cancels an in-flight compilation; retry it
if the import fails. Successfully loading a document clears the staged Skill;
choose it again before compiling.
Raw JSON imports also require unique field names in every object, including
equal repeats and escape-equivalent names. Ambiguous Workflow/LiteGraph files
are refused with fixed correction guidance before replacing the graph; the
names, values and filename are not repeated in the feedback. The same guard
applies to example and compile replies. A repeated field in an initial example
does not silently open the embedded fallback; use corrected source instead.
Unique names in separate objects and distinct Unicode strings remain valid.
The editor also refuses graph imports when node or link identifiers are
missing, duplicated, or changed during graph construction. Repair the original
graph before retrying; this identity check does not replace DSL validation.
If the initial example request is unavailable, the editor opens an identified
embedded example; precision loss or repeated fields do not use that fallback.
A later example loading failure keeps the current draft and unfinished
inputs; use **Load Example** to retry.

This does not add autosave, a general unsaved-change dialog or browser persistence.
A newly requested import may still replace the prior draft intentionally; the
protection is against obsolete asynchronous work. Save the reviewed DSL/graph
through the existing explicit downloads. Execution and publication remain
separate actions.

## Check Draft Input In The Editor

Choose **Check HTTP requests** to review endpoints, origin policy, body size
and input mappings for every HTTP tool node in the draft. A blocked result
identifies the request field to edit. [HTTP request checks](workflow-preflight.md#http-request-checks)

The inspector's **Workflow input** disclosure reviews the whole draft, not the
selected node. A declared contract opens it automatically. It lists field names,
types and required/optional status; **Full input schema** exposes the complete
read-only source contract, including nested constraints. Change the Skill or
source DSL to edit the schema. Without a declaration, the panel explains that
required connector mappings can still need input. A graph without embedded
source DSL cannot be checked.

Use **HTTP Action + Typed Input** in the example selector, or compile your own
Skill. For that bundled example, `skill2workflow example-input http-action-flow`
prints a synthetic object you can use as-is. Enter non-secret JSON in **Test input JSON** and choose **Check input**.
If you already have an `input.json` for the CLI, choose **Load input file**
next to the field instead of pasting it. This reads one UTF-8 JSON object
(up to 1 MiB, no byte-order mark) into this tab and replaces the text only
after it passes local JSON checks. It works in static preview too. No check
runs until you ask. A failed read keeps your previous input; typing, clearing
the field or loading another workflow retires an unfinished read. The text
field normalizes line endings to LF; number literals and JSON escapes keep
their original spelling. To repeat the check on the same data, use:

```bash
skill2workflow preflight saved.workflow.json --input input.json --http-request-checks --format text
```

Blank input (including ordinary spaces, tabs, CR or LF) checks `{}` as omitted;
other whitespace such as a non-breaking space is not an empty JSON document.
Supplied input must be a JSON object. If a field repeats in the same object,
the editor identifies the line of its second declaration without displaying
the field or its value. Correct it in place and check again. Incomplete
Unicode characters and overflowing decimals also stop the check before
anything is sent to the local helper.
The installed `skill2workflow ui` helper runs the existing
[input/mapping preflight](workflow-preflight.md) against the current draft,
including allowlisted node edits. No live service configuration is required.
Array mapping sources use the same index rules as HTTP execution; missing
required sources block the check, while missing optional sources do not.
For example, **HTTP Connector** maps from `/input/customer_id`. Enter
`{"customer_id":"example"}` in **Test input JSON**, without an extra `input`
wrapper. If a required source is missing, the editor names the top-level field
or shows a nested JSON Pointer relative to the object you enter. These hints
come from the draft mapping even when there is no input schema.

Select **Also check HTTP mapping details** before **Check input** to request
the existing detailed 0.2.0 report. It also checks query scalar types, object
parents for body mappings, and final mapped URL/body byte limits for HTTP
actions and assertions. Blocked results identify the node and a fixed next edit,
not the submitted values. In either detailed review, invalid input or a missing
required mapping source prevents checks on mapped values for the whole draft.
The editor tells you when those checks did not run; correct the input and check
again. The option is off by default and resets on document
replacement. Changing it clears the old result and retires a pending check.
Basic checks retain their 0.1.0 request/report; detailed checks never silently
accept a basic report from an older helper. If unavailable or refused, start an
up-to-date installed UI or use `preflight --http-mapping-checks` in the CLI.
The detailed check retains the existing 16 MiB mapping-work estimate bound;
an over-budget check is refused, not reported ready.

Choose **Check HTTP requests** to check input, mappings, and the request
configuration together. This separate action uses the local 0.3.0 report
regardless of the mapping checkbox. It reviews every built-in HTTP action and
assertion in the current draft, including workflow origin restrictions. For
example, a draft with no required input can pass **Check input** but still
need a URL before an HTTP node can run. For a request configuration issue,
choose **Inspect** beside the finding to center that node and focus its URL,
body, or complete connector configuration. Same-title nodes show their IDs.
For a rejected URL with a known correction, the finding gives the same hint
as the URL field without repeating the address.
Assertions stay read-only: fix those in the Skill or source DSL and reload.
Opening a finding does not apply a fix; edit the draft and check again.
For a mapping issue, either detailed check shows the DSL pointer and the
recorded Skill line when available. For example, a pointer ending in
`input_mapping/1/from` identifies the second mapping's source. Choose
**Inspect** to select that exact string in the read-only connector JSON.
A missing source can often be fixed in **Test input JSON**; if the schema
requires an object but the query needs a scalar, change the mapping in the
Skill or source DSL and reload. A non-object body parent points to the
mapping's `to` field or to the literal body. A combined size limit points to
the whole request, not an arbitrary entry. If the action's graph configuration
would select the wrong mapping, **Inspect** offers the graph repair when
available; the DSL pointer still identifies the field that was checked.
After correcting an unfinished URL or request body, you can check immediately
without leaving the field or saving. The check uses the same visible edits
as **Save DSL**. If the form or test input changes while the check is running,
its old result is discarded; check the current draft again.
The result does not contact endpoints, resolve credentials, check
live service policy, or export the draft. If the helper does not support
this report, use [CLI request preflight](workflow-preflight.md#http-request-check);
the editor does not substitute a weaker check.

Test input is not part of **Save DSL**. To repeat this review from the CLI
without saving the input separately, pipe it to local
[`preflight --input-stdin --http-request-checks`](workflow-preflight.md#local-draft-check)
against the exported workflow. With `--format text`, a blocked request
points to the field to add or edit in that DSL file; recheck after correcting it.

Blocked results explain missing required fields, expected JSON types, disallowed
enum values, text length and numeric bounds using the existing backend verdict
and declared schema. Input locations are JSON pointers relative to the payload:
`/record_id` means the top-level field, not an extra `input` wrapper; nested
array items include their index, and `~1`/`~0` escape `/`/`~` in field names.
Undeclared fields get a removal hint without repeating their names. Rejected
values and arbitrary backend messages are never displayed. Unknown or
unsupported reason evidence gets a generic schema-review hint; contradictory
reports fail the check. Required mapping issues still identify their source and
node. Correct the JSON and check again. Ready means the input contract and
required mapping sources passed; opted-in detailed checks additionally cover
the deterministic HTTP mapping problems above. Neither result proves static
request validity, credentials, provider availability or future execution.
A check never publishes,
starts or resumes a run, resolves credentials, or sends the workflow's HTTP
request. Static hosting reports that the installed UI helper is needed rather
than claiming validation passed.

Input is ephemeral test data: the editor does not put it in browser local
storage, Save DSL, Save Graph, or server-side files. **Clear input** removes it;
loading or compiling another workflow clears it and the old result. Input and
node edits, including adding or removing a node, invalidate readiness, and
stale asynchronous responses cannot mark a changed draft ready. This is not
encrypted or secret storage. The check sends
the original JSON number text to the local helper, avoiding browser rounding
before Python validation. An integer too large for JavaScript's number type
can still be checked exactly, subject to the helper's usual input and decoder
limits. This works because test input is forwarded as text, not edited into
the DSL. The helper does not echo input values in its result.
The browser waits at most 60 seconds for the check and its streamed report.
On timeout it reports that no readiness result was produced, keeps the test
input and draft for retry, and cancels the browser request on a best-effort
basis. This does not guarantee that local helper work already started has
stopped; a busy browser may delay the deadline callback.

The text box accepts at most 1 MiB of UTF-8 input; canonical input also uses the
shared 1 MiB limit. Draft DSL is bounded to 2 MiB, the combined request to
3 MiB + 1 KiB, and the preflight report to 64 KiB. For the local detailed
checks only, the editor explicitly requests
`application/vnd.skill2workflow.draft-mapping-review.v1+json`. Its response
contains `report` (the unchanged report) and `mapping_indices` (one zero-based
HTTP mapping index or `null` per visible issue), adding at most 512 bytes.
Without this opt-in the helper returns the original bare report;
with an older helper the editor still shows its findings without guessing a
mapping position. Existing preflight bounds
remain 1,000 nodes, 128 top-level input properties, 2,000 mappings per node and
64 issues. Duplicate keys, nonfinite values and malformed UTF-8/JSON are refused.
Reports may contain workflow/node identities and field paths; review names
before sharing them. No new Workflow DSL or report schema is introduced.

Developer qualification keeps Python-only installation unchanged. Package smoke
requires all eight existing schema-reason reports and array-mapping cases from
the installed helper;
the release-artifact CI job additionally runs `scripts/draft_input_ui_smoke.py
--executable /path/to/installed/skill2workflow --browser-module-tests` with Node
against the actual served module and real installed reports. Node is a
development test tool, not an application runtime dependency.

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

For a draft opened in the installed editor, select **Validate DSL**. The fixed
loopback route validates the assembled Workflow DSL with the same compiler
validator as the CLI. Its bounded response reports only stable issue codes, so
author-entered content and local paths cannot be reflected into the result. An
issue that applies to a node can additionally report only its zero-based node
ordinal; the editor checks it against the submitted draft and renders it without
accepting a server-provided node name. Findings with extra fields or an
out-of-range ordinal are refused. Only known compiler issue codes are
displayed; an unknown code gets a fixed message directing the author to CLI
validation. **Save DSL** repeats
the same check before downloading the artifact.
If the draft changes during a check, the old result is discarded and a pending
save does not download the old snapshot; validate or save the current draft
again. This includes a URL that changed in the inspector before its input
event arrived. The browser reads at most 32 KiB of strict UTF-8 for the validation
response and shows fixed guidance if it cannot safely read the result.
Validation and its streamed response share a 60-second browser deadline. If it
expires, the editor preserves the draft and does not download a DSL; retry or use
the CLI validator. A timeout is not the static-server fallback: that fallback
still requires the explicit unsupported-route response. Browser cancellation is
best effort and does not guarantee that local helper work has stopped; a busy
browser can delay the deadline callback.

This is a structural contract check, not business approval, credential
validation, publication, execution, or a guarantee that a workflow's effects
are appropriate. A missing endpoint can be valid DSL. After **Validate DSL**
or **Save DSL**, **Open HTTP checks** opens the workflow input panel and
focuses **Check HTTP requests**; it does not submit the test input. Choose
the latter explicitly to check configuration and mappings. A URL advisory
is not itself a preflight result.

On the source checkout's static preview (`python3 -m http.server`), the
same URL edits and downloads work, but there is no compiler or HTTP
preflight helper. Selecting a Skill, validating or saving a draft, and
checking test input do not submit those contents to the static host.
**DSL saved (local checks)** means just that. Check the
file you actually downloaded, not the Skill or example you started with:

```bash
skill2workflow validate saved.workflow.json --format json
skill2workflow preflight saved.workflow.json --http-request-checks --format text
```

Add `--input input.json` to the second command for non-secret test input.
With the unchanged Sales Follow-Up example, validation passes but preflight
is blocked at the missing CRM request. After supplying a valid URL and
downloading again, both commands pass for that example. Neither sends the
request. The editor offers a local-only download on a static preview, or
when a helper explicitly reports an unsupported route or method (404, 405
or 501). A failed local check, compiler rejection, unexpected server error,
timeout, or edit during the check does not trigger this fallback.

This local compile route is intentionally unavailable from a generic static
server such as `python3 -m http.server`; use `skill2workflow ui` for the
interactive compiler path. Do not place credentials, tokens, customer data, or
other secrets in a Skill document.

## Example Gallery

The web editor can load example Workflow DSL files from:

```text
examples/workflows/
```

Current examples:

- `approval-flow.workflow.json`: approval-oriented flow with a manual human gate
- `sales-follow-up.workflow.json`: sales follow-up with account-owner approval and CRM update boundary
- `customer-service-escalation.workflow.json`: support escalation with SLA check, lead approval, and handoff audit
- `risk-review.workflow.json`: risk decisioning with policy check, analyst approval, and disposition audit
- `operations-analysis.workflow.json`: operating metrics analysis with owner confirmation and action tracking
- `http-connector.workflow.json`: authoring example with manual approval followed by an HTTP connector request and input mapping
- `http-action-flow.workflow.json`: a typed input, an approved HTTP action and an executable JSON result check
- `two-stage-http.workflow.json`: a separate human decision before each of two HTTP actions

See the [example guide](examples.md#two-stage-http-action) to try the two-stage example without calling either endpoint.

Regenerate a LiteGraph fixture from a Workflow DSL file:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli visualize examples/workflows/http-connector.workflow.json -o examples/workflows/http-connector.litegraph.json
```

## Run Overlay Inspection

The editor can also inspect read-only execution evidence when a run-state file is supplied:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli visualize examples/workflows/approval-flow.workflow.json --run-state /tmp/skill2workflow-state/runs/<run_id>.json -o /tmp/approval-flow-overlay.litegraph.json
```

Overlay data is attached under `properties.run_overlay` for each LiteGraph node and summarized under `extra.run_overlay`. It is derived from run state and, when available through control snapshots, promoted audit events. It can include status, current-node marker, event count, latest event type, connector id/kind/status, attempts, retry/recovery flags, compact trigger metadata, and audit event counts.

Overlay data is view state only:

- It is not part of Workflow DSL.
- It is not written back by `write-back`.
- It must not contain raw connector output, resolved credentials, authorization headers, raw webhook bodies, or full trigger input values.

For control-plane inspection, export a snapshot and open the Nodes tab in `web/control.html`:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli control-snapshot --state-dir /tmp/skill2workflow-control -o /tmp/skill2workflow-control-snapshot.json
python3 -m http.server 4173
```

Wheel users can serve the packaged editor and inspector with
`skill2workflow ui --port 4173`; see [`installed-ui.md`](installed-ui.md).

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

Graph imports are checked before reaching the bundled visual library.
Prototype-assignment names (`__proto__`, `constructor`, `prototype`) in graph
structure or direct node assignment objects, runtime method overrides, and
node `graph` references are rejected without replacing the current draft.
These are visual import restrictions, not a recursive ban on JSON keys:
connector payloads, source metadata and graph `extra` data retain literal
keys. Inspector staging and graph export do not interpret such keys as
inherited configuration. Workflow DSL and CLI write-back contracts are
unchanged.

`Save Graph` writes every live node title explicitly, including titles equal to
the node type's default (such as Start, Failure, and End). It synchronizes the
selected parameter form before serializing, so node timeout and retry-backoff
edits appear in both graph properties and the embedded source DSL. A successful
download shows `Graph saved`; invalid form input blocks the download.

Use the downloaded graph with its original Workflow DSL, then validate the
edited result before publishing or running it:

```bash
skill2workflow write-back original.workflow.json downloaded.litegraph.json -o edited.workflow.json
skill2workflow validate edited.workflow.json --format json
```

You may use `-o original.workflow.json` for an intentional in-place DSL
edit. Use a separate output, as above, if you need the original for review.

If you kept both **Save Graph** and **Save DSL** downloads, check them against
the DSL you originally opened without writing a third file:

```bash
skill2workflow write-back original.workflow.json downloaded.litegraph.json --check-export saved.workflow.json
```

`Editor exports match.` means the saved DSL is valid, the graph embeds that
same DSL, and applying the graph to the original reproduces it. The check
also compares each visible connector binding: a graph that hides a URL that
ordinary write-back inherits does **not** pass. Whitespace, object key order
and canvas layout do not affect the comparison.
An unused retry override also fails the check, even if its number happens
to equal today's workflow default: a fixed override and inheritance are not
the same declaration. An omitted retry field that retains its source value
is still valid; the inspector shows that value.

If it fails, add `--explain-mismatch` to the same command:

```bash
skill2workflow write-back original.workflow.json downloaded.litegraph.json \
  --check-export saved.workflow.json --explain-mismatch
```

For example, `Graph: /nodes/4/properties/connector/request/input_mapping/1/from`
and `Saved DSL: /nodes/2/connector/request/input_mapping/1/from` refer to the
second mapping on the **same** node. Use the indicated index in each file;
the canvas and DSL node orders need not match. If checks use the intended
DSL mapping, choose **Use DSL mappings in graph** in the editor, then save
and check both files again. An `(absent)` field is missing, not JSON `null`.

The explanation names one place to compare, not every difference. **Replayed
DSL** means the in-memory result of applying the graph to the original, not a
fourth file. A wiring location identifies the link or port being checked,
not necessarily the end to edit. If node identity cannot be established,
the verifier does not guess a pair of nodes. Paths use fixed field names
and zero-based positions only; body keys, headers, credential values, node
IDs and unknown extension names are not printed. Opaque data and very long
arrays may be identified only by their containing field. Nothing is written.

The graph's top-level `workflow` header must identify the same release as
its embedded DSL: ID, name, version, status, description and entry node.
An empty description may be omitted. If an old graph is simply missing
header fields, open it and use **Save Graph** again: the editor fills them
from the embedded DSL and keeps any extra graph labels. If an explicit field
disagrees, the editor names the field and keeps your current draft, including
unsaved edits. Compare the files with the intended original before choosing
which one to reopen. Changing the graph label does not publish a version.
An unsupported **graph format version** is a different error: use a compatible
editor or reopen the source DSL. Do not change the workflow's release version
to fix a file format mismatch.

Approval prompts, step instructions and declared node timeouts must also be
visible in the graph. Ordinary write-back treats omitted fields as “keep the
source value”; an export meant for review must show what it keeps. To repair
an older sparse graph, open it in the editor, inspect the gate, then save both
downloads again. When the embedded workflow ID, version and node identities
match, the editor fills the missing fields from that DSL, even for nodes you
never select. An explicitly cleared prompt or timeout stays cleared.
Without a matching embedded source, reopen the intended DSL instead.

Each canvas link must also appear once at its source output and once at its
target input. The check catches dangling links and misleading port references
even if ordinary write-back would produce the same DSL. Two connections on
the same branch are allowed when both edges exist in the DSL. Moving nodes
or consistently renumbering canvas IDs does not change the result.

A mismatch exits nonzero without printing workflow values or modifying a file. To recover, reopen
the intended draft and save both downloads again. A legacy graph without an
embedded DSL still works with ordinary write-back, but cannot prove this
agreement. This check does not run the workflow or certify an endpoint.

In the editor, **Validation** reports a link whose ports disagree as soon as
the graph is loaded. **Validate DSL**, **Save DSL**, and the input/request
checks stop locally until the wiring is corrected. For a disconnected port,
**Save Graph** keeps the editable draft and labels it as a recovery copy.
Choose **Reconnect missing ports** if it appears. The editor fills only
missing references to existing flow links whose endpoints, branches and counts
agree with the embedded DSL. Your HTTP changes, unfinished fields and canvas
layout stay in place. Nothing is saved or run; use **Save Graph** to keep
the repaired layout and **Save DSL** when the draft is ready.

If the graph has no source DSL, a port already points elsewhere, or the
connections are ambiguous, the button stays hidden. Reconnect the link
manually at its intended ports, or reopen a known-good DSL/graph.
If the ports agree but a parallel branch is missing or duplicated, restore
the number of connections declared in the DSL. No links are repaired silently.

If the graph's node set differs from the embedded Workflow DSL, the editor
blocks DSL validation, input checks and DSL download rather than silently
dropping or restoring nodes. **Save Graph** remains available to preserve the
visual draft, but reports the mismatch; restore the original node set before
using `write-back`. Adding or removing executable nodes requires editing the
authoritative Workflow DSL, including its transitions, then reloading it.
Changed links are likewise retained in a recovery graph with a topology
warning, but cannot be written back to the existing DSL. A declared
`on_fallback` transition has its own graph output and remains distinct from
success and failure; its execution semantics remain those of the source DSL.
If a node's displayed type conflicts with its source DSL type, the editor
flags the conflict and blocks DSL checks and export. **Save Graph** retains
the visual draft for repair and leaves that node's embedded source unchanged.
CLI write-back rejects explicit type conflicts, while accepting omitted legacy
type metadata.
The editor also flags a missing, added or conflicting visual connector when it
does not match the source DSL, and preserves the visual draft with **Save
Graph** for repair. In particular, missing HTTP request guidance remains
visible if the source HTTP connector is hidden by such a conflict. For legacy
graphs, CLI write-back still treats an omitted or null graph connector as no
connector edit and preserves the source binding; regenerate the graph from the
source DSL to make the connector visible in the editor.
The same recovery rule applies when a visual HTTP request omits fields present
in the source request: the editor flags the omission instead of implying the
source configuration was removed. CLI write-back retains its existing behavior
of preserving omitted request fields. Explicit HTTP field edits remain allowed.

To keep the rest of an imported graph, choose **Review incomplete HTTP
request** under Validation. It selects the affected HTTP node and shows which
top-level request fields are missing. Reviewing does not change the draft.
Choose **Restore missing fields from DSL** to copy just those fields from the
embedded source into this node. An absent request object can also be restored.
An edited URL, empty headers or explicit `null` body stays as entered; fields
are never merged recursively. Repeat for other nodes, then check or save the
DSL as usual. Restoration does not send a request or resolve credentials.

If an imported graph has *different* HTTP input mappings, **Save DSL** and
input checks still use the source mappings. **Save Graph** keeps the visual
values for recovery and reports **Graph saved (mapping difference)**. To
share a matching pair without losing other edits:

1. Choose **Review HTTP mapping difference** under Validation, or select
   the affected node. This works for HTTP actions and assertions with a
   graph request object; it does not reconstruct a missing assertion binding.
2. Choose **Use DSL mappings in graph**, or **Remove graph-only mappings**
   if the source did not declare any. Only this node's graph `input_mapping`
   field changes. If the action also omits other request fields, restore the
   omissions first; replacing different mappings is a separate choice.
3. Save both files and run the [export-pair check](#browser-graph-export)
   against the original DSL. To change what executes instead, edit the
   Skill or source DSL and reload it.

Other connector differences can also prevent the files from forming a
reviewable pair. For example, an imported graph might show a different
assertion result or credential handle while execution still uses the DSL.
**Save Graph** keeps that version for recovery and reports **Graph saved
(connector difference)**. Choose **Review connector difference**, or select
the node, to see which parts differ. The hint lists categories such as
assertion criteria or credential bindings, not their values.

If the DSL configuration is intended, choose **Match graph connector to DSL**.
This replaces only the selected node's visual connector with the configuration
that DSL write-back would produce. Exportable HTTP edits such as a revised
URL or body stay; graph-only connector fields are discarded. The node title,
position and other nodes are not replaced. Keep the recovery download first
if you need those graph-only values. Repeat for any remaining nodes, save
both files and check the pair. This also works for matched custom connector
bindings; it does not call a connector or resolve credentials.

Correct any unfinished edits on the selected node first. If the graph has
no matching source node set, the connector identity conflicts, or a mutable
HTTP request is explicitly null or malformed, no whole-connector repair is offered.
Use **Save Graph** for recovery and reconcile the graph with its source.

If an imported HTTP graph has a response mode other than `full` or `metadata`,
or an `allowed_origins` value that is not a list, DSL checking and export are
blocked. **Save Graph** preserves the invalid visual value for repair without
applying that node's edits to its embedded source; correct the graph JSON and
reload it, then validate before publishing. Other compatible node edits remain
in the embedded source. Complete origin validation still requires the local
helper or CLI, not the browser's partial checks.
Existing failure branches may lead to recovery steps or human gates, and
success branches may lead to a failure terminal when the DSL declares that
route. The editor does not infer approval or change those transitions.
When an edge has no recognized branch label, its output is inferred from its
target (fallback before failure before success if targets overlap). Its
original label is preserved in the source DSL.

Graph-only editing also synchronizes parameter controls,
but does not invent an embedded source DSL. This does not repair blank titles,
accept changed identities/topology, or add new editable execution fields.
The pinned third-party LiteGraph assets are unchanged.

If a parameter is invalid, the editor keeps the unfinished form values when you
select another node. Under **Validation**, choose **Go to unfinished field** to
focus the field and see its error beside the input, even on another node.
If several nodes need attention, the editor starts with the selected one when possible. Correct
the reported field, then use the button again if another error remains.
To abandon that node's unfinished form instead, choose **Discard this node’s
unfinished edits**. This restores its last applied draft values, not the
original imported values. The HTTP notice updates immediately and focus
returns to the field that failed. Other nodes' edits stay as they were.
Navigating does not apply an edit or send a request. Both DSL and graph
downloads remain blocked while any node has invalid pending input. These
values exist only in the current page, not in the Workflow DSL.
Replacing the draft asks before discarding them. The editor also protects valid
graph edits, including node changes and canvas layout, and newly compiled Skill
drafts: replacing a changed draft requires confirmation, and leaving or
reloading requests a browser warning. If confirmation is unavailable, the
editor keeps the draft. Browsers may suppress navigation warnings, so do not
rely on them as a backup.

**Save Graph** initiates a graph download and resets this change warning; verify
that the browser actually saved the file. **Save DSL** alone does not reset the
graph warning because it does not preserve the complete visual draft and
layout. The warning is based on the current graph since it was loaded or the
last graph download was initiated; it is not an autosave or proof of a durable
file. Correct or discard unfinished inputs before either download.

Node timeout, retry and HTTP timeout controls are text fields with a numeric
keyboard hint. They preserve incomplete edits such as `-` so you can correct
them after changing selection; they do not provide native number-stepper arrows.
New numeric edits must be exact non-negative integers no greater than
`9007199254740991`, as well as meeting the field's own range. This is a browser
editing limit, not a new Workflow DSL limit. In graph fields, quoted `"2.0"`
retries or a `"1.25e3"` timeout mean exactly 2 retries or 1250 ms in both the
editor and CLI write-back. No fractional part is rounded away. This does not
reinterpret an unchanged legacy HTTP timeout in the DSL. Use JSON integers
in graphs for older CLI versions, or share **Save DSL**.

If an imported graph changes an HTTP request timeout using quoted text, the
DSL may contain the right number while the graph's connector still shows a
string. Use **Match graph connector to DSL** before sharing the pair: the
connector check compares JSON types as well as values.

If a node timeout or retry field says **Invalid numeric value**, the imported
graph value cannot be shown faithfully in a single-line number field (for
example, `[1]` is not the number `1`). Enter the intended integer, or clear
the field to remove the override. Merely selecting the node will not fix it.
Legacy integer text such as `"1_000"` still works in ordinary CLI write-back,
but the export-pair check flags its location: use `1000` when sharing the graph
with the editor.

Browser JSON parsing can also
change numbers in source documents. For JSON imports, example and Skill
compile results, and HTTP JSON edits, the editor checks whether each number
would retain its decimal value and integer-or-float form on serialization. It
accepts exactly round-trippable large integers, but rejects rounding, overflow,
underflow, and changes such as `1.0` becoming `1`. The active draft stays in
place. For affected workflows, use a lossless editor and the CLI to modify and
validate the original rather than changing its numbers to fit the browser.

### HTTP Inspector Editing

Selecting an HTTP node and saving without edits preserves its request exactly,
including omitted method, headers, body, and timeout fields. Blank controls mean
not declared; placeholders show runtime defaults but do not insert them. Only
changed controls are applied. Invalid JSON, method or timeout edits and missing
HTTP(S) URLs are rejected before changing the HTTP request. Reverting all
controls to their selected values restores the original request, including
property absence.

Fixing a URL does not edit the node's title, description or action text.
A single-line title box cannot show embedded line breaks, and a textarea
displays Windows and Unix line endings alike. **Save DSL** and **Save Graph**
keep the original text when those controls are untouched. To add a question
to a gate whose action is `human_approval`, fill **Approval prompt**. For a
`tool_call`, `verification` or `agent_instruction` action, fill **Action
instruction**. Opening the node and saving without typing does not add a
field. If an old gate also has an instruction, you can edit it separately;
adding the prompt preserves the instruction, including its original line
endings. These fields do not create an action or change its kind.

Headers/body JSON also requires unique names within each object, even for
equal repeated values or equivalent escapes. A repeated field remains visible
as unfinished input with a fixed correction hint, survives node selection and
blocks both downloads; it is never silently deduplicated or applied. Keep the
intended declaration explicitly, then save again. The active graph request and
source DSL remain unchanged until all inspector edits are valid.

To reset a previously declared value, enter `GET` for method, `{}` for literal
headers, `null` for no body, or `0` for the default timeout. Clearing a declared
control is not a field-deletion command. Explicit JSON `null`, `false`, `0`,
empty strings, arrays, and objects remain typed values. `null` supplies no
literal body; existing body input mappings can still build one at execution.
Credential handles, input mappings, response retention, origin policies,
and other fields not exposed by the form remain unchanged. The generic HTTP
editor does not edit the read-only HTTP assertion binding.

These are browser editing rules, not a new DSL or CLI write-back deletion
protocol. Continue validating saved DSL before publishing or running it.

Opening or moving a node does not normalize old HTTP field types. For example,
an existing `method: null` or `headers: null` stays null in both **Save DSL**
and CLI `write-back`. A non-text method or URL is left out of the text box;
its original JSON remains visible under **Review complete connector
configuration**. To replace it, enter the intended text. A URL stored as a
one-element array is not a configured URL, even if its element looks like one.
New or changed methods and URLs must be strings; new or changed headers must
be an object. A graph with a conflicting edit can still be saved for recovery
without applying that node's edits to its embedded DSL.

For an existing HTTP `request.timeout_ms`, a layout-only change or an edit to
another field keeps the source scalar's value **and type**, in the editor and
in CLI `write-back`. For example, a legacy `0.5` stays `0.5`, and `"3000"`
does not silently become the integer `3000`. Preservation is not a recommendation
to use these forms. When changing the timeout, specify a non-negative whole
number of milliseconds; booleans and fractional edits are refused. If you
need to change only the type of a legacy value with the same displayed digits,
edit the source DSL explicitly and reload it.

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
