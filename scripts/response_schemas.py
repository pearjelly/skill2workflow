"""Export standalone schemas with the identifiers and fragments of the public 0.1 API."""
from skill2workflow.api.contracts import PUBLISHED_MODELS, published_name
from skill2workflow.domain.evidence import AuditEvidence
from skill2workflow.domain.backup import LocalBackupInventory, LocalBackupPlan
from skill2workflow.ops.bundle import BundleManifest, BundleRunSummary

# Older schemas use two historical $id spellings independently of the filename.
_SHORT_IDS = {
    "RunAuditReport", "RunAuditPage", "RunAuditSummary", "WorkflowInventory", "ScheduleList", "DispatchList", "DispatchPage", "ArtifactReport",
    "BackupReadiness", "RetentionReadiness", "RuntimeInfo", "ServiceProbe", "OperationalReadiness",
    "WorkflowExplanation", "WorkflowExplanationPage", "WorkflowDiff", "ScheduleAction", "DispatchReview",
}
_RUN_ALIASES = {"StatusSummary_RunCounts_": "summary", "RunRow": "run"}
_ALIASES = {
    "AuditEvidence": {"EvidenceIntegrity": "integrity", "EvidencePage": "auditPage", "AuditFilters": "filters",
                     "EvidenceWindow": "window", "EvidenceEvent": "event"},
    "RunEventPage": {"EventCursor": "cursor"},
    "ExplainedEventPage": {"EventSequence": "sequence"},
    "ScheduleUpdateReceipt": {"ScheduleRevisionToken": "revision"},
    "WorkflowExplanationPage": {"PageNumber": "page", "NodeIndex": "index", "OptionalNodeIndex": "optionalIndex",
                                "ReviewMatches": "matches", "ReviewNode": "node"},
    "LiveSnapshot": {"SnapshotSummary": "summary", "SnapshotWindow": "window", "WindowStats": "window_stats"},
    "RunDetail": {"DetailedRun": "run", "Overlay": "overlay", "DetailEvent": "event", "EventWindow": "window"},
    "ExecutionDetail": {"ExecutionRun": "run", "ExecutionOverlay": "overlay", "ExecutionEvent": "event", "EventWindow": "window"},
    "SupportBundle": {"SupportService": "service", "RunList": "runList", "SupportObservability": "observability",
                      "HTTPCounts": "httpCounts", "WorkflowCounts": "workflowStatusCounts",
                      "DispatchCounts": "dispatchStatusCounts", "RunCounts": "statusCounts", "RunRow": "run"},
    "RunList": {**_RUN_ALIASES, "ListWindow": "window"},
    "RunPage": {**_RUN_ALIASES, "RunCursorWindow": "window", "RunFilters": "filters"},
    "AuditEventList": {"AuditFilters": "filters", "AuditEvent": "event", "AuditWindow": "window"},
    "BackupInventory": {"Backup": "backup", "TruncatedWindow": "window"},
    "LocalBackupInventory": {"NamedBackup": "backup", "LocalBackupWindow": "window"},
    "LocalBackupPlan": {"BackupPlanCounts": "summary", "RetentionEntry": "entry", "LocalBackupWindow": "window"},
    "BackupPage": {"Backup": "backup", "BackupCursorWindow": "window"},
    "RetentionReadiness": {"EligibleCounts": "counts"},
    "ServiceProbe": {"HealthProbe": "health", "ReadinessProbe": "readiness"},
    "OperationalReadiness": {"ServiceReadiness": "service", "ArtifactReadiness": "artifacts",
                             "AuditReadiness": "audit", "OfflineBackup": "backup"},
    "WorkflowDiff": {"ComparedRevision": "version_record", "ItemChanges": "named_changes", "StructuralChanges": "changes"},
    "WorkflowExplanation": {"Transitions": "transition", "RetrySummary": "retry", "ConnectorSummary": "connector",
                            "ExplanationNode": "node", "ExplanationEdge": "edge", "PropertyInfo": "input_property",
                            "PolicySummary": "policies"},
}
_FIELD_FRAGMENTS = {
    "AuditEvidence": {"safeString": "event/properties/node_id"},
    "LiveSnapshot": {"object_list": "/properties/workflows", "count_map": "summary/properties/status_counts",
                     "non_negative_integer": "summary/properties/workflow_count"},
    "RunDetail": {"nonNegativeInteger": "run/properties/event_count"},
    "ExecutionDetail": {"nonNegativeInteger": "run/properties/event_count"},
    "RunAuditReport": {"eventCounts": "AuditedRun/properties/missing"},
    "SupportBundle": {"nonNegativeInteger": "run/properties/event_count"},
    "RunList": {"nonNegativeInteger": "run/properties/event_count"},
    "RunPage": {"nonNegativeInteger": "run/properties/event_count"},
    "AuditEventList": {"safeString": "event/properties/node_id"},
    "ServiceProbe": {"http_status": "health/properties/http_status"},
}


def _rename_refs(value, aliases):
    if isinstance(value, list):
        for item in value:
            _rename_refs(item, aliases)
    if isinstance(value, dict):
        ref = value.get("$ref", "").removeprefix("#/$defs/")
        if ref in aliases:
            value["$ref"] = "#/$defs/" + aliases[ref]
        for item in value.values():
            _rename_refs(item, aliases)


def responses():
    result = {}
    for model in (*PUBLISHED_MODELS, LocalBackupInventory, LocalBackupPlan, BundleManifest, BundleRunSummary, AuditEvidence):
        filename = published_name(model) + ".schema.json"
        name = model.__name__
        schema = model.model_json_schema(by_alias=True)
        public_id = filename.replace(".schema.json", ".json") if name in _SHORT_IDS else filename
        schema.update({"$schema": "https://json-schema.org/draft/2020-12/schema",
                       "$id": "https://skill2workflow.dev/schemas/" + public_id})
        aliases = _ALIASES.get(name, {})
        if aliases:
            _rename_refs(schema, aliases)
            defs = schema["$defs"]
            for key, alias in aliases.items():
                defs[alias] = defs.pop(key)
        for key, path in _FIELD_FRAGMENTS.get(name, {}).items():
            schema["$defs"][key] = {"$ref": "#" + path if path.startswith("/") else "#/$defs/" + path}
        if name == "LiveSnapshot":
            # The standalone artifact contract also covers unpaginated offline snapshots.
            schema["required"].remove("window")
        if model is BundleRunSummary:
            schema["properties"]["bundle_run"] = schema.pop("$defs")["BundleEvidence"]
        if model is BundleManifest:
            # Keep the manifest's documented inline fragment paths.
            definitions = schema.pop("$defs")
            fields = schema["properties"]
            fields["workflow"] = definitions["BundledWorkflow"]
            fields["files"]["items"] = definitions["WorkflowFile"]
            fields["secret_hygiene"] = definitions["HygieneCheck"]
        if model is LocalBackupPlan:
            # Keep the published enum fragment used by offline policy tooling.
            reason = schema["properties"]["blocking_reasons"]["items"]
            reason["enum"] = [reason.pop("const")]
        result[filename] = schema
    return result
