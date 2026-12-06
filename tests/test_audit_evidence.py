"""Tests for bounded, redacted local audit evidence exports."""

from __future__ import annotations

import json
import copy
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

import skill2workflow.audit_evidence as audit_evidence
from skill2workflow.audit_evidence import (
    MAX_AUDIT_EVIDENCE_BYTES,
    export_audit_evidence,
    validate_audit_evidence,
    verify_audit_evidence_file,
)
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.sqlite_lock_probe import _wal_writer
from skill2workflow.state_layout import STATE_LAYOUT_MARKER
from skill2workflow.storage import _append_audit_connection


def _append_wal_audit(connection):
    _append_audit_connection(connection, {"type": "new_concurrent_event", "workflow_id": "workflow_evidence",
                                          "workflow_version": "1.0.0", "run_id": "run_evidence",
                                          "timestamp": "2026-08-31T00:00:01Z"})


def _tamper_wal_audit(connection):
    connection.execute("update audit_events set payload_json = ? where sequence = 3",
                       (json.dumps({"type": "tampered_canary"}),))


class AuditEvidenceExportTests(TestCase):
    @skipUnless(hasattr(os, "O_NOFOLLOW") and os.open in os.supports_dir_fd,
                "requires directory-relative file operations")
    def test_anchored_evidence_publishes_only_the_staged_inode_it_wrote(self):
        from stat import S_ISREG

        from skill2workflow.private_json import write_private_json_anchored

        real_sync = os.fsync
        for require_missing in (True, False):
            with self.subTest(require_missing=require_missing), TemporaryDirectory() as temporary:
                root = Path(temporary)
                output = root / "audit.json"
                replacement = root / "alternate.json"
                replacement.write_text('{"foreign":true}', encoding="utf-8")
                if not require_missing:
                    output.write_text('{"previous":true}', encoding="utf-8")

                def exchange_after_sync(fd, root=root, replacement=replacement):
                    real_sync(fd)
                    if S_ISREG(os.fstat(fd).st_mode):
                        staged, = root.glob(".evidence-*")
                        replacement.replace(staged)

                with patch.object(os, "fsync", exchange_after_sync), self.assertRaisesRegex(ValueError, "staged private JSON changed"):
                    write_private_json_anchored(output, {"approved": True}, require_missing=require_missing)
                if require_missing:
                    self.assertFalse(output.exists())
                else:
                    self.assertEqual(output.read_text(), '{"previous":true}')
                foreign, = root.glob(".evidence-*")
                self.assertEqual(foreign.read_text(), '{"foreign":true}')

    @skipUnless(hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW") and os.open in os.supports_dir_fd,
                "requires directory-relative file operations")
    def test_anchored_evidence_read_holds_a_fixed_number_of_directory_descriptors(self):
        from skill2workflow.private_json import read_json_anchored

        real_open, real_close = os.open, os.close
        directories = set()
        peak = 0

        def track_open(*args, **options):
            nonlocal peak
            fd = real_open(*args, **options)
            if args[1] & os.O_DIRECTORY:
                directories.add(fd)
                peak = max(peak, len(directories))
            return fd

        def track_close(fd):
            directories.discard(fd)
            real_close(fd)

        with TemporaryDirectory() as temporary:
            evidence = Path(temporary).joinpath(*(f"level-{i}" for i in range(20)), "audit.json")
            evidence.parent.mkdir(parents=True)
            evidence.write_text('{"used": true}', encoding="utf-8")
            with (patch.object(os, "supports_dir_fd", os.supports_dir_fd | {track_open}),
                  patch.object(os, "open", track_open), patch.object(os, "close", track_close)):
                self.assertEqual(read_json_anchored(evidence), {"used": True})
        self.assertEqual(directories, set())
        self.assertLessEqual(peak, 3)

    def _seed(self, state_dir: Path) -> None:
        control = LocalControlPlane(state_dir, storage="sqlite")
        for event_type in ("run_started", "connector_failed", "run_completed"):
            control.store.append_audit(
                {
                    "type": event_type,
                    "workflow_id": "workflow_evidence",
                    "workflow_version": "1.0.0",
                    "run_id": "run_evidence",
                    "timestamp": "2026-08-31T00:00:00Z",
                    "error": "private provider diagnostic",
                    "connector_metadata": {"credential": "private connector value"},
                }
            )

    def test_export_chain_and_page_share_snapshot_during_concurrent_append(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = root / "state#literal"
            output = root / "evidence.json"
            self._seed(state)
            database = state / "state.sqlite3"
            control = LocalControlPlane(state, storage="sqlite")
            before = control.verify_audit_integrity()
            original_page = audit_evidence.build_audit_event_page_from_control

            def append_then_read(*args, **kwargs):
                commit()
                return original_page(*args, **kwargs)

            with _wal_writer(database, _append_wal_audit) as commit:
                with patch.object(audit_evidence, "build_audit_event_page_from_control", side_effect=append_then_read):
                    export_audit_evidence(state, output, max_items=2, workflow_id="workflow_evidence")
            evidence = json.loads(output.read_text(encoding="utf-8"))
            after = control.verify_audit_integrity()
            self.assertEqual(evidence["integrity"]["event_count"], before["event_count"])
            self.assertEqual(evidence["integrity"]["head_digest"], before["head_digest"])
            self.assertEqual(evidence["audit_page"]["window"]["total"], before["event_count"])
            self.assertNotIn("new_concurrent_event", json.dumps(evidence))
            self.assertEqual(after["event_count"], before["event_count"] + 1)
            self.assertNotEqual(after["head_digest"], before["head_digest"])

    def test_missing_source_is_not_initialized_or_exported(self):
        with TemporaryDirectory(prefix="private-source-canary-") as temporary:
            root = Path(temporary)
            state, output = root / "missing-state", root / "audit.json"
            with self.assertRaisesRegex(ValueError, "audit evidence source unavailable") as error:
                export_audit_evidence(state, output)
            self.assertNotIn(temporary, str(error.exception))
            self.assertFalse(state.exists())
            self.assertFalse(output.exists())

    def test_export_does_not_mix_later_tampering_into_a_verified_snapshot(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            state, output = root / "state", root / "audit.json"
            self._seed(state)
            database = state / "state.sqlite3"
            with _wal_writer(database, _tamper_wal_audit) as commit:
                original_page = audit_evidence.build_audit_event_page_from_control

                def tamper_then_read(*args, **kwargs):
                    commit()
                    return original_page(*args, **kwargs)

                with patch.object(audit_evidence, "build_audit_event_page_from_control", side_effect=tamper_then_read):
                    export_audit_evidence(state, output, max_items=3)
            evidence = json.loads(output.read_text(encoding="utf-8"))
            self.assertNotIn("tampered_canary", json.dumps(evidence))
            self.assertEqual(evidence["audit_page"]["events"][-1]["type"], "run_completed")
            self.assertEqual(LocalControlPlane(state, storage="sqlite").verify_audit_integrity()["status"], "invalid")

    def test_legacy_unsealed_audit_is_rejected_without_migration(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            state, output = root / "state", root / "audit.json"
            from skill2workflow.state_layout import SPLIT_STATE_LAYOUT_VERSION, write_state_layout_marker
            write_state_layout_marker(state, layout=SPLIT_STATE_LAYOUT_VERSION)
            self._seed(state)
            database = state / "control.sqlite3"
            with closing(sqlite3.connect(database)) as connection, connection:
                connection.execute("create table audit_legacy as select sequence,event_type,workflow_id,workflow_version,run_id,timestamp,payload_json from audit_events")
                connection.execute("drop table audit_events")
                connection.execute("alter table audit_legacy rename to audit_events")
            before = database.read_bytes()
            with self.assertRaisesRegex(ValueError, "audit evidence export requires valid SQLite audit integrity"):
                export_audit_evidence(state, output)
            self.assertEqual(database.read_bytes(), before)
            with closing(sqlite3.connect(database)) as connection:
                columns = {row[1] for row in connection.execute("pragma table_info(audit_events)")}
            self.assertNotIn("digest", columns)
            self.assertFalse(output.exists())

    def test_unversioned_state_still_requires_explicit_upgrade_without_mutation(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            state, output = root / "state", root / "audit.json"
            self._seed(state)
            (state / STATE_LAYOUT_MARKER).unlink()
            database = state / "state.sqlite3"
            before = database.read_bytes()
            with self.assertRaisesRegex(ValueError, "explicit state-upgrade"):
                export_audit_evidence(state, output)
            self.assertEqual(database.read_bytes(), before)
            self.assertFalse((state / STATE_LAYOUT_MARKER).exists())
            self.assertFalse(output.exists())

    def test_export_opens_existing_database_read_only_and_redacts_sqlite_failures(self):
        with TemporaryDirectory(prefix="private-source-canary-") as temporary:
            root = Path(temporary)
            state, output = root / "state?literal", root / "audit.json"
            self._seed(state)
            database = state / "state.sqlite3"
            before = database.read_bytes()
            real_connect = sqlite3.connect
            calls = []

            def readonly(database_uri, *args, **kwargs):
                self.assertTrue(kwargs.get("uri"))
                self.assertTrue(str(database_uri).endswith("?mode=ro"))
                connection = real_connect(database_uri, *args, **kwargs)
                with self.assertRaises(sqlite3.OperationalError):
                    connection.execute("create table readonly_canary (value integer)")
                calls.append(True)
                return connection

            with patch.object(audit_evidence.sqlite3, "connect", side_effect=readonly):
                export_audit_evidence(state, output)
            self.assertEqual(calls, [True])
            self.assertEqual(database.read_bytes(), before)
            output.unlink()
            with patch.object(audit_evidence.sqlite3, "connect", side_effect=sqlite3.OperationalError("private-error-canary")):
                with self.assertRaisesRegex(ValueError, "audit evidence source unavailable") as error:
                    export_audit_evidence(state, output)
            self.assertNotIn("private-error-canary", str(error.exception))
            self.assertFalse(output.exists())

    def test_exports_only_bounded_redacted_page_after_valid_chain(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            state_dir = root / "state"
            output = root / "evidence" / "audit.json"
            self._seed(state_dir)

            result = export_audit_evidence(
                state_dir,
                output,
                max_items=2,
                workflow_id="workflow_evidence",
            )

            exported = json.loads(output.read_text(encoding="utf-8"))
            permissions = os.stat(output).st_mode & 0o777

        serialized = json.dumps(exported, ensure_ascii=False)
        self.assertEqual(result["event_count"], 2)
        self.assertTrue(result["truncated"])
        self.assertEqual(exported["schema_version"], "skill2workflow-audit-evidence-0.1.0")
        self.assertEqual(exported["audit_page"]["window"]["max_items"], 2)
        self.assertTrue(exported["audit_page"]["window"]["truncated"])
        self.assertTrue(exported["audit_page"]["window"]["next_cursor"])
        self.assertEqual(exported["integrity"]["status"], "valid")
        self.assertNotIn("private provider diagnostic", serialized)
        self.assertNotIn("private connector value", serialized)
        self.assertEqual(permissions, 0o600)

        verification = validate_audit_evidence(exported)
        self.assertEqual(
            verification,
            {
                "schema_version": "skill2workflow-audit-evidence-verification-0.1.0",
                "valid": True,
                "event_count": 2,
                "truncated": True,
                "head_digest": result["head_digest"],
            },
        )

    def test_rejects_unallowlisted_or_inconsistent_evidence_without_reflection(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            state_dir = root / "state"
            output = root / "audit.json"
            self._seed(state_dir)
            export_audit_evidence(state_dir, output, max_items=1)
            evidence = json.loads(output.read_text(encoding="utf-8"))

        for version in (None, "skill2workflow-audit-evidence-9.0.0", True):
            with self.subTest(version=version), self.assertRaisesRegex(ValueError, "audit evidence is invalid"):
                validate_audit_evidence({**evidence, "schema_version": version})

        evidence["audit_page"]["events"][0]["private_raw_error"] = "do-not-reflect"
        with self.assertRaisesRegex(ValueError, "audit evidence is invalid") as error:
            validate_audit_evidence(evidence)
        self.assertNotIn("do-not-reflect", str(error.exception))

        evidence["audit_page"]["events"][0].pop("private_raw_error")
        evidence["audit_page"]["window"]["returned"] = 0
        with self.assertRaisesRegex(ValueError, "audit evidence is invalid"):
            validate_audit_evidence(evidence)

    def test_optional_page_consistency_checks_counts_and_cursor_without_breaking_legacy(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            state, output = root / "state", root / "audit.json"
            self._seed(state)
            export_audit_evidence(state, output, max_items=2)
            original = json.loads(output.read_text(encoding="utf-8"))
            self.assertTrue(validate_audit_evidence(original, check_page_consistency=True)["valid"])
            with self.assertRaisesRegex(ValueError, "option must be boolean"):
                validate_audit_evidence(original, check_page_consistency="yes")

        examples = []
        mismatch = copy.deepcopy(original)
        mismatch["integrity"]["event_count"] = 4
        examples.append(mismatch)
        excessive = copy.deepcopy(original)
        excessive["audit_page"]["window"]["total"] = 4
        examples.append(excessive)
        invalid_cursor = copy.deepcopy(original)
        invalid_cursor["audit_page"]["window"]["next_cursor"] = "privateCanary"
        examples.append(invalid_cursor)
        incomplete = copy.deepcopy(original)
        incomplete["audit_page"]["events"].pop()
        incomplete["audit_page"]["window"]["returned"] = 1
        examples.append(incomplete)
        hidden = copy.deepcopy(original)
        hidden["audit_page"]["window"]["truncated"] = False
        hidden["audit_page"]["window"]["next_cursor"] = ""
        examples.append(hidden)
        for evidence in examples:
            with self.subTest(evidence=evidence):
                self.assertTrue(validate_audit_evidence(evidence)["valid"])
                with self.assertRaisesRegex(ValueError, "audit evidence page consistency check failed") as error:
                    validate_audit_evidence(evidence, check_page_consistency=True)
                self.assertNotIn("privateCanary", str(error.exception))

    def test_page_consistency_accepts_filtered_and_sparse_sequence_evidence(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            state, output = root / "state", root / "audit.json"
            self._seed(state)
            database = state / "state.sqlite3"
            with closing(sqlite3.connect(database)) as connection, connection:
                connection.execute("delete from audit_events where sequence = 2")
            from skill2workflow.storage import rebuild_audit_integrity
            rebuild_audit_integrity(database)
            export_audit_evidence(state, output, max_items=1, event_type="run_completed")
            evidence = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(evidence["integrity"]["event_count"], 2)
            self.assertEqual(evidence["audit_page"]["events"][0]["sequence"], 3)
            self.assertEqual(evidence["audit_page"]["window"]["total"], 1)
            self.assertTrue(validate_audit_evidence(evidence, check_page_consistency=True)["valid"])

    def test_page_consistency_accepts_empty_and_untruncated_pages(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = root / "state"
            control = LocalControlPlane(state, storage="sqlite")
            for phase in ("empty", "one"):
                if phase == "one":
                    control.store.append_audit({"type":"run_completed"})
                for max_items in (1, 10):
                    output = root / (phase + str(max_items) + ".json")
                    export_audit_evidence(state, output, max_items=max_items)
                    self.assertTrue(verify_audit_evidence_file(output, check_page_consistency=True)["valid"])
                    page = json.loads(output.read_text(encoding="utf-8"))["audit_page"]
                    self.assertFalse(page["window"]["truncated"])
                    self.assertEqual(page["window"]["returned"], 0 if phase == "empty" else 1)

    def test_returned_count_rejects_booleans_but_preserves_legacy_float_integer(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            state, output = root / "state", root / "audit.json"
            self._seed(state)
            export_audit_evidence(state, output, max_items=1)
            original = json.loads(output.read_text(encoding="utf-8"))
            evidence = copy.deepcopy(original)
            evidence["audit_page"]["window"]["returned"] = True
            with self.assertRaisesRegex(ValueError, "audit evidence is invalid"):
                validate_audit_evidence(evidence)
            evidence["audit_page"]["window"]["returned"] = 1.0
            self.assertTrue(validate_audit_evidence(evidence)["valid"])

    def test_verification_rejects_unsafe_or_oversize_input_before_parsing(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            state_dir = root / "state"
            output = root / "audit.json"
            self._seed(state_dir)
            export_audit_evidence(state_dir, output)

            output.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "owner-only"):
                verify_audit_evidence_file(output)
            output.chmod(0o600)

            outside = root / "outside.json"
            outside.write_text("{}", encoding="utf-8")
            output.unlink()
            output.symlink_to(outside)
            with self.assertRaisesRegex(ValueError, "symbolic link"):
                verify_audit_evidence_file(output)

            output.unlink()
            output.write_bytes(b"x" * (MAX_AUDIT_EVIDENCE_BYTES + 1))
            output.chmod(0o600)
            with self.assertRaisesRegex(ValueError, "byte limit"):
                verify_audit_evidence_file(output)

    def test_deep_or_parser_limited_json_fails_with_fixed_private_error(self):
        with TemporaryDirectory(prefix="private-input-canary-") as temporary:
            path = Path(temporary) / "evidence.json"
            path.write_text("[" * 5000 + "]" * 5000, encoding="utf-8")
            path.chmod(0o600)
            with self.assertRaisesRegex(ValueError, "(?:anchored JSON file|audit evidence) is invalid") as error:
                verify_audit_evidence_file(path)
            self.assertNotIn(temporary, str(error.exception))
            path.write_text("{}", encoding="utf-8")
            for failure in (ValueError("private-parser-canary"), RecursionError("private-parser-canary")):
                with self.subTest(failure=type(failure).__name__), patch(
                        "skill2workflow.private_json.json.loads", side_effect=failure):
                    with self.assertRaisesRegex(ValueError, "anchored JSON file is invalid") as error:
                        verify_audit_evidence_file(path)
                    self.assertNotIn("private-parser-canary", str(error.exception))

    def test_large_valid_integer_preserves_interpreter_compatibility(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            state, output = root / "state", root / "audit.json"
            self._seed(state)
            export_audit_evidence(state, output, max_items=1)
            text = output.read_text(encoding="utf-8")
            self.assertIn('"attempt": 0', text)
            output.write_text(text.replace('"attempt": 0', '"attempt": ' + "9" * 5000, 1), encoding="utf-8")
            output.chmod(0o600)
            self.assertTrue(verify_audit_evidence_file(output, check_page_consistency=True)["valid"])

    def test_huge_integer_verification_is_bounded_and_private(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "audit.json"
            self._seed(root / "state")
            export_audit_evidence(root / "state", output, max_items=1)
            original = output.read_text(encoding="utf-8")
            huge = "9" * 900000
            output.write_text(original.replace('"attempt": 0', '"attempt": ' + huge, 1), encoding="utf-8")
            self.assertLess(output.stat().st_size, MAX_AUDIT_EVIDENCE_BYTES)
            package_root = str(Path(audit_evidence.__file__).resolve().parent.parent)
            script = ("import sys; sys.path.insert(0, sys.argv[1]); "
                      "from skill2workflow.audit_evidence import verify_audit_evidence_file; "
                      "print(verify_audit_evidence_file(sys.argv[2], check_page_consistency=True)['valid'])")
            result = subprocess.run([sys.executable, "-I", "-c", script, package_root, str(output)],
                                    capture_output=True, text=True, timeout=8)
            self.assertEqual(result.returncode, 0, result.stderr[:1000])
            self.assertEqual(result.stdout.strip(), "True")
            self.assertNotIn(huge[:100], result.stderr)
            output.write_text(original.replace('"attempt": 0', '"attempt": -' + huge, 1), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "audit evidence is invalid") as error:
                verify_audit_evidence_file(output)
            self.assertNotIn(huge[:100], str(error.exception))

    def test_large_integer_comparisons_match_native_integers(self):
        tokens = ["-" + "9" * 130, "-" + "1" * 129, "-1", "0", "1",
                  "9" * 128, "1" * 129, "2" * 129, "9" * 130]
        for left in tokens:
            for right in tokens:
                with self.subTest(left_length=len(left), right_length=len(right),
                                  left_start=left[:2], right_start=right[:2]):
                    a = audit_evidence._parse_evidence_integer(left)
                    b = audit_evidence._parse_evidence_integer(right)
                    self.assertEqual((a == b, a < b, a <= b, a > b, a >= b),
                                     (int(left) == int(right), int(left) < int(right),
                                      int(left) <= int(right), int(left) > int(right),
                                      int(left) >= int(right)))

    def test_huge_counts_and_sequences_preserve_numeric_comparisons(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "audit.json"
            self._seed(root / "state")
            export_audit_evidence(root / "state", output, max_items=1)
            original = output.read_text(encoding="utf-8")
            huge = "9" * 10000
            counts = original.replace('"event_count": 3', '"event_count": ' + huge, 1)
            counts = counts.replace('"total": 3', '"total": ' + huge, 1)
            output.write_text(counts, encoding="utf-8")
            self.assertTrue(verify_audit_evidence_file(output, check_page_consistency=True)["valid"])
            output.write_text(counts.replace('"total": ' + huge, '"total": ' + "8" * 10000, 1), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "page consistency"):
                verify_audit_evidence_file(output, check_page_consistency=True)
            sparse_truncated = original.replace('"sequence": 3', '"sequence": ' + huge, 1)
            self.assertNotEqual(sparse_truncated, original)
            output.write_text(sparse_truncated, encoding="utf-8")
            self.assertTrue(verify_audit_evidence_file(output)["valid"])
            with self.assertRaisesRegex(ValueError, "page consistency"):
                verify_audit_evidence_file(output, check_page_consistency=True)
            export_audit_evidence(root / "state", root / "full.json", max_items=3)
            full = (root / "full.json").read_text(encoding="utf-8")
            ordered = full.replace('"sequence": 1', '"sequence": ' + "1" * 5000, 1)
            ordered = ordered.replace('"sequence": 2', '"sequence": ' + "2" * 5000, 1)
            ordered = ordered.replace('"sequence": 3', '"sequence": ' + "3" * 5000, 1)
            output.write_text(ordered, encoding="utf-8")
            self.assertTrue(verify_audit_evidence_file(output, check_page_consistency=True)["valid"])
            output.write_text(ordered.replace('"sequence": ' + "2" * 5000,
                                              '"sequence": ' + "1" * 5000, 1), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "audit evidence is invalid"):
                verify_audit_evidence_file(output)


    def test_rejects_json_storage_and_leaves_no_output(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "audit.json"
            (root / "state").mkdir()
            (root / "state" / "audit.log.jsonl").write_text('{"type":"run_started"}\n')

            with self.assertRaisesRegex(ValueError, "SQLite"):
                export_audit_evidence(root / "state", output)

            self.assertFalse(output.exists())

    def test_preserves_exact_filters_in_the_exported_page(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            state_dir = root / "state"
            output = root / "audit.json"
            self._seed(state_dir)

            export_audit_evidence(
                state_dir,
                output,
                max_items=1,
                workflow_id="workflow_evidence",
                workflow_version="1.0.0",
                run_id="run_evidence",
                event_type="connector_failed",
            )
            page = json.loads(output.read_text(encoding="utf-8"))["audit_page"]

        self.assertEqual(
            page["filters"],
            {
                "workflow_id": "workflow_evidence",
                "workflow_version": "1.0.0",
                "run_id": "run_evidence",
                "event_type": "connector_failed",
            },
        )
        self.assertEqual(page["window"]["total"], 1)
        self.assertEqual(page["window"]["returned"], 1)
        self.assertFalse(page["window"]["truncated"])
        self.assertEqual(page["window"]["next_cursor"], "")

    def test_rejects_invalid_chain_and_leaves_no_output(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            state_dir = root / "state"
            output = root / "audit.json"
            self._seed(state_dir)
            database = state_dir / "state.sqlite3"
            import sqlite3
            with closing(sqlite3.connect(database)) as connection:
                with connection:
                    connection.execute("UPDATE audit_events SET digest = 'tampered' WHERE sequence = 1")

            with self.assertRaisesRegex(ValueError, "integrity"):
                export_audit_evidence(state_dir, output)

            self.assertFalse(output.exists())

    def test_rejects_preexisting_or_symlink_output_without_touching_it(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            state_dir = root / "state"
            output = root / "audit.json"
            self._seed(state_dir)
            output.write_text("sentinel", encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "must not already exist"):
                export_audit_evidence(state_dir, output)
            self.assertEqual(output.read_text(encoding="utf-8"), "sentinel")

            output.unlink()
            outside = root / "outside.json"
            outside.write_text("sentinel", encoding="utf-8")
            output.symlink_to(outside)
            with self.assertRaisesRegex(ValueError, "symbolic link"):
                export_audit_evidence(state_dir, output)
            self.assertEqual(outside.read_text(encoding="utf-8"), "sentinel")
