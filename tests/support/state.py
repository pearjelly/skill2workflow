"""Temporary workspaces and workflow evidence for persistence tests."""
from functools import cached_property
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from scripts.skill2workflow_testing.service import cancellation_workflow as cancellation_workflow


class StateWorkspaceTestCase(TestCase):
    @cached_property
    def root(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return Path(directory.name)


def published_control(root, *workflows):
    from skill2workflow.control_plane import LocalControlPlane
    control = LocalControlPlane(root, storage="sqlite")
    for workflow in workflows:
        control.publish_workflow(workflow)
    return control
