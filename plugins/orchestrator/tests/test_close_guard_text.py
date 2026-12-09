"""No skill or reference under plugins/ tells an agent to run a raw `superset panes|terminals close` or
`superset workspaces archive`: closing goes through `orch-close`. The allow-list is the one place a raw command is
the point (the partner-run block of archive.md, and the adapter's table naming the raw command as the thing not to
do). A copy of a skill file with one raw line planted must fail the same scan."""
import os
import re
import shutil
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGINS = os.path.dirname(os.path.dirname(HERE))

RAW = re.compile(r"superset\s+(panes|terminals)\s+close|(?:superset\s+)?workspaces\s+archive")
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


def raw_lines(root):
    """(relative path, line number, line) of every raw close or archive command under `root`, minus the allow-list."""
    found = []
    for path in markdown_files(root):
        rel = os.path.relpath(path, root)
        with open(path, encoding="utf-8") as fh:
            for number, line in enumerate(fh, 1):
                if RAW.search(line) and not any(rel == a and marker in line for a, marker in ALLOWED):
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
        # an allow-listed file is allowed only on its marked lines
        arch = "orchestrator-paradev/skills/paradev-adapter/references/archive.md"
        shutil.copy(os.path.join(PLUGINS, arch), os.path.join(tmp, arch))
        with open(os.path.join(tmp, arch), "a", encoding="utf-8") as fh:
            fh.write("\nsuperset terminals close --terminal x\nsuperset workspaces archive deadbeef --local\n")
        self.assertEqual([l for r, _n, l in raw_lines(tmp) if r == arch],
                         ["superset terminals close --terminal x", "superset workspaces archive deadbeef --local"])


if __name__ == "__main__":
    unittest.main()
