"""Shape of a verified SQLite backup and its portable members."""
from pathlib import PurePosixPath
import re
from typing import Annotated, ClassVar, Literal, get_args

from pydantic import Field, ValidationError, model_validator

from .api import APIModel
from .inventory import Backup, BackupInventory, Count, Digest, TruncatedWindow
from .operations import BackupRetentionPlan
from .recurring import MAX_SCHEDULE_FILE_BYTES
from .retention import MAX_BACKUP_LIST_ITEMS, utc_timestamp
from ..artifact_io import MAX_WORKFLOW_ARTIFACT_BYTES
from ..state_layout import CURRENT_STATE_LAYOUT_VERSION, LEGACY_STATE_LAYOUT_VERSION, SPLIT_STATE_LAYOUT_VERSION, database_names


BACKUP_SCHEMA_VERSION = "skill2workflow-state-backup-0.1.0"
WORKSPACE_BACKUP_SCHEMA_VERSION = "skill2workflow-state-backup-0.2.0"
MAX_CONNECTOR_INVENTORY_BYTES = 32 * 1024 * 1024
BACKUP_LIST_SCHEMA_VERSION = "skill2workflow-state-backup-list-0.1.0"
BACKUP_RETENTION_PLAN_SCHEMA_VERSION = "skill2workflow-backup-retention-plan-0.1.0"
Layout = Literal[LEGACY_STATE_LAYOUT_VERSION, SPLIT_STATE_LAYOUT_VERSION, CURRENT_STATE_LAYOUT_VERSION]
_PATHS = {"sqlite": r"(?:state|control|runs|scheduler)\.sqlite3", "workflow_artifact": r"workflows/[^/\\]+/[^/\\]*\.json",
          "state_layout": r"state-layout\.json"}
_LIMITS = {"workflow_artifact": MAX_WORKFLOW_ARTIFACT_BYTES}
WORKSPACE_MEMBER_KINDS = ("schedule", "connectors")
_WORKSPACE_PATHS = {**_PATHS, "schedule": r"schedules/(?:[A-Za-z0-9_.-]|[^\x00-\x7f])+\.json",
                    "connectors": r"connectors\.json"}
_WORKSPACE_LIMITS = {**_LIMITS, "schedule": MAX_SCHEDULE_FILE_BYTES, "connectors": MAX_CONNECTOR_INVENTORY_BYTES}


def _when(field, value, constraints):
    return {"if": {"properties": {field: {"const": value}}}, "then": {"properties": constraints}}


def _member_config(paths, limits):
    rules = []
    for kind, pattern in paths.items():
        fields = {"path": {"pattern": f"^{pattern}$"}}
        if kind in limits:
            fields["size_bytes"] = {"maximum": limits[kind]}
        rules.append(_when("kind", kind, fields))
    return {"json_schema_extra": {"allOf": rules}}


def workflow_artifact_path(value):
    """Canonical artifact paths use two Unicode alphanumeric filename components."""
    if not isinstance(value, str) or not re.fullmatch(r"workflows/(?!\.{1,2}/)[\w.-]+/[\w.-]*\.json", value):
        raise ValueError("unsafe backup path")
    return PurePosixPath(value)


class BackupMember(APIModel):
    path: Annotated[str, Field(pattern="^(?:" + "|".join(_PATHS.values()) + ")$")]
    kind: Literal["sqlite", "workflow_artifact", "state_layout"]
    size_bytes: Count
    sha256: Digest
    member_paths: ClassVar = _PATHS
    member_limits: ClassVar = _LIMITS
    model_config = _member_config(_PATHS, _LIMITS)

    @model_validator(mode="after")
    def check_member(self):
        if self.kind == "workflow_artifact":
            workflow_artifact_path(self.path)
        elif not re.fullmatch(self.member_paths[self.kind], self.path):
            raise ValueError("unsafe backup path")
        limit = self.member_limits.get(self.kind)
        if limit is not None and self.size_bytes > limit:
            label = {"workflow_artifact": "workflow artifact", "schedule": "schedule", "connectors": "connector inventory"}
            raise ValueError(f"{label[self.kind]} exceeds {limit} bytes")
        return self


class WorkspaceBackupMember(BackupMember):
    path: Annotated[str, Field(pattern="^(?:" + "|".join(_WORKSPACE_PATHS.values()) + ")$")]
    kind: Literal["sqlite", "workflow_artifact", "state_layout", "schedule", "connectors"]
    member_paths: ClassVar = _WORKSPACE_PATHS
    member_limits: ClassVar = _WORKSPACE_LIMITS
    model_config = _member_config(_WORKSPACE_PATHS, _WORKSPACE_LIMITS)


