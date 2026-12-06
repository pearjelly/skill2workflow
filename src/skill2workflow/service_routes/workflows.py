"""Workflows HTTP resource handlers; transport policy stays in dispatch."""

from __future__ import annotations

from functools import wraps

from .. import service as service_module
from ..domain import requests, resources
from ..api.transport import admitted, bounded_json, projection, read_contract
from ..preflight import HttpMappingPreflightBudgetError, build_workflow_release_request_preflight


def release_operation(operation, *, audit=False, errors=()):
    """Apply the request contract and the publication endpoint's public diagnostics."""
    contract = requests.OPERATIONS[operation]
    label = contract.label

    def decorate(operation_handler):
        @admitted(ready=True, audit=operation if audit else None)
        @wraps(operation_handler)
        def handle(resource):
            try:
                payload = read_contract(resource, contract.request, label + " rejected")
                response = operation_handler(resource, payload)
                data = bounded_json(response, contract.byte_limit, label + " exceeds response limit")
            except service_module.WebhookError as error:
                resource._send_json(error.status_code, {"error": str(error)})
            except service_module.WorkflowCandidateMismatch as error:
                resource._send_json(412, {"error": str(error)})
            except (ValueError, TypeError, OverflowError, RecursionError) as error:
                reason = str(error).lower()
                code, message = next(((code, message) for match, code, message in errors if match in reason),
                                     (400, label + " rejected"))
                resource._send_json(code, {"error": message})
            except (OSError, service_module.sqlite3.Error):
                resource._send_json(503, {"error": label + " unavailable"})
            else:
                resource._send_bytes(200, data)
        return handle
    return decorate


_MISSING_VERSION = ("version not found", 404, "workflow version not found")


def _revision_projection(record, schema):
    fields = ("workflow_id", "version", "status", "checksum")
    return {"schema_version": schema, **{field: str(record.get(field, "")) for field in fields}}


