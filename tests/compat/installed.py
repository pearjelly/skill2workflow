"""Run the checkout's contract cases in an isolated installed interpreter."""
from configparser import ConfigParser
from contextlib import redirect_stdout
from fnmatch import fnmatchcase
from importlib import import_module
from io import StringIO
import os
from pathlib import Path
import shutil
import sys
import unittest


ROOT = Path(__file__).resolve().parents[2]


def cases(group, partition=None):
    config = ConfigParser(interpolation=None)
    config.optionxform = str
    config.read(Path(__file__).with_name("installed.ini"), encoding="utf-8")
    if partition not in (None, 0, 1):
        raise ValueError("invalid installed runtime test partition")
    sections = [group]
    if os.name == "posix":
        sections.append(group + ".posix")
        if shutil.which("git"):
            sections.append(group + ".git")
    selected = []
    for section in sections:
        for key, patterns in config[section].items() if section in config else ():
            module, cls = key.rsplit(".", 1)
            module = module if "." in module else "test_" + module
            test_class = getattr(import_module("tests." + module), cls)
            names = unittest.defaultTestLoader.getTestCaseNames(test_class)
            for pattern in patterns.split():
                matches = [name for name in names if fnmatchcase(name.removeprefix("test_"), pattern)]
                if not matches:
                    raise ValueError(f"empty installed test selector {key}.{pattern}")
                selected.extend(test_class(name) for name in matches)
    if not selected and group != "readers" or len({test.id() for test in selected}) != len(selected):
        raise ValueError("invalid installed test inventory")
    return selected if partition is None else selected[partition::2]


def qualify(group, partition=None):
    suite = unittest.TestSuite(cases(group, partition))
    count = suite.countTestCases()
    result = unittest.TextTestRunner().run(suite)
    return result.wasSuccessful() and not result.skipped and result.testsRun == count


def console_help(entry_point, commands):
    """Exercise the installed console's argv path for every read-only help invocation."""
    previous = sys.argv
    try:
        for command in commands:
            sys.argv = ["skill2workflow", command, "--help"]
            output = StringIO()
            with redirect_stdout(output):
                try:
                    status = entry_point()
                except SystemExit as error:
                    status = error.code
            if status or "usage:" not in output.getvalue():
                raise ValueError(f"installed skill2workflow {command} --help did not exit successfully with usage text")
    finally:
        sys.argv = previous


if __name__ == "__main__":
    # Resolve the wheel before making checkout test data and fixtures importable.
    import skill2workflow
    if not sys.flags.isolated or Path(skill2workflow.__file__).resolve().is_relative_to(ROOT / "src"):
        sys.exit("qualification requires the isolated installed interpreter")
    if sys.argv[1] == "cli-help":
        from importlib.metadata import distribution

        entry, = distribution("skill2workflow").entry_points.select(group="console_scripts", name="skill2workflow")
        console_help(entry.load(), sys.argv[2:])
        sys.exit(0)
    sys.path.insert(0, str(ROOT))
    sys.exit(0 if qualify(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else None) else 1)
