"""Read the fixed, bundled authoring examples without executing them."""

from pathlib import Path


EXAMPLE_SKILL_NAMES = (
    "approval-flow", "customer-service-escalation", "http-action-flow",
    "http-operation-retry", "operations-analysis", "risk-review", "risk-routing", "sales-follow-up", "two-stage-http",
)

EXAMPLE_WORKFLOW_NAMES = tuple(sorted((*EXAMPLE_SKILL_NAMES, "http-connector")))

# Offline preflight inputs, not execution defaults. http-connector is a
# DSL-only example: its required customer_id comes from a request mapping.
EXAMPLE_INPUTS = {
    "risk-routing": {"amount": 100},
    "http-action-flow": {"record_id": "demo-001", "title": "Review a demo task"},
    "http-connector": {"customer_id": "demo-customer-001"},
    "http-operation-retry": {"operation_id": "demo-operation-001", "title": "Review a demo operation"},
    "two-stage-http": {"case_id": "demo-001"},
}


def read_example_skill(name: str) -> str:
    if name not in EXAMPLE_SKILL_NAMES:
        raise ValueError("unknown example Skill; run example-skill to list available names")
    from .parser import read_skill_text

    package = Path(__file__).resolve().parent
    relative = Path("examples", "skills", name, "SKILL.md")
    data_path = Path("share", "skill2workflow") / relative
    adjacent = package.parent / data_path
    if adjacent.is_file():
        # pip --target moves both trees together; RECORD can still describe
        # pip's temporary prefix instead of the resulting flat installation.
        path = adjacent
    elif package.parent.name == "src" and (package.parent.parent / "pyproject.toml").is_file():
        path = package.parent.parent / relative
    else:
        # Resolve data relative to *this installation's* distribution record.
        # Do not pick a checkout from cwd or guess a global virtualenv prefix.
        from importlib.metadata import distributions

        # Other checkouts or wheels may be visible on sys.path even though
        # their module was not imported. Only this package's records apply.
        records = list(distributions(name="skill2workflow", path=[str(package.parent)]))
        if len(records) != 1:
            raise ValueError("bundled example Skill unavailable; reinstall skill2workflow")
        dist = records[0]
        suffix = data_path.parts
        members = [p for p in dist.files or () if p.parts[-len(suffix):] == suffix]
        if dist.locate_file("skill2workflow").resolve() != package or len(members) != 1:
            raise ValueError("bundled example Skill unavailable; reinstall skill2workflow")
        path = dist.locate_file(members[0])
    try:
        return read_skill_text(path)
    except (OSError, ValueError):
        raise ValueError("bundled example Skill unavailable; check the checkout or reinstall skill2workflow") from None
