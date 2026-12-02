"""The status-line snippet `orch-questions snippet` prints: POSIX `sh` lines a partner adds to their own status-line
script. Nothing in the plugin writes the script or the settings; setup and the healing text print this.

Properties (all tested in `tests/test_question_snippet.py`):

- it resolves the plugin's `installPath` at run time from `installed_plugins.json` (a status line's PATH has no plugin
  `bin/`, and a marketplace install is a commit-keyed cache folder that moves on update), then runs `count` in that one
  `python3` process;
- `python3 -I`: the status line's cwd is the session's, and a plain `-c` imports from it, so a repo file named like a
  standard module would be executed on every render;
- the output is captured and printed only when the capture succeeded and is non-empty, so a count that fails after
  it printed leaves nothing behind; a 2 second alarm ends a stalled records mount;
- the block is `{ ...; } || true` and ends with `true`: it can never change the script's output or exit status,
  `set -e` included.
"""
import re

from orchlib import address

_VAR = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_PY = """\
import json, os, runpy, signal, sys
signal.alarm(2)
cfg = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
with open(os.path.join(cfg, "plugins", "installed_plugins.json")) as fh:
    plugins = json.load(fh)["plugins"]
for key in plugins:
    if key.partition("@")[0] == "orchestrator":
        for entry in plugins[key]:
            if entry.get("scope") == "user":
                path = os.path.join(entry["installPath"], "bin", "orch-questions")
                sys.argv = [path, "count"]
                runpy.run_path(path, run_name="__main__")
"""


def render(payload_var=None, leading_newline=False):
    """The snippet text. `payload_var` names the shell variable the script already read the payload into (else the
    snippet reads stdin); `leading_newline` puts the newline before the segment instead of after it."""
    if payload_var is not None and not _VAR.match(payload_var):
        raise address.BadInput("--payload-var must be a shell variable name: %r" % payload_var)
    feed = "printf '%%s' \"$%s\" | " % payload_var if payload_var else ""
    show = "printf '\\n%s' \"$orch_seg\"" if leading_newline else "printf '%s\\n' \"$orch_seg\""
    return (
        "# open-questions segment (from `orch-questions snippet`); it can never change this script's output or status\n"
        "{\n"
        "  orch_seg=$(%spython3 -I -c '\n%s' 2>/dev/null) && [ -n \"$orch_seg\" ] && %s\n"
        "} || true\n"
        "true\n" % (feed, _PY, show)
    )
