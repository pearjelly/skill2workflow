"""Versioned node names shared by the DSL models and the offline editor build."""
from typing import Literal, get_args


LegacyType = Literal["start", "step", "human_gate", "tool_call", "verification", "instruction", "decision", "failure", "end"]
ExtendedType = Literal["parallel", "for_each", "sub_workflow", "wait_signal", "timer"]


def workflow_node_types():
    legacy = get_args(LegacyType)
    return {
        "0.1.0": [kind for kind in legacy if kind != "decision"],
        "0.2.0": list(legacy),
        "0.3.0": sorted((*legacy, *get_args(ExtendedType))),
    }
