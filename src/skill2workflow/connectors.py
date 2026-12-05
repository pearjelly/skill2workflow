"""Built-in connector manifests and local connector execution."""

from __future__ import annotations

import copy
import http.client
import json
import socket
import urllib.error
import urllib.request
from contextlib import closing
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple, Protocol, Iterable, cast
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ._array_index import bounded_array_index
from .credentials import CredentialResolutionError
from .http_assertions import _request_target_is_wire_safe, evaluate_http_assertions, validate_http_assertion_binding
from .agent_protocol import AGENT_PROTOCOL_VERSION, agent_node_errors, agent_request
from .input_schema import InputSchemaValidationError, validate_trigger_input


ConnectorBinding = Dict[str, Any]
ConnectorResult = Dict[str, Any]
ExternalConnectorExecutor = Callable[..., ConnectorResult]
ExternalConnectorPreflight = Callable[..., ConnectorResult]


class HTTPHeaders(Protocol):
    def items(self) -> Iterable[Tuple[str, str]]: ...


class HTTPResponse(Protocol):
    @property
    def headers(self) -> HTTPHeaders: ...

    def read(self, amount: int = -1) -> bytes: ...

CONNECTOR_MANIFEST_VERSION = "skill2workflow-connector-0.1.0"
CONNECTOR_EXECUTION_CONTRACT_VERSION = "skill2workflow-connector-execution-0.1.0"
MAX_HTTP_PAYLOAD_BYTES = 1_048_576
MAX_HTTP_URL_BYTES = 16_384
MAX_HTTP_HEADER_COUNT = 64
MAX_HTTP_HEADER_BYTES = 65_536
MAX_HTTP_METHOD_BYTES = 32
MAX_HTTP_ALLOWED_ORIGINS = 32
MAX_HTTP_ORIGIN_BYTES = 512
HTTP_RESPONSE_MODES = ("full", "metadata")
# External connector code is explicitly loaded, but its normalized result still
# crosses the durable executor boundary. Keep that handoff bounded independently
# of whatever I/O policy the extension chose internally.
MAX_EXTERNAL_CONNECTOR_RESULT_BYTES = 1_048_576
EXTERNAL_CONNECTOR_EXECUTION_FAILURE = "external connector execution failed"
EXTERNAL_CONNECTOR_DURABLE_FAILURE = "external connector failed"
MAX_EXTERNAL_METADATA_FIELDS = 32
MAX_EXTERNAL_METADATA_ENUM_VALUES = 32
MAX_EXTERNAL_METADATA_NAME_BYTES = 128


def _metadata_identifier(value: object) -> str:
    """Return one bounded identifier suitable for a manifest metadata policy."""

    if not isinstance(value, str) or not value:
        return ""
    try:
        encoded_length = len(value.encode("utf-8"))
    except UnicodeError:
        return ""
    if encoded_length > MAX_EXTERNAL_METADATA_NAME_BYTES:
        return ""
    if not all(
        character.isalnum() or character in {"_", ".", ":", "-"}
        for character in value
    ):
        return ""
    return value


def _validate_durable_metadata_policy(value: object, label: str) -> List[str]:
    """Validate an optional value-free metadata vocabulary in a manifest."""

    if value is None:
        return []
    if not isinstance(value, dict):
        return [f"{label} must be an object"]
    allowed_sections = {"string_enums", "booleans", "lists"}
    errors = []
    unknown_sections = [key for key in value if key not in allowed_sections]
    if unknown_sections:
        errors.append(f"{label} contains unsupported sections")

    string_enums = value.get("string_enums", {})
    if not isinstance(string_enums, dict):
        errors.append(f"{label}.string_enums must be an object")
        string_enums = {}
    if len(string_enums) > MAX_EXTERNAL_METADATA_FIELDS:
        errors.append(
            f"{label}.string_enums exceeds {MAX_EXTERNAL_METADATA_FIELDS} fields"
        )
    declared_names = set()
    for name, choices in string_enums.items():
        normalized_name = _metadata_identifier(name)
        if not normalized_name:
            errors.append(f"{label}.string_enums contains an invalid field name")
            continue
        if normalized_name in declared_names:
            errors.append(f"{label} contains duplicate field names")
        declared_names.add(normalized_name)
        if (
            not isinstance(choices, list)
            or not choices
            or len(choices) > MAX_EXTERNAL_METADATA_ENUM_VALUES
        ):
            errors.append(
                f"{label}.string_enums.{normalized_name} must contain 1-"
                f"{MAX_EXTERNAL_METADATA_ENUM_VALUES} values"
            )
            continue
        normalized_choices = []
        for choice in choices:
            normalized_choice = _metadata_identifier(choice)
            if not normalized_choice:
                errors.append(
                    f"{label}.string_enums.{normalized_name} contains an invalid value"
                )
                continue
            if normalized_choice in normalized_choices:
                errors.append(
                    f"{label}.string_enums.{normalized_name} contains duplicate values"
                )
            normalized_choices.append(normalized_choice)

    for section in ("booleans", "lists"):
        names = value.get(section, [])
        if not isinstance(names, list):
            errors.append(f"{label}.{section} must be a list")
            continue
        if len(names) > MAX_EXTERNAL_METADATA_FIELDS:
            errors.append(
                f"{label}.{section} exceeds {MAX_EXTERNAL_METADATA_FIELDS} fields"
            )
        for name in names:
            normalized_name = _metadata_identifier(name)
            if not normalized_name:
                errors.append(f"{label}.{section} contains an invalid field name")
                continue
            if normalized_name in declared_names:
                errors.append(f"{label} contains duplicate field names")
            declared_names.add(normalized_name)
    return errors


def durable_metadata_policy(manifest: object) -> Dict[str, Any]:
    """Return a normalized manifest-declared durable metadata policy.

    Validation happens when a manifest is registered. This helper remains
    defensive because manifests can also be inspected as plain dictionaries.
    """

    if not isinstance(manifest, dict):
        return {}
    audit_contract = manifest.get("audit_contract")
    if not isinstance(audit_contract, dict):
        return {}
    value = audit_contract.get("durable_metadata")
    if not isinstance(value, dict):
        return {}
    result: Dict[str, Any] = {
        "string_enums": {},
        "booleans": set(),
        "lists": set(),
    }
    string_enums = value.get("string_enums", {})
    if isinstance(string_enums, dict):
        result["string_enums"] = {
            str(name): frozenset(str(choice) for choice in choices)
            for name, choices in string_enums.items()
            if _metadata_identifier(name) and isinstance(choices, list)
        }
    for section in ("booleans", "lists"):
        names = value.get(section, [])
        if isinstance(names, list):
            result[section] = {
                str(name) for name in names if _metadata_identifier(name)
            }
    return result


