"""Temporary workspaces and workflow evidence for persistence tests."""
from functools import cached_property, partial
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


def publish_changing_input_alias(control, first, second):
    """Publish two input contracts, select the old one, and return the real promotion to the new version."""
    for workflow, field in ((first, "old"), (second, "new")):
        workflow["input_schema"] = {
            "type": "object", "properties": {field: {"type": "string"}},
            "required": [field], "additionalProperties": False,
        }
        control.publish_workflow(workflow)
    promote = partial(control.promote_workflow, first["workflow"]["id"], alias="production")
    promote(first["workflow"]["version"])
    return partial(promote, second["workflow"]["version"])
