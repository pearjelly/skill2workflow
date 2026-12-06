#!/usr/bin/env python3
"""Operate the controlled Lark/Feishu pilot from a source checkout."""

from pathlib import Path
import sys


REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from pilot_tools.controlled_lark_pilot import main


if __name__ == "__main__":
    raise SystemExit(main())
