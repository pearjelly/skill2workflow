import json
import subprocess
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.cli import main
from skill2workflow.service_bootstrap import _provision_service_workspace
from tests.test_quickstart_preview import write_skill


def _cli(*args):
    stdout, stderr = StringIO(), StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        try:
            status = main(list(args))
        except SystemExit as error:
            status = error.code
    return status, stdout.getvalue(), stderr.getvalue()


def _parse_shell_command(command):
    # Ask a real POSIX shell to parse argv without invoking the command.
    result = subprocess.run(
        ["/bin/sh", "-c", "set -- " + command + '\nfor arg do printf "%s\\000" "$arg"; done'],
        check=True, capture_output=True,
    )
    return result.stdout.decode("utf-8").split("\0")[:-1]


class QuickstartHandoffTests(TestCase):
    def test_text_preview_names_declared_fields_from_the_same_skill_read(self):
        from skill2workflow import quickstart

        schema = {"type": "object", "properties": {
            "items": {"type": "array", "items": {"type": "object", "properties": {
                "客户/编号~": {"type": "integer", "minimum": 1},
            }, "required": ["客户/编号~"], "additionalProperties": False}},
        }, "required": ["items"], "additionalProperties": False}
        with TemporaryDirectory(prefix="private-preview-path-") as temporary:
            parent = Path(temporary).resolve()
            source = write_skill(parent, [], schema)
            root, data = parent / "workspace", parent / "input.json"
            args = ["quickstart", "--root", str(root), "--skill", str(source), "--input", str(data), "--dry-run"]
            original = source.read_text(encoding="utf-8")
            read = quickstart.read_skill_text

            def read_then_replace(path):
                accepted = read(path)
                source.write_text("## Steps\n1. Different source <!-- skill2workflow: human_gate -->\n", encoding="utf-8")
                return accepted

            cases = (
                ({"items": [{}]}, 'Add the required field "/items/0/客户~1编号~0".', 1),
                ({"items": [{"客户/编号~": "private-input-canary"}]}, 'Use a whole number at "/items/0/客户~1编号~0".', 1),
                ({"items": [{"客户/编号~": 0}]}, 'Use a number at or above the declared minimum at "/items/0/客户~1编号~0".', 1),
                ({"items": [{"客户/编号~": 1}]}, "READY", 0),
            )
            for supplied, guidance, expected in cases:
                with self.subTest(expected=guidance), \
                        patch("skill2workflow.quickstart.read_skill_text", side_effect=read_then_replace) as reading, \
                        patch("skill2workflow.quickstart._provision_service_workspace") as provision, \
                        patch("skill2workflow.connectors._open_http_request") as request, \
                        patch("skill2workflow.connectors._apply_http_credentials") as credential:
                    source.write_text(original, encoding="utf-8")
                    data.write_text(json.dumps(supplied), encoding="utf-8")
                    status, text, errors = _cli(*args, "--format", "text")
                    self.assertEqual((status, errors), (expected, ""))
                    self.assertIn(guidance, text)
                    self.assertNotIn("private-input-canary", text)
                    self.assertNotIn(str(parent), text)
                    self.assertNotIn("Different source", text)
                    self.assertNotIn("resume-published", text)
                    reading.assert_called_once()
                    provision.assert_not_called()
                    request.assert_not_called()
                    credential.assert_not_called()
                    self.assertFalse(root.exists())

    def test_text_preview_never_exposes_unknown_fields_and_keeps_json_report_unchanged(self):
        from skill2workflow.quickstart import initialize_quickstart_workspace

        schema = {"type": "object", "properties": {"group": {
            "type": "object", "properties": {}, "additionalProperties": False,
        }}, "additionalProperties": False}
        supplied = {"group": {"private-unknown-key": "private-input-value"}}
        with TemporaryDirectory(prefix="private-preview-") as temporary:
            parent = Path(temporary).resolve()
            source = write_skill(parent, [], schema)
            root, data = parent / "workspace", parent / "input.json"
            data.write_text(json.dumps(supplied), encoding="utf-8")
            args = ["quickstart", "--root", str(root), "--skill", str(source), "--input", str(data), "--dry-run"]
            before = initialize_quickstart_workspace(root, skill_path=source, trigger_input=supplied, dry_run=True)
            status, text, errors = _cli(*args, "--format", "text")
            self.assertEqual((status, errors), (1, ""))
            self.assertIn('Remove undeclared fields from the object at "/group".', text)
            self.assertNotIn("private-unknown-key", text)
            self.assertNotIn("private-input-value", text)
            status, raw, errors = _cli(*args)
            self.assertEqual((status, errors), (1, ""))
            self.assertEqual(json.loads(raw), before)
            self.assertEqual(before["schema_version"], "skill2workflow-workflow-preflight-0.1.0")
            self.assertNotIn("input_schema", before)
            self.assertFalse(root.exists())

    def test_text_preview_keeps_approval_location_and_input_file_refusals(self):
        with TemporaryDirectory(prefix="private-preview-refusal-") as temporary:
            parent = Path(temporary).resolve()
            source = write_skill(parent, [])
            original = source.read_text(encoding="utf-8")
            root = parent / "workspace"
            args = ["quickstart", "--root", str(root), "--skill", str(source), "--dry-run", "--format", "text"]
            with patch("skill2workflow.quickstart._provision_service_workspace") as provision, \
                    patch("skill2workflow.connectors._open_http_request") as request:
                source.write_text(original.replace("1. Review <!-- skill2workflow: human_gate -->", "1. Prepare")
                                  .replace("3. Deliver", "3. Review <!-- skill2workflow: human_gate -->"), encoding="utf-8")
                status, text, errors = _cli(*args)
                self.assertEqual((status, text), (1, ""))
                self.assertIn("before the first human gate", errors)
                source.write_text(original, encoding="utf-8")
                status, text, errors = _cli(*args, "--input", str(parent / "private-missing-input"))
                self.assertEqual((status, text, errors), (1, "", "quickstart operation failed\n"))
                root.mkdir()
                marker = root / "private-existing-file"
                marker.write_text("preserve", encoding="utf-8")
                status, text, errors = _cli(*args)
                self.assertEqual((status, text), (1, ""))
                self.assertIn("must not already exist", errors)
                self.assertEqual(marker.read_text(encoding="utf-8"), "preserve")
                self.assertNotIn(temporary, errors)
                provision.assert_not_called()
                request.assert_not_called()

    def test_text_handoff_commands_review_and_decide_with_quoted_paths(self):
        for reject, terminal in ((False, "completed"), (True, "failed")):
            with self.subTest(reject=reject), TemporaryDirectory() as temporary:
                parent = Path(temporary).resolve()
                root = parent / "team's 试用 $HOME; [draft]"
                input_file = parent / "input.json"
                input_file.write_text('{"note":"private-business-canary"}', encoding="utf-8")
                status, text, stderr = _cli(
                    "quickstart", "--root", str(root), "--input", str(input_file), "--port", "0", "--format", "text",
                )
                self.assertEqual((status, stderr), (0, ""), stderr)
                self.assertIn("waiting for human review", text)
                self.assertIn("service stopped", text)
                self.assertNotIn("private-business-canary", text)
                self.assertNotIn(str(input_file), text)
                token = (root / "secrets" / "ingress-token").read_text(encoding="utf-8").strip()
                self.assertNotIn(token, text)

                commands = [_parse_shell_command(line) for line in text.splitlines() if line.startswith("  skill2workflow ")]
                self.assertEqual([cmd[1] for cmd in commands], [
                    "control-run", "approval-review", "resume-published", "resume-published", "service-doctor", "service",
                ])
                inspect, refresh, approve, reject_argv, doctor, service = commands
                self.assertIn("--show-effects", refresh)
                for cmd in (inspect, approve, reject_argv, refresh):
                    self.assertIn(str(root / "state"), cmd)
                self.assertEqual(reject_argv, approve + ["--reject"])
                self.assertEqual(service[2:], ["--config", str(root / "config" / "service.json")])
                self.assertEqual(doctor[2:], service[2:] + ["--format", "text"])
                status, readiness, stderr = _cli(*doctor[1:])
                self.assertEqual((status, stderr), (0, ""), stderr)
                self.assertEqual(readiness.splitlines()[0], "Service pre-start checks: READY")

                status, detail, stderr = _cli(*inspect[1:])
                self.assertEqual((status, stderr), (0, ""), stderr)
                review = json.loads(detail)
                self.assertEqual(review["run"]["status"], "waiting")
                self.assertNotIn("private-business-canary", detail)
                waiting = next(event for event in reversed(review["events"]) if event["type"] == "human_gate_waiting")
                self.assertEqual(approve[-2:], ["--expected-waiting-sequence", str(waiting["sequence"])])
                status, fresh, stderr = _cli(*refresh[1:], "--format", "json")
                self.assertEqual((status, stderr), (0, ""), stderr)
                self.assertEqual(json.loads(fresh)["operator_commands"]["approve_run"], approve)

                status, result, stderr = _cli(*(reject_argv if reject else approve)[1:])
                self.assertEqual((status, stderr), (0, ""), stderr)
                self.assertEqual(json.loads(result)["status"], terminal)
                self.assertNotIn("private-business-canary", result)

    def test_text_preview_keeps_exit_status_no_workspace_and_no_commands(self):
        with TemporaryDirectory() as temporary:
            parent = Path(temporary).resolve()
            root = parent / "workspace"
            source = write_skill(parent, [{"from": "/input/record", "to": "/query/record"}])
            data = parent / "input.json"
            data.write_text('{"record":"private-preview-canary"}', encoding="utf-8")
            for ready, supplied in ((True, ["--input", str(data)]), (False, [])):
                with self.subTest(ready=ready):
                    args = ["quickstart", "--root", str(root), "--skill", str(source), "--dry-run", *supplied]
                    json_status, machine, json_error = _cli(*args)
                    self.assertEqual(_cli(*args, "--format", "json"), (json_status, machine, json_error))
                    status, text, stderr = _cli(*args, "--format", "text")
                    self.assertEqual((status, stderr), (json_status, json_error))
                    self.assertEqual(status, 0 if ready else 1)
                    self.assertIs(json.loads(machine)["ready"], ready)
                    self.assertEqual(text.splitlines()[0], "READY" if ready else "BLOCKED")
                    for private in ("private-preview-canary", str(parent), "resume-published", "operator_commands"):
                        self.assertNotIn(private, text)
                    self.assertFalse(root.exists())

    def test_text_refuses_unprintable_canonical_paths_before_bootstrap(self):
        with TemporaryDirectory() as temporary:
            parent = Path(temporary).resolve()
            unprintable = parent / "private-parent\ncanary"
            unprintable.mkdir()
            alias = parent / "ordinary-alias"
            alias.symlink_to(unprintable, target_is_directory=True)
            for root in (parent / "private-root\x1bcanary", alias / "workspace", parent / "bidi\u202edraft"):
                with self.subTest(root=repr(root)), patch("skill2workflow.quickstart._provision_service_workspace") as provision:
                    status, text, stderr = _cli("quickstart", "--root", str(root), "--format", "text")
                    self.assertEqual((status, text), (1, ""))
                    self.assertIn("use --format json", stderr)
                    self.assertNotIn(str(parent), stderr)
                    self.assertNotIn("canary", stderr)
                    self.assertFalse(root.exists())
                    provision.assert_not_called()
            status, text, stderr = _cli("quickstart", "--root", str(alias / "workspace"))
            self.assertEqual((status, stderr), (0, ""), stderr)
            self.assertEqual(json.loads(text)["root"], str(unprintable / "workspace"))

    def test_text_refuses_path_the_output_cannot_encode_before_bootstrap(self):
        class AsciiOutput(StringIO):
            encoding = "ascii"

            def write(self, value):
                value.encode(self.encoding)
                return super().write(value)

        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "试用"
            stdout, stderr = AsciiOutput(), StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr), patch(
                "skill2workflow.quickstart._provision_service_workspace", wraps=_provision_service_workspace,
            ) as provision:
                status = main(["quickstart", "--root", str(root), "--format", "text"])
            self.assertEqual((status, stdout.getvalue()), (1, ""))
            self.assertIn("UTF-8 output", stderr.getvalue())
            self.assertNotIn(str(root), stderr.getvalue())
            self.assertFalse(root.exists())
            provision.assert_not_called()
