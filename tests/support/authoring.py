"""Workflow documents and the file boundaries of editor conversions."""
from tests.support.state import StateWorkspaceTestCase


class AuthoringCommandCase(StateWorkspaceTestCase):
    def conversion_inputs(self, *compile_flags):
        visualize = ("visualize", self.dsl, "--run-state", self.run)
        return (
            (("compile", self.skill, *compile_flags), self.skill, "Skill source"),
            (visualize, self.dsl, "Workflow DSL input"),
            (visualize, self.run, "run-state input"),
            (("write-back", self.dsl, self.graph), self.graph, "LiteGraph input"),
        )


def graph_node(graph, node_id):
    return next(node for node in graph["nodes"] if node["properties"]["workflow_node_id"] == node_id)


def dsl_node(workflow, node_id):
    return next(node for node in workflow["nodes"] if node["id"] == node_id)
