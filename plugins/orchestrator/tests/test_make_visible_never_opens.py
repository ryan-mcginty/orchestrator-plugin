"""The adapter never brings the desktop app to the front unasked: `workspaces open` is a deep link that does, so every
text that names it, in the skill, its references, the usage text and the printed messages, gives it to the human as
theirs to run and tells the agent not to run it. A step that says to run it must fail."""
import os
import re
import sys
import types
import unittest
from unittest import mock

import mdtext

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGINS = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(PLUGINS, "orchestrator-paradev", "lib"))
sys.dont_write_bytecode = True
import paradevws
import seatreseat

ADAPTER = os.path.join(PLUGINS, "orchestrator-paradev", "skills", "paradev-adapter")
CREATE = os.path.join(ADAPTER, "references", "create.md")
SKILL = os.path.join(ADAPTER, "SKILL.md")
SEAT_RESEAT = os.path.join(ADAPTER, "references", "seat-reseat.md")
USAGE = os.path.join(PLUGINS, "orchestrator-paradev", "bin", "orch-seat-reseat")

COMMAND = "workspaces open"
OLD_ROW = "| 7 | re-seated, and showing it or the roster write failed | Run the command the line names |"


def blocks(text):
    """The paragraphs, list items and table cells of `text`, each on one line with `**` removed: a rule wrapped across
    lines reads as itself, and a neighbouring item never lends it a word."""
    for chunk in re.split(r"\n\s*\n|\n(?=\s*(?:\d+\.|-|\|)\s)", text):
        chunk = " ".join(chunk.replace("**", "").split())
        if chunk.startswith("|"):
            for cell in chunk.strip("|").split("|"):
                yield cell.strip(), True
        else:
            yield chunk, False


def mentions(text):
    """Every sentence that names the command; in a table, the whole cell."""
    found = []
    for block, cell in blocks(text):
        units = [block] if cell else re.split(r"(?<=[.!?])\s+", block)
        found.extend(unit for unit in units if COMMAND in unit)
    return found


def leaves_it_to_the_human(text):
    return all("human" in unit and "do not run it yourself" in unit for unit in mentions(text))


def exit7_leaves_it_to_the_human(text):
    """The exit-7 texts name no command, so they say who the no-pane-layout line's command belongs to."""
    text = " ".join(text.replace("**", "").split())
    return "no-pane-layout" in text and "human" in text and "not yours" in text


def row7():
    return next(line for line in mdtext.read(SEAT_RESEAT).splitlines() if line.startswith("| 7 |"))


def usage_exit7():
    text = mdtext.read(USAGE)
    start = text.index("\n  7  re-seated")
    return text[start:text.index('"""', start)]


def show_message():
    """What `seatreseat.show` returns for a workspace with no pane layout."""
    ctx = types.SimpleNamespace(workspace="ws-1", successor="term-succ")

    def no_layout(cmd, what, **kwargs):
        raise seatreseat.Stop(1, "superset panes new-tab failed: This workspace has no pane layout in the desktop app")

    with mock.patch.object(seatreseat.paradevws, "json_of", no_layout):
        hand, _pane = seatreseat.show(ctx, {"tabs": [], "sidebar": {"tabs": []}})
    return hand


def roster_message():
    ctx = types.SimpleNamespace(roster_set=lambda *f: False, roster_cmd=lambda *f: ["orch-roster", "set", "x"] + list(f))
    return seatreseat.write_row(ctx, "terminal=term-succ")


class TextsNeverOpen(unittest.TestCase):
    def test_every_mention_leaves_the_command_to_the_human(self):
        for path in (CREATE, SKILL, SEAT_RESEAT, USAGE):
            self.assertTrue(leaves_it_to_the_human(mdtext.read(path)), [path, mentions(mdtext.read(path))])

    def test_the_texts_that_give_the_command_do_mention_it(self):
        for path in (CREATE, SKILL, USAGE):
            self.assertTrue(mentions(mdtext.read(path)), path)

    def test_the_printed_messages_leave_it_to_the_human(self):
        for message in (show_message(), paradevws.no_layout_text("ws-1", "term-1")):
            self.assertTrue(mentions(message), message)
            self.assertTrue(leaves_it_to_the_human(message), message)

    def test_a_joined_exit_7_line_leaves_it_to_the_human(self):
        line = "re-seated x on term-succ, but %s" % "; and ".join((roster_message(), show_message()))
        self.assertTrue(mentions(line), line)
        self.assertTrue(leaves_it_to_the_human(line), line)

    def test_a_step_that_says_to_run_it_fails(self):
        planted = mdtext.read(CREATE) + "\n\n5. Run `superset workspaces open <id> --local`, then list the panes.\n"
        self.assertFalse(leaves_it_to_the_human(planted))
        cell = "| Show a terminal | run `superset workspaces open <id> --local` | the human is told |\n"
        self.assertFalse(leaves_it_to_the_human(cell))


class Exit7TextsNeverRunIt(unittest.TestCase):
    def test_the_table_row_and_the_usage_exit_code(self):
        for text in (row7(), usage_exit7()):
            self.assertTrue(exit7_leaves_it_to_the_human(text), text)

    def test_the_old_row_fails(self):
        self.assertFalse(exit7_leaves_it_to_the_human(OLD_ROW))


if __name__ == "__main__":
    unittest.main()
