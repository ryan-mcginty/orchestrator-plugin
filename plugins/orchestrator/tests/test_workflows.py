"""Checks on .github/workflows/*.yml (line-based; no YAML library) and on tools/ci-suites.sh.

The rules these hold are the repo's CI rules: every `uses:` pinned to a full commit SHA, every `container:` image
pinned by digest, no `pull_request_target`, no `workflow_run`, read-only top-level permissions, no secret or environment
outside the `release` job, a schedule and the code-scanning upload permission in codeql.yml alone, `set -eu` in every `run:` step, and a PR's title or body never interpolated into a script. `tools/ci-suites.sh` must fail on a suite whose
exit is 0 but whose own pass line is missing or says a failure (a suite once shipped `1 failed` beside `EXIT=0`).
"""
import glob
import os
import re
import shutil
import subprocess
import tempfile
import textwrap
import unittest

from gitfix import GitCase, git
from test_release import release  # tools/release.py, loaded once, by the module that tests it

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
WORKFLOWS = os.path.join(REPO, ".github", "workflows")
CI = os.path.join(WORKFLOWS, "ci.yml")
PR_META = os.path.join(WORKFLOWS, "pr-meta.yml")
CODEQL = os.path.join(WORKFLOWS, "codeql.yml")
SUITES = os.path.join(REPO, "tools", "ci-suites.sh")
CLASSIFY = os.path.join(REPO, "tools", "ci-classify.py")
DEPENDABOT = os.path.join(REPO, ".github", "dependabot.yml")
# the heavy jobs a Markdown-only pull request skips; the Linux unit and lane jobs, leak and pr-meta always run
HEAVY_JOBS = ("unit-macos", "lane-macos", "acceptance")
# !cancelled() and not always(): a failed `changes` leaves docs_only empty, which is not 'true', so the heavy jobs run
DOCS_ONLY_IF = ("${{ !cancelled() && (github.event_name != 'pull_request' || "
                "needs.changes.outputs.docs_only != 'true') }}")
# a push to main, and not in a fork: a fork's own push has no App secret and would only fail
RELEASE_IF = "github.event_name == 'push' && github.ref == 'refs/heads/main' && !github.event.repository.fork"
# `release` also needs `plan` to have found a level to release
RELEASE_JOB_IF = RELEASE_IF + " && needs.plan.outputs.bump != ''"
# a push runs in its own group, so a release waiting for approval does not hold or cancel later runs on main
PUSH_GROUP = "ci-${{ github.event_name == 'push' && github.run_id || github.ref }}"


def read(path):
    # not splitlines(): it also ends a line at a form feed or U+2028, which syntax_problems must see
    with open(path, encoding="utf-8") as fh:
        return fh.read().split("\n")


def workflow_files():
    # GitHub runs .yml and .yaml alike; test_only_yml_or_yaml_files_exist keeps anything else out of the folder
    return sorted(glob.glob(os.path.join(WORKFLOWS, "*.yml")) + glob.glob(os.path.join(WORKFLOWS, "*.yaml")))


# text an outsider controls: a PR's title, body or branch, a pushed commit's message
UNTRUSTED = (r"\$\{\{\s*github\.(event\.pull_request\.(title|body|head\.(ref|label))|head_ref|"
             r"event\.head_commit\.message|event\.commits)")


def strip_comment(value):
    return re.sub(r"\s+#.*$", "", value).strip()


def job_blocks(lines):
    """{job id: [lines]} for the top-level `jobs:` mapping (two-space-indented ids)."""
    jobs, current, in_jobs = {}, None, False
    for line in lines:
        if re.match(r"^jobs:\s*$", line):
            in_jobs, current = True, None
            continue
        if in_jobs and re.match(r"^[^\s#]", line):
            in_jobs, current = False, None
        if in_jobs:
            m = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
            if m:
                current = m.group(1)
                jobs[current] = []
            elif current is not None:
                jobs[current].append(line)
    return jobs


def dependabot_entries(lines):
    """The `updates:` entries of a dependabot.yml (line-parsed) as {key: value} dicts of their scalar keys: each entry
    starts at a `- package-ecosystem:` line."""
    entries = []
    for l in lines:
        m = re.match(r"^\s*(- )?(package-ecosystem|directory|interval|prefix):\s*(.*)$", l)
        if not m:
            continue
        if m.group(2) == "package-ecosystem":
            entries.append({})
        if entries:
            entries[-1][m.group(2)] = strip_comment(m.group(3)).strip("\"'")
    return entries


DEPENDABOT_WANT = [{"package-ecosystem": "github-actions", "directory": "/"},
                   {"package-ecosystem": "pip", "directory": "/tools"}]


def dependabot_problems(lines):
    """What is wrong with a dependabot.yml (line-parsed): it must update github-actions at `/` and pip at `/tools`,
    each monthly, with commits prefixed `ci`, the one prefix whose `ci(deps): ...` title `check-title` accepts as a
    non-releasing change."""
    entries = dependabot_entries(lines)
    problems = []
    if [{k: e.get(k) for k in ("package-ecosystem", "directory")} for e in entries] != DEPENDABOT_WANT:
        problems.append("updates: want %r, found %r" % (DEPENDABOT_WANT, entries))
    for e in entries:
        for key, want in (("interval", "monthly"), ("prefix", "ci")):
            if e.get(key) != want:
                problems.append("%s %s: want %r, found %r" % (e.get("package-ecosystem"), key, want, e.get(key)))
    # the parser's own messages say what is wrong; the exact-text check backstops every line it skipped
    return problems or dependabot_shape_problems(lines)


DEPENDABOT_TEXT = """version: 2
updates:
  - package-ecosystem: github-actions
    directory: /
    schedule:
      interval: monthly
    groups:
      actions:
        patterns: ["*"]
    commit-message:
      prefix: ci
      include: scope
  - package-ecosystem: pip
    directory: /tools
    schedule:
      interval: monthly
    groups:
      lint-tools:
        patterns: ["*"]
    commit-message:
      prefix: ci
      include: scope""".splitlines()


def dependabot_shape_problems(lines):
    """The parser above skips a line it cannot read, so a config it misreads can pass it. This check reads nothing: the
    non-blank, non-comment lines must equal DEPENDABOT_TEXT, so any other key, quoting, flow style or duplicate is a
    problem. A deliberate edit of the config edits DEPENDABOT_TEXT in the same change."""
    kept = [(n, l.rstrip(" ")) for n, l in enumerate(lines, 1) if l.strip() and not l.lstrip().startswith("#")]
    if [l for _, l in kept] == DEPENDABOT_TEXT:
        return []
    differs = [n for (n, l), want in zip(kept, DEPENDABOT_TEXT) if l != want]
    at = differs[0] if differs else (kept[len(DEPENDABOT_TEXT)][0] if len(kept) > len(DEPENDABOT_TEXT) else len(lines))
    return ["dependabot.yml differs from the shape this test pins (edit DEPENDABOT_TEXT with the config): "
            "first difference at line %d" % at]


def container_pin_problems(lines, name):
    """Every `container:` value (a scalar, or the `image:` key under a mapping) must be an image pinned by digest."""
    pin = re.compile(r"^[\w./-]+(:[\w.-]+)?@sha256:[0-9a-f]{64}$")
    problems, in_mapping, count = [], False, 0
    for i, line in enumerate(lines, 1):
        if line.lstrip().startswith("#"):
            continue
        m = re.match(r"^(\s*)container:\s*(.*)$", line)
        if m:
            value = strip_comment(re.sub(r"^#.*$", "", m.group(2)))
            if value:
                in_mapping = False
            else:
                in_mapping = len(m.group(1))
                continue
        elif in_mapping is not False:
            m = re.match(r"^(\s*)image:\s*(.*)$", line)
            if not m or len(m.group(1)) <= in_mapping:
                if line.strip() and len(line) - len(line.lstrip()) <= in_mapping:
                    in_mapping = False
                continue
            value = strip_comment(m.group(2))
            in_mapping = False
        else:
            continue
        count += 1
        if not pin.match(value.strip("\"'")):
            problems.append("%s:%d: container %r is not pinned by digest (name@sha256:<64 hex>)" % (name, i, value))
    return problems, count


# what one named file may do beyond the rules every workflow keeps; a file or job not named here gets nothing extra
EXTRA_TRIGGERS = {"codeql.yml": {"schedule"}}
# Accepted under REVIEW.md, Security lens, "Guards and workflows": codeql.yml alone has `schedule`, because a new CodeQL
# query finds something in unchanged code only when a scan runs without a push, and `security-events: write`, because
# code scanning takes no upload from main without it. The permission reaches code scanning results only, a pull request
# from a fork never gets it, and no step of that workflow runs code from a pull request.
WRITES = {"ci.yml": ("permission-contents: write", "permission-workflows: write"),
          "codeql.yml": ("security-events: write",)}
JOB_PERMISSIONS = {("codeql.yml", "analyze"): ["contents: read", "security-events: write"]}


def syntax_problems(lines, name):
    """The rules here read a workflow line by line, so a form they cannot read would pass them all. Outside a block scalar
    (`run: |`) every line must be a comment, a plain `key: value` or a `- value`: a quoted or spaced key, a flow mapping,
    an anchor, alias or tag, an escape, a value continued on the next line, a comment after a key with no value and any
    whitespace but a space are refused. A `- value` line is taken as a list item, whatever stands above it."""
    problems, scalar = [], None
    for n, l in enumerate(lines, 1):
        if re.search(r"[^\S ]", l):
            problems.append("%s:%d: whitespace other than a space" % (name, n))
            continue
        if not l.strip():
            continue
        if scalar is not None and len(l) - len(l.lstrip()) > scalar:
            continue
        scalar = None
        if l.lstrip().startswith("#"):
            continue
        m = re.match(r"^( *(?:- )*)(?:([A-Za-z_][\w-]*):(?: +(.*))?|(?<=- )([\w./-]+))$", l)
        if not m:
            problems.append("%s:%d: not a plain `key: value`: %s" % (name, n, l.strip()))
            continue
        value = strip_comment(m.group(3) or "")
        if re.match(r"^[|>][+-]?$", value):
            scalar = len(m.group(1))
        elif not re.match(r"""^([^\s"'\[{&*!|>%@`#].*|"[^"\\]*"|'[^']*'|\[[\w./, *"-]*\])?$""", value):
            problems.append("%s:%d: a value this test cannot read: %s" % (name, n, value))
    return problems


def pin_problems(lines, name):
    """(problems, `uses:` seen): every action is pinned to a full commit SHA."""
    found = [(n, m.group(1)) for n, m in ((n, re.match(r"^\s*-?\s*uses:\s*(.+)$", l)) for n, l in enumerate(lines, 1)) if m]
    return ["%s:%d is not pinned to a 40-hex SHA" % (name, n) for n, v in found
            if not re.match(r"^[\w./-]+@[0-9a-f]{40}$", strip_comment(v))], len(found)


def secret_problems(lines, name):
    """A secret or an environment is named only in ci.yml's release job. The word `secrets` counts anywhere in a line, a
    trailing `#` included: an expression inside a shell comment is still filled in."""
    release = set(id(l) for l in job_blocks(lines).get("release", [])) if name == "ci.yml" else set()
    return ["%s: secret/environment outside the release job: %s" % (name, l.strip()) for l in lines
            if not l.lstrip().startswith("#") and re.search(r"\bsecrets\b|^\s*environment:", l) and id(l) not in release]


