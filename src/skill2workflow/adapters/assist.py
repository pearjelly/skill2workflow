"""Generate a source-linked review artifact before extracting executable DSL."""
import hashlib
import math

from ..artifact_io import workflow_content_checksum
from ..compiler import compile_checked_ir, validate_workflow_structured
from ..parser import parse_skill_text


_REVIEW = "skill2workflow-assisted-draft-0.1.0"
_SCHEMA = {"type": "object", "required": ["skill_markdown", "workflow_json", "confidence", "evidence"], "additionalProperties": False,
           "properties": {"skill_markdown": {"type": "string"}, "workflow_json": {"type": "string"}, "confidence": {"type": "number"},
                          "evidence": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                          "properties": {"line": {"type": "integer"}, "risk": {"type": "string"}},
                          "required": ["line", "risk"]}}}}
_INSTRUCTION = ("Draft a skill with a ## Steps section and numbered steps. Use explicit "
                "<!-- skill2workflow: human_gate --> for approvals. Keep external effects descriptive unless "
                "the source explicitly specifies them. Report confidence from 0 to 1 and point to original "
                "1-based source lines for assumptions, risk and human decisions. Set workflow_json to an empty "
                "string for a numbered skill. For a complex DAG, supply a serialized Workflow DSL 0.3.0 "
                "document under workflow_json and set skill_markdown to an empty string.")


def make_draft(text, profile, credentials):
    from .native import structured_model
    from ..connectors import ConnectorExecutionError
    if profile.provider not in ("openai", "anthropic", "openai_compatible"):
        raise ValueError("assisted compilation requires a model profile")
    try:
        suggestion, usage = structured_model(profile, _INSTRUCTION, {"source": text}, _SCHEMA, credentials)
    except ConnectorExecutionError as exc:
        raise ValueError(str(exc)) from None
    if not isinstance(suggestion, dict) or set(suggestion) != set(_SCHEMA["required"]):
        raise ValueError("invalid model draft")
    score, evidence = suggestion["confidence"], suggestion["evidence"]
    lines = len(text.splitlines())
    if (type(score) not in (int, float) or not math.isfinite(score) or not 0 <= score <= 1
            or not isinstance(evidence, list) or not 1 <= len(evidence) <= 128
            or not isinstance(suggestion["skill_markdown"], str) or any(
                not isinstance(item, dict) or set(item) != {"line", "risk"} or type(item["line"]) is not int
                or not 1 <= item["line"] <= lines or not isinstance(item["risk"], str) or not 1 <= len(item["risk"]) <= 1024
                for item in evidence)):
        raise ValueError("model draft has invalid source references or confidence")
    encoded = suggestion["workflow_json"]
    if not isinstance(encoded, str) or bool(encoded) == bool(suggestion["skill_markdown"]):
        raise ValueError("model must produce exactly one candidate")
    invalid_workflow = "model draft failed deterministic workflow validation"
    if encoded:
        from ..http_assertions import load_skill_json
        workflow = load_skill_json(encoded)
        if validate_workflow_structured(workflow):
            raise ValueError(invalid_workflow)
    else:
        ir = parse_skill_text(suggestion["skill_markdown"], require_ordered_steps=True)
        workflow = compile_checked_ir(ir, invalid=invalid_workflow)
    return {"schema_version": _REVIEW, "source_sha256": hashlib.sha256(text.encode()).hexdigest(),
            "confidence": score, "evidence": evidence, "usage": usage, "workflow": workflow,
            "candidate_checksum": workflow_content_checksum(workflow)}


def accept_draft(document, expected):
    workflow = document.get("workflow") if isinstance(document, dict) else None
    if (not isinstance(workflow, dict) or document.get("schema_version") != _REVIEW or
            expected != document.get("candidate_checksum") or expected != workflow_content_checksum(workflow)):
        raise ValueError("assisted draft differs from the reviewed candidate")
    if validate_workflow_structured(workflow):
        raise ValueError("assisted draft failed deterministic workflow validation")
    return workflow
