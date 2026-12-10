"""Run the unittest discovery inventory in independent module-level processes."""
import argparse
from binascii import crc32
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import faulthandler
from io import StringIO
import multiprocessing
from multiprocessing.connection import wait
from pathlib import Path
import sys
from threading import Lock
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
CONTEXT = multiprocessing.get_context("forkserver" if "forkserver" in multiprocessing.get_all_start_methods() else "spawn")


# Process.start() reaps previously started children. Serialize its status reads
# with each worker's join so two threads cannot consume the same forkserver pipe.
_PROCESS_LIFECYCLE = Lock()
_SLOW_MODULE_SECONDS = 90


def discovered_modules():
    suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"), top_level_dir=str(ROOT))
    pending = [suite]
    modules = Counter()
    while pending:
        test = pending.pop()
        if isinstance(test, unittest.TestSuite):
            pending.extend(test)
        else:
            module = type(test).__module__
            if isinstance(test, unittest.loader._FailedTest):
                raise RuntimeError(test._exception)
            modules[module] += 1
    return modules


# Real subprocess and timer waits can outweigh hundreds of fast test methods.
# Estimate their cost in test-count units and keep reporting actual counts.
_MODULE_COST_FLOORS = {
    "tests.test_bundle_interrupt_process": 32,
    "tests.test_cli_startup": 40,
    "tests.test_dispatch_timers": 32,
    "tests.test_example_skill_cli": 32,
    "tests.test_interrupted_recovery": 128,
    "tests.test_interrupted_workspace": 32,
    "tests.test_production_drill_workspaces": 128,
    "tests.test_sqlite_timer_notifications": 64,
    "tests.test_ui_static_boundary": 36,
}


def _module_cost(name, size):
    return max(size, _MODULE_COST_FLOORS.get(name, 0))


def _ranked_modules(modules):
    return sorted(modules, key=lambda name: (-_module_cost(name, modules[name]), name))


def select_shard(modules, index, count):
    """Keep real test counts bounded and give similarly loaded shards stable module ownership."""
    if not 1 <= index <= count <= 32:
        raise ValueError("shard must satisfy 1 <= INDEX <= TOTAL <= 32")
    weights = {name: _module_cost(name, size) for name, size in modules.items()}
    capacity = (sum(modules.values()) + count - 1) // count
    average = (sum(weights.values()) + len(weights) - 1) // len(weights) if weights else 0
    counts, loads = [0] * count, [0] * count
    selected = Counter()
    for name in _ranked_modules(modules):
        size = modules[name]
        preferred = crc32(name.encode("utf-8")) % count
        # Favor the name's shard within one average module of the lightest load.
        lightest = min(loads)
        target = min(range(count), key=lambda shard: (
            max(0, counts[shard] + size - capacity),
            max(0, loads[shard] - lightest - average),
            (shard - preferred) % count,
        ))
        counts[target] += size
        loads[target] += weights[name]
        if target + 1 == index:
            selected[name] = size
    return selected


def run(module, count, coverage_file):
    cov = None
    if coverage_file:
        from coverage import Coverage
        cov = Coverage(data_file=coverage_file, data_suffix=True, branch=True, source=["skill2workflow"])
        cov.start()
    output = StringIO()
    try:
        suite = unittest.defaultTestLoader.loadTestsFromName(module)
        result = unittest.TextTestRunner(stream=output, verbosity=0).run(suite)
        ok = result.wasSuccessful() and result.testsRun == count
        return result.testsRun, len(result.skipped), "" if ok else module + "\n" + output.getvalue()
    finally:
        if cov:
            cov.stop()
            cov.save()


def _child(result, module, count, coverage_file):
    if faulthandler.is_enabled():
        # This native timer also covers interpreter shutdown after reporting.
        faulthandler.dump_traceback_later(_SLOW_MODULE_SECONDS)
    with result:
        result.send(run(module, count, coverage_file))


def _await_module(handle, module, pid, phase):
    diagnostic_after = _SLOW_MODULE_SECONDS if faulthandler.is_enabled() else None
    if not wait([handle], timeout=diagnostic_after):
        print(f"{module} (pid {pid}) still waiting for {phase} after {diagnostic_after}s",
              file=sys.stderr, flush=True)
        wait([handle])


def isolated_module(module, count, coverage_file, context=CONTEXT):
    """Give each module its own interpreter, SQLite handles and event loop."""
    receiver, sender = context.Pipe(duplex=False)
    child = context.Process(target=_child, args=(sender, module, count, coverage_file))
    try:
        with _PROCESS_LIFECYCLE:
            child.start()
        sender.close()
        try:
            if faulthandler.is_enabled():
                _await_module(receiver, module, child.pid, "test result")
            outcome = receiver.recv()
        except EOFError:
            outcome = (0, 0, module + " exited without reporting its results")
        _await_module(child.sentinel, module, child.pid, "process exit")
        with _PROCESS_LIFECYCLE:
            child.join()
            code = child.exitcode
        return outcome if code == 0 else (0, 0, f"{module} exited with code {code}")
    finally:
        sender.close()
        receiver.close()
        with _PROCESS_LIFECYCLE:
            if child.pid is not None:
                if child.is_alive():
                    child.terminate()
                    child.join()
                child.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--shard", nargs=2, type=int, metavar=("INDEX", "TOTAL"),
                        help="Run one deterministic partition of the discovered modules")
    parser.add_argument("--start-method", choices=[m for m in ("forkserver", "spawn")
                                                  if m in multiprocessing.get_all_start_methods()],
                        default=CONTEXT.get_start_method(), help="How to launch each isolated test module")
    parser.add_argument("--coverage-file", help="Save parallel branch data for coverage combine")
    args = parser.parse_args()
    if not 1 <= args.workers <= 32:
        parser.error("workers must be between 1 and 32")
    # Children share imported third-party libraries while application code,
    # coverage, database connections and event loops start independently.
    context = multiprocessing.get_context(args.start_method)
    if args.start_method == "forkserver":
        libraries = ["pydantic", "fastapi", "httpx", "jsonschema", "yaml", "markdown_it"]
        if args.coverage_file:
            libraries.append("coverage")
        context.set_forkserver_preload(libraries)
    started = time.monotonic()
    modules = discovered_modules()
    if args.shard:
        try:
            modules = select_shard(modules, *args.shard)
        except ValueError as error:
            parser.error(str(error))
    passed = True
    executed = skipped = 0
    with ThreadPoolExecutor(max_workers=args.workers) as workers:
        jobs = [workers.submit(isolated_module, name, modules[name], args.coverage_file, context)
                for name in _ranked_modules(modules)]
        for future in as_completed(jobs):
            count, skips, error = future.result()
            executed += count
            skipped += skips
            if error:
                print(error, file=sys.stderr, flush=True)
                passed = False
    print(f"{executed} tests, {skipped} skipped, {time.monotonic()-started:.2f}s, {'passed' if passed else 'failed'}")
    return 0 if passed and executed == sum(modules.values()) else 1


if __name__ == "__main__":
    if faulthandler.is_enabled():
        # A launcher can block before it has a child PID or a readable pipe.
        faulthandler.dump_traceback_later(2 * _SLOW_MODULE_SECONDS)
    sys.exit(main())