DEFAULT_CONNECTORS: List[Dict[str, Any]] = [
    {
        "manifest_version": CONNECTOR_MANIFEST_VERSION,
        "id": "manual",
        "name": "Manual Human Gate",
        "kind": "manual",
        "status": "active",
        "node_types": ["human_gate"],
        "description": "Built-in connector for local human approval and manual review gates.",
        "config_schema": {"type": "object", "additionalProperties": True},
        "execution_contract": {
            "contract_version": CONNECTOR_EXECUTION_CONTRACT_VERSION,
            "mode": "built_in",
            "entrypoint": "human_gate_run_state",
            "receives": ["node.connector", "run_state"],
            "returns": ["run_event", "node_result"],
        },
        "credential_contract": {
            "supports_handles": False,
            "targets": [],
            "resolved_value_policy": "never_in_workflow_run_state_or_audit",
        },
        "audit_contract": {
            "value_policy": "compact_no_payload_values",
            "events": ["human_gate_waiting", "human_gate_resumed"],
        },
    },
    {
        "manifest_version": CONNECTOR_MANIFEST_VERSION,
        "id": "http",
        "name": "HTTP Connector",
        "kind": "http",
        "status": "active",
        "node_types": ["tool_call"],
        "description": "Built-in connector for bounded HTTP requests from tool-call nodes.",
        "config_schema": {
            "type": "object",
            "properties": {
                "request": {
                    "type": "object",
                    "properties": {
                        "method": {"type": "string"},
                        "url": {"type": "string"},
                        "headers": {"type": "object"},
                        "body": {},
                        "input_mapping": {"type": "array"},
                        "allowed_origins": {
                            "type": "array",
                            "maxItems": MAX_HTTP_ALLOWED_ORIGINS,
                            "items": {"type": "string"},
                        },
                        "timeout_ms": {"type": "integer"},
                        "response_mode": {"type": "string", "enum": list(HTTP_RESPONSE_MODES)},
                    },
                    "required": ["url"],
                }
            },
        },
        "execution_contract": {
            "contract_version": CONNECTOR_EXECUTION_CONTRACT_VERSION,
            "mode": "built_in",
            "entrypoint": "skill2workflow.connectors:execute_connector",
            "receives": ["node.connector", "run_context", "credential_provider"],
            "returns": ["status", "connector", "output", "error", "input_mapping"],
        },
        "credential_contract": {
            "supports_handles": True,
            "targets": ["header"],
            "resolved_value_policy": "never_in_workflow_run_state_or_audit",
        },
        "audit_contract": {
            "value_policy": "compact_no_payload_values",
            "events": ["connector_started", "connector_completed", "connector_failed"],
        },
    },
]

_assert_manifest = copy.deepcopy(DEFAULT_CONNECTORS[1])
_assert_manifest.update(
    id="http_assert", name="HTTP JSON Assertion", kind="http_assert",
    description="GET a bounded JSON response and require declared scalar assertions.",
)
_assert_manifest["config_schema"]["properties"]["assertions"] = {
    "type": "array", "minItems": 1, "maxItems": 16,
}
_assert_manifest["config_schema"]["required"] = ["request", "assertions"]
_assert_manifest["execution_contract"]["returns"] = ["status", "connector", "output", "error"]
DEFAULT_CONNECTORS.append(_assert_manifest)

BUILTIN_CONNECTOR_IDS = frozenset(str(manifest["id"]) for manifest in DEFAULT_CONNECTORS)


class ConnectorExecutionError(Exception):
    """Raised when a connector binding cannot be executed."""

    mapping_index: Optional[int] = None  # Only failures inside a single HTTP mapping have an ordinal.




class _HTTPRedirectRejected(Exception):
    """Internal signal raised when an HTTP response attempts a redirect."""

    def __init__(self, code: int):
        self.code = code
        super().__init__(f"HTTP redirect {code}")


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject all HTTP redirects before urllib can replay a request."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            fp.close()
        except (AttributeError, OSError):
            pass
        raise _HTTPRedirectRejected(int(code))


@dataclass(frozen=True)
class ExternalConnector:
    """Explicitly registered external connector fixture."""

    manifest: Dict[str, Any]
    executor: ExternalConnectorExecutor
    preflight: Optional[ExternalConnectorPreflight] = None


class ConnectorRuntime:
    """Execute built-in connectors plus explicitly registered external fixtures."""

    def __init__(
        self,
        external_connectors: Optional[List[ExternalConnector]] = None,
        http_allowed_origins: object = None,
    ):
        self.http_allowed_origins = normalize_http_allowed_origins(
            http_allowed_origins,
            label="connector runtime http_allowed_origins",
        )
        self._external_connectors: Dict[str, ExternalConnector] = {}
        for connector in external_connectors or []:
            self.register_external_connector(connector)

    def register_external_connector(self, connector: ExternalConnector) -> None:
        """Register one external connector fixture after validating its manifest."""
        if not isinstance(connector, ExternalConnector):
            raise ValueError("external connector must be an ExternalConnector")
        errors = validate_connector_manifest(connector.manifest)
        if errors:
            raise ValueError("; ".join(errors))
        execution_contract = connector.manifest.get("execution_contract", {})
        if not isinstance(execution_contract, dict) or execution_contract.get("mode") != "external":
            raise ValueError("external connector manifest must use execution_contract.mode external")
        connector_id = str(connector.manifest.get("id") or "")
        if connector_id in BUILTIN_CONNECTOR_IDS:
            raise ValueError(f"external connector id conflicts with built-in connector: {connector_id}")
        if not callable(connector.executor):
            raise ValueError("external connector executor must be callable")
        self._external_connectors[connector_id] = ExternalConnector(
            manifest=copy.deepcopy(connector.manifest),
            executor=connector.executor,
            preflight=connector.preflight,
        )

    def list_connectors(self) -> List[Dict[str, Any]]:
        """Return built-in manifests plus explicitly registered external manifests."""
        manifests = default_connectors()
        manifests.extend(copy.deepcopy(item.manifest) for item in self._external_connectors.values())
        return manifests

    def external_durable_metadata_policy(self, connector_id: object) -> Dict[str, Any]:
        """Return one registered external connector's safe metadata vocabulary."""

        connector = self._external_connectors.get(str(connector_id or ""))
        if connector is None:
            return {}
        return durable_metadata_policy(connector.manifest)

    def is_agent_connector(self, connector_id: object) -> bool:
        connector = self._external_connectors.get(str(connector_id or ""))
        return bool(connector and connector.manifest.get("kind") == "agent"
                    and connector.manifest.get("execution_contract", {}).get("protocol") == AGENT_PROTOCOL_VERSION)

    def execute_connector(self, node: Dict[str, Any], credential_provider=None, context=None) -> ConnectorResult:
        """Execute a connector through the built-in path or an explicit external fixture."""
        binding = node.get("connector")
        ref = connector_ref(binding)
        if ref["id"] in self._external_connectors:
            if ref["kind"] == "agent" or self.is_agent_connector(ref["id"]):
                if ref["kind"] != "agent" or not self.is_agent_connector(ref["id"]):
                    raise ConnectorExecutionError("registered connector does not implement the Agent protocol")
                if agent_node_errors(node, 0, "0.2.0"):
                    raise ConnectorExecutionError("agent node contract is invalid")
                try:
                    payload = agent_request(node, context)
                except (ValueError, TypeError, KeyError) as error:
                    raise ConnectorExecutionError("agent required output is unavailable") from error
                result = _execute_external_connector(
                    self._external_connectors[ref["id"]], payload, ref,
                    credential_provider=credential_provider, context=copy.deepcopy(payload["context"]),
                    require_object_output=True,
                )
                if result["status"] == "completed":
                    try:
                        validate_trigger_input(node["output_schema"], result["output"])
                    except InputSchemaValidationError:
                        return {"status": "failed", "connector": ref, "output": {}, "error": "agent output does not match output_schema"}
                    result["agent_output_validated"] = True
                else:
                    result["output"] = {}
                return result
            return _execute_external_connector(
                self._external_connectors[ref["id"]],
                binding,
                ref,
                credential_provider=credential_provider,
                context=context,
            )
        return execute_connector(
            node,
            credential_provider=credential_provider,
            context=context,
            http_allowed_origins=self.http_allowed_origins,
        )