def _layout_rule(layout):
    count = len(database_names(layout))
    fields = {"database_count": {"const": count}, "files": {"minItems": max(2, count)}}
    if layout != LEGACY_STATE_LAYOUT_VERSION:
        fields["scheduler_database_synthesized"] = {"const": False}
    return _when("state_layout_version", layout, fields)


class BackupManifest(APIModel):
    schema_version: Literal[BACKUP_SCHEMA_VERSION]
    state_layout_version: Layout
    created_at: str = Field(json_schema_extra={"format": "date-time"})
    storage: Literal["sqlite"]
    database_count: int = Field(json_schema_extra={"enum": [1, 3]})
    workflow_artifact_count: Count
    scheduler_leases_cleared: bool = Field(json_schema_extra={"const": True})
    scheduler_database_synthesized: bool
    files: list[BackupMember] = Field(min_length=2, fail_fast=True)
    model_config = {"json_schema_extra": {"allOf": [_layout_rule(layout) for layout in get_args(Layout)]}}

    @model_validator(mode="after")
    def check_layout(self):
        count = len(database_names(self.state_layout_version))
        if self.database_count != count or len(self.files) < count:
            raise ValueError("backup database_count does not match the layout")
        if self.scheduler_database_synthesized and self.state_layout_version != LEGACY_STATE_LAYOUT_VERSION:
            raise ValueError("current-layout backup cannot claim a synthesized scheduler database")
        if not self.scheduler_leases_cleared:
            raise ValueError("backup must declare cleared scheduler leases")
        try:
            utc_timestamp(self.created_at)
        except ValueError:
            raise ValueError("backup created_at must be a timezone-aware ISO-8601 timestamp") from None
        return self

    @classmethod
    def check(cls, document):
        try:
            cls.model_validate(document)
        except ValidationError as error:
            issue = error.errors(include_input=False, include_url=False)[0]
            if issue["type"] == "value_error":
                raise ValueError(str(issue["ctx"]["error"])) from None
            path = issue["loc"]
            field = path[-1] if path else None
            message = {"path": "unsafe backup path", "state_layout_version": "backup state_layout_version is unsupported",
                       "sha256": "backup file sha256 must be a lowercase SHA-256 digest",
                       "size_bytes": "backup file size_bytes must be a non-negative integer"}
            raise ValueError(message.get(field, "backup manifest has an invalid shape")) from None


class WorkspaceBackupManifest(BackupManifest):
    schema_version: Literal[WORKSPACE_BACKUP_SCHEMA_VERSION]
    files: list[WorkspaceBackupMember] = Field(min_length=2, fail_fast=True)
    local_schedule_count: Count
    connector_inventory: bool

    @model_validator(mode="after")
    def check_workspace(self):
        if sum(file.kind == "schedule" for file in self.files) != self.local_schedule_count:
            raise ValueError("backup local schedule count does not match manifest")
        if sum(file.kind == "connectors" for file in self.files) != self.connector_inventory:
            raise ValueError("backup connector inventory does not match manifest")
        return self


BackupName = Annotated[str, Field(min_length=1, max_length=255)]


class NamedBackup(Backup):
    name: BackupName


class LocalBackupWindow(TruncatedWindow):
    max_items: Annotated[int, Field(ge=1, le=MAX_BACKUP_LIST_ITEMS)]
    returned: Annotated[int, Field(ge=0, le=MAX_BACKUP_LIST_ITEMS)]


class LocalBackupInventory(BackupInventory):
    model_config = {"title": "skill2workflow bounded local state-backup inventory"}
    schema_version: Literal[BACKUP_LIST_SCHEMA_VERSION]
    backups: list[NamedBackup] = Field(max_length=MAX_BACKUP_LIST_ITEMS)
    window: LocalBackupWindow


class RetentionEntry(APIModel):
    name: BackupName
    status: Literal["valid", "invalid"]
    created_at: str
    total_bytes: Count
    reason: Literal["invalid_backup", "minimum_keep", "expired_beyond_minimum_keep", "newer_than_expire_before"]


class LocalBackupPlan(BackupRetentionPlan):
    model_config = {"title": "skill2workflow local backup retention plan 0.1.0"}
    schema_version: Literal[BACKUP_RETENTION_PLAN_SCHEMA_VERSION]
    expire_before: str = Field(min_length=1, json_schema_extra={"format": "date-time"})
    inventory: LocalBackupWindow
    candidates: list[RetentionEntry] = Field(max_length=MAX_BACKUP_LIST_ITEMS)
    preserved: list[RetentionEntry] = Field(max_length=MAX_BACKUP_LIST_ITEMS)
