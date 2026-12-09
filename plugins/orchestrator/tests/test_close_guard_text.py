"""No skill or reference under plugins/ tells an agent to run a raw `superset panes|terminals close` or
`superset workspaces archive`: closing goes through `orch-close`. The allow-list is the one place a raw command is
the point (the partner-run block of archive.md, and the adapter's table naming the raw command as the thing not to
do). A copy of a skill file with one raw line planted must fail the same scan."""
import os
import re
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGINS = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(PLUGINS, "orchestrator-paradev", "lib"))
sys.dont_write_bytecode = True
import closeverbs  # noqa: E402  (the hook's detector: after the sys.path line above)

RAW = re.compile(r"superset\s+(panes|terminals)\s+close|(?:superset\s+)?workspaces\s+archive")
SPAN = re.compile(r"`([^`]+)`")
# (path under plugins/, text the line must hold to be allowed)
ALLOWED = (
    ("orchestrator-paradev/skills/paradev-adapter/SKILL.md", "| Closing with a raw"),
    ("orchestrator-paradev/skills/paradev-adapter/references/archive.md", "workspaces archive <id> --local --json"),
    ("orchestrator-paradev/skills/paradev-adapter/references/archive.md",
     "superset workspaces archive <your workspace id> --local --json"),
)


def markdown_files(root):
    for base, _dirs, names in os.walk(root):
        if os.sep + "tests" + os.sep in base + os.sep:
            continue
        for name in names:
            if name.endswith(".md"):
                yield os.path.join(base, name)


def runs_a_destructive_verb(line, in_fence):
    """The detector (the hook's `closeverbs.destructive`) finds a destructive verb in a code span of the line, or in the
    whole line of a fenced block: it reads what a reader would paste into a shell, not prose that names a verb."""
    candidates = [line] if in_fence else SPAN.findall(line)
    return any(closeverbs.destructive(c)[0] for c in candidates)


def raw_lines(root):
    """(relative path, line number, line) of every raw close or archive command under `root`, minus the allow-list: a line the
    regex matches, or a code span or fenced line the hook's detector flags (it adds `stop`, `sessions close`, the aliases)."""
    found = []
    for path in markdown_files(root):
        rel = os.path.relpath(path, root)
        in_fence = False
        with open(path, encoding="utf-8") as fh:
            for number, line in enumerate(fh, 1):
                if line.lstrip().startswith("```"):
                    in_fence = not in_fence
                    continue
                if (RAW.search(line) or runs_a_destructive_verb(line, in_fence)) \
                        and not any(rel == a and marker in line for a, marker in ALLOWED):
                    found.append((rel, number, line.strip()))
    return found


class RawCloseTextTests(unittest.TestCase):
    def test_no_skill_text_runs_a_raw_close_or_archive(self):
        self.assertEqual(raw_lines(PLUGINS), [])

    def test_the_scan_sees_the_allow_listed_lines(self):
        """Without the allow-list the scan finds the two allowed files: it is reading the right tree."""
        seen = set()
        for path in markdown_files(PLUGINS):
            with open(path, encoding="utf-8") as fh:
                if any(RAW.search(line) for line in fh):
                    seen.add(os.path.relpath(path, PLUGINS))
        self.assertEqual(seen, set(a for a, _ in ALLOWED))

    def test_planted_raw_line_fails_the_scan(self):
        tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        rel = "orchestrator-paradev/skills/paradev-adapter/references/reseat.md"
        target = os.path.join(tmp, rel)
        os.makedirs(os.path.dirname(target))
        shutil.copy(os.path.join(PLUGINS, rel), target)
        self.assertEqual(raw_lines(tmp), [])
        with open(target, "a", encoding="utf-8") as fh:
            fh.write("\nClose it: `superset panes close --workspace <id> --pane <p>`\n")
        planted = raw_lines(tmp)
        self.assertEqual([(r, l) for r, _n, l in planted], [(rel, "Close it: `superset panes close --workspace <id> --pane <p>`")])
        # a verb only the detector knows (no regex hits): a code span and a fenced line
        with open(target, "a", encoding="utf-8") as fh:
            fh.write("\nStop the host: `superset stop --terminals`\n\n```\nsuperset ws delete abc\n```\n")
        self.assertEqual([l for _r, _n, l in raw_lines(tmp) if "stop" in l or "delete" in l],
                         ["Stop the host: `superset stop --terminals`", "superset ws delete abc"])
        # an allow-listed file is allowed only on its marked lines
        arch = "orchestrator-paradev/skills/paradev-adapter/references/archive.md"
        shutil.copy(os.path.join(PLUGINS, arch), os.path.join(tmp, arch))
        with open(os.path.join(tmp, arch), "a", encoding="utf-8") as fh:
            fh.write("\nsuperset terminals close --terminal x\nsuperset workspaces archive deadbeef --local\n")
        self.assertEqual([l for r, _n, l in raw_lines(tmp) if r == arch],
                         ["superset terminals close --terminal x", "superset workspaces archive deadbeef --local"])


if __name__ == "__main__":
    unittest.main()
