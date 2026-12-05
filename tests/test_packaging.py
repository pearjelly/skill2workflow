import ast
import hashlib
from pathlib import Path
from tests.documentation_fixtures import assert_guide_reachable
from unittest import TestCase


class PackagingMetadataTests(TestCase):
    def test_demo_and_qualification_tools_are_checkout_only(self):
        root = Path(__file__).resolve().parents[1]
        runtime = root / "src" / "skill2workflow"
        tools = root / "scripts" / "skill2workflow_testing"
        for name in ("demo", "pilot", "pilot_scenarios", "controlled_lark_pilot",
                     "quickstart_smoke", "service_bootstrap_smoke", "lark_task_live_validation"):
            with self.subTest(module=name):
                self.assertFalse((runtime / (name + ".py")).exists())
                self.assertTrue((tools / (name + ".py")).is_file())
        self.assertFalse(any(
            path.stem == "demo" or any(part in path.stem for part in ("pilot", "smoke", "lark"))
            for path in runtime.rglob("*.py")
        ))

    def test_license_is_the_exact_official_apache_2_0_text(self):
        license_path = Path(__file__).resolve().parents[1] / "LICENSE"
        content = license_path.read_bytes()

        self.assertEqual(
            hashlib.sha256(content).hexdigest(),
            "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30",
        )
        self.assertIn(
            b"APPENDIX: How to apply the Apache License to your work.", content
        )

    def test_pyproject_declares_expected_package_metadata(self):
        pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
        text = pyproject.read_text(encoding="utf-8")

        self.assertIn('name = "skill2workflow"', text)
        self.assertIn('version = "0.1.0"', text)
        self.assertIn('readme = "README.md"', text)
        self.assertIn('requires-python = ">=3.9"', text)
        self.assertIn('license = "Apache-2.0"', text)
        self.assertIn('license-files = ["LICENSE"]', text)
        self.assertNotIn('"License :: OSI Approved :: Apache Software License"', text)
        self.assertIn('requires = ["setuptools>=77.0.1"]', text)
        self.assertIn('skill2workflow = "skill2workflow.cli:main"', text)
        self.assertIn('"Development Status :: 4 - Beta"', text)
        self.assertIn('"web/vendor/litegraph-0.7.18/litegraph.min.js"', text)
        self.assertIn('"web/vendor/litegraph-0.7.18/litegraph.css"', text)
        self.assertIn('"web/control.js"', text)
        self.assertIn('"web/input-review.js"', text)
        from scripts.release_manifest import PACKAGED_UI_DATA_FILES
        self.assertIn('data/share/skill2workflow/web/input-review.js', PACKAGED_UI_DATA_FILES)
        for version in ("3.9", "3.10", "3.11", "3.12", "3.13", "3.14"):
            self.assertIn(
                f'"Programming Language :: Python :: {version}"', text
            )
        self.assertIn('[project.urls]', text)
        self.assertIn(
            'Homepage = "https://github.com/pearjelly/skill2workflow"', text
        )
        self.assertIn(
            'Documentation = "https://github.com/pearjelly/skill2workflow/tree/main/docs"',
            text,
        )
        self.assertIn(
            'Repository = "https://github.com/pearjelly/skill2workflow"', text
        )
        self.assertIn(
            'Issues = "https://github.com/pearjelly/skill2workflow/issues"', text
        )
        self.assertIn(
            'Changelog = "https://github.com/pearjelly/skill2workflow/blob/main/CHANGELOG.md"',
            text,
        )
        self.assertIn(
            'Security = "https://github.com/pearjelly/skill2workflow/blob/main/SECURITY.md"',
            text,
        )

    def test_pyproject_keeps_runtime_dependencies_empty(self):
        pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
        text = pyproject.read_text(encoding="utf-8")

        self.assertNotIn("[project.dependencies]", text)
        self.assertNotIn("dependencies = [", text)

    def test_installation_docs_match_minimum_build_backend(self):
        root = Path(__file__).resolve().parents[1]

        assert_guide_reachable(self, 'CONTRIBUTING.md')
        for relative in ("CONTRIBUTING.md", "HARNESS.md"):
            text = (root / relative).read_text(encoding="utf-8")
            self.assertIn('"setuptools>=77.0.1"', text, relative)
            self.assertNotIn('"setuptools>=68"', text, relative)

    def test_public_contributor_docs_match_beta_maturity(self):
        root = Path(__file__).resolve().parents[1]

        for relative in ("CONTRIBUTING.md", "docs/stability.md"):
            text = (root / relative).read_text(encoding="utf-8")
            self.assertIn("Self-hosted Beta", text, relative)
            self.assertNotIn("pre-alpha", text, relative)

    def test_package_smoke_script_verifies_an_isolated_wheel(self):
        repo_root = Path(__file__).resolve().parents[1]
        script = repo_root / "scripts" / "package_smoke.py"
        text = script.read_text(encoding="utf-8")

        wheel_build = (repo_root / "scripts/_wheel_build.py").read_text(encoding="utf-8")
        self.assertIn("--no-build-isolation", wheel_build)
        self.assertIn('"wheel"', text)
        self.assertNotIn('"-e"', text)
        self.assertIn("setuptools>=77.0.1", wheel_build)
        self.assertIn("wheel_build.build_checkout_wheel", text)
        from scripts import _wheel_build
        self.assertIn("setuptools>=77.0.1", _wheel_build.install_command(Path("python"), None))
        self.assertIn("PYTHONNOUSERSITE", text)
        self.assertIn('"isolated_from_source": True', text)
        self.assertIn("REQUIRED_CONSOLE_COMMANDS", text)
        self.assertIn("skill2workflow", text)
        help_runner_calls = []
        for call in ast.walk(ast.parse(text)):
            if not isinstance(call, ast.Call):
                continue
            if isinstance(call.func, ast.Name) and call.func.id == '_run' and call.args:
                arguments = call.args[0]
            elif (isinstance(call.func, ast.Attribute) and call.func.attr == 'submit'
                  and len(call.args) >= 2 and isinstance(call.args[0], ast.Name)
                  and call.args[0].id == '_run'):
                arguments = call.args[1]
            else:
                continue
            if (isinstance(arguments, ast.List) and len(arguments.elts) == 3
                    and isinstance(arguments.elts[1], ast.Name) and arguments.elts[1].id == 'command'
                    and isinstance(arguments.elts[2], ast.Constant) and arguments.elts[2].value == '--help'):
                help_runner_calls.append(call)
        self.assertTrue(help_runner_calls, 'required help checks must invoke the real command runner')
        self.assertIn('"--version"', text)
        self.assertIn('version_matches_metadata', text)
        self.assertIn('"run"', text)
        self.assertIn('"resume"', text)
        self.assertIn("validate", text)
        self.assertIn("systemd-unit", text)
        self.assertIn("service-go-live-check", text)
        self.assertIn("--verify-lark-tenant-credential", text)
        self.assertIn('"go_live_preflight_option_status": True', text)
        self.assertIn("service-lark-tenant-credential-check", text)
        self.assertIn('"live_snapshot_status": live_snapshot_status', text)
        self.assertIn('"systemd_unit_status": systemd_unit_status', text)
        self.assertIn('"release_manifest_status": True', text)
        self.assertIn("release_manifest", text)
        self.assertIn('"release_sbom_status": True', text)
        self.assertIn("release_sbom", text)
        self.assertIn('"compile_review_status": True', text)
        self.assertIn('"--review"', text)
        self.assertIn("compiled_skill_workflow", text)
        self.assertIn('"authoring_artifact_status": True', text)
        self.assertIn('"authoring_bundle_status": True', text)
        self.assertIn('"authoring_publish_status": True', text)
        self.assertIn("authoring-export", text)
        self.assertIn("authoring-verify", text)
        self.assertIn("authoring-bundle", text)
        self.assertIn("authoring-publish", text)
        self.assertIn("authoring-service-release-preflight", text)
        self.assertIn("authoring-service-release-target-review", text)
        self.assertIn("authoring-service-publish", text)
        self.assertIn("control.js", text)
        self.assertIn("workflow-validations", text)
        self.assertIn("skill2workflow-local-workflow-validation-0.1.0", text)
        self.assertIn('b"Validate DSL"', text)
        self.assertIn("validateWorkflowReleaseTargetReview", text)
        self.assertIn('b"response.status === 409"', text)
        self.assertIn('b"candidate.targetReview = null"', text)
        # Promotion and deprecation share one handler; exercise actual conflict
        # behavior in test_control_governance_ownership.cjs, not obsolete writes.
        self.assertIn('b\'"liveWorkflowPromotionConflict" : "liveWorkflowDeprecationConflict"\'', text)
        self.assertIn('b"state[conflictKey] = conflict"', text)
        self.assertIn('b"state.liveWorkflowGovernanceNeedsReview = true"', text)
        self.assertIn('b"state.liveScheduleDispatchReviewConflict = true"', text)
        self.assertIn('b"state.liveRunActionConflict = true"', text)

    def test_release_docs_define_isolated_wheel_qualification(self):
        root = Path(__file__).resolve().parents[1]
        release_process = (root / "docs" / "release-process.md").read_text(
            encoding="utf-8"
        )
        harness = (root / "HARNESS.md").read_text(encoding="utf-8")

        self.assertIn("isolated wheel", release_process)
        self.assertIn("scripts/package_smoke.py", release_process)
        self.assertIn("systemd-unit", release_process)
        self.assertIn("release-artifact-manifest", release_process)
        self.assertIn("release-artifact-sbom", release_process)
        self.assertIn("reproducible_build.py", release_process)
        self.assertIn("reproducible-builds.md", release_process)
        self.assertIn("service_soak_smoke.py", release_process)
        self.assertIn("service-soak.md", release_process)
        self.assertIn("production_baseline_smoke.py", release_process)
        self.assertIn("--production-baseline", release_process)
        self.assertIn("wheel", harness)
        self.assertNotIn("verifies editable install", harness)

    def test_release_artifact_qualification_is_a_scoped_completed_loop(self):
        root = Path(__file__).resolve().parents[1]
        guide = (root / "docs" / "release-artifact-qualification.md").read_text(
            encoding="utf-8"
        )
        roadmap = (root / "docs/loops/history.md").read_text(encoding="utf-8")
        readme = (root / "README.md").read_text(encoding="utf-8")

        self.assertIn("# Release Artifact Qualification", guide)
        self.assertIn("wheel", guide)
        self.assertIn("PYTHONPATH", guide)
        self.assertIn("editable install", guide)
        self.assertIn("does not upload", guide)
        self.assertIn("Apache-2.0", guide)
        self.assertIn("private or state artifacts", guide)
        self.assertIn("project URLs", guide)
        self.assertIn("Changelog", guide)
        self.assertIn("Security", guide)
        self.assertIn("release-artifact-manifest.md", guide)
        self.assertIn("release-artifact-sbom.md", guide)
        self.assertIn("member SHA-256 hashes", guide)
        self.assertIn("Python 3.9 through 3.14", " ".join(guide.split()))
        self.assertIn("--version", guide)
        self.assertIn("wheel metadata", guide)
        self.assertIn("compile --output … --review", guide)
        self.assertIn("exact source-free schema", guide)
        self.assertIn("value-free validation result", guide)
        self.assertIn("- Completed delivery loops: 1-285", roadmap)
        self.assertIn(
            "- Active loop: None; Loop 285 is complete with reader-focused documentation entrypoints",
            roadmap,
        )
        self.assertIn("| Loop 50: Release Artifact Qualification | Complete |", roadmap)
        self.assertIn("Delivery Loops 1-285 are complete", readme)
        assert_guide_reachable(self, 'docs/release-artifact-qualification.md')
        assert_guide_reachable(self, 'docs/release-artifact-manifest.md')
        assert_guide_reachable(self, 'docs/reproducible-builds.md')
