"""Shared source-free authoring projections for the service and installed workspace."""
import json
import re

from .._json_values import reject_constant, request_json_object
from ..artifact_io import MAX_WORKFLOW_ARTIFACT_BYTES
from ..compiler import compile_ir_to_workflow, summarize_skill_compile, validate_workflow_structured
from ..domain.requests import MAX_GRAPH_DOCUMENT_BYTES, REQUESTS
from ..frontmatter import skill_compile_diagnostic
from ..parser import parse_skill_text
from ..service_routes import AUTHORING_ROUTES as AUTHORING_ROUTES
from ..preflight import MAX_WORKFLOW_PREFLIGHT_BYTES, build_workflow_preflight
from ..triggers import normalize_trigger_input
from .transport import bounded_json

_SKILL_COMPILE_MAX_RESPONSE_BYTES = MAX_WORKFLOW_ARTIFACT_BYTES
_LOCAL_WORKFLOW_VALIDATION_SCHEMA_VERSION = "skill2workflow-local-workflow-validation-0.1.0"
_LOCAL_WORKFLOW_VALIDATION_MAX_RESPONSE_BYTES = 32 * 1024
_LOCAL_WORKFLOW_VALIDATION_MAX_ERRORS = 100
_LOCAL_WORKFLOW_VALIDATION_CODE_PATTERN = re.compile(r"^[a-z0-9_]{1,64}$")
_DRAFT_MAPPING_MEDIA = "application/vnd.skill2workflow.draft-mapping-review.v1+json"


def _local_workflow_validation_error(error: object) -> dict:
    """Return one fixed, value-free compiler validation finding."""

    if not isinstance(error, dict):
        return {"code": "workflow_invalid"}
    code = error.get("code")
    finding = {
        "code": (
            code
            if isinstance(code, str)
            and _LOCAL_WORKFLOW_VALIDATION_CODE_PATTERN.fullmatch(code)
            else "workflow_invalid"
        )
    }
    path = error.get("path")
    if (
        isinstance(path, list)
        and len(path) >= 2
        and path[0] == "nodes"
        and isinstance(path[1], int)
        and not isinstance(path[1], bool)
        and 0 <= path[1] <= 100_000
    ):
        finding["node_index"] = path[1]
    return finding