def default_connectors() -> List[Dict[str, Any]]:
    """Return built-in connector manifests."""
    return copy.deepcopy(DEFAULT_CONNECTORS)


def validate_connector_manifest(manifest: object) -> List[str]:
    """Return connector manifest contract errors without loading external code."""
    if not isinstance(manifest, dict):
        return ["connector manifest must be an object"]

    errors = []
    if manifest.get("manifest_version") != CONNECTOR_MANIFEST_VERSION:
        errors.append(f"manifest_version must be {CONNECTOR_MANIFEST_VERSION}")
    if not str(manifest.get("id") or ""):
        errors.append("id is required")
    if not str(manifest.get("kind") or ""):
        errors.append("kind is required")
    if not str(manifest.get("status") or ""):
        errors.append("status is required")

    node_types = manifest.get("node_types")
    if not isinstance(node_types, list) or not node_types or not all(isinstance(item, str) and item for item in node_types):
        errors.append("node_types must be a non-empty list")
    if not isinstance(manifest.get("config_schema"), dict):
        errors.append("config_schema must be an object")

    execution_contract = manifest.get("execution_contract")
    if not isinstance(execution_contract, dict):
        errors.append("execution_contract must be an object")
    else:
        if execution_contract.get("contract_version") != CONNECTOR_EXECUTION_CONTRACT_VERSION:
            errors.append(f"execution_contract.contract_version must be {CONNECTOR_EXECUTION_CONTRACT_VERSION}")
        if execution_contract.get("mode") not in ("built_in", "external"):
            errors.append("execution_contract.mode must be built_in or external")
        if not str(execution_contract.get("entrypoint") or ""):
            errors.append("execution_contract.entrypoint is required")
        receives = execution_contract.get("receives")
        if not isinstance(receives, list) or not receives:
            errors.append("execution_contract.receives must be a non-empty list")
        returns = execution_contract.get("returns")
        if not isinstance(returns, list) or not returns:
            errors.append("execution_contract.returns must be a non-empty list")

    credential_contract = manifest.get("credential_contract")
    if not isinstance(credential_contract, dict):
        errors.append("credential_contract must be an object")
    else:
        if not isinstance(credential_contract.get("supports_handles"), bool):
            errors.append("credential_contract.supports_handles must be a boolean")
        targets = credential_contract.get("targets")
        if not isinstance(targets, list):
            errors.append("credential_contract.targets must be a list")
        if not str(credential_contract.get("resolved_value_policy") or ""):
            errors.append("credential_contract.resolved_value_policy is required")

    audit_contract = manifest.get("audit_contract")
    if not isinstance(audit_contract, dict):
        errors.append("audit_contract must be an object")
    else:
        if not str(audit_contract.get("value_policy") or ""):
            errors.append("audit_contract.value_policy is required")
        events = audit_contract.get("events")
        if not isinstance(events, list) or not events:
            errors.append("audit_contract.events must be a non-empty list")
        errors.extend(
            _validate_durable_metadata_policy(
                audit_contract.get("durable_metadata"),
                "audit_contract.durable_metadata",
            )
        )

    return errors


def default_connector_binding(node_type: str) -> ConnectorBinding:
    """Return the default connector binding for a DSL node type."""
    if node_type == "human_gate":
        return {"id": "manual", "kind": "manual"}
    return {}


def connector_ref(binding: object) -> Dict[str, str]:
    """Return a small connector reference for events and node results."""
    if not isinstance(binding, dict):
        return {"id": "", "kind": ""}
    connector_id = str(binding.get("id") or "")
    connector_kind = str(binding.get("kind") or connector_id)
    return {"id": connector_id, "kind": connector_kind}


def execute_connector(
    node: Dict[str, Any],
    credential_provider=None,
    context=None,
    http_allowed_origins: object = None,
) -> ConnectorResult:
    """Execute a node's connector binding and return a normalized result."""
    binding = node.get("connector")
    ref = connector_ref(binding)
    if not ref["id"]:
        raise ConnectorExecutionError(f"{node.get('id', '<node>')} has no connector binding")
    if ref["id"] == "http_assert":
        error = validate_http_assertion_binding(binding)
        if error:
            raise ConnectorExecutionError(error)
        binding = cast(Dict[str, Any], binding)
        response = _execute_http_connector(
            binding, credential_provider=credential_provider, context=context,
            service_allowed_origins=http_allowed_origins,
        )
        output = response.get("output", {})
        error = ("http assertion request failed" if response["status"] != "completed"
                 else evaluate_http_assertions(output.get("body"), binding["assertions"]))
        result = {
            "status": "failed" if error else "completed", "connector": ref,
            "output": {"status_code": output.get("status_code"),
                       "assertion_count": len(binding["assertions"]), "matched": error is None},
        }
        if error:
            result["error"] = error
        return result
    if ref["id"] == "http":
        return _execute_http_connector(
            binding,
            credential_provider=credential_provider,
            context=context,
            service_allowed_origins=http_allowed_origins,
        )
    if ref["id"] == "manual":
        raise ConnectorExecutionError("manual connector is resumed through human gate state")
    raise ConnectorExecutionError(f"unsupported connector: {ref['id']}")


