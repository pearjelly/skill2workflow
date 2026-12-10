"""Resource registry used for ASGI routes, telemetry and embedded request dispatch."""
import re
from dataclasses import dataclass
from urllib.parse import quote, unquote


MAX_WAIT_MS = 30_000


def run_identifier(value):
    value = str(value)
    if not value.startswith("run_") or len(value) > 128 or any(not (ch.isalnum() or ch in "_-") for ch in value):
        raise ValueError("run_id must be a safe run identifier")
    return value


def schedule_identifier(value, field="schedule_id"):
    value = str(value)
    if not value or len(value) > 128 or any(not (ch.isalnum() or ch in "-_.") for ch in value):
        raise ValueError(f"{field} must be a safe {field.removesuffix('_id')} identifier")
    return value


def workflow_identifier(value, field, *, strict=True):
    if (not isinstance(value, str) or not value or len(value) > 128
            or any(ord(ch) < 32 or ord(ch) == 127 or (strict and ch in "/?#") for ch in value)):
        raise ValueError(f"{field} must be a non-empty safe workflow identifier")
    return value


def _parameters(match, *, strict_workflow=False):
    """Decode only the fields declared by a matched public resource template."""
    from ..schedules import validate_recurring_schedule_update_operation_id
    values = []
    try:
        for field, raw in match.groupdict().items():
            if field == "run_id":
                value = run_identifier(raw)
            elif field == "operation_id":
                validate_recurring_schedule_update_operation_id(raw)
                value = raw
            elif field in {"schedule_id", "dispatch_id"}:
                value = schedule_identifier(unquote(raw, errors="strict"), field)
            else:
                value = unquote(raw, errors="strict" if strict_workflow else "replace")
                value = workflow_identifier(value, field, strict=strict_workflow)
            values.append(value)
    except ValueError:
        return None
    return tuple(values)


