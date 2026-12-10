# Connector Runtime

## Configured model and MCP adapters

A model or MCP connection belongs to the operator's workspace. Set `runtime.adapters_file` to an absolute, owner-only JSON file. Use a profile ID in the DSL's agent connector binding. Each model profile references a credential handle in the service's private credential directory. Include its origin in `runtime.http_allowed_origins` when the workspace restricts outbound origins.

```json
{
  "review": {
    "provider": "openai",
    "model": "OPERATOR_SELECTED_MODEL",
    "endpoint": "https://api.openai.com/v1/chat/completions",
    "credential_handle": "review_key",
    "max_input_tokens": 65536,
    "max_output_tokens": 1024
  },
  "orders": {
    "provider": "mcp_http",
    "endpoint": "https://orders.example/mcp",
    "tools": {"lookup": "read", "reserve": "side_effect"}
  }
}
```

Supported model protocols are `openai`, `openai_compatible` and `anthropic`. Provide a full chat-completions or Anthropic Messages endpoint. The adapter requests structured JSON and validates the result against the node's `output_schema`. It passes workflow input and the outputs named in `requires`. For monetary limits, supply `input_rate` and `output_rate` in micro-USD per million tokens, and `max_cost_microusd` per call. Preflight uses a conservative UTF-8 byte estimate. The accepted completion records the provider's usage.

For MCP over HTTP, the adapter initializes a session before calling an allowlisted tool. A `mcp_stdio` profile uses a `command` array with an absolute executable. Put `tool`, optional constant `arguments`, and optional `argument_paths` in the node's `connector`. Paths read declared inputs or outputs. A tool classified as `side_effect` also needs an `approval_gate` naming an actual positive approval in the run.

A deterministic Skill can use the `orders` profile above directly. A `tool` declaration compiles to a Workflow DSL 0.3 Agent binding with `protocol: "mcp"`. This example reads an order, waits for approval and reserves the quantity returned by the lookup.

```markdown
## Steps
1. Look up order <!-- skill2workflow: agent {"connector":"orders","instruction":"Read the requested order","tool":"lookup","argument_paths":{"order_id":"/input/order_id"},"requires":[],"output_schema":{"type":"object","properties":{"quantity":{"type":"integer"}},"required":["quantity"]}} -->
2. Approve reservation <!-- skill2workflow: human_gate -->
3. Reserve order <!-- skill2workflow: agent {"connector":"orders","instruction":"Reserve reviewed quantity","tool":"reserve","arguments":{"source":"review"},"argument_paths":{"order_id":"/input/order_id","quantity":"/nodes/1/output/quantity"},"approval_gate":"Approve reservation","requires":[1],"output_schema":{"type":"object","properties":{"reserved":{"type":"boolean"}},"required":["reserved"]}} -->
```

`requires` names every upstream output the call may read. In `argument_paths` and `approval_gate`, a one-based step number, unique step title or generated node ID resolves during compilation. Escape `/` and `~` in JSON Pointer segments as `~1` and `~0`. Each tool parameter has one source, either a constant in `arguments` or a pointer in `argument_paths`. Supply credentials, endpoints, stdio commands and tool classifications through the workspace profile. The compiler uses only the checked-in Skill text. The executor consults that profile and the recorded approval before opening the tool session.

To review a model-assisted draft locally, supply the same profiles and a protected development credential file. The `compile` result contains source-line evidence, confidence and a candidate checksum. Inspect the proposed DSL and use that exact checksum to extract the workflow for publication.

```bash
skill2workflow compile SKILL.md --assist-llm review --connector-config profiles.json \
  --credential-file credentials.json -o draft.json
skill2workflow accept-draft draft.json --expected-candidate-checksum "$REVIEWED_CHECKSUM" -o workflow.json
skill2workflow validate workflow.json --format json
```

## Agent Connector Protocol

DSL 0.2 supports explicit Agent work through workspace profiles and the external
connector registry. For a custom external connector, register a reviewed
adapter with `kind: "agent"` and
`execution_contract.protocol: "skill2workflow-agent-0.1.0"`, using the existing
external execution contract. The deterministic test adapter demonstrates this external execution contract.
[Example adapter](../examples/connectors/deterministic_agent_connector.py)

An Agent is a `tool_call` with an `agent_instruction` action, a mandatory
`output_schema` using the existing bounded object-root input-schema subset,
and `requires` node IDs. Requires must exist and dominate the Agent on every
incoming path; runtime also requires successful persisted outputs. The
adapter's first argument is `{instruction, context: {input, nodes}}`. Only
declared dependencies appear under `nodes.<id>.output`; unrelated run state,
outputs and execution metadata are omitted. The optional context keyword
contains the same filtered context. Input is the trigger input object.

