import hashlib
import shutil
from tempfile import TemporaryDirectory
from unittest.mock import patch
from pathlib import Path
from skill2workflow import __version__
from tests.documentation_fixtures import assert_guide_reachable
from unittest import TestCase


class PackagingMetadataTests(TestCase):
    def test_workspace_fingerprints_reject_partial_or_stale_builds(self):
        from scripts.workspace_assets import BUNDLES, ROOT, verify

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "web/assets").mkdir(parents=True)
            shutil.copy(ROOT / "web/workspace.sha256", root / "web")
            for name in BUNDLES:
                shutil.copy(ROOT / "web/assets" / name, root / "web/assets")
            verify(root)
            for name in BUNDLES:
                with self.subTest(bundle=name):
                    target = root / "web/assets" / name
                    original = target.read_bytes()
                    target.unlink()
                    with self.assertRaisesRegex(ValueError, "python scripts/workspace_assets.py"):
                        verify(root)
                    target.write_bytes(bytes([original[0] ^ 1]) + original[1:])
                    with self.assertRaisesRegex(ValueError, "release fingerprint"):
                        verify(root)
                    target.write_bytes(original)

    def test_demo_and_qualification_tools_are_checkout_only(self):
        root = Path(__file__).resolve().parents[1]
        runtime = root / "src" / "skill2workflow"
        tools = root / "scripts" / "skill2workflow_testing"
        for name in ("demo", "pilot", "pilot_scenarios",
                     "quickstart_smoke", "service_bootstrap_smoke"):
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
        self.assertIn(f'version = "{__version__}"', text)
        self.assertIn('readme = "README.md"', text)
        self.assertIn('requires-python = ">=3.10"', text)
        self.assertIn('license = "Apache-2.0"', text)
        self.assertIn('license-files = ["LICENSE"]', text)
        self.assertNotIn('"License :: OSI Approved :: Apache Software License"', text)
        self.assertIn('requires = ["setuptools>=77.0.1"]', text)
        self.assertIn('skill2workflow = "skill2workflow.cli:main"', text)
        self.assertIn('"Development Status :: 4 - Beta"', text)
        self.assertIn('"web/assets/workspace.js"', text)
        self.assertIn('"web/editor-json.js"', text)
        from scripts.release_manifest import PACKAGED_UI_DATA_FILES
        self.assertIn('data/share/skill2workflow/web/editor-json.js', PACKAGED_UI_DATA_FILES)
        for version in ("3.10", "3.11", "3.12", "3.13", "3.14"):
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

    def test_pyproject_builds_runtime_metadata_from_pinned_requirements(self):
        pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
        text = pyproject.read_text(encoding="utf-8")

        self.assertIn('dependencies = {file = ["requirements-runtime.in"]}', text)
        self.assertIn('dynamic = ["dependencies"]', text)
        self.assertIn('[project.optional-dependencies]', text)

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

    def test_packaged_workspace_requires_the_qualified_served_bundle(self):
        from scripts import package_smoke
        from tests.support.http import workspace_gateway

        root = Path(__file__).resolve().parents[1]
        with TemporaryDirectory() as directory:
            isolated = Path(directory)
            shutil.copy(root / 'examples/workflows/approval-flow.workflow.json', isolated)
            with workspace_gateway(once=False) as port:
                from contextlib import nullcontext

                with patch.object(package_smoke, 'running_workspace', return_value=nullcontext(port)):
                    self.assertTrue(package_smoke._qualify_installed_ui(Path('installed-cli'), isolated))
                    fetch = package_smoke.workspace_response

                    def replace_served_asset(port, method, path, *args):
                        status, headers, body = fetch(port, method, path, *args)
                        if path == '/web/assets/workspace.js':
                            body += b'/* altered after install */'
                        return status, headers, body

                    with patch.object(package_smoke, 'workspace_response', side_effect=replace_served_asset):
                        with self.assertRaisesRegex(RuntimeError, 'bundle differs'):
                            package_smoke._qualify_installed_ui(Path('installed-cli'), isolated)

    def test_release_evidence_guides_are_reachable(self):
        for path in ("docs/release-artifact-qualification.md", "docs/release-artifact-manifest.md",
                     "docs/release-artifact-sbom.md", "docs/reproducible-builds.md", "docs/release-process.md"):
            with self.subTest(guide=path):
                assert_guide_reachable(self, path)
