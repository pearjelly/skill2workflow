import json
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from scripts import package_smoke as package, release_manifest
from scripts.skill2workflow_testing import quickstart_smoke as quickstart


class QualificationScopeTests(TestCase):
    def test_partial_scope_requires_shared_release_and_real_qualification(self):
        for options in ({"checks": "unknown"}, {"checks": "operator"}, {"checks": "runtime", "prepare_wheel": "a.whl"},
                        {"checks": "operator", "from_release": "release", "install_only": True}):
            with self.subTest(options=options), self.assertRaisesRegex(ValueError, "qualification scope"):
                package.run_package_smoke(Path.cwd(), **options)

    def test_operator_and_default_quickstart_verify_wheel_and_scope_before_starting(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            release, work = root / "release", root / "package"
            release.mkdir()
            work.mkdir()
            digest = "b" * 64
            for scope in ("operator", "all"):
                with self.subTest(scope=scope):
                    manifest_path = (release if scope == "operator" else work) / "release-artifact-manifest.json"
                    manifest_path.write_text(json.dumps({"artifact": {"sha256": digest}}))
                    receipt = release_manifest.qualification_receipt(scope, digest)
                    report = {"ok": True, "release_artifact_sha256": digest}
                    if scope == "operator":
                        report["qualification_scope"] = scope
                        (work / "qualification.json").write_text(json.dumps(receipt))
                        with self.assertRaisesRegex(ValueError, "qualification"):
                            quickstart._check_package_qualification(
                                {key: value for key, value in report.items() if key != "qualification_scope"},
                                work, release, scope)
                    source = release if scope == "operator" else work
                    quickstart._check_package_qualification(report, work, source, scope)
                    for change in ({"ok": False}, {"qualification_scope": "runtime"}, {"release_artifact_sha256": "a" * 64},
                                   {"qualification_scope": None}, {"release_artifact_sha256": None}):
                        with self.subTest(change=change), self.assertRaisesRegex(ValueError, "qualification"):
                            quickstart._check_package_qualification({**report, **change}, work, source, scope)
                    if scope == "operator":
                        for change in ({"scope": "runtime"}, {"status": "failed"}, {"extra": 1}):
                            (work / "qualification.json").write_text(json.dumps({**receipt, **change}))
                            with self.assertRaisesRegex(ValueError, "qualification"):
                                quickstart._check_package_qualification(report, work, source, scope)
                        (work / "qualification.json").unlink()
                        with self.assertRaises((ValueError, OSError)):
                            quickstart._check_package_qualification(report, work, source, scope)

    def test_quickstart_scope_does_not_silently_fall_back_for_an_invalid_selection(self):
        for scope, release in (("operator", None), ("all", None), ("runtime", "release"), ("", "release")):
            with self.subTest(scope=scope), patch.dict("os.environ", {"SKILL2WORKFLOW_QUICKSTART_CHECKS": scope}, clear=True):
                with self.assertRaisesRegex(ValueError, "qualification scope"):
                    quickstart._quickstart_checks(release)

    def test_operator_and_runtime_select_every_default_check_once(self):
        args = (Path("/repository"), Path("/installed/python"), Path("/installed/console"), Path("/isolated"))
        groups = []
        def gather(*batches):
            groups.append([(check, tuple(arg for arg in values if not isinstance(arg, dict)))
                           for _, jobs in batches for check, values in jobs])
            return True

        with patch.object(package, "_qualify_isolated_checks", side_effect=gather):
            package._qualify_installed_runtime_and_authoring(*args)
            package._qualify_installed_runtime_and_authoring(*args, include_runtime=False)
        runtime = list(package._installed_runtime_checks(*args))
        full, operator = groups
        self.assertEqual(runtime + operator, full)
        self.assertFalse(set(runtime).intersection(operator))
        self.assertEqual(len(runtime), 6)

    def test_failed_retry_cannot_leave_a_successful_partial_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work, release = root / "work", root / "release"
            report = {"ok": True, "release_artifact_sha256": "c" * 64}
            with patch.object(package, "_run_package_in_workspace", return_value=report):
                package.run_package_smoke(Path.cwd(), work, from_release=release, checks="runtime")
            self.assertEqual(json.loads((work / "qualification.json").read_text())["scope"], "runtime")
            with patch.object(package, "_run_package_in_workspace", side_effect=RuntimeError("fixture refusal")):
                with self.assertRaisesRegex(RuntimeError, "fixture refusal"):
                    package.run_package_smoke(Path.cwd(), work, from_release=release, checks="operator", reset=False)
            self.assertFalse((work / "qualification.json").exists())
