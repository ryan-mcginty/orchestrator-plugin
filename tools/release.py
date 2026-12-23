#!/usr/bin/env python3
"""Release logic for this repo: every decision about a release is code here, tested in
plugins/orchestrator/tests/test_release.py. Python 3.9, standard library only.
What runs beside the release App's token (commit, tag, push) is tools/release_push.py, which also owns the functions both
files need: that file imports nothing from this one.

Commands:
  check-title --title T [--body-file F]   print major|minor|patch|nothing for a PR title and body; exit 1 when the
                                          title is not a conventional-commit subject with a known type, or holds a
                                          backtick, $, double quote, backslash or control character, or markup that
                                          renders in release notes (a link, an image, an HTML tag, a bare URL)
  plan --root D --range R --repo-url U --date YYYY-MM-DD
                                          print the release plan for the commits in R as JSON
  apply --root D --range R --repo-url U --date YYYY-MM-DD --version V
                                          write the version into every manifest and the section into CHANGELOG.md
  prepare --remote R --sha S --repo-url U --date YYYY-MM-DD [--root D]
                                          plan the release of a tested SHA in the `plan` job, which holds no secret: print
                                          major|minor|patch or nothing (no release, or main moved past S), run the leak
                                          check over the edited tree and the commit message, and write the step outputs
                                          `bump`, `version` and `notes` (base64) that tools/release_push.py releases
                                          from; exit 1 when remote `stable` is not an ancestor of S. Commits and pushes
                                          nothing, and leaves the checkout as it was
  check-hand-release --base REF [--root D]
                                          exit 1 when the diff from REF to HEAD changes a plugin manifest's top-level
                                          version or a CHANGELOG.md version heading (the release job owns both)

The bump table, the line format and the exit codes are in CONTRIBUTING.md. Exit codes: 0 done or
nothing to do, 1 a rule failed (an unparsed subject, a release commit in the range, manifests that differ from the
last tag, a leak-check hit), 2 the inputs are inconsistent (versions disagree or are missing).
"""
import argparse
import base64
import collections
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from release_push import (CONTROL, ReleaseError, agreed_version, apply_release, at_commit, checked_plan, emit_output, git,
                          moved_on, newest_tag, next_version, release_message, remote_tags, restore, stable_problem)

TYPES = ("feat", "fix", "docs", "chore", "test", "ci", "refactor", "style", "build", "perf", "revert")
BUMP_ORDER = {"patch": 1, "minor": 2, "major": 3}

Commit = collections.namedtuple("Commit", "type scope breaking description pr")

SUBJECT = re.compile(r"^(?P<type>[A-Za-z]+)(?:\((?P<scope>[^()\s][^()]*)\))?(?P<bang>!)?:\s+(?P<desc>\S.*)$")
TRAILING_PR = re.compile(r"\s+\(#(\d+)\)$")
BREAKING = re.compile(r"^BREAKING[ -]CHANGE: \S")


def parse_subject(subject):
    """A Commit, or None when the subject is not `type(scope)!: description` with a known type."""
    m = SUBJECT.match(subject.strip())
    if not m or m.group("type").lower() not in TYPES:
        return None
    desc = m.group("desc").strip()
    pr = None
    p = TRAILING_PR.search(desc)
    if p:
        pr = int(p.group(1))
        desc = desc[:p.start()].rstrip()
    if not desc:
        return None
    return Commit(m.group("type").lower(), m.group("scope"), bool(m.group("bang")), desc, pr)


TRAILER = re.compile(r"^[A-Za-z][A-Za-z0-9-]*: \S")


def _last_paragraph(body):
    """The body's footer paragraph: the last one that is not only trailer lines (a squash merge appends
    `Co-authored-by:` paragraphs after it), with fenced code removed first (an unclosed fence runs to the end)."""
    kept, fenced = [], False
    for line in body.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
            continue
        if not fenced:
            kept.append(line)
    paragraphs = re.split(r"\n\s*\n", "\n".join(kept).strip("\n"))
    while len(paragraphs) > 1 and all(TRAILER.match(ln) and not BREAKING.match(ln) for ln in paragraphs[-1].splitlines()):
        paragraphs.pop()
    return paragraphs[-1] if paragraphs else ""


