"""Shared source-free authoring projections for the service and installed workspace."""
import json
import re

from .._json_values import request_json_object
from ..artifact_io import MAX_WORKFLOW_ARTIFACT_BYTES
from ..compiler import compile_ir_to_workflow, summarize_skill_compile, validate_workflow_structured
from ..frontmatter import skill_compile_diagnostic
from ..parser import MAX_SKILL_FILE_BYTES, parse_skill_text
from ..service_routes import AUTHORING_ROUTES as AUTHORING_ROUTES
from ..preflight import MAX_WORKFLOW_PREFLIGHT_BYTES, build_workflow_preflight
from ..triggers import MAX_TRIGGER_INPUT_BYTES, normalize_trigger_input

_MAX_GRAPH_DOCUMENT_BYTES = 8 * 1024 * 1024
_SKILL_COMPILE_MAX_REQUEST_BYTES = MAX_SKILL_FILE_BYTES + 1024
_SKILL_COMPILE_MAX_RESPONSE_BYTES = MAX_WORKFLOW_ARTIFACT_BYTES
_LOCAL_WORKFLOW_VALIDATION_SCHEMA_VERSION = "skill2workflow-local-workflow-validation-0.1.0"
_LOCAL_WORKFLOW_VALIDATION_MAX_REQUEST_BYTES = MAX_WORKFLOW_ARTIFACT_BYTES + 1024
_LOCAL_WORKFLOW_VALIDATION_MAX_RESPONSE_BYTES = 32 * 1024
_LOCAL_WORKFLOW_VALIDATION_MAX_ERRORS = 100
_LOCAL_WORKFLOW_VALIDATION_CODE_PATTERN = re.compile(r"^[a-z0-9_]{1,64}$")
_DRAFT_MAPPING_MEDIA = "application/vnd.skill2workflow.draft-mapping-review.v1+json"
_DRAFT_INPUT_PREFLIGHT_MAX_REQUEST_BYTES = MAX_WORKFLOW_ARTIFACT_BYTES + MAX_TRIGGER_INPUT_BYTES + 1024


def _reject_constant(_token):
    raise ValueError("nonfinite JSON")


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

    def _read_json_body(self, limit, malformed, too_large):
        lengths = self.headers.get_all("Content-Length", [])
        try:
            if self.headers.get("Transfer-Encoding") or len(lengths) != 1:
                raise ValueError
            size = int(lengths[0])
            if size < 0:
                raise ValueError
            if size > limit:
                self._write_json(413, {"error": too_large})
                return None
            body = self.rfile.read(size)
            if len(body) != size:
                raise ValueError
            payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object, parse_constant=_reject_constant)
            if not isinstance(payload, dict):
                raise ValueError
            return payload
        except (ValueError, RecursionError):
            self._write_json(400, {"error": malformed})
            return None

    def _graph_document(self, *, exporting):
        from ..editor_exports import verify_graph_wiring
        from ..visualizer import apply_litegraph_edits_to_workflow, workflow_to_litegraph

        payload = self._read_json_body(_MAX_GRAPH_DOCUMENT_BYTES, "graph document rejected", "graph document too large")
        if payload is None:
            return
        try:
            if exporting and set(payload) == {"workflow"}:
                workflow = payload["workflow"]
                if validate_workflow_structured(workflow):
                    raise ValueError
                result = {"graph": workflow_to_litegraph(workflow)}
            elif not exporting and set(payload) == {"graph"}:
                graph = payload["graph"]
                workflow = graph["extra"]["source_workflow"]
                if validate_workflow_structured(workflow):
                    raise ValueError
                verify_graph_wiring(graph, workflow)
                result = {"workflow": apply_litegraph_edits_to_workflow(workflow, graph, preserve_http_draft=True)}
            else:
                raise ValueError
            body = json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
            if len(body) > _MAX_GRAPH_DOCUMENT_BYTES:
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
        payload = self._read_json_body(_SKILL_COMPILE_MAX_REQUEST_BYTES,
                                       "skill compile body is malformed", "skill compile body is too large")
        if payload is None:
            return
        from ..domain.requests import COMPILE
        try:
            payload = COMPILE.parse(payload, "skill compile body is malformed")
        except ValueError:
            self._write_json(400, {"error": "skill compile body is malformed"})
            return
        try:
            ir = parse_skill_text(payload["skill_markdown"], source_path="SKILL.md")
            workflow = compile_ir_to_workflow(ir)
            if validate_workflow_structured(workflow):
                raise ValueError("compiled workflow is invalid")
            response_body = json.dumps(
                {
                    "workflow": workflow,
                    "review": summarize_skill_compile(ir, workflow),
                },
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
            if len(response_body) > _SKILL_COMPILE_MAX_RESPONSE_BYTES:
                raise ValueError("compiled workflow is too large")
        except (TypeError, ValueError, UnicodeEncodeError) as error:
            rejected = {"error": "skill compile rejected"}
            if payload.get('diagnostics') is True:
                rejected['diagnostic'] = skill_compile_diagnostic(
                    error, extended=payload.get('diagnostic_version') == '0.2.0',
                    http_extended=payload.get('diagnostic_version') == '0.3.0',
                    target_extended=payload.get('diagnostic_version') == '0.4.0',
                    comment_extended=payload.get('diagnostic_version') == '0.5.0',
                    number_extended=payload.get('diagnostic_version') == '0.6.0')
            self._write_json(400, rejected)
            return
        self._write_json(200, response_body, content_type="application/json")

    def _serve_draft_input_preflight(self):
        rejected = {"error": "draft input preflight rejected"}
        payload = self._read_json_body(_DRAFT_INPUT_PREFLIGHT_MAX_REQUEST_BYTES, rejected["error"],
                                       "draft input preflight body is too large")
        if payload is None:
            return
        try:
            from ..domain.requests import DRAFT_PREFLIGHT
            payload = DRAFT_PREFLIGHT.parse(payload, "invalid draft preflight envelope")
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
        payload = self._read_json_body(_LOCAL_WORKFLOW_VALIDATION_MAX_REQUEST_BYTES,
                                       "workflow validation body is malformed", "workflow validation body is too large")
        if payload is None:
            return
        from ..domain.requests import VALIDATE
        try:
            payload = VALIDATE.parse(payload, "workflow validation body is malformed")
        except ValueError:
            self._write_json(400, {"error": "workflow validation body is malformed"})
            return
        try:
            errors = validate_workflow_structured(payload["workflow"])
            safe_errors = [
                _local_workflow_validation_error(error)
                for error in errors[:_LOCAL_WORKFLOW_VALIDATION_MAX_ERRORS]
            ]
            response_body = json.dumps(
                {
                    "schema_version": _LOCAL_WORKFLOW_VALIDATION_SCHEMA_VERSION,
                    "valid": not errors,
                    "error_count": len(errors),
                    "errors": safe_errors,
                    "truncated": len(errors) > len(safe_errors),
                },
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
            if len(response_body) > _LOCAL_WORKFLOW_VALIDATION_MAX_RESPONSE_BYTES:
                raise ValueError("workflow validation result is too large")
        except (TypeError, ValueError, OverflowError, RecursionError):
            self._write_json(400, {"error": "workflow validation rejected"})
            return
        self._write_json(200, response_body, content_type="application/json")



