"""Versioned retention policies shared by the CLI, HTTP admission and schema export."""
from datetime import datetime, timezone
from typing import Annotated, Literal

from pydantic import AfterValidator, Field, TypeAdapter, ValidationError, WithJsonSchema
from .api import RequestFields


LEGACY_RETENTION_POLICY_SCHEMA_VERSION = "skill2workflow-retention-policy-0.1.0"
CANCELLATION_RETENTION_POLICY_SCHEMA_VERSION = "skill2workflow-retention-policy-0.2.0"
RETENTION_POLICY_SCHEMA_VERSION = "skill2workflow-retention-policy-0.3.0"
BACKUP_RETENTION_POLICY_SCHEMA_VERSION = "skill2workflow-backup-retention-policy-0.1.0"
MAX_BACKUP_LIST_ITEMS = 1000
LEGACY_TERMINAL_RUN_STATUSES = ("completed", "failed")
CANCELLATION_TERMINAL_RUN_STATUSES = (*LEGACY_TERMINAL_RUN_STATUSES, "cancelled")
TERMINAL_RUN_STATUSES = (*CANCELLATION_TERMINAL_RUN_STATUSES, "interrupted")
TERMINAL_DISPATCH_STATUSES = ("completed", "failed", "skipped", "uncertain")


def utc_timestamp(value):
    if not isinstance(value, str):
        raise ValueError("timestamp must be a string")
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("timestamp must include a time zone")
    try:
        return stamp.astimezone(timezone.utc).isoformat()
    except OverflowError:
        raise ValueError("timestamp is out of range") from None


Timestamp = Annotated[str, AfterValidator(utc_timestamp), Field(json_schema_extra={"format": "date-time"})]


def _statuses(values):
    def validate(items):
        if tuple(items) != values:
            raise ValueError("terminal statuses do not match the policy version")
        return items
    return Annotated[list[str], AfterValidator(validate), WithJsonSchema({
        "type": "array", "minItems": len(values), "maxItems": len(values),
        "prefixItems": [{"const": value} for value in values], "items": False,
    })]


class LegacyLimits(RequestFields):
    delete_before: Timestamp
    terminal_run_statuses: _statuses(LEGACY_TERMINAL_RUN_STATUSES)
    terminal_dispatch_statuses: _statuses(TERMINAL_DISPATCH_STATUSES)


class CancellationLimits(LegacyLimits):
    terminal_run_statuses: _statuses(CANCELLATION_TERMINAL_RUN_STATUSES)


class CurrentLimits(LegacyLimits):
    terminal_run_statuses: _statuses(TERMINAL_RUN_STATUSES)


class LegacyPolicy(RequestFields):
    schema_version: Literal[LEGACY_RETENTION_POLICY_SCHEMA_VERSION]
    retention: LegacyLimits


class CancellationPolicy(RequestFields):
    schema_version: Literal[CANCELLATION_RETENTION_POLICY_SCHEMA_VERSION]
    retention: CancellationLimits


class CurrentPolicy(RequestFields):
    schema_version: Literal[RETENTION_POLICY_SCHEMA_VERSION]
    retention: CurrentLimits


class BackupLimits(RequestFields):
    expire_before: Timestamp
    minimum_keep: Annotated[int, Field(ge=1, le=MAX_BACKUP_LIST_ITEMS)]


class BackupPolicy(RequestFields):
    schema_version: Literal[BACKUP_RETENTION_POLICY_SCHEMA_VERSION]
    retention: BackupLimits


RunRetentionPolicy = Annotated[LegacyPolicy | CancellationPolicy | CurrentPolicy, Field(discriminator="schema_version")]
RUN_POLICY = TypeAdapter(RunRetentionPolicy)
BACKUP_POLICY = TypeAdapter(BackupPolicy)


def normalize(policy, adapter):
    try:
        return adapter.validate_python(policy)
    except ValidationError as error:
        issue = error.errors(include_input=False, include_context=False, include_url=False)[0]
        path = issue["loc"]
        field = path[-1] if path else None
        if adapter is BACKUP_POLICY:
            scope = "backup retention"
            messages = {"minimum_keep": f"backup retention minimum_keep must be an integer from 1 through {MAX_BACKUP_LIST_ITEMS}",
                        "expire_before": "backup retention expire_before must be a timezone-aware ISO-8601 timestamp",
                        "schema_version": f"backup retention policy schema_version must be {BACKUP_RETENTION_POLICY_SCHEMA_VERSION}"}
        else:
            scope = "retention"
            messages = {"delete_before": "retention delete_before must be an aware ISO-8601 timestamp",
                        "terminal_dispatch_statuses": "retention terminal_dispatch_statuses must be completed, failed, skipped, and uncertain",
                        "terminal_run_statuses": "retention terminal_run_statuses do not match the policy version",
                        "schema_version": "retention policy schema_version must be a supported version"}
        if issue["type"].startswith("union_tag"):
            field = "schema_version"
        fallback = (f"{scope} policy retention section has an invalid shape" if "retention" in path else
                    f"{scope} policy must contain only schema_version and retention")
        raise ValueError(messages.get(field, fallback)) from None
