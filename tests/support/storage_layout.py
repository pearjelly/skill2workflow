"""Fixtures that explicitly reproduce historical cross-database failure windows."""
from pathlib import Path

from skill2workflow.state_layout import SPLIT_STATE_LAYOUT_VERSION, write_state_layout_marker


def split_layout(root, storage="sqlite"):
    if storage in ("sqlite", "json"):
        write_state_layout_marker(Path(root), layout=SPLIT_STATE_LAYOUT_VERSION)
