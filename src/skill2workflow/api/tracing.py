"""Propagate only W3C trace context across the job and outbound HTTP boundaries."""
from contextlib import contextmanager, nullcontext

try:
    from opentelemetry import trace
    from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
except ImportError:
    trace = None


def active_context():
    return trace.get_current_span().get_span_context() if trace is not None else None


def job_identity():
    from .identity import current_identity
    identity = current_identity()
    if trace is not None:
        carrier = {}
        TraceContextTextMapPropagator().inject(carrier)
        if carrier.get("traceparent"):
            identity["traceparent"] = carrier["traceparent"]
    return identity


def worker_span(operation, parent):
    if trace is None:
        return nullcontext()
    carrier = {"traceparent": parent} if parent else {}
    return trace.get_tracer("skill2workflow.worker").start_as_current_span(
        "workflow." + operation, context=TraceContextTextMapPropagator().extract(carrier),
        kind=trace.SpanKind.CONSUMER, record_exception=False, set_status_on_exception=False)


@contextmanager
def client_headers(method, headers):
    if trace is None or not active_context().is_valid:
        yield headers
        return
    with trace.get_tracer("skill2workflow.connectors").start_as_current_span(
            "HTTP " + method, kind=trace.SpanKind.CLIENT, record_exception=False, set_status_on_exception=False):
        carrier = {}
        TraceContextTextMapPropagator().inject(carrier)
        outgoing = {k: v for k, v in headers.items() if k.casefold() != "traceparent"}
        yield {**outgoing, "traceparent": carrier["traceparent"]}


_owned_provider = None


@contextmanager
def service_exporter():
    """Configure the standalone process only when an exporter was requested."""
    global _owned_provider
    import os
    name = os.environ.get("OTEL_TRACES_EXPORTER", "none")
    if name == "none":
        yield
        return
    if name not in {"console", "otlp"}:
        raise ValueError("OTEL_TRACES_EXPORTER must be none, console or otlp")
    try:
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter
        if name == "otlp":
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    except ImportError:
        raise ValueError("install skill2workflow[otel] to enable the trace exporter") from None
    provider = trace.get_tracer_provider()
    if isinstance(provider, trace.ProxyTracerProvider):
        import sys
        exporter = ConsoleSpanExporter(out=sys.stderr) if name == "console" else OTLPSpanExporter()
        provider = TracerProvider(resource=Resource.create({"service.name": os.environ.get("OTEL_SERVICE_NAME", "skill2workflow")}))
        provider.add_span_processor(BatchSpanProcessor(exporter))
        trace.set_tracer_provider(provider)
        _owned_provider = provider
    try:
        yield
    finally:
        # The SDK owns process shutdown. Embedded services can restart in this
        # process and can also supply a provider with its own export policy.
        if provider is _owned_provider:
            provider.force_flush()
