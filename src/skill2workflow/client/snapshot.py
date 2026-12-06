"""Safe client and private output helpers for live operator snapshots."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Dict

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
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{output.name}.",
        dir=str(output.parent),
    )
    temporary = Path(temporary_name)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            descriptor = -1
            json.dump(snapshot, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, output)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
