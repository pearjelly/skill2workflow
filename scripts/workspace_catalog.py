"""Read the editor catalog from the checked versioned DSL contracts without runtime dependencies."""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from skill2workflow.example_skills import EXAMPLE_WORKFLOW_NAMES

WORKFLOW_SCHEMAS = {
    "0.1.0": "workflow.schema.json",
    "0.2.0": "workflow-0.2.0.schema.json",
    "0.3.0": "workflow-0.3.0.schema.json",
}


def workspace_catalog():
    node_types = {}
    for version, filename in WORKFLOW_SCHEMAS.items():
        node = json.loads((ROOT / "schemas" / filename).read_bytes())["$defs"]["node"]
        if "discriminator" in node:
            node_types[version] = list(node["discriminator"]["mapping"])
        else:
            node_types[version] = node["properties"]["type"]["enum"]
    return {"examples": EXAMPLE_WORKFLOW_NAMES, "nodeTypes": node_types}


if __name__ == "__main__":
    print(json.dumps(workspace_catalog()))
