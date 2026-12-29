#!/usr/bin/env python3
"""The one file of this repo that runs in the `release` job, beside the release App's private key and token
(.github/workflows/ci.yml). Everything else a release needs (reading the commits, rendering the notes, the leak check)
runs in the `plan` job, which holds no secret: tools/release.py `prepare`. Tested in
plugins/orchestrator/tests/test_release.py. Python 3.9, standard library only.

Start it as `python3 -I`: without -I Python imports from the script's own folder first, so any file merged into tools/
under a standard module's name would run here. It imports no other file of this repo for the same reason;
tools/release.py imports the shared functions from here.

Commands, each its own step:
  check --remote R --sha S          decide whether the planned release of the tested S can go ahead: write the step output
                                    `state=ready`, or `state=stale` when main has moved past S. No secret
  commit --sha S --date D --bot-name N --bot-email E
                                    write the version and the CHANGELOG section, commit and tag them locally. No secret
  push --remote R --sha S --server-url U
                                    push main, the tag and `stable` in one atomic push, as the App ($APP_TOKEN). With
                                    RELEASE_DRY_RUN=true the same push asks the remote and moves nothing
  notes --remote R --out F          write the GitHub Release notes of the newest v<x.y.z> tag, and the tag as the step
                                    output `tag` (empty when there is nothing to publish). No secret

`check` and `commit` read what `plan` decided from $RELEASE_BUMP, $RELEASE_VERSION and $RELEASE_NOTES (base64). The
`plan` job ran the merged code, so each value is checked before its first use, and neither the notes nor an unchecked
value is ever printed: a log line that starts with `::` is a command to the runner. The merged range also decides the
kind of every file, so a manifest or a CHANGELOG.md that is a link, or lies under one, is refused, and no git hook runs.

Exit codes: 0 done or nothing to do, 1 a rule failed or the push was refused, 2 the inputs are inconsistent.
"""
import argparse
import base64
import binascii
import glob
import json
import os
import re
import subprocess
import sys

FIRST_VERSION = "1.0.0"
FIRST_NOTES = "First versioned release"
SEED = "Versions start at 1.0.0. Each release lists its user-facing changes; the tag is the source of truth."
SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
TAG = re.compile(r"^v(\d+\.\d+\.\d+)$")
BUMPS = ("patch", "minor", "major")
# The notes travel as one environment value, which Linux caps at 128 KiB; base64 adds a third.
NOTES_LIMIT = 64 * 1024
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")  # every control character but tab and newline


class ReleaseError(Exception):
    """A rule failed. `code` is the exit status: 1 a rule, 2 inconsistent inputs."""

    def __init__(self, message, code=1, plan=None):
        Exception.__init__(self, message)
        self.code = code
        self.plan = plan  # the plan the failure came with, when there is one (the `plan` command prints it)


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


def own_file(root, *parts):
    """The path of a file of the checkout; ReleaseError when it is a link or lies under one. An edit through a link
    lands where the link points, and one that lands in .git/config makes the next git command run a program."""
    path = os.path.join(root, *parts)
    if os.path.realpath(path) != os.path.join(os.path.realpath(root), *parts):
        raise ReleaseError("%s is a link or lies under one" % os.path.join(*parts), 2)
    return path


def manifest_paths(root):
    found = glob.glob(os.path.join(root, "plugins", "*", ".claude-plugin", "plugin.json"))
    return [own_file(root, *os.path.relpath(path, root).split(os.sep)) for path in sorted(found)]


def changelog_path(root):
    return own_file(root, "CHANGELOG.md")


def read_versions(root):
    """{relative manifest path: version string, "" when it has none}."""
    out = {}
    for path in manifest_paths(root):
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        v = data.get("version") if isinstance(data, dict) else None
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
    path = changelog_path(root)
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


def changelog_section(root, version):
    """The body of version's CHANGELOG section (without its heading), or None."""
    path = changelog_path(root)
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as fh:
        return changelog_text_section(fh.read(), version)


def changelog_text_section(text, version):
    m = re.search(r"^## v?%s\b.*\n" % re.escape(version), text, re.M)
    if not m:
        return None
    rest = text[m.end():]
    n = re.search(r"^## ", rest, re.M)
    return (rest[:n.start()] if n else rest).strip("\n") + "\n"


