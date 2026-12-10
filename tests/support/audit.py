"""Real SQLite audit state shared by export and command-line verification tests."""
from skill2workflow.control_plane import LocalControlPlane
from tests.support.state import StateWorkspaceTestCase


def audit_event(kind, **fields):
    return {"type": kind, "workflow_id": "workflow_evidence", "workflow_version": "1.0.0",
            "run_id": "run_evidence", "timestamp": "2026-08-31T00:00:00Z", **fields}


class AuditWorkspaceCase(StateWorkspaceTestCase):
    @property
    def state(self):
        return self.root / "state"

    @property
    def output(self):
        return self.root / "audit.json"

    def append_events(self, *events, state=None):
        control = LocalControlPlane(state or self.state, storage="sqlite")
        for event in events:
            control.store.append_audit(event)
