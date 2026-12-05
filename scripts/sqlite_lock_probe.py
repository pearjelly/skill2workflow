#!/usr/bin/env python3
"""Source-checkout entry point for the packaged SQLite concurrency probe."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from skill2workflow.sqlite_lock_probe import main  # noqa: E402


if __name__ == "__main__":
    sys.exit(main())
