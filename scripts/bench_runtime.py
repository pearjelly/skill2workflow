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
from contextlib import closing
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


def median_ms(operation, repeats, *, prepare=None):
    samples = []
    for sample in range(repeats + 1):
        if prepare is not None:
            prepare()
        start = time.perf_counter_ns()
        operation()
        elapsed = time.perf_counter_ns() - start
        if sample:
            samples.append(elapsed / 1e6)
    return statistics.median(samples)


def measure(root, *, snapshot_100=False, snapshot_100_writes=False):
    control = LocalControlPlane(root, storage="sqlite")
    dsl = workflow()
    control.publish_workflow(dsl)
    context = {"body": "x" * 2048}
    def add_runs(count, *, executor=control.executor, assigned_run_id=""):
        for _ in range(count):
            state = executor.run(dsl, context=context, assigned_run_id=assigned_run_id)
            if state["status"] != "completed" or len(state["node_results"]) != 17:
                raise RuntimeError("benchmark workflow did not finish all 15 steps")
        return state

    started = time.perf_counter()
    state = add_runs(50)
    throughput = 50 / (time.perf_counter() - started)
    if control.get_run(state["run_id"]) != state:
        raise RuntimeError("final checkpoint was not persisted")

    def snapshot(limit, expected_total=None):
        result = build_control_snapshot_from_control(control, max_items=limit)
        if len(result["runs"]) != limit or len(result["runs"][0]["node_overlays"]) != 17:
            raise RuntimeError("incomplete snapshot projection")
        if expected_total is not None and (
            result["summary"]["run_count"] != expected_total or result["runs"][-1]["run_id"] != f"run_write_{expected_total:06d}"
        ):
            raise RuntimeError("snapshot missed a committed run")

    results = {"runs_per_second": throughput, "snapshot_ms": median_ms(lambda: snapshot(50), 51)}
    if snapshot_100 or snapshot_100_writes:
        add_runs(50)
        results["snapshot_100_ms"] = median_ms(lambda: snapshot(100), 51)
    if snapshot_100_writes:
        total = 100
        with closing(LocalControlPlane(root, storage="sqlite")) as writer:
            def commit_run():
                nonlocal total
                total += 1
                # These ids sort after the original hex ids and order new runs within one timestamp.
                add_runs(1, executor=writer.executor, assigned_run_id=f"run_write_{total:06d}")

            results["snapshot_100_writes_ms"] = median_ms(lambda: snapshot(100, total), 51, prepare=commit_run)
            runs = build_control_snapshot_from_control(control, max_items=100)["runs"]
            overlays = [node for row in runs for node in row["node_overlays"].values()]
            if len(overlays) != 1700 or len({id(node) for node in overlays}) != 1700:
                raise RuntimeError("snapshot must return 17 independent node overlays for each of 100 runs")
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
    parser.add_argument("--snapshot-100-writes", action="store_true",
                        help="also time the 100-run snapshot after each independent committed run")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="skill2workflow-bench-") as tmp:
        results = measure(Path(tmp), snapshot_100=args.snapshot_100, snapshot_100_writes=args.snapshot_100_writes)
    passed = {}
    if args.check:
        passed = {
            "runs_per_second": results["runs_per_second"] >= (1000 if args.check == "phase0" else 1200),
            "snapshot_ms": results["snapshot_ms"] <= 0.5,
        }
        if args.snapshot_100 or args.snapshot_100_writes:
            passed["snapshot_100_ms"] = results["snapshot_100_ms"] <= 0.5
        if args.snapshot_100_writes:
            passed["snapshot_100_writes_ms"] = results["snapshot_100_writes_ms"] <= 0.5
        if args.check == "final":
            passed["idle_scheduler_ms"] = results["idle_scheduler_ms"] <= 0.01
    print(json.dumps({"python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
                      "results": results, "checks": passed}, indent=2))
    return 0 if all(passed.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
