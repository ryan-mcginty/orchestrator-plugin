"""Each slash command `orch-X` has an `orc-X` alias skill: the same description and `disable-model-invocation`, and a
body that is one line pointing at the original, so the instructions live once. A renamed command keeps its older names
(`orch-ask`, `orc-ask`) as pointers to the new body: a fixed sentence plus the same pointer line, no steps of their
own, and the target is the body, never another pointer.
A reversed pair has `orc-X` as the skill and `orch-X` as the pointer: the same description, a pointer body, and
`disable-model-invocation: true` on the pointer alone, so the model sees one skill while both names can be typed."""
import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SKILLS = os.path.join(os.path.dirname(HERE), "skills")
COMMANDS = ("ask-mode", "questions")
OLDER = {"ask": "ask-mode"}  # older name -> the command whose body it points at
REVERSED = ("settings",)


def split(path):
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    m = re.match(r"---\n(.*?)\n---\n(.*)\Z", text, re.S)
    assert m, path
    front = dict(line.split(": ", 1) for line in m.group(1).split("\n"))
    return front, m.group(2)


def pointer(x, to="orch-"):
    return "\nRead `${CLAUDE_SKILL_DIR}/../%s%s/SKILL.md` and follow it as if `/%s%s` had been typed with the same arguments.\n" % (
        to, x, to, x)


def older_body(old, new, prefix):
    return ("\n`/%s%s` is the older name of `/orch-%s`, kept so existing habits and key bindings still work. "
            "Read `${CLAUDE_SKILL_DIR}/../orch-%s/SKILL.md` and follow it as if `/orch-%s` had been typed with the "
            "same arguments.\n" % (prefix, old, new, new, new))


def older_description(skills_dir, new):
    front, _ = split(os.path.join(skills_dir, "orch-" + new, "SKILL.md"))
    return "Older name of /orch-%s, which it runs. %s" % (new, front.get("description"))


def older_problems(skills_dir):
    out = []
    for old, new in OLDER.items():
        target = os.path.join(skills_dir, "orch-" + new, "SKILL.md")
        for prefix in ("orch-", "orc-"):
            path = os.path.join(skills_dir, prefix + old, "SKILL.md")
            if not os.path.isfile(path):
                out.append("%s%s has no SKILL.md" % (prefix, old))
                continue
            front, body = split(path)
            if front.get("name") != prefix + old:
                out.append("%s%s: name is %r" % (prefix, old, front.get("name")))
            if front.get("description") != older_description(skills_dir, new):
                out.append("%s%s: description is not the older-name sentence plus the new one" % (prefix, old))
            if front.get("disable-model-invocation") != "true":
                out.append("%s%s: disable-model-invocation is not true" % (prefix, old))
            if body != older_body(old, new, prefix):
                out.append("%s%s: the body is not the older-name sentence and one pointer" % (prefix, old))
        if not os.path.isfile(target):
            out.append("orch-%s has no SKILL.md for the older names to point at" % new)
            continue
        front, body = split(target)
        if front.get("name") != "orch-" + new or "orch-questions mode" not in body:
            out.append("orch-%s is not the body the older names point at" % new)
    return out


def problems(skills_dir):
    out = older_problems(skills_dir)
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
    for x in REVERSED:
        main = os.path.join(skills_dir, "orc-" + x, "SKILL.md")
        alias = os.path.join(skills_dir, "orch-" + x, "SKILL.md")
        if not os.path.isfile(alias):
            out.append("orch-%s has no SKILL.md" % x)
            continue
        mf, _ = split(main)
        af, body = split(alias)
        if af.get("name") != "orch-" + x or mf.get("name") != "orc-" + x:
            out.append("orch-%s: a name is wrong (%r, %r)" % (x, af.get("name"), mf.get("name")))
        if af.get("description") != mf.get("description"):
            out.append("orch-%s: description differs from orc-%s" % (x, x))
        if af.get("disable-model-invocation") != "true" or "disable-model-invocation" in mf:
            out.append("orch-%s: only the pointer carries disable-model-invocation: true" % x)
        if body != pointer(x, to="orc-"):
            out.append("orch-%s: the body is not the one pointer line" % x)
    return out


