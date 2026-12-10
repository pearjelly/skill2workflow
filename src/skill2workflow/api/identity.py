"""Request identity propagated into durable audit events and worker jobs."""
from contextlib import contextmanager
from contextvars import ContextVar


_identity = ContextVar("workflow_identity", default=None)


def current_identity() -> dict[str, str]:
    identity = dict(_identity.get() or {})
    if identity:
        from .tracing import active_context
        context = active_context()
        if context and context.is_valid:
            identity["trace_id"] = format(context.trace_id, "032x")
    return identity


@contextmanager
def bound_identity(*, actor_id=None, tenant_id=None, trace_id=None):
    token = _identity.set({key: value for key, value in
                           (("actor_id", actor_id), ("tenant_id", tenant_id), ("trace_id", trace_id)) if value})
    try:
        yield
    finally:
        _identity.reset(token)
