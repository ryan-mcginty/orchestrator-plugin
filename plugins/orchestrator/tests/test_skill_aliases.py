"""Each slash command `orch-X` has an `orc-X` alias skill: the same description and `disable-model-invocation`, and a
body that is one line pointing at the original, so the instructions live once."""
import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SKILLS = os.path.join(os.path.dirname(HERE), "skills")
COMMANDS = ("ask", "questions")


def split(path):
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    m = re.match(r"---\n(.*?)\n---\n(.*)\Z", text, re.S)
    assert m, path
    front = dict(line.split(": ", 1) for line in m.group(1).split("\n"))
    return front, m.group(2)


def pointer(x):
    return "\nRead `${CLAUDE_SKILL_DIR}/../orch-%s/SKILL.md` and follow it as if `/orch-%s` had been typed with the same arguments.\n" % (x, x)


def problems(skills_dir):
    out = []
    for x in COMMANDS:
        main = os.path.join(skills_dir, "orch-" + x, "SKILL.md")
        alias = os.path.join(skills_dir, "orc-" + x, "SKILL.md")
        if not os.path.isfile(alias):
            out.append("orc-%s has no SKILL.md" % x)
            continue
        mf, _ = split(main)
        af, body = split(alias)
        if af.get("name") != "orc-" + x:
            out.append("orc-%s: name is %r" % (x, af.get("name")))
        for key in ("description", "disable-model-invocation"):
            if af.get(key) != mf.get(key):
                out.append("orc-%s: %s differs from orch-%s" % (x, key, x))
        if body != pointer(x):
            out.append("orc-%s: the body is not the one pointer line" % x)
    return out


class SkillAliasTests(unittest.TestCase):
    def test_the_shipped_aliases_are_clean(self):
        self.assertEqual(problems(SKILLS), [])

    def test_every_orch_command_skill_is_covered(self):  # the list above is not a second source of truth
        shipped = sorted(d[len("orch-"):] for d in os.listdir(SKILLS) if d.startswith("orch-"))
        self.assertEqual(shipped, sorted(COMMANDS))

    def test_the_originals_name_the_alias(self):
        for x in COMMANDS:
            with open(os.path.join(SKILLS, "orch-" + x, "SKILL.md"), encoding="utf-8") as fh:
                self.assertIn("`/orc-%s`" % x, fh.read())

    def test_a_body_one_character_off_fails(self):
        import shutil
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            copy = os.path.join(tmp, "skills")
            shutil.copytree(SKILLS, copy)
            path = os.path.join(copy, "orc-ask", "SKILL.md")
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text.replace("follow it", "follow-it"))
            self.assertEqual(len(problems(copy)), 1)
            with open(path, "w", encoding="utf-8") as fh:  # and a drifted description
                fh.write(text.replace("description: For", "description: for"))
            self.assertEqual(len(problems(copy)), 1)


if __name__ == "__main__":
    unittest.main()