@dataclass(frozen=True)
class Route:
    method: str
    path: str
    name: str
    handler: str = ""
    mode: str = ""
    key: str = ""
    write_role: str = ""  # Workspace role for a state change. Admins can use every resource.
    viewer_post: bool = False  # Read-only POSTs available to all workspace roles.
    flag: tuple[str, bool] | None = None

    @property
    def operation(self):
        return self.key or self.name

    @property
    def fields(self):
        return tuple(re.findall(r"\{(\w+)\}", self.path))

    @property
    def pattern(self):
        return re.compile(re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", self.path))

    def arguments(self, match=None):
        if self.mode == "trigger_lookup":
            args = (_parameters(match, strict_workflow=True) if match else None,)
        elif match is None or self.name == "workflow_trigger":
            args = ("",) if self.mode == "all" else ()
        else:
            args = _parameters(match)
            if args is None:
                return None
            if "workflow_id" in match.groupdict():
                args = (args,)
        return args, {self.flag[0]: self.flag[1]} if self.flag else {}


ROUTES = [
    Route("GET", "/healthz", "health"),
    Route("GET", "/readyz", "readiness", "ready"),
    Route("GET", "/metrics", "metrics"),
    Route("GET", "/api/v1/control-snapshot", "control_snapshot"),
    Route("GET", "/api/v1/workflow-artifacts", "workflow_artifact_report"),
    Route("GET", "/api/v1/backup-readiness", "backup_readiness"),
    Route("GET", "/api/v1/backup-inventory", "backup_inventory"),
    Route("GET", "/api/v1/backup-inventory-pages", "backup_inventory_page"),
    Route("POST", "/api/v1/backup-retention-plan", "backup_retention_plan"),
    Route("POST", "/api/v1/retention-readiness", "retention_readiness"),
    Route("GET", "/api/v1/operational-readiness", "operational_readiness"),
    Route("POST", "/api/v1/operational-readiness", "operational_readiness", flag=("check_workspace", True), key="workspace_readiness"),
    Route("GET", "/api/v1/audit-integrity", "audit_integrity"),
    Route("GET", "/api/v1/runtime-info", "runtime_info"),
    Route("GET", "/api/v1/workflows", "workflow_inventory"),
    Route("POST", "/api/v1/workflow-release-preflights", "workflow_release_preflight", viewer_post=True),
    Route("POST", "/api/v1/workflow-release-target-reviews", "workflow_release_target_review", viewer_post=True),
    Route("POST", "/api/v1/workflow-releases", "workflow_release", write_role="admin"),
    Route("POST", "/api/v1/workflow-promotions", "workflow_promotion", write_role="admin"),
    Route("POST", "/api/v1/workflow-deprecations", "workflow_deprecation", write_role="admin"),
    Route("GET", "/api/v1/audit-consistency", "audit_consistency", mode="all", key="all_audit_consistency"),
    Route("GET", "/api/v1/support-bundle", "support_bundle"),
    Route("GET", "/runs", "run_list"),
    Route("GET", "/api/v1/runs", "run_page"),
    Route("GET", "/api/v1/audit-events", "audit_event_list", "audit_event_page"),
    Route("GET", "/api/v1/recurring-schedules", "recurring_schedule_list"),
    Route("POST", "/api/v1/recurring-schedules", "recurring_schedule_create", write_role="admin"),
    Route("GET", "/api/v1/recurring-schedule-dispatches", "recurring_schedule_dispatch_list", mode="all", key="all_dispatches"),
    Route("GET", "/api/v1/recurring-schedule-dispatch-pages", "recurring_schedule_dispatch_page", mode="all", key="all_dispatch_pages"),
    Route("GET", "/api/v1/recurring-schedule-update-receipts/{operation_id}", "recurring_schedule_update_receipt"),
    Route("GET", "/api/v1/recurring-schedules/{schedule_id}", "recurring_schedule_edit_state"),
    Route("GET", "/api/v1/workflow-explanations/{workflow_id}/{version}", "workflow_explanation"),
    Route("POST", "/api/v1/workflow-preflights/{workflow_id}/{version}", "workflow_preflight", viewer_post=True),
    Route("GET", "/api/v1/workflow-diffs/{workflow_id}/{from_version}/{to_version}", "workflow_diff"),
    Route("PATCH", "/api/v1/recurring-schedules/{schedule_id}", "recurring_schedule_patch", write_role="admin"),
    Route("PUT", "/api/v1/recurring-schedules/{schedule_id}", "recurring_schedule_update", write_role="admin"),
    Route("DELETE", "/api/v1/recurring-schedules/{schedule_id}", "recurring_schedule_delete", write_role="admin"),
    *[Route("POST", "/api/v1/recurring-schedules/{schedule_id}/" + action, "recurring_schedule_action", flag=("enabled", action == "enable"), key="recurring_schedule_" + action, write_role="operator") for action in ("enable", "disable")],
    *[Route(method, "/api/v1/recurring-schedule-dispatches/{dispatch_id}/review", "recurring_schedule_dispatch_review", flag=("write", method == "POST"),
            key="record_dispatch_review" if method == "POST" else "read_dispatch_review",
            write_role="admin" if method == "POST" else "") for method in ("GET", "POST")],
    Route("GET", "/api/v1/recurring-schedules/{schedule_id}/dispatches", "recurring_schedule_dispatch_list"),
    Route("GET", "/api/v1/recurring-schedules/{schedule_id}/dispatch-pages", "recurring_schedule_dispatch_page"),
    Route("GET", "/api/v1/recurring-schedule-dispatches/{dispatch_id}/run", "recurring_schedule_dispatch_run_review",
          "recurring_dispatch_run_review", mode="dispatch_run"),
    Route("GET", "/api/v1/audit-consistency/{run_id}", "audit_consistency"),
    Route("GET", "/runs/{run_id}", "run_detail"),
    Route("POST", "/runs/{run_id}/resume", "run_resume", "resume", write_role="approver"),
    Route("POST", "/runs/{run_id}/cancel", "run_cancel", "cancel", write_role="operator"),
    Route("POST", "/webhooks/{workflow_id}/{version}", "workflow_trigger", "webhook", write_role="operator"),
    Route("POST", "/api/v1/trigger-receipts/{workflow_id}/{version}", "trigger_receipt", "trigger_lookup", mode="trigger_lookup", flag=("find_run", False)),
    Route("POST", "/api/v1/trigger-run-reviews/{workflow_id}/{version}", "trigger_run_review", "trigger_lookup", mode="trigger_lookup", flag=("find_run", True)),
]
JOB_ROUTES = {
    "trigger": Route("POST", "/api/v1/triggers/{workflow_id}/{version}", "workflow_trigger", key="submit_trigger", write_role="operator"),
    "resume": Route("POST", "/api/v1/runs/{run_id}/resume", "run_resume", key="submit_resume", write_role="approver"),
    "signal": Route("POST", "/api/v1/runs/{run_id}/signals", "run_signal", key="submit_signal", write_role="operator"),
    "checkpoint": Route("POST", "/api/v1/runs/{run_id}/resume-from-checkpoint", "run_checkpoint", key="submit_checkpoint", write_role="operator"),
}
NATIVE_READ_PATHS = {
    "workspace_access": "/api/v1/workspace-access",
    "run_approval": "/api/v1/runs/{run_id}/approval",
    "run_vote": "/api/v1/runs/{run_id}/approval-votes/{waiting_sequence}",
    "run_event_stream": "/api/v1/runs/{run_id}/events/stream",
    "workflow_definition": "/api/v1/workflow-definitions/{workflow_id}/{version}",
    "job_detail": "/api/v1/jobs/{job_id}",
}
_AUTHORING = (
    Route("POST", "/api/v1/graph-exports", "graph_export", "_export_graph", mode="authoring", viewer_post=True),
    Route("POST", "/api/v1/graph-imports", "graph_import", "_import_graph", mode="authoring", viewer_post=True),
    Route("POST", "/api/v1/skill-compiles", "skill_compile", "_serve_local_skill_compile", mode="authoring", viewer_post=True),
    Route("POST", "/api/v1/draft-input-preflights", "draft_input_preflight", "_serve_draft_input_preflight", mode="authoring", viewer_post=True),
    Route("POST", "/api/v1/workflow-validations", "workflow_validation", "_serve_local_workflow_validation", mode="authoring", viewer_post=True),
)
DISPATCH_ROUTES = (*ROUTES, *_AUTHORING)
_NATIVE = {route.operation: route for route in JOB_ROUTES.values()}
_NATIVE.update({name: Route("GET", path, name) for name, path in NATIVE_READ_PATHS.items()})
ENDPOINTS = {route.operation: route for route in DISPATCH_ROUTES} | _NATIVE


MUTATING_ROUTE_LABELS = frozenset(route.name for route in ENDPOINTS.values() if route.write_role)
# Only historical operator reads and actual state changes have durable ingress audit labels.
INGRESS_AUDIT_LABELS = MUTATING_ROUTE_LABELS | {"run_list", "run_page", "run_detail"}


def url_for(operation, /, **parameters):
    """Render the registered wire path, quoting each dynamic segment once."""
    route = ENDPOINTS[operation]
    if parameters.keys() != set(route.fields):
        raise ValueError(f"incorrect path parameters for {operation}")
    return route.path.format_map({key: quote(str(value), safe="") for key, value in parameters.items()})


AUTHORING_ROUTES = {route.path: route.handler for route in _AUTHORING}
HTTP_ROUTE_LABELS = tuple(sorted({route.name for route in ENDPOINTS.values()} | {"unknown"}))
# Dynamic resources have one literal family prefix, followed by path parameters.
_FAMILY = re.compile(r"(?:/api/v1)?/[^/]+")
_EXACT = {(r.method, r.path): r for r in ENDPOINTS.values() if not r.fields}
_FAMILIES = {}
for _route in ENDPOINTS.values():
    if _route.fields:
        _FAMILIES.setdefault(_route.path.partition("/{")[0], []).append((_route, _route.pattern))


@dataclass(frozen=True)
class RequestRoute:
    """The template governs access even when its legacy handler rejects a path argument."""

    label: str
    template: Route | None = None
    arguments: tuple | None = None

    def permits(self, role, method):
        if role == "admin" or method in ("GET", "HEAD"):
            return True
        route = self.template
        return bool(route and route.method == method and (route.viewer_post or route.write_role == role))


def match_route(method, path):
    fallback = "workflow_trigger" if path.startswith("/webhooks/") else "unknown"
    route = _EXACT.get((method, path))
    match = None
    if route is None:
        family = _FAMILY.match(path)
        for route, pattern in _FAMILIES.get(family[0] if family else "", ()):
            if route.method == method or route.mode in ("dispatch_run", "trigger_lookup"):
                match = pattern.fullmatch(path)
                if match or route.mode == "trigger_lookup":
                    break
        else:
            return RequestRoute(fallback)
    if route.operation in _NATIVE:
        return RequestRoute(route.name, route)
    arguments = route.arguments(match)
    valid = arguments is not None and (route.mode != "trigger_lookup" or arguments[0][0] is not None)
    return RequestRoute(route.name if valid and route.method == method else fallback, route, arguments)


def resolve(method, path):
    match = match_route(method, path)
    return (match.template, match.arguments) if match.arguments is not None else (None, None)


def route_name(method, path):
    return match_route(method, path).label


def request_route(scope, path=None):
    """Bind each distinct wire or decoded path once during this request."""
    path = scope["path"] if path is None else path
    cache = scope.setdefault("skill2workflow_routes", {})
    if path not in cache:
        cache[path] = match_route(scope["method"], path)
    return cache[path]
