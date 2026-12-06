"""Schedules HTTP resource handlers; transport policy stays in dispatch."""

from __future__ import annotations

from functools import wraps

from .. import service as service_module
from ..api.transport import admitted, bounded_json, projection
from ..domain import resources
from ..domain.requests import DISPATCH_REVIEW, SCHEDULE_WRITES


def _mutation_failure(operation, error):
    """Translate scheduler domain errors into the fixed public error vocabulary."""
    label = "recurring schedule " + operation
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


def schedule_mutation(operation, required_body):
    label = "recurring schedule " + operation

    def decorate(handler):
        @admitted(scheduler=True, audit="recurring_schedule_" + operation)
        @wraps(handler)
        def invoke(resource, *args, lease_guard, **route_parameters):
            try:
                body = service_module.read_request_body(resource)
                payload = service_module.json.loads(body.decode("utf-8"), object_pairs_hook=service_module.request_json_object) if body else None
                message = label + " " + required_body
                try:
                    payload = SCHEDULE_WRITES[operation].parse(payload, message)
                except ValueError:
                    raise service_module.WebhookError(message) from None
                reply = handler(resource, *args, payload=payload, lease_guard=lease_guard, **route_parameters)
                limit = getattr(service_module, "MAX_RECURRING_SCHEDULE_" + operation.upper() + "_RESPONSE_BYTES")
                resource._send_bytes(200, bounded_json(reply, limit, label + " exceeds response limit"))
                return
            except service_module.WebhookError as error:
                status, message = error.status_code, str(error)
            except (UnicodeDecodeError, service_module.json.JSONDecodeError, RecursionError):
                status, message = 400, label + " body must be valid JSON"
            except service_module.SchedulerLeaseError:
                status, message = 503, "service is not ready"
            except (service_module.ScheduleKeyRepairConflict, service_module.ScheduleRevisionConflict,
                    service_module.ScheduleUpdateOperationConflict) as error:
                status, message = 409, str(error)
            except service_module.ScheduleTriggerKeyError as error:
                status, message = 400, str(error)
            except ValueError as error:
                status, message = _mutation_failure(operation, error)
            except (OSError, service_module.sqlite3.Error):
                status, message = 503, label + " unavailable"
            resource._send_json(status, {"error": message})
        return invoke
    return decorate