def body_is_breaking(body):
    return any(BREAKING.match(line) for line in _last_paragraph(body).splitlines())


def bump_for(subject, body):
    """"major" | "minor" | "patch" | None (no release). An unparseable subject is None; callers decide if that is fatal."""
    c = parse_subject(subject)
    if c is None:
        return None
    if c.breaking or body_is_breaking(body or ""):
        return "major"
    return {"feat": "minor", "fix": "patch", "revert": "patch"}.get(c.type)


def highest(bumps):
    best = None
    for b in bumps:
        if b and (best is None or BUMP_ORDER[b] > BUMP_ORDER[best]):
            best = b
    return best


# One pass over the text, alternatives tried in order at each position: an inline code span (opening and closing
# backtick runs of equal length, as Markdown has it), a backslash escape of a backtick or a backslash (a literal
# character: it neither opens a span nor needs a mention wrapper next to it escaped again), a backtick run that closes
# nothing, a mention.
_TOKEN = re.compile(
    r"(?P<span>(?<!`)(?P<fence>`+)(?!`).+?(?<!`)(?P=fence)(?!`))"
    r"|(?P<esc>\\[`\\])"
    r"|(?P<stray>`+)"
    r"|(?P<mention>\\?(?<![A-Za-z0-9])@[A-Za-z0-9](?:[A-Za-z0-9_-]*[A-Za-z0-9])?(?:/[A-Za-z0-9_-]+)?)",
    re.S)


def defuse_mentions(text):
    """Wrap each GitHub mention (`@handle`, `@org/team`) outside inline code in inline code, so a release body renders
    it as text and notifies nobody. Text in an inline code span, and an email address (a handle right after a letter
    or digit), are left alone. A backtick that closes no span is escaped, so it cannot pair with a wrapper; a mention
    next to a span gets a space between them, so the wrapper cannot fuse with the span's backticks."""
    def sub(m):
        if m.group("span"):
            return m.group("span")
        if m.group("esc"):
            return m.group("esc")
        if m.group("stray"):
            return "\\`" * len(m.group("stray"))
        before = " " if m.start() and text[m.start() - 1] == "`" else ""
        after = " " if m.end() < len(text) and text[m.end()] == "`" else ""
        return "%s`%s`%s" % (before, m.group("mention"), after)
    return _TOKEN.sub(sub, text)


# Markup a release body would render from a commit subject: a link or image (`](`), an HTML tag or autolink (`<` before
# a letter, `/`, `!` or `?`), a bare http, https or ftp URL, a `www.` address. A `<` before a space or digit (`x < 3`)
# renders as text and stays allowed, and so does a scheme GitHub does not link (`ssh://`). Markup already inside a code
# span is not markup.
ACTIVE_MARKUP = re.compile(r"\]\(|<[A-Za-z/!?]|(?:https?|ftp)://|(?<![A-Za-z0-9])www\.", re.I)
MARKUP_NOTE = ("the title holds markup that a release note would render (a link, an image, an HTML tag or a bare "
               "URL): retitle it in plain words")


