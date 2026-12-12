"""The allow-rule lists `orc-settings` offers, their merge into a settings allow list, and the guard that classifies
every plugin command as safe or risky."""
import glob
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
PLUGINS = os.path.dirname(PLUGIN)
sys.path.insert(0, os.path.join(PLUGIN, "lib"))

from orchlib import allowrules as ar  # noqa: E402

HISTORY = {"plugin": [(1, ["Bash(orch-a *)", "Bash(orc-a *)", "Bash(orch-old *)"]),
                      (2, ["Bash(orch-a *)", "Bash(orc-a *)", "Bash(orch-b *)"])],
           "general": [(1, ["Bash(gh pr view *)"])]}


def shipped_bins():
    """Every `orch-<x>` command any plugin in this repo ships, as `<x>`."""
    return sorted({os.path.basename(p)[len("orch-"):] for p in glob.glob(os.path.join(PLUGINS, "*", "bin", "orch-*"))})


class RuleListTests(unittest.TestCase):
    def test_every_safe_entry_gives_one_rule_per_name(self):
        rules = ar.rules("plugin")
        self.assertEqual(len(rules), 2 * len(ar.PLUGIN_SAFE))
        for entry in ar.PLUGIN_SAFE:
            self.assertIn("Bash(orch-%s *)" % entry, rules)
            self.assertIn("Bash(orc-%s *)" % entry, rules)

    def test_no_risky_entry_and_no_wildcard_name_is_ever_a_rule(self):
        rules = ar.rules("plugin") + ar.rules("general")
        for entry in ar.PLUGIN_RISKY:
            for name in ("orch-", "orc-"):
                self.assertFalse([r for r in rules if r.startswith("Bash(%s%s" % (name, entry))
                                  and (r[len("Bash(%s%s" % (name, entry))] in " )")], entry)
        for rule in rules:
            self.assertTrue(rule.startswith("Bash(") and rule.endswith(" *)"), rule)
            self.assertNotIn("*", rule[:-3], rule)  # the trailing ` *` is the only wildcard

    def test_the_general_list_holds_no_git_rule(self):
        # a git prefix rule allows `--output=<any path>`, which the built-in read-only check refuses
        self.assertFalse([r for r in ar.rules("general") if r.startswith("Bash(git")])
        self.assertTrue(ar.rules("general"))

    def test_the_groups_share_no_rule(self):
        self.assertFalse(set(ar.rules("plugin")) & set(ar.rules("general")))

    def test_an_unknown_group_is_refused(self):
        with self.assertRaises(ValueError):
            ar.rules("other")


class MergeTests(unittest.TestCase):
    def test_missing_rules_are_appended_in_list_order_and_others_stay_in_place(self):
        allow, added, removed = ar.merge(["Bash(ls)", "Bash(orc-a *)", 7], "plugin", HISTORY)
        self.assertEqual(allow, ["Bash(ls)", "Bash(orc-a *)", 7, "Bash(orch-a *)", "Bash(orch-b *)"])
        self.assertEqual(added, ["Bash(orch-a *)", "Bash(orch-b *)"])
        self.assertEqual(removed, [])

    def test_a_second_merge_changes_nothing(self):
        once = ar.merge(["Bash(orch-old *)"], "plugin", HISTORY)[0]
        self.assertEqual(ar.merge(once, "plugin", HISTORY), (once, [], []))

    def test_the_colon_form_counts_as_present(self):
        allow, added, _ = ar.merge(["Bash(orch-a:*)", "Bash(orc-a *)", "Bash(orch-b:*)"], "plugin", HISTORY)
        self.assertEqual(added, [])
        self.assertEqual(allow, ["Bash(orch-a:*)", "Bash(orc-a *)", "Bash(orch-b:*)"])

    def test_a_stale_rule_of_this_group_is_removed(self):
        allow, _, removed = ar.merge(["Bash(orch-old:*)", "Bash(x)", "Bash(orch-old *)"], "plugin", HISTORY)
        self.assertEqual(removed, ["Bash(orch-old:*)", "Bash(orch-old *)"])
        self.assertNotIn("Bash(orch-old *)", allow)
        self.assertIn("Bash(x)", allow)

    def test_another_groups_history_is_never_removed(self):
        allow, _, removed = ar.merge(["Bash(orch-old *)"], "general", HISTORY)
        self.assertEqual(removed, [])
        self.assertIn("Bash(orch-old *)", allow)

    def test_the_shipped_history_has_nothing_stale(self):
        for group in ar.GROUPS:
            self.assertEqual(ar.stale_rules(group), set())


