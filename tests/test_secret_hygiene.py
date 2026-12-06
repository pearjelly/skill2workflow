import io
import json
import os
import subprocess
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.secret_hygiene import (
    MAX_JSON_BYTES,
    has_secret_like_values,
    main,
    scan_json_paths,
    scan_json_value,
    scan_repository,
    scan_repository_paths,
)


ROOT = Path(__file__).resolve().parents[1]


_HEADER_FIXTURE = "Bearer sk-live-secret-value"


def _workflow(request):
    return {"connector": {"request": request}}


def _header_finding(source):
    return {"source": source, "path": "$.connector.request.headers.Authorization",
            "reason": "secret-like key and value", "value_preview": "<redacted>"}


class SecretHygieneTests(TestCase):
    def test_scan_json_value_flags_obvious_secret_headers(self):
        workflow = _workflow({"headers": {"Authorization": _HEADER_FIXTURE}})
        self.assertEqual(scan_json_value(workflow, source="workflow.json"), [_header_finding("workflow.json")])

    def test_repository_scan_rejects_private_paths_and_unapproved_binary_locations(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            safe_image = root / "docs" / "assets" / "public.jpg"
            safe_image.parent.mkdir(parents=True)
            safe_image.write_bytes(b"public")
            unsafe_link = root / "linked-public.jpg"
            unsafe_link.symlink_to(safe_image)
            unsafe_paths = (
                root / "customer-auth.png",
                root / "private" / "case.json",
                root / "credentials.json",
                root / "runtime.sqlite3",
                root / "operator-export.jsonl",
                root / "signing-key.pem",
            )
            for path in unsafe_paths:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"private")

            findings = scan_repository_paths(
                root,
                [safe_image, unsafe_link, *unsafe_paths],
            )

        self.assertEqual(
            {Path(finding["source"]).name for finding in findings},
            {unsafe_link.name, *(path.name for path in unsafe_paths)},
        )
        self.assertTrue(
            all(finding["value_preview"] == "<not-read>" for finding in findings)
        )

    def test_repository_mode_respects_gitignore_and_rejects_unignored_root_media(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            subprocess.run(
                ["git", "init", "--quiet", str(root)],
                check=True,
                capture_output=True,
                text=True,
            )
            (root / ".gitignore").write_text("/*-auth.png\n", encoding="utf-8")
            (root / "ignored-auth.png").write_bytes(b"ignored")
            (root / "customer-export.png").write_bytes(b"unsafe")

            completed = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / "secret_hygiene.py"),
                    "--repository-root",
                    str(root),
                ],
                text=True,
                capture_output=True,
            )

        self.assertEqual(completed.returncode, 1)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["ok"], False)
        sources = [finding["source"] for finding in payload["findings"]]
        self.assertTrue(any(source.endswith("customer-export.png") for source in sources))
        self.assertFalse(any(source.endswith("ignored-auth.png") for source in sources))

    def test_scan_json_value_allows_documented_placeholders(self):
        workflow = _workflow({
            "url": "http://127.0.0.1:8080/example",
            "headers": {"Authorization": "Bearer <redacted>", "X-API-Key": "example-token"},
            "body": {"password": "placeholder", "client_secret": "REDACTED"},
        })
        self.assertEqual(scan_json_value(workflow, source="workflow.json"), [])

    def test_json_path_scan_fails_closed_without_following_or_echoing(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            valid = root / "valid.json"
            valid.write_text('{"value": "placeholder"}', encoding="utf-8")
            linked = root / "linked.json"
            linked.symlink_to(valid)
            oversized = root / "oversized.json"
            oversized.write_bytes(b" " * (MAX_JSON_BYTES + 1))
            invalid_utf8 = root / "invalid-utf8.json"
            invalid_utf8.write_bytes(b"{\"value\": \xff}")
            invalid_json = root / "invalid.json"
            invalid_json.write_text('{"value":', encoding="utf-8")
            missing = root / "missing.json"

            findings = scan_json_paths(
                [linked, oversized, invalid_utf8, invalid_json, missing]
            )

        by_name = {
            Path(finding["source"]).name: finding for finding in findings
        }
        self.assertEqual(
            {name: finding["reason"] for name, finding in by_name.items()},
            {
                "linked.json": "symbolic JSON path is not allowed",
                "oversized.json": "JSON file exceeds scan size limit",
                "invalid-utf8.json": "JSON file is not valid UTF-8",
                "invalid.json": "invalid JSON",
                "missing.json": "JSON file is unavailable",
            },
        )
        self.assertTrue(
            all(
                finding["value_preview"] in ("<redacted>", "<not-read>")
                for finding in findings
            )
        )

    def test_scanner_reports_ambiguous_json_and_unreadable_inputs_without_blocking(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            invalid = {"duplicate.json": '{"field":"first","field":"second"}',
                       "deep.json": "[" * 2000 + "0" + "]" * 2000, "number.json": "[NaN]"}
            for name, content in invalid.items():
                (root / name).write_text(content)
            target = root / "folder"
            target.mkdir()
            (target / "private.json").write_text('{"password":"fixture-only"}')
            (root / "link").symlink_to(target, target_is_directory=True)
            inputs = [*invalid, "link"]
            expected = {**dict.fromkeys(invalid, "invalid JSON"), "link": "symbolic JSON path is not allowed"}
            if hasattr(os, "mkfifo"):
                os.mkfifo(root / "pipe.json")
                inputs.append("pipe.json")
                expected["pipe.json"] = "JSON file is unavailable"
            result = subprocess.run([sys.executable, str(ROOT / "scripts" / "secret_hygiene.py"), *inputs],
                                    cwd=root, timeout=5, capture_output=True, text=True)
            self.assertEqual((result.returncode, result.stderr), (1, ""))
            report = json.loads(result.stdout)
            self.assertEqual(set(report["scanned"]), set(inputs))
            self.assertEqual({finding["source"]: finding["reason"] for finding in report["findings"]}, expected)
            self.assertNotIn("fixture-only", result.stdout)

    def test_authoring_verdict_preserves_full_scan_depth_and_placeholder_rules(self):
        for value in ({"nested": {"Authorization": ["Bearer <redacted>"]}},
                      {"nested": {"Authorization": ["placeholder", "fictional-value"]}},
                      ["fixture"], "placeholder", None):
            with self.subTest(value=value):
                self.assertIs(has_secret_like_values(value), bool(scan_json_value(value)))
        deep = []
        for _ in range(sys.getrecursionlimit() + 1):
            deep = [deep]
        for scan in (scan_json_value, has_secret_like_values):
            with self.assertRaises(RecursionError):
                scan([{"password": "fictional-value"}, deep])

    def test_directory_report_matches_the_inventory_selected_for_reading(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = root / "first.json"
            first.write_text('{"token":"example"}')
            later = root / "later.json"
            glob = Path.rglob

            def listing(directory, pattern):
                # A second writer supplies another file after the first inventory is exhausted.
                yield from glob(directory, pattern)
                later.write_text('{"token":"arrived-later"}')

            output = io.StringIO()
            with patch.object(Path, "rglob", listing), redirect_stdout(output):
                status = main([str(root)])

            self.assertTrue(later.exists())
            self.assertEqual(status, 0)
            self.assertEqual(json.loads(output.getvalue()), {"ok": True, "scanned": [str(first)], "findings": []})

    def test_repository_file_inventory_is_not_expanded_as_a_directory_on_read(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            member = root / "member.json"
            member.write_text("{}")
            is_file = Path.is_file

            def admit(path):
                result = is_file(path)
                if result and path == member:
                    path.rename(root / "prior")
                    path.mkdir()
                    (path / "later.json").write_text("{}")
                return result

            with patch.object(Path, "is_file", admit):
                inventory, issues = scan_repository(root)
            self.assertEqual(inventory, [member])
            self.assertEqual(issues, [{"source": str(member), "path": "$", "reason": "JSON file is unavailable",
                                       "value_preview": "<not-read>"}])

    def test_committed_workflow_examples_do_not_contain_obvious_secrets(self):
        workflow_paths = sorted((ROOT / "examples" / "workflows").glob("*.json"))

        findings = scan_json_paths(workflow_paths)

        self.assertEqual(findings, [])

    def test_secret_hygiene_script_exits_nonzero_for_secret_like_fixture(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            workflow_path = Path(temp_dir) / "unsafe.workflow.json"
            workflow = _workflow({"headers": {"Authorization": _HEADER_FIXTURE}})
            workflow_path.write_text(json.dumps(workflow), encoding="utf-8")
            completed = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "secret_hygiene.py"), str(workflow_path)],
                text=True,
                capture_output=True,
            )

        self.assertEqual(completed.returncode, 1)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["ok"], False)
        self.assertEqual(payload["findings"], [_header_finding(str(workflow_path))])
