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

from orchlib import allowrules as ar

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

    def test_resume_pointer_asks(self):
        # `set` points the next session of a project at a file and tells it to continue from it
        self.assertIn("resume-pointer", ar.PLUGIN_RISKY)
        self.assertFalse([r for r in ar.rules("plugin") + ar.rules("general") if "resume-pointer" in r])

    def test_no_risky_entry_and_no_wildcard_name_is_ever_a_rule(self):
        rules = ar.rules("plugin") + ar.rules("general")
        for entry in ar.PLUGIN_RISKY:
            for name in ("orch-", "orc-"):
                self.assertFalse([r for r in rules if r.startswith("Bash(%s%s" % (name, entry))
                                  and (r[len("Bash(%s%s" % (name, entry))] in " )")], entry)
        for rule in rules:
            self.assertTrue(rule.startswith("Bash(") and rule.endswith(" *)"), rule)
            self.assertNotIn("*", rule[:-3], rule)  # in an allow rule the trailing ` *` is the only wildcard; the
            # ask rules (AskRuleTests) carry wildcards inside the pattern by design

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

    def test_the_shipped_history_drops_only_resume_pointer_and_whole_migrate(self):
        self.assertEqual(ar.stale_rules("plugin"), {"Bash(orch-resume-pointer *)", "Bash(orc-resume-pointer *)",
                                                    "Bash(orch-migrate *)", "Bash(orc-migrate *)"})
        self.assertEqual(ar.stale_rules("plugin", key="ask"), set())
        self.assertEqual(ar.stale_rules("general"), set())
        self.assertEqual(ar.stale_rules("general", key="ask"), set())

    def test_a_re_run_removes_an_applied_resume_pointer_rule(self):
        allow, _, removed = ar.merge(["Bash(orch-resume-pointer *)", "Bash(orc-resume-pointer:*)"], "plugin")
        self.assertEqual(removed, ["Bash(orch-resume-pointer *)", "Bash(orc-resume-pointer:*)"])
        self.assertFalse([r for r in allow if "resume-pointer" in r])

    def test_migrate_list_stays_and_keep_asks(self):
        # `keep` and `unkeep` write the record that ends or restores a notice; `list` only reads it
        allow, added, removed = ar.merge(["Bash(orch-migrate *)", "Bash(orc-migrate:*)"], "plugin")
        self.assertEqual(removed, ["Bash(orch-migrate *)", "Bash(orc-migrate:*)"])
        self.assertIn("Bash(orch-migrate list *)", added)
        self.assertIn("Bash(orc-migrate list *)", added)
        self.assertFalse([r for r in allow if r.startswith(("Bash(orch-migrate k", "Bash(orc-migrate k",
                                                              "Bash(orch-migrate u", "Bash(orc-migrate u",
                                                              "Bash(orch-migrate *", "Bash(orc-migrate *"))])


ASK_HISTORY = {"general": [(1, ["Bash(gh pr view *)"]),
                           (2, ["Bash(gh pr view *)"], ["Bash(gh pr view */*/*)", "Bash(gh pr view *old*)"]),
                           (3, ["Bash(gh pr view *)"], ["Bash(gh pr view */*/*)", "Bash(gh pr view *git@*)"])]}


class AskRuleTests(unittest.TestCase):
    def test_a_two_element_entry_has_no_ask_rules(self):
        self.assertEqual(ar.rules("plugin", HISTORY, key="ask"), [])
        self.assertEqual(ar.rules("general", HISTORY, key="ask"), [])

    def test_an_unknown_key_is_refused(self):
        with self.assertRaises(ValueError):
            ar.rules("general", key="deny")

    def test_ask_rules_merge_and_their_stale_ones_go(self):
        ask, added, removed = ar.merge(["Bash(rm *)", "Bash(gh pr view *old*)"], "general", ASK_HISTORY, key="ask")
        self.assertEqual(ask, ["Bash(rm *)", "Bash(gh pr view */*/*)", "Bash(gh pr view *git@*)"])
        self.assertEqual((added, removed), (["Bash(gh pr view */*/*)", "Bash(gh pr view *git@*)"],
                                            ["Bash(gh pr view *old*)"]))
        self.assertEqual(ar.merge(ask, "general", ASK_HISTORY, key="ask"), (ask, [], []))

    def test_status_reports_missing_and_stale_ask_rules(self):
        st = ar.status(["Bash(gh pr view *)"], "general", ASK_HISTORY, ask=["Bash(gh pr view *old*)"])
        self.assertEqual((st["accepted"], st["missing"], st["new"]), (True, [], []))
        self.assertEqual(st["ask_missing"], ["Bash(gh pr view */*/*)", "Bash(gh pr view *git@*)"])
        self.assertEqual(st["ask_stale"], ["Bash(gh pr view *old*)"])

    def test_every_gh_read_has_each_host_shape_and_nothing_else_asks(self):
        ask = ar.rules("general", key="ask")
        self.assertEqual(sorted(ask), sorted("Bash(gh %s %s)" % (c, s) for c in ar.GH_READS for s in ar.GH_HOST_SHAPES))
        self.assertEqual(ar.rules("plugin", key="ask"), [])


def matches(rule, command):
    """A model of Claude Code's Bash rule match, as its permissions page states it: "A `*` in a Bash rule matches any
    text, including spaces", over the whole command text. It is not Claude Code: the evidence that the shipped shapes
    ask is the probe in docs/platform-notes.md § gh reads and other hosts. This model pins the shapes against the forms
    gh was seen to send elsewhere, and the forms that must stay allowed."""
    pattern = rule[len("Bash("):-1]
    return re.fullmatch(".*".join(re.escape(part) for part in pattern.split("*")), command, re.S) is not None


