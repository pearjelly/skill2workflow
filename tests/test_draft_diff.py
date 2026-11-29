import copy
import json
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow import cli
from skill2workflow.artifact_io import publication_candidate_checksum
from skill2workflow.workflow_diff import workflow_diff_changes


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples/workflows/http-connector.workflow.json"


def invoke(*args):
    out, err = StringIO(), StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            code = cli.main(["diff", *map(str, args)])
        except SystemExit as error:
            code = error.code
    return code, out.getvalue(), err.getvalue()


class DraftDiffTests(TestCase):
    def test_same_version_drafts_locate_typed_changes_and_bind_the_candidate(self):
        before = json.loads(FIXTURE.read_bytes())
        node = next(n for n in before["nodes"] if n["id"] == "call_api")
        node["connector"]["request"]["body"] = {"private-business-field": True}
        node["private-extension-name"] = True
        after = copy.deepcopy(before)
        node = next(n for n in after["nodes"] if n["id"] == "call_api")
        node["connector"]["request"]["body"]["private-business-field"] = 1
        node["private-extension-name"] = 1
        node["title"] = "private-title"
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            a, b = root / "old.json", root / "new.json"
            for path, doc in ((a, before), (b, after)):
                path.write_text(json.dumps(doc), encoding="utf-8")
            with patch.object(cli, "_load_json", wraps=cli._load_json) as read:
                code, out, err = invoke(a, b)
                self.assertEqual([c.args[0] for c in read.call_args_list], [a, b])
            self.assertEqual((code, err), (0, ""))
            report = json.loads(out)
            self.assertTrue(report["changed"])
            self.assertEqual(report["changes"], workflow_diff_changes(before, after))
            self.assertEqual(report["from"]["candidate_checksum"], publication_candidate_checksum(before))
            self.assertEqual(report["to"]["candidate_checksum"], publication_candidate_checksum(after))
            self.assertEqual(report["changed_node_fields"],
                             [{"id": "call_api", "fields": ["title", "connector.request", "other"]}])
            code, text, err = invoke(a, b, "--format", "text")
            self.assertEqual((code, err), (0, ""))
            self.assertIn('Changed node "call_api": title, connector.request, other', text)
            self.assertIn(report["to"]["candidate_checksum"], text)
            for output in (out, text):
                for private in ("private-", "https://", str(root)):
                    self.assertNotIn(private, output)
            self.assertEqual(set(root.iterdir()), {a, b})

    def test_no_structural_changes_does_not_promise_identical_candidates(self):
        before = json.loads(FIXTURE.read_bytes())
        after = copy.deepcopy(before)
        after["nodes"].reverse()
        after["workflow"]["version"] = "0.2.0"
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "revision.json"
            path.write_text(json.dumps(after), encoding="utf-8")
            code, out, err = invoke(FIXTURE, path)
            self.assertEqual((code, err), (0, ""))
            report = json.loads(out)
            self.assertFalse(report["changed"])
            self.assertEqual(report["changed_node_fields"], [])
            self.assertNotEqual(report["from"]["candidate_checksum"], report["to"]["candidate_checksum"])
            text = invoke(FIXTURE, path, "--format", "text")[1]
            self.assertIn("No structural changes", text)
            self.assertIn("Candidate checksums differ", text)

    def test_renamed_items_are_added_and_removed_not_guessed_to_be_the_same(self):
        after = json.loads(FIXTURE.read_bytes())
        for node in after["nodes"]:
            if node["id"] == "call_api":
                node["id"] = "reviewed_call"
            for key in ("on_success", "on_failure", "on_fallback"):
                if node.get(key) == "call_api":
                    node[key] = "reviewed_call"
        for edge in after["edges"]:
            for key in ("from", "to"):
                if edge[key] == "call_api":
                    edge[key] = "reviewed_call"
        old_edge = after["edges"][0]["id"]
        after["edges"][0]["id"] = "reviewed_edge"
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "renamed.json"
            path.write_text(json.dumps(after), encoding="utf-8")
            code, text, err = invoke(FIXTURE, path, "--format", "text")
            self.assertEqual((code, err), (0, ""))
            for line in ('Added node "reviewed_call"', 'Removed node "call_api"',
                         'Added edge "reviewed_edge"', f'Removed edge "{old_edge}"'):
                self.assertIn(line, text.splitlines())

    def test_refusals_identify_the_operand_without_printing_its_path_or_contents(self):
        before = json.loads(FIXTURE.read_bytes())
        with TemporaryDirectory() as tmp:
            bad = Path(tmp) / "private-file-canary"
            for raw in (None, '{"private-canary":1,"private-canary":2}', 'null',
                        json.dumps(dict(before, entry="private-canary"))):
                if raw is not None:
                    bad.write_text(raw, encoding="utf-8")
                for a, b, side in ((bad, FIXTURE, "from"), (FIXTURE, bad, "to")):
                    code, out, err = invoke(a, b)
                    self.assertEqual((code, out), (1, ""))
                    self.assertIn(side + " draft", err)
                    self.assertNotIn("private", err)
            before["workflow"]["id"] = "private-other-workflow"
            bad.write_text(json.dumps(before), encoding="utf-8")
            self.assertEqual(invoke(FIXTURE, bad), (1, "", "draft workflow IDs must match\n"))

    def test_connector_configuration_and_validation_rules_are_named_but_not_exposed(self):
        before = json.loads((ROOT / "examples/workflows/http-action-flow.workflow.json").read_bytes())
        after = copy.deepcopy(before)
        node = next(n for n in after["nodes"] if n.get("connector", {}).get("id") == "http_assert")
        node["connector"]["assertions"][0]["equals"] = 1
        node["connector"]["credentials"][0]["handle"] = "private_handle"
        node["connector"]["private-extension"] = {"private-key": 1}
        with TemporaryDirectory() as tmp:
            a, b = Path(tmp) / "a", Path(tmp) / "b"
            for path, doc in ((a, before), (b, after)):
                path.write_text(json.dumps(doc), encoding="utf-8")
            code, out, err = invoke(a, b)
            self.assertEqual((code, err), (0, ""))
            self.assertNotIn("private", out)
            self.assertEqual(json.loads(out)["changed_node_fields"], [{
                "id": node["id"], "fields": ["connector.credentials", "connector.assertions", "connector.other"],
            }])

    def test_text_quotes_identifiers_and_limits_fail_without_partial_output(self):
        before = json.loads(FIXTURE.read_bytes())
        after = copy.deepcopy(before)
        with TemporaryDirectory() as tmp:
            a, b = Path(tmp) / "a", Path(tmp) / "b"
            for identity, fits in (('审阅"\\\n\x1b\u202e', True), ("x" * 65536, False)):
                for workflow, path in ((before, a), (after, b)):
                    workflow["workflow"]["id"] = identity
                    path.write_text(json.dumps(workflow), encoding="utf-8")
                for fmt in ("text", "json"):
                    code, out, err = invoke(a, b, "--format", fmt)
                    if fits:
                        self.assertEqual((code, err), (0, ""))
                        self.assertNotIn("\x1b", out)
                        self.assertNotIn("\u202e", out)
                        if fmt == "text":
                            self.assertIn(r'\n\u001b\u202e', out)
                        else:
                            self.assertEqual(json.loads(out)["workflow_id"], identity)
                    else:
                        self.assertEqual((code, out, err), (1, "", "draft diff exceeds 65536 bytes\n"))

    def test_schema_keeps_the_existing_structural_vocabulary(self):
        draft = json.loads((ROOT / "schemas/draft-diff-0.1.0.schema.json").read_bytes())
        bundle = json.loads((ROOT / "schemas/workflow-bundle-diff-0.1.0.schema.json").read_bytes())
        for name in ("changes", "named_changes"):
            self.assertEqual(draft["$defs"][name], bundle["$defs"][name])
        code, out, err = invoke(FIXTURE, FIXTURE)
        self.assertEqual((code, err), (0, ""))
        report = json.loads(out)
        self.assertEqual(draft["properties"]["schema_version"]["const"], report["schema_version"])
        self.assertEqual(set(draft["required"]), set(report))

    def test_service_guard_accepts_only_the_reviewed_candidate(self):
        from skill2workflow.control_plane import LocalControlPlane
        from skill2workflow.service_client import post_workflow_release
        from tests.test_http_json_admission import _runtime
        from tests.test_service import AUTH_TOKEN, _post_json, _service_config

        before = json.loads(FIXTURE.read_bytes())
        after = copy.deepcopy(before)
        after["workflow"]["description"] = "Revised for review"
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _service_config(root)
            path = root / "candidate.json"
            path.write_text(json.dumps(after), encoding="utf-8")
            code, out, err = invoke(FIXTURE, path)
            self.assertEqual((code, err), (0, ""))
            pin = json.loads(out)["to"]["candidate_checksum"]
            control = LocalControlPlane(config.state_dir, storage="sqlite")
            with _runtime(config) as (host, port):
                url = f"http://{host}:{port}"
                status, _ = _post_json(url + "/api/v1/workflow-releases",
                                       {"workflow": before, "expected_candidate_checksum": pin}, token=AUTH_TOKEN)
                self.assertEqual(status, 412)
                self.assertEqual(control.list_workflows(), [])
                receipt = post_workflow_release(url, config.auth_token_file, after, expected_candidate_checksum=pin)
                self.assertEqual(receipt["checksum"], pin)
                self.assertEqual(control.list_runs(), [])
