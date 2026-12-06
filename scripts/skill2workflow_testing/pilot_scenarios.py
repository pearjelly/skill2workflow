"""Deterministic local pilot scenario pack."""

from __future__ import annotations

import argparse
import json
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List

from .connector_journey import connector_workflow, http_pilot_action, reset_fixture, write_json
from .pilot import DEFAULT_UI_URL, run_http_pilot, run_pilot_playbook


DEFAULT_PACK_WORK_DIR = Path(tempfile.gettempdir()) / "skill2workflow-pilot-pack"


@dataclass(frozen=True)
class ScenarioDefinition:
    scenario_id: str
    workflow_id: str
    workflow_name: str
    description: str
    review_title: str
    review_prompt: str
    tool_title: str
    tool_instruction: str
    event_name: str
    endpoint_path: str
    trigger_input: Dict[str, object]
    input_mapping: List[Dict[str, object]]


SCENARIOS = [
    ScenarioDefinition(
        scenario_id="sales_renewal",
        workflow_id="workflow_sales_renewal_pilot",
        workflow_name="sales-renewal-pilot",
        description="Local pilot scenario for sales renewal follow-up.",
        review_title="Review renewal follow-up",
        review_prompt="Approve the renewal follow-up for the local pilot.",
        tool_title="Notify renewal API",
        tool_instruction="Notify the local renewal API that the account follow-up was approved.",
        event_name="sales_renewal_followup_approved",
        endpoint_path="/sales/renewals",
        trigger_input={
            "account_id": "acct_123",
            "owner_id": "owner_456",
            "renewal_date": "2026-08-15",
        },
        input_mapping=[
            {"from": "/input/account_id", "to": "/body/account_id", "required": True},
            {"from": "/input/owner_id", "to": "/body/owner_id", "required": True},
            {"from": "/input/renewal_date", "to": "/body/renewal_date", "required": True},
        ],
    ),
    ScenarioDefinition(
        scenario_id="risk_exception",
        workflow_id="workflow_risk_exception_pilot",
        workflow_name="risk-exception-pilot",
        description="Local pilot scenario for risk exception review.",
        review_title="Review risk exception",
        review_prompt="Approve the risk exception disposition for the local pilot.",
        tool_title="Notify risk API",
        tool_instruction="Notify the local risk API that the exception disposition was approved.",
        event_name="risk_exception_approved",
        endpoint_path="/risk/exceptions",
        trigger_input={
            "case_id": "risk_case_789",
            "severity": "medium",
            "analyst_id": "analyst_123",
        },
        input_mapping=[
            {"from": "/input/case_id", "to": "/body/case_id", "required": True},
            {"from": "/input/severity", "to": "/body/severity", "required": True},
            {"from": "/input/analyst_id", "to": "/body/analyst_id", "required": True},
        ],
    ),
]


def run_pilot_scenario_pack(
    repo_root: Path,
    work_dir: Path = DEFAULT_PACK_WORK_DIR,
    reset: bool = True,
) -> Dict[str, object]:
    """Run multiple deterministic local pilot scenarios and write pack artifacts."""
    repo_root = Path(repo_root).resolve()
    work_dir = Path(work_dir).resolve()
    if reset:
        reset_fixture(repo_root, work_dir, "pilot scenario pack")

    artifacts_dir = work_dir / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)

    customer_support = run_pilot_playbook(
        repo_root=repo_root,
        work_dir=work_dir / "customer_support",
        reset=reset,
    )
    scenarios = [{**customer_support, "id": "customer_support"}]
    for definition in SCENARIOS:
        scenarios.append(_run_http_scenario(definition, work_dir, reset=reset))

    result = {
        "ok": all(bool(item.get("ok")) for item in scenarios),
        "work_dir": str(work_dir),
        "scenario_count": len(scenarios),
        "scenarios": scenarios,
        "artifacts": {
            "index": str(artifacts_dir / "scenario-pack.json"),
        },
        "commands": {
            "run_pilot_scenario_pack": f"python3 scripts/pilot_scenario_pack_smoke.py --work-dir {work_dir}",
            "serve_ui": "python3 -m http.server 4173",
            "ui_url": DEFAULT_UI_URL,
        },
    }
    write_json(artifacts_dir / "scenario-pack.json", result)
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="pilot_scenario_pack_smoke",
        description="Generate and run multiple local pilot scenarios.",
    )
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--work-dir", type=Path, default=DEFAULT_PACK_WORK_DIR)
    parser.add_argument("--no-reset", action="store_true", help="Keep existing pilot scenario pack artifacts.")
    args = parser.parse_args(argv)

    result = run_pilot_scenario_pack(args.repo_root, args.work_dir, reset=not args.no_reset)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _run_http_scenario(definition: ScenarioDefinition, pack_work_dir: Path, reset: bool) -> Dict[str, object]:
    report = run_http_pilot(pack_work_dir / definition.scenario_id, reset,
                            lambda url: _scenario_workflow(definition, url),
                            node_id="call_api", path=definition.endpoint_path,
                            key=f"{definition.scenario_id}-001", payload=definition.trigger_input)
    return {"id": definition.scenario_id, **report}


def _scenario_workflow(definition: ScenarioDefinition, connector_url: str) -> Dict[str, object]:
    return connector_workflow(
        definition.workflow_id, definition.workflow_name, definition.description,
        http_pilot_action("call_api", definition.tool_title, "Call the local HTTP receiver with mapped trigger input.",
                          definition.tool_instruction, connector_url, "skill2workflow-pilot-pack",
                          definition.event_name, definition.input_mapping),
        edge_name="api", start={"title": "Receive pilot event", "description": definition.description},
        review={"id": "review", "title": definition.review_title,
                "description": "Manual approval gate for the local pilot scenario.",
                "action": {"kind": "human_approval", "prompt": definition.review_prompt}},
        end={"title": "Pilot scenario completed"},
    )