def _execute_external_connector(
    connector: ExternalConnector,
    binding: object,
    ref: Dict[str, str],
    credential_provider=None,
    context=None,
    require_object_output=False,
) -> ConnectorResult:
    if not isinstance(binding, dict):
        raise ConnectorExecutionError("external connector binding must be an object")
    try:
        result = connector.executor(
            copy.deepcopy(binding),
            credential_provider=credential_provider,
            context=context,
        )
    except ConnectorExecutionError:
        # Preserve the explicit connector contract for expected validation or
        # credential failures. Unexpected fixture exceptions use the fixed
        # boundary below so provider/transport text cannot cross the runtime.
        raise
    except Exception as error:
        raise ConnectorExecutionError(EXTERNAL_CONNECTOR_EXECUTION_FAILURE) from error
    if not isinstance(result, dict):
        raise ConnectorExecutionError("external connector executor must return an object")
    if require_object_output and result.get("status") == "completed" and not isinstance(result.get("output"), dict):
        raise ConnectorExecutionError("agent output must be an object")

    status = str(result.get("status") or "")
    if status not in {"completed", "failed"}:
        raise ConnectorExecutionError("external connector result.status must be completed or failed")

    result_connector = connector_ref(result.get("connector") or ref)
    if result_connector["id"] != ref["id"]:
        raise ConnectorExecutionError("external connector result.connector.id must match the binding connector.id")
    if not result_connector["kind"]:
        result_connector["kind"] = ref["kind"]

    normalized = {
        "status": status,
        "connector": result_connector,
        "output": result.get("output") if isinstance(result.get("output"), dict) else {},
    }
    if result.get("error"):
        normalized["error"] = str(result.get("error"))
    audit = _normalize_compact_metadata(result.get("audit"))
    if audit:
        normalized["audit"] = audit
    input_mapping = result.get("input_mapping")
    if isinstance(input_mapping, dict) and input_mapping:
        normalized["input_mapping"] = copy.deepcopy(input_mapping)
    credentials = _normalize_credential_summary(result.get("credentials"))
    if credentials:
        normalized["credentials"] = credentials
    try:
        encoded = json.dumps(
            normalized,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, RecursionError) as error:
        raise ConnectorExecutionError(
            "external connector result must be JSON serializable"
        ) from error
    if len(encoded) > MAX_EXTERNAL_CONNECTOR_RESULT_BYTES:
        raise ConnectorExecutionError(
            "external connector result exceeds "
            f"{MAX_EXTERNAL_CONNECTOR_RESULT_BYTES} bytes"
        )
    # Round-trip through the standard JSON representation so arbitrary Python
    # objects from an extension cannot remain attached to durable run state.
    try:
        return json.loads(encoded.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as error:
        raise ConnectorExecutionError(
            "external connector result must be JSON serializable"
        ) from error


def _normalize_credential_summary(summary: object) -> Dict[str, Any]:
    if not isinstance(summary, dict) or not summary:
        return {}
    handles = summary.get("handles", [])
    if not isinstance(handles, list):
        handles = []
    return {
        "status": str(summary.get("status") or ""),
        "handles": sorted({str(handle) for handle in handles if str(handle)}),
    }


def _normalize_compact_metadata(summary: object) -> Dict[str, Any]:
    if not isinstance(summary, dict) or not summary:
        return {}

    normalized: Dict[str, Any] = {}
    for key, value in summary.items():
        normalized_key = str(key)
        if not normalized_key:
            continue
        if isinstance(value, (str, bool, int, float)) or value is None:
            normalized[normalized_key] = value
            continue
        if isinstance(value, list):
            compact_values = []
            for item in value:
                if isinstance(item, (str, bool, int, float)) or item is None:
                    compact_values.append(item)
            normalized[normalized_key] = compact_values
    return normalized


def _execute_http_connector(
    binding: object,
    credential_provider=None,
    context=None,
    service_allowed_origins: object = None,
) -> ConnectorResult:
    if not isinstance(binding, dict):
        raise ConnectorExecutionError("http connector binding must be an object")
    request_spec = binding.get("request")
    if not isinstance(request_spec, dict):
        raise ConnectorExecutionError("http connector requires connector.request")
    request_spec = copy.deepcopy(request_spec)

    url = str(request_spec.get("url") or "")
    if not url.startswith(("http://", "https://")):
        raise ConnectorExecutionError("http connector request.url must be http:// or https://")

    method = str(request_spec.get("method") or "GET").upper()
    response_mode = _http_response_mode(request_spec.get("response_mode"))
    headers = _string_map(request_spec.get("headers"))
    _validate_http_request_metadata(url, method, headers)
    if not _request_target_is_wire_safe(url, include_query=False):
        raise ConnectorExecutionError("http connector request metadata is invalid")
    request_host = _validated_http_request_host(url)
    url, body, mapping_summary = _mapped_http_request(request_spec, context)
    _validate_http_request_metadata(url, method, headers)
    if not _request_target_is_wire_safe(url):
        raise ConnectorExecutionError("http connector request metadata is invalid")
    _validate_http_destination(
        url,
        service_allowed_origins,
        label="service runtime.http_allowed_origins",
        mismatch_error="http connector request URL is not in service http_allowed_origins",
    )
    _validate_http_destination(url, request_spec.get("allowed_origins"))
    data = _encode_http_request_body(body)
    _apply_http_credentials(binding.get("credentials", []), headers, credential_provider, request_host=request_host)
    _validate_http_request_metadata(url, method, headers)
    if data is not None and not any(key.lower() == "content-type" for key in headers):
        headers["Content-Type"] = "application/json"
    _validate_http_request_metadata(url, method, headers)
    if _http_wire_header_error(headers, request_host) is not None:
        raise ConnectorExecutionError("http connector request metadata is invalid")

    timeout_ms = request_spec.get("timeout_ms", 5000)
    timeout = _timeout_seconds(timeout_ms)
    try:
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
    except (TypeError, ValueError, UnicodeError) as error:
        raise ConnectorExecutionError("http connector request metadata is invalid") from error

    try:
        with _open_http_request(request, timeout=timeout) as response:
            payload = _read_http_payload(response, "response")
            return {
                "status": "completed",
                "connector": {"id": "http", "kind": "http"},
                "output": _http_response_output(response, int(response.status), payload, response_mode),
                "input_mapping": mapping_summary,
            }
    except _HTTPRedirectRejected as error:
        raise ConnectorExecutionError("http connector redirects are disabled") from error
    except urllib.error.HTTPError as error:
        with closing(error):
            payload = _read_http_payload(error, "response")
            return {
                "status": "failed",
                "connector": {"id": "http", "kind": "http"},
                "output": _http_response_output(error, int(error.code), payload, response_mode),
                "error": f"HTTP {error.code}",
                "input_mapping": mapping_summary,
            }
    except (TimeoutError, socket.timeout) as error:
        # Do not persist provider/network exception text: it may contain the
        # configured URL, proxy details, or other request-specific values.
        raise ConnectorExecutionError("http connector timed out") from error
    except urllib.error.URLError as error:
        if isinstance(error.reason, (TimeoutError, socket.timeout)):
            raise ConnectorExecutionError("http connector timed out") from error
        raise ConnectorExecutionError("http connector request failed") from error
    except (http.client.InvalidURL, UnicodeError):
        # Transport and hostname encoding errors can contain request values.
        raise ConnectorExecutionError("http connector request metadata is invalid") from None
    except http.client.HTTPException:
        # Protocol errors can contain provider-controlled response text.
        raise ConnectorExecutionError("http connector request failed") from None
    except OSError as error:
        # Some transports surface a raw socket/SSL error instead of URLError.
        raise ConnectorExecutionError("http connector request failed") from error


def _encode_http_request_body(body: object) -> Optional[bytes]:
    """Use the existing outbound JSON representation and byte limit."""
    if body is None:
        return None
    try:
        data = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, OverflowError, RecursionError):
        # JSON and Unicode exception text can contain request values.
        raise ConnectorExecutionError("http connector request.body must be JSON serializable") from None
    if len(data) > MAX_HTTP_PAYLOAD_BYTES:
        raise _HttpRequestBodyTooLarge()
    return data


def _open_http_request(request: urllib.request.Request, timeout: float):
    """Open one direct HTTP request without proxy or redirect replay."""

    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _NoRedirectHandler(),
    )
    return opener.open(request, timeout=timeout)


