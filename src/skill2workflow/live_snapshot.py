"""Compatibility import for live snapshot reads and private snapshot output."""
import sys
from typing import TYPE_CHECKING

from .client import snapshot

if TYPE_CHECKING:
    from .client.snapshot import *  # noqa: F403 - historical public API

sys.modules[__name__] = snapshot
