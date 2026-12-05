"""Read/verify/validate local publication sources before state initialization."""

import copy
import json
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow import cli
from skill2workflow.control_plane import LocalControlPlane


ROOT = Path(__file__).resolve().parents[1]


def invoke(arguments):
    output, error = StringIO(), StringIO()
    with redirect_stdout(output), redirect_stderr(error):
        status = cli.main(arguments)
    return status, output.getvalue(), error.getvalue()


def snapshot(root):
    return {str(path.relative_to(root)): None if path.is_dir() else path.read_bytes()
            for path in root.rglob("*")}


def source_cases(root):
    fixture = json.loads((ROOT / "examples/workflows/approval-flow.workflow.json").read_text(encoding="utf-8"))
    cases = [("missing.json", None, "missing.json"), ("syntax.json", b"{", "Expecting property name"),
             ("encoding.json", b"\xff", "JSON document must be UTF-8"),
             ("root.json", b"[]", "workflow document must be a JSON object"),
             ("large.json", b" " * (cli.MAX_CLI_JSON_DOCUMENT_BYTES + 1), "JSON document exceeds"),
             # Decoder recursion behavior differs across supported interpreters;
             # either the depth or non-object refusal retains the JSON boundary.
             ("deep.json", b"[" * 2000 + b"]" * 2000, "JSON")]
    metadata, graph = copy.deepcopy(fixture), copy.deepcopy(fixture)
    metadata["workflow"]["id"] = {"private-publication-canary": True}
    graph["nodes"][0]["id"] = {"private-publication-canary": True}
    cases.extend([("metadata.json", json.dumps(metadata).encode(), "workflow.workflow.id does not match the documented JSON shape"),
                  ("graph.json", json.dumps(graph).encode(), "workflow.nodes.0.id does not match the documented JSON shape")])
    for name, data, message in cases:
        path = root / name
        if data is not None:
            path.write_bytes(data)
        yield path, message


