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
                kwargs["lease_guard"] = resource.runtime_service.scheduler.capture_operator_write_guard()
            if (scheduler or ready or execution) and resource.runtime_service.readiness()[0] != 200:
                from ..webhooks import WebhookError
                raise WebhookError("service is not ready", 503)
            if denied := resource._authentication_error(audit):
                return denied
            if empty:
                resource._require_empty(empty)
            return operation(resource, *args, **kwargs)
        return wrapped
    return decorate


def read_contract(resource, contract, message, *, context=None, reject_envelope=False):
    from .. import service
    body = service.read_request_body(resource)
    try:
        payload = json.loads(body.decode("utf-8"), object_pairs_hook=service.request_json_object) if body else {}
    except RecursionError:
        raise json.JSONDecodeError("JSON nesting exceeds the decoder limit", "", 0) from None
    try:
        if not body and contract.body_required:
            raise ValueError(message)
        return contract.parse(payload, message, context=context)
    except ValueError:
        if reject_envelope:
            raise service.WebhookError(message) from None
        raise


def mutation(contract, required, failure, *, context=None):
    """Read and confirm a bounded write using its registered envelope and domain error policy."""
    def decorate(commit):
        @wraps(commit)
        def handle(resource, *args, **kwargs):
            from .. import service
            try:
                payload = read_contract(resource, contract.request, required, context=context, reject_envelope=True)
                result = commit(resource, payload, *args, **kwargs)
                data = bounded_json(result, contract.byte_limit, contract.label + " exceeds response limit")
            except (OSError, sqlite3.Error):
                raise service.WebhookError(contract.label + " unavailable", 503) from None
            except (ValueError, TypeError, OverflowError, RecursionError) as error:
                status, message = failure(error)
                raise service.WebhookError(message, status) from None
            return resource._send_bytes(200, data)
        return handle
    return decorate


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
            except ValidationError:
                raise service.WebhookError(f"{label} unavailable", 503) from None
            except ValueError as error:
                if missing and "version not found" in str(error).lower():
                    raise service.WebhookError(missing, 404) from None
                if bad_request:
                    raise service.WebhookError(str(error)) from None
                raise service.WebhookError(f"{label} unavailable", 503) from None
            except (OSError, sqlite3.Error, RecursionError) as error:
                if missing_file and isinstance(error, FileNotFoundError):
                    raise service.WebhookError(missing_file, 404) from None
                raise service.WebhookError(f"{label} unavailable", 503) from None
            return resource._send_bytes(200, encoded)
        return wrapped
    return decorate


def read_query(parse, source, error_message=None):
    """Turn a rejected query into a 400, with the route's fixed or parser-supplied message."""
    from ..webhooks import WebhookError
    try:
        return parse(source)
    except ValueError as error:
        if error_message:
            raise WebhookError(error_message) from None
        raise WebhookError(str(error)) from error


def discovery(contract, read, *, request_label=None, label=None, bad_request=False):
    """Bind an authenticated, empty-body GET to its discovery projection and page query."""
    from ..service_routes.pagination import PAGED_ROUTES
    label = label or contract.label
    page = PAGED_ROUTES.get(contract.operation)

    @admitted(empty=f"{request_label or label} request must not include a body")
    @projection(contract, label=label, bad_request=bad_request)
    def handle(request, *args, **kwargs):
        options = read_query(page.parse, request.path) if page else {}
        return read(request.runtime_service, *args, **kwargs, **options)
    return handle


class ResourceTransport:
    def _authentication_error(self, audit_route=None):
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
            return None
        if reason == "provider_unavailable":
            return self._send_json(503, {"error": "authentication unavailable"})
        return self._send_json(401, {"error": "authentication required"}, headers={"WWW-Authenticate": "Bearer"})

    def _require_empty(self, message):
        from ..webhooks import _content_length, WebhookError
        if _content_length(self):
            raise WebhookError(message)

    def _send_json(self, status_code, payload, headers=None, *, compact=False):
        data = encode_json(payload, compact=compact)
        return self._send_bytes(status_code, data, "application/json", headers)

    def _send_text(self, status_code, payload):
        return self._send_bytes(status_code, payload.encode("utf-8"), "text/plain; version=0.0.4; charset=utf-8")


def encode_json(payload, *, compact=False, allow_nan=True):
    options = {"separators": (",", ":")} if compact else {"indent": 2}
    return json.dumps(payload, ensure_ascii=False, allow_nan=allow_nan, **options).encode("utf-8")


def bounded_json(payload, limit, message, *, compact=False, allow_nan=True):
    data = encode_json(payload, compact=compact, allow_nan=allow_nan)
    if len(data) > limit:
        raise ValueError(message)
    return data