def _http_response_mode(value: object) -> str:
    """Normalize the bounded response retention policy."""

    if value is None:
        return "full"
    if isinstance(value, str) and value in HTTP_RESPONSE_MODES:
        return value
    raise ConnectorExecutionError(
        "http connector request.response_mode must be full or metadata"
    )


def _validate_http_request_metadata(url: str, method: str, headers: Dict[str, str]) -> None:
    """Reject oversized or malformed request metadata before credential/network use."""

    try:
        url_bytes = url.encode("utf-8")
    except UnicodeError as error:
        raise ConnectorExecutionError("http connector request.url is invalid") from error
    if len(url_bytes) > MAX_HTTP_URL_BYTES:
        raise ConnectorExecutionError(
            f"http connector request URL exceeds {MAX_HTTP_URL_BYTES} bytes"
        )
    if any(character in url for character in "\r\n\x00"):
        raise ConnectorExecutionError("http connector request.url is invalid")
    try:
        parsed_url = urlsplit(url)
        hostname = parsed_url.hostname
        _ = parsed_url.port
    except ValueError as error:
        raise ConnectorExecutionError("http connector request.url is invalid") from error
    if parsed_url.scheme not in ("http", "https") or not parsed_url.netloc or not hostname:
        raise ConnectorExecutionError("http connector request.url is invalid")
    if parsed_url.username is not None or parsed_url.password is not None:
        raise ConnectorExecutionError("http connector request.url must not contain userinfo")

    try:
        method_bytes = method.encode("ascii")
    except UnicodeEncodeError as error:
        raise ConnectorExecutionError("http connector request.method is invalid") from error
    if not method_bytes or len(method_bytes) > MAX_HTTP_METHOD_BYTES or not _is_http_token(method):
        raise ConnectorExecutionError("http connector request.method is invalid")

    if len(headers) > MAX_HTTP_HEADER_COUNT:
        raise ConnectorExecutionError(
            f"http connector request headers exceed {MAX_HTTP_HEADER_COUNT} entries"
        )
    header_bytes = 0
    for name, value in headers.items():
        if not name or not _is_http_token(name) or any(character in value for character in "\r\n\x00"):
            raise ConnectorExecutionError("http connector request headers contain invalid characters")
        try:
            header_bytes += len(name.encode("utf-8")) + len(value.encode("utf-8")) + 2
        except UnicodeError as error:
            raise ConnectorExecutionError("http connector request headers contain invalid characters") from error
    if header_bytes > MAX_HTTP_HEADER_BYTES:
        raise ConnectorExecutionError(
            f"http connector request headers exceed {MAX_HTTP_HEADER_BYTES} bytes"
        )


def _is_http_token(value: str) -> bool:
    separators = '()<>@,;:\\"/[]?={} \t'
    return all(33 <= ord(character) <= 126 and character not in separators for character in value)


def _validated_http_request_host(url: str) -> str:
    """Validate the host that urllib will hand to the transport, without I/O."""
    try:
        # Request unquotes the authority. The connection constructor then
        # splits the port and validates the host without opening a socket.
        authority = urllib.request.Request(url).host
        connection = http.client.HTTPConnection(authority)
        if not connection.host or not 0 <= connection.port <= 65535:
            raise ValueError
        if not connection.host.isascii():
            connection.host.encode("idna")
    except (http.client.InvalidURL, TypeError, ValueError):
        raise ConnectorExecutionError("http connector request metadata is invalid") from None
    return authority


def _http_wire_header_error(
    headers: Dict[str, str], request_host: str, pending_names: Iterable[str] = (),
) -> Optional[str]:
    """Return the failing field, deferring values supplied by unresolved handles."""
    pending = dict.fromkeys(pending_names)
    projected = {**headers, **pending} if pending else headers
    # Credential writes replace exact keys first. urllib.Request then folds
    # each name in order; a later differently cased key can still win.
    effective = {name.capitalize(): value for name, value in projected.items()}
    # The direct urllib handler inserts Host if absent, and always replaces
    # Connection with a fixed ASCII value.
    if "Host" not in effective:
        try:
            request_host.encode("latin-1")
        except UnicodeEncodeError:
            return "url"
    effective.pop("Connection", None)
    try:
        for value in effective.values():
            if value is not None:
                value.encode("latin-1")
    except UnicodeEncodeError:
        return "headers"
    return None


def normalize_http_allowed_origins(
    value: object,
    *,
    label: str = "http allowed_origins",
) -> Optional[Tuple[str, ...]]:
    """Validate and normalize a service-level exact-origin HTTP allowlist.

    Service configuration is parsed before a connector executes, so malformed
    policy values use ``ValueError`` at that boundary.  The returned tuple is
    immutable and canonicalizes default ports, host casing, and IPv6 spelling.
    """

    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or not value:
        raise ValueError(f"{label} must be a non-empty list")
    if len(value) > MAX_HTTP_ALLOWED_ORIGINS:
        raise ValueError(
            f"{label} exceeds {MAX_HTTP_ALLOWED_ORIGINS} entries"
        )
    normalized = []
    for index, origin in enumerate(value):
        if not isinstance(origin, str):
            raise ValueError(f"{label}[{index}] must be an origin string")
        try:
            canonical = _normalize_http_origin(
                origin,
                f"{label}[{index}]",
                require_origin=True,
            )
        except ConnectorExecutionError as error:
            raise ValueError(str(error)) from error
        if canonical in normalized:
            raise ValueError(f"{label} must not contain duplicate origins")
        normalized.append(canonical)
    return tuple(normalized)


def _validate_http_destination(
    url: str,
    allowed_origins: object,
    *,
    label: str = "http connector request.allowed_origins",
    mismatch_error: str = "http connector request URL is not in allowed_origins",
) -> None:
    """Enforce an optional exact-origin egress allowlist before credentials/network."""

    if allowed_origins is None:
        return
    if not isinstance(allowed_origins, (list, tuple)) or not allowed_origins:
        raise ConnectorExecutionError(
            f"{label} must be a non-empty list"
        )
    if len(allowed_origins) > MAX_HTTP_ALLOWED_ORIGINS:
        raise ConnectorExecutionError(
            f"{label} exceeds {MAX_HTTP_ALLOWED_ORIGINS} entries"
        )
    request_origin = _normalize_http_origin(url, "http connector request.url")
    normalized = []
    for index, origin in enumerate(allowed_origins):
        if not isinstance(origin, str):
            raise ConnectorExecutionError(
                f"{label}[{index}] must be an origin string"
            )
        normalized.append(
            _normalize_http_origin(
                origin,
                f"{label}[{index}]",
                require_origin=True,
            )
        )
    if request_origin not in normalized:
        raise ConnectorExecutionError(mismatch_error)


