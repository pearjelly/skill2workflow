"""Attach the published JSON Schema response contracts to their HTTP operations."""
import re
from typing import get_args

from ..domain import audit, explanation_page, inventory, mutations, operations, resources, reviews, run_detail, snapshot
from ..service_routes import ENDPOINTS, MAX_WAIT_MS
from ..service_routes.pagination import PAGED_ROUTES
from ..domain.requests import REQUESTS, OPERATIONS


def published_name(model):
    version, = get_args(model.model_fields["schema_version"].annotation)
    return version.removeprefix("skill2workflow-")


PUBLISHED_MODELS = (*audit.MODELS, *explanation_page.MODELS, *inventory.MODELS, *mutations.MODELS,
                    *operations.MODELS, *reviews.MODELS, *run_detail.MODELS, snapshot.LiveSnapshot)

# A request profile may select one of several published representations.
_RESPONSES = {
    **{resource.operation: (resource.model,) for resource in resources.DISCOVERY},
    **{op: resource.responses for op, resource in OPERATIONS.items()},
    "draft_input_preflight": OPERATIONS["workflow_preflight"].responses,
    "workspace_readiness": (operations.WorkspaceReadiness, operations.WorkspaceDispatchReadiness),
    "trigger_run_review": (run_detail.TriggerRunReview,),
    "all_audit_consistency": (audit.RunAuditReport, audit.RunAuditPage, audit.RunAuditSummary),
    "audit_consistency": (audit.RunAuditReport,),
    "run_detail": (
        run_detail.ExecutionDetail, run_detail.RunDetail, run_detail.ExplainedEventPage, run_detail.RunEventPage, run_detail.ApprovalOutcome),
    "recurring_schedule_create": (mutations.ScheduleCreate,),
    "recurring_schedule_patch": (mutations.SchedulePatch,),
    "recurring_schedule_update": (mutations.ScheduleUpdate,),
    "recurring_schedule_delete": (mutations.ScheduleDelete,),
    "recurring_schedule_enable": (mutations.ScheduleAction,),
    "recurring_schedule_disable": (mutations.ScheduleAction,),
    "record_dispatch_review": (mutations.DispatchReview,),
}


class ContractSchemas:
    def __init__(self, schemas):
        self.schemas = schemas

    def model_schema(self, model):
        generate = model.model_json_schema if hasattr(model, "model_json_schema") else model.json_schema
        schema = generate(ref_template="#/components/schemas/{model}")
        for name, definition in schema.pop("$defs", {}).items():
            if self.schemas.setdefault(name, definition) != definition:
                raise ValueError(f"conflicting OpenAPI component {name}")
        return schema

    def reference(self, model):
        name = "".join(part.capitalize() for part in re.split(r"[-.]", published_name(model)))
        if name not in self.schemas:
            self.schemas[name] = self.model_schema(model)
        return {"$ref": "#/components/schemas/" + name}


def _add_parameters(document):
    for operation, query in PAGED_ROUTES.items():
        path = ENDPOINTS[operation].path
        document["paths"][path]["get"].setdefault("parameters", []).extend(query.parameters())
    wait = {"name": "wait_ms", "in": "query", "required": False,
            "schema": {"type": "integer", "minimum": 0, "maximum": MAX_WAIT_MS}}
    prefer = {"name": "Prefer", "in": "header", "required": False, "schema": {"type": "string", "enum": ["respond-async"]}}
    key = {"name": "Idempotency-Key", "in": "header", "required": False, "schema": {"type": "string"},
           "description": "Binds a queued trigger to the first request using this key."}
    from ..service_routes import JOB_ROUTES
    durable = tuple(route.path for route in JOB_ROUTES.values())
    legacy = (ENDPOINTS["workflow_trigger"].path, ENDPOINTS["run_resume"].path)
    for path in (*durable, *legacy):
        fields = document["paths"][path]["post"].setdefault("parameters", [])
        fields.append(wait)
        if path in legacy:
            fields.append(prefer)
        if path in (durable[0], legacy[0]):
            fields.append(key)
    from ..control_plane import MAX_EXPECTED_WAITING_SEQUENCE
    from ..dashboard import MAX_RUN_DETAIL_EVENTS
    from ..run_event_page import DEFAULT_LIMIT
    detail_fields = {
        "detail_version": {"type": "string", "enum": ["0.1.0", "0.2.0"]},
        "event_page": {"type": "integer", "enum": [1, 2]},
        "limit": {"type": "integer", "minimum": 1, "maximum": MAX_RUN_DETAIL_EVENTS, "default": DEFAULT_LIMIT},
        "before_sequence": {"type": "integer", "minimum": 1, "maximum": MAX_EXPECTED_WAITING_SEQUENCE},
        "approval_outcome": {"type": "integer", "minimum": 1, "maximum": MAX_EXPECTED_WAITING_SEQUENCE},
    }
    document["paths"][ENDPOINTS["run_detail"].path]["get"]["parameters"].extend(
        {"name": name, "in": "query", "required": False, "schema": shape} for name, shape in detail_fields.items())


def published_contracts(document):
    _add_parameters(document)
    schemas = ContractSchemas(document["components"]["schemas"])
    for route, contract in REQUESTS.items():
        endpoint = ENDPOINTS[route]
        shape = schemas.model_schema(contract.adapter)
        document["paths"][endpoint.path][endpoint.method.lower()]["requestBody"] = {
            "required": contract.body_required, "content": {"application/json": {"schema": shape}}}
    for route, models in _RESPONSES.items():
        endpoint = ENDPOINTS[route]
        refs = [schemas.reference(model) for model in models]
        response = document["paths"][endpoint.path][endpoint.method.lower()]["responses"]["200"]
        response["content"]["application/json"]["schema"] = refs[0] if len(refs) == 1 else {"oneOf": refs}
    from .authoring import _DRAFT_MAPPING_MEDIA
    draft_content = document["paths"][ENDPOINTS["draft_input_preflight"].path]["post"]["responses"]["200"]["content"]
    draft_content[_DRAFT_MAPPING_MEDIA] = {"schema": schemas.model_schema(reviews.DraftMappingReview)}
    return document