class StatusTests(unittest.TestCase):
    def test_nothing_present_is_not_accepted(self):
        st = ar.status(["Bash(ls)"], "plugin", HISTORY)
        self.assertEqual((st["accepted"], st["seen"], st["latest"]), (False, 0, 2))
        self.assertEqual(st["new"], st["missing"])

    def test_an_earlier_list_reports_only_the_rules_added_since(self):
        st = ar.status(["Bash(orch-a *)", "Bash(orc-a:*)", "Bash(orch-old *)"], "plugin", HISTORY)
        self.assertEqual((st["accepted"], st["seen"]), (True, 1))
        self.assertEqual(st["new"], ["Bash(orch-b *)"])
        self.assertEqual(st["stale"], ["Bash(orch-old *)"])

    def test_a_rule_removed_by_hand_is_missing_but_not_new(self):
        allow = [r for r in ar.merge([], "plugin", HISTORY)[0] if r != "Bash(orc-a *)"]
        st = ar.status(allow, "plugin", HISTORY)
        self.assertEqual((st["seen"], st["new"], st["missing"]), (2, [], ["Bash(orc-a *)"]))

    def test_the_current_full_list_has_nothing_new(self):
        st = ar.status(ar.merge([], "plugin", HISTORY)[0], "plugin", HISTORY)
        self.assertEqual((st["accepted"], st["seen"], st["new"], st["missing"]), (True, 2, [], []))


SKILL = os.path.join(PLUGIN, "skills", "orc-settings", "SKILL.md")


def skill_section(text, heading):
    start = text.index("### " + heading)
    end = text.find("\n### ", start + 1)
    return text[start:end if end != -1 else len(text)]


def first_paragraph_names(section):
    """The backticked names in a section's first paragraph after its heading: the list the person is told."""
    import re
    para = section.split("\n\n")[1]
    return [n for n in re.findall(r"`([^`]+)`", para) if not n.startswith("-")]  # an option is not a command


class SkillListsTests(unittest.TestCase):
    """The skill tells the person what each group allows; it names exactly what the lists hold, so the two cannot
    drift apart."""

    def setUp(self):
        with open(SKILL, encoding="utf-8") as fh:
            self.text = fh.read()

    def test_the_plugin_step_names_every_entry_and_nothing_else(self):
        names = first_paragraph_names(skill_section(self.text, "2. The plugin's commands"))
        named = [n for n in names if not n.startswith("Bash(")]
        self.assertEqual(sorted(named), sorted(ar.PLUGIN_SAFE + ar.PLUGIN_RISKY))

    def test_the_general_step_names_every_read_and_nothing_else(self):
        names = first_paragraph_names(skill_section(self.text, "3. The read-only gh and Paradev list"))
        allowed = names[:names.index("gh api")]  # the names before the "Not listed" ones
        want = ["gh %s" % c for c in ar.GH_READS] + list(ar.PARADEV_NAMES) + list(ar.PARADEV_READS)
        self.assertEqual(sorted(allowed), sorted(want))

    def test_a_drifted_list_fails(self):
        section = skill_section(self.text, "2. The plugin's commands").replace("`skill-diff`, ", "")
        named = [n for n in first_paragraph_names(section) if not n.startswith("Bash(")]
        self.assertNotEqual(sorted(named), sorted(ar.PLUGIN_SAFE + ar.PLUGIN_RISKY))


def classification_problems(commands, safe, risky):
    """One message per command (an `orch-<x>` bin, as `<x>`) not classified exactly once: each is in exactly one of
    `safe` and `risky`, either whole or only through `<x> <subcommand>` entries, and every entry names a command."""
    problems = []
    whole = {}
    split = {}
    for side, entries in (("safe", safe), ("risky", risky)):
        for entry in entries:
            command, _, sub = entry.partition(" ")
            if sub:
                split.setdefault(entry, []).append(side)
            else:
                whole.setdefault(command, []).append(side)
    split_commands = {e.partition(" ")[0] for e in split}
    for command in sorted(set(commands)):
        if command in whole and command in split_commands:
            problems.append("%s is listed whole and by subcommand" % command)
        elif command in whole and len(whole[command]) > 1:
            problems.append("%s is in both safe and risky" % command)
        elif command not in whole and command not in split_commands:
            problems.append("%s is in neither safe nor risky" % command)
    for entry, sides in sorted(split.items()):
        if len(sides) > 1:
            problems.append("%s is in both safe and risky" % entry)
    for entry in sorted(set(whole) | split_commands):
        if entry not in commands:
            problems.append("%s names no command" % entry)
    return problems


