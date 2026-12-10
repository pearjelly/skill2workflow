"""Real local-echo bindings and controlled connector responses for runtime tests."""
import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tests.support.workflows import bearer_header

ECHO_FIXTURE = Path(__file__).resolve().parents[2] / "examples" / "connectors" / "local_echo_connector.py"


def local_echo_binding(source, handle="demo_api_token"):
    return {
        "id": "local_echo", "kind": "local_echo",
        "request": {"body": {"source": source}, "input_mapping": [
            {"from": "/input/customer_id", "to": "/body/customer_id", "required": True},
        ]},
        "credentials": [bearer_header(handle)],
    }


def load_echo_module():
    spec = importlib.util.spec_from_file_location("local_echo_connector", ECHO_FIXTURE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class WorkflowClock:
    def __init__(self):
        self.current = datetime(2026, 8, 13, tzinfo=timezone.utc)

    def __call__(self):
        return self.current.isoformat()

    def advance(self, milliseconds):
        self.current += timedelta(milliseconds=milliseconds)


class AdvancingConnectorRuntime:
    def __init__(self, clock, milliseconds=10):
        self.clock = clock
        self.milliseconds = milliseconds
        self.calls = 0

    def execute_connector(self, node, credential_provider=None, context=None):
        self.calls += 1
        self.clock.advance(self.milliseconds)
        return {
            "status": "completed",
            "connector": {"id": "http", "kind": "http"},
            "output": {"ok": True},
        }


class FailingConnectorRuntime:
    def __init__(self):
        self.calls = 0

    def execute_connector(self, node, credential_provider=None, context=None):
        self.calls += 1
        return {
            "status": "failed",
            "connector": {"id": "http", "kind": "http"},
            "error": "provider unavailable",
            "output": {},
        }
