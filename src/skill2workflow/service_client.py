"""Compatibility import for the authenticated service operations."""
import sys
from typing import TYPE_CHECKING

from .client import operations

if TYPE_CHECKING:
    from .client.operations import *  # noqa: F403 - historical public API

# Both published paths refer to one module, including embedded callers' patches.
sys.modules[__name__] = operations
