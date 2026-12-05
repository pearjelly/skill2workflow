"""Atomic publication of one completed authoring artifact in a stable directory."""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

import skill2workflow
from tests.test_skill_preflight import invoke


class AtomicAuthoringOutputTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.skill = self.root / "SKILL.md"
        self.dsl = self.root / "input.json"
        self.graph = self.root / "graph.json"
        self.output = self.root / "candidate.json"
        self.skill.write_text("## Steps\n1. Review the résumé <!-- skill2workflow: human_gate -->\n")
        self.assertEqual(invoke("compile", self.skill, "-o", self.dsl), (0, "", ""))
        self.assertEqual(invoke("visualize", self.dsl, "-o", self.graph), (0, "", ""))

    def test_creation_and_refresh_match_direct_outputs_and_reviews(self):
        for command in (["compile", self.skill, "--require-ordered-steps", "--review"],
                        ["visualize", self.dsl], ["write-back", self.dsl, self.graph]):
            with self.subTest(command=command[0]):
                plain = self.root / "ordinary.json"
                expected = invoke(*command, "-o", plain)
                self.assertEqual(expected[0], 0)
                self.output.unlink(missing_ok=True)
                for _ in range(2):
                    self.assertEqual(invoke(*command, "--atomic-output", self.output), expected)
                    self.assertEqual(self.output.read_bytes(), plain.read_bytes())
                    if os.name == "posix":
                        self.assertEqual(stat.S_IMODE(self.output.stat().st_mode) & 0o077, 0)
                    self.output.write_bytes(b"old candidate with different bytes")
                self.assertEqual(set(self.root.iterdir()), {self.output, plain, self.skill, self.dsl, self.graph})

    def test_atomic_in_place_write_back_is_an_entire_new_valid_dsl(self):
        graph = json.loads(self.graph.read_bytes())
        graph["nodes"][0]["title"] = "Revised start"
        self.graph.write_text(json.dumps(graph))
        original = self.dsl.read_bytes()
        if os.name == "posix":
            with self.dsl.open("rb") as old_reader:
                self.assertEqual(invoke("write-back", self.dsl, self.graph, "--atomic-output", self.dsl), (0, "", ""))
                self.assertEqual(old_reader.read(), original)
        else:
            self.assertEqual(invoke("write-back", self.dsl, self.graph, "--atomic-output", self.dsl), (0, "", ""))
        self.assertEqual(json.loads(self.dsl.read_bytes())["nodes"][0]["title"], "Revised start")
        self.assertEqual(invoke("validate", self.dsl), (0, "valid\n", ""))

    def test_publication_failure_never_emits_a_review_or_changes_the_destination(self):
        for present in (True, False):
            for fault in ("fsync", "commit"):
                with self.subTest(present=present, fault=fault):
                    if present:
                        self.output.write_bytes(b"previous review")
                    else:
                        self.output.unlink(missing_ok=True)
                    before = {p: p.read_bytes() for p in self.root.iterdir()}
                    fail = "os.fsync" if fault == "fsync" else (
                        "os.replace" if present else "skill2workflow._atomic_publish.publish_new_file")
                    with patch(fail, side_effect=OSError("simulated storage failure")):
                        code, out, _ = invoke("compile", self.skill, "--review", "--atomic-output", self.output)
                    self.assertEqual((code, out), (1, ""))
                    self.assertEqual({p: p.read_bytes() for p in self.root.iterdir()}, before)

    def test_only_owned_regular_targets_are_replaced_and_direct_inputs_remain_protected(self):
        run_state = self.root / "run.json"
        run_state.write_text('{"status":"waiting","events":[]}')
        for args, protected in ((["compile", self.skill], self.skill),
                                (["visualize", self.dsl, "--run-state", run_state], self.dsl),
                                (["visualize", self.dsl, "--run-state", run_state], run_state),
                                (["write-back", self.dsl, self.graph], self.graph)):
            before = protected.read_bytes()
            self.assertEqual(invoke(*args, "--atomic-output", protected)[:2], (1, ""))
            self.assertEqual(protected.read_bytes(), before)
        self.assertEqual(invoke("compile", self.skill, "--atomic-output", self.root)[:2], (1, ""))
        if os.name == "posix":
            self.output.symlink_to(self.dsl)
            self.assertEqual(invoke("compile", self.skill, "--atomic-output", self.output)[:2], (1, ""))
            self.assertTrue(self.output.is_symlink())
            self.output.unlink()
            os.link(self.dsl, self.output)
            self.assertEqual(invoke("compile", self.skill, "--atomic-output", self.output)[:2], (1, ""))
            self.assertTrue(self.output.samefile(self.dsl))
            self.output.unlink()
            os.mkfifo(self.output)
            self.assertEqual(invoke("compile", self.skill, "--atomic-output", self.output)[:2], (1, ""))
            self.output.unlink()
            self.output.write_bytes(b"read only")
            self.output.chmod(0o400)
            self.assertEqual(invoke("compile", self.skill, "--atomic-output", self.output)[:2], (1, ""))
            self.assertEqual(self.output.read_bytes(), b"read only")

    def test_destination_changed_during_staging_is_not_overwritten(self):
        for present in (True, False):
            with self.subTest(present=present):
                if present:
                    self.output.write_bytes(b"previous build")
                else:
                    self.output.unlink(missing_ok=True)
                def other_build(_fd):
                    self.output.write_bytes(b"another build published this candidate")
                with patch("os.fsync", side_effect=other_build):
                    self.assertEqual(invoke("compile", self.skill, "--atomic-output", self.output)[:2], (1, ""))
                self.assertEqual(self.output.read_bytes(), b"another build published this candidate")

    def test_even_a_temp_like_requested_name_is_absent_while_staging(self):
        def predictable_sibling(*, dir, prefix, delete):
            return (Path(dir) / (prefix + "example")).open("xb")
        for name in (".s2w-example", ".s2w-stage-example", ".s2w-tmp-example"):
            with self.subTest(name=name):
                target = self.root / name
                def observe(_fd, target=target):
                    self.assertFalse(target.exists(), "the staging file must never use the requested final name")
                with patch("tempfile.NamedTemporaryFile", side_effect=predictable_sibling), \
                        patch("os.fsync", side_effect=observe):
                    self.assertEqual(invoke("compile", self.skill, "--atomic-output", target), (0, "", ""))
                self.assertEqual(target.read_bytes(), self.dsl.read_bytes())
                target.unlink()

    def test_abrupt_exit_before_publication_keeps_old_or_absent_name(self):
        # Kill the disposable writer *after* the real staging flush, without
        # unwinding context managers. Only a private staging name may remain.
        package_parent = str(Path(skill2workflow.__file__).resolve().parent.parent)
        child = """
import os,sys
sys.path.insert(0, sys.argv[1])
from skill2workflow.cli import main
sync=os.fsync
def stop(fd):
    sync(fd)
    os._exit(23)
os.fsync=stop
sys.exit(main(['compile','SKILL.md','--review','--atomic-output','candidate.json']))
"""
        for present in (True, False):
            if present:
                self.output.write_bytes(self.dsl.read_bytes())
            else:
                self.output.unlink()
            result = subprocess.run([sys.executable, "-I", "-c", child, package_parent],
                                    cwd=self.root, capture_output=True, timeout=20)
            self.assertEqual((result.returncode, result.stdout), (23, b""))
            if present:
                self.assertEqual(self.output.read_bytes(), self.dsl.read_bytes())
            else:
                self.assertFalse(self.output.exists())
            leftover, = self.root.glob(".s2w-*")
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(leftover.stat().st_mode) & 0o077, 0)
            leftover.unlink()

    def test_legacy_output_still_updates_a_distinct_hardlinked_inode(self):
        self.output.write_bytes(b"old build")
        alias = self.root / "alias.json"
        os.link(self.output, alias)
        self.assertEqual(invoke("compile", self.skill, "-o", alias), (0, "", ""))
        self.assertTrue(self.output.samefile(alias))
        self.assertEqual(self.output.read_bytes(), self.dsl.read_bytes())

    def test_no_stdout_receipt_does_not_prove_an_interrupted_build_failed_to_commit(self):
        self.output.write_bytes(self.dsl.read_bytes())
        self.skill.write_text("## Steps\n1. Record a different result\n")
        expected = self.root / "expected.json"
        self.assertEqual(invoke("compile", self.skill, "-o", expected), (0, "", ""))
        self.assertNotEqual(self.output.read_bytes(), expected.read_bytes())
        package_parent = str(Path(skill2workflow.__file__).resolve().parent.parent)
        child = """
import os,sys
sys.path.insert(0, sys.argv[1])
from skill2workflow.cli import main
replace=os.replace
def stop(src,dst):
    replace(src,dst)
    os._exit(24)
os.replace=stop
sys.exit(main(['compile',sys.argv[2],'--review','--atomic-output','candidate.json']))
"""
        result = subprocess.run([sys.executable, "-I", "-c", child, package_parent, str(self.skill)],
                                cwd=self.root, capture_output=True, timeout=20)
        self.assertEqual((result.returncode, result.stdout), (24, b""))
        self.assertEqual(self.output.read_bytes(), expected.read_bytes())
        self.assertEqual(invoke("validate", self.output), (0, "valid\n", ""))

    def test_modes_are_exclusive_and_strict_refusal_leaves_no_staging_file(self):
        self.assertEqual(invoke("compile", self.skill, "-o", self.output, "--atomic-output", self.output)[:2], (2, ""))
        self.assertEqual(invoke("visualize", self.dsl, "--atomic-output", self.output, "-o", self.output)[:2], (2, ""))
        self.assertEqual(invoke("write-back", self.dsl, self.graph, "--atomic-output", self.output,
                                "--check-export", self.dsl)[:2], (2, ""))
        self.skill.write_text("# Narrative\nNo authored steps\n")
        self.assertEqual(invoke("compile", self.skill, "--require-ordered-steps", "--atomic-output", self.output)[:2],
                         (1, ""))
        self.assertEqual(set(self.root.iterdir()), {self.skill, self.graph, self.dsl})

    @skipUnless(os.name == "posix", "requires a per-process file size limit")
    def test_real_short_write_keeps_existing_valid_candidate_and_never_exposes_a_partial_new_one(self):
        package_parent = str(Path(skill2workflow.__file__).resolve().parent.parent)
        child = """
import resource,signal,sys
sys.path.insert(0, sys.argv[1])
from skill2workflow.cli import main
signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
resource.setrlimit(resource.RLIMIT_FSIZE, (256,256))
sys.exit(main(['compile','SKILL.md','--review','--atomic-output','candidate.json']))
"""
        expected = self.dsl.read_bytes()
        self.assertGreater(len(expected), 256)
        for present in (True, False):
            if present:
                self.output.write_bytes(expected)
            else:
                self.output.unlink(missing_ok=True)
            names = set(self.root.iterdir())
            result = subprocess.run([sys.executable, "-I", "-c", child, package_parent],
                                    cwd=self.root, capture_output=True, timeout=20)
            self.assertEqual((result.returncode, result.stdout), (1, b""))
            self.assertEqual(set(self.root.iterdir()), names)
            if present:
                self.assertEqual(self.output.read_bytes(), expected)
                self.assertEqual(invoke("validate", self.output), (0, "valid\n", ""))