class ScheduleRoutes:
    @schedule_mutation("create", "body must contain schedule")
    def _handle_recurring_schedule_create(self, *, payload, lease_guard):
        """Create or replay one authenticated recurring schedule."""

        definition, created = (
            self.runtime_service.scheduler.dispatcher.store.add_with_result(
                payload["schedule"], lease_guard=lease_guard,
            )
        )
        self.runtime_service.control_plane.record_recurring_schedule_created(
            str(definition["schedule"]["id"]),
            created,
        )
        return service_module.build_recurring_schedule_create_response(
            definition,
            created=created,
        )

    @admitted(empty='recurring schedule list request must not include a body')
    @projection(resources.SCHEDULES)
    def _handle_recurring_schedule_list(self):
        return service_module.build_recurring_schedule_list_from_store(
            self.runtime_service.scheduler.dispatcher.store, max_items=service_module.MAX_RECURRING_SCHEDULE_LIST_ITEMS,
        )

    @schedule_mutation("update", "body must contain schedule and expected_next_run_at")
    def _handle_recurring_schedule_update(self, schedule_id: str, *, payload, lease_guard):
        """Update one recurring definition with a progress CAS guard."""

        definition, changed = self.runtime_service.scheduler.dispatcher.store.update_with_result(
            schedule_id,
            payload["schedule"],
            expected_next_run_at=payload["expected_next_run_at"],
            lease_guard=lease_guard,
            **service_module._schedule_edit_options(payload),
        )
        self.runtime_service.control_plane.record_recurring_schedule_definition_updated(
            schedule_id,
            changed,
        )
        return service_module.build_recurring_schedule_update_response(
            definition,
            changed=changed,
        )

    @schedule_mutation("patch", "body must contain schedule or repair_key_prefix and expected_next_run_at")
    def _handle_recurring_schedule_patch(self, schedule_id: str, *, payload, lease_guard):
        """Patch schedule fields or repair only an unusable trigger key prefix."""

        store = self.runtime_service.scheduler.dispatcher.store
        expected = payload["expected_next_run_at"]
        options = service_module._schedule_edit_options(payload)
        if "repair_key_prefix" in payload:
            definition, changed = store.repair_key_prefix_with_result(
                schedule_id, payload["repair_key_prefix"], expected_next_run_at=expected,
                lease_guard=lease_guard, **options,
            )
        else:
            definition, changed = store.patch_with_result(
                schedule_id, payload["schedule"], expected_next_run_at=expected,
                lease_guard=lease_guard, **options,
            )
        self.runtime_service.control_plane.record_recurring_schedule_patched(
            schedule_id,
            changed,
        )
        return service_module.build_recurring_schedule_patch_response(
            definition,
            changed=changed,
        )

    @schedule_mutation("delete", "body must contain expected_next_run_at and confirm")
    def _handle_recurring_schedule_delete(self, schedule_id: str, *, payload, lease_guard):
        """Retire one authenticated recurring schedule safely."""

        if payload["confirm"] is not True:
            raise service_module.WebhookError("recurring schedule delete body must contain expected_next_run_at and confirm")
        deleted = self.runtime_service.scheduler.dispatcher.store.delete_with_result(
            schedule_id,
            expected_next_run_at=payload["expected_next_run_at"],
            lease_guard=lease_guard,
            **service_module._schedule_revision_options(payload),
        )
        self.runtime_service.control_plane.record_recurring_schedule_deleted(
            schedule_id,
            deleted,
        )
        return service_module.build_recurring_schedule_delete_response(
            schedule_id,
            deleted=deleted,
        )

    @schedule_mutation("action", "body must be an empty JSON object")
    def _handle_recurring_schedule_action(self, schedule_id: str, enabled: bool, *, payload, lease_guard):
        """Apply one authenticated, idempotent recurring-schedule state change."""

        has_expected_next_run_at = "expected_next_run_at" in payload
        expected_next_run_at = payload.get("expected_next_run_at")
        if has_expected_next_run_at and (
            not isinstance(expected_next_run_at, str)
            or not expected_next_run_at
            or len(expected_next_run_at) > 64
            or any(
                ord(char) < 0x20 or ord(char) == 0x7F
                for char in expected_next_run_at
            )
        ):
            raise ValueError(
                "expected_next_run_at must be a non-empty timestamp"
            )
        state_kwargs = service_module._schedule_edit_options(payload)
        if has_expected_next_run_at:
            state_kwargs["expected_next_run_at"] = expected_next_run_at
        definition, changed = self.runtime_service.scheduler.dispatcher.store.set_enabled_with_result(
            schedule_id,
            enabled,
            lease_guard=lease_guard,
            **state_kwargs,
        )
        self.runtime_service.control_plane.record_recurring_schedule_change(
            schedule_id,
            enabled,
            changed,
        )
        return {
            "schema_version": "skill2workflow-recurring-schedule-action-0.1.0",
            "schedule_id": schedule_id,
            "enabled": bool(definition["schedule"]["enabled"]),
            "status": str(definition["schedule"]["status"]),
            "changed": changed,
        }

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
                body = service_module.read_request_body(self)
                if not body:
                    raise ValueError(
                        "recurring dispatch review body must contain expected_completed_at and outcome"
                    )
                payload = service_module.json.loads(body.decode("utf-8"), object_pairs_hook=service_module.request_json_object)
                payload = DISPATCH_REVIEW.parse(payload, "recurring dispatch review body must contain expected_completed_at and outcome")
                review, changed = (
                    self.runtime_service.scheduler.dispatcher.store.review_uncertain_dispatch_with_result(
                        dispatch_id,
                        expected_completed_at=payload["expected_completed_at"],
                        outcome=payload["outcome"],
                        lease_guard=lease_guard,
                    )
                )
                self.runtime_service.control_plane.record_recurring_schedule_dispatch_review(
                    dispatch_id,
                    str(review["schedule_id"]),
                    str(review["outcome"]),
                    changed,
                )
            else:
                content_length = service_module._content_length(self)
                if content_length != 0:
                    self._send_json(
                        400,
                        {
                            "error": "recurring dispatch review request must not include a body"
                        },
                    )
                    return
                review = self.runtime_service.scheduler.dispatcher.store.get_dispatch_review(
                    dispatch_id
                )
                changed = False
            response = service_module.build_recurring_schedule_dispatch_review_response(
                review,
                changed=changed,
            )
            encoded = bounded_json(response, service_module.MAX_RECURRING_SCHEDULE_DISPATCH_REVIEW_RESPONSE_BYTES, 'recurring dispatch review exceeds response limit')
            self._send_bytes(200, encoded)
        except service_module.WebhookError as error:
            self._send_json(error.status_code, {"error": str(error)})
        except (UnicodeDecodeError, service_module.json.JSONDecodeError):
            self._send_json(
                400,
                {"error": "recurring dispatch review body must be valid JSON"},
            )
        except service_module.SchedulerLeaseError:
            self._send_json(503, {"error": "service is not ready"})
        except ValueError as error:
            message = str(error)
            if "not found" in message:
                self._send_json(404, {"error": "recurring dispatch review not found"})
            elif (
                "precondition failed" in message
                or "not uncertain" in message
                or "already exists" in message
            ):
                self._send_json(409, {"error": "recurring dispatch review conflict"})
            elif "body must" in message or "outcome must" in message or "timestamp" in message:
                self._send_json(400, {"error": message})
            else:
                self._send_json(503, {"error": "recurring dispatch review unavailable"})
        except (OSError, service_module.sqlite3.Error):
            self._send_json(503, {"error": "recurring dispatch review unavailable"})

    @admitted(empty='recurring schedule dispatch list request must not include a body')
    @projection(resources.DISPATCHES)
    def _handle_recurring_schedule_dispatch_list(self, schedule_id: str):
        return service_module.build_recurring_schedule_dispatch_list_from_store(
            self.runtime_service.scheduler.dispatcher.store,
            schedule_id=schedule_id, max_items=service_module.MAX_RECURRING_SCHEDULE_DISPATCH_LIST_ITEMS,
        )

    @admitted(empty="recurring schedule dispatch page request must not include a body")
    @projection(resources.DISPATCH_PAGE, bad_request=True)
    def _handle_recurring_schedule_dispatch_page(self, schedule_id: str):
        return service_module.build_recurring_schedule_dispatch_page_from_store(
            self.runtime_service.scheduler.dispatcher.store,
            schedule_id=schedule_id, **service_module._recurring_schedule_dispatch_page_query(self.path),
        )

    def _recurring_operator_write_guard(self):
        # Capture before probing readiness; a recovery racing the probe
        # cannot silently re-admit this request under a new generation.
        guard = self.runtime_service.scheduler.capture_operator_write_guard()
        if self.runtime_service.readiness()[0] == 200:
            return guard
        self._send_json(503, {"error": "service is not ready"})
        return None

    @admitted()
    def _handle_recurring_dispatch_run_review(self, dispatch_id: str):
        """Read claim-time run evidence without changing dispatch state."""
        target = service_module.urlsplit(self.path)
        if target.query or target.fragment:
            self._send_json(404, {"error": "recurring dispatch run evidence not found"})
            return
        if self.command != "GET":
            self._send_json(405, {"error": "recurring dispatch run lookup requires GET"}, headers={"Allow": "GET"})
            return
        try:
            if service_module._content_length(self) != 0:
                self._send_json(400, {"error": "recurring dispatch run lookup must not include a body"})
                return
            binding = self.runtime_service.scheduler.dispatcher.store.lookup_dispatch_trigger_binding(dispatch_id)
            run = self.runtime_service.control_plane.lookup_bound_trigger_run(*binding) if binding is not None else None
        except service_module.WebhookError as error:
            self._send_json(error.status_code, {"error": str(error)})
            return
        except (ValueError, OSError, service_module.sqlite3.Error):
            self._send_json(503, {"error": "recurring dispatch run evidence unavailable"})
            return
        if run is None:
            self._send_json(404, {"error": "recurring dispatch run evidence not found"})
            return
        self._send_json(200, {"schema_version": service_module.RECURRING_DISPATCH_RUN_REVIEW_SCHEMA_VERSION,
                              "dispatch_id": dispatch_id, "run": run}, compact=True)

    def _read_schedule_record(self, descriptor, lookup, field, value):
        target = service_module.urlsplit(self.path)
        if target.query or target.fragment or service_module._content_length(self) != 0:
            label = "recurring schedule edit-state" if descriptor is resources.SCHEDULE else descriptor.label
            raise service_module.WebhookError(label + " lookup requires an empty request")
        report = lookup(value)
        if report is None:
            raise service_module.WebhookError(descriptor.label + " not found", status_code=404)
        if getattr(descriptor.model.model_validate(report), field) != value:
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