# The host and a PR URL are built apart from `git@` and `pull/`, so no line of this file reads as an address or a PR
# link to the leak check.
H = "h.invalid"
PR = "https://%s/o/r/pull/%d" % (H, 1)
# gh 2.106.1 sent a call to the named host for each of these (docs/platform-notes.md § gh reads and other hosts).
FOREIGN = ["gh pr view 1 -R h.invalid/o/r", "gh pr view 1 --repo=h.invalid/o/r", "gh pr view 1 -Rh.invalid/o/r",
           "gh pr view 1 -cR h.invalid/o/r", "gh pr view 1 -R https://h.invalid/o/r",
           "gh pr view 1 -R ssh://git@" + H + "/o/r", "gh pr view 1 -R git@" + H + ":o/r",
           "gh pr view " + PR, "gh pr checks " + PR,
           "gh pr diff " + PR, "gh issue view https://h.invalid/o/r/issues/1",
           "gh issue view 1 -R h.invalid/o/r", "gh run view 1 -R h.invalid/o/r", "gh repo view h.invalid/o/r",
           "gh repo view git@" + H + ":o/r", "gh repo view https://h.invalid/o/r", "gh pr list -R h.invalid/o/r",
           "gh pr status -R h.invalid/o/r", "gh run list -R h.invalid/o/r", "gh issue list -R h.invalid/o/r",
           "gh pr view 1 -R $REPO", "gh pr view 1 -R \"${REPO}\"", "gh pr view 1 -R `cat f`",
           "gh pr view 1 -R $(cat f)",
           # quoting splits the word `git@` in the text while the shell hands gh `git@<host>:o/r`
           "gh pr view 1 -R gi\"\"t@" + H + ":o/r", "gh pr view 1 -R git\\@" + H + ":o/r",
           "gh pr view 1 -R 'git'@" + H + ":o/r", "gh repo view g'i't@" + H + ":o/r"]
# ... and to the default host for these, which stay pre-allowed.
DEFAULT = ["gh pr view 1 --repo o/r", "gh pr view 1 -R h.invalid/o", "gh pr list --author @me",
           "gh repo view o/r", "gh pr checks 12 --repo o/r --json name"]


class HostShapeTests(unittest.TestCase):
    def ask_hit(self, command, ask):
        return [r for r in ask if matches(r, command)]

    def test_every_form_that_reaches_another_host_asks(self):
        allow, ask = ar.rules("general"), ar.rules("general", key="ask")
        for command in FOREIGN:
            self.assertTrue([r for r in allow if matches(r, command)], command)  # the allow rule alone would let it run
            self.assertTrue(self.ask_hit(command, ask), command)

    def test_the_default_host_forms_stay_allowed(self):
        allow, ask = ar.rules("general"), ar.rules("general", key="ask")
        for command in DEFAULT:
            self.assertTrue([r for r in allow if matches(r, command)], command)
            self.assertEqual(self.ask_hit(command, ask), [], command)

    def test_a_dropped_shape_leaves_a_form_unasked(self):
        ask = [r for r in ar.rules("general", key="ask") if not r.endswith(" *@*:*/*)")]
        self.assertEqual(self.ask_hit("gh pr view 1 -R 'git'@h.invalid:o/r", ask), [])

    def test_no_ask_rule_ends_in_the_prefix_form(self):
        # Claude Code reads a trailing `:*` as the prefix form: `Bash(gh pr view *@*:*)` asked for no quoted scp form
        self.assertEqual(prefix_form_rules(ar.rules("general", key="ask")), [])
        self.assertEqual(prefix_form_rules(["Bash(gh pr view *@*:*)", "Bash(gh pr view */*/*)"]),
                         ["Bash(gh pr view *@*:*)"])


def prefix_form_rules(rules):
    """The rules among `rules` that end in `:*)`, which Claude Code matches as a prefix, not as a pattern."""
    return [r for r in rules if r.endswith(":*)")]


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

    def test_the_shipped_full_lists_have_nothing_to_offer(self):
        # A version that adds no allow rule (plugin v2 only drops one, general v2 only adds ask rules) leaves `seen`
        # below `latest` for good, so only the five lists below say whether a re-run changes anything.
        for group in ar.GROUPS:
            with self.subTest(group=group):
                allow = ar.merge([], group)[0]
                ask = ar.merge([], group, key="ask")[0]
                st = ar.status(allow, group, ask=ask)
                self.assertTrue(st["accepted"])
                for key in ("new", "missing", "stale", "ask_missing", "ask_stale"):
                    self.assertEqual(st[key], [], key)
                # plugin v2 introduces `migrate list`; general v2 introduces no allow rule
                self.assertEqual((st["seen"], st["latest"]), (2 if group == "plugin" else 1, 2))
        # control: the general allow list alone still has its ask rules to offer
        self.assertEqual(len(ar.status(ar.merge([], "general")[0], "general")["ask_missing"]), 40)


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

    def test_the_plugin_step_puts_each_entry_on_its_side(self):
        para = skill_section(self.text, "2. The plugin's commands").split("\n\n")[1]
        allowed, _, asking = para.partition("They keep asking")
        names = lambda text: [n for n in re.findall(r"`([^`]+)`", text) if not n.startswith(("-", "Bash("))]
        self.assertEqual(sorted(names(allowed)), sorted(ar.PLUGIN_SAFE))
        self.assertEqual(sorted(names(asking)), sorted(ar.PLUGIN_RISKY))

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
    m = re.search(r'add_argument\("(?:mode|verb)", choices=\(([^)]*)\)', text)  # one `plan | apply` argument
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
        self.assertEqual(sorted(split), ["inbox", "lane", "migrate", "notify", "nx-lane", "questions", "settings-merge"])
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
