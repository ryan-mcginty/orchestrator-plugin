"""The permission allow rules `orc-settings` offers, and how they merge into a settings file's `permissions.allow`.

Two groups, each offered on its own: `plugin`, the plugin's own everyday commands, not those that close or
re-seat a session, run a program, change who holds the address or message another effort, and `general`, a fixed list of read-only gh and Paradev CLI commands. A rule is
`Bash(<command> *)`: Claude Code matches the text Claude writes, so the trailing ` *` covers every argument and the bare
command, while a command chained after it (`&&`, `;`, `|`, `$(...)`) still asks on its own, and the `orc-` symlink
needs its own rule (docs/platform-notes.md § Bash allow rules). Because a rule allows every flag, a command that can run
a program or act on another session is split by subcommand (`lane run` executes whatever follows `--`; `notify send`
reaches another session), and no git rule is listed: `git diff *`
would allow `--output=<any path>`, which the built-in read-only check refuses, and that check already lets read-only
git run in the working folders.

Every list is data for `orch-settings-merge allow-rules`; nothing here reads or writes a file.
"""
from __future__ import annotations

PLUGIN_SAFE = (
    # core
    "boot", "check-in", "continuation-lint", "mark", "migrate", "pr-watch", "prereqs", "profile-detect",
    "resume-pointer", "roster", "skill-diff",
    "inbox write", "inbox list", "inbox claim", "inbox done", "inbox waiting", "inbox address get",
    "inbox address find", "inbox address rename", "inbox address wait-online",
    "questions add", "questions list", "questions answer", "questions acted", "questions notified",
    "questions how", "questions snippet", "questions count", "questions hook-sync",
    "notify match", "notify scope",
    "lane busy", "lane wait", "settings-merge plan",
    # orchestrator-nx
    "nx-lane busy", "nx-lane wait", "nx-lane names-nx",
    # orchestrator-paradev
    "own-workspace", "session-alive", "workspace-mark",
)
PLUGIN_RISKY = ("close", "reseat", "seat-reseat", "lane run", "nx-lane run", "settings-merge apply",
                "inbox token", "inbox address set", "questions withdraw", "questions mode", "notify send")

GH_READS = ("pr view", "pr list", "pr checks", "pr diff", "pr status", "run view", "run list", "issue view",
            "issue list", "repo view")
PARADEV_READS = ("workspaces list", "terminals list", "terminals read", "panes list", "snapshot")
PARADEV_NAMES = ("superset", "paradev")  # one CLI under two names


def _plugin_v1():
    return ["Bash(%s%s *)" % (name, entry) for entry in PLUGIN_SAFE for name in ("orch-", "orc-")]


def _general_v1():
    return (["Bash(gh %s *)" % c for c in GH_READS]
            + ["Bash(%s %s *)" % (name, c) for name in PARADEV_NAMES for c in PARADEV_READS])


# Each group's lists by version, oldest first; the last is current. A rule on an earlier list that the current one
# dropped is stale and is offered for removal in the same diff.
HISTORY = {
    "plugin": [(1, _plugin_v1())],
    "general": [(1, _general_v1())],
}
GROUPS = tuple(HISTORY)


def _versions(group, history):
    if group not in history:
        raise ValueError("unknown group %r (known: %s)" % (group, ", ".join(history)))
    return history[group]


def rules(group, history=HISTORY):
    """The group's current rules, in the order they are written."""
    return list(_versions(group, history)[-1][1])


def _norm(rule):
    """A rule in the trailing-space form: `Bash(x:*)` and `Bash(x *)` match the same commands."""
    if isinstance(rule, str) and rule.endswith(":*)"):
        return rule[:-3] + " *)"
    return rule


def listed(rule, entries):
    """Whether `entries` (a settings list) holds `rule` in either spelling."""
    return _norm(rule) in {_norm(e) for e in entries if isinstance(e, str)}


def stale_rules(group, history=HISTORY):
    """The rules of the group's earlier lists that its current list no longer has."""
    current = {_norm(r) for r in rules(group, history)}
    return {_norm(r) for _v, rules_of in _versions(group, history)[:-1] for r in rules_of} - current


def merge(allow, group, history=HISTORY):
    """`(new allow list, added, removed)`: every entry kept in place except this group's stale rules (in any spelling),
    then each current rule the list lacks, appended in list order. A second merge adds and removes nothing."""
    stale = stale_rules(group, history)
    removed = [e for e in allow if isinstance(e, str) and _norm(e) in stale]
    kept = [e for e in allow if not (isinstance(e, str) and _norm(e) in stale)]
    present = {_norm(e) for e in kept if isinstance(e, str)}
    added = [r for r in rules(group, history) if _norm(r) not in present]
    return kept + added, added, removed


def introduced(group, history=HISTORY):
    """{normalised rule: the version that first listed it}."""
    first = {}
    for version, rules_of in _versions(group, history):
        for rule in rules_of:
            first.setdefault(_norm(rule), version)
    return first


def status(allow, group, history=HISTORY):
    """What the allow list holds of the group, read from the list itself (no record of its own to drift).

    `seen`: the newest version that introduced a rule still present (0 when none), so a person who accepted a list
    and later removed one of its rules is still read as having seen that list. `accepted`: `seen` is not 0. `new`: the
    current rules introduced after `seen` that the list lacks, the ones a re-run would offer that the person has never
    been asked about. `latest`: the current version. `missing`: every current rule the list lacks. `stale`: the entries
    of this group's earlier lists that the current one dropped."""
    present = {_norm(e) for e in allow if isinstance(e, str)}
    first = introduced(group, history)
    seen = max([v for r, v in first.items() if r in present] or [0])
    stale = stale_rules(group, history)
    missing = [r for r in rules(group, history) if _norm(r) not in present]
    return {"accepted": seen > 0, "seen": seen, "latest": _versions(group, history)[-1][0],
            "new": [r for r in missing if first[_norm(r)] > seen], "missing": missing,
            "stale": [e for e in allow if isinstance(e, str) and _norm(e) in stale]}
