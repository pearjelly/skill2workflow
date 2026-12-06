"""Ops HTTP resource handlers; transport policy stays in dispatch."""

from __future__ import annotations

from .. import service as service_module
from ..domain import resources
from ..api.transport import admitted, bounded_json, projection
from ..operational_readiness import service_layout_version


class OpsRoutes:
    @admitted(empty='metrics request must not include a body')
    def _handle_metrics(self):
        readiness_status, _ = self.runtime_service.readiness()
        try:
            lease_owned = self.runtime_service.scheduler.dispatcher.has_current_lease()
            payload = self.runtime_service.telemetry.render(
                service_status=self.runtime_service.status,
                ready=readiness_status == 200,
                scheduler_lease_owned=lease_owned,
                recurring_dispatch_enabled=self.runtime_service.config.recurring_dispatch_enabled,
            )
        except (OSError, service_module.sqlite3.Error, ValueError):
            self._send_json(503, {"error": "metrics unavailable"})
            return
        self._send_text(200, payload)

    @admitted(empty='live control snapshot request must not include a body')
    @projection(resources.SNAPSHOT, label="control snapshot")
    def _handle_control_snapshot(self):
        return service_module.build_control_snapshot_from_control(
            self.runtime_service.control_plane, max_items=service_module.LIVE_CONTROL_SNAPSHOT_MAX_ITEMS,
        )

    @admitted(empty='audit event page request must not include a body')
    @projection(resources.AUDIT_EVENTS, label="audit event page")
    def _handle_audit_event_page(self):
        """Serve a bounded, redacted, cursor-paged audit event projection."""

        try:
            query = service_module._audit_event_page_query(self.path)
        except ValueError as error:
            raise service_module.WebhookError(str(error), status_code=400) from error
        return service_module.build_audit_event_page_from_control(
            self.runtime_service.control_plane,
            **query,
        )

    @admitted()
    def _handle_operational_readiness(self, *, check_workspace=False):
        """Serve one aggregate, redacted operator readiness report."""

        try:
            content_length = service_module._content_length(self)
            if check_workspace:
                if content_length > service_module.MAX_WORKSPACE_READINESS_REQUEST_BYTES:
                    raise service_module.WebhookError("operational readiness workspace check is too large", status_code=413)
                request = service_module.json.loads(
                    service_module.read_request_body(self).decode("utf-8"), object_pairs_hook=service_module.request_json_object,
                )
                challenge, expected = service_module.validate_workspace_readiness_request(request)
                include_dispatch = request.get("include_recurring_dispatch", False)
        except service_module.WebhookError as error:
            self._send_json(error.status_code, {"error": str(error)})
            return
        except (ValueError, RecursionError):
            self._send_json(400, {"error": "operational readiness workspace check rejected"})
            return
        if not check_workspace and content_length != 0:
            self._send_json(
                400,
                {"error": "operational readiness request must not include a body"},
            )
            return
        try:
            if check_workspace and not self.runtime_service._matches_workspace_readiness(challenge, expected):
                self._send_json(412, {"error": service_module.WORKSPACE_READINESS_MISMATCH})
                return
            report = service_module.build_operational_readiness_report(self.runtime_service)
            if report.get("schema_version") != service_module.OPERATIONAL_READINESS_SCHEMA_VERSION:
                raise ValueError("operational readiness schema is invalid")
            if check_workspace:
                service = self.runtime_service
                mode = "enabled" if service.config.recurring_dispatch_enabled else "held"
                result = {"schema_version": service_module.WORKSPACE_READINESS_SCHEMA_VERSION, "workspace": "matched",
                          "challenge": challenge, "operational_readiness": report}
                if include_dispatch:
                    result.update(schema_version=service_module.WORKSPACE_DISPATCH_READINESS_SCHEMA_VERSION, recurring_dispatch=mode)
                if "audit_proof" in request:
                    allowed = report["status"] == "ready" and (not include_dispatch or mode == "held")
                    audit = (service.backend.workspace_run_audit(challenge, request["audit_proof"], permitted=allowed)
                             if service.backend is not None else None)
                    if audit is None:
                        self._send_json(412, {"error": service_module.WORKSPACE_READINESS_MISMATCH})
                        return
                    if allowed and service.readiness()[0] != 200:
                        raise ValueError("service readiness changed during audit")
                    result.update(schema_version="skill2workflow-workspace-readiness-0.3.0", recurring_dispatch=mode, run_audit=audit)
                if not service._matches_workspace_readiness(challenge, expected):
                    self._send_json(412, {"error": service_module.WORKSPACE_READINESS_MISMATCH})
                    return
                report = result
            encoded = bounded_json(report, service_module.MAX_OPERATIONAL_READINESS_RESPONSE_BYTES, 'operational readiness exceeds response limit')
        except (ValueError, OSError, service_module.sqlite3.Error):
            self._send_json(503, {"error": "operational readiness unavailable"})
            return
        self._send_bytes(200, encoded)

    @admitted(empty='audit integrity request must not include a body')
    @projection(resources.AUDIT_INTEGRITY)
    def _handle_audit_integrity(self):
        """Serve the fixed, payload-free SQLite audit-chain result."""

        return self.runtime_service.control_plane.verify_audit_integrity()

    @admitted(empty='runtime info request must not include a body')
    @projection(resources.RUNTIME_INFO)
    def _handle_runtime_info(self):
        """Serve fixed runtime identity and compatibility metadata."""

        readiness_status, _ = self.runtime_service.readiness()
        payload = {
            "schema_version": service_module.RUNTIME_INFO_SCHEMA_VERSION,
            "package_version": service_module.__version__,
            "compatibility_line": "0.1.x",
            "service_schema_version": service_module.SERVICE_SCHEMA_VERSION,
            "workflow_dsl_schema_version": service_module.WORKFLOW_DSL_SCHEMA_VERSION,
            "storage": self.runtime_service.config.storage,
            "state_layout_version": service_layout_version(self.runtime_service),
            "service_status": self.runtime_service.status,
            "service_ready": readiness_status == 200,
            "scheduler_lease_owned": bool(
                self.runtime_service.scheduler.dispatcher.has_current_lease()
            ),
        }
        return payload

    @admitted(empty='audit consistency request must not include a body')
    def _handle_audit_consistency(self, run_id: str = ""):
        """Serve the bounded, value-free run/audit consistency projection."""

        query = service_module.urlsplit(self.path).query
        summary_only = not run_id and query == "summary=1"
        page = None
        if query and not summary_only:
            try:
                if run_id:
                    raise ValueError("audit consistency query is invalid")
                page = service_module._run_audit_page_query(query)
            except ValueError:
                self._send_json(400, {"error": "audit consistency query is invalid"})
                return
        try:
            if page is None:
                options = {"summary_only": True} if summary_only else {}
                payload = self.runtime_service.control_plane.inspect_run_audit(run_id=run_id, **options)
            else:
                payload = self.runtime_service.control_plane.inspect_run_audit_page(**page)
            if summary_only and (not isinstance(payload, dict)
                                 or set(payload) != {"schema_version", "status", "summary"}
                                 or payload["schema_version"] != service_module.RUN_AUDIT_SUMMARY_SCHEMA_VERSION):
                raise ValueError("audit consistency summary schema is invalid")
            limit = service_module.MAX_AUDIT_CONSISTENCY_RESPONSE_BYTES
            if page is not None:
                limit = service_module.MAX_RUN_AUDIT_PAGE_RESPONSE_BYTES
            elif summary_only:
                limit = service_module.MAX_RUN_AUDIT_SUMMARY_RESPONSE_BYTES
            encoded = bounded_json(payload, limit, "audit consistency exceeds response limit", compact=True)
        except (ValueError, OSError, service_module.sqlite3.Error):
            self._send_json(503, {"error": "audit consistency unavailable"})
            return
        self._send_bytes(200, encoded)

    @admitted(empty='support bundle request must not include a body')
    @projection(resources.SUPPORT)
    def _handle_support_bundle(self):
        """Serve one bounded, redacted diagnostic package."""

        readiness_status, _ = self.runtime_service.readiness()
        lease_owned = self.runtime_service.scheduler.dispatcher.has_current_lease()
        return service_module.build_support_bundle_from_control(
            self.runtime_service.control_plane,
            self.runtime_service.telemetry,
            service_status=self.runtime_service.status,
            ready=readiness_status == 200,
            scheduler_lease_owned=lease_owned,
            storage=self.runtime_service.config.storage,
        )

    def _handle_health(self):
        self._send_json(200, {"service": "skill2workflow", "status": "ok"})

    def _handle_ready(self):
        status_code, payload = self.runtime_service.readiness()
        self._send_json(status_code, payload)