def _help_choices(path, *words):
    """The `{a,b,c} ...` subcommand names in a Python bin's usage line, after `words` (a nested level)."""
    import subprocess
    out = subprocess.run([sys.executable, path] + list(words) + ["-h"], capture_output=True, text=True, timeout=30).stdout
    m = re.search(r"\{([a-z,-]+)\}\s+\.\.\.", out)  # a subparser group ends with `...`
    return m.group(1).split(",") if m else []


def bin_subcommands(path):
    """The subcommands a split command's bin accepts, nested ones as `<group> <name>`: a shell bin's
    `busy | wait | run)` case arm, or a Python bin's own usage line (plus the words it answers before it parses)."""
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    m = re.search(r'add_argument\("mode", choices=\(([^)]*)\)', text)  # a bin with one `plan | apply` argument
    if m:
        return sorted(re.findall(r'"([a-z-]+)"', m.group(1)))
    if text.startswith("#!") and "python" in text.splitlines()[0]:
        found = []
        for name in _help_choices(path):
            nested = _help_choices(path, name)
            found += ["%s %s" % (name, n) for n in nested] if nested else [name]
        pre = re.search(r'sys\.argv\[1\] in \(([^)]*)\)', text)  # words handled before the parser is built
        return sorted(found + (re.findall(r'"([a-z-]+)"', pre.group(1)) if pre else []))
    for arm in re.findall(r"((?:[a-z-]+ \| )+[a-z-]+)\)", text):  # the first arm that is not the -h | --help one
        words = arm.split(" | ")
        if not any(w.startswith("-") for w in words):
            return sorted(words)
    return []


class ClassificationGuardTests(unittest.TestCase):
    def test_every_shipped_command_is_classified_once(self):
        self.assertEqual(classification_problems(shipped_bins(), ar.PLUGIN_SAFE, ar.PLUGIN_RISKY), [])

    def test_the_scan_sees_the_commands(self):  # a glob that matched nothing would pass the guard above
        self.assertGreaterEqual(len(shipped_bins()), 20)
        self.assertIn("nx-lane", shipped_bins())
        self.assertIn("close", shipped_bins())

    def test_planted_violations_are_each_reported(self):
        bins = ["a", "b", "c", "d"]
        cases = [
            ((["a", "b", "c"], []), "d"),                  # a command in neither list
            ((["a", "b", "c", "d"], ["d"]), "d"),          # in both
            ((["a", "b", "c", "d", "e"], []), "e"),        # an entry with no command
            ((["a", "b", "c", "d x"], ["d"]), "d"),        # a split command also listed whole
            ((["a", "b", "c", "d x"], ["d x"]), "d x"),    # one subcommand in both
        ]
        for (safe, risky), name in cases:
            problems = classification_problems(bins, safe, risky)
            self.assertEqual(len(problems), 1, (safe, risky, problems))
            self.assertIn(name, problems[0])

    def test_a_split_commands_subcommands_are_exactly_the_bins(self):
        # a subcommand added to a split command's bin is classified before it ships
        split = {}
        for entry in ar.PLUGIN_SAFE + ar.PLUGIN_RISKY:
            command, _, sub = entry.partition(" ")
            if sub:
                split.setdefault(command, []).append(sub)
        self.assertEqual(sorted(split), ["inbox", "lane", "notify", "nx-lane", "questions", "settings-merge"])
        for command, subs in split.items():
            path = glob.glob(os.path.join(PLUGINS, "*", "bin", "orch-" + command))[0]
            self.assertEqual(bin_subcommands(path), sorted(subs), command)

    def test_the_subcommand_reader_sees_a_planted_extra(self):
        with open(glob.glob(os.path.join(PLUGINS, "*", "bin", "orch-nx-lane"))[0], encoding="utf-8") as fh:
            text = fh.read().replace("busy | wait | run | names-nx)", "busy | wait | run | names-nx | exec)", 1)
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix="-orch-nx-lane", delete=False) as fh:
            fh.write(text)
        self.addCleanup(os.remove, fh.name)
        self.assertIn("exec", bin_subcommands(fh.name))

    def test_a_split_command_is_clean(self):
        self.assertEqual(classification_problems(["a", "d"], ["a", "d x"], ["d y"]), [])


if __name__ == "__main__":
    unittest.main()
