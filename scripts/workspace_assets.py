"""Prepare the locked web workspace or verify packaged JavaScript without Node."""
import argparse
from hashlib import sha256
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
BUNDLES = ("vendor.js", "workspace.js")
PREPARE = "prepare the workspace with python scripts/workspace_assets.py"


def fingerprints(root):
    web = root / "web"
    return "".join(f"{sha256((web / 'assets' / name).read_bytes()).hexdigest()}  {name}\n" for name in BUNDLES)


def verify(root=ROOT):
    try:
        expected = (root / "web/workspace.sha256").read_text(encoding="ascii")
        if fingerprints(root) == expected:
            return
    except FileNotFoundError:
        pass
    raise ValueError(f"Workspace JavaScript is missing or differs from its release fingerprint; {PREPARE}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--check", action="store_true", help="Verify prepared or distributed bundles")
    modes.add_argument("--record", action="store_true", help="Record the result of an intentional frontend build")
    modes.add_argument("--offline", action="store_true", help="Install the lockfile from the populated npm cache")
    args = parser.parse_args()
    if args.check:
        try:
            verify()
        except ValueError as error:
            parser.exit(1, f"{error}\n")
    elif args.record:
        (ROOT / "web/workspace.sha256").write_text(fingerprints(ROOT), encoding="ascii", newline="\n")
    else:
        subprocess.run(["npm", "ci", "--no-audit", "--no-fund", *(["--offline"] if args.offline else [])], cwd=ROOT / "web", check=True)
        subprocess.run(["npm", "run", "verify"], cwd=ROOT / "web", check=True)


if __name__ == "__main__":
    main()
