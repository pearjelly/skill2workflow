"""Runs HTTP resource handlers; transport policy stays in dispatch."""

from __future__ import annotations

from urllib.parse import parse_qsl

from .. import service as service_module
from ..domain import resources
from ..domain.requests import EMPTY_OBJECT, LEGACY_RESUME, LOOKUP
from ..api.transport import admitted, bounded_json, projection


class RunRoutes:
    @admitted(empty='run detail request must not include a body')
    def _handle_run_detail(self, run_id: str):
        """Serve a bounded status projection for one authenticated run."""

        from ..run_event_page import EventCursorError, build_event_page, parse_event_query
        query = service_module.urlsplit(self.path).query
        params = parse_qsl(query, keep_blank_values=True)
        detail_version = "0.2.0"
        if any(key == "detail_version" for key, _ in params):
            if len(params) != 1 or params[0][1] not in ("0.1.0", "0.2.0"):
                self._send_json(400, {"error": "invalid run detail version"})
                return
            detail_version = params[0][1]
        try:
            options = parse_event_query(query)
        except ValueError:
            self._send_json(400, {"error": "invalid run event page query"})
            return
        if options is not None:
            try:
                page = build_event_page(self.runtime_service.control_plane.executor.store, run_id, **options)
            except FileNotFoundError:
                self._send_json(404, {"error": "run not found"})
            except EventCursorError:
                self._send_json(409, {"error": "event cursor outside current run"})
            except (ValueError, OSError, service_module.sqlite3.Error, RecursionError):
                self._send_json(503, {"error": "run event page unavailable"})
            else:
                self._send_json(200, page, compact=True)
            return
        try:
            sequence = service_module._approval_outcome_query(self.path)
        except ValueError:
            self._send_json(400, {"error": "approval outcome query is invalid"})
            return
        if sequence is not None:
            try:
                approved = self.runtime_service.control_plane.read_recorded_approval(run_id, sequence)
            except FileNotFoundError:
                self._send_json(404, {"error": "run not found"})
                return
            except (ValueError, OSError, service_module.sqlite3.Error):
                self._send_json(503, {"error": "approval outcome unavailable"})
                return
            self._send_json(200, service_module._approval_outcome_report(run_id, sequence, approved), compact=True)
            return
        try:
            detail = service_module.build_run_detail_from_control(
                self.runtime_service.control_plane,
                run_id,
                max_events=service_module.MAX_RUN_DETAIL_EVENTS,
                detail_version=detail_version,
            )
            encoded = bounded_json(detail, service_module.MAX_RUN_DETAIL_RESPONSE_BYTES, 'run detail exceeds response limit')
        except FileNotFoundError:
            self._send_json(404, {"error": "run not found"})
            return
        except (ValueError, OSError, service_module.sqlite3.Error):
            self._send_json(503, {"error": "run detail unavailable"})
            return
        self._send_bytes(200, encoded)

    @admitted(empty='run list request must not include a body')
    @projection(resources.RUNS)
    def _handle_run_list(self):
        """Serve a bounded, redacted list for run discovery."""

        return service_module.build_run_list_from_control(
            self.runtime_service.control_plane,
            max_items=service_module.MAX_RUN_LIST_ITEMS,
        )

    @admitted(empty='run page request must not include a body')
    @projection(resources.RUN_PAGE, bad_request=True)
    def _handle_run_page(self):
        return service_module.build_run_page_from_control(
            self.runtime_service.control_plane, **service_module._run_page_query(self.path),
        )

    def _handle_webhook(self):
        readiness_status, _ = self.runtime_service.readiness()
        if readiness_status != 200:
            self._send_json(503, {"error": "service is not ready"})
            return
        route = service_module._request_route(self.command, service_module.urlsplit(self.path).path)
        if not self._authenticate(route):
            return
        try:
            body = service_module.read_request_body(self)
            payload = service_module.handle_webhook_request(
                self.runtime_service.control_plane,
                self.command,
                self.path,
                body,
            )
            self._send_json(200, payload)
        except service_module.WebhookError as error:
            self._send_json(error.status_code, {"error": str(error)})
        except service_module.TriggerIdempotencyError as error:
            self._send_json(error.status_code, {"error": str(error)})
        except ValueError as error:
            self._send_json(400, {"error": str(error)})

    def _handle_cancel(self, run_id: str):
        execution_guard = self.runtime_service.scheduler.capture_execution_guard()
        readiness_status, _ = self.runtime_service.readiness()
        if readiness_status != 200:
            self._send_json(503, {"error": "service is not ready"})
            return
        if not self._authenticate('run_cancel'):
            return
        try:
            body = service_module.read_request_body(self)
            if not body:
                raise ValueError("run cancellation body must be an empty JSON object")
            payload = service_module.json.loads(body.decode("utf-8"), object_pairs_hook=service_module.request_json_object)
            EMPTY_OBJECT.parse(payload, "run cancellation body must be an empty JSON object")
            with self.runtime_service.control_plane.executor.bind_execution_guard(execution_guard):
                execution_guard()
                cancel_queued = getattr(self, "_cancel_queued", None)
                if cancel_queued and cancel_queued(run_id):
                    self._send_json(200, {"run_id": run_id, "status": "cancelled"})
                    return
                state = self.runtime_service.control_plane.cancel_published_run(run_id)
                execution_guard()
            self._send_json(
                200,
                {"run_id": run_id, "status": str(state["status"])},
            )
        except FileNotFoundError:
            self._send_json(404, {"error": "run not found"})
        except service_module.WebhookError as error:
            self._send_json(error.status_code, {"error": str(error)})
        except (UnicodeDecodeError, service_module.json.JSONDecodeError):
            self._send_json(400, {"error": "run cancellation body must be valid JSON"})
        except service_module.SchedulerLeaseError:
            self._send_json(503, {"error": "service is not ready"})
        except ValueError as error:
            status_code = (
                409
                if any(
                    phrase in str(error)
                    for phrase in (
                        "already completed",
                        "already failed",
                        "already interrupted",
                    )
                )
                else 400
            )
            self._send_json(status_code, {"error": str(error)})

    def _handle_resume(self, run_id: str):
        execution_guard = self.runtime_service.scheduler.capture_execution_guard()
        readiness_status, _ = self.runtime_service.readiness()
        if readiness_status != 200:
            self._send_json(503, {"error": "service is not ready"})
            return
        if not self._authenticate('run_resume'):
            return
        try:
            body = service_module.read_request_body(self)
            if not body:
                raise ValueError("run resume body must contain approved boolean")
            payload = service_module.json.loads(body.decode("utf-8"), object_pairs_hook=service_module.request_json_object)
            options = LEGACY_RESUME.parse(payload, "run resume body must contain approved boolean")
            from ..api.identity import current_identity
            actor = current_identity().get("actor_id")
            if actor:
                options["actor_id"] = actor
            with self.runtime_service.control_plane.executor.bind_execution_guard(execution_guard):
                execution_guard()
                state = self.runtime_service.control_plane.resume_published_run(run_id, **options)
                execution_guard()
            # A legacy unbound call can return after repairing the previous
            # gate's audit, without consuming the current gate. Never echo
            # its requested choice as though that choice was recorded.
            vote_recorded = any(e.get("type") == "gate_vote_recorded" and e.get("actor_id") == actor
                                for e in state.get("events", [])[-1:]) if actor else False
            if not vote_recorded and service_module.last_recorded_approval(state) is not payload["approved"]:
                self._send_json(409, {"error": "requested decision not recorded; review the current gate"})
                return
            self._send_json(
                200,
                {
                    "run_id": run_id,
                    "status": str(state["status"]),
                    "approved": payload["approved"],
                },
            )
        except FileNotFoundError:
            self._send_json(404, {"error": "run not found"})
        except service_module.WebhookError as error:
            self._send_json(error.status_code, {"error": str(error)})
        except (UnicodeDecodeError, service_module.json.JSONDecodeError):
            self._send_json(
                400,
                {"error": "run resume body must contain approved boolean"},
            )
        except PermissionError:
            self._send_json(403, {"error": "actor is not an approver at this gate"})
        except service_module.WaitingAuditConflict:
            self._send_json(409, {"error": "waiting run audit requires review"})
        except service_module.ExecutionFencedError:
            # A replacement can fence a ticket after an admitted effect.
            # Do not present that as only a stale waiting-gate conflict.
            try:
                execution_guard()
            except service_module.SchedulerLeaseError:
                self._send_json(503, {"error": "service is not ready"})
            else:
                self._send_json(409, {"error": "run is not waiting"})
        except service_module.SchedulerLeaseError:
            self._send_json(503, {"error": "service is not ready"})
        except ValueError as error:
            if str(error).startswith(f"run {run_id} "):
                self._send_json(409, {"error": "run is not waiting"})
            else:
                self._send_json(400, {"error": str(error)})

    def _handle_trigger_lookup(self, parts, *, find_run=False):
        """Find saved trigger evidence without admitting or replaying execution."""
        label = "trigger run evidence" if find_run else "trigger receipt"
        if not self._authenticate():
            return
        target = service_module.urlsplit(self.path)
        if parts is None or target.query or target.fragment:
            self._send_json(404, {"error": f"{label} not found"})
            return
        if self.command != "POST":
            self._send_json(405, {"error": f"{label} lookup requires POST"}, headers={"Allow": "POST"})
            return
        try:
            body = service_module.read_request_body(self)
            payload = service_module.json.loads(body.decode("utf-8"), object_pairs_hook=service_module.request_json_object)
            payload = LOOKUP.parse(payload, "invalid trigger lookup envelope")
            payload.update(workflow_id=parts[0], version=parts[1])
            lookup = (self.runtime_service.control_plane.lookup_trigger_run if find_run
                      else self.runtime_service.control_plane.lookup_trigger_receipt)
            evidence = lookup(payload)
        except service_module.WebhookError as error:
            self._send_json(error.status_code, {"error": str(error)})
            return
        except service_module.TriggerIdempotencyError:
            self._send_json(409, {"error": f"{label} cannot be confirmed"})
            return
        except (ValueError, TypeError, RecursionError, OverflowError):
            self._send_json(400, {"error": f"{label} request rejected"})
            return
        except (OSError, service_module.sqlite3.Error):
            self._send_json(503, {"error": f"{label} unavailable"})
            return
        if evidence is None:
            self._send_json(404, {"error": f"{label} not found"})
            return
        # Use the same compact encoding as the bounded SQLite record so
        # a receipt at the byte limit still fits the service client limit.
        self._send_json(200, evidence, compact=True)