def _normalize_http_origin(value: str, label: str, require_origin: bool = False) -> str:
    try:
        if require_origin and len(value.encode("utf-8")) > MAX_HTTP_ORIGIN_BYTES:
            raise ConnectorExecutionError(f"{label} exceeds {MAX_HTTP_ORIGIN_BYTES} bytes")
        parsed = urlsplit(value)
        # A request's path and query are not part of its origin. The complete
        # URL has its own runtime byte bound, before and after input mapping.
        if not require_origin and len(f"{parsed.scheme}://{parsed.netloc}".encode("utf-8")) > MAX_HTTP_ORIGIN_BYTES:
            raise ConnectorExecutionError(f"{label} origin exceeds {MAX_HTTP_ORIGIN_BYTES} bytes")
        hostname = parsed.hostname
        port = parsed.port
    except (UnicodeError, ValueError) as error:
        raise ConnectorExecutionError(f"{label} is invalid") from error
    if parsed.scheme not in ("http", "https") or not parsed.netloc or not hostname:
        raise ConnectorExecutionError(f"{label} is invalid")
    if parsed.username is not None or parsed.password is not None:
        raise ConnectorExecutionError(f"{label} must not contain userinfo")
    if require_origin and (parsed.path not in ("", "/") or parsed.query or parsed.fragment):
        raise ConnectorExecutionError(f"{label} must not contain a path, query, or fragment")
    default_port = 80 if parsed.scheme == "http" else 443
    port_suffix = "" if port in (None, default_port) else f":{port}"
    host = hostname.lower()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"{parsed.scheme}://{host}{port_suffix}"


def _http_response_output(response: HTTPResponse, status_code: int, payload: str, mode: str) -> Dict[str, Any]:
    """Return a full or metadata-only response projection."""

    if mode == "metadata":
        return {
            "status_code": status_code,
            "header_count": len(dict(response.headers.items())),
            "body_bytes": len(payload.encode("utf-8")),
            "body_discarded": True,
        }
    return {
        "status_code": status_code,
        "headers": dict(response.headers.items()),
        "body": payload,
    }


def _read_http_payload(response: HTTPResponse, kind: str) -> str:
    """Read one bounded UTF-8 HTTP payload without retaining an oversized body."""

    try:
        raw = bytearray()
        while len(raw) < MAX_HTTP_PAYLOAD_BYTES + 1:
            chunk = response.read(MAX_HTTP_PAYLOAD_BYTES + 1 - len(raw))
            if not chunk:
                break
            if not isinstance(chunk, (bytes, bytearray)):
                raise ConnectorExecutionError(
                    f"http connector {kind} body could not be read"
                )
            raw.extend(chunk)
    except ConnectorExecutionError:
        raise
    except Exception as error:
        raise ConnectorExecutionError(
            f"http connector {kind} body could not be read"
        ) from error
    if len(raw) > MAX_HTTP_PAYLOAD_BYTES:
        raise ConnectorExecutionError(
            f"http connector {kind} body exceeds {MAX_HTTP_PAYLOAD_BYTES} bytes"
        )
    try:
        return bytes(raw).decode("utf-8")
    except UnicodeDecodeError as error:
        raise ConnectorExecutionError(
            f"http connector {kind} body must be valid UTF-8"
        ) from error


def _string_map(value: object) -> Dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {str(key): str(item) for key, item in value.items()}


def _apply_http_credentials(
    credentials: object, headers: Dict[str, str], credential_provider, *, request_host: str,
) -> None:
    normalized = _normalize_http_credentials(credentials)
    if _http_wire_header_error(headers, request_host, (name for name, _, _ in normalized)) is not None:
        raise ConnectorExecutionError("http connector request metadata is invalid")
    for name, handle, prefix in normalized:
        if credential_provider is None:
            raise ConnectorExecutionError(f"credential handle not found: {handle}")
        try:
            value = credential_provider.resolve(handle)
        except CredentialResolutionError as error:
            raise ConnectorExecutionError(str(error)) from error
        headers[name] = f"{prefix}{value}"


def _mapped_http_request(request_spec: Dict[str, Any], context: object):
    input_mapping = request_spec.get("input_mapping", [])
    if input_mapping in (None, []):
        return str(request_spec.get("url") or ""), request_spec.get("body"), {}

    mappings = _normalize_input_mapping(input_mapping)
    body: Any
    original_body = request_spec.get("body")
    context_root = context if isinstance(context, dict) else {}
    body_mapped = any(mapping["target_kind"] == "body" for mapping in mappings)
    if body_mapped:
        if original_body is not None and not isinstance(original_body, dict):
            raise ConnectorExecutionError(
                "http connector request.body must be an object when body input_mapping is used"
            )
        # JSON documents have no shared container identities. Direct Python
        # callers can supply aliases/cycles or non-JSON objects; retain their
        # historical deepcopy semantics instead of changing alias behavior.
        use_overlay = (_plain_unaliased_json_tree(original_body)
                       and _plain_unaliased_json_tree(context_root.get("input")))
        if use_overlay:
            overlay = _BodyMappingOverlay(original_body if original_body is not None else {})
        else:
            body = copy.deepcopy(original_body) if original_body is not None else {}

    url = str(request_spec.get("url") or "")
    query_parts = None
    query_url = None
    if any(mapping["target_kind"] == "query" for mapping in mappings):
        try:
            query_url = urlsplit(url)
        except ValueError as error:
            raise ConnectorExecutionError("http connector request.url is invalid") from error
        query_parts = parse_qsl(query_url.query, keep_blank_values=True)

    mapped_keys = []
    for index, mapping in enumerate(mappings):
        try:
            value = _json_pointer_get(context_root, mapping["from"])
            if value is _MISSING:
                if mapping["required"]:
                    raise ConnectorExecutionError(f"required input mapping value missing: {mapping['from']}")
                continue
            if mapping["target_kind"] == "body":
                if not use_overlay:
                    _json_pointer_set_body(body, mapping["to"], copy.deepcopy(value))
                elif not overlay.set(_json_pointer_tokens(mapping["to"])[1:], value):
                    raise ConnectorExecutionError(
                        f"input mapping target parent is not an object: /body/{overlay.invalid_token}"
                    )
            else:
                query_value = _query_string_value(value)
                query_parts = _replace_query_parameter(query_parts or [], mapping["query_key"], query_value)
        except ConnectorExecutionError as error:
            error.mapping_index = index
            raise
        mapped_keys.append(_input_key(mapping["from"]))

    mapped_keys = sorted({key for key in mapped_keys if key})
    if query_url is not None:
        url = _bounded_query_url(query_url, query_parts or [])
    if body_mapped and use_overlay:
        # Count the final body before copying repeated mapped values. A small
        # input may otherwise expand into an arbitrarily large in-memory body
        # long before the existing HTTP payload limit is checked.
        try:
            body_bytes = 0
            for chunk in _body_overlay_json_chunks(overlay):
                body_bytes += len(chunk.encode("utf-8"))
                if body_bytes > MAX_HTTP_PAYLOAD_BYTES:
                    raise _HttpRequestBodyTooLarge()
        except (TypeError, ValueError, OverflowError, RecursionError, UnicodeError) as error:
            raise ConnectorExecutionError("http connector request.body must be JSON serializable") from error
        body = _materialize_body_overlay(overlay)
    elif not body_mapped:
        body = copy.deepcopy(original_body)
    return url, body, {
        "status": "applied" if mapped_keys else "skipped",
        "input_keys": mapped_keys,
    }


def _replace_query_parameter(parts, key, value):
    return [(name, existing) for name, existing in parts if name != key] + [(key, value)]