def trigger_problems(lines, name):
    """The workflow's `on:` is one block naming pull_request and push only, plus the file's own EXTRA_TRIGGERS."""
    idx = [i for i, l in enumerate(lines) if re.match(r"^on:\s*$", l)]
    if len(idx) != 1:
        return ["%s needs one block-form `on:`" % name]
    keys = set()
    for l in lines[idx[0] + 1:]:
        if re.match(r"^[^\s#]", l):
            break
        m = re.match(r"^  ([a-z_]+):", l)
        if m:
            keys.add(m.group(1))
    if not keys:
        return ["%s: no trigger found" % name]
    return ["%s: trigger %s" % (name, k) for k in sorted(keys - {"pull_request", "push"} - EXTRA_TRIGGERS.get(name, set()))]


def write_problems(lines, name):
    """Every line that says `write` is one that WRITES gives this file."""
    return ["%s:%d grants write" % (name, n) for n, l in enumerate(lines, 1)
            if not l.lstrip().startswith("#") and re.search(r"\bwrite(-all)?\b", strip_comment(l))
            and strip_comment(l) not in WRITES.get(name, ())]


def top_permission_problems(lines, name):
    """The one top-level `permissions:` block is `contents: read`."""
    idx = [i for i, l in enumerate(lines) if re.match(r"^permissions:\s*$", l)]
    if len(idx) != 1:
        return ["%s needs one top-level `permissions:` block" % name]
    block = []
    for l in lines[idx[0] + 1:]:
        if re.match(r"^[^\s#]", l):
            break
        if l.strip() and not l.lstrip().startswith("#"):
            block.append(l.strip())
    return [] if block == ["contents: read"] else ["%s: top-level permissions %s" % (name, block)]


def job_permission_problems(lines, name):
    """A job's own `permissions:` block is `contents: read`, or what JOB_PERMISSIONS gives that job of that file."""
    problems = []
    for job, body in job_blocks(lines).items():
        for i, l in enumerate(body):
            if re.match(r"^    permissions:\s*$", l):
                block = []
                for m in body[i + 1:]:
                    if re.match(r"^\s{0,4}[^\s#]", m):
                        break
                    if m.strip() and not m.lstrip().startswith("#"):
                        block.append(m.strip())
                if block != JOB_PERMISSIONS.get((name, job), ["contents: read"]):
                    problems.append("%s job %s: permissions %s" % (name, job, block))
    return problems


# read from the scanned checkout with no input naming them: model packs (which can mark a function as safe), and the
# extractor's settings under either of the names LGTM gave them
STEERING = (os.path.join(".github", "codeql"), "lgtm.yml", ".lgtm.yml")


def steering_files(root):
    return [rel for rel in STEERING if os.path.lexists(os.path.join(root, rel))]


CODEQL_TEXT = """\
name: CodeQL
on:
  pull_request:
  push:
    branches: [main]
  schedule:
    - cron: "23 5 * * 1"
permissions:
  contents: read
concurrency:
  group: codeql-${{ github.event_name == 'pull_request' && github.ref || github.run_id }}
  cancel-in-progress: ${{ github.event_name == 'pull_request' }}
jobs:
  analyze:
    name: Analyze (${{ matrix.language }})
    runs-on: ubuntu-latest
    timeout-minutes: 20
    permissions:
      contents: read
      security-events: write
    strategy:
      fail-fast: false
      matrix:
        language: [actions, python]
    steps:
      - uses: actions/checkout@PIN
        with:
          persist-credentials: false
      - uses: github/codeql-action/init@PIN
        with:
          languages: ${{ matrix.language }}
          build-mode: none
      - uses: github/codeql-action/analyze@PIN
        with:
          category: /language:${{ matrix.language }}""".splitlines()


def codeql_version_problems(lines):
    """The shape reads every pin as `@PIN`, so it cannot see init and analyze at two versions, which the action refuses."""
    pins = [m.groups() for m in (re.search(r"uses: github/codeql-action/(\w+)@([0-9a-f]{40})", l) for l in lines) if m]
    if [p[0] for p in pins] == ["init", "analyze"] and pins[0][1] == pins[1][1]:
        return []
    return ["codeql.yml needs init and analyze at one version, found %s" % pins]


def codeql_shape_problems(lines):
    """The other rules read a workflow line by line and miss what they cannot parse. codeql.yml holds a write permission
    and runs on a fork's pull request, so its non-blank, non-comment lines must also equal CODEQL_TEXT, which has no
    secret, environment, `run:` step or config file. An action's `@<full SHA> # v<x.y.z>` reads as `@PIN`, so a version
    bump needs no edit here; any other deliberate edit changes CODEQL_TEXT with it."""
    kept = [(n, re.sub(r"@[0-9a-f]{40} # v\d+\.\d+\.\d+$", "@PIN", l.rstrip(" "))) for n, l in enumerate(lines, 1)
            if l.strip() and not l.lstrip().startswith("#")]
    for i, (n, l) in enumerate(kept):
        if i >= len(CODEQL_TEXT) or l != CODEQL_TEXT[i]:
            return ["codeql.yml differs from the shape this test pins at line %d: %s" % (n, l.strip())]
    return [] if len(kept) == len(CODEQL_TEXT) else ["codeql.yml ends before the shape this test pins does"]


