"""Build the editor catalog from the shared DSL node names without runtime dependencies."""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from skill2workflow.example_skills import EXAMPLE_WORKFLOW_NAMES
from skill2workflow.domain.node_types import workflow_node_types


def workspace_catalog():
    return {"examples": EXAMPLE_WORKFLOW_NAMES, "nodeTypes": workflow_node_types()}


if __name__ == "__main__":
    print(json.dumps(workspace_catalog()))
