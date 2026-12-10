"""Schedules HTTP resource handlers; transport policy stays in dispatch."""

from __future__ import annotations

from .. import service as service_module
from ..api.transport import admitted, discovery, bounded_json, mutation, projection, read_contract
from ..domain import resources
from ..domain.requests import DISPATCH_REVIEW, OPERATIONS, SCHEDULE_ACTION, progress_timestamp, schedule_guards


def _mutation_failure(operation, error):
    """Translate scheduler domain errors into the fixed public error vocabulary."""
    label = "recurring schedule " + operation
    if isinstance(error, (UnicodeDecodeError, service_module.json.JSONDecodeError, RecursionError)):
        return 400, label + " body must be valid JSON"
    if isinstance(error, service_module.SchedulerLeaseError):
        return 503, "service is not ready"
    if isinstance(error, (service_module.ScheduleKeyRepairConflict, service_module.ScheduleRevisionConflict,
                          service_module.ScheduleUpdateOperationConflict)):
        return 409, str(error)
    if isinstance(error, service_module.ScheduleTriggerKeyError):
        return 400, str(error)
    if not isinstance(error, ValueError):
        raise error
    reason = str(error)
    if reason.startswith("recurring schedule not found: "):
        return 404, "recurring schedule not found"
    if reason == label + " precondition failed":
        return 409, reason
    if operation == "create" and reason.startswith(("recurring schedule already exists:", "schedule already exists:")):
        return 409, "recurring schedule already exists"
    if operation == "delete" and reason in {
        "recurring schedule must be disabled before deletion", "recurring schedule has active dispatch",
    }:
        return 409, reason
    if operation == "action":
        if reason.startswith(("expected_revision must be", "expected_next_run_at must be", "operation_id ")):
            return 400, reason
        return 503, label + " unavailable"
    rejected = {"create": "definition", "update": "definition", "patch": "patch", "delete": "deletion"}
    return 400, "recurring schedule " + rejected[operation] + " rejected"


def _apply_schedule_mutation(runtime, operation, payload, lease_guard, schedule_id, enabled):
    """Commit the guarded edit before auditing and confirming its outcome to the caller."""
    store = runtime.scheduler.dispatcher.store
    audit = runtime.control_plane
    if operation == "create":
        definition, created = store.add_with_result(payload["schedule"], lease_guard=lease_guard)
        audit.record_recurring_schedule_created(str(definition["schedule"]["id"]), created)
        return service_module.build_recurring_schedule_create_response(definition, created=created)

    if operation == "delete" and payload["confirm"] is not True:
        raise service_module.WebhookError("recurring schedule delete body must contain expected_next_run_at and confirm")
    if operation == "action" and "expected_next_run_at" in payload:
        progress_timestamp(payload["expected_next_run_at"])
    options = {"lease_guard": lease_guard, **schedule_guards(payload)}

    if operation == "delete":
        deleted = store.delete_with_result(schedule_id, **options)
        audit.record_recurring_schedule_deleted(schedule_id, deleted)
        return service_module.build_recurring_schedule_delete_response(schedule_id, deleted=deleted)
    if operation == "action":
        definition, changed = store.set_enabled_with_result(schedule_id, enabled, **options)
        audit.record_recurring_schedule_change(schedule_id, enabled, changed)
        return {
            "schema_version": "skill2workflow-recurring-schedule-action-0.1.0",
            "schedule_id": schedule_id,
            "enabled": bool(definition["schedule"]["enabled"]),
            "status": str(definition["schedule"]["status"]),
            "changed": changed,
        }
    if operation == "update":
        definition, changed = store.update_with_result(schedule_id, payload["schedule"], **options)
        audit.record_recurring_schedule_definition_updated(schedule_id, changed)
        return service_module.build_recurring_schedule_update_response(definition, changed=changed)
    if "repair_key_prefix" in payload:
        definition, changed = store.repair_key_prefix_with_result(schedule_id, payload["repair_key_prefix"], **options)
    else:
        definition, changed = store.patch_with_result(schedule_id, payload["schedule"], **options)
    audit.record_recurring_schedule_patched(schedule_id, changed)
    return service_module.build_recurring_schedule_patch_response(definition, changed=changed)


def schedule_mutation(operation, required_body):
    contract = SCHEDULE_ACTION if operation == "action" else OPERATIONS["recurring_schedule_" + operation]
    @admitted(scheduler=True, audit="recurring_schedule_" + operation)
    @mutation(contract, contract.label + " " + required_body, lambda error: _mutation_failure(operation, error),
              context={"schedule_envelope": True})
    def invoke(resource, payload, schedule_id=None, enabled=None, *, lease_guard):
        return _apply_schedule_mutation(resource.runtime_service, operation, payload, lease_guard, schedule_id, enabled)
    return invoke