class WorkflowRuleTests(unittest.TestCase):
    def test_there_are_workflows(self):
        self.assertTrue(os.path.isfile(CI), "no .github/workflows/ci.yml")

    def test_every_uses_is_pinned_to_a_full_sha(self):
        for path in workflow_files():
            problems, seen = pin_problems(read(path), os.path.basename(path))
            self.assertEqual(problems, [])
            self.assertGreater(seen, 0, "%s: no `uses:` line found: the pin check ran over nothing" % path)

    def test_every_line_is_a_form_these_rules_read(self):
        for path in workflow_files():
            self.assertEqual(syntax_problems(read(path), os.path.basename(path)), [])

    def test_a_form_these_rules_cannot_read_is_refused_in_every_workflow(self):
        for path in workflow_files():
            text = "\n".join(read(path))
            for old, new in (
                    ("on:\n", 'on:\n  "schedule":\n'),
                    ("on:\n", "on:\n  schedule :\n"),
                    ("on:\n", 'on:\n  "pull_request\\x5ftarget":\n'),
                    ("on:\n", "on:\n  ? schedule\n"),
                    ("jobs:\n", 'jobs:\n  "evil":\n'),
                    ("jobs:\n", "jobs:\n  evil: {permissions: {contents: write}, steps: [{uses: evil/x@main}]}\n"),
                    ("jobs:\n", "jobs:\n  evil: &a\n"),
                    ("jobs:\n", "jobs:\n  evil: # x\n"),
                    ("jobs:\n", "jobs: # x\n"),
                    ("jobs:\n", "jobs:\n  evil: *a\n"),
                    ("jobs:\n", "jobs:\n  <<: *a\n"),
                    ("permissions:\n", 'permissions:\n  packages: "wr\\x69te"\n'),
                    ("permissions:\n", "permissions:\n  packages: !!str read\n"),
                    ("    steps:\n", "    steps:\n      - {uses: evil/x@main}\n"),
                    ("    steps:\n", '    steps:\n      - "uses": evil/x@main\n'),
                    ("    steps:\n", "    steps:\n      - uses:\n          evil/x@main\n"),
                    ("    steps:\n", "    steps:\n\u00a0\n"),
                    ("    steps:\n", "    steps:\n\t# x\n"),
                    ("    steps:\n", "    steps:\n      # x\u2028      - run: x\n")):
                self.assertIn(old, text)
                self.assertEqual(len(syntax_problems(text.replace(old, new, 1).split("\n"), "x.yml")), 1, (path, new))

    def test_triggers_are_pull_request_and_push_only(self):
        # and `schedule` in codeql.yml alone
        for path in workflow_files():
            self.assertEqual(trigger_problems(read(path), os.path.basename(path)), [])

    def test_no_pull_request_target_and_no_workflow_run(self):
        for path in workflow_files():
            text = "\n".join(l for l in read(path) if not l.lstrip().startswith("#"))
            self.assertNotIn("pull_request_target", text, path)
            self.assertNotIn("workflow_run", text, path)

    def test_top_level_permissions_read_only(self):
        for path in workflow_files():
            self.assertEqual(top_permission_problems(read(path), os.path.basename(path)), [])

    def test_a_comment_at_the_margin_ends_no_block(self):
        text = "\n".join(read(CI))
        planted = text.replace("on:\n", "on:\n# x\n  issue_comment:\n", 1).split("\n")
        self.assertEqual(trigger_problems(planted, "ci.yml"), ["ci.yml: trigger issue_comment"])
        planted = text.replace("  contents: read\n", "  contents: read\n# x\n  packages: read\n", 1).split("\n")
        self.assertEqual(len(top_permission_problems(planted, "ci.yml")), 1)
        planted = text + "\n# x\n  evil:\n    permissions:\n# x\n      actions: read\n"
        self.assertEqual(len(job_permission_problems(planted.split("\n"), "ci.yml")), 1)
        # and a comment under a right block is no permission
        for old in ("permissions:\n  contents: read\n", "    permissions:\n      contents: read\n"):
            self.assertIn(old, text)
            planted = text.replace(old, old + "    # x\n").split("\n")
            self.assertEqual(top_permission_problems(planted, "ci.yml") + job_permission_problems(planted, "ci.yml"), [])

    def test_a_line_ends_only_at_a_newline(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "x.yml")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("a: b\u2028\nc: d\x0c\n")
            self.assertEqual(len(syntax_problems(read(path), "x.yml")), 2)

    def test_only_yml_or_yaml_files_exist(self):
        for name in os.listdir(WORKFLOWS):
            self.assertRegex(name, r"\.ya?ml$", "unexpected file in .github/workflows: " + name)

    def test_dependabot_config_shape(self):
        self.assertTrue(os.path.isfile(DEPENDABOT), "no .github/dependabot.yml")
        self.assertEqual(dependabot_problems(read(DEPENDABOT)), [])
        # the title its prefix produces is one pr-meta accepts, and it releases nothing
        self.assertEqual(release.check_title("ci(deps): bump the actions group with 3 updates", ""), "nothing")

    def test_a_dependabot_config_with_another_prefix_is_reported(self):
        good = read(DEPENDABOT)
        for prefix in ("chore", "build"):
            planted = [re.sub(r"prefix: ci\b", "prefix: " + prefix, l) for l in good]
            self.assertEqual(len(dependabot_problems(planted)), 2, prefix)
        self.assertEqual(len(dependabot_problems([])), 1)

    def test_a_dependabot_config_without_pip_or_with_another_directory_is_reported(self):
        good = read(DEPENDABOT)
        cut = [i for i, l in enumerate(good) if "package-ecosystem: pip" in l][0]
        # the pip entry is the last one: dropping it, or pointing it elsewhere, must be caught
        self.assertEqual(len(dependabot_problems([l for l in good[:cut] if not l.lstrip().startswith("#")])), 1)
        moved = [l.replace("directory: /tools", "directory: /") for l in good]
        self.assertEqual(len(dependabot_problems(moved)), 1)

    def test_a_dependabot_config_the_line_parser_misreads_is_reported(self):
        good = read(DEPENDABOT)
        tail = ["    schedule:", "      interval: monthly", "    commit-message:", "      prefix: ci"]
        i = good.index("    directory: /tools")
        planted = {
            "quoted key with directories": ['  - "package-ecosystem": npm', '    directories: ["/"]'] + tail,
            "item starting with another key": ['  - directories: ["/"]', "    package-ecosystem: npm"] + tail,
            "flow item": ["  - {package-ecosystem: npm, directory: /, schedule: {interval: monthly}, "
                          "commit-message: {prefix: ci}}"],
            "directories in place of directory": ["  - package-ecosystem: npm", '    directories: ["/"]'] + tail,
            "a key given twice": ["  - package-ecosystem: npm", "    directory: /", "    directory: /x"] + tail,
        }
        self.assertEqual(dependabot_problems(good), [])
        for name, extra in planted.items():
            self.assertTrue(dependabot_problems(good + extra), name)
            self.assertTrue(dependabot_shape_problems(good + extra), name)
        # a key given twice inside a wanted entry, the first value the parser's last-wins read overwrites
        twice = good[:i] + ["    directory: /other"] + good[i:]
        self.assertTrue(dependabot_problems(twice), "duplicate before the real directory")
        self.assertTrue(dependabot_shape_problems(twice))
        twice = good[:i + 1] + ["    directory: /other"] + good[i + 1:]
        self.assertTrue(dependabot_problems(twice), "duplicate after the real directory")
        self.assertTrue(dependabot_shape_problems(twice))
        # a trailing no-break space is part of a YAML value, so it is not ignored like an ASCII space
        nbsp = [l + "\u00a0" if l == "      prefix: ci" else l for l in good]
        self.assertTrue(dependabot_problems(nbsp))
        self.assertEqual(dependabot_shape_problems([l + "  " for l in good]), [])
        # the message names the line of the file, comments and blank lines counted
        edited = [l.replace('patterns: ["*"]', 'patterns: ["x"]') if i == 19 else l for i, l in enumerate(good)]
        self.assertIn("at line 20", dependabot_shape_problems(edited)[0])

    def test_every_container_is_pinned_to_a_digest(self):
        seen = 0
        for path in workflow_files():
            problems, count = container_pin_problems(read(path), os.path.basename(path))
            self.assertEqual(problems, [])
            seen += count
        self.assertEqual(seen, 3, "the scan must see the three Linux jobs' containers, or it checked nothing")

    def test_a_tag_only_container_fails(self):
        problems, count = container_pin_problems(["    container: python:3.9-slim"], "x.yml")
        self.assertEqual((len(problems), count), (1, 1))

    def test_a_mapping_image_by_tag_fails(self):
        problems, count = container_pin_problems(["    container:", "      image: python:3.9-slim"], "x.yml")
        self.assertEqual((len(problems), count), (1, 1))

    def test_a_digest_pinned_container_passes(self):
        digest = "sha256:" + "0" * 64
        scalar = ["    container: python:3.9-slim@%s # 3.9-slim" % digest]
        mapping = ["    container:", "      image: python:3.9-slim@" + digest, "      options: --user 1000"]
        self.assertEqual(container_pin_problems(scalar, "x.yml"), ([], 1))
        self.assertEqual(container_pin_problems(mapping, "x.yml"), ([], 1))
        self.assertEqual(len(container_pin_problems(["    container: python@sha256:abc"], "x.yml")[0]), 1)
        # a comment at the margin does not end the mapping
        self.assertEqual(len(container_pin_problems(["    container:", "# x", "      image: python:3.9-slim"], "x.yml")[0]), 1)
        # a comment after the key is not a value: the image: line under it is the one checked
        commented = ["    container: # needs git", "      image: python:3.9-slim"]
        self.assertEqual(container_pin_problems(commented, "x.yml")[1], 1)
        self.assertEqual(len(container_pin_problems(commented, "x.yml")[0]), 1)

    def test_write_appears_only_as_the_app_token_permission_in_the_release_job(self):
        # and as the upload permission in codeql.yml
        for path in workflow_files():
            self.assertEqual(write_problems(read(path), os.path.basename(path)), [])
        ci = job_blocks(read(CI))
        self.assertEqual(mint_problems(ci["release"]), [])

    def test_job_level_permissions_are_read_only(self):
        # except the upload permission of codeql.yml's analyze job
        for path in workflow_files():
            self.assertEqual(job_permission_problems(read(path), os.path.basename(path)), [])

    def test_every_checkout_drops_its_token(self):
        for path in workflow_files():
            problems, seen = checkout_problems(read(path), os.path.basename(path))
            self.assertEqual(problems, [])
            self.assertGreater(seen, 0, "%s: the check ran over no checkout" % path)

    def test_a_checkout_that_keeps_a_token_is_caught(self):
        text = "\n".join(read(CI))
        i = text.index("\n  release:\n")
        for old, new in (("persist-credentials: false", "persist-credentials: true"),
                         ("          persist-credentials: false\n", "")):
            planted = text[:i] + text[i:].replace(old, new, 1)
            self.assertNotEqual(planted, text)
            self.assertEqual(len(checkout_problems(planted.split("\n"), "ci.yml")[0]), 1)

    def test_unit_linux_requires_the_linters_and_installs_them_with_hashes(self):
        # a dropped CI_REQUIRE_LINT or install step would make the lint suite skip, and every check would stay green
        job = "\n".join(job_blocks(read(CI))["unit-linux"])
        self.assertRegex(job, r'(?m)^\s+CI_REQUIRE_LINT:\s*"1"\s*(#.*)?$')
        self.assertRegex(job, r"pip install --require-hashes -r tools/lint-requirements\.txt")

    def test_lint_is_skipped_by_unit_macos_and_by_no_other_job(self):
        for job, lines in job_blocks(read(CI)).items():
            skipped = []
            for l in lines:
                m = re.match(r'^\s+CI_SUITES_SKIP:\s*"([^"]*)"', l)
                if m:
                    skipped = m.group(1).split()
            if job == "unit-macos":
                self.assertIn("lint", skipped, "lint runs on the Linux job only; unit-macos must say so")
            else:
                self.assertNotIn("lint", skipped, "%s skips the lint suite" % job)

    def test_ci_job_ids(self):
        jobs = job_blocks(read(CI))
        for job in ("unit-linux", "unit-macos", "lane-linux", "lane-macos", "leak", "acceptance"):
            self.assertIn(job, jobs)

    @staticmethod
    def env_of(job_lines):
        """{name: value} of every quoted `NAME: "value"` env line in a job."""
        out = {}
        for l in job_lines:
            m = re.match(r'^\s+([A-Z][A-Z_]+):\s*"([^"]*)"', l)
            if m:
                out[m.group(1)] = m.group(2)
        return out

    def test_lane_jobs_run_only_the_lane_suite_and_count_its_skips(self):
        jobs = job_blocks(read(CI))
        for job, skips in (("lane-linux", "2"), ("lane-macos", "1")):
            env = self.env_of(jobs[job])
            self.assertEqual(env.get("CI_SUITES_NAMES"), "lane", job)
            self.assertEqual(env.get("CI_REQUIRE_PY"), "3.9", job)
            self.assertEqual(env.get("CI_EXPECT_LANE_SKIPS"), skips, job)
            self.assertNotIn("CI_SUITES_SKIP", env, job)
            self.assertNotIn("CI_EXPECT_UNIT_SKIPS", env, job)

    def test_unit_jobs_skip_lane_and_keep_their_unit_skip_count(self):
        jobs = job_blocks(read(CI))
        for job in ("unit-linux", "unit-macos"):
            env = self.env_of(jobs[job])
            self.assertIn("lane", env.get("CI_SUITES_SKIP", "").split(), job)
            self.assertIn("CI_EXPECT_UNIT_SKIPS", env, job)
            self.assertNotIn("CI_EXPECT_LANE_SKIPS", env, job)
            self.assertNotIn("CI_SUITES_NAMES", env, job)

    def test_unit_and_lane_jobs_together_run_the_default_set_on_each_platform(self):
        with open(SUITES) as fh:
            text = fh.read()
        block = text.split("DEFAULT_SUITES='", 1)[1].split("'\n", 1)[0]
        default = set(l.split("|", 1)[0] for l in block.splitlines())
        jobs = job_blocks(read(CI))
        for plat, lint_elsewhere in (("linux", False), ("macos", True)):
            unit = self.env_of(jobs["unit-" + plat])
            lane = self.env_of(jobs["lane-" + plat])
            ran = default - set(unit.get("CI_SUITES_SKIP", "").split())
            ran |= set(lane["CI_SUITES_NAMES"].split())
            self.assertEqual(ran, default - ({"lint"} if lint_elsewhere else set()), plat)

    def test_lane_jobs_keep_the_setup_the_lane_suite_needs(self):
        jobs = job_blocks(read(CI))
        linux = "\n".join(jobs["lane-linux"])
        self.assertRegex(linux, r"(?m)^    container: python:3\.9-slim@sha256:[0-9a-f]{64} # 3\.9-slim\s*$")
        self.assertIn("apt-get install -y procps git", linux)
        self.assertIn('git config --global --add safe.directory "$GITHUB_WORKSPACE"', linux)
        macos = "\n".join(jobs["lane-macos"])
        self.assertRegex(macos, r"(?m)^    runs-on: macos-26\s*$")
        self.assertIn("actions/setup-python@", macos)
        for text in (linux, macos):
            self.assertRegex(text, r"(?m)^          fetch-depth: 0\s*$")
            self.assertNotIn("lint-requirements", text)

    def test_secrets_and_environment_only_under_release(self):
        for path in workflow_files():
            self.assertEqual(secret_problems(read(path), os.path.basename(path)), [])
        self.assertEqual(job_if(job_blocks(read(CI))["release"]), [RELEASE_JOB_IF])

    def test_run_steps_start_with_set_eu(self):
        runs = 0
        for path in workflow_files():
            lines = read(path)
            for i, l in enumerate(lines):
                m = re.match(r"^(\s*)-?\s*run:\s*(.*)$", l)
                if not m:
                    continue
                runs += 1
                first = m.group(2).strip()
                if first in ("|", ">", "|-", ">-"):
                    j = i + 1
                    while j < len(lines) and not lines[j].strip():
                        j += 1
                    first = lines[j].strip()
                self.assertTrue(first.startswith("set -eu"), "%s:%d run step does not start with `set -eu`" % (path, i + 1))
        self.assertGreater(runs, 0)

    def test_pr_text_never_interpolated_in_run(self):
        for path in workflow_files():
            lines = read(path)
            in_run_indent = None
            for n, l in enumerate(lines, 1):
                m = re.match(r"^(\s*)-?\s*run:", l)
                if m:
                    in_run_indent = len(m.group(1))
                    if re.search(UNTRUSTED, l):
                        self.fail("%s:%d interpolates PR text in run" % (path, n))
                    continue
                if in_run_indent is not None:
                    if l.strip() and (len(l) - len(l.lstrip())) <= in_run_indent:
                        in_run_indent = None
                    elif re.search(UNTRUSTED, l):
                        self.fail("%s:%d interpolates PR text in run" % (path, n))


