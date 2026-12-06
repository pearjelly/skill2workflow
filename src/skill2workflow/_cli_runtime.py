"""Load individual CLI operations while preserving the historical patchable bindings."""
from functools import cache
from importlib import import_module


# Additional historical exports used by commands with their own handlers.
_EXTRA_EXPORTS = {
    'authoring_artifacts': (
        'load_verified_authoring_workflow', 'preflight_authoring_repair', 'repair_authoring_artifacts',
    ),
    'backup': ('restore_state_backup',),
    'bundle_runs': (
        'BUNDLE_RUN_SUMMARY_SCHEMA_VERSION', '_bundle_run_summary', 'resume_reviewed_bundle',
    ),
    'bundles': (
        'diff_workflow_bundles', 'diff_workflow_bundles_text', 'load_verified_workflow_bundle',
        'load_verified_workflow_bundle_with_report',
    ),
    'compiler': (
        'compile_ir_to_workflow', 'summarize_skill_compile', 'validate_workflow', 'validate_workflow_notices',
        'validate_workflow_structured',
    ),
    'connectors': ('ConnectorRuntime',),
    'control_plane': ('LocalControlPlane',),
    'credentials': ('load_credential_file',),
    'dashboard': (
        'build_control_snapshot', 'build_local_run_page', 'build_local_run_review',
        'build_workflow_inventory_from_control',
    ),
    'executor': ('LocalExecutor',),
    'explain': (
        'build_workflow_explanation', 'render_workflow_explanation_text', 'render_workflow_execution_notes',
    ),
    'external_connectors': ('load_external_connector',),
    'go_live': ('assess_go_live', 'render_go_live_text',),
    'live_snapshot': ('fetch_live_control_snapshot', 'write_private_snapshot',),
    'preflight': ('build_workflow_preflight', 'render_workflow_preflight_text',),
    'quickstart': (
        'initialize_quickstart_workspace', 'preview_quickstart_text', 'render_quickstart_text',
    ),
    'retention': ('apply_state_retention',),
    'schedules': ('LocalScheduleRunner',),
    'service': ('load_service_config', 'serve_runtime_service',),
    'service_bootstrap': ('rotate_service_token',),
    'service_client': (
        'ApprovalOutcomeUnconfirmed', 'TriggerOutcomeUnconfirmed', 'TriggerPreparationInterrupted',
        'TriggerPreflightError', 'fetch_audit_consistency', 'fetch_run_audit_page', 'scan_run_audit',
        'fetch_service_probe', 'wait_for_service_ready', 'fetch_workflow_preflight', 'fetch_support_bundle',
        'post_run_resume', 'post_workflow_release_preflight',
        'post_workflow_deprecation', 'post_workflow_trigger',
    ),
    'service_doctor': ('render_service_doctor_text',),
    'sqlite_lock_probe': ('probe_sqlite_locks', 'probe_wal_read',),
    'telemetry': ('OperationalEventLogger',),
    'triggers': ('normalize_trigger_input',),
    'ui': ('serve_ui',),
    'visualizer': ('apply_litegraph_edits_to_workflow', 'workflow_to_litegraph',),
    'webhooks': ('serve_webhook_requests',),
    'workflow_diff': ('build_draft_diff', 'render_draft_diff',),
}
_ALIASES = {"_bundle_run_summary": "bundle_run_summary", "probe_sqlite_locks": "probe"}


@cache
def _export_owners():
    from .command_spec import COMMANDS
    owners = {name: owner for owner, names in _EXTRA_EXPORTS.items() for name in names}
    for command in COMMANDS.values():
        for op in command.operations:
            if op.target not in {"control", "schedules", "executor", "sdk", "persistence.json_exchange"}:
                owners[op.name] = "service_client" if op.target == "service" else op.target
    return owners


def legacy_binding(name, namespace):
    """Resolve a patchable CLI attribute without importing unrelated operations."""
    if name.startswith("__"):
        raise AttributeError(name)
    owner = _export_owners().get(name)
    if owner is None:
        raise AttributeError(name)
    if name in namespace:
        return namespace[name]
    return getattr(import_module("." + owner, __package__), _ALIASES.get(name, name))


class _BoundModule:
    def __init__(self, exports, namespace):
        self._exports = {_ALIASES.get(name, name): name for name in exports}
        self._namespace = namespace

    def __getattr__(self, symbol):
        if symbol not in self._exports:
            raise AttributeError(symbol)
        return legacy_binding(self._exports[symbol], self._namespace)


class RuntimeBindings:
    """Construct an owner view only when a command accesses it."""

    def __init__(self, namespace):
        self._namespace = namespace

    def __getattr__(self, owner):
        names = [name for name, module in _export_owners().items() if module == owner]
        if not names:
            raise AttributeError(owner)
        bound = _BoundModule(names, self._namespace)
        setattr(self, owner, bound)
        return bound
