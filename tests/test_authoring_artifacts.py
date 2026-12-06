import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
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


class AuthoringArtifactTests(TestCase):
    def test_verification_reports_the_digest_checked_against_the_manifest(self):
        skill = Path(__file__).resolve().parents[1] / "examples/skills/approval-flow/SKILL.md"
        with TemporaryDirectory() as temporary:
            directory = Path(temporary) / "authoring"
            create_authoring_artifacts(skill, directory)
            raw = (directory / "workflow.json").read_bytes()
            expected = hashlib.sha256(raw).hexdigest()
            with patch("hashlib.sha256", wraps=hashlib.sha256) as digest:
                report = verify_authoring_artifacts(directory)
        self.assertTrue(report["valid"])
        self.assertEqual(report["workflow"]["sha256"], expected)
        self.assertEqual(sum(call.args == (raw,) for call in digest.call_args_list), 1)

    def test_bundle_still_checks_portability_after_verifying_the_authoring_directory(self):
        skill = Path(__file__).resolve().parents[1] / "examples/skills/approval-flow/SKILL.md"
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            directory, bundle = root / "authoring", root / "workflow.s2w"
            create_authoring_artifacts(skill, directory)
            path = directory / "workflow.json"
            workflow = json.loads(path.read_bytes())
            workflow["nodes"][1]["metadata"]["source"]["file"] = "/private/example/SKILL.md"
            path.write_text(json.dumps(workflow), encoding="utf-8")
            graph = directory / "workflow.litegraph.json"
            graph.write_text(json.dumps(workflow_to_litegraph(workflow)), encoding="utf-8")
            self._refresh_manifest_file_digest(directory, path.name)
            self._refresh_manifest_file_digest(directory, graph.name)
            self._refresh_manifest_workflow(directory, path.read_bytes())

            self.assertTrue(verify_authoring_artifacts(directory)["valid"])
            with self.assertRaisesRegex(ValueError, "absolute local source path"):
                create_authoring_bundle(directory, bundle)
            self.assertFalse(bundle.exists())

    def test_interrupt_before_publication_removes_only_the_temporary_candidate(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            skill = root / "SKILL.md"
            skill.write_text("# Example\n\n## Steps\n1. Review the report.\n")
            output = root / "authoring"
            with patch("skill2workflow.authoring_artifacts._write_private_file", side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    create_authoring_artifacts(skill, output)
            self.assertEqual(list(root.iterdir()), [skill])
            create_authoring_artifacts(skill, output)
            with patch("skill2workflow.authoring_artifacts._write_private_file", side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    repair_authoring_artifacts(skill, output, root / "backup")
            self.assertEqual(set(root.iterdir()), {output, skill})
            self.assertTrue(verify_authoring_artifacts(output)["valid"])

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
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            skill = root / "SKILL.md"
            output_dir = root / "authoring"
            private_text = "private Skill instruction"
            skill.write_text(
                "---\nname: authoring-pack\n---\n\n## Checklist\n\n"
                f"1. {private_text}\n",
                encoding="utf-8",
            )

            result = create_authoring_artifacts(skill, output_dir)
            workflow = json.loads((output_dir / "workflow.json").read_text(encoding="utf-8"))
            graph = json.loads(
                (output_dir / "workflow.litegraph.json").read_text(encoding="utf-8")
            )
            review = json.loads(
                (output_dir / "compile-review.json").read_text(encoding="utf-8")
            )
            manifest = json.loads((output_dir / "manifest.json").read_text(encoding="utf-8"))

            self.assertEqual(output_dir.stat().st_mode & 0o777, 0o700)
            for filename in result["files"]:
                self.assertEqual(
                    (output_dir / filename).stat().st_mode & 0o777,
                    0o600,
                )
            self.assertFalse((output_dir / "SKILL.md").exists())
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
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            skill = root / "SKILL.md"
            output_dir = root / "authoring"
            skill.write_text("## Checklist\n\n1. Review draft\n", encoding="utf-8")
            output_dir.mkdir()
            sentinel = output_dir / "keep.txt"
            sentinel.write_text("keep", encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "must not already exist"):
                create_authoring_artifacts(skill, output_dir)

            self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep")

    def test_refuses_secret_like_compiled_workflow_before_creating_artifacts(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            skill = root / "SKILL.md"
            output_dir = root / "authoring"
            skill.write_text(
                "## Checklist\n\n1. Send Authorization: Bearer abcdefghijklmnop\n",
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ValueError, "secret-like"):
                create_authoring_artifacts(skill, output_dir)

            self.assertFalse(output_dir.exists())

    def test_verifies_export_without_reflecting_artifact_content(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            skill = root / "SKILL.md"
            output_dir = root / "authoring"
            skill.write_text(
                "---\nname: verified-pack\n---\n\n## Checklist\n\n1. Review draft\n",
                encoding="utf-8",
            )
            create_authoring_artifacts(skill, output_dir)

            report = verify_authoring_artifacts(output_dir)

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
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            skill = root / "SKILL.md"
            output_dir = root / "authoring"
            skill.write_text("## Checklist\n\n1. Review draft\n", encoding="utf-8")
            create_authoring_artifacts(skill, output_dir)
            workflow_path = output_dir / "workflow.json"
            workflow = json.loads(workflow_path.read_text(encoding="utf-8"))
            workflow["workflow"]["description"] = "private-tampered-authoring-value"
            workflow_path.write_text(json.dumps(workflow), encoding="utf-8")

            report = verify_authoring_artifacts(output_dir)

        self.assertFalse(report["valid"])
        self.assertEqual(report["errors"], [{"code": "artifact_file_digest_mismatch"}])
        self.assertNotIn("private-tampered-authoring-value", json.dumps(report))

    def test_verification_rejects_a_graph_that_is_not_derived_from_the_workflow(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            skill = root / "SKILL.md"
            output_dir = root / "authoring"
            skill.write_text("## Checklist\n\n1. Review draft\n", encoding="utf-8")
            create_authoring_artifacts(skill, output_dir)
            graph_path = output_dir / "workflow.litegraph.json"
            graph = json.loads(graph_path.read_text(encoding="utf-8"))
            graph["extra"]["truth_source"] = "private-tampered-graph-value"
            graph_path.write_text(json.dumps(graph), encoding="utf-8")
            self._refresh_manifest_file_digest(output_dir, "workflow.litegraph.json")

            report = verify_authoring_artifacts(output_dir)

        self.assertFalse(report["valid"])
        self.assertEqual(report["errors"], [{"code": "artifact_graph_mismatch"}])
        self.assertNotIn("private-tampered-graph-value", json.dumps(report))

    def test_graph_node_ids_must_retain_their_json_type(self):
        skill = Path(__file__).resolve().parents[1] / "examples/skills/approval-flow/SKILL.md"
        with TemporaryDirectory() as temporary:
            directory = Path(temporary) / "authoring"
            create_authoring_artifacts(skill, directory)
            path = directory / "workflow.litegraph.json"
            graph = json.loads(path.read_bytes())
            self.assertEqual(graph["nodes"][0]["id"], 1)
            graph["nodes"][0]["id"] = True
            path.write_text(json.dumps(graph), encoding="utf-8")
            self._refresh_manifest_file_digest(directory, path.name)
            self.assertEqual(verify_authoring_artifacts(directory)["errors"], [{"code": "artifact_graph_mismatch"}])

    def test_verification_requires_owner_only_artifacts(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            skill = root / "SKILL.md"
            output_dir = root / "authoring"
            skill.write_text("## Checklist\n\n1. Review draft\n", encoding="utf-8")
            create_authoring_artifacts(skill, output_dir)
            (output_dir / "workflow.json").chmod(0o644)

            report = verify_authoring_artifacts(output_dir)

        self.assertFalse(report["valid"])
        self.assertEqual(report["errors"], [{"code": "artifact_permissions_invalid"}])

    def test_verification_rejects_secret_like_workflow_even_with_refreshed_digests(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            skill = root / "SKILL.md"
            output_dir = root / "authoring"
            skill.write_text("## Checklist\n\n1. Review draft\n", encoding="utf-8")
            create_authoring_artifacts(skill, output_dir)
            workflow_path = output_dir / "workflow.json"
            workflow = json.loads(workflow_path.read_text(encoding="utf-8"))
            workflow["nodes"][1]["description"] = "Bearer abcdefghijklmnop"
            workflow_path.write_text(json.dumps(workflow), encoding="utf-8")
            (output_dir / "workflow.litegraph.json").write_text(
                json.dumps(workflow_to_litegraph(workflow)),
                encoding="utf-8",
            )
            self._refresh_manifest_file_digest(output_dir, "workflow.json")
            self._refresh_manifest_file_digest(output_dir, "workflow.litegraph.json")
            self._refresh_manifest_workflow(output_dir, workflow_path.read_bytes())

            report = verify_authoring_artifacts(output_dir)

        self.assertFalse(report["valid"])
        self.assertEqual(report["errors"], [{"code": "artifact_secret_like_value"}])
        self.assertNotIn("abcdefghijklmnop", json.dumps(report))

    def test_verified_load_returns_only_the_same_workflow_after_all_checks(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            skill = root / "SKILL.md"
            output_dir = root / "authoring"
            skill.write_text(
                "---\nname: verified-load\n---\n\n## Checklist\n\n1. Review draft\n",
                encoding="utf-8",
            )
            create_authoring_artifacts(skill, output_dir)

            workflow = load_verified_authoring_workflow(output_dir)

        self.assertEqual(workflow["workflow"]["id"], "workflow_verified_load")

    def test_verified_load_refuses_tampered_artifacts_with_a_fixed_error(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            skill = root / "SKILL.md"
            output_dir = root / "authoring"
            skill.write_text("## Checklist\n\n1. Review draft\n", encoding="utf-8")
            create_authoring_artifacts(skill, output_dir)
            (output_dir / "workflow.json").write_text("{}", encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "verification failed"):
                load_verified_authoring_workflow(output_dir)

    def test_repair_replaces_tampered_artifacts_only_after_creating_a_sibling_backup(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            skill = root / "SKILL.md"
            output_dir = root / "authoring"
            backup_dir = root / "authoring-before-repair"
            skill.write_text("## Checklist\n\n1. Review draft\n", encoding="utf-8")
            create_authoring_artifacts(skill, output_dir)
            (output_dir / "workflow.json").write_text("{}", encoding="utf-8")

            result = repair_authoring_artifacts(skill, output_dir, backup_dir)
            repaired = verify_authoring_artifacts(output_dir)
            preserved = verify_authoring_artifacts(backup_dir)
            backup_mode = backup_dir.stat().st_mode & 0o777
            output_mode = output_dir.stat().st_mode & 0o777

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
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            skill = root / "SKILL.md"
            output_dir = root / "authoring"
            backup_dir = root / "authoring-before-repair"
            skill.write_text("## Checklist\n\n1. Review draft\n", encoding="utf-8")
            create_authoring_artifacts(skill, output_dir)
            original = (output_dir / "workflow.json").read_bytes()
            skill.write_text(
                "## Checklist\n\n1. Send Authorization: Bearer abcdefghijklmnop\n",
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ValueError, "secret-like"):
                repair_authoring_artifacts(skill, output_dir, backup_dir)

            self.assertEqual((output_dir / "workflow.json").read_bytes(), original)
            self.assertFalse(backup_dir.exists())

    def test_repair_requires_a_new_sibling_backup_directory(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            skill = root / "SKILL.md"
            output_dir = root / "authoring"
            foreign_backup = root / "other" / "backup"
            skill.write_text("## Checklist\n\n1. Review draft\n", encoding="utf-8")
            create_authoring_artifacts(skill, output_dir)

            with self.assertRaisesRegex(ValueError, "sibling"):
                repair_authoring_artifacts(skill, output_dir, foreign_backup)

        self.assertFalse(foreign_backup.exists())

    def test_repair_preflight_rebuilds_without_changing_destination_or_backup(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            skill = root / "SKILL.md"
            output_dir = root / "authoring"
            backup_dir = root / "authoring-before-repair"
            skill.write_text("## Checklist\n\n1. Review draft\n", encoding="utf-8")
            create_authoring_artifacts(skill, output_dir)
            before = {
                name: (output_dir / name).read_bytes()
                for name in ("workflow.json", "workflow.litegraph.json", "compile-review.json", "manifest.json")
            }

            result = preflight_authoring_repair(skill, output_dir, backup_dir)

            after = {
                name: (output_dir / name).read_bytes()
                for name in before
            }
            backup_exists = backup_dir.exists()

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

    @staticmethod
    def _refresh_manifest_file_digest(output_dir, filename):
        manifest_path = output_dir / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        payload = (output_dir / filename).read_bytes()
        for item in manifest["files"]:
            if item["path"] == filename:
                item["bytes"] = len(payload)
                item["sha256"] = hashlib.sha256(payload).hexdigest()
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    @staticmethod
    def _refresh_manifest_workflow(output_dir, payload):
        manifest_path = output_dir / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["workflow"]["bytes"] = len(payload)
        manifest["workflow"]["sha256"] = hashlib.sha256(payload).hexdigest()
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    def test_verified_review_counts_enforced_http_assertion_in_source_skill(self):
        skill = Path(__file__).resolve().parents[1] / "examples/skills/http-action-flow/SKILL.md"
        with TemporaryDirectory() as temporary:
            directory = Path(temporary) / "review"
            create_authoring_artifacts(skill, directory)
            review = json.loads((directory / "compile-review.json").read_bytes())
            self.assertEqual(review["verification_node_count"], 1)
            self.assertTrue(verify_authoring_artifacts(directory)["valid"])
            self.assertTrue(load_verified_authoring_workflow(directory)["nodes"])