class WorkflowRoutes:
    @admitted(empty='workflow artifact report request must not include a body')
    @projection(resources.ARTIFACTS)
    def _handle_workflow_artifact_report(self):
        """Serve a bounded, value-free workflow artifact report."""

        return service_module.build_workflow_artifact_report_from_control(
            self.runtime_service.control_plane,
            max_issues=service_module.MAX_REMOTE_WORKFLOW_ARTIFACT_REPORT_ISSUES,
        )

    @admitted(empty='workflow inventory request must not include a body')
    @projection(resources.WORKFLOWS)
    def _handle_workflow_inventory(self):
        """Serve bounded published-version metadata without workflow content."""

        return service_module.build_workflow_inventory_from_control(
            self.runtime_service.control_plane,
            max_items=service_module.MAX_WORKFLOW_INVENTORY_ITEMS,
        )

    @admitted(empty='workflow explanation request must not include a body')
    @projection(requests.OPERATIONS["workflow_explanation"], missing="workflow version not found")
    def _handle_workflow_explanation(self, parts):
        """Serve a bounded, side-effect-free explanation of one version."""

        from .pagination import ExplanationQuery
        from ..explanation_page import build_explanation_page, ExplanationChecksumMismatch, ExplanationPageRangeError
        try:
            paging = ExplanationQuery.parse(self.path)
        except ValueError:
            raise service_module.WebhookError("workflow explanation query is invalid") from None
        workflow = self.runtime_service.control_plane.get_workflow(*parts)
        try:
            return build_explanation_page(workflow, **paging) if paging else service_module.build_workflow_explanation(workflow)
        except ExplanationChecksumMismatch:
            raise service_module.WebhookError("workflow explanation checksum changed", status_code=409) from None
        except ExplanationPageRangeError:
            raise service_module.WebhookError("workflow explanation page is outside the graph") from None

    @admitted()
    @projection(requests.OPERATIONS["workflow_preflight"], missing="workflow version not found")
    def _handle_workflow_preflight(self, parts):
        """Serve a bounded trigger preflight without executing the workflow."""

        try:
            payload = read_contract(self, requests.INPUT_PREFLIGHT, "invalid workflow preflight request")
            input_present = "input" in payload
            if input_present:
                payload["input"] = service_module.normalize_preflight_input(payload["input"])
        except (ValueError, TypeError, OverflowError, RecursionError):
            raise service_module.WebhookError("workflow preflight request rejected") from None
        workflow_id, version = parts
        try:
            workflow, publication_status = self.runtime_service.control_plane.get_workflow_with_publication_status(
                workflow_id, version,
            )
            request_checks = payload.get("report_version") == "0.3.0"
            report = service_module.build_workflow_preflight(
                workflow,
                input_value=payload.get("input"),
                input_present=input_present,
                http_mapping_checks=payload.get("report_version") == "0.2.0",
                http_request_checks=request_checks,
                service_http_allowed_origins=self.runtime_service.connector_runtime.http_allowed_origins if request_checks else None,
            )
            report["workflow"]["status"] = publication_status
            return report
        except HttpMappingPreflightBudgetError:
            raise service_module.WebhookError("workflow preflight request rejected") from None

    @release_operation("workflow_release_preflight")
    def _handle_workflow_release_preflight(self, payload):
        if "report_version" in payload:
            return build_workflow_release_request_preflight(
                payload["workflow"], payload.get("input"), input_present="input" in payload,
                service_http_allowed_origins=self.runtime_service.connector_runtime.http_allowed_origins,
            )
        report = service_module.build_workflow_release_preflight(payload["workflow"])
        if report.get("schema_version") != service_module.WORKFLOW_RELEASE_PREFLIGHT_SCHEMA_VERSION:
            raise ValueError("invalid workflow release preflight version")
        return report

    @release_operation("workflow_release_target_review")
    def _handle_workflow_release_target_review(self, payload):
        workflow = payload["workflow"]
        identity = service_module.build_workflow_release_preflight(workflow)["workflow"]
        existing = next((item for item in self.runtime_service.control_plane.list_workflows()
                         if item.get("workflow_id") == identity["id"] and item.get("version") == identity["version"]), None)
        report = service_module.build_workflow_release_target_review(workflow, existing)
        if report.get("schema_version") != service_module.WORKFLOW_RELEASE_TARGET_REVIEW_SCHEMA_VERSION:
            raise ValueError("invalid workflow release target review version")
        return report

    @release_operation("workflow_release", audit=True,
                       errors=(("immutable", 409, "workflow version is immutable"),))
    def _handle_workflow_release(self, payload):
        record = self.runtime_service.control_plane.publish_workflow(**payload)
        return _revision_projection(record, service_module.WORKFLOW_RELEASE_SCHEMA_VERSION)

    @release_operation("workflow_promotion", audit=True,
                       errors=(("precondition failed", 409, "workflow alias precondition failed"), _MISSING_VERSION,
                               ("not published", 409, "workflow version is not published")))
    def _handle_workflow_promotion(self, payload):
        record = self.runtime_service.control_plane.promote_workflow(**payload)
        aliases = record.get("aliases")
        if not isinstance(aliases, list) or payload["alias"] not in aliases:
            raise ValueError("workflow promotion did not retain alias")
        return {**_revision_projection(record, service_module.WORKFLOW_PROMOTION_SCHEMA_VERSION),
                "alias": payload["alias"], "status": "promoted"}

    @release_operation("workflow_deprecation", audit=True,
                       errors=(("precondition failed", 409, "workflow deprecation conflict"), _MISSING_VERSION))
    def _handle_workflow_deprecation(self, payload):
        record = self.runtime_service.control_plane.deprecate_workflow(**payload)
        if record.get("status") != "deprecated":
            raise ValueError("workflow deprecation did not persist status")
        return _revision_projection(record, service_module.WORKFLOW_DEPRECATION_SCHEMA_VERSION)

    @admitted(empty="workflow diff request must not include a body")
    @projection(requests.OPERATIONS["workflow_diff"], missing="workflow version not found")
    def _handle_workflow_diff(self, parts):
        return self.runtime_service.control_plane.diff_workflow_versions(*parts)
