"""Measure the three local runtime workloads from the architecture plan.

Run `python scripts/bench_runtime.py --check phase0` to enforce the first
milestone, or `--check final` for the final local runtime targets. All timings
use real public Python entry points and disposable on-disk SQLite databases.
"""
import argparse
import json
import platform
import sqlite3
import statistics
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.dashboard import build_control_snapshot_from_control
from skill2workflow.schedules import RecurringScheduleDispatcher


def workflow():
    ids = ["start", *(f"step_{i}" for i in range(15)), "end"]
    nodes = [
        {"id": node, "type": "start" if node == "start" else "step",
         "title": node, "on_success": target}
        for node, target in zip(ids, ids[1:], strict=False)
    ]
    nodes.append({"id": "end", "title": "End", "type": "end"})
    return {
        "schema_version": "0.1.0",
        "workflow": {"id": "bench", "name": "Bench", "version": "1.0.0", "status": "draft"},
        "entry": "start",
        "nodes": nodes,
        "edges": [
            {"id": f"edge_{node}", "from": node, "to": target, "label": "next"}
            for node, target in zip(ids, ids[1:], strict=False)
        ],
    }


def schedule(index):
    return {
        "schema_version": "skill2workflow-schedule-0.2.0",
        "schedule": {
            "id": f"bench_{index}", "workflow_id": "bench", "version": "1.0.0",
            "starts_at": "2030-01-01T00:00:00Z", "interval_seconds": 60,
            "missed_run_policy": "latest", "enabled": True,
        },
        "trigger": {"idempotency_key_prefix": f"bench_{index}", "input": {"body": "x" * 4096}},
    }


def median_ms(operation, repeats):
    operation()
    samples = []
    for _ in range(repeats):
        start = time.perf_counter_ns()
        operation()
        samples.append((time.perf_counter_ns() - start) / 1e6)
    return statistics.median(samples)


def measure(root, *, snapshot_100=False):
    control = LocalControlPlane(root, storage="sqlite")
    dsl = workflow()
    control.publish_workflow(dsl)
    context = {"body": "x" * 2048}
    def add_runs(count):
        for _ in range(count):
            state = control.executor.run(dsl, context=context)
            if state["status"] != "completed" or len(state["node_results"]) != 17:
                raise RuntimeError("benchmark workflow did not finish all 15 steps")
        return state

    started = time.perf_counter()
    state = add_runs(50)
    throughput = 50 / (time.perf_counter() - started)
    if control.get_run(state["run_id"]) != state:
        raise RuntimeError("final checkpoint was not persisted")

    def snapshot(limit):
        result = build_control_snapshot_from_control(control, max_items=limit)
        if len(result["runs"]) != limit or len(result["runs"][0]["node_overlays"]) != 17:
            raise RuntimeError("incomplete snapshot projection")

    results = {"runs_per_second": throughput, "snapshot_ms": median_ms(lambda: snapshot(50), 51)}
    if snapshot_100:
        add_runs(50)
        results["snapshot_100_ms"] = median_ms(lambda: snapshot(100), 51)
    dispatcher = RecurringScheduleDispatcher(root, owner_id="bench")
    for index in range(100):
        dispatcher.store.add(schedule(index))
    if not dispatcher.try_acquire(now_epoch=1):
        raise RuntimeError("scheduler lease was not acquired")

    def idle_poll():
        if dispatcher.claim_due("2029-01-01T00:00:00Z", now_epoch=2):
            raise RuntimeError("a future schedule was dispatched")

    results["idle_scheduler_ms"] = median_ms(idle_poll, 101)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", choices=("phase0", "final"))
    parser.add_argument("--snapshot-100", action="store_true", help="also measure and check a 100-run snapshot")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="skill2workflow-bench-") as tmp:
        results = measure(Path(tmp), snapshot_100=args.snapshot_100)
    passed = {}
    if args.check:
        passed = {
            "runs_per_second": results["runs_per_second"] >= (1000 if args.check == "phase0" else 1200),
            "snapshot_ms": results["snapshot_ms"] <= 0.5,
        }
        if args.snapshot_100:
            passed["snapshot_100_ms"] = results["snapshot_100_ms"] <= 0.5
        if args.check == "final":
            passed["idle_scheduler_ms"] = results["idle_scheduler_ms"] <= 0.01
    print(json.dumps({"python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
                      "results": results, "checks": passed}, indent=2))
    return 0 if all(passed.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