The adapter returns the ordinary external `{status, output}` envelope. The
runtime first normalizes finite JSON within the existing 1 MiB bound, then
validates a completed output against the node's schema. A failed schema or
missing dependency fails the node through ordinary retry/failure/fallback
handling; missing dependencies do not call the adapter. Completed, validated
Agent output is deliberately retained as structured business data. Audit and
remote run detail contain operational metadata rather than those values.
Adapters must never return credential values as business output. Generic
external connectors retain their existing metadata-only durable projection.

Save a Skill such as:

```markdown
---
name: agent-routing
---
## Steps
1. Classify request <!-- skill2workflow: agent {"connector":"deterministic_agent","instruction":"Classify request","requires":[],"output_schema":{"type":"object","properties":{"risk":{"type":"string","enum":["high","low"]},"reason":{"type":"object"}},"required":["risk","reason"],"additionalProperties":false}} -->
2. Route <!-- skill2workflow: decision {"branches":[{"when":{"path":"/nodes/1/output/risk","equals":"high"},"to":3}],"default":"end"} -->
3. Manual approval <!-- skill2workflow: human_gate -->
```

`requires` in a Skill may use one-based step numbers, unique exact titles or
generated node IDs. A connector ID is only a reference; it cannot load code.
For local CLI evaluation, explicitly pass the fixture to `run`, `resume` or
`bundle-run` through `--connector-fixture`. Use a Bundle's `--input` to provide
`{"risk":"high"}` for the manual path or `{"risk":"low"}` for the default.
The long-running service does not gain dynamic loading or discovery. A
successful upstream Agent result is reused on restart/resume, not regenerated.
See the [reviewed design](superpowers/specs/2026-11-16-agent-connector-design.md).

`skill2workflow` currently ships a minimal local connector runtime. It is designed to make connector-bound workflow nodes testable and auditable without adding external services, SDK dependencies, secret storage, or a connector marketplace. Built-in HTTP payloads are bounded to protect the self-hosted process from untrusted response sizes and oversized serialized request bodies.
Loop 33 adds one explicitly loaded local external connector fixture to prove the extension boundary. Loop 36 adds the first product-shaped connector package fixture, a Lark/Feishu task `create_task` dry-run connector. Loop 37 proves that connector inside a sales renewal risk pilot workflow. Loop 38 readiness review approved only a scoped live `create_task` follow-up, documented in `docs/lark-live-connector-readiness.md`. Loop 39 implements that one opt-in live action while preserving explicit loading and the dry-run default. Loop 261 adds an optional self-hosted Feishu China tenant-token descriptor that derives the existing public credential handle at execution time without caching or persisting a token. The project still does not add automatic discovery, generic OAuth, a general token-refresh system, or marketplace behavior.

Workflow DSL remains the execution truth source. Connector bindings live on workflow nodes, and the local executor records connector lifecycle events in run state and control-plane audit logs.

## Built-In Connectors

The explicit `http_assert` connector checks JSON response fields and follows
failure transitions when they do not match. See
[executable HTTP JSON assertions](http-json-assertions.md) for its GET-only
contract, bounded comparisons, and response-discarding behavior.

### Manual

The `manual` connector is the default connector for `human_gate` nodes.

Manual gates are not executed as outbound calls. They pause the run until a user resumes the gate with approval or rejection. The executor records `human_gate_waiting` and `human_gate_resumed` events, and published runs promote those events into the control-plane audit trail.

### HTTP

The `http` connector is the default connector for `tool_call` nodes.
Authors can also declare an explicit request directly on a Skill step; see
[Skill HTTP actions](skill-http-actions.md). New declarations default to
metadata-only response retention; existing DSL defaults remain unchanged.

When a `tool_call` node includes `connector.request`, the local executor sends a minimal HTTP request using the Python standard library:

```json
{
  "connector": {
    "id": "http",
    "kind": "http",
    "request": {
      "method": "POST",
      "url": "http://127.0.0.1:8080/example",
      "headers": {
        "Content-Type": "application/json"
      },
      "body": {
        "source": "skill2workflow"
      },
      "timeout_ms": 3000
    }
  }
}
```

Supported request metadata:

| Field | Behavior |
| --- | --- |
| `method` | Optional HTTP method. Defaults to `GET` and is uppercased before execution. |
| `url` | Required `http://` or `https://` URL. Other schemes fail before a network call. |
| `allowed_origins` | Optional exact-origin egress allowlist. Entries are `http://` or `https://` origins without userinfo, query, or fragment; omission preserves legacy unrestricted destination behavior. |
| `headers` | Optional object. Keys and values are stringified. |
| `body` | Optional JSON-serializable value. When present, it is encoded as UTF-8 JSON and must be at most 1 MiB. |
| `response_mode` | Optional response retention mode: `full` (default) keeps the legacy headers/body projection; `metadata` discards raw response headers and body after bounded reading. |
| `input_mapping` | Optional bounded mapping from durable trigger input into request body fields or query parameters. |
| `timeout_ms` | Optional positive millisecond timeout. Missing or invalid values default to 5000 ms. |