class CodeqlWorkflowTests(unittest.TestCase):
    """codeql.yml is the one workflow with a write permission on a pull request's run. What it may do beyond the other
    workflows is allowed for its file name and its job, and each thing it must not do is planted here."""

    def setUp(self):
        self.text = "\n".join(read(CODEQL))

    def planted(self, old, new):
        self.assertIn(old, self.text)
        return self.text.replace(old, new, 1).split("\n")

    def test_the_file_has_the_pinned_shape(self):
        self.assertEqual(codeql_shape_problems(read(CODEQL)), [])

    def test_a_version_bump_and_a_comment_keep_the_shape(self):
        bumped = re.sub(r"@[0-9a-f]{40} # v[\d.]+", "@" + "0" * 40 + " # v9.10.11", self.text)
        self.assertNotEqual(bumped, self.text)
        self.assertEqual(codeql_shape_problems(["# a comment", ""] + bumped.split("\n")), [])

    def test_planted_violations_of_the_shape_are_caught(self):
        steps, job = "    steps:\n", "    timeout-minutes: 20\n"
        for old, new in (
                ("  pull_request:\n", "  pull_request_target:\n"),
                ("  schedule:\n", '  workflow_run:\n    workflows: ["CI"]\n  schedule:\n'),
                ("  schedule:\n", '  "pull_request_target":\n  schedule:\n'),
                (job, job + "    environment: release\n"),
                (job, job + "    env:\n      T: ${{ secrets.RELEASE_APP_KEY }}\n"),
                (steps, steps + "      - run: sh tools/ci-suites.sh\n"),
                (steps, steps + "      - uses: ./tools\n"),
                ("persist-credentials: false", "persist-credentials: true"),
                ("        with:\n          persist-credentials: false\n", ""),
                ("          build-mode: none", "          build-mode: autobuild"),
                ("          build-mode: none", "          build-mode: none\n          config-file: ./.github/codeql.yml"),
                ("language: [actions, python]", "language: [actions]"),
                ("name: Analyze (", "name: Scan ("),
                ("# v4.39.7", "# v4"),
                ("init@536ab0cf61cdc964bbc218ac93b5274e7c297b2c", "init@v4"),
                ("      security-events: write\n", "      security-events: write\n      actions: write\n"),
                ("          category: /language:${{ matrix.language }}", "")):
            self.assertEqual(len(codeql_shape_problems(self.planted(old, new))), 1, new)

    def test_a_trigger_of_codeql_yml_is_refused_elsewhere_and_no_other_is_allowed_in_it(self):
        lines = read(CODEQL)
        self.assertEqual(trigger_problems(lines, "codeql.yml"), [])
        self.assertEqual(trigger_problems(lines, "ci.yml"), ["ci.yml: trigger schedule"])
        for key in ("pull_request_target", "workflow_run", "workflow_dispatch", "issue_comment"):
            planted = self.planted("  schedule:\n", "  %s:\n  schedule:\n" % key)
            self.assertEqual(trigger_problems(planted, "codeql.yml"), ["codeql.yml: trigger " + key])
        self.assertEqual(len(trigger_problems(self.planted("on:\n", "on: [push]\n"), "codeql.yml")), 1)

    def test_a_write_is_the_upload_permission_in_codeql_yml_and_refused_elsewhere(self):
        lines = read(CODEQL)
        self.assertEqual(write_problems(lines, "codeql.yml"), [])
        self.assertEqual(len(write_problems(lines, "ci.yml")), 1)
        self.assertEqual(write_problems(read(CI), "ci.yml"), [])
        self.assertEqual(len(write_problems(read(CI), "pr-meta.yml")), 2)
        upload = "      security-events: write\n"
        for new in ("      contents: write\n", "      security-events: write-all\n",
                    "          permission-contents: write\n"):
            self.assertEqual(len(write_problems(self.planted(upload, upload + new), "codeql.yml")), 1, new)
        for new in ("    permissions: write-all\n", "    permissions: {security-events: write}\n"):
            self.assertEqual(len(write_problems(self.planted("    permissions:\n", new), "codeql.yml")), 1, new)

    def test_the_upload_permission_belongs_to_the_analyze_job_alone(self):
        lines = read(CODEQL)
        self.assertEqual(job_permission_problems(lines, "codeql.yml"), [])
        self.assertEqual(len(job_permission_problems(lines, "ci.yml")), 1)
        other = self.planted("  analyze:\n", "  upload:\n")
        self.assertEqual(len(job_permission_problems(other, "codeql.yml")), 1)
        for old, new in (("      security-events: write\n", ""), ("      contents: read\n      sec", "      sec"),
                         ("      security-events: write\n", "      security-events: write\n      packages: read\n")):
            self.assertEqual(len(job_permission_problems(self.planted(old, new), "codeql.yml")), 1, (old, new))

    def test_a_secret_or_an_environment_is_caught(self):
        job = "    timeout-minutes: 20\n"
        for new in ("    environment: release\n", "    env:\n      T: ${{ secrets.X }}\n",
                    "    env:\n      T: ${{ toJSON(secrets) }}\n"):
            self.assertEqual(len(secret_problems(self.planted(job, job + new), "codeql.yml")), 1, new)
        # a job called `release` is the release job in ci.yml only
        named = self.planted("  analyze:\n", "  release:\n    environment: release\n")
        self.assertEqual(len(secret_problems(named, "codeql.yml")), 1)

    def test_an_action_by_tag_and_a_checkout_that_keeps_its_token_are_caught(self):
        lines = read(CODEQL)
        self.assertEqual(pin_problems(lines, "codeql.yml"), ([], 3))
        self.assertEqual(checkout_problems(lines, "codeql.yml"), ([], 1))
        for sha in set(re.findall(r"@([0-9a-f]{40})", self.text)):
            self.assertEqual(len(pin_problems(self.planted("@" + sha, "@v4"), "codeql.yml")[0]), 1)
        keeps = self.planted("persist-credentials: false", "persist-credentials: true")
        self.assertEqual(len(checkout_problems(keeps, "codeql.yml")[0]), 1)

    def test_init_and_analyze_are_the_same_version(self):
        self.assertEqual(codeql_version_problems(read(CODEQL)), [])
        for step in ("init", "analyze"):
            planted = re.sub(r"(codeql-action/%s@)[0-9a-f]{40}" % step, r"\g<1>" + "0" * 40, self.text)
            self.assertEqual(len(codeql_version_problems(planted.split("\n"))), 1, step)
        self.assertEqual(len(codeql_version_problems([])), 1)

    def test_no_file_in_the_repo_steers_the_scan(self):
        self.assertEqual(steering_files(REPO), [])
        for rel in STEERING:
            with tempfile.TemporaryDirectory() as tmp:
                os.makedirs(os.path.join(tmp, rel))
                self.assertEqual(steering_files(tmp), [rel])


def block_after(lines, header, indent):
    """{key: value} of the mapping whose header line matches `header`: the `key: value` lines indented `indent` + 2."""
    for i, line in enumerate(lines):
        if re.match(header, line):
            out = {}
            for nxt in lines[i + 1:]:
                m = re.match(r"^ {%d}([a-z-]+):\s*(.*)$" % (indent + 2), nxt)
                if not m:
                    break
                out[m.group(1)] = strip_comment(m.group(2))
            return out
    raise AssertionError("no line matches %r" % header)


def step_blocks(job_lines):
    """The steps of a job, each a list of lines (a step starts at `      - `)."""
    steps, current = [], None
    for line in job_lines:
        if re.match(r"^      - ", line):
            current = [line]
            steps.append(current)
        elif current is not None and (line.startswith("        ") or not line.strip()):
            current.append(line)
        elif re.match(r"^\s{0,4}[^\s#]", line):
            current = None
    return steps


def needs_of(job_lines):
    for i, line in enumerate(job_lines):
        m = re.match(r"^    needs:\s*(.*)$", line)
        if m:
            value = strip_comment(m.group(1))
            if value.startswith("["):
                return sorted(x.strip() for x in value.strip("[]").split(",") if x.strip())
            out = []
            for nxt in job_lines[i + 1:]:
                mm = re.match(r"^      - (\S+)", nxt)
                if not mm:
                    break
                out.append(mm.group(1))
            return sorted(out)
    return None


def job_if(job_lines):
    return [strip_comment(l.split("if:", 1)[1]) for l in job_lines if re.match(r"^    if:", l)]


class FastPathTests(unittest.TestCase):
    """A Markdown-only pull request skips the macOS and acceptance jobs: the `changes` job decides, the heavy jobs read it."""

    def setUp(self):
        self.jobs = job_blocks(read(CI))
        self.assertIn("changes", self.jobs, "ci.yml has no `changes` job")
        self.changes = self.jobs["changes"]

    def classify_step(self):
        steps = [st for st in step_blocks(self.changes) if st[0].strip() == "- id: classify"]
        self.assertEqual(len(steps), 1, "`changes` needs exactly one step with id: classify")
        return steps[0]

    def test_the_heavy_jobs_wait_for_changes_and_carry_the_exact_condition(self):
        for job in HEAVY_JOBS:
            self.assertEqual(needs_of(self.jobs[job]), ["changes"], job)
            self.assertEqual(job_if(self.jobs[job]), [DOCS_ONLY_IF], job)

    def test_only_the_heavy_jobs_read_docs_only_and_the_linux_jobs_run_unconditionally(self):
        for job, lines in self.jobs.items():
            if job in HEAVY_JOBS or job == "changes":
                continue
            self.assertNotIn("docs_only", "\n".join(l for l in lines if not l.lstrip().startswith("#")),
                             "%s reads docs_only" % job)
        for job in ("changes", "unit-linux", "lane-linux", "leak"):
            self.assertEqual(job_if(self.jobs[job]), [], "%s must always run" % job)
            self.assertIsNone(needs_of(self.jobs[job]), "%s must not wait for another job" % job)

    def test_release_waits_for_changes_and_for_every_job(self):
        # on a push the heavy jobs are never skipped, so release's implicit success() still means every suite passed
        # `plan` waits for the same seven, and `release` for those and `plan`
        seven = sorted(["changes", "unit-linux", "unit-macos", "lane-linux", "lane-macos", "leak", "acceptance"])
        self.assertEqual(needs_of(self.jobs["plan"]), seven)
        self.assertEqual(needs_of(self.jobs["release"]), sorted(seven + ["plan"]))

    def test_changes_job_shape(self):
        text = "\n".join(self.changes)
        self.assertRegex(text, r"(?m)^    runs-on: ubuntu-latest\s*$")
        self.assertRegex(text, r"(?m)^    timeout-minutes: 5\s*$")
        self.assertNotIn("container:", text)
        self.assertNotIn("setup-python", text, "the runner's own python3 runs the script")
        self.assertRegex(text, r"(?m)^    outputs:\n      docs_only: \$\{\{ steps\.classify\.outputs\.docs_only \}\}\s*$")
        self.assertRegex(text, r"(?m)^          fetch-depth: 2\s*$")
        self.assertRegex(text, r"(?m)^          persist-credentials: false\s*$")
        self.assertEqual(len([l for l in self.changes if re.match(r"^\s*-?\s*run:", l)]), 1, "one run step")

    def test_the_classify_step_takes_its_inputs_only_from_env(self):
        step = self.classify_step()
        env = {}
        for l in step:
            m = re.match(r"^          ([A-Z_]+): (.*)$", l)
            if m:
                env[m.group(1)] = strip_comment(m.group(2))
        self.assertEqual(env, {"EVENT": "${{ github.event_name }}",
                               "BASE_REF": "${{ github.event.pull_request.base.ref }}",
                               "DEFAULT_BRANCH": "${{ github.event.repository.default_branch }}",
                               "HEAD_SHA": "${{ github.event.pull_request.head.sha }}"})
        self.assertNotIn("${{", step_script(step), "an expression inside the script is interpolated shell")

    def test_the_classify_step_writes_only_the_two_literal_outputs(self):
        script = step_script(self.classify_step())
        writes = sorted(l.strip() for l in script.splitlines() if "GITHUB_OUTPUT" in l)
        self.assertEqual(writes, ['*) echo "docs_only=false" >> "$GITHUB_OUTPUT" ;;',
                                  'true) echo "docs_only=true" >> "$GITHUB_OUTPUT" ;;'])

    def test_the_classify_step_keeps_its_guards(self):
        script = step_script(self.classify_step())
        self.assertIn("tools/ci-classify.py", script)
        self.assertIn("HEAD^2", script)
        self.assertIn('"$HEAD_SHA"', script)
        self.assertIn("HEAD^1 HEAD", script)
        self.assertIn("--name-only --no-renames", script, "the guard must see both sides of a rename")
        self.assertIn(r"^(\.github|tools)/", script)

    def test_no_job_runs_on_pull_request_target(self):
        # the same rule as test_no_pull_request_target_and_no_workflow_run, here because the fast path trusts the event
        self.assertNotIn("pull_request_target", "\n".join(l for l in read(CI) if not l.lstrip().startswith("#")))


