"""Runs HTTP resource handlers; transport policy stays in dispatch."""

from __future__ import annotations

from functools import wraps
from urllib.parse import parse_qsl

from .. import service as service_module
from ..domain import resources
from ..domain.requests import APPROVAL_OUTCOME, EMPTY_OBJECT, LEGACY_RESUME, LOOKUP, RUN_DETAIL, RUN_EVENTS
from ..api.transport import admitted, discovery, projection, read_contract


def run_write(operation, contract, required, malformed):
    """Admit a legacy run mutation before looking up the run or binding its execution guard."""
    def decorate(apply):
        @admitted(execution=True, audit=operation)
        @wraps(apply)
        def handle(resource, run_id, *, execution_guard):
            try:
                options = read_contract(resource, contract, required)
                return resource._send_json(200, apply(resource, run_id, options, execution_guard))
            except FileNotFoundError:
                raise service_module.WebhookError("run not found", 404) from None
            except (UnicodeDecodeError, service_module.json.JSONDecodeError):
                raise service_module.WebhookError(malformed) from None
            except service_module.SchedulerLeaseError:
                raise service_module.WebhookError("service is not ready", 503) from None
            except PermissionError:
                if operation == "run_resume":
                    raise service_module.WebhookError("actor is not an approver at this gate", 403) from None
                raise
            except ValueError as error:
                if operation == "run_resume":
                    if isinstance(error, service_module.WaitingAuditConflict):
                        raise service_module.WebhookError("waiting run audit requires review", 409) from None
                    if isinstance(error, service_module.ExecutionFencedError):
                        # A replacement may fence a ticket after an admitted effect.
                        try:
                            execution_guard()
                        except service_module.SchedulerLeaseError:
                            raise service_module.WebhookError("service is not ready", 503) from None
                        raise service_module.WebhookError("run is not waiting", 409) from None
                    if str(error).startswith(f"run {run_id} "):
                        raise service_module.WebhookError("run is not waiting", 409) from None
                elif any(phrase in str(error) for phrase in ("already completed", "already failed", "already interrupted")):
                    raise service_module.WebhookError(str(error), 409) from None
                raise service_module.WebhookError(str(error)) from None
        return handle
    return decorate