def _bounded_query_url(parsed, parts):
    """Encode the final query incrementally under the existing URL limit."""
    base = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, '', parsed.fragment))
    size = len(base.encode('utf-8')) + (1 if parts else 0)
    encoded_parts = []
    for key, value in parts:
        # Percent encoding never produces fewer bytes than source characters.
        # This avoids encoding a single arbitrarily large mapped value first.
        if len(key) > MAX_HTTP_URL_BYTES or len(value) > MAX_HTTP_URL_BYTES:
            raise ConnectorExecutionError(f"http connector request URL exceeds {MAX_HTTP_URL_BYTES} bytes")
        try:
            encoded = urlencode([(key, value)], doseq=True)
        except UnicodeError:
            raise ConnectorExecutionError("http connector query input mapping must be valid UTF-8") from None
        size += len(encoded) + (1 if encoded_parts else 0)
        if size > MAX_HTTP_URL_BYTES:
            raise ConnectorExecutionError(f"http connector request URL exceeds {MAX_HTTP_URL_BYTES} bytes")
        encoded_parts.append(encoded)
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, '&'.join(encoded_parts), parsed.fragment))


def _normalize_input_mapping(input_mapping: object) -> List[Dict[str, Any]]:
    if not isinstance(input_mapping, list):
        raise ConnectorExecutionError("connector.request.input_mapping must be a list")
    normalized = []
    for index, mapping in enumerate(input_mapping):
        if not isinstance(mapping, dict):
            raise ConnectorExecutionError(f"connector.request.input_mapping[{index}] must be an object")
        source = str(mapping.get("from") or "")
        target = str(mapping.get("to") or "")
        if source == "/input/" or not source.startswith("/input/"):
            raise ConnectorExecutionError(f"connector.request.input_mapping[{index}].from must start with /input/")
        if target.startswith("/body/") and target != "/body/":
            target_kind = "body"
            query_key = ""
        elif target.startswith("/query/"):
            query_tokens = _json_pointer_tokens(target)
            if len(query_tokens) != 2 or not query_tokens[1]:
                raise ConnectorExecutionError(
                    f"connector.request.input_mapping[{index}].to must be /query/<name>"
                )
            target_kind = "query"
            query_key = query_tokens[1]
        else:
            raise ConnectorExecutionError(
                f"connector.request.input_mapping[{index}].to must start with /body/ or /query/"
            )
        required = mapping.get("required", True)
        if not isinstance(required, bool):
            raise ConnectorExecutionError(f"connector.request.input_mapping[{index}].required must be a boolean")
        normalized.append(
            {
                "from": source,
                "to": target,
                "required": required,
                "target_kind": target_kind,
                "query_key": query_key,
            }
        )
    return normalized


def _query_string_value(value: object) -> str:
    """Convert one input value to a deterministic scalar query parameter."""

    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            encoded = json.dumps(value, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError, OverflowError):
            encoded = None
        if encoded is not None:
            return encoded
    raise ConnectorExecutionError(
        "http connector query input mapping value must be a string, number, or boolean"
    )


_MISSING = object()


def _plain_unaliased_json_tree(value):
    """Identify JSON trees without Python-only alias or subclass semantics."""
    pending, seen = [value], set()
    while pending:
        current = pending.pop()
        if type(current) in (dict, list):
            identity = id(current)
            if identity in seen:
                return False
            seen.add(identity)
            if type(current) is dict:
                if any(type(key) is not str for key in current):
                    return False
                pending.extend(current.values())
            else:
                pending.extend(current)
        elif current is not None and type(current) not in (str, int, float, bool):
            return False
    return True


class _BodyMappingOverlay:
    """Copy-on-write view used to size a body before copying mapped values."""

    def __init__(self, base):
        self.base = base
        self.changes = {}
        self.invalid_token = None

    def set(self, tokens, value):
        current = self
        for token in tokens[:-1]:
            existing = current.changes.get(token, _MISSING)
            if existing is _MISSING:
                existing = current.base.get(token)
            if existing is None:
                existing = _BodyMappingOverlay({})
            elif isinstance(existing, dict):
                existing = _BodyMappingOverlay(existing)
            elif not isinstance(existing, _BodyMappingOverlay):
                self.invalid_token = token
                return False
            current.changes[token] = existing
            current = existing
        current.changes[tokens[-1]] = value
        return True

    def items(self):
        for key, value in self.base.items():
            yield key, self.changes.get(key, value)
        for key, value in self.changes.items():
            if key not in self.base:
                yield key, value


def _body_overlay_json_chunks(overlay):
    """Emit runtime-compatible JSON without materializing the mapped body."""
    stack = [[iter(overlay.items()), True]]
    yield '{'
    while stack:
        try:
            key, value = next(stack[-1][0])
        except StopIteration:
            stack.pop()
            yield '}'
            continue
        if not stack[-1][1]:
            yield ', '
        stack[-1][1] = False
        # json.dumps permits numeric, boolean and null keys by converting them
        # to JSON strings. Keep direct Python connector calls compatible too.
        yield (json.dumps(key, ensure_ascii=False) if isinstance(key, str)
               else json.dumps({key: None}, ensure_ascii=False)[1:-7])
        yield ': '
        if isinstance(value, _BodyMappingOverlay):
            yield '{'
            stack.append([iter(value.items()), True])
        else:
            yield json.dumps(value, ensure_ascii=False)


def _materialize_body_overlay(overlay):
    """Copy only final values after the bounded JSON size check succeeds."""
    result = {}
    stack = [(result, iter(overlay.items()))]
    while stack:
        target, items = stack[-1]
        try:
            key, value = next(items)
        except StopIteration:
            stack.pop()
            continue
        if isinstance(value, _BodyMappingOverlay):
            child = {}
            target[key] = child
            stack.append((child, iter(value.items())))
        else:
            target[key] = copy.deepcopy(value)
    return result


def _json_pointer_get(root: object, pointer: str):
    current = root
    for token in _json_pointer_tokens(pointer):
        if isinstance(current, dict):
            if token not in current:
                return _MISSING
            current = current[token]
            continue
        if isinstance(current, list):
            index = bounded_array_index(token, len(current))
            if index is None:
                return _MISSING
            current = current[index]
            continue
        return _MISSING
    return current


def _json_pointer_set_body(body: Dict[str, Any], pointer: str, value: object) -> None:
    tokens = _json_pointer_tokens(pointer)
    if not tokens or tokens[0] != "body" or len(tokens) < 2:
        raise ConnectorExecutionError("input mapping target must start with /body/")
    current = body
    for token in tokens[1:-1]:
        existing = current.get(token)
        if existing is None:
            existing = {}
            current[token] = existing
        if not isinstance(existing, dict):
            raise ConnectorExecutionError(f"input mapping target parent is not an object: /body/{token}")
        current = existing
    current[tokens[-1]] = value


def _json_pointer_tokens(pointer: str) -> List[str]:
    return [part.replace("~1", "/").replace("~0", "~") for part in pointer.split("/")[1:]]


def _input_key(source: str) -> str:
    tokens = _json_pointer_tokens(source)
    if len(tokens) >= 2 and tokens[0] == "input":
        return tokens[1]
    return ""


