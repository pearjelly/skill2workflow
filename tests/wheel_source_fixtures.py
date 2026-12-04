"""Minimal source checkout and matching wheel payload for release-gate tests."""

from scripts.release_manifest import PACKAGED_UI_DATA_FILES


def seed_wheel_sources(repo):
    init = repo / "src/skill2workflow/__init__.py"
    init.parent.mkdir(parents=True, exist_ok=True)
    init.write_bytes(b"__version__ = '0.1.0'\n")
    payload = {"skill2workflow/__init__.py": init.read_bytes()}
    for name in sorted(PACKAGED_UI_DATA_FILES):
        path = repo / name.removeprefix("data/share/skill2workflow/")
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_bytes(b"fixture")
        payload["skill2workflow-0.1.0.data/" + name] = path.read_bytes()
    return payload
