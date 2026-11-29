from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from scripts.documentation_check import find_path


ROOT = Path(__file__).resolve().parents[1]
PROJECT_ENTRYPOINTS = (
    "docs/README.md", "CHANGELOG.md", "SECURITY.md", "SUPPORT.md",
    "CONTRIBUTING.md", "CODE_OF_CONDUCT.md", "GOVERNANCE.md",
)


def assert_project_entrypoints(case, root):
    for target in PROJECT_ENTRYPOINTS:
        case.assertIsNotNone(
            find_path(root, "README.md", target, max_hops=2),
            "No valid public README path to " + target,
        )


def assert_product_boundary(case, readme):
    opening = readme.split("## Visual Overview", 1)[0]
    normalized = " ".join(opening.split())
    case.assertIn("Self-hosted Beta", normalized)
    case.assertIn("self-hosted", normalized)
    case.assertIn("single-tenant", normalized)
    case.assertIn("runtime for one team", normalized)
    case.assertRegex(
        normalized, r"(?:Workflow|the) DSL remains the execution source of truth"
    )
    case.assertIn("does not claim exactly-once execution", normalized)
    for obsolete in (
        "does not include Node.js or npm", "starting with a small executable harness",
        "first executable slice",
    ):
        case.assertNotIn(obsolete, normalized)


class ReadmeFirstRunContractTests(TestCase):
    def test_readme_keeps_public_project_entry_points_reachable(self):
        assert_project_entrypoints(self, ROOT)

    def test_readme_leads_with_current_product_and_safety_boundary(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        assert_product_boundary(self, readme)

    def test_entrypoint_checks_allow_footer_navigation_but_reject_broken_routes(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "docs").mkdir()
            for target in PROJECT_ENTRYPOINTS:
                (root / target).write_text("# Project guide\n", encoding="utf-8")
            links = "\n".join("[Guide](" + target + ")" for target in PROJECT_ENTRYPOINTS)
            text = "# Project\n## Visual Overview\nExample\n## Community\n" + links
            (root / "README.md").write_text(text, encoding="utf-8")
            assert_project_entrypoints(self, root)
            for replacement in ("", "[Security](SECURITY.md#absent)",
                                "[Security](https://example.invalid/SECURITY.md)"):
                with self.subTest(replacement=replacement):
                    (root / "README.md").write_text(
                        text.replace("[Guide](SECURITY.md)", replacement), encoding="utf-8"
                    )
                    with self.assertRaisesRegex(AssertionError, "SECURITY.md"):
                        assert_project_entrypoints(self, root)

    def test_boundary_checks_allow_equivalent_copy_but_not_removed_boundaries(self):
        text = ("Self-hosted Beta, a self-hosted, single-tenant runtime for one team. "
                "Workflow DSL remains the execution source of truth. "
                "The runtime does not claim exactly-once execution.")
        for subject in ("Workflow DSL", "the DSL"):
            assert_product_boundary(self, text.replace("Workflow DSL", subject))
        for required in ("Self-hosted Beta", "self-hosted", "single-tenant", "runtime for one team",
                         "Workflow DSL remains the execution source of truth",
                         "does not claim exactly-once execution"):
            with self.subTest(required=required), self.assertRaises(AssertionError):
                assert_product_boundary(self, text.replace(required, ""))

    def test_readme_puts_a_runnable_controlled_journey_before_visuals(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        opening = readme.split("## Visual Overview", 1)[0]

        self.assertIn("## Fastest Controlled Journey", opening)
        self.assertIn("python -m pip install .", opening)
        self.assertIn("skill2workflow quickstart", opening)
        self.assertIn("--format text", opening)
        self.assertIn("existing JSON", opening)
        self.assertIn("docs/quickstart.md", opening)
        self.assertLess(
            readme.index("## Fastest Controlled Journey"),
            readme.index("## Visual Overview"),
        )

    def test_readme_core_loop_matches_the_current_runtime(self):
        opening = (ROOT / "README.md").read_text(encoding="utf-8").split(
            "## Visual Overview", 1
        )[0]
        normalized = " ".join(opening.split())

        self.assertIn(
            "SKILL.md -> Skill IR -> Workflow DSL -> Immutable publication",
            normalized,
        )
        self.assertIn(
            "Authenticated service -> Durable run -> Human decision -> Audit / recovery",
            normalized,
        )
