# Workflow DSL Contract

This document describes the public contract for Workflow DSL `0.1.0` and the
explicit decision/data extension in `0.2.0`.

## Decisions and data in 0.2.0

The exported `workflow-0.2.0.schema.json` defines `decision` nodes with ordered
`branches: [{when, to}]` and a mandatory `default`. First match
wins. A predicate contains `path` plus exactly one of `equals`, `in`, `exists`,
`gt`, `lt`; there is no expression evaluation or template language. JSON
Pointers read `/input/...` or `/nodes/<id>/output/...` from successful durable
results. Null is present; absent pointers do not match comparisons; booleans
never compare as numbers. Numeric comparisons on other types do not match.
All nodes must be reachable and the 0.2 transition graph must be a DAG.
Decision branch/default edges use labels `branch_0`, `branch_1`, …, `default`.
They are view metadata matching the authoritative node branches.
See the [standalone schema export](reference.md#standalone-json-schemas).

Full HTTP bodies remain stored as strings. The decision context decodes valid
JSON in a detached view; stored output is unchanged. Select `response_mode:
"full"` explicitly to route on a body. Metadata retention exposes no body.
`decision_evaluated` records a zero-based `branch_index` (null for default),
without the looked-up business value.

In a Skill, `<!-- skill2workflow: decision {...} -->` declares routing. Targets
and `/nodes/<step-number>/output` references resolve to stable generated node
IDs. Targets may be one-based step numbers, unique exact titles or terminal
names `end`/`failure`. Optional `next` on explicit `step`, `human_gate` or HTTP
annotations makes branch convergence/termination explicit. See the
[risk-routing Skill](../examples/skills/risk-routing/SKILL.md) and the
[reviewed design](superpowers/specs/2026-11-16-decision-node-design.md).
LiteGraph gives each branch a separate output port; write-back preserves
branches and topology. Edit branch rules in DSL, then reimport the graph.

Workflow DSL 0.3 adds parallel groups, bounded loops, published child workflows, compensation, structured approvals, signals, timers and replayable checkpoints. [Durable workflow execution](durable-execution.md).

## Descriptive and reserved fields

Explicit DSL 0.2 Agent nodes enforce `requires` as successful node-output
dependencies and validate `output_schema` before accepting a completed result.
The root must be an object using the same bounded subset as `input_schema`.
`connector.kind` is `agent`, `connector.id` selects a registered external
adapter, and `action` has kind `agent_instruction` and a nonempty instruction.
Requires IDs must exist and dominate the Agent on every incoming path.
Agent context includes input and only those required outputs; a missing output
fails the node without calling the adapter. Completed validated structured
output is durable business data. See [the protocol](connectors.md#agent-connector-protocol).

`guards` and node `guard` are descriptive HARD-GATE text, not enforced policy.
`requires`, `produces`, `state_schema`, `checkpoints` and `edges[].condition`
are reserved and ignored by the 0.1 runtime. In 0.2, `produces`, guards, state
schema, checkpoints and edge conditions remain descriptive; decisions and node
transitions determine routing. Explicit Agent `requires` is defined by the
[Agent protocol design](superpowers/specs/2026-11-16-agent-connector-design.md).
Until that explicit protocol is used, requires is descriptive too.
`validate_workflow_notices` and CLI `validate --format json` expose nonempty
reserved fields as `descriptive_field` notices, separate from errors. These
notices neither grant execution nor prevent publication. A completed
descriptive result means recorded progress only.

The Workflow DSL is the execution truth source for `skill2workflow`. Visual graphs, generated LiteGraph JSON, and future UI editors must round-trip through this DSL before execution or publication.

See `docs/workflow-dsl-compatibility.md` for the release-line compatibility policy and `docs/stability.md` for stable versus experimental surfaces.

## Schema

The development CI job runs `tests.test_schema_conformance` with pinned
`jsonschema` tooling against every committed workflow example, the Agent
contract and malformed known-field/conditional contracts. Pydantic models define the
versioned DSL shapes. Runtime validation also checks cross-node references, reachability,
DAG topology, dependent input-schema rules and UTF-8 byte limits. Unknown extension
properties remain permitted. Reserved fields must still have their documented
types even though they do not grant execution semantics.

The versioned JSON Schema lives at:

```text
schemas/workflow.schema.json
```

The schema id is:

```text
https://skill2workflow.dev/schemas/workflow-0.1.0.json
```

The schema documents the stable top-level shape:

- `schema_version`
- `workflow`
- `entry`
- `nodes`
- `edges`
- `input_schema` (optional)
- `state_schema`
- `guards`
- `checkpoints`
- `policies`

It also documents the initial node and edge shapes. Connector retry policy
supports `max_attempts` plus an optional fixed `backoff_ms` from `0` to
`60000`. The `policies` object also supports a bounded
`workflow_timeout_ms` wall-clock deadline from `0` to `2592000000`
milliseconds; zero disables it and human-gate waiting consumes the budget.
Nodes may also declare `timeout_ms` from `0` to `86400000` milliseconds for a
bounded active-execution window; zero or omission disables it, and
human-gate waiting pauses it. Expiry records fixed `node_timeout` evidence at
a safe point and does not follow a successor.
The current schema intentionally allows additional properties so the compiler,
executor, visual editor, and connector runtime can add metadata without
breaking old readers.

## Declarative Trigger Input Contracts

Published workflows may declare an optional `input_schema` to make their
business-facing trigger payload explicit:

```json
{
  "input_schema": {
    "type": "object",
    "properties": {
      "customer_id": {"type": "string", "minLength": 1},
      "priority": {"type": "string", "enum": ["high", "normal"]}
    },
    "required": ["customer_id"],
    "additionalProperties": false
  }
}
```

This is a deliberately narrow JSON-Schema-like subset, not a claim of full
JSON Schema support. The root must be an object. Nested schemas support
`object`, `array`, `string`, `integer`, `number`, `boolean`, and `null`, with
`properties`, `required`, `additionalProperties`, `items`, `minLength`,
`maxLength`, `minimum`, `maximum`, and `enum` where applicable. Unsupported
keywords are rejected at workflow validation/publication time. The schema is
bounded to 64 KiB, eight nesting levels, 128 object properties, and 128 enum
items.

Within the existing JSON parsing and byte limits, integer literals stay exact
in both `integer` and `number` fields and in `minimum`/`maximum` bounds. The
validator does not convert integers to floating point to test finiteness or
compare bounds. `number` also accepts finite floating-point values; `integer`
does not accept those values even when written as `1.0`, and neither type
accepts `true` or `false`. Decimal and exponent literals keep the existing
JSON decoder behavior. This does not change the editor's precision limits.

Trigger input is checked after the shared canonical 1 MiB envelope limit but
before a SQLite idempotency claim, run-state creation, audit emission, or any
external connector call. A rejected request returns a fixed validation error
with a JSON path and never echoes the rejected value. Workflows without
`input_schema` retain the historical open-object input behavior.

## Connector Binding

Connector-capable nodes declare a `connector` object directly on the node:

```json
{
  "id": "call_api",
  "type": "tool_call",
  "title": "Call API",
  "connector": {
    "id": "http",
    "kind": "http",
    "request": {
      "method": "POST",
      "url": "http://127.0.0.1:8080/example",
      "body": {"example": true},
      "input_mapping": [
        {
          "from": "/input/customer_id",
          "to": "/body/customer_id",
          "required": true
        }
      ]
    },
    "credentials": [
      {
        "target": "header",
        "name": "Authorization",
        "handle": "demo_api_token",
        "prefix": "Bearer "
      }
    ]
  }
}
```

Built-in bindings:

- `manual`: default binding for compiled `human_gate` nodes. Human gates still pause and resume through run state.
- `http`: default binding for compiled `tool_call` nodes. When `connector.request` is present, the local executor performs the HTTP request and records connector events.

HTTP connector credentials may reference local handles under `connector.credentials`. Only handles belong in Workflow DSL; resolved secret values are supplied at runtime through the local credential provider and are not written to run state or audit events by the built-in runtime.

The built-in HTTP connector may declare `connector.request.allowed_origins` as
an exact list such as [`https://api.example.com/`]. When present, the
request's normalized scheme/host/port origin must match one entry before
credentials are resolved or network access begins. Entries do not support
wildcards, paths beyond an optional `/`, query strings, fragments, or userinfo;
omitting the field preserves the legacy unrestricted destination behavior.

HTTP connector request metadata may declare bounded `input_mapping` and a
`response_mode` of `full` (default) or `metadata`. The built-in runtime reads
`/input/...` paths from durable run context and writes either `/body/...` fields
into a runtime copy of `connector.request.body` or scalar values into
`/query/<name>` URL parameters. In metadata mode, raw response headers and body
are discarded after bounded reading; only status, header count, byte count, and
a discard marker remain in the node result. These controls do not mutate the
published Workflow DSL artifact. Mapping audit metadata exposes status and
input keys only, not mapped values.

Validation requires `tool_call` nodes to declare `connector.id`. Missing bindings produce `connector_binding_missing`.

Published runs promote connector runtime events into control-plane audit events, including `connector_started`, `connector_completed`, `connector_failed`, and explicit `node_fallback` routes.

## Failure Transitions

All non-decision executable nodes declare `on_success`; nodes that can fail normally declare
`on_failure`. A `tool_call` may additionally declare `on_fallback`:

```json
{
  "id": "call_primary",
  "type": "tool_call",
  "on_success": "end",
  "on_failure": "failure",
  "on_fallback": "manual_recovery"
}
```

`on_fallback` is an explicit, edge-backed alternative path used only after the
connector has exhausted its declared retries. The failed node result and its
`node_failed` evidence remain durable; the executor records a `node_fallback`
event and continues at the declared target. It does not invoke another
provider automatically or erase the failed attempt. Only `tool_call` nodes may
declare this field; malformed or missing targets fail validation.

## Validation

The CLI keeps the existing human-readable mode:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli validate workflow.json
```

For tools and UI integrations, use JSON output:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli validate workflow.json --format json
```

JSON output shape:

```json
{
  "valid": false,
  "schema_version": "0.1.0",
  "errors": [
    {
      "code": "edge_target_missing",
      "message": "edge_1.to references missing node missing",
      "path": ["edges", 0, "to"],
      "severity": "error"
    }
  ]
}
```

The Python API exposes both modes:

- `validate_workflow(workflow)` returns a list of human-readable messages.
- `validate_workflow_structured(workflow)` returns machine-readable error objects.

For a decoded JSON document whose root is not an object,
`validate --format json` exits with status `1` and emits the same report
envelope, with `valid: false`, `schema_version: null`, and one
`workflow_not_object` error at path
`[]`. Its message is `workflow document must be a JSON object`; the rejected
root value is not included. Text mode retains that message on stderr and no
stdout. Neither mode rewrites the input or creates runtime state. File-read,
UTF-8, JSON syntax, depth and size failures retain their existing stderr
refusals; this is not a structured-report contract for undecodable input.

### Unique object keys in source JSON

Shared CLI JSON source files and incoming Bundle/authoring-set JSON members
must have unique field names within each object, including nested objects.
Duplicate fields are refused even when their values are equal or their names
use different JSON escape spellings that decode to the same string. A repeated
name in separate objects is valid. Distinct literal Unicode strings remain
distinct; this check does not normalize identifiers or change decoded types
and field order.

The CLI uses `JSON document contains duplicate object keys` on stderr with exit
status `1`, without field names or values. It does not produce a validation
report for ambiguous input. Raw Workflow run/publication refuses before new
state creation; ambiguous graph write-back preserves existing destination bytes.
Bundle verification keeps `invalid_json`; authoring verification keeps
`artifact_json_invalid`. Recomputed checksums do not bypass this admission rule.
Verification/publication does not alter the rejected source or initialize a
new publication destination.

Previously last-wins source files must be corrected explicitly after reviewing
the intended value. Recreate a Bundle from reviewed unambiguous DSL, or use the
existing explicit source-based authoring repair with its sibling backup.
Historical runtime-state/artifact readers and already-decoded Python dictionaries
are not changed: a dictionary cannot recover a duplicate discarded by a caller's
decoder. No DSL/schema version, canonical encoding or runtime rule is added.

The browser editor applies the same unique-name rule before accepting raw
Workflow/LiteGraph imports, example/compile replies and edited HTTP JSON.
It retains the current draft and unfinished fields with fixed correction
guidance; it never repairs ambiguity by choosing one value. This is an editor
admission rule, not a new DSL field or an additional execution authority.

### Finite UTF-8 JSON admission

Newly validated workflows must be JSON-serializable with finite numbers and
UTF-8-encodable strings and object keys, including extension properties.
`NaN`, positive/negative infinity, unsupported Python objects, cycles and
unpaired surrogates are refused without echoing submitted values. The Python
validator uses the existing `workflow_invalid` code at path `[]`, with message
`workflow document must be finite UTF-8 JSON`; already-specific schema-version
or input-schema errors retain their existing codes and paths.

The shared CLI reader applies this check after decoding, before validation
reports or runtime/publication initialization. Invalid values use a fixed
`JSON document must be JSON serializable` or
`JSON document must be valid UTF-8` stderr refusal and exit status `1`, not a
structured validation report. This includes numeric literals such as `1e400`
that the current decoder turns into infinity. Ordinary finite numbers, numeric-
looking strings and valid Unicode retain their decoded values; this does not
promise exact preservation of every numeric source spelling.

Published-artifact encoding and trigger-input copying also require finite
UTF-8 JSON. Valid artifact bytes, canonical trigger fingerprints and existing
byte limits are unchanged. No DSL fields/version, automatic replacement values,
historical-data migration or general direct-executor input validation is added.

### CLI JSON source files

Workflow, LiteGraph, run-overlay, trigger-input and policy arguments handled by
the shared CLI JSON reader must be regular files. Symlinks to regular files
remain accepted. Directories, devices and pipes receive the fixed
`JSON document must be a regular file` refusal. Non-regular streaming sources,
including typical process substitution, are not supported; the check is on
file kind, not the pathname prefix. Save JSON to an ordinary file before
passing it to these commands.

The reader checks the opened descriptor, retains the existing 8 MiB byte limit
(including the exact-limit case), and uses nonblocking open where available
to avoid waiting on a FIFO substituted after the path check. It compares
device/inode, size and modification time before/after reading, and rechecks
the path target. Observed replacement, link retargeting, disappearance or
in-place changes receive `JSON document changed while being read`; over-limit
growth keeps the existing size refusal. Descriptors close on success and
failure before JSON decoding. Finite UTF-8 decoded values and numeric types
remain unchanged; file refusals use stderr and exit status `1`, not a validation
JSON envelope. The decoded-value check is described above.

This is a bounded read and observed-change guard, not a file lock, filesystem
transaction, hostile-writer-proof snapshot or general filesystem I/O deadline.
Other readers keep their own policies, including stricter published-artifact
and credential-file boundaries. No Workflow DSL field or execution rule changes.

## Error Object

Each structured validation error has:

- `code`: stable machine-readable error code
- `message`: human-readable explanation
- `path`: JSON path as a list of object keys and array indexes
- `severity`: currently always `error`

Consumers should branch on `code` and `path`, not on the message text.

### Workflow metadata admission

The existing metadata schema requires non-empty string `workflow.id`,
`workflow.name` and `workflow.version`, plus `workflow.status` equal to `draft`,
`published` or `deprecated`. An optional `workflow.description` must be a string
when present; it may be empty. Additional metadata properties remain open.

Malformed or missing declared fields produce `workflow_field_invalid` with
the exact path, such as `["workflow", "id"]`, and a fixed message that never
includes the rejected value. Required-field findings are collected in id/name/
version/status order, followed by description, before graph diagnostics.
The whole-object error at `["workflow"]` uses `workflow_metadata_invalid`. With
`validate --legacy-diagnostics`, overlapping per-field errors also use that legacy code. CLI validation,
explanation, preflight, publication and validated CLI execution share this
boundary. CLI run rejects these errors before initializing JSON/SQLite run
state; an already-constructed control plane may have initialized its workspace,
but rejected publication creates no artifact, workflow record, run or audit.

No identifier is trimmed, converted to a string, assigned a default or given a
new version grammar. Literal Unicode strings and extension properties remain
unchanged. Successful publication still copies the source and sets the copied
status to `published`. This is not full JSON Schema validation, provider
readiness, authorization, a change to publication path restrictions, or a new
validation boundary inside direct `LocalExecutor.run` calls.

### Local publication admission

The local `publish`, `authoring-publish` and `bundle-publish` commands load or
verify their source first, then validate its DSL before constructing the local
control plane. A source read, decode, verification or DSL-validation refusal
does not create a state directory or initialize an existing one. Input files
and verified packages remain unchanged. Missing raw workflow files use the
ordinary file-read diagnostic, not the unrelated `run not found` message;
refusals retain exit status `1` and no stdout.

The control plane still validates again and enforces immutable/idempotent
publication. This is source admission, not a transaction or rollback guarantee
for later state initialization, artifact encoding, identity/path, registry or
storage failures. Direct `LocalControlPlane` construction retains its existing
initialization behavior. Source-reader limits, DSL rules, successful reports,
remote publication and workflow execution are unchanged.

### Graph field admission

Before indexing nodes or checking topology, the validator checks the string
shape of graph identities, references and dispatch metadata. Invalid shapes
produce fixed messages and precise paths without echoing rejected values:

| Field | Default example code | Code in legacy diagnostics for a wrong type |
| --- | --- | --- |
| `entry` | `entry_missing` | `entry_missing` |
| Node `id`, `type` | `node_id_invalid`, `node_type_invalid` | Same codes |
| Node transitions | `workflow_field_invalid` | `node_transition_target_invalid` |
| Connector ID (nonempty object) | `connector_binding_invalid` | `connector_id_invalid` |
| Edge `id`, `from`, `to` | `workflow_field_invalid` | `edge_id_invalid`, `edge_source_invalid`, `edge_target_invalid` |

Graph identifiers retain their literal strings, including Unicode and spaces.
A declared transition requires a nonempty string. Omit optional transitions
when they have no target. Nodes require a supported type. Both diagnostic
profiles apply the same validation rules.

Shape findings are collected in a fixed order: entry, nodes in array order
(id, type, transitions, connector id), then edges in array order (id, from, to).
If any are present, topology checks wait until those fields are corrected; schema-version,
workflow-metadata and input-contract errors already collected remain in the
report. A correctly shaped but unknown target still receives the existing
missing-target/edge diagnostics. This is not full JSON Schema validation.
CLI JSON/text, local editor validation, preflight and publication reuse this
validator. No input is rewritten or automatically published by validation.

## Golden Fixtures

Example workflows under `examples/workflows/` are compatibility fixtures. The current primary fixture is:

```text
examples/workflows/approval-flow.workflow.json
```

Contract tests verify that fixture stays valid under the structured validator.

## Compatibility Policy

The detailed policy lives in `docs/workflow-dsl-compatibility.md`.

For `0.1.x`:

- `schema_version` remains `0.1.0` until a breaking DSL shape change is required.
- Existing top-level fields must remain readable.
- Existing node ids, edge endpoints, transition fields, and workflow lifecycle fields keep their semantics.
- New metadata may be added through additional properties.
- For new node types, update the versioned DSL model and validator tests, then regenerate the schemas with `python scripts/export_contracts.py`.
- Breaking changes require a new schema file and a migration path.

## Contributor Rules

- Keep Workflow DSL as the execution truth source.
- Add validator tests before changing DSL semantics.
- Add or update schema definitions when adding node or edge fields that contributors need to rely on.
- Preserve `validate_workflow()` compatibility unless there is a deliberate major-version change.
- Prefer structured errors for UI, editor, and control-plane integrations.
