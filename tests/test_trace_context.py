import unittest
from unittest.mock import patch


class TraceContextTests(unittest.TestCase):
    def test_durable_job_recreates_request_span_parent_and_injects_child(self):
        try:
            from opentelemetry.sdk.trace import TracerProvider
            from opentelemetry.sdk.trace.export import SimpleSpanProcessor
            from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
        except ImportError:
            self.skipTest("requires the otel extra")
        from opentelemetry import trace
        from skill2workflow.api.identity import bound_identity, current_identity
        from skill2workflow.api.tracing import job_identity, worker_span, client_headers
        provider = TracerProvider()
        self.addCleanup(provider.shutdown)
        exported = InMemorySpanExporter()
        provider.add_span_processor(SimpleSpanProcessor(exported))
        with patch.object(trace, "get_tracer", side_effect=provider.get_tracer):
            with bound_identity(actor_id="actor", tenant_id="default", trace_id="7"*32):
                with provider.get_tracer("test").start_as_current_span("request") as incoming:
                    trace_id = format(incoming.get_span_context().trace_id, "032x")
                    payload = job_identity()
                    self.assertEqual(current_identity()["trace_id"], trace_id)
            carrier = payload.pop("traceparent")
            with bound_identity(**payload), worker_span("trigger", carrier):
                with client_headers("POST", {"Authorization": "private-key"}) as headers:
                    self.assertEqual(headers["traceparent"].split("-")[1], trace_id)
                    self.assertEqual(headers["Authorization"], "private-key")
            spans = {s.name: s for s in exported.get_finished_spans()}
            self.assertEqual(spans["workflow.trigger"].parent.span_id, incoming.get_span_context().span_id)
            self.assertEqual(spans["HTTP POST"].parent.span_id, spans["workflow.trigger"].context.span_id)
            self.assertNotIn("private-key", str([s.attributes for s in spans.values()]))

    def test_two_service_lifetimes_flush_both_console_exports(self):
        import os
        import subprocess
        import sys
        from importlib.util import find_spec

        if find_spec("opentelemetry") is None or find_spec("opentelemetry.sdk") is None:
            self.skipTest("requires the otel extra")
        code = """
from skill2workflow.api.tracing import service_exporter
from opentelemetry import trace
for name in ("first-lifetime", "second-lifetime"):
    with service_exporter():
        with trace.get_tracer("test").start_as_current_span(name):
            pass
"""
        result = subprocess.run([sys.executable, "-c", code], env={**os.environ, "OTEL_TRACES_EXPORTER": "console"},
                                text=True, capture_output=True, timeout=12, check=True)
        self.assertEqual(result.stdout, "")
        for name in ("first-lifetime", "second-lifetime"):
            self.assertEqual(result.stderr.count(name), 1)