class RunRoutes:
    @admitted(empty='run detail request must not include a body')
    def _handle_run_detail(self, run_id: str):
        """Serve a bounded status projection for one authenticated run."""

        from ..run_event_page import parse_event_query
        query = service_module.urlsplit(self.path).query
        params = parse_qsl(query, keep_blank_values=True)
        detail_version = "0.2.0"
        if any(key == "detail_version" for key, _ in params):
            if len(params) != 1 or params[0][1] not in ("0.1.0", "0.2.0"):
                raise service_module.WebhookError("invalid run detail version")
            detail_version = params[0][1]
        try:
            options = parse_event_query(query)
        except ValueError:
            raise service_module.WebhookError("invalid run event page query") from None
        if options is not None:
            return self._run_events(run_id, options)
        try:
            sequence = service_module._approval_outcome_query(self.path)
        except ValueError:
            raise service_module.WebhookError("approval outcome query is invalid") from None
        if sequence is not None:
            return self._approval_outcome(run_id, sequence)
        return self._run_detail(run_id, detail_version)

    @projection(RUN_EVENTS, missing_file="run not found", compact=True)
    def _run_events(self, run_id, options):
        from ..run_event_page import EventCursorError, build_event_page
        try:
            return build_event_page(self.runtime_service.control_plane.executor.store, run_id, **options)
        except EventCursorError:
            raise service_module.WebhookError("event cursor outside current run", status_code=409) from None

    @projection(APPROVAL_OUTCOME, missing_file="run not found", compact=True)
    def _approval_outcome(self, run_id, sequence):
        approved = self.runtime_service.control_plane.read_recorded_approval(run_id, sequence)
        return service_module._approval_outcome_report(run_id, sequence, approved)

    @projection(RUN_DETAIL, missing_file="run not found")
    def _run_detail(self, run_id, detail_version):
        return service_module.build_run_detail_from_control(self.runtime_service.control_plane, run_id,
                                                           max_events=service_module.MAX_RUN_DETAIL_EVENTS, detail_version=detail_version)

    _handle_run_list = discovery(resources.RUNS, lambda runtime: service_module.build_run_list_from_control(
        runtime.control_plane, max_items=service_module.MAX_RUN_LIST_ITEMS,
    ))

    _handle_run_page = discovery(resources.RUN_PAGE, lambda runtime, **page:
        service_module.build_run_page_from_control(runtime.control_plane, **page), bad_request=True)

    def _handle_webhook(self, route):
        from ..webhooks import respond_to_webhook
        if self.runtime_service.readiness()[0] != 200:
            raise service_module.WebhookError("service is not ready", 503)
        if denied := self._authentication_error(route):
            return denied
        return respond_to_webhook(self, self.runtime_service.control_plane,
                                  service_module.handle_webhook_request, service_module.read_request_body)

    @run_write("run_cancel", EMPTY_OBJECT, "run cancellation body must be an empty JSON object",
               "run cancellation body must be valid JSON")
    def _handle_cancel(self, run_id, options, execution_guard):
        control = self.runtime_service.control_plane
        with control.executor.bind_execution_guard(execution_guard):
            execution_guard()
            cancel_queued = getattr(self, "_cancel_queued", None)
            if cancel_queued and cancel_queued(run_id):
                return {"run_id": run_id, "status": "cancelled"}
            state = control.cancel_published_run(run_id)
            execution_guard()
        return {"run_id": run_id, "status": str(state["status"])}

    @run_write("run_resume", LEGACY_RESUME, "run resume body must contain approved boolean",
               "run resume body must contain approved boolean")
    def _handle_resume(self, run_id, options, execution_guard):
        from ..api.identity import current_identity
        actor = current_identity().get("actor_id")
        if actor:
            options["actor_id"] = actor
        control = self.runtime_service.control_plane
        with control.executor.bind_execution_guard(execution_guard):
            execution_guard()
            state = control.resume_published_run(run_id, **options)
            execution_guard()
        # A legacy repair may return without consuming this gate. Confirm the saved choice.
        vote_recorded = actor and any(e.get("type") == "gate_vote_recorded" and e.get("actor_id") == actor
                                      for e in state.get("events", [])[-1:])
        if not vote_recorded and service_module.last_recorded_approval(state) is not options["approved"]:
            raise service_module.WebhookError("requested decision not recorded; review the current gate", 409)
        return {"run_id": run_id, "status": str(state["status"]), "approved": options["approved"]}

    def _handle_trigger_lookup(self, parts, *, find_run=False):
        """Find saved trigger evidence without admitting or replaying execution."""
        label = "trigger run evidence" if find_run else "trigger receipt"
        if denied := self._authentication_error():
            return denied
        target = service_module.urlsplit(self.path)
        if parts is None or target.query or target.fragment:
            raise service_module.WebhookError(f"{label} not found", 404)
        if self.command != "POST":
            return self._send_json(405, {"error": f"{label} lookup requires POST"}, headers={"Allow": "POST"})
        try:
            payload = read_contract(self, LOOKUP, "invalid trigger lookup envelope")
            payload.update(workflow_id=parts[0], version=parts[1])
            lookup = (self.runtime_service.control_plane.lookup_trigger_run if find_run
                      else self.runtime_service.control_plane.lookup_trigger_receipt)
            evidence = lookup(payload)
        except service_module.TriggerIdempotencyError:
            raise service_module.WebhookError(f"{label} cannot be confirmed", 409) from None
        except (ValueError, TypeError, RecursionError, OverflowError):
            raise service_module.WebhookError(f"{label} request rejected") from None
        except (OSError, service_module.sqlite3.Error):
            raise service_module.WebhookError(f"{label} unavailable", 503) from None
        if evidence is None:
            raise service_module.WebhookError(f"{label} not found", 404)
        # Use the same compact encoding as the bounded SQLite record so
        # a receipt at the byte limit still fits the service client limit.
        return self._send_json(200, evidence, compact=True)