class ClassifyStepTests(GitCase):
    """Runs the `changes` job's classify step script in a real repository holding a real merge commit."""

    def build(self, files, base_files=None, head_is_merge=True):
        """A repo whose HEAD merges a branch that changes `files` ({path: text}) into main. Returns (repo, head sha)."""
        repo = self.repo()
        for rel, text in (base_files or {}).items():
            self.write(repo, rel, text)
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "--allow-empty", "-m", "base")
        git(repo, "checkout", "-q", "-b", "topic")
        for rel, text in files.items():
            self.write(repo, rel, text)
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "topic")
        head = git(repo, "rev-parse", "HEAD").stdout.strip()
        git(repo, "checkout", "-q", "main")
        self.write(repo, "main_moved.py", "1\n")  # a two-dot diff against main would list this
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "main moves")
        if head_is_merge:
            git(repo, "merge", "-q", "--no-ff", "-m", "merge", "topic")
        os.makedirs(os.path.join(repo, "tools"), exist_ok=True)
        if "tools/ci-classify.py" not in files:
            shutil.copy(CLASSIFY, os.path.join(repo, "tools", "ci-classify.py"))
        return repo, head

    def run_step(self, repo, head, **over):
        steps = step_blocks(job_blocks(read(CI))["changes"])
        step = [st for st in steps if st[0].strip() == "- id: classify"][0]
        out = os.path.join(self.tmp, "github-output")
        open(out, "w").close()
        env = dict(os.environ, EVENT="pull_request", BASE_REF="main", DEFAULT_BRANCH="main", HEAD_SHA=head,
                   GITHUB_OUTPUT=out, RUNNER_TEMP=self.tmp)
        env.update(over)
        p = subprocess.run(["bash", "--noprofile", "--norc", "-e", "-c", step_script(step)], cwd=repo, env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
        with open(out) as fh:
            written = fh.read()
        return p.returncode, written, p.stdout

    def test_a_markdown_only_merge_is_docs_only(self):
        repo, head = self.build({"README.md": "y\n", "docs/new.md": "z\n"})
        rc, written, log = self.run_step(repo, head)
        self.assertEqual((rc, written), (0, "docs_only=true\n"), log)

    def test_the_diff_is_what_the_merge_brings_not_what_main_changed_since(self):
        # main gained a .py after the branch point; the pull request itself only changes README.md
        repo, head = self.build({"README.md": "y\n"})
        rc, written, log = self.run_step(repo, head)
        self.assertEqual((rc, written), (0, "docs_only=true\n"), log)

    def test_code_a_workflow_a_tool_or_a_plugin_file_is_not_docs_only(self):
        for rel in ("plugins/p/bin/x.py", "a.py", ".github/workflows/ci.yml", "tools/x.md", ".github/x.md", "plugins/p/R.md"):
            repo, head = self.build({"README.md": "y\n", rel: "q\n"})
            rc, written, log = self.run_step(repo, head)
            self.assertEqual((rc, written), (0, "docs_only=false\n"), rel + "\n" + log)
            shutil.rmtree(repo)

    def test_a_head_that_is_not_the_tested_pull_request_head_is_not_docs_only(self):
        repo, head = self.build({"README.md": "y\n"})
        rc, written, log = self.run_step(repo, "0" * 40)
        self.assertEqual((rc, written), (0, "docs_only=false\n"), log)

    def test_a_commit_that_is_not_a_merge_is_not_docs_only(self):
        repo, head = self.build({"README.md": "y\n"}, head_is_merge=False)
        rc, written, log = self.run_step(repo, head)
        self.assertEqual((rc, written), (0, "docs_only=false\n"), log)

    def test_a_push_or_another_base_is_not_docs_only(self):
        repo, head = self.build({"README.md": "y\n"})
        for over in ({"EVENT": "push"}, {"BASE_REF": "feature"}, {"DEFAULT_BRANCH": "trunk"}):
            rc, written, log = self.run_step(repo, head, **over)
            self.assertEqual((rc, written), (0, "docs_only=false\n"), str(over) + "\n" + log)

    def test_a_pull_request_that_replaces_the_classifier_takes_the_full_path(self):
        # planted violation: the branch's own classifier says `true` for everything; only the guard can catch it
        repo, head = self.build({"README.md": "y\n", "tools/ci-classify.py": "print('true')\n"})
        self.assertIn("print('true')", open(os.path.join(repo, "tools", "ci-classify.py")).read())
        rc, written, log = self.run_step(repo, head)
        self.assertEqual((rc, written), (0, "docs_only=false\n"), log)
        self.assertIn("the change touches .github/ or tools/", log)

    def test_a_classifier_that_fails_writes_false(self):
        repo, head = self.build({"README.md": "y\n"})
        os.remove(os.path.join(repo, "tools", "ci-classify.py"))
        rc, written, log = self.run_step(repo, head)
        self.assertEqual((rc, written), (0, "docs_only=false\n"), log)


def checkout_problems(lines, name):
    """(problems, checkouts seen): every actions/checkout step sets `persist-credentials: false`, so no later step finds
    a token in the git config."""
    problems, seen = [], 0
    for i, line in enumerate(lines):
        if not re.match(r"^\s*-?\s*uses:\s*actions/checkout@", line):
            continue
        seen += 1
        j = i + 1
        while j < len(lines) and not re.match(r"^\s*-\s", lines[j]):
            j += 1
        if not any(re.match(r"^\s+persist-credentials: false\s*$", l) for l in lines[i + 1:j]):
            problems.append("%s:%d: the checkout keeps its token" % (name, i + 1))
    return problems, seen


def step_script(step):
    """The shell text of a step's `run:`, block (dedented) or one-line form; "" for a step without one."""
    for i, line in enumerate(step):
        m = re.match(r"^(\s*(?:-\s+)?)run:\s*(.*)$", line)
        if m:
            block = []
            for l in step[i + 1:]:
                if l.strip() and len(l) - len(l.lstrip()) <= len(m.group(1)):
                    break
                block.append(l)
            first = [] if re.match(r"[|>]", m.group(2)) else [m.group(2)]
            return "\n".join(first + [textwrap.dedent("\n".join(block))]).strip("\n") + "\n"
    return ""


PUSH_SCRIPT = "python3 -I tools/release_push.py"
APP_TOKEN = "${{ steps.app-token.outputs.token }}"
READY_IF = "steps.check.outputs.state == 'ready'"


def release_step(steps, needle):
    found = [st for st in steps if needle in step_script(st)]
    return found[0] if len(found) == 1 else []


def step_if(step):
    return [strip_comment(l.split("if:", 1)[1]) for l in step if re.match(r"^(      - |        )if:", l)]


def isolation_problems(release_lines):
    """What lets something other than tools/release_push.py, or text the `plan` job wrote, act in the job that holds the
    App's key. A step of this job shares its machine with every other, so the order of the steps protects nothing."""
    lines = [l for l in release_lines if not l.lstrip().startswith("#")]
    steps = step_blocks(lines)
    out = []
    for st in steps:
        name, text = st[0].strip(), step_script(st)
        if "${{" in text:
            out.append("%s: an expression inside a run script is interpolated shell" % name)
        rest = text.replace(PUSH_SCRIPT, "")
        if re.search(r"python|tools/|plugins/|\./|(?m:^\s*(sh|bash|source|eval|\.)\s)", rest):
            out.append("%s: runs something of the repo other than `%s`" % (name, PUSH_SCRIPT))
        if "needs.plan" in "\n".join(st) and re.search(r"GITHUB_(ENV|PATH|OUTPUT)", text):
            out.append("%s: passes on what plan wrote" % name)
        if APP_TOKEN in "\n".join(st) and st not in (release_step(steps, PUSH_SCRIPT + " push"),
                                                     release_step(steps, "gh release create")):
            out.append("%s: is given the App token" % name)
    for l in lines:
        if "needs.plan" in l and not (l.strip() == "if: " + RELEASE_JOB_IF or re.match(
                r"^          RELEASE_(BUMP|VERSION|NOTES): \$\{\{ needs\.plan\.outputs\.(bump|version|notes) \}\}$", l)):
            out.append("plan's outputs enter release other than through a step's env: %s" % l.strip())
        if "app-token.outputs.token" in l and not re.match(r"^          (APP|GH)_TOKEN: " + re.escape(APP_TOKEN) + "$", l):
            out.append("the App token goes elsewhere than a step's env: %s" % l.strip())
    for command, want in ((" check", []), (" commit", [READY_IF]), (" push", [READY_IF]), (" notes", [])):
        step = release_step(steps, PUSH_SCRIPT + command)
        if not step:
            out.append("release has no single%s step" % command)
        elif step_if(step) != want:
            out.append("the%s step runs on %s, not %s" % (command, step_if(step), want))
    if not any(l.strip() == "- id: check" for l in release_step(steps, PUSH_SCRIPT + " check")):
        out.append("the check step's id is not `check`")
    return out


def mint_problems(release_lines):
    """What is wrong with the release job's App-token mint step (empty when it is right)."""
    steps = step_blocks(release_lines)
    mint = [st for st in steps if any("actions/create-github-app-token@" in l for l in st)]
    if len(mint) != 1:
        return ["the release job has %d mint steps, not 1" % len(mint)]
    text = "\n".join(mint[0])
    out = []
    if not re.search(r"uses: actions/create-github-app-token@[0-9a-f]{40}", text):
        out.append("the mint step is not pinned to a commit SHA")
    for want in ("client-id: ${{ vars.RELEASE_APP_CLIENT_ID }}", "private-key: ${{ secrets.RELEASE_APP_KEY }}",
                 "permission-contents: write", "permission-workflows: write", "id: app-token"):
        if want not in text:
            out.append("the mint step lacks %s" % want)
    return out


def dry_run_problems(release_lines):
    """The steps that act on the dry-run variable get it, and the check of its value runs before the token exists."""
    steps = step_blocks(release_lines)
    out = []
    for name, needle in (("check", PUSH_SCRIPT + " check"), ("push", PUSH_SCRIPT + " push"),
                         ("Release", "gh release create")):
        if "          RELEASE_DRY_RUN: ${{ vars.RELEASE_DRY_RUN }}" not in release_step(steps, needle):
            out.append("the %s step lacks the dry-run variable" % name)
    check = release_step(steps, PUSH_SCRIPT + " check")
    mint = [st for st in steps if any("actions/create-github-app-token@" in l for l in st)]
    if not (check and len(mint) == 1 and steps.index(check) < steps.index(mint[0])):
        out.append("the check step is not before the mint")
    return out


def release_gate_problems(jobs):
    """The `plan` / `release` wiring: plan waits for every other job but release, reads only, names no environment and
    outputs the bump; release waits for plan too and runs only for a bump."""
    out = []
    plan, release_job = jobs.get("plan"), jobs.get("release")
    if plan is None or release_job is None:
        return ["ci.yml needs both a plan and a release job"]
    others = sorted(j for j in jobs if j not in ("plan", "release"))
    if needs_of(plan) != others:
        out.append("plan needs %s, not every other job %s" % (needs_of(plan), others))
    if needs_of(release_job) != sorted(others + ["plan"]):
        out.append("release does not need every other job and plan")
    if job_if(plan) != [RELEASE_IF]:
        out.append("plan's if is %s" % job_if(plan))
    if job_if(release_job) != [RELEASE_JOB_IF]:
        out.append("release's if is %s" % job_if(release_job))
    ptext = "\n".join(plan)
    if not re.search(r"(?m)^    permissions:\n      contents: read\n(?!      )", ptext):
        out.append("plan's permissions are not exactly contents: read")
    if re.search(r"(?m)^\s+environment:|secrets\.", ptext):
        out.append("plan names an environment or a secret")
    outputs = "".join("\n      %s: ${{ steps.prepare.outputs.%s }}" % (k, k) for k in ("bump", "version", "notes"))
    if "\n    outputs:" + outputs + "\n    steps:" not in ptext:
        out.append("plan does not output exactly bump, version and notes from its prepare step")
    if not any("tools/release.py prepare" in l for l in plan):
        out.append("plan does not run tools/release.py prepare")
    return out


def concurrency_problems(lines, release_lines):
    out = []
    top = block_after(lines, r"^concurrency:\s*$", 0)
    if top != {"group": PUSH_GROUP, "cancel-in-progress": "${{ github.event_name == 'pull_request' }}"}:
        out.append("workflow concurrency is %s" % top)
    job = block_after(release_lines, r"^    concurrency:\s*$", 4)
    if job != {"group": "release", "cancel-in-progress": "false"}:
        out.append("release concurrency is %s" % job)
    return out


class ReleaseJobTests(unittest.TestCase):
    def setUp(self):
        self.jobs = job_blocks(read(CI))
        self.assertIn("release", self.jobs, "ci.yml has no release job")
        self.release = self.jobs["release"]

    def test_needs_every_other_job(self):
        self.assertEqual(needs_of(self.release), sorted(j for j in self.jobs if j != "release"))

    def test_plan_and_release_are_wired_to_each_other(self):
        self.assertEqual(release_gate_problems(self.jobs), [])

    def test_planted_violations_of_the_plan_and_release_wiring_are_caught(self):
        def with_job(job, old, new):
            jobs = {k: list(v) for k, v in self.jobs.items()}
            joined = "\n".join(jobs[job])
            self.assertIn(old, joined)
            jobs[job] = joined.replace(old, new).split("\n")
            return jobs
        plants = [
            (with_job("release", " && needs.plan.outputs.bump != ''", ""), "release's if"),
            (with_job("release", ", plan]", "]"), "release does not need"),
            (with_job("plan", "    needs: [changes, unit-linux, unit-macos, lane-linux, lane-macos, leak, acceptance]",
                      "    needs: [changes]"), "plan needs"),
            (with_job("plan", "      contents: read", "      contents: read\n      pull-requests: write"), "plan's permissions"),
            (with_job("plan", "    runs-on: ubuntu-latest", "    runs-on: ubuntu-latest\n    environment: release"), "environment"),
            (with_job("plan", "steps.prepare.outputs.bump", "steps.x.outputs.bump"), "does not output exactly"),
            (with_job("plan", "release.py prepare", "release.py plan"), "does not run"),
        ]
        for jobs, fragment in plants:
            problems = release_gate_problems(jobs)
            self.assertTrue(any(fragment in p for p in problems), "%s not caught: %s" % (fragment, problems))

    def test_runs_only_for_a_push_to_main_with_a_bump(self):
        self.assertEqual(job_if(self.release), [RELEASE_JOB_IF])
        self.assertEqual(job_if(self.jobs["plan"]), [RELEASE_IF])

    def test_environment_release_and_serial_concurrency(self):
        text = "\n".join(self.release)
        self.assertRegex(text, r"(?m)^    environment: release\s*(#.*)?$")
        self.assertRegex(text, r"(?m)^    concurrency:\n      group: release\n      cancel-in-progress: false\b")

    def test_job_token_is_read_only(self):
        text = "\n".join(self.release)
        self.assertRegex(text, r"(?m)^    permissions:\n      contents: read\s*$")

    def test_app_token_step(self):
        self.assertEqual(mint_problems(self.release), [])

    def test_planted_mint_step_violations_are_caught(self):
        text = "\n".join(self.release)
        for old, new, fragment in (("          permission-workflows: write\n", "", "permission-workflows: write"),
                                   ("          permission-contents: write\n", "", "permission-contents: write"),
                                   ("create-github-app-token@f418", "create-github-app-token@v3", "not pinned")):
            self.assertIn(old, text)
            problems = mint_problems(text.replace(old, new).split("\n"))
            self.assertTrue(any(fragment in p for p in problems), "%s not caught: %s" % (fragment, problems))

    def test_only_the_push_script_runs_beside_the_key_and_plan_text_only_enters_through_env(self):
        self.assertEqual(isolation_problems(self.release), [])

    def test_planted_isolation_violations_are_caught(self):
        text = "\n".join(self.release)
        check = "          python3 -I tools/release_push.py check"
        notes_env = "          RELEASE_NOTES: ${{ needs.plan.outputs.notes }}"
        plants = [
            (check, '          echo "${{ needs.plan.outputs.version }}"\n' + check, "interpolated shell"),
            (check, '          echo "${{ steps.check.outputs.state }}"\n' + check, "interpolated shell"),
            (check, "          tools/leak-check.sh\n" + check, "other than `python3"),
            (check, "          sh notes\n" + check, "other than `python3"),
            (check, check.replace(" -I", ""), "other than `python3"),
            (check, '          echo "V=$RELEASE_VERSION" >> "$GITHUB_ENV"\n' + check, "passes on what plan wrote"),
            (notes_env, notes_env + "\n          APP_TOKEN: " + APP_TOKEN, "is given the App token"),
            (notes_env, "          PATH: ${{ needs.plan.outputs.notes }}", "other than through a step's env"),
            ("    environment: release", "    environment: release\n    env:\n      X: ${{ needs.plan.outputs.notes }}",
             "other than through a step's env"),
            ("          persist-credentials: false", "          token: " + APP_TOKEN, "elsewhere than a step's env"),
            (READY_IF, "steps.check.outputs.state != 'stale'", "step runs on"),
            ("        if: %s\n" % READY_IF, "", "step runs on"),
            ("- id: check", "- id: checked", "id is not `check`"),
            (check, "          true", "no single check step"),
            ("      - id: check\n", "      - run: python3 -I tools/release_push.py check\n      - id: check\n", "no single check step"),
        ]
        for old, new, fragment in plants:
            self.assertIn(old, text)
            problems = isolation_problems(text.replace(old, new, 1).split("\n"))
            self.assertTrue(any(fragment in p for p in problems), "%r not caught: %s" % (new, problems))

    def test_a_one_line_run_is_read_too(self):
        self.assertEqual(step_script(["      - run: echo ${{ x }}"]), "echo ${{ x }}\n")
        self.assertEqual(step_script(["      - name: a", "        run: |", "          b", "", "          c", "        env:"]), "b\n\nc\n")
        self.assertEqual(step_script(["      - uses: a/b@c"]), "")

    def test_the_steps_that_act_on_the_dry_run_variable_get_it_through_env(self):
        self.assertEqual(dry_run_problems(self.release), [])

    def test_planted_dry_run_violations_are_caught(self):
        text = "\n".join(self.release)
        env = "          RELEASE_DRY_RUN: ${{ vars.RELEASE_DRY_RUN }}\n"
        mint = "      - id: app-token\n"
        plants = [(env, "", "check step lacks"),
                  ("      - id: check\n", mint + "        uses: actions/create-github-app-token@x\n      - id: check\n",
                   "not before the mint")]
        for old, new, fragment in plants:
            self.assertIn(old, text)
            planted = text.replace(old, new, 1)
            if fragment == "not before the mint":  # the real mint step goes, so the planted one is the only one
                planted = planted.replace("uses: actions/create-github-app-token@f418", "uses: a/b@f418")
            problems = dry_run_problems(planted.split("\n"))
            self.assertTrue(any(fragment in p for p in problems), "%r not caught: %s" % (new, problems))

    def test_the_push_script_reads_the_names_the_workflow_sets(self):
        with open(os.path.join(REPO, "tools", "release_push.py")) as fh:
            script = fh.read()
        for name in ("RELEASE_BUMP", "RELEASE_VERSION", "RELEASE_NOTES", "APP_TOKEN", "RELEASE_DRY_RUN"):
            self.assertIn('"%s"' % name, script)
            self.assertRegex("\n".join(self.release), r"(?m)^          %s: \$" % name)

    def test_github_release_uses_verify_tag_and_is_unconditional_within_the_job(self):
        text = "\n".join(self.release)
        self.assertIn("gh release create", text)
        self.assertIn("--verify-tag", text)
        steps = step_blocks(self.release)
        gh = [st for st in steps if any("gh release create" in l for l in st)]
        self.assertEqual(len(gh), 1)
        self.assertFalse([l for l in gh[0] if re.match(r"^        if:", l)], "the Release step is idempotent, not conditional")

    def test_the_concurrency_blocks_have_the_keys_and_values_the_release_relies_on(self):
        """Workflow-level: a push runs in its own group (the run id), so a release waiting for approval does not hold or
        cancel later main runs; a pull request has one group per ref and cancels. Release job: one serial group that
        never cancels a running release."""
        self.assertEqual(concurrency_problems(read(CI), self.release), [])

    def test_planted_concurrency_violations_are_caught(self):
        lines = read(CI)
        shared = [l.replace(PUSH_GROUP, "ci-${{ github.ref }}") for l in lines]
        self.assertNotEqual(shared, lines)
        self.assertTrue(concurrency_problems(shared, self.release))
        self.assertTrue(concurrency_problems(lines, [l.replace("cancel-in-progress: false", "cancel-in-progress: true")
                                                       for l in self.release]))


class GithubReleaseStepTests(unittest.TestCase):
    """Runs the release job's `GitHub Release` step script against a fake `gh`."""

    FAKE_GH = """#!/bin/sh
echo "gh $*" >> "$FAKE_LOG"
case "$1 $2" in
  "release view")
    case "$FAKE_VIEW" in
      found) echo "title: v1.0.1"; exit 0;;
      notfound) echo "release not found" >&2; exit 1;;
      *) echo "HTTP 401: Bad credentials" >&2; exit 1;;
    esac;;
  "release create")
    case "$FAKE_CREATE" in
      ok) exit 0;;
      exists) printf 'HTTP 422: Validation Failed\\nRelease.tag_name already exists\\n' >&2; exit 1;;
      *) echo "HTTP 500: server error" >&2; exit 1;;
    esac;;
esac
exit 3
"""
    def run_step(self, view, create="ok", **over):
        steps = step_blocks(job_blocks(read(CI))["release"])
        step = [st for st in steps if any("gh release create" in l for l in st)][0]
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "bin"))
            gh = os.path.join(tmp, "bin", "gh")
            with open(gh, "w") as fh:
                fh.write(self.FAKE_GH)
            os.chmod(gh, 0o755)
            with open(os.path.join(tmp, "step.sh"), "w") as fh:
                fh.write(step_script(step))
            log = os.path.join(tmp, "calls.log")
            open(log, "w").close()
            env = dict(os.environ, PATH=os.path.join(tmp, "bin") + os.pathsep + os.environ["PATH"], FAKE_LOG=log,
                       FAKE_VIEW=view, FAKE_CREATE=create, RUNNER_TEMP=tmp, RELEASE_DRY_RUN="", GH_TOKEN="t",
                       GH_REPO="o/r", TAG="v1.0.1")
            env.update(over)
            p = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "step.sh"], cwd=tmp, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               universal_newlines=True)
            with open(log) as fh:
                calls = fh.read()
        return p.returncode, p.stdout, calls

    def test_no_tag_or_a_dry_run_asks_and_creates_nothing(self):
        for over in ({"TAG": ""}, {"RELEASE_DRY_RUN": "true"}):
            rc, out, calls = self.run_step("notfound", **over)
            self.assertEqual((rc, calls), (0, ""), out)

    def test_an_existing_release_is_left_alone(self):
        rc, out, calls = self.run_step("found")
        self.assertEqual(rc, 0, out)
        self.assertNotIn("release create", calls)

    def test_a_missing_release_is_created(self):
        rc, out, calls = self.run_step("notfound")
        self.assertEqual(rc, 0, out)
        self.assertIn("release create v1.0.1", calls)

    def test_a_view_failure_that_is_not_not_found_fails_the_step_and_creates_nothing(self):
        rc, out, calls = self.run_step("error")
        self.assertNotEqual(rc, 0, out)
        self.assertIn("Bad credentials", out)
        self.assertNotIn("release create", calls)

    def test_a_create_that_finds_the_release_already_there_passes(self):
        rc, out, calls = self.run_step("notfound", "exists")
        self.assertEqual(rc, 0, out)
        self.assertIn("release create", calls)

    def test_any_other_create_failure_fails_the_step(self):
        rc, out, calls = self.run_step("notfound", "error")
        self.assertNotEqual(rc, 0, out)
        self.assertIn("server error", out)


