"""Temporary workspaces and workflow evidence for persistence tests."""
from functools import cached_property
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from scripts.skill2workflow_testing.service import approval_workflow


class StateWorkspaceTestCase(TestCase):
    @cached_property
    def root(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return Path(directory.name)


def cancellation_workflow(workflow_id, name):
    workflow = approval_workflow(workflow_id, name)
    for node in workflow["nodes"]:
        node["title"] = node["id"]
    workflow["nodes"][1]["connector"] = {"id": "manual", "kind": "manual"}
    workflow["edges"][1]["label"] = "approved"
    workflow["edges"][2]["label"] = "rejected"
    return workflow


def published_control(root, *workflows):
    from skill2workflow.control_plane import LocalControlPlane
    control = LocalControlPlane(root, storage="sqlite")
    for workflow in workflows:
        control.publish_workflow(workflow)
    return control