The built-in connector never follows HTTP redirects. Any `3xx` response is
rejected before a second request with the fixed error
`http connector redirects are disabled`. This prevents credential headers from
being replayed to a redirect target. Normal non-redirect `2xx`, `4xx`, and
`5xx` responses keep their existing result contract. Workflows that need a
provider-specific redirect policy must use an explicitly reviewed connector
boundary rather than enabling automatic follow-up requests here.

The connector also ignores ambient `http_proxy`, `https_proxy`, and
`ALL_PROXY` environment settings. Requests go directly to the configured URL;
there is no implicit proxy route that can receive resolved credentials. A
workflow that requires a proxy must use a separately reviewed connector with an
explicit, documented proxy boundary.

The self-hosted service can add a second, service-wide upper bound through
repeated `service-init --http-allowed-origin` options, which write
`runtime.http_allowed_origins` in `service.json`. It accepts up to 32 exact
origins and is shared by direct service triggers and recurring-schedule
dispatches. When configured, a request must match both the service list and
the workflow list; the service check runs before credential resolution or
network access. This setting is omitted by default for compatibility and is
not applied to explicitly loaded external connectors, whose provider-specific
egress must be reviewed separately.

An origin consists of scheme, host, and port. Its 512-byte limit does not
apply to the path, query, or fragment of a request URL. The complete URL
still has the separate 16 KiB UTF-8 limit before and after input mapping,
whether or not an allowlist is configured.

