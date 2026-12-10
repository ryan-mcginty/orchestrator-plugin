"""Tests for tools/check-section-refs.py: what a `§` reference resolves against, on a temp tree of fixture skills."""
import importlib.machinery
import importlib.util
import os
import shutil
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
TOOL = os.path.join(REPO, "tools", "check-section-refs.py")


def load():
    loader = importlib.machinery.SourceFileLoader("check_section_refs", TOOL)
    spec = importlib.util.spec_from_loader("check_section_refs", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class SectionRefTests(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.mod = load()
        self.put("plugins/p/skills/core/SKILL.md", "# Core\n\n## Inline rule\n\ntext\n")
        self.put("plugins/p/skills/core/references/moved.md", "# Moved\n\n## Moved rule\n\ntext\n")

    def put(self, rel, text):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(text)

    def cite(self, text):
        self.put("plugins/p/skills/other/SKILL.md", "# Other\n\n%s\n" % text)
        bad, total = self.mod.check(self.root)
        return [b for b in bad if "skills/other/" in b]

    def test_a_skill_name_resolves_a_heading_in_its_skill_md(self):
        self.assertEqual(self.cite("See `core` § Inline rule."), [])

    def test_a_skill_name_does_not_resolve_a_heading_only_in_its_references(self):
        # The heading moved into a reference: a reader opening the skill's SKILL.md would not find it.
        bad = self.cite("See `core` § Moved rule.")
        self.assertEqual(len(bad), 1, bad)
        self.assertIn("Moved rule", bad[0])

    def test_the_cross_skill_pointer_form_resolves_in_the_named_skill(self):
        self.assertEqual(self.cite("See the `core` skill's `references/moved.md` (§ Moved rule)."), [])
        self.assertEqual(self.cite("See `core`'s `references/moved.md` (§ Moved rule)."), [])

    def test_the_cross_skill_pointer_form_still_checks_the_heading(self):
        self.assertEqual(len(self.cite("See the `core` skill's `references/moved.md` (§ No such rule).")), 1)

    def test_a_bare_references_path_stays_in_the_citing_skill(self):
        # No skill named before it: `references/moved.md` is the citing skill's own, which has none.
        self.assertEqual(len(self.cite("See `references/moved.md` (§ Moved rule).")), 1)
        self.put("plugins/p/skills/other/references/moved.md", "# M\n\n## Moved rule\n")
        self.assertEqual(self.cite("See `references/moved.md` (§ Moved rule)."), [])

    def test_an_unknown_owner_is_refused_not_read_as_the_citing_skill(self):
        # `corre` is no skill: the path must not fall back to the citing skill's own references/moved.md.
        self.put("plugins/p/skills/other/references/moved.md", "# M\n\n## Moved rule\n")
        bad = self.cite("See `corre`'s `references/moved.md` (§ Moved rule).")
        self.assertEqual(len(bad), 1, bad)
        self.assertIn("corre", bad[0])

    def test_a_skill_naming_itself_is_explicit_and_no_earlier_pointer_rescues_it(self):
        # In core's own SKILL.md, `core` § Moved rule names that SKILL.md, which lacks the heading; a valid pointer to
        # the reference just before it must not make the stale citation pass.
        self.put("plugins/p/skills/core/SKILL.md", "# Core\n\n## Inline rule\n\nSee `references/moved.md` "
                 "(§ Moved rule). Later: `core` § Moved rule.\n")
        bad, _ = self.mod.check(self.root)
        bad = [b for b in bad if "skills/core/SKILL.md" in b]
        self.assertEqual(len(bad), 1, bad)
        self.assertIn("Moved rule", bad[0])

    def test_control_a_list_after_a_named_skill_still_resolves(self):
        # "`core` § A, § B": the second reference names the same file as the first.
        self.put("plugins/p/skills/core/SKILL.md", "# Core\n\n## Inline rule\n\n## Second rule\n\ntext\n")
        self.assertEqual(self.cite("See `core` § Inline rule, § Second rule."), [])

    def test_a_dangling_reference_in_review_md_is_caught(self):
        # The review rules at the root are scanned: a § reference there that names no heading is reported.
        self.put("REVIEW.md", "# Review\n\n## Classes\n\nSee § No such part.\n")
        bad, _ = self.mod.check(self.root)
        bad = [b for b in bad if b.startswith("REVIEW.md:")]
        self.assertEqual(len(bad), 1, bad)
        self.assertIn("No such part", bad[0])

    def test_a_dangling_reference_in_contributing_md_is_caught(self):
        self.put("CLAUDE.md", "# C\n\n## Code standards\n")
        self.put("CONTRIBUTING.md", "# Contributing\n\nSee `CLAUDE.md` § Nowhere.\n")
        bad, _ = self.mod.check(self.root)
        bad = [b for b in bad if b.startswith("CONTRIBUTING.md:")]
        self.assertEqual(len(bad), 1, bad)
        self.assertIn("Nowhere", bad[0])

    def test_control_a_resolving_reference_in_contributing_md_passes(self):
        self.put("CLAUDE.md", "# C\n\n## Code standards\n")
        self.put("CONTRIBUTING.md", "# Contributing\n\nSee `CLAUDE.md` § Code standards.\n")
        bad, _ = self.mod.check(self.root)
        self.assertEqual([b for b in bad if b.startswith("CONTRIBUTING.md:")], [])

    def test_control_a_resolving_reference_in_review_md_passes(self):
        self.put("REVIEW.md", "# Review\n\n## Classes\n\nSee § Classes.\n")
        bad, _ = self.mod.check(self.root)
        self.assertEqual([b for b in bad if b.startswith("REVIEW.md:")], [])


if __name__ == "__main__":
    unittest.main()
