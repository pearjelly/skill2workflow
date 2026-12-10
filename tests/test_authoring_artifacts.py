import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from skill2workflow._directory_publish import publish_directory
from skill2workflow.authoring_artifacts import (
    create_authoring_artifacts,
    load_verified_authoring_workflow,
    preflight_authoring_repair,
    repair_authoring_artifacts,
    verify_authoring_artifacts,
)
from skill2workflow.bundles import create_authoring_bundle
from skill2workflow.visualizer import workflow_to_litegraph
from tests.support.state import StateWorkspaceTestCase


EXAMPLES = Path(__file__).resolve().parents[1] / "examples/skills"
CHECKLIST = "## Checklist\n\n1. Review draft\n"


class AuthoringArtifactTests(StateWorkspaceTestCase):
    def setUp(self):
        self.skill = self.root / "SKILL.md"
        self.output = self.root / "authoring"
        self.backup = self.root / "authoring-before-repair"

    def export(self, source=CHECKLIST):
        self.skill.write_text(source, encoding="utf-8")
        return create_authoring_artifacts(self.skill, self.output)

    def refresh_digest(self, filename):
        path = self.output / "manifest.json"
        manifest = json.loads(path.read_bytes())
        payload = (self.output / filename).read_bytes()
        digest = {"bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}
        entry = next(item for item in manifest["files"] if item["path"] == filename)
        entry.update(digest)
        if filename == "workflow.json":
            manifest["workflow"].update(digest)
        path.write_text(json.dumps(manifest), encoding="utf-8")

    def replace_reviewed_workflow(self, workflow):
        files = {"workflow.json": workflow, "workflow.litegraph.json": workflow_to_litegraph(workflow)}
        for filename, doc in files.items():
            (self.output / filename).write_text(json.dumps(doc), encoding="utf-8")
            self.refresh_digest(filename)

    def assert_artifact_refusal(self, code, private=None):
        report = verify_authoring_artifacts(self.output)
        self.assertFalse(report["valid"])
        self.assertEqual(report["errors"], [{"code": code}])
        if private:
            self.assertNotIn(private, json.dumps(report))

    def test_verification_reports_the_digest_checked_against_the_manifest(self):
        skill = EXAMPLES / "approval-flow/SKILL.md"
        create_authoring_artifacts(skill, self.output)
        raw = (self.output / "workflow.json").read_bytes()
        expected = hashlib.sha256(raw).hexdigest()
        with patch("hashlib.sha256", wraps=hashlib.sha256) as digest:
            report = verify_authoring_artifacts(self.output)
        self.assertTrue(report["valid"])
        self.assertEqual(report["workflow"]["sha256"], expected)
        self.assertEqual(sum(call.args == (raw,) for call in digest.call_args_list), 1)

    def test_bundle_still_checks_portability_after_verifying_the_authoring_directory(self):
        skill = EXAMPLES / "approval-flow/SKILL.md"
        bundle = self.root / "workflow.s2w"
        create_authoring_artifacts(skill, self.output)
        path = self.output / "workflow.json"
        workflow = json.loads(path.read_bytes())
        workflow["nodes"][1]["metadata"]["source"]["file"] = "/private/example/SKILL.md"
        self.replace_reviewed_workflow(workflow)

        self.assertTrue(verify_authoring_artifacts(self.output)["valid"])
        with self.assertRaisesRegex(ValueError, "absolute local source path"):
            create_authoring_bundle(self.output, bundle)
        self.assertFalse(bundle.exists())

    def test_interrupt_before_publication_removes_only_the_temporary_candidate(self):
        self.skill.write_text("# Example\n\n## Steps\n1. Review the report.\n")
        with patch("skill2workflow.authoring_artifacts._write_private_file", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                create_authoring_artifacts(self.skill, self.output)
        self.assertEqual(list(self.root.iterdir()), [self.skill])
        create_authoring_artifacts(self.skill, self.output)
        with patch("skill2workflow.authoring_artifacts._write_private_file", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                repair_authoring_artifacts(self.skill, self.output, self.root / "backup")
        self.assertEqual(set(self.root.iterdir()), {self.output, self.skill})
        self.assertTrue(verify_authoring_artifacts(self.output)["valid"])

    def test_repair_interrupt_at_either_rename_preserves_the_last_committed_directory(self):
        for stage in ("backup", "replacement"):
            for completed in (False, True):
                with self.subTest(stage=stage, completed=completed), TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    skill, output, backup = root / "SKILL.md", root / "authoring", root / "backup"
                    skill.write_text("## Checklist\n\n1. Review the first draft\n")
                    create_authoring_artifacts(skill, output)
                    original = (output / "workflow.json").read_bytes()
                    skill.write_text("## Checklist\n\n1. Review the updated draft\n")

                    def interrupt(source, target, label, *, stage=stage, completed=completed, output=output):
                        fault = (source == output if stage == "backup" else source.name == "replacement" and target == output)
                        if not fault or completed:
                            publish_directory(source, target, label)
                        if fault:
                            raise KeyboardInterrupt

                    with patch("skill2workflow.authoring_artifacts.publish_directory", interrupt):
                        with self.assertRaises(KeyboardInterrupt):
                            repair_authoring_artifacts(skill, output, backup)
                    self.assertTrue(verify_authoring_artifacts(output)["valid"])
                    if stage == "replacement" and completed:
                        self.assertEqual((backup / "workflow.json").read_bytes(), original)
                        self.assertNotEqual((output / "workflow.json").read_bytes(), original)
                    else:
                        self.assertEqual((output / "workflow.json").read_bytes(), original)
                        self.assertFalse(backup.exists())
                        self.assertTrue(repair_authoring_artifacts(skill, output, backup)["valid"])

    def test_creates_private_reviewable_artifacts_without_copying_skill_source(self):
        private_text = "private Skill instruction"
        self.skill.write_text(
            "---\nname: authoring-pack\n---\n\n## Checklist\n\n"
            f"1. {private_text}\n",
            encoding="utf-8",
        )

        result = create_authoring_artifacts(self.skill, self.output)
        workflow = json.loads((self.output / "workflow.json").read_text(encoding="utf-8"))
        graph = json.loads(
            (self.output / "workflow.litegraph.json").read_text(encoding="utf-8")
        )
        review = json.loads(
            (self.output / "compile-review.json").read_text(encoding="utf-8")
        )
        manifest = json.loads((self.output / "manifest.json").read_text(encoding="utf-8"))

        self.assertEqual(self.output.stat().st_mode & 0o777, 0o700)
        for filename in result["files"]:
            self.assertEqual(
                (self.output / filename).stat().st_mode & 0o777,
                0o600,
            )
        self.assertFalse((self.output / "SKILL.md").exists())
        source_files = {
            node.get("metadata", {}).get("source", {}).get("file")
            for node in workflow["nodes"]
            if isinstance(node.get("metadata"), dict)
            and isinstance(node["metadata"].get("source"), dict)
        }

        self.assertEqual(result["schema_version"], "skill2workflow-authoring-artifacts-result-0.1.0")
        self.assertEqual(result["status"], "created")
        self.assertTrue(result["valid"])
        self.assertEqual(workflow["workflow"]["id"], "workflow_authoring_pack")
        self.assertEqual(source_files, {"SKILL.md"})
        self.assertEqual(graph["extra"]["truth_source"], "workflow_dsl")
        self.assertEqual(review["schema_version"], "skill2workflow-skill-compile-review-0.1.0")
        self.assertEqual(manifest["schema_version"], "skill2workflow-authoring-artifacts-0.1.0")
        self.assertNotIn(private_text, json.dumps(review))
        self.assertNotIn(private_text, json.dumps(manifest))
        self.assertEqual({item["path"] for item in manifest["files"]}, {
            "workflow.json",
            "workflow.litegraph.json",
            "compile-review.json",
        })

    def test_refuses_to_replace_an_existing_output_directory(self):
        self.skill.write_text(CHECKLIST, encoding="utf-8")
        self.output.mkdir()
        sentinel = self.output / "keep.txt"
        sentinel.write_text("keep", encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "must not already exist"):
            create_authoring_artifacts(self.skill, self.output)

        self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep")

    def test_refuses_secret_like_compiled_workflow_before_creating_artifacts(self):
        self.skill.write_text(
            "## Checklist\n\n1. Send Authorization: Bearer abcdefghijklmnop\n",
            encoding="utf-8",
        )

        with self.assertRaisesRegex(ValueError, "secret-like"):
            create_authoring_artifacts(self.skill, self.output)

        self.assertFalse(self.output.exists())

    def test_verifies_export_without_reflecting_artifact_content(self):
        self.export("---\nname: verified-pack\n---\n\n## Checklist\n\n1. Review draft\n")

        report = verify_authoring_artifacts(self.output)

        self.assertEqual(
            report["schema_version"],
            "skill2workflow-authoring-artifacts-verification-0.1.0",
        )
        self.assertTrue(report["valid"])
        self.assertEqual(report["files"], 4)
        self.assertEqual(report["workflow"]["schema_version"], "0.1.0")
        self.assertEqual(report["errors"], [])
        self.assertNotIn("Review draft", json.dumps(report))
        self.assertNotIn("verified_pack", json.dumps(report))

    def test_verification_rejects_tampered_workflow_without_echoing_values(self):
        self.export()
        workflow_path = self.output / "workflow.json"
        workflow = json.loads(workflow_path.read_text(encoding="utf-8"))
        workflow["workflow"]["description"] = "private-tampered-authoring-value"
        workflow_path.write_text(json.dumps(workflow), encoding="utf-8")

        self.assert_artifact_refusal("artifact_file_digest_mismatch", "private-tampered-authoring-value")

    def test_verification_rejects_a_graph_that_is_not_derived_from_the_workflow(self):
        self.export()
        graph_path = self.output / "workflow.litegraph.json"
        graph = json.loads(graph_path.read_text(encoding="utf-8"))
        graph["extra"]["truth_source"] = "private-tampered-graph-value"
        graph_path.write_text(json.dumps(graph), encoding="utf-8")
        self.refresh_digest("workflow.litegraph.json")

        self.assert_artifact_refusal("artifact_graph_mismatch", "private-tampered-graph-value")

    def test_graph_node_ids_must_retain_their_json_type(self):
        skill = EXAMPLES / "approval-flow/SKILL.md"
        create_authoring_artifacts(skill, self.output)
        path = self.output / "workflow.litegraph.json"
        graph = json.loads(path.read_bytes())
        self.assertEqual(graph["nodes"][0]["id"], 1)
        graph["nodes"][0]["id"] = True
        path.write_text(json.dumps(graph), encoding="utf-8")
        self.refresh_digest(path.name)
        self.assertEqual(verify_authoring_artifacts(self.output)["errors"], [{"code": "artifact_graph_mismatch"}])

    def test_verification_requires_owner_only_artifacts(self):
        self.export()
        (self.output / "workflow.json").chmod(0o644)

        self.assert_artifact_refusal("artifact_permissions_invalid")

    def test_verification_uses_the_same_descriptor_reader_for_member_admission(self):
        import os

        self.export()
        with patch("skill2workflow.security.safe_io.os.stat", wraps=os.stat) as stat_file:
            self.assertTrue(verify_authoring_artifacts(self.output)["valid"])
        lookups = [Path(call.args[0]).name for call in stat_file.call_args_list if call.kwargs.get("dir_fd") is not None]
        members = ["workflow.json", "workflow.litegraph.json", "compile-review.json", "manifest.json"]
        self.assertEqual(lookups, [name for name in members for _ in range(2)])

    def test_verification_rejects_secret_like_workflow_even_with_refreshed_digests(self):
        self.export()
        workflow_path = self.output / "workflow.json"
        workflow = json.loads(workflow_path.read_text(encoding="utf-8"))
        workflow["nodes"][1]["description"] = "Bearer abcdefghijklmnop"
        self.replace_reviewed_workflow(workflow)

        self.assert_artifact_refusal("artifact_secret_like_value", "abcdefghijklmnop")

    def test_verified_load_returns_only_the_same_workflow_after_all_checks(self):
        self.export("---\nname: verified-load\n---\n\n## Checklist\n\n1. Review draft\n")

        workflow = load_verified_authoring_workflow(self.output)

        self.assertEqual(workflow["workflow"]["id"], "workflow_verified_load")

    def test_verified_load_refuses_tampered_artifacts_with_a_fixed_error(self):
        self.export()
        (self.output / "workflow.json").write_text("{}", encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "verification failed"):
            load_verified_authoring_workflow(self.output)

    def test_repair_replaces_tampered_artifacts_only_after_creating_a_sibling_backup(self):
        self.export()
        (self.output / "workflow.json").write_text("{}", encoding="utf-8")

        result = repair_authoring_artifacts(self.skill, self.output, self.backup)
        repaired = verify_authoring_artifacts(self.output)
        preserved = verify_authoring_artifacts(self.backup)
        backup_mode = self.backup.stat().st_mode & 0o777
        output_mode = self.output.stat().st_mode & 0o777

        self.assertEqual(
            result["schema_version"],
            "skill2workflow-authoring-artifacts-repair-result-0.1.0",
        )
        self.assertEqual(result["status"], "repaired")
        self.assertTrue(result["valid"])
        self.assertFalse(result["previous_valid"])
        self.assertEqual(result["previous_errors"], ["artifact_file_digest_mismatch"])
        self.assertTrue(repaired["valid"])
        self.assertFalse(preserved["valid"])
        self.assertEqual(backup_mode, 0o700)
        self.assertEqual(output_mode, 0o700)

    def test_repair_leaves_existing_artifacts_unchanged_when_source_is_refused(self):
        self.export()
        original = (self.output / "workflow.json").read_bytes()
        self.skill.write_text(
            "## Checklist\n\n1. Send Authorization: Bearer abcdefghijklmnop\n",
            encoding="utf-8",
        )

        with self.assertRaisesRegex(ValueError, "secret-like"):
            repair_authoring_artifacts(self.skill, self.output, self.backup)

        self.assertEqual((self.output / "workflow.json").read_bytes(), original)
        self.assertFalse(self.backup.exists())

    def test_repair_requires_a_new_sibling_backup_directory(self):
        foreign_backup = self.root / "other" / "backup"
        self.export()

        with self.assertRaisesRegex(ValueError, "sibling"):
            repair_authoring_artifacts(self.skill, self.output, foreign_backup)

        self.assertFalse(foreign_backup.exists())

    def test_repair_preflight_rebuilds_without_changing_destination_or_backup(self):
        self.export()
        before = {
            name: (self.output / name).read_bytes()
            for name in ("workflow.json", "workflow.litegraph.json", "compile-review.json", "manifest.json")
        }

        result = preflight_authoring_repair(self.skill, self.output, self.backup)

        after = {
            name: (self.output / name).read_bytes()
            for name in before
        }
        backup_exists = self.backup.exists()

        self.assertEqual(
            result["schema_version"],
            "skill2workflow-authoring-artifacts-repair-preflight-0.1.0",
        )
        self.assertEqual(result["status"], "ready")
        self.assertTrue(result["valid"])
        self.assertTrue(result["previous_valid"])
        self.assertEqual(result["previous_errors"], [])
        self.assertEqual(after, before)
        self.assertFalse(backup_exists)

    def test_verified_review_counts_enforced_http_assertion_in_source_skill(self):
        skill = EXAMPLES / "http-action-flow/SKILL.md"
        directory = self.root / "review"
        create_authoring_artifacts(skill, directory)
        review = json.loads((directory / "compile-review.json").read_bytes())
        self.assertEqual(review["verification_node_count"], 1)
        self.assertTrue(verify_authoring_artifacts(directory)["valid"])
        self.assertTrue(load_verified_authoring_workflow(directory)["nodes"])