class CliPublicationAdmissionTests(TestCase):
    def reviewed_sources(self, root):
        package, bundle = root / "authoring", root / "review.s2w"
        skill = ROOT / "examples/skills/approval-flow/SKILL.md"
        self.assertEqual(invoke(["authoring-export", str(skill), "--output-dir", str(package)])[0], 0)
        source = package / "workflow.json"
        self.assertEqual(invoke(["bundle-create", str(source), "--output", str(bundle)])[0], 0)
        status, review, error = invoke(["diff", str(source), str(source)])
        self.assertEqual((status, error), (0, ""))
        return json.loads(review)["to"]["candidate_checksum"], [
            ["publish", str(source)], ["authoring-publish", str(package)], ["bundle-publish", str(bundle)],
        ]

    def test_reviewed_pin_is_required_before_any_local_state_is_opened(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            pin, commands = self.reviewed_sources(root)
            stale = ("a" if pin[0] != "a" else "b") + pin[1:]
            existing = root / "existing"
            existing.mkdir()
            (existing / "keep").write_bytes(b"existing destination")
            before = snapshot(root)
            for args in commands:
                for storage in ("json", "sqlite"):
                    for state in (root / "absent", existing):
                        for invalid, reason in ((stale, "workflow candidate checksum does not match the reviewed draft"),
                                                ("not-a-digest", "expected candidate checksum must be a lowercase SHA-256 hex digest")):
                            with self.subTest(command=args[0], storage=storage, state=state.name, reason=reason), \
                                 patch.object(cli, "LocalControlPlane", side_effect=AssertionError("opened state before pin check")):
                                result = invoke([*args, "--storage", storage, "--state-dir", str(state),
                                                 "--expected-candidate-checksum", invalid])
                                self.assertEqual(result, (1, "", reason + "\n"))
            self.assertEqual(snapshot(root), before)

    def test_all_local_sources_publish_only_the_reviewed_candidate(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            pin, commands = self.reviewed_sources(root)
            for storage in ("json", "sqlite"):
                state = root / storage
                flags = ["--state-dir", str(state), "--storage", storage, "--expected-candidate-checksum", pin]
                for args in commands:
                    with self.subTest(storage=storage, command=args[0]):
                        code, out, err = invoke([*args, *flags])
                        self.assertEqual((code, err), (0, ""))
                        self.assertEqual(json.loads(out)["checksum"], pin)
                control = LocalControlPlane(state, storage=storage)
                self.assertEqual(len(control.list_workflows()), 1)
                self.assertEqual([event["type"] for event in control.list_audit_events()], ["workflow_published"])
                self.assertEqual(control.list_runs(), [])

    def test_bundle_archive_guard_and_candidate_guard_are_independent(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            pin, commands = self.reviewed_sources(root)
            command = commands[-1]
            code, review, err = invoke(["bundle-verify", command[1]])
            self.assertEqual((code, err), (0, ""))
            digest = json.loads(review)["bundle_sha256"]
            self.assertNotEqual(pin, digest)
            state = root / "state"
            def publish(candidate, archive):
                return invoke([*command, "--state-dir", str(state), "--expected-candidate-checksum", candidate,
                               "--expected-bundle-sha256", archive])
            for candidate, archive in ((pin, pin), (digest, digest)):
                code, out, err = publish(candidate, archive)
                self.assertEqual((code, out), (1, ""))
                self.assertFalse(state.exists())
            code, out, err = publish(pin, digest)
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(json.loads(out)["checksum"], pin)

    def test_same_path_edit_needs_fresh_review_but_a_matching_pin_never_overwrites_a_version(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            original_pin, commands = self.reviewed_sources(root)
            reviewed = Path(commands[0][1])
            draft, state = root / "candidate.json", root / "state"
            doc = json.loads(reviewed.read_bytes())
            # Formatting and source status are not part of the published projection.
            doc["workflow"]["status"] = "published"
            draft.write_text(json.dumps(doc, sort_keys=True), encoding="utf-8")
            args = ["publish", str(draft), "--state-dir", str(state), "--storage", "sqlite",
                    "--expected-candidate-checksum"]
            code, out, err = invoke([*args, original_pin])
            self.assertEqual((code, err, json.loads(out)["checksum"]), (0, "", original_pin))
            doc["workflow"]["name"] += " - revised"
            draft.write_text(json.dumps(doc), encoding="utf-8")
            saved = snapshot(state)
            self.assertEqual(invoke([*args, original_pin]),
                             (1, "", "workflow candidate checksum does not match the reviewed draft\n"))
            self.assertEqual(snapshot(state), saved)
            code, review, err = invoke(["diff", str(reviewed), str(draft)])
            self.assertEqual((code, err), (0, ""))
            new_pin = json.loads(review)["to"]["candidate_checksum"]
            self.assertNotEqual(new_pin, original_pin)
            code, out, err = invoke([*args, new_pin])
            self.assertEqual((code, out), (1, ""))
            self.assertIn("immutable", err)
            control = LocalControlPlane(state, storage="sqlite")
            self.assertEqual([row["checksum"] for row in control.list_workflows()], [original_pin])
            self.assertEqual([row["type"] for row in control.list_audit_events()], ["workflow_published"])
            self.assertEqual(control.list_runs(), [])

    def test_publication_rechecks_the_pin_after_cli_admission(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            pin, commands = self.reviewed_sources(root)
            raw = commands[0]
            workflow = json.loads(Path(raw[1]).read_bytes())
            state = root / "state"
            def open_publisher(*args, **kwargs):
                workflow["workflow"]["name"] = "changed after admission"
                return LocalControlPlane(*args, **kwargs)
            with patch.object(cli, "_load_json", return_value=workflow) as read, \
                 patch.object(cli, "LocalControlPlane", side_effect=open_publisher):
                self.assertEqual(invoke([*raw, "--state-dir", str(state), "--expected-candidate-checksum", pin]),
                                 (1, "", "workflow candidate checksum does not match the reviewed draft\n"))
            read.assert_called_once_with(Path(raw[1]))
            control = LocalControlPlane(state)
            self.assertEqual(control.list_workflows(), [])
            self.assertEqual(control.list_audit_events(), [])

    def test_raw_publication_refusals_leave_json_and_sqlite_state_absent(self):
        for storage in ("json", "sqlite"):
            with TemporaryDirectory() as tmp:
                root = Path(tmp)
                for source, message in source_cases(root):
                    with self.subTest(storage=storage, source=source.name):
                        state = root / (source.stem + "-state")
                        before = snapshot(root)
                        status, output, error = invoke(["publish", str(source), "--state-dir", str(state), "--storage", storage])
                        self.assertEqual(status, 1)
                        self.assertEqual(output, "")
                        self.assertIn(message, error)
                        self.assertNotIn("run not found", error)
                        self.assertNotIn("private-publication-canary", error)
                        self.assertNotIn("Traceback", error)
                        self.assertFalse(state.exists())
                        self.assertEqual(snapshot(root), before)

    def test_bad_sources_never_construct_a_publisher_or_touch_existing_state(self):
        for storage in ("json", "sqlite"):
            with TemporaryDirectory() as tmp:
                root, state = Path(tmp), Path(tmp) / "state"
                state.mkdir()
                (state / "keep.bin").write_bytes(b"existing-workspace-canary")
                for source, message in source_cases(root):
                    with self.subTest(storage=storage, source=source.name):
                        before = snapshot(state)
                        with patch.object(cli, "LocalControlPlane", side_effect=AssertionError("publisher constructed before admission")) as control:
                            status, output, error = invoke(["publish", str(source), "--state-dir", str(state), "--storage", storage])
                        control.assert_not_called()
                        self.assertEqual(status, 1)
                        self.assertEqual(output, "")
                        self.assertIn(message, error)
                        self.assertEqual(snapshot(state), before)

    def test_authoring_verification_precedes_publisher_and_preserves_package(self):
        for storage in ("json", "sqlite"):
            with self.subTest(storage=storage), TemporaryDirectory() as tmp:
                root, package, state = Path(tmp), Path(tmp) / "authoring", Path(tmp) / "state"
                skill = root / "SKILL.md"
                skill.write_text("## Checklist\n1. Review draft\n", encoding="utf-8")
                self.assertEqual(invoke(["authoring-export", str(skill), "--output-dir", str(package)])[0], 0)
                (package / "workflow.json").write_text("{}", encoding="utf-8")
                before = snapshot(package)
                status, output, error = invoke(["authoring-publish", str(package), "--state-dir", str(state), "--storage", storage])
                self.assertEqual((status, output, error), (1, "", "authoring artifact verification failed\n"))
                self.assertFalse(state.exists())
                self.assertEqual(snapshot(package), before)
                with patch.object(cli, "LocalControlPlane", side_effect=AssertionError("publisher constructed before verification")) as control:
                    self.assertEqual(invoke(["authoring-publish", str(package), "--state-dir", str(state), "--storage", storage])[0], 1)
                control.assert_not_called()

    def test_bundle_verification_keeps_its_existing_preinitialization_refusal(self):
        for storage in ("json", "sqlite"):
            with self.subTest(storage=storage), TemporaryDirectory() as tmp:
                bundle, state = Path(tmp) / "broken.s2w", Path(tmp) / "state"
                bundle.write_bytes(b"invalid-public-bundle-example")
                with patch.object(cli, "LocalControlPlane", side_effect=AssertionError("publisher constructed before verification")) as control:
                    status, output, error = invoke(["bundle-publish", str(bundle), "--state-dir", str(state), "--storage", storage])
                self.assertEqual(status, 1)
                self.assertEqual(output, "")
                self.assertIn("verification failed", error)
                control.assert_not_called()
                self.assertFalse(state.exists())
                self.assertEqual(bundle.read_bytes(), b"invalid-public-bundle-example")

    def test_all_local_publish_commands_keep_success_immutability_and_no_execution(self):
        for storage in ("json", "sqlite"):
            with TemporaryDirectory() as tmp:
                root, package = Path(tmp), Path(tmp) / "authoring"
                skill = ROOT / "examples/skills/approval-flow/SKILL.md"
                self.assertEqual(invoke(["authoring-export", str(skill), "--output-dir", str(package)])[0], 0)
                source = package / "workflow.json"
                original = source.read_bytes()
                workflow = json.loads(original)
                bundle = root / "workflow.s2w"
                self.assertEqual(invoke(["bundle-create", str(source), "--output", str(bundle)])[0], 0)
                for command, location in (("publish", source), ("authoring-publish", package), ("bundle-publish", bundle)):
                    with self.subTest(storage=storage, command=command):
                        state = root / command
                        arguments = [command, str(location), "--state-dir", str(state), "--storage", storage]
                        status, output, error = invoke(arguments)
                        self.assertEqual((status, error), (0, ""))
                        first = json.loads(output)
                        self.assertEqual(first["status"], "published")
                        again, output, error = invoke(arguments)
                        self.assertEqual((again, error), (0, ""))
                        self.assertEqual(json.loads(output), first)
                        control = LocalControlPlane(state, storage=storage)
                        self.assertEqual(len(control.list_workflows()), 1)
                        self.assertEqual(control.list_runs(), [])
                        self.assertEqual([event["type"] for event in control.list_audit_events()], ["workflow_published"])
                        expected = copy.deepcopy(workflow)
                        expected["workflow"]["status"] = "published"
                        self.assertEqual(control.get_workflow(first["workflow_id"], first["version"]), expected)
                        self.assertEqual(source.read_bytes(), original)

    def test_control_plane_still_revalidates_after_cli_precheck(self):
        workflow = json.loads((ROOT / "examples/workflows/approval-flow.workflow.json").read_text(encoding="utf-8"))
        with TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"

            def create_control(*args, **kwargs):
                workflow["entry"] = "missing"
                return LocalControlPlane(*args, **kwargs)

            with patch.object(cli, "_load_json", return_value=workflow), \
                 patch.object(cli, "LocalControlPlane", side_effect=create_control):
                status, output, error = invoke(["publish", "synthetic.json", "--state-dir", str(state), "--storage", "sqlite"])
            self.assertEqual(status, 1)
            self.assertEqual(output, "")
            self.assertIn("entry must reference", error)
            control = LocalControlPlane(state, storage="sqlite")
            self.assertEqual(control.list_workflows(), [])
            self.assertEqual(control.list_runs(), [])
            self.assertEqual(control.list_audit_events(), [])
            self.assertEqual(list(control.workflows_dir.rglob("*.json")), [])
