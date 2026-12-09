"""The launcher's model check and the launch budget, shared by `orch-reseat` and `orch-seat-reseat`.

`run` here differs from `paradevws.run` on purpose: a timed-out call returns exit 124 instead of raising, so the model
check can tell "the call timed out, so a session may have started" from "the call could not start". The caller's
`Stop` is `paradevws.Stop`, so both commands map its code to their own exit.
"""
import json
import re
import subprocess

from paradevws import Stop

EXIT_BAD = 2
BANNER = "Claude Code v[0-9]"
BANNER_ALLOWANCE = 30
BUDGET_SECONDS = 570
SENTINEL_MODEL = "__orch_probe_invalid__"
PROBE_PROMPT = "Reply with the one word probe and do nothing else."
CHECKED_AGENT = "claude"
REJECTION = re.compile(r'Unsupported model "(?P<model>[^"]*)" for [^.\n]*\. Choose one of: (?P<names>[^\n]*)')
VERSION_TAILS = (re.compile(r"\[[^\]]*\]$"), re.compile(r":\d+$"), re.compile(r"-v\d+$"), re.compile(r"-\d{8}$"))
CANNOT = ("cannot check the model: %s. Nothing was written. Only when this says the list could not be read, and only "
          "with a name you know the launcher takes, pass --no-model-check")


def run(cmd, timeout=None, failed=EXIT_BAD, stands=None):
    """Run `cmd`. A command that can't start stops with `failed`, and `stands` (a sentence or None) is appended to the
    message: once something is written or launched, that is the caller's state line, never bad input. A timeout
    returns exit 124 with the limit on stderr."""
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except OSError as exc:
        raise Stop(failed, "could not run %s: %s.%s" % (cmd[0], exc, " " + stands if stands else ""))
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", "timed out after %ss" % timeout)


def budget(parts, cap=BUDGET_SECONDS):
    """Refuse (Stop 2) when the waits in `parts`, [(label or None, seconds)], sum past `cap`: a shell call is limited to
    600 s, and the calls between the waits ride on top."""
    total = sum(seconds for _, seconds in parts)
    if total > cap:
        shown = " + ".join(("%s %d" % (label, seconds)) if label else "%d" % seconds for label, seconds in parts)
        raise Stop(EXIT_BAD, "the timeouts sum to %d s (%s), over the %d s cap: a shell call is limited to 600 s, and "
                             "the gate's and the poll's own calls ride on top. Lower them. Nothing was written"
                   % (total, shown, cap))


def plain_candidate(part):
    """The last dotted part of a prefixed id with a trailing date, revision or bracketed suffix taken off."""
    while True:
        stripped = part
        for tail in VERSION_TAILS:
            stripped = tail.sub("", stripped)
        if stripped == part:
            return part
        part = stripped


def refuse_prefixed(model):
    """Layer 1 of the model check: no launcher call. `<prefix>.<vendor>.<name>` is never a launcher name."""
    parts = model.split(".")
    if len(parts) >= 3:
        plain = plain_candidate(parts[-1])
        raise Stop(EXIT_BAD, "--model %r is a provider-prefixed id, and the launcher takes the plain model name%s. "
                             "Nothing was written" % (model, "; did you mean `%s`?" % plain if plain else ""))


def hint_for(model, names):
    """The longest listed name the id equals or starts with (then the end or a non-alphanumeric), or None. An alias
    (a name with no digit) is only ever hinted when the id IS the alias."""
    best = None
    for name in names:
        if model == name or (model.startswith(name) and not model[len(name)].isalnum()
                             and any(ch.isdigit() for ch in name)):
            if best is None or len(name) > len(best):
                best = name
    return best


def check_command(launch):
    """The launch command with only --model and --prompt replaced: the same flags, host and output mode."""
    cmd = list(launch)
    cmd[cmd.index("--model") + 1] = SENTINEL_MODEL
    cmd[cmd.index("--prompt") + 1] = PROBE_PROMPT
    return cmd


def model_check(agent, model, launch, workspace, call_timeout, close=None):
    """Ask the launcher which models it accepts. Returns ("accepted", None), ("rejected", message) or
    ("cannot", reason); raises Stop when the check itself started a session. `close(terminal id)` ends such a session
    (None: closed, else why not): the id comes from this run's own `agents create` output, so it is closed here, never
    printed as a raw command; with no `close` it is reported to the partner."""
    if agent != CHECKED_AGENT:
        return "cannot", "only --agent %s can be checked (got %r)" % (CHECKED_AGENT, agent)
    cmd = check_command(launch)
    try:
        proc = run(cmd, timeout=call_timeout)
    except Stop as stop:
        return "cannot", str(stop)
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    started = None
    try:
        data = json.loads(proc.stdout) if proc.stdout.strip() else {}
    except ValueError:
        data = {}
    if isinstance(data, dict):
        started = data.get("sessionId") or data.get("terminalId")
    if proc.returncode == 0 or started:
        if started and close is not None:
            why = close(started)
            outcome = "closed: %s" % started if why is None else "could not close it (%s): report it to your partner" % why
        else:
            outcome = "report it to your partner%s" % (" (session %s)" % started if started else "")
        raise Stop(EXIT_BAD, "the model check started a session%s (the launcher took the invalid sentinel model); %s. "
                             "Nothing was written" % (" %s" % started if started else "", outcome))
    if proc.returncode == 124:
        return "cannot", ("the check call %s, so a session may have started: look with `superset terminals list "
                          "--workspace %s --local` and report any you did not start to your partner" % (
                              proc.stderr.strip() or "timed out", workspace))
    found = REJECTION.search(out)
    if not found or found.group("model") != SENTINEL_MODEL:
        return "cannot", "the launcher's answer (exit %d) carried no accepted-model list I can read" % proc.returncode
    text = found.group("names").strip()
    if text.endswith("."):
        text = text[:-1]
    names = [name.strip() for name in text.split(", ")]
    if not text or not all(names):
        return "cannot", "the launcher's accepted-model list is empty or malformed"
    if model in names:
        return "accepted", None
    hint = hint_for(model, names)
    return "rejected", "the launcher does not accept %r. Accepted: %s. Nothing was written%s" % (
        model, ", ".join(names), "; did you mean `%s`?" % hint if hint else "")