def _timeout_seconds(value: object) -> float:
    if isinstance(value, (int, float)) and value > 0:
        return float(value) / 1000
    return 5.0


class _HttpRequestBodyTooLarge(ConnectorExecutionError):
    def __init__(self):
        super().__init__(f"http connector request body exceeds {MAX_HTTP_PAYLOAD_BYTES} bytes")




def _validated_http_request_host(url: str) -> str:
    """Validate the host that urllib will hand to the transport, without I/O."""
    try:
        # Request unquotes the authority. The connection constructor then
        # splits the port and validates the host without opening a socket.
        authority = urllib.request.Request(url).host
        connection = http.client.HTTPConnection(authority)
        if not connection.host or not 0 <= connection.port <= 65535:
            raise ValueError
        if not connection.host.isascii():
            connection.host.encode("idna")
    except (http.client.InvalidURL, TypeError, ValueError):
        raise ConnectorExecutionError("http connector request metadata is invalid") from None
    return authority


def _http_wire_header_error(
    headers: Dict[str, str], request_host: str, pending_names: Iterable[str] = (),
) -> Optional[str]:
    """Return the failing field, deferring values supplied by unresolved handles."""
    pending = dict.fromkeys(pending_names)
    projected = {**headers, **pending} if pending else headers
    # Credential writes replace exact keys first. urllib.Request then folds
    # each name in order; a later differently cased key can still win.
    effective = {name.capitalize(): value for name, value in projected.items()}
    # The direct urllib handler inserts Host if absent, and always replaces
    # Connection with a fixed ASCII value.
    if "Host" not in effective:
        try:
            request_host.encode("latin-1")
        except UnicodeEncodeError:
            return "url"
    effective.pop("Connection", None)
    try:
        for value in effective.values():
            if value is not None:
                value.encode("latin-1")
    except UnicodeEncodeError:
        return "headers"
    return None


def _bounded_query_url(parsed, parts):
    """Encode the final query incrementally under the existing URL limit."""
    base = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, '', parsed.fragment))
    size = len(base.encode('utf-8')) + (1 if parts else 0)
    encoded_parts: List[str] = []
    for key, value in parts:
        # Percent encoding never produces fewer bytes than source characters.
        # This avoids encoding a single arbitrarily large mapped value first.
        if len(key) > MAX_HTTP_URL_BYTES or len(value) > MAX_HTTP_URL_BYTES:
            raise ConnectorExecutionError(f"http connector request URL exceeds {MAX_HTTP_URL_BYTES} bytes")
        try:
            encoded = urlencode([(key, value)], doseq=True)
        except UnicodeError:
            raise ConnectorExecutionError("http connector query input mapping must be valid UTF-8") from None
        size += len(encoded) + (1 if encoded_parts else 0)
        if size > MAX_HTTP_URL_BYTES:
            raise ConnectorExecutionError(f"http connector request URL exceeds {MAX_HTTP_URL_BYTES} bytes")
        encoded_parts.append(encoded)
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, '&'.join(encoded_parts), parsed.fragment))


def _plain_unaliased_json_tree(value):
    """Identify JSON trees without Python-only alias or subclass semantics."""
    pending, seen = [value], set()
    while pending:
        current = pending.pop()
        if type(current) in (dict, list):
            identity = id(current)
            if identity in seen:
                return False
            seen.add(identity)
            if type(current) is dict:
                if any(type(key) is not str for key in current):
                    return False
                pending.extend(current.values())
            else:
                pending.extend(current)
        elif current is not None and type(current) not in (str, int, float, bool):
            return False
    return True


class _BodyMappingOverlay:
    """Copy-on-write view used to size a body before copying mapped values."""

    def __init__(self, base):
        self.base = base
        self.changes = {}
        self.invalid_token = None

    def set(self, tokens, value):
        current = self
        for token in tokens[:-1]:
            existing = current.changes.get(token, _MISSING)
            if existing is _MISSING:
                existing = current.base.get(token)
            if existing is None:
                existing = _BodyMappingOverlay({})
            elif isinstance(existing, dict):
                existing = _BodyMappingOverlay(existing)
            elif not isinstance(existing, _BodyMappingOverlay):
                self.invalid_token = token
                return False
            current.changes[token] = existing
            current = existing
        current.changes[tokens[-1]] = value
        return True

    def items(self):
        for key, value in self.base.items():
            yield key, self.changes.get(key, value)
        for key, value in self.changes.items():
            if key not in self.base:
                yield key, value


def _body_overlay_json_chunks(overlay):
    """Emit runtime-compatible JSON without materializing the mapped body."""
    stack = [[iter(overlay.items()), True]]
    yield '{'
    while stack:
        try:
            key, value = next(stack[-1][0])
        except StopIteration:
            stack.pop()
            yield '}'
            continue
        if not stack[-1][1]:
            yield ', '
        stack[-1][1] = False
        # json.dumps permits numeric, boolean and null keys by converting them
        # to JSON strings. Keep direct Python connector calls compatible too.
        yield (json.dumps(key, ensure_ascii=False) if isinstance(key, str)
               else json.dumps({key: None}, ensure_ascii=False)[1:-7])
        yield ': '
        if isinstance(value, _BodyMappingOverlay):
            yield '{'
            stack.append([iter(value.items()), True])
        else:
            yield json.dumps(value, ensure_ascii=False)


def _materialize_body_overlay(overlay):
    """Copy only final values after the bounded JSON size check succeeds."""
    result: Dict[str, Any] = {}
    stack = [(result, iter(overlay.items()))]
    while stack:
        target, items = stack[-1]
        try:
            key, value = next(items)
        except StopIteration:
            stack.pop()
            continue
        if isinstance(value, _BodyMappingOverlay):
            child: Dict[str, Any] = {}
            target[key] = child
            stack.append((child, iter(value.items())))
        else:
            target[key] = copy.deepcopy(value)
    return result


def _replace_query_parameter(parts, key, value):
    return [(name, existing) for name, existing in parts if name != key] + [(key, value)]


def _normalize_http_credentials(credentials: object) -> List[Tuple[str, str, object]]:
    if credentials in (None, []):
        return []
    if not isinstance(credentials, list):
        raise ConnectorExecutionError("connector.credentials must be a list")

    # Validate every descriptor before resolving any handle. Providers may
    # contact external token services, so a later malformed descriptor must
    # not trigger an earlier credential lookup.
    normalized = []
    for index, credential in enumerate(credentials):
        if not isinstance(credential, dict):
            raise ConnectorExecutionError(f"connector.credentials[{index}] must be an object")
        target = str(credential.get("target") or "")
        if target != "header":
            raise ConnectorExecutionError(f"connector.credentials[{index}].target must be header")
        name = str(credential.get("name") or "")
        if not name:
            raise ConnectorExecutionError(f"connector.credentials[{index}].name is required")
        handle = str(credential.get("handle") or "")
        if not handle:
            raise ConnectorExecutionError(f"connector.credentials[{index}].handle is required")
        if not _is_http_token(name):
            raise ConnectorExecutionError("http connector request headers contain invalid characters")
        normalized.append((name, handle, credential.get("prefix", "") or ""))
    return normalized
