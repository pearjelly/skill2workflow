"""Edit published backup evidence and check its public verification boundaries."""
from contextlib import contextmanager
import hashlib
import json


@contextmanager
def edit_manifest(backup):
    path = backup / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    yield manifest
    path.write_text(json.dumps(manifest), encoding="utf-8")


def rehash_member(backup, relative):
    """Model a checksum-consistent but semantically incorrect member."""
    data = (backup / relative).read_bytes()
    with edit_manifest(backup) as manifest:
        entry = next(row for row in manifest["files"] if row["path"] == relative)
        entry.update(size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest())


def assert_unrestorable(case, backup, destination, error):
    from skill2workflow.backup import restore_state_backup, verify_state_backup

    with case.assertRaisesRegex(ValueError, error):
        verify_state_backup(backup)
    with case.assertRaisesRegex(ValueError, error):
        restore_state_backup(backup, destination)
    case.assertFalse(destination.exists())


def state_retention_policy(version=1, *, cutoff="2026-01-01T00:00:00Z"):
    statuses = ["completed", "failed"]
    if version >= 2:
        statuses.append("cancelled")
    if version >= 3:
        statuses.append("interrupted")
    return {
        "schema_version": f"skill2workflow-retention-policy-0.{version}.0",
        "retention": {
            "delete_before": cutoff,
            "terminal_run_statuses": statuses,
            "terminal_dispatch_statuses": ["completed", "failed", "skipped", "uncertain"],
        },
    }


def backup_retention_policy(*, minimum_keep, cutoff="2026-08-14T00:00:03Z"):
    return {
        "schema_version": "skill2workflow-backup-retention-policy-0.1.0",
        "retention": {"expire_before": cutoff, "minimum_keep": minimum_keep},
    }