class PrMetaTests(unittest.TestCase):
    def test_trigger_types_and_job_id(self):
        lines = read(PR_META)
        text = "\n".join(lines)
        self.assertRegex(text, r"(?m)^on:\n  pull_request:\n    types: \[opened, edited, synchronize, reopened\]\s*$")
        self.assertIn("pr-meta", job_blocks(lines))

    def test_no_secret_and_title_and_body_only_through_env(self):
        lines = read(PR_META)
        code = "\n".join(l for l in lines if not l.lstrip().startswith("#"))
        self.assertNotIn("secrets.", code)
        self.assertNotIn("environment:", code)
        self.assertIn("PR_TITLE: ${{ github.event.pull_request.title }}", code)
        self.assertIn("PR_BODY: ${{ github.event.pull_request.body }}", code)
        self.assertIn("release.py check-title", code)
        self.assertIn("tools/leak-check.sh --message", code)
        self.assertIn("GITHUB_STEP_SUMMARY", code)

    def test_it_fails_a_pull_request_that_hand_edits_a_version_or_a_changelog_heading(self):
        lines = read(PR_META)
        code = "\n".join(l for l in lines if not l.lstrip().startswith("#"))
        # the checkout is the merge commit of the pull request into its base: two commits deep, so HEAD^1 (the base tip)
        # is there, and the diff from it is exactly the pull request's change
        self.assertRegex(code, r"(?m)^          fetch-depth: 2\s*$")
        self.assertIn("tools/release.py check-hand-release --base HEAD^1", code)
        # the leak check on the message runs first, so one failing run reports both problems' first
        self.assertLess(code.index("tools/leak-check.sh --message"), code.index("check-hand-release"))

    def test_it_does_not_check_out_the_pull_requests_code_with_credentials(self):
        lines = read(PR_META)
        for i, l in enumerate(lines):
            if "actions/checkout@" in l:
                self.assertIn("persist-credentials: false", "\n".join(lines[i:i + 6]))


