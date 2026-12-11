"""Structural tests for the canvas-impact-analysis plugin.

The skill is prompt-only, so the tests guard the structure: every referenced
file exists, the names agree across manifest, skill, and command, the symlink
pair matches the other plugins, and the skill text keeps its fixed sections
(Verdict, matrix legend, Validation, Rollout, disclosure footer), the
Canvas-UI/self-hosted-VM scope (not a generic deployment-surface skill), the
two-pins distinction, and the read-only constraint.
"""

import json
import re
import unittest
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent.parent
PLUGIN_NAME = "canvas-impact-analysis"
SKILL_NAME = PLUGIN_NAME
REPO_ROOT = PLUGIN_DIR.parent.parent


class PluginStructureTests(unittest.TestCase):
    def test_required_files_exist(self):
        expected = [
            ".plugin/plugin.json",
            "README.md",
            "commands/impact-analysis.md",
            "skills/canvas-impact-analysis/SKILL.md",
            "skills/canvas-impact-analysis/references/canvas-contexts.md",
            "skills/canvas-impact-analysis/references/comment-template.md",
            "tests/test_canvas_impact_analysis.py",
        ]
        for rel in expected:
            self.assertTrue((PLUGIN_DIR / rel).is_file(), f"missing {rel}")

    def test_manifest_is_valid_and_consistent(self):
        manifest = json.loads((PLUGIN_DIR / ".plugin" / "plugin.json").read_text())
        self.assertEqual(manifest["name"], PLUGIN_NAME)
        self.assertEqual(manifest["author"]["name"], "OpenHands")
        version = manifest["version"]
        self.assertRegex(version, r"^\d+\.\d+\.\d+$")
        skill_md = (PLUGIN_DIR / "skills" / SKILL_NAME / "SKILL.md").read_text()
        fm_name = re.search(r"^name:\s*(\S+)", skill_md, re.M).group(1)
        self.assertEqual(fm_name, SKILL_NAME)

    def test_plugin_symlinks_match_repo_convention(self):
        for link in (".claude-plugin", ".codex-plugin"):
            path = PLUGIN_DIR / link
            self.assertTrue(path.is_symlink(), f"{link} should be a symlink")
            self.assertEqual(path.readlink(), Path(".plugin"))
            self.assertTrue((PLUGIN_DIR / link / "plugin.json").is_file())

    def test_skill_frontmatter_has_description(self):
        skill_md = (PLUGIN_DIR / "skills" / SKILL_NAME / "SKILL.md").read_text()
        self.assertIsNotNone(re.search(r"^description:", skill_md, re.M))
        self.assertIn("impact", skill_md.split("---")[2].lower())

    def test_command_points_at_skill_md_and_takes_arguments(self):
        cmd = (PLUGIN_DIR / "commands" / "impact-analysis.md").read_text()
        self.assertIn("SKILL.md", cmd)
        self.assertIn("$ARGUMENTS", cmd)

    def test_skill_references_resolve(self):
        skill_md = (PLUGIN_DIR / "skills" / SKILL_NAME / "SKILL.md").read_text()
        skill_dir = PLUGIN_DIR / "skills" / SKILL_NAME
        for target in re.findall(r"\]\((references/[^)#]+)", skill_md):
            self.assertTrue((skill_dir / target).is_file(), f"dangling reference {target}")

    def test_readme_mentions_both_sibling_skills(self):
        readme = (PLUGIN_DIR / "README.md").read_text()
        self.assertIn("ohe-impact-analysis", readme)
        self.assertIn("saas-impact-analysis", readme)


class SkillContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.skill_md = (PLUGIN_DIR / "skills" / SKILL_NAME / "SKILL.md").read_text()

    def test_fixed_comment_sections_are_named(self):
        for needle in (
            "Verdict",
            "Validation",
            "Rollout",
            "Canvas users:",
            "Changed symbols and call sites",
            "before → after",
            "not verified",
        ):
            self.assertIn(needle, self.skill_md, f"SKILL.md lacks fixed section {needle!r}")

    def test_result_legend_covers_all_emojis(self):
        for emoji in ("🟢", "🟡", "🔴"):
            self.assertIn(emoji, self.skill_md)
        legend = re.sub(r"\s+", " ", self.skill_md)
        for label in ("fixed", "unchanged", "changed", "needs follow-up", "broken"):
            self.assertIn(label, legend)

    def test_disclosure_footer_contract_present(self):
        self.assertIn("This analysis was produced by an AI agent (OpenHands)", self.skill_md)

    def test_read_only_constraint_stated(self):
        for needle in ("Read-only", "Never approve", "never"):
            self.assertIn(needle, self.skill_md)

    def test_canvas_contexts_present(self):
        # The matrix rows are Canvas run-contexts, not generic deployment
        # surfaces or an audience selector.
        for needle in ("standalone", "locked", "self-hosted", "SaaS"):
            self.assertIn(needle, self.skill_md)

    def test_two_pins_distinction_present(self):
        self.assertIn("AGENT_CANVAS_REF", self.skill_md)
        self.assertIn("agent-canvas", self.skill_md)

    def test_scope_excludes_generic_deployment_surface(self):
        # The skill must defer deployment-surface-only PRs to the sibling
        # skills rather than re-deriving their method.
        self.assertIn("ohe-impact-analysis", self.skill_md)
        self.assertIn("saas-impact-analysis", self.skill_md)
        self.assertIn("distribution-only", self.skill_md)

    def test_execution_evidence_rule_present(self):
        self.assertIn("No conclusion without execution", self.skill_md)

    def test_parity_gap_vs_regression_rule_present(self):
        self.assertIn("parity gap", self.skill_md)

    def test_no_private_credentials_in_skill(self):
        # The comment may be posted on public repos; the skill itself must not
        # embed secrets or private hostnames.
        text = self.skill_md + (PLUGIN_DIR / "README.md").read_text()
        for pattern in (r"sk-[A-Za-z0-9]{8,}", r"ghp_[A-Za-z0-9]+", r"x-access-token"):
            self.assertIsNone(re.search(pattern, text), f"secret-like pattern {pattern!r} found")


class CanvasContextsReferenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = (
            PLUGIN_DIR / "skills" / SKILL_NAME / "references" / "canvas-contexts.md"
        ).read_text()

    def test_distinguishes_the_two_pins(self):
        self.assertIn("AGENT_CANVAS_REF", self.text)
        self.assertIn("AGENT_CANVAS_IMAGE", self.text)
        self.assertIn("build-agent-canvas.sh", self.text)
        self.assertIn("docker-compose.yml", self.text)

    def test_names_the_lock_mechanism(self):
        self.assertIn("getLockedCloudHost", self.text)

    def test_cites_the_grounding_pr(self):
        self.assertIn("17866", self.text)


class CommentTemplateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.template = (
            PLUGIN_DIR / "skills" / SKILL_NAME / "references" / "comment-template.md"
        ).read_text()

    def test_template_includes_ai_footer(self):
        self.assertIn("## Impact assessment: Canvas", self.template)
        self.assertIn("This analysis was produced by an AI agent (OpenHands)", self.template)

    def test_template_has_validation_sub_line(self):
        self.assertIn("<sub>Validation:", self.template)

    def test_template_uses_canvas_context_column(self):
        self.assertIn("Where Canvas runs", self.template)

    def test_worked_example_is_a_real_pr(self):
        self.assertIn("OpenHands/OpenHands#17866", self.template)


class PreviewVerificationCrossReferenceTests(unittest.TestCase):
    def test_related_skills_points_at_canvas_skill(self):
        skill = REPO_ROOT / "plugins" / "preview-verification" / "skills" / "preview-verification" / "SKILL.md"
        text = skill.read_text()
        self.assertIn("canvas-impact-analysis", text)


if __name__ == "__main__":
    unittest.main()
