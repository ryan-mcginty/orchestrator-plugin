#!/usr/bin/env python3
"""Release logic for this repo: every decision about a release is code here, tested in
plugins/orchestrator/tests/test_release.py. Python 3.9, standard library only.

Commands:
  check-title --title T [--body-file F]   print major|minor|patch|nothing for a PR title and body; exit 1 when the
                                          title is not a conventional-commit subject with a known type
  plan --root D --range R --repo-url U --date YYYY-MM-DD
                                          print the release plan for the commits in R as JSON
  apply --root D --range R --repo-url U --date YYYY-MM-DD --version V
                                          write the version into every manifest and the section into CHANGELOG.md
  run --remote R --sha S --date D --repo-url U --notes-file F [--dry-run] ...
                                          plan, commit, tag and push one release (see run_release)
  latest-tag --remote R                   print the newest v<x.y.z> tag on the remote (nothing when none)
  release-notes --root D --tag vX.Y.Z --out F
                                          write the GitHub Release notes for that tag

The bump table, the line format and the exit codes are in docs/design.md and CONTRIBUTING.md. Exit codes: 0 done or
nothing to do, 1 a rule failed (an unparsed subject, a release commit in the range, manifests that differ from the
last tag, a leak-check hit, a refused push), 2 the inputs are inconsistent (versions disagree or are missing).
"""
import argparse
import collections
import glob
import json
import os
import re
import subprocess
import sys

TYPES = ("feat", "fix", "docs", "chore", "test", "ci", "refactor", "style", "build", "perf", "revert")
BUMP_ORDER = {"patch": 1, "minor": 2, "major": 3}
FIRST_VERSION = "1.0.0"
FIRST_NOTES = "First versioned release"
SEED = "Versions start at 1.0.0. Each release lists its user-facing changes; the tag is the source of truth."

Commit = collections.namedtuple("Commit", "type scope breaking description pr")

SUBJECT = re.compile(r"^(?P<type>[A-Za-z]+)(?:\((?P<scope>[^()\s][^()]*)\))?(?P<bang>!)?:\s+(?P<desc>\S.*)$")
TRAILING_PR = re.compile(r"\s+\(#(\d+)\)$")
BREAKING = re.compile(r"^BREAKING[ -]CHANGE: \S")
SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
TAG = re.compile(r"^v(\d+\.\d+\.\d+)$")


class ReleaseError(Exception):
    """A rule failed. `code` is the exit status: 1 a rule, 2 inconsistent inputs."""

    def __init__(self, message, code=1):
        Exception.__init__(self, message)
        self.code = code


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


def _last_paragraph(body):
    """The body's last paragraph, with fenced code removed first (an unclosed fence runs to the end)."""
    kept, fenced = [], False
    for line in body.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
            continue
        if not fenced:
            kept.append(line)
    paragraphs = re.split(r"\n\s*\n", "\n".join(kept).strip("\n"))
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


def next_version(current, bump):
    m = SEMVER.match(current)
    if not m:
        raise ValueError("not a x.y.z version: %r" % current)
    major, minor, patch = (int(x) for x in m.groups())
    if bump == "major":
        return "%d.0.0" % (major + 1)
    if bump == "minor":
        return "%d.%d.0" % (major, minor + 1)
    if bump == "patch":
        return "%d.%d.%d" % (major, minor, patch + 1)
    raise ValueError("no such bump: %r" % bump)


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
        groups[key].append("- %s ([%s](%s/commit/%s))" % (c.description, sha[:7], repo_url, sha))
    out = []
    for heading, lines in groups.items():
        if lines:
            out.append(heading + "\n\n" + "\n".join(lines))
    if prev:
        out.append("Full changelog: %s/compare/v%s...v%s" % (repo_url, prev, version))
    return "\n\n".join(out) + "\n"


def manifest_paths(root):
    return sorted(glob.glob(os.path.join(root, "plugins", "*", ".claude-plugin", "plugin.json")))


