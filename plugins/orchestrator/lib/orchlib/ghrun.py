"""The core plugin's one `gh` runner: the one place `gh` is looked up or started, with no prompt, no colour, no stdin,
undecodable bytes replaced, and a timeout. orch-profile-detect, orch-pr-watch, orch-check-in and orch-prereqs all start
`gh` here, so none can drift: a runner that can prompt hangs to its timeout, and one that decodes strictly dies on a
stray byte. `tests/test_gh_runner.py` fails on a `gh` started anywhere else in the core. It is GitHub's CLI only: a
second forge gets its own module beside this one."""
from __future__ import annotations

import shutil
import subprocess

NOT_FOUND = "gh not found"  # run_gh's reason when `gh` could not be started; prwatch tests for it by this name


def which_gh(env):
    """The path `gh` resolves to on `env`'s PATH, or None. `run_gh` starts `gh` by name and subprocess resolves a bare
    name on the PATH of the `env` it is given, so the two agree when `env` carries a PATH."""
    return shutil.which("gh", path=env.get("PATH"))


def run_gh(run, env, argv, timeout):
    """(CompletedProcess or None, reason or None) for `gh <argv>` through the `run` seam."""
    env = dict(env, GH_PROMPT_DISABLED="1", NO_COLOR="1")
    try:
        return run(["gh"] + list(argv), capture_output=True, text=True, errors="replace",
                   stdin=subprocess.DEVNULL, timeout=timeout, env=env), None
    except subprocess.TimeoutExpired:
        return None, "timed out"
    except OSError:
        return None, NOT_FOUND
    except subprocess.SubprocessError:
        return None, "gh exit 1"


RATE_WORDS = ("rate limit", "abuse", "try again", "temporarily")


def _bodies(body):
    """The dicts of a parsed `gh` JSON body: the body itself, or every dict in a slurped list."""
    if isinstance(body, dict):
        return [body]
    return [b for b in body if isinstance(b, dict)] if isinstance(body, list) else []


def rate_limited(stderr, body):
    """True when a failed `gh` call names a rate limit (a retry will do): raw `stderr` text, and `body`, the PARSED stdout
    JSON (or None). stdout is read only structurally (`errors[].type`, `errors[].message`, a REST top-level `message`),
    never searched as text, so a PR comment or a commit oid in a partial response cannot match. orch-profile-detect keeps
    its own looser substring test over stdout and stderr: this one is not a superset of it, so the two stay separate."""
    texts = [stderr or ""]
    for obj in _bodies(body):
        errors = obj.get("errors")
        for err in errors if isinstance(errors, list) else []:
            if isinstance(err, dict):
                if err.get("type") == "RATE_LIMITED":
                    return True
                texts.append(str(err.get("message", "")))
        if isinstance(obj.get("message"), str):
            texts.append(obj["message"])
    return any(w in text.lower() for text in texts for w in RATE_WORDS)
