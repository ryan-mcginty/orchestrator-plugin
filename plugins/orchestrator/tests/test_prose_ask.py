"""Tests for the prose-ask detector (`lib/orchlib/proseask.py`): units, families, clause exclusions, excusals and the
six gates. The fixtures are generic paraphrases; no real sentence is tracked."""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PLUGIN, "lib"))

from orchlib import config, proseask, sessionstate

FIX = os.path.join(HERE, "fixtures", "prose_ask")


def lines(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as fh:
        return [ln.rstrip("\n") for ln in fh if ln.strip() and not ln.startswith("#")]


def opened(*pairs, **extra):
    """Open-question rows as `questions._list` returns them: (header, text) pairs."""
    rows = []
    for i, (header, text) in enumerate(pairs):
        rows.append({"id": "q-20261207T000000.00000%dZ-1-abcd" % i, "created": "2026-12-07T00:00:0%dZ" % i,
                     "context": extra.get("context"),
                     "question": {"header": header, "question": text,
                                  "options": [{"label": "Yes", "description": "go ahead"}]}})
    return proseask.open_questions(rows)


class FixtureCase(unittest.TestCase):
    def test_every_ask_line_is_flagged(self):
        for line in lines("asks.txt"):
            self.assertTrue(proseask.detect(line), line)

    def test_no_not_ask_line_is_flagged(self):
        for line in lines("not_asks.txt"):
            self.assertEqual(proseask.detect(line), [], line)


class ClauseCase(unittest.TestCase):
    def test_negation_in_another_clause_does_not_hide_the_ask(self):
        text = "CI is not green on the old head, but PR 5 is now waiting for your approval."
        self.assertTrue(proseask.detect(text))

    def test_negation_before_the_match_in_its_clause_hides_it(self):
        self.assertEqual(proseask.detect("Nothing is waiting on you."), [])

    def test_version_does_not_split_the_unit(self):
        units = proseask.units("The installer is at v2.1.337 and is still waiting for your approval. Next one.")
        self.assertEqual(len(units), 2)
        self.assertIn("v2.1.337", units[0])

    def test_id_does_not_split_the_unit(self):
        units = proseask.units("See q-20261123T210603.381981Z-84646-66795acf for the design. Next one.")
        self.assertEqual(len(units), 2)

    def test_label_with_list_is_one_unit(self):
        units = proseask.units("**Waiting on you:**\n- Merge PR 33\n- Look at the layout\n\nDone.")
        self.assertEqual(units[0].count("Merge PR 33") + units[0].count("Look at the layout"), 2)
        self.assertEqual(len(units), 2)
        self.assertTrue(proseask.detect("**Waiting on you:**\n- Merge PR 33\n- Look at the layout\n"))

    def test_fenced_code_and_quoted_lines_are_ignored(self):
        self.assertEqual(proseask.detect("```\nplease approve the design\n```\n> waiting on your approval\nDone."), [])


class ExcusalCase(unittest.TestCase):
    def test_header_names_an_open_question(self):
        qs = opened(("Release notes", "Which wording?"))
        self.assertEqual(proseask.excused("The release notes design is waiting on your approval.", qs), "header")

    def test_header_is_case_insensitive(self):
        qs = opened(("Release Notes", "Which wording?"))
        self.assertEqual(proseask.excused("the release notes design is waiting on your approval.", qs), "header")

    def test_id_excuses(self):
        qs = opened(("Pick", "Which one?"))
        unit = "Waiting on your answer to %s." % qs[0]["id"]
        self.assertEqual(proseask.excused(unit, qs), "id")

    def test_mirror_of_the_question_text_excuses_by_overlap(self):
        qs = opened(("Q1", "Should the retention window be fourteen days or thirty days for the log?"))
        unit = "Waiting on you: should the retention window be fourteen days or thirty days?"
        self.assertEqual(proseask.excused(unit, qs), "overlap")

    def test_the_word_question_alone_excuses_nothing(self):
        qs = opened(("Pick", "Which one?"), ("Other", "Which two?"))
        self.assertIsNone(proseask.excused("One question for you: should I merge PR 38?", qs))

    def test_count_equal_to_open_count_excuses(self):
        qs = opened(("Pick", "Which one?"), ("Other", "Which two?"))
        self.assertEqual(proseask.excused("Still waiting on you: the 2 questions in the list.", qs), "generic-count")
        self.assertIsNone(proseask.excused("Still waiting on you: the 3 questions in the list.", qs))

    def test_orch_questions_command_excuses_when_something_is_open(self):
        qs = opened(("Pick", "Which one?"))
        self.assertEqual(proseask.excused("Waiting on you, see /orch-questions.", qs), "generic-cmd")
        self.assertIsNone(proseask.excused("Waiting on you, see /orch-questions.", []))

    def test_short_header_is_not_a_match(self):
        qs = opened(("PR", "Which one?"))
        self.assertIsNone(proseask.excused("The design is waiting on your approval.", qs))


class GateCase(unittest.TestCase):
    ASK = "The release design is still waiting for your approval."

    def test_zero_open_fires_A_and_B(self):
        g = proseask.gates(self.ASK, [], filed=False)
        self.assertTrue(g["A"] and g["B"] and g["B2"])

    def test_open_unrelated_question_fires_B_not_A(self):
        g = proseask.gates(self.ASK, opened(("Pick", "Which colour?")), filed=False)
        self.assertFalse(g["A"])
        self.assertTrue(g["B"])

    def test_excused_ask_fires_nothing(self):
        g = proseask.gates(self.ASK, opened(("Release design", "Approve?")), filed=False)
        self.assertEqual([k for k, v in g.items() if v], [])

    def test_filed_this_turn_clears_B2_only(self):
        g = proseask.gates(self.ASK, [], filed=True)
        self.assertTrue(g["B"])
        self.assertFalse(g["B2"])

    def test_unknown_filed_gives_null_B2(self):
        g = proseask.gates(self.ASK, [], filed=None)
        self.assertTrue(g["B"])
        self.assertIsNone(g["B2"])
        self.assertIsNone(g["B2q"])

    def test_anyq_unit_fires_only_the_q_gates(self):
        g = proseask.gates("Does this layout look right to you?", [], filed=False)
        self.assertFalse(g["A"] or g["B"] or g["B2"])
        self.assertTrue(g["Aq"] and g["Bq"] and g["B2q"])

    def test_plain_report_fires_nothing(self):
        g = proseask.gates("All checks are green and the slice is merged.", [], filed=False)
        self.assertFalse(any(v for v in g.values()))


class LineCase(unittest.TestCase):
    def test_fire_line_cuts_unit_and_headers_and_keeps_nothing_else(self):
        rows = [{"id": "q-1", "created": "2026-12-07T00:00:00Z",
                 "question": {"header": "h" * 90, "question": "Which?", "options": []}} for _ in range(6)]
        text = "Intro. " + "The design is waiting on your approval " + "word " * 100 + "now."
        line = proseask.fire_line(text, proseask.open_questions(rows), False, 0, "s")
        self.assertEqual(sorted(line), ["family", "gates", "n_open", "open", "session", "t", "unit"])
        self.assertLessEqual(len(line["unit"]), 200)
        self.assertEqual(len(line["open"]), 4)
        self.assertTrue(all(len(h) <= 60 for h in line["open"]))
        self.assertEqual(line["n_open"], 6)

    def test_no_gate_no_line(self):
        self.assertIsNone(proseask.fire_line("All green.", [], False, 0, "s"))


class ConfigCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def manifest(self, body):
        self.count = getattr(self, "count", 0) + 1
        path = os.path.join(self.tmp.name, "plugin%d.json" % self.count)
        with open(path, "w") as fh:
            fh.write(body)
        return path

    def test_option_beats_manifest_and_manifest_beats_nothing(self):
        on = self.manifest(json.dumps({"userConfig": {"prose_ask_check": {"default": True}}}))
        off = self.manifest(json.dumps({"userConfig": {"prose_ask_check": {"default": False}}}))
        self.assertTrue(config.prose_ask_enabled({}, on))
        self.assertFalse(config.prose_ask_enabled({}, off))
        self.assertFalse(config.prose_ask_enabled({config.PROSE_ASK_VAR: "false"}, on))
        self.assertTrue(config.prose_ask_enabled({config.PROSE_ASK_VAR: "true"}, off))

    def test_an_unreadable_manifest_leaves_the_default_on(self):
        self.assertTrue(config.prose_ask_enabled({}, self.manifest("not json")))
        self.assertTrue(config.prose_ask_enabled({}, os.path.join(self.tmp.name, "missing.json")))

    def test_prompt_at_reads_the_state_file_and_refuses_an_unsafe_id(self):
        os.makedirs(sessionstate.sessions_dir(self.tmp.name))
        with open(os.path.join(sessionstate.sessions_dir(self.tmp.name), "s-1.json"), "w") as fh:
            json.dump({"prompt_at": "2026-12-07T01:02:03Z"}, fh)
        self.assertEqual(sessionstate.prompt_at(self.tmp.name, "s-1"), "2026-12-07T01:02:03Z")
        self.assertIsNone(sessionstate.prompt_at(self.tmp.name, "s-2"))
        self.assertIsNone(sessionstate.prompt_at(self.tmp.name, "../s-1"))
        self.assertIsNone(sessionstate.prompt_at(self.tmp.name, None))


if __name__ == "__main__":
    unittest.main()