The [opt-in request preflight](workflow-preflight.md#http-request-check)
uses the same checks for built-in HTTP connectors: local review applies the
workflow list, and authenticated service review also applies the running
service's list. Denials identify the scope without returning addresses or
allowlist entries. The runtime enforces the lists again at dispatch.

This is exact-origin governance, not a wildcard matcher, DNS-rebinding
defense, IP-range policy, network firewall, or multi-tenant isolation. Operators
should combine it with the documented external TLS and host-network boundary.

### HTTP Request Metadata Boundary

Request metadata is bounded independently of the 1 MiB body boundary:

- URL: at most `16,384` UTF-8 bytes, with a valid `http`/`https` host and
  numeric port when present; embedded userinfo, NUL, and CR/LF are rejected.
- Method: an ASCII HTTP token of at most `32` bytes.
- Headers: at most `64` entries and `65,536` UTF-8 bytes in combined names and
  values; empty names and NUL/CR/LF characters are rejected.

The final HTTP request target (path and query) must contain only printable
non-space ASCII. Percent-encode spaces, control characters and non-ASCII path
or query text. Query input mappings use URL encoding and also normalize any
existing query before this check; URL fragments are not sent. An invalid final
target fails with `http connector request metadata is invalid` before credential
resolution or network access.
Raw tab characters before a fragment are also refused before query mapping:
Python's URL parser would otherwise silently strip them and could change the
destination or query. A percent-encoded tab such as `%09` remains data. This
can change execution of older DSL that relied on the silent normalization;
DSL validation and the stored artifact format are unchanged.

Malformed or oversized metadata raises a fixed `ConnectorExecutionError`
before network access. Static URL, method, and header failures are rejected
before credential handles are resolved, and request-construction exceptions
are normalized instead of escaping as raw `urllib`/`http.client` exceptions.
The decoded authority is checked without DNS: a host with spaces or control
characters, an unencodable hostname, or an out-of-range port is refused.
Use the ASCII IDNA spelling for an internationalized domain when the original
spelling cannot be sent as the default `Host` header.

The standard-library HTTP transport encodes effective header values as
Latin-1. Values it cannot encode fail before opening a connection. For static
values, this check runs before credential lookup; a header replaced by a
credential or by the transport is checked only if it will actually be sent.
Header case, replacement order, and the existing UTF-8 metadata size limit
are unchanged. For Unicode application content, use a UTF-8 JSON body rather
than placing it in a header, unless the receiving API specifies a header
encoding.

For built-in HTTP requests, every credential descriptor's object, target,
nonempty name and handle, and header-name syntax are checked before any handle
is resolved. A malformed later descriptor cannot trigger an earlier token
exchange. Handle availability and resolved values still require the provider;
a later provider failure may occur after earlier handles were resolved. Header
values and total size are checked again after resolution.

### HTTP Payload Boundary

The built-in HTTP connector applies one fixed `1,048,576`-byte (`1 MiB`) bound
to both directions. A request body that cannot be serialized or exceeds the
bound fails before credential resolution and before the network opener is
called. This includes values mapped into the body. A successful or error response is read at most one
byte beyond the bound so an oversized body is rejected before it is returned
or persisted in run state. Response bodies must be valid UTF-8; invalid bytes
produce the fixed connector error `http connector response body must be valid
UTF-8`. Oversized bodies produce the fixed request/response errors and never
return a partial payload. This is a memory and state-size boundary, not a
content-redaction or provider-side cancellation guarantee.

The [opt-in request preflight](workflow-preflight.md#http-request-check) uses
the same byte representation for static bodies. The limit is measured on
the outbound body, not on the compact publication envelope.

For ordinary JSON-tree request bodies and inputs, body mapping sizes the final
JSON before copying mapped values. Repeated large values that would exceed the
limit are rejected early; overwritten values are not copied into an
intermediate body. Exact-limit bodies remain accepted. Direct Python callers
can supply shared containers, cycles, subclasses or non-JSON objects; these
retain the earlier deepcopy behavior to preserve alias semantics and do not
receive this early expansion bound. This does not impose a hard process-memory
ceiling on JSON encoding or connector execution.

Set `response_mode` to `metadata` when a workflow only needs completion status
and must not retain provider response values in run state:

```json
{
  "connector": {
    "id": "http",
    "kind": "http",
    "request": {
      "url": "http://127.0.0.1:8080/example",
      "response_mode": "metadata"
    }
  }
}
```

Metadata mode still reads the response through the fixed 1 MiB UTF-8 boundary,
then returns only `status_code`, `header_count`, `body_bytes`, and
`body_discarded: true`. It applies to successful and HTTP error responses and
does not alter the request or retry contract. The default `full` mode remains
backward compatible.

External connector packages own their provider-specific I/O limits, but their
normalized result still crosses the runtime's fixed 1 MiB persistence
boundary. Non-JSON or oversized external results fail before they are attached
to durable run state. An ordinary exception raised by a fixture is normalized
to `external connector execution failed`; connector-authored
`ConnectorExecutionError` messages and direct returned errors remain available
to immediate runtime callers, but the executor stores failed external results
and retry/audit error fields only as `external connector failed`. See
[`external-connector-result-boundary.md`](external-connector-result-boundary.md).

If `body` is present and no case-insensitive `Content-Type` header is supplied, the connector adds `Content-Type: application/json`.

### HTTP Input Mapping

The built-in HTTP connector can copy non-secret values from durable run context into request body fields or query parameters at execution time:

```json
{
  "connector": {
    "id": "http",
    "kind": "http",
    "request": {
      "method": "POST",
      "url": "http://127.0.0.1:8080/example",
      "body": {
        "source": "skill2workflow"
      },
      "input_mapping": [
        {
          "from": "/input/customer_id",
          "to": "/body/customer_id",
          "required": true
        },
        {
          "from": "/input/page",
          "to": "/query/page",
          "required": false
        }
      ]
    }
  }
}
```

Supported mapping fields:

| Field | Behavior |
| --- | --- |
| `from` | Required JSON pointer under `/input/...`, resolved against `run_state.context.input`. |
| `to` | Required target under `/body/...` or `/query/<name>`. Body targets are applied to a runtime copy of `connector.request.body`; query targets replace an existing parameter with the same name and are percent-encoded. |
| `required` | Optional boolean. Defaults to `true`; when `false`, missing input leaves the static request unchanged. |

Input mapping never mutates the published Workflow DSL artifact. It applies only to the outbound request copy immediately before HTTP execution. Mapped values are not written to audit events; connector audit metadata may include compact mapping status and input keys only.

When a source pointer traverses an array, decimal digit indices are resolved
within its length without converting an arbitrarily large index to an integer.
Existing leading-zero and Unicode decimal-digit indices remain supported.
Out-of-range indices and non-decimal digit-like tokens are treated as missing;
the `required` setting determines whether that blocks the request. Preflight
uses the same array-index rules.

Query mapping values and target names must be UTF-8 encodable. If encoding
fails, the connector returns a fixed error before credential resolution or
network access. Preflight checks mapping presence, not query encoding.
The runtime encodes the final query incrementally and stops when the existing
16,384-byte URL limit would be exceeded, instead of constructing an unbounded
URL from repeated mappings. It uses the final overwritten parameter values and
the existing encoding and byte limit. This is not a process-memory ceiling.

Current input mapping limits:

- only HTTP connector request body fields and flat query parameter targets are supported
- query targets accept only scalar string, number, or boolean input values
- no header, URL interpolation, path, credential, environment, or file mapping
- no arbitrary string templates, expression language, or script evaluation
- trigger input must remain non-secret business metadata

## Connector Extension Contract

Loop 31 defines the manifest and execution boundary future connector packages must follow. It does not add a dynamic plugin loader or product-specific connector package. The built-in `manual` and `http` connectors are the reference implementations for this contract.

Connector manifests use this minimum shape:

```json
{
  "manifest_version": "skill2workflow-connector-0.1.0",
  "id": "http",
  "name": "HTTP Connector",
  "kind": "http",
  "status": "active",
  "node_types": ["tool_call"],
  "description": "Built-in connector for minimal HTTP requests from tool-call nodes.",
  "config_schema": {
    "type": "object",
    "properties": {
      "request": {"type": "object"}
    }
  },
  "execution_contract": {
    "contract_version": "skill2workflow-connector-execution-0.1.0",
    "mode": "built_in",
    "entrypoint": "skill2workflow.connectors:execute_connector",
    "receives": ["node.connector", "run_context", "credential_provider"],
    "returns": ["status", "connector", "output", "error", "input_mapping"]
  },
  "credential_contract": {
    "supports_handles": true,
    "targets": ["header"],
    "resolved_value_policy": "never_in_workflow_run_state_or_audit"
  },
  "audit_contract": {
    "value_policy": "compact_no_payload_values",
    "events": ["connector_started", "connector_completed", "connector_failed"],
    "durable_metadata": {
      "string_enums": {"provider_status": ["completed", "unavailable"]},
      "booleans": ["request_id_present"],
      "lists": ["safe_keys"]
    }
  }
}
```

Manifest fields:

| Field | Behavior |
| --- | --- |
| `manifest_version` | Required. Current value is `skill2workflow-connector-0.1.0`. |
| `id` | Required stable connector id used by Workflow DSL `connector.id`. |
| `kind` | Required connector kind. Built-ins use `manual` and `http`. |
| `status` | Required registry status such as `active`. |
| `node_types` | Required non-empty list of supported Workflow DSL node types. |
| `config_schema` | Required object describing connector configuration metadata. It is descriptive in this local runtime; Workflow DSL validation remains authoritative. |
| `execution_contract` | Required object describing how the runtime calls the connector and what normalized result shape it returns. |
| `credential_contract` | Required object describing handle support and resolved-value policy. |
| `audit_contract` | Required object describing compact audit event behavior. Optional `durable_metadata` declares a bounded value-free extension vocabulary. |

Execution handoff:

- The Workflow DSL node remains the execution source of truth.
- Connector code receives the node connector binding, optional durable run context, and an optional credential provider.
- Connector code must return a normalized result with `status`, `connector`, `output`, and optional `error` fields.
- Connector code must not mutate the published Workflow DSL artifact.
- Connector code must not write resolved credentials, raw authorization headers, raw webhook bodies, or mapped business payload values into audit events.

### Manifest-declared durable metadata

`audit_contract.durable_metadata` is optional and additive. It is a declaration,
not a request to persist arbitrary values:

| Section | Retained value | Bound |
| --- | --- | --- |
| `string_enums` | one of the declared finite strings | at most 32 fields and 32 values per field; each name/value is a 128-byte identifier |
| `booleans` | `true` or `false` | at most 32 field names |
| `lists` | sorted, deduplicated bounded identifier names | at most 32 field names; at most 32 retained names per result |

Field names must be unique across all three sections and use only letters,
numbers, `_`, `.`, `:`, or `-`. Unknown fields, invalid enum values, nested
objects, and arbitrary business strings are still dropped. `input_mapping` and
`credentials` retain their existing fixed summaries. Manifest validation occurs
before external fixture registration, while direct connector results keep their
existing immediate diagnostics.

Use `execution_contract.mode: "external"` for an operator-supplied fixture. The loader pins the reviewed local source bytes and initializes each manifest inspection, preflight or execution in a fresh POSIX subprocess. Initialization and execution share a 15-second deadline per invocation. On exit or timeout the supervisor kills the process group and cleans up its temporary working directory. It limits CPU time, open files, file size and core dumps. Linux also enforces an address-space limit.

The child receives a fixed system path and a private temporary home. The documented Feishu live-mode switch can be passed when explicitly enabled. On an execution call the parent resolves a credential only when the child requests a handle and target declared by both the binding and the connector manifest. Preflight has no credential callback. Process isolation preserves the operating-system permissions of the service account. Operators should run reviewed plugins under the filesystem and network permissions intended for that account.

For local evaluation, the same explicit fixture boundary is available from the
installed CLI. The flag loads reviewed Python code only for the current process;
it never changes the default connector registry or persists plugin code into
Workflow DSL or service state:

```bash
skill2workflow run /tmp/workflow.json \
  --connector-fixture examples/connectors/local_echo_connector.py \
  --state-dir /tmp/skill2workflow-state

skill2workflow resume <run_id> \
  --connector-fixture examples/connectors/local_echo_connector.py \
  --state-dir /tmp/skill2workflow-state

skill2workflow bundle-run /tmp/workflow.s2w \
  --connector-fixture examples/connectors/local_echo_connector.py \
  --allow-side-effects \
  --state-dir /tmp/skill2workflow-bundle-state

skill2workflow connectors \
  --connector-fixture examples/connectors/local_echo_connector.py
```

This is intentionally a local, operator-supplied code-loading path. It is not
available through the long-running service, remote trigger API, automatic
discovery, or package installation. The loader accepts only a regular,
non-symbolic-link file, reads at most 2 MiB of UTF-8 source through a
no-follow descriptor bound to the file's device and inode, and detects a file
replacement or growth before compiling it in memory. This bounds the loader's
file handoff; it is not a Python sandbox. Only load connector files that have
been reviewed as executable code. The existing credential, input, result-size,
and audit-redaction boundaries still apply. See
[`external-connector-loading-boundary.md`](external-connector-loading-boundary.md)
for the exact contract.

The `connectors` inspection command prints the built-in manifests plus the
explicit fixture manifest in a short-lived process without calling its execution entry point.
Without `--connector-fixture`, it preserves the existing built-in or persisted
control-plane listing behavior.

Explicit local fixture loading:

```python
from pathlib import Path

from skill2workflow.connectors import ConnectorRuntime
from skill2workflow.external_connectors import load_external_connector

external_connector = load_external_connector(Path("examples/connectors/local_echo_connector.py"))
runtime = ConnectorRuntime([external_connector])
```

Pass the runtime into the local control plane or snapshot builder when a published run needs that fixture:

```python
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.dashboard import build_control_snapshot

control = LocalControlPlane(state_dir, connector_runtime=runtime)
snapshot = build_control_snapshot(state_dir, connector_runtime=runtime)
```

The default registry includes `manual`, `http` and `http_assert`. Configured agent profiles and explicitly registered external fixtures are visible in that workspace.

Run the prototype smoke from a source checkout:

```bash
python3 scripts/external_connector_smoke.py --work-dir /tmp/skill2workflow-external-connector
```

The smoke loads `examples/connectors/local_echo_connector.py`, publishes a local workflow, triggers it with non-secret input, resolves a local credential handle at execution time, and writes workflow, run, audit, connector, trigger, and control-plane snapshot artifacts under the work directory.

The Python helper `validate_connector_manifest(manifest)` checks the minimum manifest shape without importing or executing connector code. Use it for contract tests when connector registry metadata changes.

External connector executors must return the same compact result shape as built-ins. The complete normalized result envelope is bounded to 1 MiB and must round-trip through standard JSON before it enters durable state. They may include `credentials` and `input_mapping` summaries, but those summaries must contain handles, statuses, and input key names only. Resolved credential values and raw mapped business values must not be returned.

At the executor's durable boundary, non-built-in connector `output` and
`audit` objects are projected to a fixed value-free vocabulary: approved
status strings, boolean presence/attempt flags, and bounded identifier lists.
`input_mapping` keeps only its status and input-key names, while `credentials`
keeps only its status and bounded handle names. Unknown fields or invalid
strings are dropped before JSON/SQLite run state and connector events are
written. A connector manifest may add a reviewed finite vocabulary under
`audit_contract.durable_metadata` using only `string_enums`, `booleans`, and
`lists`; the same bounds and identifier rules apply, and malformed declarations
are rejected before the fixture is registered. This lets an extension preserve
safe connector-specific facts without allowing arbitrary provider values into
durable state. This does not change the immediate `ConnectorRuntime` result
returned to a local caller; it protects the persisted projection.

Published-run audit events promote compact connector metadata for inspection. For external fixtures this includes fields such as `credential_status`, `credential_handles`, `input_mapping_status`, and `input_mapping_keys`, not payload values.

## Connector Package Layout

Loop 34 treats a connector package as a local source fixture that can be copied, reviewed, tested, and explicitly loaded. A package is not installed automatically and does not register itself with the default connector registry.

Reference layout:

```text
examples/connectors/
  local_echo_connector.py  # MANIFEST plus execute(...) reference implementation
  lark_task_connector.py   # Product-shaped dry-run connector package fixture
```

Required package surface:

| Item | Requirement |
| --- | --- |
| `MANIFEST` | Module-level dict that passes `validate_connector_manifest(MANIFEST)`. |
| `MANIFEST.execution_contract.mode` | Must be `external` for out-of-core connector fixtures. |
| `MANIFEST.execution_contract.entrypoint` | Human-readable module path to the executor, such as `examples/connectors/local_echo_connector.py:execute`. |
| `execute(binding, credential_provider=None, context=None)` | Module-level callable used by the explicit loader. |
| Result shape | Dict with `status`, `connector`, `output`, and optional `error`, `input_mapping`, and `credentials` summaries. |
| Credential behavior | Resolve handles at execution time, but return only handle names and compact status. |
| Audit behavior | Return compact metadata only; never return raw payload values, raw authorization headers, or resolved secrets. |

Explicit package loading remains the only supported package path:

```python
from pathlib import Path

from skill2workflow.connectors import ConnectorRuntime
from skill2workflow.external_connectors import load_external_connector

external_connector = load_external_connector(Path("examples/connectors/local_echo_connector.py"))
runtime = ConnectorRuntime([external_connector])
```

Connector package smoke contract:

- The package can be loaded from a fresh checkout by file path.
- `ConnectorRuntime().list_connectors()` still returns only `manual` and `http`.
- `ConnectorRuntime([external_connector]).list_connectors()` includes the external connector id.
- A published workflow can execute the external connector through the existing control plane.
- Smoke artifacts include workflow, run, audit, connector, trigger, and control-plane snapshot JSON.
- Resolved credential values and raw mapped business values do not appear in run state, audit events, or smoke result summaries.

Package conventions intentionally exclude automatic connector discovery, package installation, marketplace indexing, OAuth, hosted callbacks, queues, production schedulers, and product-specific SaaS connector behavior.

## Lark/Feishu Task Connector: Dry-Run Default And Scoped Live Mode

`examples/connectors/lark_task_connector.py` is the first product-shaped connector package fixture. It stays outside the built-in connector registry and must be explicitly loaded with `load_external_connector(...)`.

Supported scope:

- connector id and kind: `lark_task`
- operation: `create_task`
- default mode: `dry_run`
- opt-in mode: live
- node type: `tool_call`
- credential handle: `lark_bot_access_token`
- input mapping: body-only values from `/input/title`, `/input/description`, `/input/assignee_open_id`, and `/input/due_at`

The connector validates the request shape, resolves the local credential handle, and returns only compact metadata:

- operation and mode
- credential status and handle names
- input mapping status and input key names
- booleans indicating whether title, description, assignee, and due date were present

Dry-run remains the default when `mode` is missing or is `dry_run`. It validates and summarizes the request without a provider call. Raw mapped task values and resolved credential values must not appear in connector output or audit metadata.

The live connector readiness decision is documented in `docs/lark-live-connector-readiness.md`. The package now supports only the approved opt-in `create_task` action. Live network activity requires both an explicitly loaded binding with `mode: live` and the exact environment switch `SKILL2WORKFLOW_LARK_TASK_LIVE=1`; removing the switch immediately rolls the connector back to no live calls. No other truthy environment values enable it.

The connector posts only to the fixed Feishu domestic Task API v2 endpoint:

```text
https://open.feishu.cn/open-apis/task/v2/tasks?user_id_type=open_id
```

It uses a fixed 10-second timeout. The required provider scope is either `task:task:write` or `task:task:writeonly`, and the documented limit is 10 create requests per second. The connector derives the native Feishu `client_token` from runtime-owned workflow id, workflow version, run id, and node id. Retries may still invoke transport; reusing the stable token with unchanged request parameters lets Feishu perform provider-side deduplication. The connector does not locally block retry transport calls.

Normal execution resolves the `lark_bot_access_token` handle through the configured credential provider. `LARK_BOT_ACCESS_TOKEN` is reserved for the guarded validation helper and is not a Workflow DSL or connector-binding field. The helper must be run outside CI with explicit confirmation:

```bash
vibe vault run --env LARK_BOT_ACCESS_TOKEN -- env SKILL2WORKFLOW_LARK_TASK_LIVE=1 python3 archive/lark-pilot/lark_task_live_validation.py \
  --confirm-live-create \
  --validation-run-id '<stable-run-id>' \
  --assignee-open-id '<open_id>' \
  --title '<task-title>' \
  --description '<task-description>'
```

Use Avibe Vault as shown, or an equivalent secret manager that injects `LARK_BOT_ACCESS_TOKEN` only into the child process. Never paste the token into the command or shell history.

For a self-hosted Feishu China deployment, the optional service descriptor can
derive `lark_bot_access_token` from a non-secret App ID and a reserved private
App Secret file. The provider checks the secret at execution and reuses an
unexpired token in memory for up to 60 seconds. See
[`service-bootstrap.md`](service-bootstrap.md).

CI injects a fake transport and never accesses the live network. Recognized Feishu provider codes take precedence over generic HTTP status classification. Normalized `provider_status` values are exactly: `live_disabled`, `validation_failed`, `credential_failed`, `authorization_failed`, `permission_denied`, `rate_limited`, `resource_not_found`, `idempotency_conflict`, `provider_unavailable`, `timeout`, `malformed_response`, and `completed`.

Connector-produced output, audit, events, snapshots, and summaries contain presence flags and compact statuses only. They never contain raw provider messages, task values, the task guid, resolved token, `client_token`, raw request, or raw response. Durable user-supplied task input remains unchanged under `run.context.input`; it is not connector-produced state.

Run the dry-run smoke from a source checkout:

```bash
python3 scripts/lark_task_connector_smoke.py --work-dir /tmp/skill2workflow-lark-task-connector
```

The smoke explicitly loads `examples/connectors/lark_task_connector.py`, publishes a generated workflow, triggers it with non-secret task input, resolves `lark_bot_access_token` through a temporary local credential provider, and writes workflow, run, audit, connector, trigger, and control-plane snapshot artifacts under the work directory.

Run the sales renewal risk pilot smoke from a source checkout:

```bash
python3 scripts/lark_task_pilot_smoke.py --work-dir /tmp/skill2workflow-lark-task-pilot
```

The pilot uses the same explicitly loaded package inside a workflow that starts through the local webhook trigger boundary, waits at a manual gate, resumes with approval, and then invokes the connector. It proves business handoff and operator evidence, not live Lark/Feishu task creation.

For the one approved controlled real-team pilot, follow `docs/controlled-live-pilot.md`. The dry-run remains the default; that runbook permits only the fixed Feishu domestic `create_task` action behind the existing explicit live guards.

HTTP connector bindings may also reference local credential handles:

```json
{
  "connector": {
    "id": "http",
    "kind": "http",
    "request": {
      "url": "http://127.0.0.1:8080/example"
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

Supported credential metadata:

| Field | Behavior |
| --- | --- |
| `target` | Required. Only `header` is supported in the current built-in HTTP connector. |
| `name` | Required HTTP header name. |
| `handle` | Required credential handle resolved by the local credential provider. |
| `prefix` | Optional string prepended to the resolved value. |

Provide values at runtime with a local credential file:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli run /tmp/skill2workflow-workflow.json \
  --state-dir /tmp/skill2workflow-state \
  --credential-file /tmp/skill2workflow-credentials.json
```

The credential file has this shape:

```json
{
  "credentials": {
    "demo_api_token": "local-secret-value"
  }
}
```

The resolved value is used only for the outbound request. Connector results, run context, and audit events do not include the resolved credential value by default. The local JSON file is bounded to 2 MiB and rejects symlink, replacement, and growth races before parsing; see [`credential-file-boundary.md`](credential-file-boundary.md).

## Result Semantics

Successful HTTP responses produce a completed connector result:

```json
{
  "status": "completed",
  "connector": {
    "id": "http",
    "kind": "http"
  },
  "output": {
    "status_code": 200,
    "headers": {},
    "body": "{\"ok\": true}"
  }
}
```

HTTP 4xx and 5xx responses produce a failed connector result instead of raising:

```json
{
  "status": "failed",
  "connector": {
    "id": "http",
    "kind": "http"
  },
  "output": {
    "status_code": 503,
    "headers": {},
    "body": "{\"error\": \"unavailable\"}"
  },
  "error": "HTTP 503"
}
```

Invalid request metadata, unsupported URL schemes, JSON body serialization
failures, connection failures, and timeouts raise `ConnectorExecutionError`.
The executor catches those errors, records a failed connector node result,
emits `connector_failed` and `node_failed`, and follows the node's `on_failure`
transition unless the node declares an explicit `on_fallback` path. Request
body serialization failures use the fixed message
`http connector request.body must be JSON serializable`; network failures use
`http connector request failed`; and timeouts use `http connector timed out`.
The final JSON request body, including mapped values, must have finite numbers
and UTF-8-encodable strings/keys. Nonfinite or unencodable bodies use that same
fixed serialization error before credential resolution or HTTP transport;
valid body bytes and query conversion remain unchanged. This is an outbound
body guard, not general validation of direct-executor context or historical
run data.
An invalid URL or hostname encoding rejected by the HTTP transport uses the fixed message
`http connector request metadata is invalid`; HTTP protocol exceptions use the
same fixed network-failure message.
Protocol failure does not prove the remote server performed no effect. The
existing retry policy applies, so a retry can repeat a non-idempotent request;
review retry settings and use provider-side idempotency where available.
If cancellation is requested while such a request is in flight, the executor
checks it after the response fails and before retrying. Cancellation cannot
undo an effect the provider has already performed.
Underlying URL, provider-transport, proxy, socket, and exception text is never
copied into the connector failure message or durable run state. An explicitly
retained full HTTP response body remains governed by the existing response
retention mode.

## Retry And Timeout Boundary

`connector.request.timeout_ms` is the per-request timeout for the built-in HTTP connector. It is not a whole-node deadline and does not include queueing, human approval, or downstream workflow execution time. The separate top-level `policies.default_timeout_ms` budget bounds active workflow execution segments; see [`runtime-policy.md`](runtime-policy.md).

`retry.max_attempts`, `retry.backoff_ms`, and their `policies.default_retry.*`
counterparts are Workflow DSL policy fields. The local executor honors them for
connector nodes. `max_attempts` means retries after the first attempt; `1`
allows two total connector attempts. `backoff_ms` is a fixed delay before each
retry, defaults to `0`, and is bounded to 60,000 milliseconds. The executor
records the effective delay in the node result and retry event; a configured
delay is still subject to the active `default_timeout_ms` execution budget.

Retry and recovery events are recorded in run state and published-run audit logs:

- `node_retrying`
- `node_recovered`
- `node_failed`
- `node_fallback`

See `docs/runtime-policy.md` for current policy semantics and limits.

## Credential Boundary

Workflow DSL fixtures must not store secrets.

The built-in HTTP connector accepts static request metadata and optional credential handles so local examples and tests can run from a fresh checkout. Hosted secret stores, credential encryption, IAM, connector marketplaces, and product-specific SaaS connector packages are intentionally outside this MVP boundary.

Contributors should keep examples local and non-sensitive, such as `http://127.0.0.1` fixtures or placeholder URLs that are never executed in tests. If an example needs to show credential-shaped metadata, use credential handles or documented placeholders such as `<redacted>`, `REDACTED`, `placeholder`, `example-token`, or `token-placeholder`.

Run the committed-fixture guardrail before opening connector example PRs:

```bash
python3 scripts/secret_hygiene.py examples/workflows
```

See `docs/credential-boundary.md` for allowed placeholder patterns, scanner behavior, and the local credential-provider boundary.