def as_inline_code(text):
    """`text` as one inline code span, which a release body shows as it is: the fence is one backtick longer than the
    longest run inside, and a space pads the text when it starts or ends with a backtick."""
    fence = "`" * (max([len(r) for r in re.findall(r"`+", text)] or [0]) + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return "%s%s%s%s%s" % (fence, pad, text, pad, fence)


def note_text(description):
    """The description as a release body gets it: control characters are dropped (a merged subject cannot be edited, and
    `checked_plan` refuses them), markup that would render is shown as code, mentions are defused."""
    description = CONTROL.sub("", description)
    if ACTIVE_MARKUP.search(re.sub(r"(`+).+?\1", "", description)):
        return as_inline_code(description)
    return defuse_mentions(description)


def render_notes(version, prev, commits, repo_url):
    """The notes for one release. `commits` is a list of (Commit, full sha); a Commit whose breaking flag is set (the
    `!`, or the body token the caller found) is listed under Breaking changes. One compare line per release, none
    when there is no previous version (the first release)."""
    groups = collections.OrderedDict((("### Breaking changes", []), ("### Features", []), ("### Fixes", [])))
    for c, sha in commits:
        if c.breaking:
            key = "### Breaking changes"
        elif c.type == "feat":
            key = "### Features"
        elif c.type in ("fix", "revert"):
            key = "### Fixes"
        else:
            continue
        groups[key].append("- %s ([%s](%s/commit/%s))" % (note_text(c.description), sha[:7], repo_url, sha))
    out = []
    for heading, lines in groups.items():
        if lines:
            out.append(heading + "\n\n" + "\n".join(lines))
    if prev:
        out.append("Full changelog: %s/compare/v%s...v%s" % (repo_url, prev, version))
    return "\n\n".join(out) + "\n"


def newest_changelog_version(root):
    path = os.path.join(root, "CHANGELOG.md")
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as fh:
        m = re.search(r"^## v?(\d+\.\d+\.\d+)\b", fh.read(), re.M)
    return m.group(1) if m else None


HEADING = re.compile(r"^## v?\d+\.\d+\.\d+\b")


MANIFEST_PATH = re.compile(r"^plugins/[^/]+/\.claude-plugin/plugin\.json$")  # the shape manifest_paths() globs


def _version_at(root, rev, path, strict=True):
    """The top-level version of the manifest `path` at `rev`: None when the file is absent there, "" when it has
    none; ReleaseError (exit 1) when the file is not valid JSON, or None when `strict` is false (the base of a diff
    may be broken: a change that repairs it is not blamed)."""
    proc = git(root, "show", "%s:%s" % (rev, path), check=False)
    if proc.returncode != 0:
        return None
    try:
        v = json.loads(proc.stdout).get("version")
    except ValueError:
        if not strict:
            return None
        raise ReleaseError("%s at %s is not valid JSON: the release job could not read its version" % (path, rev[:12]))
    except AttributeError:
        return ""
    return v if isinstance(v, str) else ""


def hand_release_edits(root, base, head="HEAD"):
    """Messages, one per hand edit of what the release job owns in the diff from `base` to `head`: a changed
    top-level `version` in a plugin manifest, a new manifest whose version differs from the others (every release run
    would then fail on disagreeing manifests), an added or removed CHANGELOG.md version heading. ReleaseError when a
    revision does not resolve (exit 2, so a check over nothing cannot pass) or a manifest does not parse (exit 1)."""
    for rev in (base, head):
        if git(root, "rev-parse", "--verify", "-q", rev + "^{commit}", check=False).returncode != 0:
            raise ReleaseError("cannot resolve %s: the check would read an empty diff" % rev, 2)
    guide = "CONTRIBUTING.md, Releases: the release job writes versions and CHANGELOG sections; revert this edit"
    out = []
    # the change is the branch's own: from where it left `base`, so a base that moved on (a release commit) is not blamed
    base = git(root, "merge-base", base, head).stdout.strip()
    changed = git(root, "diff", "--name-only", base, head, "--", "plugins").stdout.split()
    for path in (p for p in changed if MANIFEST_PATH.match(p)):
        before, after = _version_at(root, base, path, strict=False), _version_at(root, head, path)
        if after is None or before == after:
            continue
        if before is None:
            others = {v for v in (_version_at(root, base, m, strict=False) for m in git(root, "ls-tree", "-r", "--name-only", base,
                                                                           "--", "plugins").stdout.split()
                                  if MANIFEST_PATH.match(m)) if v}
            if not others or after in others:
                continue
            out.append("%s: a new manifest carries version %r, the others carry %s. %s"
                       % (path, after, ", ".join(sorted(others)), guide))
        else:
            out.append("%s: the version changed from %r to %r by hand. %s" % (path, before, after, guide))
    diff = git(root, "diff", "-U0", base, head, "--", "CHANGELOG.md").stdout
    for line in diff.splitlines():
        if line[:1] in ("+", "-") and not line.startswith(("+++", "---")) and HEADING.match(line[1:]):
            out.append("CHANGELOG.md: version heading %s by hand (%s). %s"
                       % ("added" if line[0] == "+" else "removed", line[1:].strip(), guide))
    return out


# What a shell evaluates inside the double quotes a retyped merge command puts a title in, plus every control character
# (a newline would end the title's line, a tab hides in it), the C1 controls and the Unicode line separators.
SHELL_CHARS = re.compile(r"[`$\"\\\x00-\x1f\x7f-\x9f\u2028\u2029]")
SHELL_NOTE = ("the title holds a backtick, $, double quote, backslash or control character, which a command that "
              "retypes it could evaluate: retitle it without them")


def check_title(title, body):
    """The word `release.py check-title` prints for a title and body; raises ReleaseError for an unusable title."""
    if parse_subject(title) is None:
        hint = ""
        if title.lstrip().lower().startswith("revert"):
            hint = " GitHub's default revert title is not accepted: retitle it `revert: <the reverted title>`."
        if SHELL_CHARS.search(title) and not hint:
            hint = " Also: " + SHELL_NOTE + "."
        raise ReleaseError("not a conventional-commit title with a known type (%s): %r.%s"
                           % (", ".join(TYPES), title, hint))
    if SHELL_CHARS.search(title):
        raise ReleaseError("%s: %r" % (SHELL_NOTE, title))
    if ACTIVE_MARKUP.search(title):
        raise ReleaseError("%s: %r" % (MARKUP_NOTE, title))
    c = parse_subject(title)
    if c.type == "chore" and (c.scope or "").lower() == "release":
        raise ReleaseError("`chore(release)` is reserved for the release workflow's own commits and blocks every later "
                           "release if it lands in a range: retitle it")
    return bump_for(title, body) or "nothing"


def commits_in(root, rng):
    """[(sha, subject, body)] for the range, oldest first."""
    out = git(root, "log", "--reverse", "--format=%H%x1f%s%x1f%b%x1e", rng).stdout
    rows = []
    for rec in out.split("\x1e"):
        rec = rec.strip("\n")
        if rec:
            sha, subject, body = (rec.split("\x1f") + ["", ""])[:3]
            rows.append((sha, subject, body))
    return rows


def _prev_from_range(rng):
    m = re.match(r"^v(\d+\.\d+\.\d+)\.\.", rng)
    return m.group(1) if m else None


def plan_release(root, rng, repo_url, prev_version=None):
    """The one planning function `plan`, `apply` and `prepare` share. Returns {bump, current, version, notes, unparsed};
    raises ReleaseError (with .plan set) for the cases in the module docstring."""
    current = agreed_version(root)
    if prev_version is None:
        prev_version = _prev_from_range(rng)
    if prev_version is not None and prev_version != current:
        raise ReleaseError("the manifests say %s but the last release tag is v%s" % (current, prev_version))
    rows = commits_in(root, rng)
    unparsed, release_commits, bumps, listed = [], [], [], []
    for sha, subject, body in rows:
        c = parse_subject(subject)
        if c is None:
            unparsed.append("%s %s" % (sha[:7], subject))
            continue
        if c.type == "chore" and c.scope == "release":
            release_commits.append("%s %s" % (sha[:7], subject))
        bumps.append(bump_for(subject, body))
        listed.append((c._replace(breaking=c.breaking or body_is_breaking(body)), sha))
    bump = highest(bumps)
    version = next_version(current, bump) if bump else None
    notes = render_notes(version, prev_version, listed, repo_url) if bump else ""
    plan = {"bump": bump, "current": current, "version": version, "notes": notes, "unparsed": unparsed}
    if release_commits:
        raise ReleaseError("the range holds a chore(release) commit (%s): a release commit must be the tag's own, "
                           "never inside the range being released" % "; ".join(release_commits), 1, plan)
    if unparsed:
        raise ReleaseError("subjects that are not conventional commits with a known type: %s" % "; ".join(unparsed),
                           1, plan)
    return plan


def leak_check(root, *args):
    script = os.path.join(root, "tools", "leak-check.sh")
    proc = subprocess.run(["sh", script] + list(args), capture_output=True, text=True, cwd=root, stdin=subprocess.DEVNULL)
    if proc.returncode != 0:
        raise ReleaseError("the leak check refused the release (exit %d): %s"
                           % (proc.returncode, (proc.stdout + proc.stderr).strip()))


def write_summary(bump, version, notes):
    """What an approval would publish, on the run's page: the owner sees it before approving."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("Waiting for approval: **v%s** (%s)\n\n%s\n" % (version, bump, notes))


def prepare_release(root, args):
    """Plan the release of the tested --sha and hand it over as step outputs. The outputs are written last, so a failed
    rule or a leak-check hit hands over nothing and `release` is skipped."""
    if git(root, "status", "--porcelain", "--untracked-files=no").stdout.strip():
        raise ReleaseError("the checkout has uncommitted changes, which the edit and reset here would lose")
    if moved_on(args.remote, root, args.sha):
        print("")
        emit_output("bump", "")
        return 0
    at_commit(root, args.sha)
    newest = newest_tag(remote_tags(args.remote, root))
    if newest is None:
        raise ReleaseError("the remote has no v<x.y.z> tag to release from")
    tag, tagsha = newest
    plan = plan_release(root, "%s..%s" % (tagsha, args.sha), args.repo_url, prev_version=tag[1:])
    if not plan["bump"]:
        print("")
        emit_output("bump", "")
        return 0
    problem = stable_problem(root, args.remote, args.sha)
    if problem:
        raise ReleaseError(problem)
    encoded = base64.b64encode(plan["notes"].encode("utf-8")).decode("ascii")
    # the same test `release` applies, here so that a plan it would refuse fails before anyone is asked to approve
    version, notes = checked_plan(root, plan["bump"], plan["version"], encoded)
    tmp = tempfile.mkdtemp()
    try:
        message = os.path.join(tmp, "message.txt")
        with open(message, "w", encoding="utf-8") as fh:
            fh.write(release_message(version, notes))
        apply_release(root, version, notes, args.date)
        leak_check(root)
        leak_check(root, "--message", message)
    finally:
        restore(root, args.sha)
        shutil.rmtree(tmp, ignore_errors=True)
    write_summary(plan["bump"], version, notes)
    print(plan["bump"])
    emit_output("bump", plan["bump"])
    emit_output("version", version)
    emit_output("notes", encoded)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="release.py", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    ct = sub.add_parser("check-title")
    ct.add_argument("--title", required=True)
    ct.add_argument("--body-file")
    for name in ("plan", "apply"):
        sp = sub.add_parser(name)
        sp.add_argument("--root", default=".")
        sp.add_argument("--range", required=True)
        sp.add_argument("--repo-url", required=True)
        sp.add_argument("--date", required=True)
        if name == "apply":
            sp.add_argument("--version", required=True)
    pr = sub.add_parser("prepare")
    pr.add_argument("--root", default=".")
    for flag in ("--remote", "--sha", "--repo-url", "--date"):
        pr.add_argument(flag, required=True)
    hr = sub.add_parser("check-hand-release")
    hr.add_argument("--root", default=".")
    hr.add_argument("--base", required=True)
    args = ap.parse_args(argv)
    try:
        if args.cmd == "check-title":
            body = ""
            if args.body_file:
                with open(args.body_file, encoding="utf-8") as fh:
                    body = fh.read()
            print(check_title(args.title, body))
            return 0
        root = os.path.abspath(args.root)
        if args.cmd == "plan":
            try:
                plan = plan_release(root, args.range, args.repo_url)
            except ReleaseError as err:
                if err.plan is not None:
                    print(json.dumps(err.plan, indent=2))
                raise
            print(json.dumps(plan, indent=2))
            return 0
        if args.cmd == "apply":
            plan = plan_release(root, args.range, args.repo_url)
            if plan["version"] != args.version:
                raise ReleaseError("the plan says %s, not %s" % (plan["version"], args.version))
            apply_release(root, args.version, plan["notes"], args.date)
            return 0
        if args.cmd == "check-hand-release":
            problems = hand_release_edits(root, args.base)
            for problem in problems:
                print("release.py: %s" % problem, file=sys.stderr)
            return 1 if problems else 0
        if args.cmd == "prepare":
            return prepare_release(root, args)
    except ReleaseError as err:
        print("release.py: %s" % err, file=sys.stderr)
        return err.code
    return 2


if __name__ == "__main__":
    sys.exit(main())