class ScheduleRoutes:
    _handle_recurring_schedule_create = schedule_mutation("create", "body must contain schedule")
    _handle_recurring_schedule_update = schedule_mutation("update", "body must contain schedule and expected_next_run_at")
    _handle_recurring_schedule_patch = schedule_mutation("patch", "body must contain schedule or repair_key_prefix and expected_next_run_at")
    _handle_recurring_schedule_delete = schedule_mutation("delete", "body must contain expected_next_run_at and confirm")
    _handle_recurring_schedule_action = schedule_mutation("action", "body must be an empty JSON object")

    _handle_recurring_schedule_list = discovery(resources.SCHEDULES, lambda runtime:
        service_module.build_recurring_schedule_list_from_store(
            runtime.scheduler.dispatcher.store, max_items=service_module.MAX_RECURRING_SCHEDULE_LIST_ITEMS))

    @admitted(scheduler=True, audit='recurring_schedule_dispatch_review')
    def _handle_recurring_schedule_dispatch_review(
        self,
        dispatch_id: str,
        *,
        write: bool,
        lease_guard,
    ):
        """Read or persist one explicit review of an uncertain dispatch."""

        try:
            if write:
                payload = read_contract(self, DISPATCH_REVIEW, "recurring dispatch review body must contain expected_completed_at and outcome")
                review, changed = self.runtime_service.scheduler.dispatcher.store.review_uncertain_dispatch_with_result(
                    dispatch_id, expected_completed_at=payload["expected_completed_at"], outcome=payload["outcome"], lease_guard=lease_guard)
                self.runtime_service.control_plane.record_recurring_schedule_dispatch_review(
                    dispatch_id,
                    str(review["schedule_id"]),
                    str(review["outcome"]),
                    changed,
                )
            else:
                self._require_empty("recurring dispatch review request must not include a body")
                review = self.runtime_service.scheduler.dispatcher.store.get_dispatch_review(dispatch_id)
                changed = False
            response = service_module.build_recurring_schedule_dispatch_review_response(review, changed=changed)
            return self._send_bytes(200, bounded_json(response, service_module.MAX_RECURRING_SCHEDULE_DISPATCH_REVIEW_RESPONSE_BYTES,
                                               "recurring dispatch review exceeds response limit"))
        except (UnicodeDecodeError, service_module.json.JSONDecodeError):
            raise service_module.WebhookError("recurring dispatch review body must be valid JSON") from None
        except service_module.SchedulerLeaseError:
            raise service_module.WebhookError("service is not ready", 503) from None
        except (ValueError, OSError, service_module.sqlite3.Error) as error:
            if isinstance(error, ValueError):
                message = str(error)
                if "not found" in message:
                    raise service_module.WebhookError("recurring dispatch review not found", 404) from None
                if any(term in message for term in ("precondition failed", "not uncertain", "already exists")):
                    raise service_module.WebhookError("recurring dispatch review conflict", 409) from None
                if any(term in message for term in ("body must", "outcome must", "timestamp")):
                    raise service_module.WebhookError(message) from None
            raise service_module.WebhookError("recurring dispatch review unavailable", 503) from None

    _handle_recurring_schedule_dispatch_list = discovery(resources.DISPATCHES, lambda runtime, schedule_id:
        service_module.build_recurring_schedule_dispatch_list_from_store(runtime.scheduler.dispatcher.store,
            schedule_id=schedule_id, max_items=service_module.MAX_RECURRING_SCHEDULE_DISPATCH_LIST_ITEMS))

    _handle_recurring_schedule_dispatch_page = discovery(resources.DISPATCH_PAGE, lambda runtime, schedule_id, **page:
        service_module.build_recurring_schedule_dispatch_page_from_store(
            runtime.scheduler.dispatcher.store, schedule_id=schedule_id, **page), bad_request=True)

    @admitted()
    def _handle_recurring_dispatch_run_review(self, dispatch_id: str):
        """Read claim-time run evidence without changing dispatch state."""
        target = service_module.urlsplit(self.path)
        if target.query or target.fragment:
            raise service_module.WebhookError("recurring dispatch run evidence not found", 404)
        if self.command != "GET":
            return self._send_json(405, {"error": "recurring dispatch run lookup requires GET"}, headers={"Allow": "GET"})
        self._require_empty("recurring dispatch run lookup must not include a body")
        return self._dispatch_run_evidence(dispatch_id)

    @projection(resources.DISPATCH_RUN, compact=True)
    def _dispatch_run_evidence(self, dispatch_id):
        binding = self.runtime_service.scheduler.dispatcher.store.lookup_dispatch_trigger_binding(dispatch_id)
        run = self.runtime_service.control_plane.lookup_bound_trigger_run(*binding) if binding is not None else None
        if run is None:
            raise service_module.WebhookError("recurring dispatch run evidence not found", status_code=404)
        return {"schema_version": service_module.RECURRING_DISPATCH_RUN_REVIEW_SCHEMA_VERSION, "dispatch_id": dispatch_id, "run": run}

    def _read_schedule_record(self, descriptor, lookup, field, value):
        target = service_module.urlsplit(self.path)
        if target.query or target.fragment or service_module._content_length(self) != 0:
            label = "recurring schedule edit-state" if descriptor is resources.SCHEDULE else descriptor.label
            raise service_module.WebhookError(label + " lookup requires an empty request")
        report = lookup(value)
        if report is None:
            raise service_module.WebhookError(descriptor.label + " not found", status_code=404)
        if not isinstance(report, dict) or report.get(field) != value:
            raise ValueError("unexpected schedule record identity")
        return report

    @admitted()
    @projection(resources.SCHEDULE, compact=True)
    def _handle_recurring_schedule_edit_state(self, schedule_id: str):
        return self._read_schedule_record(resources.SCHEDULE, self.runtime_service.scheduler.dispatcher.store.get_edit_state,
                                          "schedule_id", schedule_id)

    @admitted()
    @projection(resources.SCHEDULE_RECEIPT, compact=True)
    def _handle_recurring_schedule_update_receipt(self, operation_id: str):
        return self._read_schedule_record(resources.SCHEDULE_RECEIPT, self.runtime_service.scheduler.dispatcher.store.get_update_receipt,
                                          "operation_id", operation_id)
