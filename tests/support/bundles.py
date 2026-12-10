"""Create reviewed archives and independently control the exact bytes they attest."""
import hashlib
import json
import zipfile
from contextlib import contextmanager
from unittest.mock import patch

from skill2workflow import bundles
from tests.support.cli import invoke_cli
from tests.support.state import StateWorkspaceTestCase


class BundleCase(StateWorkspaceTestCase):
    def bundle(self, workflow, name="workflow.s2w"):
        path = self.root / name
        bundles.create_workflow_bundle(workflow, path)
        return path


def archive_members(path):
    with zipfile.ZipFile(path) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def pack_archive(path, **members):
    """Pass manifest and workflow in their intended ZIP member order."""
    with zipfile.ZipFile(path, "w") as archive:
        for name, payload in members.items():
            archive.writestr(name + ".json", payload)


def pack_digest_matched(path, manifest, workflow, *, workflow_first=False):
    """Update both independent claims before testing semantic admission."""
    for entry in (manifest["workflow"], manifest["files"][0]):
        entry.update(bytes=len(workflow), sha256=hashlib.sha256(workflow).hexdigest())
    if workflow_first:
        pack_archive(path, workflow=workflow, manifest=json.dumps(manifest))
    else:
        pack_archive(path, manifest=json.dumps(manifest), workflow=workflow)


@contextmanager
def replace_archive_after_read(replacement):
    read = bundles._read_bundle_bytes

    def replace(path):
        raw = read(path)
        path.write_bytes(replacement)
        return raw

    with patch.object(bundles, "_read_bundle_bytes", side_effect=replace) as reader:
        yield reader


def start_reviewed_bundle(case, root, storage, workflow, payload, *, consent=False):
    archive, source, review = (root / name for name in ("workflow.s2w", "input.json", "review.json"))
    bundles.create_workflow_bundle(workflow, archive)
    source.write_text(json.dumps(payload), encoding="utf-8")
    state = ["--state-dir", str(root / "state"), "--storage", storage]
    flags = ["--allow-side-effects"] if consent else []
    result = invoke_cli("bundle-run", archive, *state, *flags, "--input", source, "--summary")
    case.assertEqual((result.status, result.stderr), (0, ""))
    summary = json.loads(result.stdout)
    case.assertEqual(summary["status"], "waiting")
    review.write_text(result.stdout, encoding="utf-8")
    archive.unlink()  # All further operations must use the saved evidence.
    return summary, ["--reviewed-bundle-summary", str(review)], state