class AuthoringRoutes:
    """Local, bounded operations on unpublished workflow candidates."""

    def _read_authoring_request(self, operation, malformed, too_large):
        contract = REQUESTS[operation]
        lengths = self.headers.get_all("Content-Length", [])
        try:
            if self.headers.get("Transfer-Encoding") or len(lengths) != 1:
                raise ValueError
            size = int(lengths[0])
            if size < 0:
                raise ValueError
            if size > contract.byte_limit:
                self._write_json(413, {"error": too_large})
                return None
            body = self.rfile.read(size)
            if len(body) != size:
                raise ValueError
            payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object, parse_constant=reject_constant)
            return contract.parse(payload, malformed)
        except (ValueError, RecursionError):
            self._write_json(400, {"error": malformed})
            return None

    def _graph_document(self, *, exporting):
        from ..editor_exports import import_editor_graph
        from ..visualizer import workflow_to_litegraph

        operation = "graph_export" if exporting else "graph_import"
        payload = self._read_authoring_request(operation, "graph document rejected", "graph document too large")
        if payload is None:
            return
        try:
            if exporting:
                workflow = payload["workflow"]
                if validate_workflow_structured(workflow):
                    raise ValueError
                result = {"graph": workflow_to_litegraph(workflow)}
            else:
                graph = payload.graph
                workflow = graph["extra"]["source_workflow"]
                if validate_workflow_structured(workflow):
                    raise ValueError
                result = {"workflow": import_editor_graph(graph, workflow)}
            body = json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
            if len(body) > MAX_GRAPH_DOCUMENT_BYTES:
                raise ValueError
        except (TypeError, ValueError, KeyError, IndexError, RecursionError, OverflowError, AttributeError):
            self._write_json(400, {"error": "graph document rejected"})
            return
        self._write_json(200, body)

    def _export_graph(self):
        self._graph_document(exporting=True)

    def _import_graph(self):
        self._graph_document(exporting=False)

    def _serve_local_skill_compile(self):
        payload = self._read_authoring_request("skill_compile", "skill compile body is malformed",
                                               "skill compile body is too large")
        if payload is None:
            return
        try:
            ir = parse_skill_text(payload["skill_markdown"], source_path="SKILL.md")
            workflow = compile_ir_to_workflow(ir)
            if validate_workflow_structured(workflow):
                raise ValueError("compiled workflow is invalid")
            response_body = bounded_json({"workflow": workflow, "review": summarize_skill_compile(ir, workflow)},
                                         _SKILL_COMPILE_MAX_RESPONSE_BYTES, "compiled workflow is too large", compact=True)
        except (TypeError, ValueError, UnicodeEncodeError) as error:
            rejected = {"error": "skill compile rejected"}
            if payload.get('diagnostics') is True:
                rejected['diagnostic'] = skill_compile_diagnostic(
                    error, version=payload.get('diagnostic_version'))
            self._write_json(400, rejected)
            return
        self._write_json(200, response_body, content_type="application/json")

    def _serve_draft_input_preflight(self):
        rejected = {"error": "draft input preflight rejected"}
        payload = self._read_authoring_request("draft_input_preflight", rejected["error"],
                                       "draft input preflight body is too large")
        if payload is None:
            return
        try:
            workflow = payload['workflow']
            encoded = json.dumps(workflow, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')
            if len(encoded) > MAX_WORKFLOW_ARTIFACT_BYTES:
                raise ValueError("workflow too large")
            supplied = normalize_trigger_input(payload.get('input', {}))
            json.dumps(supplied, ensure_ascii=False, allow_nan=False)
            accepts = (part.strip().lower() for value in self.headers.get_all('Accept', []) for part in value.split(','))
            indices = [] if 'report_version' in payload and _DRAFT_MAPPING_MEDIA in accepts else None
            report = build_workflow_preflight(workflow, supplied, input_present='input' in payload,
                                              http_mapping_checks=payload.get('report_version') == '0.2.0',
                                              http_request_checks=payload.get('report_version') == '0.3.0',
                                              mapping_indices=indices)
            response = json.dumps(report, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')
            if len(response) > MAX_WORKFLOW_PREFLIGHT_BYTES:
                raise ValueError("report too large")
            if indices is not None:
                # At most 64 integers (0..1999) or null, plus fixed JSON framing.
                response = b'{"report":' + response + b',"mapping_indices":' + json.dumps(
                    indices, separators=(',', ':')).encode('ascii') + b'}'
                if len(response) > MAX_WORKFLOW_PREFLIGHT_BYTES + 512:
                    raise ValueError("mapping review too large")
        except (ValueError, TypeError, UnicodeError, OverflowError, RecursionError):
            self._write_json(400, rejected)
            return
        self._write_json(200, response, content_type=_DRAFT_MAPPING_MEDIA if indices is not None else "application/json")

    def _serve_local_workflow_validation(self):
        payload = self._read_authoring_request("workflow_validation", "workflow validation body is malformed",
                                               "workflow validation body is too large")
        if payload is None:
            return
        try:
            errors = validate_workflow_structured(payload["workflow"])
            safe_errors = [
                _local_workflow_validation_error(error)
                for error in errors[:_LOCAL_WORKFLOW_VALIDATION_MAX_ERRORS]
            ]
            response_body = bounded_json(
                {
                    "schema_version": _LOCAL_WORKFLOW_VALIDATION_SCHEMA_VERSION,
                    "valid": not errors,
                    "error_count": len(errors),
                    "errors": safe_errors,
                    "truncated": len(errors) > len(safe_errors),
                },
                _LOCAL_WORKFLOW_VALIDATION_MAX_RESPONSE_BYTES, "workflow validation result is too large", compact=True,
            )
        except (TypeError, ValueError, OverflowError, RecursionError):
            self._write_json(400, {"error": "workflow validation rejected"})
            return
        self._write_json(200, response_body, content_type="application/json")