class SkillAliasTests(unittest.TestCase):
    def test_the_shipped_aliases_are_clean(self):
        self.assertEqual(problems(SKILLS), [])

    def test_every_orch_command_skill_is_covered(self):  # the list above is not a second source of truth
        shipped = sorted(d[len("orch-"):] for d in os.listdir(SKILLS) if d.startswith("orch-"))
        self.assertEqual(shipped, sorted(COMMANDS + tuple(OLDER) + REVERSED))
        self.assertEqual(sorted(d[len("orc-"):] for d in os.listdir(SKILLS) if d.startswith("orc-")),
                         sorted(COMMANDS + tuple(OLDER) + REVERSED))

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
            path = os.path.join(copy, "orc-ask-mode", "SKILL.md")
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text.replace("follow it", "follow-it"))
            self.assertEqual(len(problems(copy)), 1)
            with open(path, "w", encoding="utf-8") as fh:  # and a drifted description
                fh.write(text.replace("description: For", "description: for"))
            self.assertEqual(len(problems(copy)), 1)

    def test_the_older_names_resolve_to_the_new_body(self):
        for prefix in ("orch-", "orc-"):
            with open(os.path.join(SKILLS, prefix + "ask", "SKILL.md"), encoding="utf-8") as fh:
                m = re.search(r"\$\{CLAUDE_SKILL_DIR\}/(\.\./[\w-]+/SKILL\.md)", fh.read())
            self.assertTrue(m, prefix)
            target = os.path.normpath(os.path.join(SKILLS, prefix + "ask", m.group(1)))
            self.assertEqual(target, os.path.join(SKILLS, "orch-ask-mode", "SKILL.md"))
            front, body = split(target)
            self.assertEqual(front["name"], "orch-ask-mode")
            self.assertIn("orch-questions mode", body)  # the steps live here, once

    def test_an_older_name_that_grows_steps_or_chains_fails(self):
        import shutil
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            copy = os.path.join(tmp, "skills")
            shutil.copytree(SKILLS, copy)
            path = os.path.join(copy, "orc-ask", "SKILL.md")
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            with open(path, "w", encoding="utf-8") as fh:  # a two-hop chain
                fh.write(text.replace("orch-ask-mode/SKILL.md", "orch-ask/SKILL.md"))
            self.assertEqual(len(problems(copy)), 1)
            with open(path, "w", encoding="utf-8") as fh:  # a drifted description
                fh.write(text.replace("Older name of", "Older name for"))
            self.assertEqual(len(problems(copy)), 1)
            with open(path, "w", encoding="utf-8") as fh:  # a dropped disable-model-invocation
                fh.write(text.replace("disable-model-invocation: true\n", ""))
            self.assertEqual(len(problems(copy)), 1)
            with open(path, "w", encoding="utf-8") as fh:  # a wrong name
                fh.write(text.replace("name: orc-ask\n", "name: orc-asks\n"))
            self.assertEqual(len(problems(copy)), 1)
            with open(path, "w", encoding="utf-8") as fh:  # its own steps
                fh.write(text + "\n1. Do it here.\n")
            self.assertEqual(len(problems(copy)), 1)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
            main = os.path.join(copy, "orch-ask-mode", "SKILL.md")  # the target without the steps
            with open(main, encoding="utf-8") as fh:
                body = fh.read()
            with open(main, "w", encoding="utf-8") as fh:
                fh.write(body.replace("orch-questions mode", "x"))
            self.assertEqual(len(problems(copy)), 1)

    def test_a_reversed_pointer_that_the_model_can_invoke_fails(self):
        import shutil
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            copy = os.path.join(tmp, "skills")
            shutil.copytree(SKILLS, copy)
            path = os.path.join(copy, "orch-settings", "SKILL.md")
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text.replace("disable-model-invocation: true\n", ""))
            self.assertEqual(len(problems(copy)), 1)
            with open(path, "w", encoding="utf-8") as fh:  # and a pointer aimed the old way round
                fh.write(text.replace("../orc-settings/", "../orch-settings/"))
            self.assertEqual(len(problems(copy)), 1)

    def test_a_reversed_pointer_that_the_model_can_invoke_fails(self):
        import shutil
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            copy = os.path.join(tmp, "skills")
            shutil.copytree(SKILLS, copy)
            path = os.path.join(copy, "orch-settings", "SKILL.md")
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text.replace("disable-model-invocation: true\n", ""))
            self.assertEqual(len(problems(copy)), 1)
            with open(path, "w", encoding="utf-8") as fh:  # and a pointer aimed the old way round
                fh.write(text.replace("../orc-settings/", "../orch-settings/"))
            self.assertEqual(len(problems(copy)), 1)


if __name__ == "__main__":
    unittest.main()