def read_versions(root):
    """{relative manifest path: version string, "" when it has none}."""
    out = {}
    for path in manifest_paths(root):
        with open(path, encoding="utf-8") as fh:
            v = json.load(fh).get("version")
        out[os.path.relpath(path, root)] = v if isinstance(v, str) else ""
    return out


VERSION_LINE = re.compile(r'^(  "version"\s*:\s*)"[^"\n]*"(,?)$', re.M)


def write_version(root, version):
    """Set the top-level "version" of every plugin manifest. Only a line indented two spaces counts as top level, so
    a nested dependency's version is never touched; exactly one such line per file is required."""
    paths = manifest_paths(root)
    if not paths:
        raise ReleaseError("no plugin manifest under %s" % root, 2)
    edits = []
    for path in paths:
        with open(path, encoding="utf-8", newline="") as fh:
            text = fh.read()
        found = VERSION_LINE.findall(text)
        if len(found) != 1:
            raise ReleaseError("%s: expected exactly one top-level \"version\" line, found %d"
                               % (os.path.relpath(path, root), len(found)), 2)
        new = VERSION_LINE.sub(lambda m: '%s"%s"%s' % (m.group(1), version, m.group(2)), text)
        if json.loads(new).get("version") != version:
            raise ReleaseError("%s: the edit did not set the version" % os.path.relpath(path, root), 2)
        edits.append((path, new))
    for path, new in edits:
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(new)


def prepend_changelog(root, section):
    """Insert `section` (a `## <version> (<date>)` heading and its notes) after the `# Changelog` heading and its seed
    text, ahead of the previous newest section. Creates the file when it is absent."""
    path = os.path.join(root, "CHANGELOG.md")
    section = section.strip("\n") + "\n"
    if not os.path.exists(path):
        text = "# Changelog\n\n%s\n\n%s" % (SEED, section)
    else:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        m = re.search(r"^## ", text, re.M)
        if m:
            text = text[:m.start()] + section + "\n" + text[m.start():]
        else:
            text = text.rstrip("\n") + "\n\n" + section
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)


def newest_changelog_version(root):
    path = os.path.join(root, "CHANGELOG.md")
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as fh:
        m = re.search(r"^## v?(\d+\.\d+\.\d+)\b", fh.read(), re.M)
    return m.group(1) if m else None


def changelog_section(root, version):
    """The body of version's CHANGELOG section (without its heading), or None."""
    path = os.path.join(root, "CHANGELOG.md")
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    m = re.search(r"^## v?%s\b.*\n" % re.escape(version), text, re.M)
    if not m:
        return None
    rest = text[m.end():]
    n = re.search(r"^## ", rest, re.M)
    return (rest[:n.start()] if n else rest).strip("\n") + "\n"


def check_title(title, body):
    """The word `release.py check-title` prints for a title and body; raises ReleaseError for an unusable title."""
    if parse_subject(title) is None:
        hint = ""
        if title.lstrip().lower().startswith("revert"):
            hint = " GitHub's default revert title is not accepted: retitle it `revert: <the reverted title>`."
        raise ReleaseError("not a conventional-commit title with a known type (%s): %r.%s"
                           % (", ".join(TYPES), title, hint))
    return bump_for(title, body) or "nothing"


def main(argv=None):
    ap = argparse.ArgumentParser(prog="release.py", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    ct = sub.add_parser("check-title")
    ct.add_argument("--title", required=True)
    ct.add_argument("--body-file")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "check-title":
            body = ""
            if args.body_file:
                with open(args.body_file, encoding="utf-8") as fh:
                    body = fh.read()
            print(check_title(args.title, body))
            return 0
    except ReleaseError as err:
        print("release.py: %s" % err, file=sys.stderr)
        return err.code
    return 2


if __name__ == "__main__":
    sys.exit(main())
