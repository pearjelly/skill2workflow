"""Record request latency and accept W3C trace context through optional OpenTelemetry."""
import time
from contextlib import nullcontext, suppress

from starlette.datastructures import MutableHeaders

from ..service_routes import request_route
from .auth import request_identity

try:
    from opentelemetry import trace
    from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
except ImportError:
    trace = None


class RequestMetrics:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        binding = request_route(scope)
        route = binding.label
        started = time.monotonic()
        status = 500

        async def capture(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = MutableHeaders(scope=message)
                headers.setdefault("Cache-Control", "no-store")
                headers.setdefault("X-Content-Type-Options", "nosniff")
            await send(message)

        carrier = {k.decode("ascii"): v.decode("latin-1") for k, v in scope["headers"] if k == b"traceparent"}
        span = nullcontext() if trace is None else trace.get_tracer("skill2workflow.api").start_as_current_span(
            route, context=TraceContextTextMapPropagator().extract(carrier), kind=trace.SpanKind.SERVER, record_exception=False, set_status_on_exception=False,
            attributes={"http.request.method": scope["method"]})
        async with request_identity(scope, binding) as denial:
            runtime = scope.get("tenant_runtime") or scope["app"].state.runtime
            telemetry = runtime.telemetry
            tracked = False
            with span as active:
                with suppress(Exception):
                    if route not in {"health", "readiness", "metrics"}:
                        tracked = telemetry.begin_request(route)
                try:
                    await (self.app if denial is None else denial)(scope, receive, capture)
                finally:
                    # A stream stays in flight until its iterator ends or its client disconnects.
                    seconds = time.monotonic() - started
                    with suppress(Exception):
                        telemetry.end_request(tracked)
                        telemetry.observe_http(route, status)
                        telemetry.observe_latency(route, seconds)
                        if runtime.event_logger:
                            runtime.event_logger.request_completed(method=scope["method"], route=route,
                                                                 status_code=status, duration_ms=seconds * 1000)
                    if active:
                        active.set_attribute("http.response.status_code", status)
