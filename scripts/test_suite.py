"""Run the unittest discovery inventory in independent module-level processes."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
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


def select_shard(modules, index, count):
    """Put large modules on the least-loaded shard, breaking ties by name."""
    if not 1 <= index <= count <= 32:
        raise ValueError("shard must satisfy 1 <= INDEX <= TOTAL <= 32")
    loads = [0] * count
    selected = Counter()
    for module, size in sorted(modules.items(), key=lambda item: (-item[1], item[0])):
        target = min(range(count), key=loads.__getitem__)
        loads[target] += size
        if target + 1 == index:
            selected[module] = size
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
    with result:
        result.send(run(module, count, coverage_file))


def isolated_module(module, count, coverage_file):
    """Give each module its own interpreter, SQLite handles and event loop."""
    receiver, sender = CONTEXT.Pipe(duplex=False)
    child = CONTEXT.Process(target=_child, args=(sender, module, count, coverage_file))
    try:
        with _PROCESS_LIFECYCLE:
            child.start()
        sender.close()
        try:
            outcome = receiver.recv()
        except EOFError:
            outcome = (0, 0, module + " exited without reporting its results")
        wait([child.sentinel])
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
    parser.add_argument("--coverage-file", help="Save parallel branch data for coverage combine")
    args = parser.parse_args()
    if not 1 <= args.workers <= 32:
        parser.error("workers must be between 1 and 32")
    # Children share imported third-party libraries while application code,
    # coverage, database connections and event loops start independently.
    if CONTEXT.get_start_method() == "forkserver":
        CONTEXT.set_forkserver_preload(["pydantic", "fastapi", "httpx", "jsonschema", "yaml", "markdown_it"])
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
        jobs = [workers.submit(isolated_module, module, count, args.coverage_file) for module, count in modules.most_common()]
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
    sys.exit(main())
