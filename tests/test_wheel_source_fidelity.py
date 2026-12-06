import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from scripts import _wheel_build, release_manifest


class WheelSourceFidelityTests(unittest.TestCase):
    def test_prior_output_is_not_a_successful_build_and_scratch_is_private_to_each_call(self):
        with tempfile.TemporaryDirectory(prefix="wheels # ") as tmp:
            root = Path(tmp)
            wheel = root / "skill2workflow-1-py3-none-any.whl"
            wheel.write_bytes(b"prior output")
            seen = []

            def run(command, *, cwd, **kwargs):
                dest = Path(command[command.index("--wheel-dir") + 1])
                self.assertNotEqual(dest, root)
                self.assertIn("--no-deps", command)
                self.assertIn("--no-build-isolation", command)
                self.assertIn("--no-cache-dir", command)
                base = Path(next(s.split("--build-base=", 1)[1] for s in command if "--build-base=" in s))
                self.assertFalse(base.exists())
                self.assertFalse((dest / wheel.name).exists())
                seen.append((base, dest))
                if len(seen) == 2:
                    (dest / wheel.name).write_bytes(b"current output")
                return "built"

            with self.assertRaisesRegex(RuntimeError, "exactly one"):
                _wheel_build.build_checkout_wheel(Path("python"), root, root, cwd=root, run_pip=run)
            self.assertEqual(wheel.read_bytes(), b"prior output")
            result, log = _wheel_build.build_checkout_wheel(Path("python"), root, root, cwd=root, run_pip=run)
            self.assertEqual((result.read_bytes(), log), (b"current output", "built"))
            self.assertNotEqual(seen[0], seen[1])
            self.assertTrue(all(not path.exists() for paths in seen for path in paths))

    def test_identical_stale_wheels_do_not_prove_current_module_and_asset_fidelity(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            members = {
                "skill2workflow/__init__.py": b"# current\n",
                "skill2workflow-0.1.0.dist-info/METADATA": b"Name: skill2workflow\nVersion: 0.1.0\nRequires-Python: >=3.9\n",
            }
            module = repo / "src/skill2workflow/__init__.py"
            module.parent.mkdir(parents=True)
            module.write_bytes(members["skill2workflow/__init__.py"])
            for relative in release_manifest.PACKAGED_DATA_FILES:
                path = repo / relative.removeprefix("data/share/skill2workflow/")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"now")
                members["skill2workflow-0.1.0.data/" + relative] = b"now"
            wheel = repo / "skill2workflow-0.1.0-py3-none-any.whl"

            def verify(items):
                with zipfile.ZipFile(wheel, "w") as archive:
                    for name, data in items.items():
                        archive.writestr(name, data)
                manifest = release_manifest.build_release_manifest(wheel)
                original = json.dumps(manifest)
                release_manifest.verify_current_wheel_sources(manifest, repo)
                self.assertEqual(json.dumps(manifest), original)

            verify(members)
            for name, data in (
                ("skill2workflow/removed.py", b"old"),
                ("skill2workflow/__init__.py", b"# changed\n"),
                ("skill2workflow-0.1.0.data/data/share/skill2workflow/web/assets/workspace.js", b"old"),
            ):
                with self.subTest(name=name), self.assertRaisesRegex(RuntimeError, "checkout"):
                    verify({**members, name: data})
            (module.parent / "added.py").touch()
            with self.assertRaisesRegex(RuntimeError, "checkout"):
                verify(members)