def git(root, *args, check=True, ident=None, env=None, stdin=None):
    """Run git in `root`; `ident` is (name, email) for commands that record an author or committer, `env` the whole
    environment of the child (default: this process's), `stdin` text for it to read. No hook runs: a hook of the push
    would hold the token."""
    cmd = ["git", "-c", "core.hooksPath=" + os.devnull]
    if ident:
        cmd += ["-c", "user.name=" + ident[0], "-c", "user.email=" + ident[1]]
    proc = subprocess.run(cmd + ["-C", root] + list(args), capture_output=True, encoding="utf-8", env=env,
                          input=stdin or "")
    if check and proc.returncode != 0:
        raise ReleaseError("git %s failed: %s" % (" ".join(args), (proc.stderr or proc.stdout).strip()))
    return proc


def agreed_version(root):
    """The one version every manifest carries; ReleaseError (exit 2) naming the files when they disagree or lack one."""
    versions = read_versions(root)
    if not versions:
        raise ReleaseError("no plugin manifest under %s" % root, 2)
    missing = sorted(f for f, v in versions.items() if not v)
    if missing:
        raise ReleaseError("no version in: %s" % ", ".join(missing), 2)
    if len(set(versions.values())) != 1:
        raise ReleaseError("the manifests disagree on the version: %s"
                           % ", ".join("%s=%s" % kv for kv in sorted(versions.items())), 2)
    return next(iter(versions.values()))


def apply_release(root, version, notes, date):
    write_version(root, version)
    prepend_changelog(root, "## %s (%s)\n\n%s" % (version, date, notes))


def remote_tags(remote, root):
    """{tag name: commit sha} for the v* tags on the remote (the peeled commit for an annotated tag)."""
    out = git(root, "ls-remote", "--tags", remote).stdout
    plain, peeled = {}, {}
    for line in out.splitlines():
        sha, _, ref = line.partition("\t")
        if not ref.startswith("refs/tags/v"):
            continue
        if ref.endswith("^{}"):
            peeled[ref[len("refs/tags/"):-3]] = sha
        else:
            plain[ref[len("refs/tags/"):]] = sha
    return {name: peeled.get(name, sha) for name, sha in plain.items()}


def newest_tag(tags):
    """(tag name, commit) of the highest v<x.y.z> tag, or None when the remote has no v* tag at all."""
    if not tags:
        return None
    semver = [(tuple(int(x) for x in TAG.match(t).group(1).split(".")), t) for t in tags if TAG.match(t)]
    if not semver:
        raise ReleaseError("the remote has v* tags but none is v<x.y.z>: %s" % ", ".join(sorted(tags)), 2)
    name = max(semver)[1]
    return name, tags[name]


def remote_main(remote, root):
    out = git(root, "ls-remote", remote, "refs/heads/main").stdout.split()
    return out[0] if out else None


def release_message(version, notes):
    return "chore(release): v%s\n\n%s" % (version, notes)


def restore(root, sha, tag=None):
    if tag:
        git(root, "tag", "-d", tag, check=False)
    git(root, "reset", "-q", "--hard", sha, check=False)
    if git(root, "ls-files", "--error-unmatch", "CHANGELOG.md", check=False).returncode != 0:
        path = os.path.join(root, "CHANGELOG.md")
        if os.path.exists(path):
            os.unlink(path)


def stable_problem(root, remote, sha):
    """A one-line reason the remote `stable` branch cannot fast-forward to `sha`, or None (absent, or an ancestor).
    A diverged `stable` makes every release's atomic push fail, so it is checked before anyone is asked to approve."""
    out = git(root, "ls-remote", remote, "refs/heads/stable").stdout.split()
    if not out:
        return None
    if git(root, "merge-base", "--is-ancestor", out[0], sha, check=False).returncode != 0:
        git(root, "fetch", "-q", remote, "refs/heads/stable", check=False)
        if git(root, "merge-base", "--is-ancestor", out[0], sha, check=False).returncode != 0:
            return "remote stable (%s) is not an ancestor of %s: a release cannot fast-forward it" % (out[0][:7], sha[:7])
    return None


