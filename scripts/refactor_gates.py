"""Measure the refactor's repository size and compare measured branch coverage."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]
AREAS = ("src", "web", "schemas", "scripts", "tests")
BASELINE_BRANCHES = (8002, 10054)
BASELINE_SOURCE_LINES = 47448


def line_counts():
    inventory = subprocess.check_output(
        ["git", "ls-files", "-co", "--exclude-standard", "-z", "--", *AREAS], cwd=ROOT,
    )
    counts = Counter()
    for name in set(inventory.split(b"\0")) - {b""}:
        path = Path(os.fsdecode(name))
        if path.parts[:2] == ("web", "vendor") or not (ROOT / path).is_file():
            continue
        counts[path.parts[0]] += len((ROOT / path).read_bytes().splitlines())
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--require-size", action="store_true", help="Enforce the Phase 1 source reduction and both final size targets")
    parser.add_argument("--coverage", type=Path, help="Check a coverage.py JSON report against main@2a432eb")
    args = parser.parse_args()
    counts = line_counts()
    core = counts["src"] + counts["web"]
    total = sum(counts.values())
    print(" ".join(f"{area}={counts[area]}" for area in AREAS))
    reduction = BASELINE_SOURCE_LINES - counts["src"]
    print(f"src_reduction={reduction}/16000 core={core}/18500 total={total}/50000")
    passed = not args.require_size or (reduction >= 16000 and core <= 18500 and total <= 50000)
    if args.coverage:
        stats = json.loads(args.coverage.read_bytes())["totals"]
        covered, branches = stats["covered_branches"], stats["num_branches"]
        previous, previous_total = BASELINE_BRANCHES
        if branches <= 0 or not 0 <= covered <= branches:
            parser.error("coverage report requires valid branch counters")
        print(f"branches={covered}/{branches} ({covered/branches:.3%}) baseline={previous/previous_total:.3%}")
        passed = passed and covered * previous_total >= previous * branches
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
