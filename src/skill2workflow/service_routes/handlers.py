"""HTTP resources shared by the ASGI transport and embedded request handler."""
from .backup import BackupRoutes
from .ops import OpsRoutes
from .runs import RunRoutes
from .schedules import ScheduleRoutes
from .workflows import WorkflowRoutes


class ResourceHandlers(WorkflowRoutes, RunRoutes, ScheduleRoutes, BackupRoutes, OpsRoutes):
    """Bounded reads and guarded mutations independent of the HTTP listener."""