def checked_plan(root, bump, version, notes_b64):
    """(version, notes) of the planned release, or a ReleaseError when a value is not what this checkout's next release
    can be. The messages name no value: until this returns, none of them is trusted."""
    if bump not in BUMPS:
        raise ReleaseError("the planned bump is not one of %s" % ", ".join(BUMPS))
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ReleaseError("the planned version is not a x.y.z version")
    changelog_path(root)
    current = agreed_version(root)
    if version != next_version(current, bump):
        raise ReleaseError("the planned version is not the %s release after %s" % (bump, current))
    try:
        notes = base64.b64decode(notes_b64, validate=True).decode("utf-8")
    except (binascii.Error, ValueError):
        raise ReleaseError("the planned notes are not base64 of UTF-8 text")
    if not notes.strip():
        raise ReleaseError("the planned notes are empty")
    if len(notes.encode("utf-8")) > NOTES_LIMIT:
        raise ReleaseError("the planned notes are over the %d-byte limit" % NOTES_LIMIT)
    if CONTROL.search(notes):
        raise ReleaseError("the planned notes hold a control character")
    if re.search(r"^## ", notes, re.M):
        raise ReleaseError("the planned notes hold a `## ` heading, which would read as another version's section")
    return version, notes


def plan_from_env(root):
    return checked_plan(root, *(os.environ.get(k, "") for k in ("RELEASE_BUMP", "RELEASE_VERSION", "RELEASE_NOTES")))


def at_commit(root, sha):
    head = git(root, "rev-parse", "HEAD").stdout.strip()
    if head != sha:
        raise ReleaseError("the checkout is at %s, not --sha %s" % (head[:7], sha[:7]))


def moved_on(remote, root, sha):
    """True, with a line that says so, when remote main is not at the tested `sha`."""
    tip = remote_main(remote, root)
    if tip == sha:
        return False
    print("main is at %s, not the tested %s: nothing to release here, the newer run covers this range"
          % ((tip or "nothing")[:7], sha[:7]))
    return True


def dry_run():
    """Whether RELEASE_DRY_RUN asks for a dry run. Only empty, `false` and `true` are read, so that a mistyped `true`
    stops the job and never releases for real."""
    value = os.environ.get("RELEASE_DRY_RUN", "")
    if value not in ("", "false", "true"):
        raise ReleaseError("RELEASE_DRY_RUN must be empty, `false` or `true`", 2)
    return value == "true"


def check_release(root, args):
    # first: the stale path below returns early, and the GitHub Release step still runs after it
    print("dry run: %s" % ("on" if dry_run() else "off"))
    if moved_on(args.remote, root, args.sha):
        emit_output("state", "stale")
        return 0
    at_commit(root, args.sha)
    version, _notes = plan_from_env(root)
    newest = newest_tag(remote_tags(args.remote, root))
    if newest is None or newest[0] != "v" + agreed_version(root):
        raise ReleaseError("the newest tag on the remote is not the version the manifests carry")
    print("check: ready to release v%s on %s" % (version, args.sha[:7]))
    emit_output("state", "ready")
    return 0


def commit_release(root, args):
    at_commit(root, args.sha)
    version, notes = plan_from_env(root)
    ident = (args.bot_name, args.bot_email)
    tag = "v" + version
    apply_release(root, version, notes, args.date)
    git(root, "add", "CHANGELOG.md", *sorted(read_versions(root)))
    git(root, "commit", "-q", "-F", "-", ident=ident, stdin=release_message(version, notes))
    git(root, "tag", "-a", tag, "-m", tag, ident=ident)
    print("commit: %s at %s" % (tag, git(root, "rev-parse", "--short", "HEAD").stdout.strip()))
    return 0


def auth_env(token, server_url, env):
    """`env` plus the header that signs a git request to `server_url` in as the App: the one actions/checkout writes to
    a config file, passed as environment variables so it is in no file and no argument list."""
    n = int(env.get("GIT_CONFIG_COUNT") or 0)
    return dict(env, **{"GIT_CONFIG_COUNT": str(n + 1),
                        "GIT_CONFIG_KEY_%d" % n: "http.%s/.extraheader" % server_url.rstrip("/"),
                        "GIT_CONFIG_VALUE_%d" % n: "AUTHORIZATION: basic " + basic_credential(token)})


def basic_credential(token):
    return base64.b64encode(("x-access-token:" + token).encode("utf-8")).decode("ascii")


