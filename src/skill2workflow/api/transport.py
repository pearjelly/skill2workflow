"""Shared admission and response policy for runtime resource handlers."""
import json
import sqlite3
from functools import wraps
from typing import Annotated, Union

from pydantic import Field, TypeAdapter, ValidationError


def admitted(*, audit=None, empty=None, ready=False, scheduler=False, execution=False):
    """Apply resource guards in their wire order before invoking the operation."""
    def decorate(operation):
        @wraps(operation)
        def wrapped(resource, *args, **kwargs):
            if execution:
                kwargs["execution_guard"] = resource.runtime_service.scheduler.capture_execution_guard()
            if scheduler:
                guard = resource._recurring_operator_write_guard()
                if guard is None:
                    return
                kwargs["lease_guard"] = guard
            elif (ready or execution) and resource.runtime_service.readiness()[0] != 200:
                resource._send_json(503, {"error": "service is not ready"})
                return
            if not resource._authenticate(audit):
                return
            if empty and not resource._empty_request(empty):
                return
            return operation(resource, *args, **kwargs)
        return wrapped
    return decorate


def read_contract(resource, contract, message):
    from .. import service
    body = service.read_request_body(resource)
    if not body:
        if contract.body_required:
            raise ValueError(message)
        return contract.parse({}, message)
    try:
        payload = json.loads(body.decode("utf-8"), object_pairs_hook=service.request_json_object)
    except RecursionError:
        raise json.JSONDecodeError("JSON nesting exceeds the decoder limit", "", 0) from None
    return contract.parse(payload, message)


def projection(contract, *, label=None, missing=None, missing_file=None, bad_request=False, compact=False):
    """Serialize a bounded projection with its registered wire budget and public errors."""
    label = label or contract.label
    shape = contract.responses[0] if len(contract.responses) == 1 else Annotated[Union[contract.responses], Field(discriminator="schema_version")]
    validate = TypeAdapter(shape).validate_python

    def decorate(read):
        @wraps(read)
        def wrapped(resource, *args, **kwargs):
            from .. import service
            try:
                value = read(resource, *args, **kwargs)
                validate(value)
                encoded = bounded_json(value, contract.byte_limit, f"{label} exceeds response limit", compact=compact)
            except service.WebhookError as error:
                resource._send_json(error.status_code, {"error": str(error)})
                return
            except ValidationError:
                resource._send_json(503, {"error": f"{label} unavailable"})
                return
            except ValueError as error:
                if missing and "version not found" in str(error).lower():
                    resource._send_json(404, {"error": missing})
                elif bad_request:
                    resource._send_json(400, {"error": str(error)})
                else:
                    resource._send_json(503, {"error": f"{label} unavailable"})
                return
            except (OSError, sqlite3.Error, RecursionError) as error:
                if missing_file and isinstance(error, FileNotFoundError):
                    resource._send_json(404, {"error": missing_file})
                else:
                    resource._send_json(503, {"error": f"{label} unavailable"})
                return
            resource._send_bytes(200, encoded)
        return wrapped
    return decorate


def discovery(contract, read, *, request_label=None, label=None, bad_request=False):
    """Bind an authenticated, empty-body GET to its discovery projection and page query."""
    from ..service_routes.pagination import PAGED_ROUTES
    from ..webhooks import WebhookError
    label = label or contract.label
    page = PAGED_ROUTES.get(contract.operation)

    @admitted(empty=f"{request_label or label} request must not include a body")
    @projection(contract, label=label, bad_request=bad_request)
    def handle(request, *args, **kwargs):
        try:
            options = page.parse(request.path) if page else {}
        except ValueError as error:
            raise WebhookError(str(error), status_code=400) from error
        return read(request.runtime_service, *args, **kwargs, **options)
    return handle


class ResourceTransport:
    def _authenticate(self, audit_route=None):
        result = getattr(self, "authentication", None)
        if result is None:
            result = self.runtime_service.authenticator.authenticate(self.headers.get("Authorization", ""))
        accepted, reason = result
        if audit_route is not None:
            audit = self.runtime_service.control_plane.record_ingress_authentication
            if accepted:
                audit(True, self.command, audit_route)
            else:
                audit(False, self.command, audit_route, reason=reason)
        if accepted:
            return True
        if reason == "provider_unavailable":
            self._send_json(503, {"error": "authentication unavailable"})
        else:
            self._send_json(401, {"error": "authentication required"}, headers={"WWW-Authenticate": "Bearer"})
        return False

    def _empty_request(self, message):
        from ..service import _content_length, WebhookError
        try:
            if _content_length(self) == 0:
                return True
            self._send_json(400, {"error": message})
        except WebhookError as error:
            self._send_json(error.status_code, {"error": str(error)})
        return False

    def _send_json(self, status_code, payload, headers=None, *, compact=False):
        data = encode_json(payload, compact=compact)
        self._send_bytes(status_code, data, "application/json", headers)

    def _send_text(self, status_code, payload):
        self._send_bytes(status_code, payload.encode("utf-8"), "text/plain; version=0.0.4; charset=utf-8")


def encode_json(payload, *, compact=False):
    options = {"separators": (",", ":")} if compact else {"indent": 2}
    return json.dumps(payload, ensure_ascii=False, **options).encode("utf-8")


def bounded_json(payload, limit, message, *, compact=False):
    data = encode_json(payload, compact=compact)
    if len(data) > limit:
        raise ValueError(message)
    return data
