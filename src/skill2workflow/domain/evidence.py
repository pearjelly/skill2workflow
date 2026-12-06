"""The offline audit evidence format shares the service's redacted audit page."""

from decimal import Decimal
from itertools import pairwise
from typing import Annotated, Literal

from pydantic import BeforeValidator, Field, InstanceOf, WithJsonSchema, model_validator

from .api import APIModel
from .inventory import AuditEvent, AuditEventList, AuditWindow, Digest, Returned


class _LongInteger(Decimal):
    """An exact, linear-time representation for long integer tokens from JSON."""


def parse_evidence_integer(token):
    return int(token) if len(token) <= 128 else _LongInteger(token)


def _evidence_integer(minimum):
    return Annotated[int | InstanceOf[_LongInteger], Field(ge=minimum),
                     WithJsonSchema({"type": "integer", "minimum": minimum})]


Count = _evidence_integer(0)
Sequence = _evidence_integer(1)


def _legacy_returned(value):
    # Old evidence can encode this bounded count as 1.0. Keep wire SDK counts strict.
    if type(value) is float and value.is_integer() and 0 <= value <= 100:
        return int(value)
    return value


class EvidenceWindow(AuditWindow):
    total: Count
    returned: Annotated[Returned, BeforeValidator(_legacy_returned)]


class EvidenceEvent(AuditEvent):
    sequence: Sequence
    attempt: Count
    max_attempts: Count
    next_attempt: Count
    backoff_ms: Count


class EvidencePage(AuditEventList):
    events: list[EvidenceEvent] = Field(max_length=100)
    window: EvidenceWindow

    @model_validator(mode="after")
    def ordered_events(self):
        if any(left.sequence >= right.sequence for left, right in pairwise(self.events)):
            raise ValueError("events must be in increasing sequence order")
        return self


class EvidenceIntegrity(APIModel):
    schema_version: Literal["skill2workflow-audit-integrity-0.1.0"]
    status: Literal["valid"]
    algorithm: Literal["sha256-chain-v1"]
    event_count: Count
    head_digest: Digest | Literal[""]

    @model_validator(mode="after")
    def check_head(self):
        if bool(self.event_count) != bool(self.head_digest):
            raise ValueError("chain count and head do not agree")
        return self


AUDIT_EVIDENCE_SCHEMA_VERSION = "skill2workflow-audit-evidence-0.1.0"


class AuditEvidence(APIModel):
    model_config = {"title": "skill2workflow bounded local audit evidence"}
    schema_version: Literal[AUDIT_EVIDENCE_SCHEMA_VERSION]
    integrity: EvidenceIntegrity
    audit_page: EvidencePage
