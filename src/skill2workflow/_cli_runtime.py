"""Load individual CLI operations while preserving the historical patchable bindings."""
from importlib import import_module
from types import SimpleNamespace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from . import (
        audit_evidence as audit_evidence,
        authoring_artifacts as authoring_artifacts,
        backup as backup,
        bundle_runs as bundle_runs,
        bundles as bundles,
        compiler as compiler,
        connectors as connectors,
        control_plane as control_plane,
        credentials as credentials,
        dashboard as dashboard,
        executor as executor,
        explain as explain,
        external_connectors as external_connectors,
        go_live as go_live,
        live_snapshot as live_snapshot,
        migration as migration,
        parser as parser,
        preflight as preflight,
        quickstart as quickstart,
        retention as retention,
        schedules as schedules,
        service as service,
        service_bootstrap as service_bootstrap,
        service_client as service_client,
        service_doctor as service_doctor,
        sqlite_lock_probe as sqlite_lock_probe,
        systemd_service as systemd_service,
        telemetry as telemetry,
        tenant_credentials as tenant_credentials,
        triggers as triggers,
        ui as ui,
        visualizer as visualizer,
        webhooks as webhooks,
        workflow_diff as workflow_diff,
    )


_OWNERS = {
    "audit_evidence": (
        "export_audit_evidence", "verify_audit_evidence_file",
    ),
    "authoring_artifacts": (
        "create_authoring_artifacts", "load_verified_authoring_workflow", "preflight_authoring_repair",
        "repair_authoring_artifacts", "verify_authoring_artifacts",
    ),
    "backup": (
        "build_backup_retention_plan", "create_state_backup", "list_state_backups", "restore_state_backup",
        "verify_state_backup",
    ),
    "bundle_runs": (
        "BUNDLE_RUN_SUMMARY_SCHEMA_VERSION", "_bundle_run_summary", "resume_reviewed_bundle",
    ),
    "bundles": (
        "diff_workflow_bundles", "diff_workflow_bundles_text", "create_workflow_bundle", "export_bundle_dsl",
        "load_verified_workflow_bundle", "load_verified_workflow_bundle_with_report", "verify_workflow_bundle",
    ),
    "compiler": (
        "compile_ir_to_workflow", "summarize_skill_compile", "validate_workflow", "validate_workflow_notices",
        "validate_workflow_structured",
    ),
    "connectors": ("ConnectorRuntime",),
    "control_plane": ("LocalControlPlane",),
    "credentials": ("load_credential_file",),
    "dashboard": (
        "build_control_snapshot", "build_local_run_page", "build_local_run_review",
        "build_workflow_inventory_from_control",
    ),
    "executor": ("LocalExecutor",),
    "explain": (
        "build_workflow_explanation", "render_workflow_explanation_text", "render_workflow_execution_notes",
    ),
    "external_connectors": ("load_external_connector",),
    "go_live": (
        "assess_go_live", "render_go_live_text",
    ),
    "live_snapshot": (
        "fetch_live_control_snapshot", "write_private_snapshot",
    ),
    "migration": (
        "inspect_state_upgrade", "upgrade_state",
    ),
    "parser": ("parse_skill_file",),
    "preflight": (
        "build_workflow_preflight", "render_workflow_preflight_text",
    ),
    "quickstart": (
        "initialize_quickstart_workspace", "preview_quickstart_text", "render_quickstart_text",
    ),
    "retention": (
        "apply_state_retention", "inspect_state_retention",
    ),
    "schedules": ("LocalScheduleRunner",),
    "service": (
        "load_service_config", "serve_runtime_service",
    ),
    "service_bootstrap": (
        "initialize_service_workspace", "rotate_service_token",
    ),
    "service_client": (
        "ApprovalOutcomeUnconfirmed", "TriggerOutcomeUnconfirmed", "TriggerPreparationInterrupted",
        "TriggerPreflightError", "fetch_audit_consistency", "fetch_run_audit_page", "scan_run_audit",
        "fetch_audit_events", "fetch_recurring_schedule_list", "fetch_recurring_schedule_edit_state",
        "fetch_recurring_schedule_update_receipt", "fetch_recurring_schedule_dispatches",
        "fetch_recurring_schedule_dispatch_page", "fetch_recurring_schedule_dispatch_review",
        "fetch_recurring_dispatch_run_review", "fetch_workflow_artifact_report", "fetch_workflow_inventory",
        "fetch_backup_readiness", "fetch_backup_inventory", "fetch_backup_inventory_page",
        "fetch_backup_retention_plan", "fetch_retention_readiness", "fetch_operational_readiness",
        "fetch_service_probe", "wait_for_service_ready", "fetch_audit_integrity", "fetch_runtime_info",
        "fetch_workflow_diff", "fetch_workflow_explanation", "fetch_workflow_preflight", "fetch_run_detail",
        "fetch_run_list", "fetch_run_page", "fetch_support_bundle", "post_recurring_schedule_state",
        "post_recurring_schedule_create", "post_recurring_schedule_dispatch_review", "put_recurring_schedule_update",
        "patch_recurring_schedule", "delete_recurring_schedule", "post_run_cancel", "post_run_resume",
        "post_workflow_release", "post_workflow_release_preflight", "post_workflow_release_target_review",
        "post_workflow_promotion", "post_workflow_deprecation", "post_workflow_trigger",
    ),
    "service_doctor": (
        "diagnose_service", "render_service_doctor_text",
    ),
    "sqlite_lock_probe": (
        "probe_sqlite_locks", "probe_wal_read",
    ),
    "systemd_service": ("write_systemd_service_unit",),
    "telemetry": ("OperationalEventLogger",),
    "tenant_credentials": ("check_lark_tenant_credential",),
    "triggers": ("normalize_trigger_input",),
    "ui": ("serve_ui",),
    "visualizer": (
        "apply_litegraph_edits_to_workflow", "workflow_to_litegraph",
    ),
    "webhooks": ("serve_webhook_requests",),
    "workflow_diff": (
        "build_draft_diff", "render_draft_diff",
    ),
}
_MODULES = {name: owner for owner, names in _OWNERS.items() for name in names}
_ALIASES = {'_bundle_run_summary': 'bundle_run_summary', 'probe_sqlite_locks': 'probe'}


def legacy_binding(name, namespace):
    """Resolve a patchable CLI attribute without importing unrelated operations."""
    owner = _MODULES.get(name)
    if owner is None:
        raise AttributeError(name)
    if name not in namespace:
        module = import_module("." + owner, __package__)
        namespace.setdefault(name, getattr(module, _ALIASES.get(name, name)))
    return namespace[name]


class _BoundModule:
    def __init__(self, exports, namespace):
        self._exports = {_ALIASES.get(name, name): name for name in exports}
        self._namespace = namespace

    def __getattr__(self, symbol):
        if symbol not in self._exports:
            raise AttributeError(symbol)
        return legacy_binding(self._exports[symbol], self._namespace)


def bound_modules(namespace):
    return SimpleNamespace(**{owner: _BoundModule(names, namespace) for owner, names in _OWNERS.items()})