class ClassifyTests(unittest.TestCase):
    """tools/ci-classify.py: `true` only for a pull request into the default branch that changes nothing but plain
    Markdown files at the top level or under docs/. Stdout is that one word; everything else is fail-closed `false`."""

    def raw(self, *records):
        """`git diff --raw -z --no-renames` output: each record is (old mode, new mode, status, path)."""
        return "".join(":%s %s %s %s %s\0%s\0" % (o, n, "a" * 7, "b" * 7, st, path) for o, n, st, path in records).encode()

    def classify(self, raw, base="main", default="main", event="pull_request"):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "raw")
            with open(path, "wb") as fh:
                fh.write(raw)
            p = subprocess.run(["python3", "-B", CLASSIFY, path, base, default, event], stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, universal_newlines=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(p.stdout, ("true\n", "false\n"), "stdout is exactly one word")
        self.assertTrue(p.stderr.strip(), "the reason goes to stderr")
        return p.stdout.strip() == "true"

    def mod(self, path, status="M", old="100644", new="100644"):
        return self.raw((old, new, status, path))

    def test_markdown_at_the_top_level_or_under_docs_is_docs_only(self):
        for path in ("README.md", "docs/x.md", "docs/a/b.md"):
            self.assertTrue(self.classify(self.mod(path)), path)

    def test_several_paths_all_have_to_qualify(self):
        self.assertTrue(self.classify(self.raw(("100644", "100644", "M", "README.md"),
                                               ("000000", "100644", "A", "docs/new.md"))))
        self.assertFalse(self.classify(self.raw(("100644", "100644", "M", "README.md"),
                                                ("100644", "100644", "M", "tools/x.py"))))

    def test_a_deleted_top_level_markdown_file_is_docs_only(self):
        self.assertTrue(self.classify(self.mod("OLD.md", "D", "100644", "000000")))

    def test_anything_else_is_not(self):
        for path in ("plugins/orchestrator/README.md", "plugins/x.md", "Plugins/x.md", ".github/x.md", "docs/x.py",
                     "docs/x.MD", "x.MD", "docs", "docsx/a.md", "a/docs/b.md", "tools/ci.py", "x.md.py"):
            self.assertFalse(self.classify(self.mod(path)), path)

    def test_a_rename_out_of_markdown_is_not_docs_only(self):
        # --no-renames lists the delete and the add; the add is a .py
        self.assertFalse(self.classify(self.raw(("100644", "000000", "D", "NOTES.md"),
                                                ("000000", "100644", "A", "notes.py"))))
        # a rename record (two paths, an R status) is a shape this classifier does not read
        raw = ":100644 100644 aaaaaaa bbbbbbb R100\0NOTES.md\0NEW.md\0".encode()
        self.assertFalse(self.classify(raw))

    def test_an_empty_change_list_is_not_docs_only(self):
        self.assertFalse(self.classify(b""))

    def test_a_symlink_a_gitlink_or_an_exec_bit_is_not_docs_only(self):
        self.assertFalse(self.classify(self.mod("link.md", "A", "000000", "120000")))
        self.assertFalse(self.classify(self.mod("sub.md", "A", "000000", "160000")))
        self.assertFalse(self.classify(self.mod("run.md", "M", "100644", "100755")))
        self.assertFalse(self.classify(self.mod("run.md", "M", "100755", "100644")))
        self.assertFalse(self.classify(self.mod("link.md", "T", "100644", "120000")))

    def test_only_a_pull_request_into_the_default_branch_is_docs_only(self):
        raw = self.mod("README.md")
        self.assertFalse(self.classify(raw, base="feature"))
        self.assertFalse(self.classify(raw, base=""))
        self.assertFalse(self.classify(raw, default=""))
        self.assertFalse(self.classify(raw, event="push"))
        self.assertFalse(self.classify(raw, event=""))

    def test_a_path_cannot_forge_an_output_line(self):
        # a qualifying top-level .md whose name holds a newline and a forged output line
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "raw")
            with open(path, "wb") as fh:
                fh.write(self.mod("docs_only=false\nx.md"))
            p = subprocess.run(["python3", "-B", CLASSIFY, path, "main", "main", "pull_request"],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        self.assertEqual(p.stdout, "true\n")
        self.assertFalse([l for l in p.stderr.splitlines() if l.startswith("docs_only")], p.stderr)
        self.assertIn(r"docs_only=false\nx.md", p.stderr, "the path is repr-escaped")

    def test_malformed_input_is_false(self):
        for raw in (b"garbage", b"README.md\0", ":100644 100644 aaaaaaa bbbbbbb M\0".encode(),
                    ":100644 100644 aaaaaaa bbbbbbb M\0README.md".encode(), b"\xff\xfe\0", b"\0"):
            self.assertFalse(self.classify(raw), raw)

    def test_a_wrong_argument_count_or_a_missing_file_is_one_line_and_exit_2(self):
        for argv in ([], ["only-one"], ["/no/such/file", "main", "main", "pull_request"]):
            p = subprocess.run(["python3", "-B", CLASSIFY] + argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               universal_newlines=True)
            self.assertEqual(p.returncode, 2, argv)
            self.assertEqual(p.stdout, "")
            self.assertEqual(len(p.stderr.strip().splitlines()), 1, p.stderr)


class CiSuitesTests(unittest.TestCase):
    def run_suites(self, only, **extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith("CI_")}
        env.update(CI_SUITES_ONLY=only, **extra)
        p = subprocess.run(["sh", SUITES], cwd=REPO, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           universal_newlines=True)
        return p.returncode, p.stdout

    def test_ci_suites_fails_on_a_failed_line(self):
        rc, out = self.run_suites('fake|^[1-9][0-9]* checks, 0 failed|echo "3 checks, 1 failed"')
        self.assertEqual(rc, 1, out)
        self.assertRegex(out, r"suite: fake FAIL")

    def test_ci_suites_prints_the_log_of_a_failed_suite(self):
        rc, out = self.run_suites('fake|^ok$|echo PLANTED-REASON-LINE; exit 1')
        self.assertEqual(rc, 1, out)
        self.assertIn("PLANTED-REASON-LINE", out)

    def test_ci_suites_passes_a_good_line(self):
        rc, out = self.run_suites('fake|^[1-9][0-9]* checks, 0 failed|echo "3 checks, 0 failed"')
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"suite: fake ok")

    def test_ci_suites_fails_a_zero_count_line(self):
        rc, out = self.run_suites('fake|^[1-9][0-9]* checks, 0 failed|echo "0 checks, 0 failed"')
        self.assertEqual(rc, 1, out)
        self.assertRegex(out, r"suite: fake FAIL")

    def test_ci_suites_fails_on_a_nonzero_exit_with_a_good_line(self):
        rc, out = self.run_suites('fake|^[1-9][0-9]* checks, 0 failed|echo "3 checks, 0 failed"; exit 1')
        self.assertEqual(rc, 1, out)
        self.assertRegex(out, r"suite: fake FAIL")

    def test_ci_suites_skip_names_a_suite_and_runs_the_rest(self):
        rc, out = self.run_suites('a|^ok$|echo ok\nb|^ok$|echo nope', CI_SUITES_SKIP="b")
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"suite: b skipped")

    def test_ci_suites_names_runs_only_the_named_suite(self):
        rc, out = self.run_suites('a|^ok$|echo ok\nb|^ok$|echo nope', CI_SUITES_NAMES="a")
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"suite: a ok")
        self.assertNotIn("suite: b", out)

    def test_ci_suites_names_rejects_an_unknown_name_before_running_anything(self):
        rc, out = self.run_suites('a|^ok$|echo PLANTED-RAN\nb|^ok$|echo ok', CI_SUITES_NAMES="a typo")
        self.assertEqual(rc, 2, out)
        self.assertIn("typo", out)
        self.assertNotIn("suite: a", out)
        self.assertNotIn("PLANTED-RAN", out)

    def test_ci_suites_names_matches_a_name_exactly_not_as_a_pattern(self):
        for name in ("l.ne", "*", "[a", "lan"):
            rc, out = self.run_suites('lane|^ok$|echo PLANTED-RAN', CI_SUITES_NAMES=name)
            self.assertEqual(rc, 2, name + "\n" + out)
            self.assertNotIn("PLANTED-RAN", out)

    def test_ci_suites_names_and_skip_combine(self):
        rc, out = self.run_suites('a|^ok$|echo ok\nb|^ok$|echo nope\nc|^ok$|echo nope', CI_SUITES_NAMES="a b",
                                  CI_SUITES_SKIP="b")
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"suite: a ok")
        self.assertRegex(out, r"suite: b skipped")
        self.assertNotIn("suite: c", out)

    def test_ci_suites_empty_names_runs_every_suite(self):
        rc, out = self.run_suites('a|^ok$|echo ok\nb|^ok$|echo ok', CI_SUITES_NAMES="")
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"suite: a ok")
        self.assertRegex(out, r"suite: b ok")

    def test_ci_suites_names_does_not_reach_a_nested_run(self):
        # the unit suite runs these tests inside a run that may hold CI_SUITES_NAMES: the filter is the outer run's alone
        nested = ('outer|^ok$|CI_SUITES_ONLY="inner|^ok$|echo ok" sh %s | grep -q "suite: inner ok" && echo ok || echo no'
                  % SUITES)
        rc, out = self.run_suites(nested, CI_SUITES_NAMES="outer")
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"suite: outer ok")

    def test_ci_suites_a_suite_that_reads_stdin_does_not_eat_the_list(self):
        rc, out = self.run_suites('a|^ok$|cat >/dev/null; echo ok\nb|^ok$|echo nope')
        self.assertEqual(rc, 1, out)
        self.assertRegex(out, r"suite: a ok")
        self.assertRegex(out, r"suite: b FAIL")

    def test_ci_suites_default_set_runs_every_named_suite(self):
        with open(SUITES) as fh:
            text = fh.read()
        for name in ("unit", "lane", "prereqs", "leak-check-tests", "section-refs", "lint", "lint-tests"):
            self.assertRegex(text, r"(\n|')%s\|" % name)

    def lint_entry(self, command):
        """The real `lint` suite entry (its pass-line ERE read from ci-suites.sh) with the command swapped for a fake."""
        with open(SUITES) as fh:
            m = re.search(r"(?m)^(?:DEFAULT_SUITES=')?lint\|(.*)\|sh tools/lint\.sh'?$", fh.read())
        self.assertTrue(m, "no lint suite in ci-suites.sh")
        return "lint|%s|%s" % (m.group(1), command)

    def test_ci_suites_lint_skip_is_printed_as_a_skip_not_an_ok(self):
        rc, out = self.run_suites(self.lint_entry('echo "lint: skipped (ruff not installed)"'))
        self.assertEqual(rc, 0, out)
        self.assertIn("suite: lint skipped (ruff not installed)", out)
        self.assertNotIn("suite: lint ok", out)

    def test_ci_suites_lint_skip_fails_when_the_linters_are_required(self):
        rc, out = self.run_suites(self.lint_entry('echo "lint: skipped (ruff not installed)"'), CI_REQUIRE_LINT="1")
        self.assertEqual(rc, 1, out)
        self.assertRegex(out, r"suite: lint FAIL \(CI_REQUIRE_LINT is set")

    def test_ci_suites_lint_ok_passes_when_the_linters_are_required(self):
        rc, out = self.run_suites(self.lint_entry('echo "lint: ok (3 python files, 1 shell files)"'), CI_REQUIRE_LINT="1")
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"suite: lint ok")

    def test_ci_suites_lint_that_linted_nothing_fails(self):
        for line in ("lint: ok (0 python files, 0 shell files)", "lint: ok (3 python files, 0 shell files)",
                     "lint: FAIL (ruff exit 1)"):
            rc, out = self.run_suites(self.lint_entry('echo "%s"' % line))
            self.assertEqual(rc, 1, line + "\n" + out)
            self.assertRegex(out, r"suite: lint FAIL")

    def test_ci_suites_an_alternation_in_a_pass_line_is_written_or(self):
        rc, out = self.run_suites('fake|^(a<OR>b)$|echo b')
        self.assertEqual(rc, 0, out)
        rc, out = self.run_suites('fake|^(a<OR>b)$|echo c')
        self.assertEqual(rc, 1, out)

    def test_ci_suites_nested_run_does_not_clobber_the_outer_list(self):
        # the unit suite runs these tests while an outer ci-suites.sh holds CI_SUITES_LOGDIR: the log dir is shared
        with tempfile.TemporaryDirectory() as logs:
            env = dict(os.environ, CI_SUITES_LOGDIR=logs, CI_SUITES_ONLY='inner|^ok$|echo ok')
            subprocess.run(["sh", SUITES], cwd=REPO, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
            outer = ('outer1|^ok$|CI_SUITES_LOGDIR=%s CI_SUITES_ONLY="inner|^ok$|echo ok" sh %s >/dev/null; echo ok\n'
                     'outer2|^ok$|echo ok' % (logs, SUITES))
            env["CI_SUITES_ONLY"] = outer
            p = subprocess.run(["sh", SUITES], cwd=REPO, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               universal_newlines=True)
            self.assertEqual(p.returncode, 0, p.stdout)
            self.assertRegex(p.stdout, r"suite: outer2 ok")

    def test_ci_suites_fails_when_the_suite_list_cannot_be_made(self):
        # a mktemp that fails (full or missing temp storage): the run must not pass over zero suites
        with tempfile.TemporaryDirectory() as logs, tempfile.TemporaryDirectory() as shim:
            fake = os.path.join(shim, "mktemp")
            with open(fake, "w") as fh:
                fh.write("#!/bin/sh\nexit 1\n")
            os.chmod(fake, 0o755)
            env = {k: v for k, v in os.environ.items() if not k.startswith("CI_")}
            env.update(CI_SUITES_LOGDIR=logs, CI_SUITES_ONLY="a|^ok$|echo ok", PATH=shim + os.pathsep + os.environ["PATH"])
            p = subprocess.run(["sh", SUITES], cwd=REPO, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               universal_newlines=True)
            self.assertNotEqual(p.returncode, 0, p.stdout)
            self.assertNotIn("suite: a ok", p.stdout)

    def test_ci_suites_fails_when_no_suite_ran(self):
        rc, out = self.run_suites("")
        self.assertNotEqual(rc, 0, out)
        rc, out = self.run_suites("a|^ok$|echo ok", CI_SUITES_SKIP="a")
        self.assertNotEqual(rc, 0, out)

    def test_ci_suites_unit_checks_floor_ran_line_and_skip_count(self):
        unit = "unit|^OK( \\([a-z0-9=, ]+\\))?$|printf 'Ran 20 tests in 1s\\n\\nOK (skipped=2, expected failures=1)\\n'"
        rc, out = self.run_suites(unit, CI_UNIT_FLOOR="10", CI_EXPECT_UNIT_SKIPS="2")
        self.assertEqual(rc, 0, out)
        rc, out = self.run_suites(unit, CI_UNIT_FLOOR="10", CI_EXPECT_UNIT_SKIPS="0")
        self.assertEqual(rc, 1, out)
        self.assertIn("skipped 2 unit tests, expected 0", out)
        rc, out = self.run_suites(unit, CI_UNIT_FLOOR="21")
        self.assertEqual(rc, 1, out)
        self.assertIn("below the floor", out)
        rc, out = self.run_suites("unit|^OK$|echo OK")
        self.assertEqual(rc, 1, out)
        self.assertIn("no 'Ran <n> tests' line", out)

    def test_ci_suites_lane_skip_count(self):
        lane = "lane|^test_lane: [1-9][0-9]* checks, 0 failed, [0-9]+ skipped$|echo 'test_lane: 9 checks, 0 failed, 3 skipped'"
        rc, out = self.run_suites(lane, CI_EXPECT_LANE_SKIPS="3")
        self.assertEqual(rc, 0, out)
        rc, out = self.run_suites(lane, CI_EXPECT_LANE_SKIPS="2")
        self.assertEqual(rc, 1, out)
        self.assertIn("lane skipped 3 checks, expected 2", out)

    def test_ci_suites_require_py_mismatch_fails(self):
        rc, out = self.run_suites("a|^ok$|echo ok", CI_REQUIRE_PY="2.7")
        self.assertEqual(rc, 1, out)
        self.assertNotIn("suite: a ok", out)

    def test_ci_suites_one_bad_suite_fails_the_run(self):
        rc, out = self.run_suites('a|^ok$|echo ok\nb|^ok$|echo nope')
        self.assertEqual(rc, 1, out)
        self.assertRegex(out, r"suite: a ok")
        self.assertRegex(out, r"suite: b FAIL")


if __name__ == "__main__":
    unittest.main()
