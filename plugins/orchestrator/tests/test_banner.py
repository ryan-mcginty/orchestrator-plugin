"""Tests for the startup banner lib: the art file, the message the hook shows, and the one-shot flag `orch-boot`
arms and the banner hook takes."""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
ROOT = os.path.dirname(os.path.dirname(PLUGIN))
sys.path.insert(0, os.path.join(PLUGIN, "lib"))

from orchlib import banner

SID = "11111111-2222-3333-4444-555555555555"
HOOK = os.path.join(PLUGIN, "hooks", "banner.py")
GATE = os.path.join(PLUGIN, "hooks", "gate.sh")


def readme_art(path):
    """The README's first fenced block, which must be the war-chief: its lines joined with a final newline."""
    with open(path, encoding="utf-8") as fh:
        lines = fh.read().split("\n")
    start = next(i for i, line in enumerate(lines) if line.startswith("```"))
    end = next(i for i in range(start + 1, len(lines)) if lines[i].startswith("```"))
    return "\n".join(lines[start + 1:end]) + "\n", start


class ArtTests(unittest.TestCase):
    def test_art_shape(self):
        lines = banner.art().split("\n")
        self.assertEqual(len(lines), 16)
        self.assertEqual(max(len(line) for line in lines), 35)
        self.assertLessEqual(max(len(line) for line in lines), banner.WIDTH)
        self.assertEqual([line for line in lines if line != line.rstrip()], [])
        self.assertEqual(lines[0], "     (\\           /)")
        self.assertEqual(lines[-1], "       (___) (___)")

    def test_readme_opens_with_the_same_art(self):
        art, start = readme_art(os.path.join(ROOT, "README.md"))
        with open(banner.ART, encoding="utf-8") as fh:
            self.assertEqual(art, fh.read())
        self.assertEqual(start, 0, "the art is the README's first block")

    def test_readme_compare_catches_a_changed_byte(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as fh:
            text = fh.read()
        planted = os.path.join(tmp, "README.md")
        with open(planted, "w", encoding="utf-8") as fh:
            fh.write(text.replace("(___) (___)", "(___)  (___)", 1))
        with open(banner.ART, encoding="utf-8") as fh:
            self.assertNotEqual(readme_art(planted)[0], fh.read())


class MessageTests(unittest.TestCase):
    def test_message_starts_on_its_own_line_and_holds_the_art(self):
        # Claude Code draws the first line after "<event> says: " and indents the rest by 5 (docs/platform-notes.md
        # § Hook messages on screen): a leading newline keeps every art row aligned.
        text = banner.message(None)
        self.assertEqual(text, "\n" + banner.art())

    def test_status_goes_under_the_art(self):
        text = banner.message("orchestrator v3.6.0 · 2 seats")
        self.assertEqual(text, "\n" + banner.art() + "\norchestrator v3.6.0 · 2 seats")

    def test_a_long_status_is_cut_to_the_width(self):
        last = banner.message("x" * 60).split("\n")[-1]
        self.assertEqual(len(last), banner.WIDTH)
        self.assertTrue(last.endswith("…"))

    def test_a_multi_line_status_keeps_its_first_line(self):
        self.assertEqual(banner.message("one\ntwo").split("\n")[-1], "one")

    def test_status_line(self):
        self.assertEqual(banner.status_line("3.6.0", 1), "orchestrator v3.6.0 · 1 seat")
        self.assertEqual(banner.status_line("3.6.0", 0), "orchestrator v3.6.0 · 0 seats")
        self.assertEqual(banner.status_line(None, 2), "orchestrator · 2 seats")
        self.assertLessEqual(len(banner.status_line("3.6.0", 99)), banner.WIDTH)

    def test_version_reads_the_manifest(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        good = os.path.join(tmp, "good.json")
        with open(good, "w") as fh:
            fh.write('{"name": "orchestrator", "version": "9.8.7"}')
        bad = os.path.join(tmp, "bad.json")
        with open(bad, "w") as fh:
            fh.write('{"version": 3}')
        self.assertEqual(banner.version(good), "9.8.7")
        self.assertIsNone(banner.version(bad))
        self.assertIsNone(banner.version(os.path.join(tmp, "missing.json")))


class FlagTests(unittest.TestCase):
    def setUp(self):
        self.data = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.data, True)

    def flag(self, sid=SID):
        return os.path.join(self.data, banner.DIR, sid)

    def test_arm_then_take_once(self):
        self.assertIsNone(banner.arm(self.data, SID, "orchestrator v3.6.0 · 2 seats"))
        self.assertEqual(stat.S_IMODE(os.stat(self.flag()).st_mode), 0o600)
        self.assertEqual(banner.take(self.data, SID), banner.message("orchestrator v3.6.0 · 2 seats"))
        self.assertFalse(os.path.exists(self.flag()))
        self.assertIsNone(banner.take(self.data, SID))

    def test_arm_without_status_shows_the_art_alone(self):
        self.assertIsNone(banner.arm(self.data, SID, None))
        self.assertEqual(banner.take(self.data, SID), banner.message(None))

    def test_take_with_nothing_armed(self):
        self.assertIsNone(banner.take(self.data, SID))

    def test_bad_session_ids_write_nothing(self):
        for sid in ("", "../x", "a/b", "x" * 65, None):
            with self.subTest(sid=sid):
                self.assertEqual(banner.arm(self.data, sid, "s"), "bad session id")
                self.assertIsNone(banner.take(self.data, sid))
        self.assertFalse(os.path.exists(os.path.join(self.data, banner.DIR)) and
                         os.listdir(os.path.join(self.data, banner.DIR)))

    def test_an_unusable_dir_is_a_reason_not_an_exception(self):
        with open(os.path.join(self.data, banner.DIR), "w") as fh:
            fh.write("a file where the folder goes")
        reason = banner.arm(self.data, SID, "s")
        self.assertIsInstance(reason, str)
        self.assertIsNone(banner.take(self.data, SID))

    def test_a_symlinked_flag_is_not_followed(self):
        os.makedirs(os.path.join(self.data, banner.DIR), mode=0o700)
        target = os.path.join(self.data, "elsewhere")
        with open(target, "w") as fh:
            fh.write("secret")
        os.symlink(target, self.flag())
        self.assertIsNone(banner.take(self.data, SID))
        self.assertFalse(os.path.lexists(self.flag()))
        with open(target) as fh:
            self.assertEqual(fh.read(), "secret")

    def test_a_folder_at_the_flags_name_is_removed_unread(self):
        # The gate starts Python while anything exists at the flag's name, so an entry that is not a flag must go.
        os.makedirs(self.flag(), mode=0o700)
        self.assertIsNone(banner.take(self.data, SID))
        self.assertFalse(os.path.exists(self.flag()))

    def test_a_fifo_at_the_flags_name_neither_blocks_nor_stays(self):
        os.makedirs(os.path.dirname(self.flag()), mode=0o700)
        os.mkfifo(self.flag(), 0o600)
        self.assertIsNone(banner.take(self.data, SID))  # a blocking open would hang here, with no writer
        self.assertFalse(os.path.lexists(self.flag()))

    def test_a_stale_flag_is_dropped_unseen(self):
        banner.arm(self.data, SID, "s")
        then = os.stat(self.flag()).st_mtime
        self.assertIsNone(banner.take(self.data, SID, now=then + banner.FRESH_SECONDS + 1))
        self.assertFalse(os.path.exists(self.flag()))
        banner.arm(self.data, SID, "s")  # control: the same flag inside the window shows
        self.assertEqual(banner.take(self.data, SID, now=os.stat(self.flag()).st_mtime + banner.FRESH_SECONDS),
                         banner.message("s"))

    def test_a_take_that_loses_the_race_shows_nothing(self):
        # Two hooks of one call can both open the flag; only the one whose unlink succeeds shows the banner.
        banner.arm(self.data, SID, "s")
        with mock.patch.object(banner.os, "unlink", side_effect=FileNotFoundError(2, "gone")):
            self.assertIsNone(banner.take(self.data, SID))
        self.assertEqual(banner.take(self.data, SID), banner.message("s"))  # control: the winner shows it

    def test_no_data_dir(self):
        self.assertEqual(banner.arm(None, SID, "s"), "no plugin data dir")
        self.assertIsNone(banner.take(None, SID))


class HookTests(unittest.TestCase):
    """`hooks/banner.py` run as a subprocess with the PostToolUse payload Claude Code sends for a Bash call."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.data = os.path.join(self.tmp, "data")
        self.env = {"PATH": os.environ["PATH"], "HOME": self.tmp, "CLAUDE_PLUGIN_DATA": self.data,
                    "CLAUDE_CODE_SESSION_ID": SID}

    def run_hook(self, payload, argv=None, env=None):
        stdin = payload if isinstance(payload, str) else json.dumps(payload)
        proc = subprocess.run(argv or [sys.executable, HOOK], input=stdin, capture_output=True, text=True,
                              env=env or self.env, timeout=30)
        self.assertEqual((proc.returncode, proc.stderr), (0, ""))
        return proc.stdout

    def payload(self, **extra):
        out = {"session_id": SID, "hook_event_name": "PostToolUse", "tool_name": "Bash",
               "tool_input": {"command": "orch-boot --dir x --name y --live-seats 2"}}
        out.update(extra)
        return out

    def test_shows_the_armed_banner_once(self):
        banner.arm(self.data, SID, "orchestrator v3.6.0 · 2 seats")
        out = self.run_hook(self.payload())
        self.assertEqual(json.loads(out), {"systemMessage": banner.message("orchestrator v3.6.0 · 2 seats")})
        self.assertFalse(os.path.exists(os.path.join(self.data, banner.DIR, SID)))
        self.assertEqual(self.run_hook(self.payload()), "")

    def test_shows_it_after_a_failed_call_too(self):
        banner.arm(self.data, SID, None)
        out = self.run_hook(self.payload(hook_event_name="PostToolUseFailure"))
        self.assertEqual(json.loads(out), {"systemMessage": banner.message(None)})

    def test_a_subagent_call_leaves_the_flag(self):
        banner.arm(self.data, SID, "s")
        self.assertEqual(self.run_hook(self.payload(agent_id="a1")), "")
        self.assertTrue(os.path.exists(os.path.join(self.data, banner.DIR, SID)))
        self.assertIn("systemMessage", self.run_hook(self.payload(agent_id=None)))  # control: a null id is the main

    def test_another_sessions_flag_is_not_shown(self):
        banner.arm(self.data, "aaaaaaaa-2222-3333-4444-555555555555", "s")
        self.assertEqual(self.run_hook(self.payload()), "")

    def test_nothing_armed_prints_nothing(self):
        self.assertEqual(self.run_hook(self.payload()), "")

    def test_through_the_gate(self):
        # The registered form: `sh gate.sh banner banner.py`. The gate starts the hook only while the flag exists.
        argv = ["sh", GATE, "banner", HOOK]
        self.assertEqual(self.run_hook(self.payload(), argv=argv), "")
        banner.arm(self.data, SID, "s")
        self.assertEqual(json.loads(self.run_hook(self.payload(), argv=argv)), {"systemMessage": banner.message("s")})


if __name__ == "__main__":
    unittest.main()
