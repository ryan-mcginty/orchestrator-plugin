"""Skill text for launching a seat: the effort chosen at launch and the `worktree=` a created seat's row carries. Each
rule is a phrase a skill or reference must hold, matched with its whitespace collapsed; a copy with the phrase removed
must be reported, so each rule is checked against a planted violation too."""
import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGINS = os.path.dirname(os.path.dirname(HERE))

ORCH = os.path.join(PLUGINS, "orchestrator", "skills", "orchestrator", "SKILL.md")
ADAPTER = os.path.join(PLUGINS, "orchestrator-paradev", "skills", "paradev-adapter", "references")
CREATE = os.path.join(ADAPTER, "create.md")
RESEAT = os.path.join(ADAPTER, "reseat.md")
SEAT_RESEAT = os.path.join(ADAPTER, "seat-reseat.md")
SELF_RESEAT = os.path.join(PLUGINS, "orchestrator-paradev", "skills", "orchestrator-reseat", "SKILL.md")

# (file, why, the phrase, whitespace collapsed). The `worktree=` rule is what lets `orch-cache-ttl --dir --seat` find a
# created seat's folder: without it on the row, the command exits 2 unless given --path.
RULES = (
    (CREATE, "the terminal write also records the worktree",
     "orch-roster set <name> terminal=<id> workspace=<id> worktree=<new worktree>"),
    (CREATE, "the worktree path comes from workspaces get",
     "`worktreePath` in `superset workspaces get <workspace.id> --local --json`"),
    (CREATE, "worktree= goes in the same write as terminal=", "It goes in the same write as `terminal=`, never before"),
    (CREATE, "the create passes the chosen effort", "--model <a model name the launcher accepts> [--effort <level>]"),
    (RESEAT, "the by-hand re-seat passes the effort", "[--effort <level>] --prompt"),
    (RESEAT, "no in-session effort switch", "Never send `/model` or `/effort` into a session:"),
    (SEAT_RESEAT, "orch-seat-reseat takes --effort", "[--effort <level>]"),
    (SEAT_RESEAT, "the effort read-back line is named", "`effort read-back:`"),
    (SELF_RESEAT, "orch-reseat takes --effort", "[--effort <level>] --prompt-file"),
    (ORCH, "the seat table has an Effort column", "| The next stretch | Tier | Effort |"),
    (ORCH, "the waiting row", "| Only waiting and relaying:"),
    (ORCH, "the seat's effort is chosen at launch", "A seat's effort is chosen at its launch, like its model."),
    (ORCH, "an effort change is a re-seat", "A change of effort is a re-seat,"),
    (ORCH, "never /effort into a seat", "Never send `/effort` to a seat:"),
    (ORCH, "the dispatch names the effort", "its effort when the policy has an `effort-tiers` line"),
)


def collapse(text):
    return re.sub(r"\s+", " ", text)


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def missing(texts):
    """The `why` of every rule whose phrase is not in its file's text (`texts`: path -> text)."""
    return [why for path, why, phrase in RULES if collapse(phrase) not in collapse(texts[path])]


class SeatLaunchTextTests(unittest.TestCase):
    def setUp(self):
        self.texts = {path: read(path) for path in {rule[0] for rule in RULES}}

    def test_every_rule_is_in_its_file(self):
        self.assertEqual(missing(self.texts), [])

    def test_each_rule_removed_is_reported(self):
        for path, why, phrase in RULES:
            with self.subTest(why):
                planted = dict(self.texts)
                planted[path] = collapse(planted[path]).replace(collapse(phrase), "")
                self.assertIn(why, missing(planted))


if __name__ == "__main__":
    unittest.main()
