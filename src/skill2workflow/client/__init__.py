"""Public Python client for the authenticated skill2workflow service."""
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .sdk import WorkflowClient as WorkflowClient

__all__ = ["WorkflowClient"]


def __getattr__(name):
    if name == "WorkflowClient":
        from .sdk import WorkflowClient
        return WorkflowClient
    raise AttributeError(name)
