#!/usr/bin/env python3
"""Check a waiting two-gate run across two trusted source checkouts, offline."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
SKILL = """---
name: two-reviews
description: Review twice.
---
## Steps
1. First decision <!-- skill2workflow: human_gate -->
2. Second decision <!-- skill2workflow: human_gate -->
"""


def _stage(action, source, workspace, storage, run_id, reviewed_node):
    # The parent starts a fresh isolated interpreter for each checkout. Don't
    # import from this script's project, a stale sys.modules or an installed wheel.
    sys.path.insert(0, source)
    import skill2workflow
    from skill2workflow.compiler import compile_ir_to_workflow
    from skill2workflow.control_plane import LocalControlPlane
    from skill2workflow.parser import parse_skill_text

    if Path(skill2workflow.__file__).resolve().parent != Path(source) / "skill2workflow":
        raise RuntimeError("wrong source checkout")
    control = LocalControlPlane(Path(workspace), storage=storage)
    if action == "seed":
        workflow = compile_ir_to_workflow(parse_skill_text(SKILL))
        control.publish_workflow(workflow)
        info = workflow["workflow"]
        first = control.run_published_workflow(info["id"], info["version"])
        if first["status"] != "waiting":
            raise RuntimeError("first gate not reached")
        run_id = first["run_id"]
        second = control.resume_published_run(run_id, approved=True)
        if second["status"] != "waiting" or second["current_node"] == first["current_node"]:
            raise RuntimeError("second gate not reached")
        if control.inspect_run_audit(run_id=run_id)["status"] != "clean":
            raise RuntimeError("baseline run audit is not clean")
        return {"run_id": run_id, "node": second["current_node"],
                "rows": control.list_audit_events(run_id=run_id)}

    waiting = control.get_run(run_id)
    if action != "review" or waiting["status"] != "waiting" or waiting["current_node"] != reviewed_node:
        raise RuntimeError("candidate did not load the reviewed waiting gate")
    # One fresh, explicit rejection via the legacy API. Never retry a decision
    # to obtain a passing result; never approve or repair existing user data.
    control.resume_published_run(run_id, approved=False)
    return {
        "status": control.get_run(run_id)["status"],
        "audit": control.inspect_run_audit(run_id=run_id)["status"],
        "rows": control.list_audit_events(run_id=run_id),
    }


def _invoke(action, checkout, workspace, storage, run_id="", node=""):
    source = checkout.resolve() / "src"
    if not (source / "skill2workflow" / "__init__.py").is_file():
        raise ValueError("expected a trusted skill2workflow source checkout")
    worker = (
        "import json,runpy,sys; "
        "print(json.dumps(runpy.run_path(sys.argv[1])['_stage'](*sys.argv[2:])))"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-c", worker, str(Path(__file__).resolve()),
         action, str(source), str(workspace), storage, run_id, node],
        cwd=workspace.parent, capture_output=True, text=True, timeout=30, check=True,
    )
    return json.loads(result.stdout)


def probe(baseline, candidate):
    expected = {"status": "failed", "audit": "clean", "history_preserved": True,
                "wait_rows": 2, "decisions": [True, False]}
    results = {}
    with TemporaryDirectory(prefix="skill2workflow-two-gate-") as directory:
        for storage in ("sqlite", "json"):
            workspace = Path(directory) / storage
            first = _invoke("seed", baseline, workspace, storage)
            last = _invoke("review", candidate, workspace, storage, first["run_id"], first["node"])
            before, after = first["rows"], last.pop("rows")
            results[storage] = dict(last, history_preserved=after[:len(before)] == before,
                                    wait_rows=sum(e["type"] == "run_waiting" for e in after),
                                    decisions=[e["approved"] for e in after if e["type"] == "run_resumed"])
    return {"ok": all(item == expected for item in results.values()), "stores": results}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-checkout", required=True, type=Path)
    parser.add_argument("--candidate-checkout", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    try:
        result = probe(args.baseline_checkout, args.candidate_checkout)
    except (OSError, ValueError, subprocess.SubprocessError, KeyError):
        print("Two-gate upgrade probe could not complete with these checkouts.", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
