"""Source bounds and value-free locations for reviewing a compiled Skill."""

from typing import Optional


MAX_SKILL_FILE_BYTES = 2 * 1024 * 1024


def node_source(node: dict) -> dict:
    """Read recorded source metadata, including fields from older DSL producers."""
    metadata = node.get("metadata")
    source = metadata.get("source") if isinstance(metadata, dict) else None
    return source if isinstance(source, dict) else {}


def recorded_skill_line(node: dict) -> Optional[int]:
    """Return recorded provenance, not a verified position in a current file."""
    source = node_source(node)
    if source.get("kind") != "ordered_step":
        return None
    line = source.get("line")
    return line if type(line) is int and 1 <= line <= MAX_SKILL_FILE_BYTES else None


def source_field_hint(node: dict, index: int, *fields: str, include_line: bool = True) -> str:
    """Locate a compiled node using only DSL field names and array indices from the caller."""
    pointer = "/".join(("", "nodes", str(index), *fields))
    line = recorded_skill_line(node) if include_line else None
    origin = f" (recorded Skill line {line})" if line is not None else ""
    return f"Source field: {pointer}{origin}."
