"""Runs HTTP resource handlers; transport policy stays in dispatch."""

from __future__ import annotations

from urllib.parse import parse_qsl

from .. import service as service_module


class RunRoutes:
    def _handle_run_detail(self, run_id: str):
        """Serve a bounded status projection for one authenticated run."""

        authenticated, reason = self.runtime_service.authenticator.authenticate(
            self.headers.get("Authorization", "")
        )
        if not authenticated:
            status_code = 503 if reason == "provider_unavailable" else 401
            self._send_json(
                status_code,
                {
                    "error": "authentication unavailable"
                    if status_code == 503
                    else "authentication required"
                },
                headers={"WWW-Authenticate": "Bearer"}
                if status_code == 401
                else None,
            )
            return
        try:
            content_length = service_module._content_length(self)
        except service_module.WebhookError as error:
            self._send_json(error.status_code, {"error": str(error)})
            return
        if content_length != 0:
            self._send_json(
                400,
                {"error": "run detail request must not include a body"},
            )
            return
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
            encoded = service_module.json.dumps(detail, ensure_ascii=False, indent=2).encode("utf-8")
            if len(encoded) > service_module.MAX_RUN_DETAIL_RESPONSE_BYTES:
                raise ValueError("run detail exceeds response limit")
        except FileNotFoundError:
            self._send_json(404, {"error": "run not found"})
            return
        except (ValueError, OSError, service_module.sqlite3.Error):
            self._send_json(503, {"error": "run detail unavailable"})
            return
        self._send_json(200, detail)

    def _handle_run_list(self):
        """Serve a bounded, redacted list for run discovery."""

        authenticated, reason = self.runtime_service.authenticator.authenticate(
            self.headers.get("Authorization", "")
        )
        if not authenticated:
            status_code = 503 if reason == "provider_unavailable" else 401
            self._send_json(
                status_code,
                {
                    "error": "authentication unavailable"
                    if status_code == 503
                    else "authentication required"
                },
                headers={"WWW-Authenticate": "Bearer"}
                if status_code == 401
                else None,
            )
            return
        try:
            content_length = service_module._content_length(self)
        except service_module.WebhookError as error:
            self._send_json(error.status_code, {"error": str(error)})
            return
        if content_length != 0:
            self._send_json(400, {"error": "run list request must not include a body"})
            return
        try:
            payload = service_module.build_run_list_from_control(
                self.runtime_service.control_plane,
                max_items=service_module.MAX_RUN_LIST_ITEMS,
            )
            encoded = service_module.json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            if len(encoded) > service_module.MAX_RUN_LIST_RESPONSE_BYTES:
                raise ValueError("run list exceeds response limit")
        except (ValueError, OSError, service_module.sqlite3.Error):
            self._send_json(503, {"error": "run list unavailable"})
            return
        self._send_json(200, payload)

    def _handle_run_page(self):
        """Serve a filtered, cursor-paged redacted run projection."""

        authenticated, reason = self.runtime_service.authenticator.authenticate(
            self.headers.get("Authorization", "")
        )
        if not authenticated:
            status_code = 503 if reason == "provider_unavailable" else 401
            self._send_json(
                status_code,
                {
                    "error": "authentication unavailable"
                    if status_code == 503
                    else "authentication required"
                },
                headers={"WWW-Authenticate": "Bearer"}
                if status_code == 401
                else None,
            )
            return
        try:
            content_length = service_module._content_length(self)
        except service_module.WebhookError as error:
            self._send_json(error.status_code, {"error": str(error)})
            return
        if content_length != 0:
            self._send_json(400, {"error": "run page request must not include a body"})
            return
        try:
            query = service_module._run_page_query(self.path)
            payload = service_module.build_run_page_from_control(
                self.runtime_service.control_plane,
                max_items=query["max_items"],
                cursor=query["cursor"],
                status=query["status"],
                workflow_id=query["workflow_id"],
            )
            encoded = service_module.json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            if len(encoded) > service_module.MAX_RUN_PAGE_RESPONSE_BYTES:
                raise ValueError("run page exceeds response limit")
        except ValueError as error:
            self._send_json(400, {"error": str(error)})
            return
        except (OSError, service_module.sqlite3.Error):
            self._send_json(503, {"error": "run page unavailable"})
            return
        self._send_json(200, payload)

    def _handle_webhook(self):
        readiness_status, _ = self.runtime_service.readiness()
        if readiness_status != 200:
            self._send_json(503, {"error": "service is not ready"})
            return
        authenticated, reason = self.runtime_service.authenticator.authenticate(
            self.headers.get("Authorization", "")
        )
        route = service_module._request_route(self.command, service_module.urlsplit(self.path).path)
        if not authenticated:
            self.runtime_service.control_plane.record_ingress_authentication(
                False,
                self.command,
                route,
                reason=reason,
            )
            status_code = 503 if reason == "provider_unavailable" else 401
            error_message = (
                "authentication unavailable"
                if status_code == 503
                else "authentication required"
            )
            self._send_json(
                status_code,
                {"error": error_message},
                headers={"WWW-Authenticate": "Bearer"} if status_code == 401 else None,
            )
            return
        self.runtime_service.control_plane.record_ingress_authentication(
            True,
            self.command,
            route,
        )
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
        authenticated, reason = self.runtime_service.authenticator.authenticate(
            self.headers.get("Authorization", "")
        )
        if not authenticated:
            self.runtime_service.control_plane.record_ingress_authentication(
                False,
                self.command,
                "run_cancel",
                reason=reason,
            )
            status_code = 503 if reason == "provider_unavailable" else 401
            self._send_json(
                status_code,
                {
                    "error": "authentication unavailable"
                    if status_code == 503
                    else "authentication required"
                },
                headers={"WWW-Authenticate": "Bearer"}
                if status_code == 401
                else None,
            )
            return
        self.runtime_service.control_plane.record_ingress_authentication(
            True,
            self.command,
            "run_cancel",
        )
        try:
            body = service_module.read_request_body(self)
            if not body:
                raise ValueError("run cancellation body must be an empty JSON object")
            payload = service_module.json.loads(body.decode("utf-8"), object_pairs_hook=service_module.request_json_object)
            if payload != {}:
                raise ValueError("run cancellation body must be an empty JSON object")
            with self.runtime_service.control_plane.executor.bind_execution_guard(execution_guard):
                execution_guard()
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
        authenticated, reason = self.runtime_service.authenticator.authenticate(
            self.headers.get("Authorization", "")
        )
        if not authenticated:
            self.runtime_service.control_plane.record_ingress_authentication(
                False,
                self.command,
                "run_resume",
                reason=reason,
            )
            status_code = 503 if reason == "provider_unavailable" else 401
            self._send_json(
                status_code,
                {
                    "error": "authentication unavailable"
                    if status_code == 503
                    else "authentication required"
                },
                headers={"WWW-Authenticate": "Bearer"}
                if status_code == 401
                else None,
            )
            return
        self.runtime_service.control_plane.record_ingress_authentication(
            True,
            self.command,
            "run_resume",
        )
        try:
            body = service_module.read_request_body(self)
            if not body:
                raise ValueError("run resume body must contain approved boolean")
            payload = service_module.json.loads(body.decode("utf-8"), object_pairs_hook=service_module.request_json_object)
            if (
                not isinstance(payload, dict)
                or set(payload) not in ({"approved"}, {"approved", "expected_waiting_sequence"})
                or not isinstance(payload["approved"], bool)
            ):
                raise ValueError("run resume body must contain approved boolean")
            resume_options = {}
            if 'expected_waiting_sequence' in payload:
                try:
                    resume_options['expected_waiting_sequence'] = service_module.normalize_expected_waiting_sequence(
                        payload['expected_waiting_sequence'])
                except ValueError:
                    raise ValueError('run resume body must contain approved boolean') from None
            with self.runtime_service.control_plane.executor.bind_execution_guard(execution_guard):
                execution_guard()
                state = self.runtime_service.control_plane.resume_published_run(
                    run_id,
                    approved=payload["approved"],
                    **resume_options,
                )
                execution_guard()
            # A legacy unbound call can return after repairing the previous
            # gate's audit, without consuming the current gate. Never echo
            # its requested choice as though that choice was recorded.
            if service_module.last_recorded_approval(state) is not payload["approved"]:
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
        authenticated, reason = self.runtime_service.authenticator.authenticate(self.headers.get("Authorization", ""))
        if not authenticated:
            if reason == "provider_unavailable":
                self._send_json(503, {"error": "authentication unavailable"})
            else:
                self._send_json(401, {"error": "authentication required"}, headers={"WWW-Authenticate": "Bearer"})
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
            if not isinstance(payload, dict) or set(payload) != {"source", "idempotency_key", "input"}:
                raise ValueError("invalid trigger lookup envelope")
            source, key = payload["source"], payload["idempotency_key"]
            if (not isinstance(source, str) or not 1 <= len(source) <= 128
                    or any(ord(char) < 0x20 or ord(char) == 0x7F for char in source)
                    or not isinstance(key, str) or not key or not isinstance(payload["input"], dict)):
                raise ValueError("invalid trigger lookup envelope")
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