def push_release(root, args):
    # taken out before the first child starts: every git below inherits this process's environment
    token = os.environ.pop("APP_TOKEN", "")
    if not token:
        raise ReleaseError("APP_TOKEN is empty: the push needs the release App's token", 2)
    if os.environ.get("GITHUB_ACTIONS") == "true":
        # the runner masks the token it minted, not this encoding of it
        print("::add-mask::" + basic_credential(token), flush=True)
    dry = dry_run()
    sha, version = args.sha, agreed_version(root)
    tag = "v" + version
    parent, tagged, head = (git(root, "rev-parse", "--verify", "-q", ref, check=False).stdout.strip()
                            for ref in ("HEAD^", tag + "^{commit}", "HEAD"))
    if parent != sha or tagged != head:
        raise ReleaseError("HEAD is not the release commit of %s on %s" % (tag, sha[:7]))
    if moved_on(args.remote, root, sha):
        restore(root, sha, tag)
        return 0
    refspecs = ["HEAD:refs/heads/main", "HEAD:refs/heads/stable", "refs/tags/%s:refs/tags/%s" % (tag, tag)]
    proc = git(root, "push", "--atomic", *(["--dry-run"] if dry else []), args.remote, *refspecs, check=False,
               env=auth_env(token, args.server_url, os.environ))
    if proc.returncode != 0:
        return _refused(root, args.remote, sha, tag, proc)
    if dry:
        restore(root, sha, tag)
        print("push (dry run): signed in, and %s would fast-forward main and stable; nothing moved, and the remote's "
              "rulesets were not asked" % tag)
        return 0
    print("push: released %s at %s" % (tag, head[:7]))
    return 0


def _refused(root, remote, sha, tag, proc):
    """A refused push: exit 0 when main moved meanwhile, else the reason as an error. The local commit and tag go first:
    `notes` would otherwise read this run's tag in place of the one the newer run pushed under the same name."""
    restore(root, sha, tag)
    problem = stable_problem(root, remote, sha)
    if problem:
        raise ReleaseError("the push was refused and %s" % problem)
    moved = remote_main(remote, root)
    if moved and moved != sha:
        print("push: the push was refused and main has moved to %s: the newer run releases this range too" % moved[:7])
        return 0
    raise ReleaseError("the push was refused: %s" % (proc.stderr or proc.stdout).strip())


def emit_output(key, value):
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("%s=%s\n" % (key, value))


def release_notes(root, tag):
    """The notes of `tag`: its CHANGELOG section as the tag holds it, else as the working tree does; None when neither
    has one."""
    version = tag[1:]
    proc = git(root, "show", "%s:CHANGELOG.md" % tag, check=False)
    section = changelog_text_section(proc.stdout, version) if proc.returncode == 0 else None
    if section is None:
        section = changelog_section(root, version)
    if section is None and version == FIRST_VERSION:
        return FIRST_NOTES + "\n"
    return section


def notes_step(root, args):
    newest = newest_tag(remote_tags(args.remote, root))
    tag = newest[0] if newest else ""
    notes = release_notes(root, tag) if tag else None
    if not tag:
        print("notes: no release tag yet")
    elif notes is None:
        print("notes: no notes for %s in this checkout: the newer run that made it creates the Release" % tag)
        tag = ""
    else:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(notes)
    emit_output("tag", tag)
    return 0


def one_line(text):
    """`text` as one log line the runner takes for text: an error can quote a manifest or git's output, and `##[` is a
    runner command anywhere in a line, `::` at its start."""
    return " ".join(text.split()).replace("##[", "## [")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="release_push.py", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    commands = {"check": (check_release, ("remote", "sha")),
                "commit": (commit_release, ("sha", "date", "bot-name", "bot-email")),
                "push": (push_release, ("remote", "sha", "server-url")),
                "notes": (notes_step, ("remote", "out"))}
    for name, (_run, flags) in commands.items():
        sp = sub.add_parser(name)
        sp.add_argument("--root", default=".")
        for flag in flags:
            sp.add_argument("--" + flag, required=True)
    args = ap.parse_args(argv)
    try:
        return commands[args.cmd][0](os.path.abspath(args.root), args)
    except ReleaseError as err:
        print("release_push.py: %s" % one_line(str(err)), file=sys.stderr)
        return err.code
    except (OSError, ValueError) as err:  # a manifest or CHANGELOG.md of the merged range that does not read as one
        print("release_push.py: %s" % one_line(str(err)), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
