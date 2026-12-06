"""Safe client and private output helpers for live operator snapshots."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Dict

from .._atomic_publish import staged_file
from ..dashboard import MAX_LIVE_SNAPSHOT_BYTES as MAX_LIVE_SNAPSHOT_BYTES
from ..domain.resources import SNAPSHOT
from .transport import ServiceActionError


def fetch_live_control_snapshot(service_url: str, token_file: Path) -> Dict[str, object]:
    """Fetch one bounded, redacted snapshot using the shared SDK transport."""
    try:
        return SNAPSHOT.document(service_url, token_file)
    except ServiceActionError as error:
        raise ValueError("live control snapshot unavailable") from error


def write_private_snapshot(path: Path, snapshot: Dict[str, object]) -> None:
    """Atomically publish a snapshot as an owner-only regular file."""

    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)

    def write(stream):
        json.dump(snapshot, stream, ensure_ascii=False, indent=2)
        stream.write("\n")

    with staged_file(output, write, mode=0o600, encoding="utf-8") as temporary:
        os.replace(temporary, output)
