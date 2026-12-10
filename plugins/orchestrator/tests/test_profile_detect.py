"""Tests for orch-profile-detect (orchlib.profiledetect and the CLI).

The forge fixtures under fixtures/gh/ are real `gh api --hostname github.com` responses, captured on 2026-11-20 from
public repos (one read with admin rights, others read-only), trimmed to the keys the parser reads, with the owner and
repo rewritten to example-org/example-repo. Capture, per fixture:
  repo_admin.json      gh api repos/<o>/<r>                          (a token with admin rights: the allow_* keys exist)
  repo_readonly.json   gh api repos/<o>/<r>                          (read-only: the allow_* and delete_branch keys are absent)
  branch_*.json        gh api repos/<o>/<r>/branches/<b>             (ruleset-only, classic protection, unprotected)
  rules_*.json         gh api --paginate --slurp repos/<o>/<r>/rules/branches/<b>   (a list of pages)
  rate_limit.json      the body GitHub documents for a rate-limited 403 (written by hand, not captured)
"""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import re
import os
import shutil
import subprocess
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
CLI = os.path.join(PLUGIN, "bin", "orch-profile-detect")
sys.path.insert(0, os.path.join(PLUGIN, "lib"))
sys.path.insert(0, HERE)

from orchlib import profiledetect, profilelines, repoid
from gitfix import GitCase, git

FIX = os.path.join(HERE, "fixtures", "gh")
AT = "@"
TOKEN = "tok3n" + "secret"
REMOTE = "https://github.com/example-org/example-repo.git"
RULES_CMD = "gh api --hostname github.com repos/example-org/example-repo/rules/branches/main"
BRANCH_CMD = "gh api --hostname github.com repos/example-org/example-repo/branches/main"
REPO_CMD = "gh api --hostname github.com repos/example-org/example-repo"
CLASSIC = "classic protection, not visible with this token"
HIDDEN = "not visible with this token"
REASON_FORMS = [r"gh not found", r"gh exit \d+", r"timed out", r"not JSON", r"rate limited", HIDDEN, CLASSIC,
                r"git exit \d+", r"not a GitHub host", r"no remote", r"remote ambiguous", r"truncated"]


def fixture(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as fh:
        return json.load(fh)


def done(argv, out="", rc=0, err=""):
    return subprocess.CompletedProcess(argv, rc, stdout=out if isinstance(out, str) else json.dumps(out), stderr=err)


class Stub:
    """A `run` seam: `gh` goes to `handler(argv)` (a CompletedProcess, or an exception to raise); git runs for real."""

    def __init__(self, handler=None, git_handler=None):
        self.handler = handler or (lambda argv: done(argv, "[]"))
        self.git_handler = git_handler
        self.calls = []
        self.gh_kwargs = []

    def __call__(self, argv, **kwargs):
        self.calls.append(list(argv))
        if argv[0] == "gh":
            self.gh_kwargs.append(kwargs)
        if argv[0] == "gh":
            result = self.handler(argv)
        elif self.git_handler is not None:
            result = self.git_handler(argv)
        else:
            return subprocess.run(argv, **kwargs)
        if isinstance(result, BaseException):
            raise result
        return result

    def gh_calls(self):
        return [c for c in self.calls if c[0] == "gh"]


def router(repo="repo_admin.json", branch="branch_ruleset_only.json", rules="rules_pull_request.json", **extra):
    """A gh handler answering the three forge reads (and `gh auth status`, `gh pr list`) from fixtures or values."""
    def pick(value):
        return fixture(value) if isinstance(value, str) else value

    def handler(argv):
        if argv[1] == "auth":
            return done(argv, "", 0)
        if argv[1] == "pr":
            return done(argv, extra.get("prs", []))
        path = argv[-1]
        if "/rules/branches/" in path:
            return done(argv, pick(rules)) if rules is not None else done(argv, "", 1, "gh: not found (HTTP 404)")
        if "/branches/" in path:
            return done(argv, pick(branch)) if branch is not None else done(argv, "", 1, "gh: Branch not found (HTTP 404)")
        return done(argv, pick(repo))
    return handler


def by_key(facts):
    return {f["key"]: f for f in facts}


class DetectCase(GitCase):
    def github_repo(self, name="repo", remote=REMOTE, head=True):
        path = self.repo(name, remotes={"origin": remote})
        if head:
            self.set_head(path, "origin")
            self.track(path, "origin")
        return path

    def facts(self, path, handler=None, **kwargs):
        stub = kwargs.pop("run", None) or Stub(handler or router())
        facts = profiledetect.detect(path, run=stub, **kwargs)
        self.stub = stub
        return by_key(facts)

    def put(self, root, rel, text="x\n"):
        return self.write(root, rel, text)

    def ship(self, root, rel, text="x\n"):
        """A file the repo tracks: a fact about what the team ships reads only these. `put` leaves it untracked."""
        full = self.write(root, rel, text)
        git(root, "add", "-f", "--", rel)
        return full


class ForgeTests(DetectCase):
    def test_ruleset_read_from_captured_response(self):
        f = self.facts(self.github_repo(), router(rules="rules_full.json"))
        self.assertEqual(f["forge.required_checks"]["value"], ["example-build", "example-lint", "example-test"])
        self.assertEqual(f["forge.required_checks"]["source"], RULES_CMD)
        self.assertIs(f["forge.thread_resolution"]["value"], False)
        self.assertEqual(f["forge.thread_resolution"]["source"], RULES_CMD + " + " + BRANCH_CMD)  # an absence: both read
        self.assertEqual(f["forge.required_approvals"]["value"], 1)
        self.assertIs(f["forge.strict_up_to_date"]["value"], True)
        self.assertIs(f["forge.merge_queue"]["value"], True)
        self.assertEqual(f["forge.required_checks"]["kind_hint"], "rule")
        self.assertEqual(f["forge.required_checks"]["profile_heading"], "Readiness bar")

    def test_classic_protection_only_reports_checks(self):
        f = self.facts(self.github_repo(), router(branch="branch_classic.json", rules="rules_pull_request.json"))
        self.assertEqual(f["forge.required_checks"]["value"],
                         ["build (macos-latest)", "build (ubuntu-latest)", "build (windows-latest)"])
        self.assertEqual(f["forge.required_checks"]["source"], BRANCH_CMD)

    def test_empty_rules_protected_branch_not_none(self):
        f = self.facts(self.github_repo(), router(branch={"name": "main", "protected": True}, rules="rules_empty.json"))
        self.assertEqual(f["forge.required_checks"]["value"], "unknown")
        self.assertEqual(f["forge.required_checks"]["source"], CLASSIC)
        self.assertEqual(f["forge.required_checks"]["kind_hint"], "info")

    def test_none_only_when_both_sources_say_so(self):
        f = self.facts(self.github_repo(), router(branch="branch_unprotected.json", rules="rules_empty.json"))
        self.assertEqual(f["forge.required_checks"]["value"], "none")
        self.assertEqual(f["forge.required_checks"]["source"], RULES_CMD + " + " + BRANCH_CMD)
        for branch in ({"name": "main", "protected": True}, {"name": "main"}):
            with self.subTest(branch=branch):
                f = self.facts(self.github_repo("r" + str(len(branch))), router(branch=branch, rules="rules_empty.json"))
                self.assertEqual(f["forge.required_checks"]["value"], "unknown")
        f = self.facts(self.github_repo("r3"), router(branch="branch_unprotected.json", rules="rules_full.json"))
        self.assertNotEqual(f["forge.required_checks"]["value"], "none")

    def test_unprotected_branch_states_the_absence(self):
        f = self.facts(self.github_repo(), router(branch="branch_unprotected.json", rules="rules_empty.json"))
        self.assertIs(f["forge.thread_resolution"]["value"], False)
        self.assertEqual(f["forge.required_approvals"]["value"], 0)
        self.assertIs(f["forge.strict_up_to_date"]["value"], False)
        self.assertEqual(f["forge.strict_up_to_date"]["kind_hint"], "info")  # false produces no line
        self.assertIs(f["forge.merge_queue"]["value"], False)

    def test_classic_protection_other_facts_unknown(self):
        # Classic protection enabled (or not stated) and hidden from this token: unknown, never false.
        for n, branch in enumerate(("branch_classic.json", {"name": "main", "protected": True})):
            with self.subTest(branch=branch):
                f = self.facts(self.github_repo("r%d" % n), router(branch=branch, rules="rules_empty.json"))
                for key in ("forge.thread_resolution", "forge.required_approvals", "forge.strict_up_to_date"):
                    self.assertEqual(f[key]["value"], "unknown", key)
                    self.assertEqual(f[key]["source"], CLASSIC)
                    self.assertIsNot(f[key]["value"], False)

    def test_ruleset_states_what_classic_hides(self):
        rules = [[{"type": "pull_request", "parameters": {"required_review_thread_resolution": True,
                                                          "required_approving_review_count": 2}}]]
        f = self.facts(self.github_repo(), router(branch="branch_classic.json", rules=rules))
        self.assertIs(f["forge.thread_resolution"]["value"], True)
        self.assertEqual(f["forge.required_approvals"]["value"], "unknown")  # classic may require more: only a floor
        self.assertEqual(f["forge.required_approvals"]["source"], CLASSIC)
        self.assertEqual(f["forge.strict_up_to_date"]["value"], "unknown")
        f = self.facts(self.github_repo("r2"), router(branch="branch_ruleset_only.json", rules=rules))
        self.assertEqual(f["forge.required_approvals"]["value"], 2)  # no classic protection: the ruleset's count stands

    def test_a_ruleset_leaving_a_setting_off_does_not_state_it_while_classic_may_hide_it(self):
        """A ruleset with the setting off says nothing about classic protection's own requirement."""
        f = self.facts(self.github_repo(), router(branch="branch_classic.json", rules="rules_pull_request.json"))
        self.assertEqual(f["forge.required_approvals"]["value"], "unknown")
        self.assertEqual(f["forge.required_approvals"]["source"], CLASSIC)
        self.assertIs(f["forge.thread_resolution"]["value"], True)

    def test_ruleset_only_branch_states_not_required(self):
        """Classic protection disabled is an answer: a fact the rulesets don't state reads as not required."""
        f = self.facts(self.github_repo(), router(branch="branch_ruleset_only.json", rules="rules_empty.json"))
        self.assertEqual(f["forge.required_checks"]["value"], "none")
        self.assertEqual(f["forge.required_checks"]["source"], RULES_CMD + " + " + BRANCH_CMD)
        self.assertIs(f["forge.thread_resolution"]["value"], False)
        self.assertEqual(f["forge.required_approvals"]["value"], 0)
        self.assertIs(f["forge.strict_up_to_date"]["value"], False)
        self.assertIs(f["forge.merge_queue"]["value"], False)
        # What a ruleset does state still wins over the absence.
        f = self.facts(self.github_repo("r2"), router(branch="branch_ruleset_only.json", rules="rules_pull_request.json"))
        self.assertIs(f["forge.thread_resolution"]["value"], True)
        self.assertEqual(f["forge.strict_up_to_date"]["value"], False)
        f = self.facts(self.github_repo("r3"), router(branch="branch_ruleset_only.json", rules="rules_full.json"))
        self.assertEqual(f["forge.required_checks"]["value"], ["example-build", "example-lint", "example-test"])

    def test_absent_merge_keys_are_unknown(self):
        f = self.facts(self.github_repo(), router(repo="repo_readonly.json"))
        for key in ("forge.merge_methods", "forge.delete_branch_on_merge"):
            self.assertEqual(f[key]["value"], "unknown", key)
            self.assertEqual(f[key]["source"], HIDDEN, key)
        f = self.facts(self.github_repo("r2"), router(repo="repo_admin.json"))
        self.assertIs(f["forge.delete_branch_on_merge"]["value"], True)
        self.assertEqual(f["forge.merge_methods"]["value"], ["squash"])

    def test_ruleset_narrows_merge_methods(self):
        repo = dict(fixture("repo_admin.json"), allow_merge_commit=True, allow_squash_merge=True, allow_rebase_merge=True)
        rules = [[{"type": "pull_request", "parameters": {"allowed_merge_methods": ["squash", "rebase"],
                                                          "required_approving_review_count": 0,
                                                          "required_review_thread_resolution": False}}]]
        f = self.facts(self.github_repo(), router(repo=repo, rules=rules))
        self.assertEqual(f["forge.merge_methods"]["value"], ["squash", "rebase"])
        self.assertEqual(f["forge.merge_methods"]["source"], REPO_CMD + " + " + RULES_CMD)

    def test_nonexistent_branch_gives_unknown(self):
        f = self.facts(self.github_repo(), router(branch=None))
        for key in ("forge.required_checks", "forge.thread_resolution", "forge.required_approvals",
                    "forge.strict_up_to_date", "forge.merge_queue"):
            self.assertEqual(f[key]["value"], "unknown", key)
            self.assertEqual(f[key]["source"], "gh exit 1", key)
        self.assertFalse([c for c in self.stub.gh_calls() if any("rules/branches" in a for a in c)])
        self.assertIs(f["forge.delete_branch_on_merge"]["value"], True)  # the repo read still stands

    def test_rules_read_with_paginate_slurp(self):
        pages = [[fixture("rules_pull_request.json")[0][2]],
                 [{"type": "required_status_checks", "parameters": {"strict_required_status_checks_policy": True,
                                                                    "required_status_checks": [{"context": "ci"}]}}]]
        f = self.facts(self.github_repo(), router(rules=pages))
        call = [c for c in self.stub.gh_calls() if any("rules/branches" in a for a in c)][0]
        self.assertIn("--paginate", call)
        self.assertIn("--slurp", call)
        self.assertIs(f["forge.thread_resolution"]["value"], True)
        self.assertEqual(f["forge.required_checks"]["value"], ["ci"])
        self.assertIs(f["forge.strict_up_to_date"]["value"], True)


class DefaultBranchTests(DetectCase):
    def test_default_branch_from_head_symref(self):
        # The forge's default branch wins over a stale clone symref, and the source says they differ.
        f = self.facts(self.github_repo(), router(repo=dict(fixture("repo_admin.json"), default_branch="other")))
        self.assertEqual(f["repo.default_branch"]["value"], "other")
        self.assertEqual(f["repo.default_branch"]["source"],
                         REPO_CMD + " (differs from git symbolic-ref refs/remotes/origin/HEAD)")

    def test_default_branch_agreeing_sources_name_the_forge(self):
        f = self.facts(self.github_repo(), router())
        self.assertEqual((f["repo.default_branch"]["value"], f["repo.default_branch"]["source"]), ("main", REPO_CMD))

    def test_default_branch_falls_back_to_the_symref_when_the_forge_is_unreachable(self):
        f = self.facts(self.github_repo(), lambda argv: FileNotFoundError("gh"))
        self.assertEqual(f["repo.default_branch"]["value"], "main")
        self.assertEqual(f["repo.default_branch"]["source"], "git symbolic-ref refs/remotes/origin/HEAD")

    def test_effective_view_resolves_the_default_branch_with_the_same_function(self):
        import inspect
        self.assertIn("resolve_default_branch", inspect.getsource(profiledetect.effective_view))

    def test_default_branch_falls_back_to_gh_repo_call(self):
        f = self.facts(self.github_repo(head=False), router())
        self.assertEqual(f["repo.default_branch"]["value"], "main")
        self.assertEqual(f["repo.default_branch"]["source"], REPO_CMD)

    def test_default_branch_unknown_when_neither(self):
        f = self.facts(self.github_repo(head=False), lambda argv: FileNotFoundError("gh"))
        self.assertEqual(f["repo.default_branch"]["value"], "unknown")
        self.assertEqual(f["repo.default_branch"]["source"], "gh not found")
        self.assertEqual(f["forge.required_checks"]["value"], "unknown")


class SeamAndEncodingTests(DetectCase):
    def test_every_gh_call_has_no_prompt_no_colour_and_a_timeout(self):
        path = self.github_repo(remote="https://ghe.example.com/example-org/example-repo.git")
        self.facts(path, router())
        self.assertTrue(self.stub.gh_kwargs)
        for kwargs in self.stub.gh_kwargs:
            self.assertEqual(kwargs["env"]["GH_PROMPT_DISABLED"], "1")
            self.assertEqual(kwargs["env"]["NO_COLOR"], "1")
            self.assertEqual(kwargs["timeout"], 20)
            self.assertIs(kwargs["stdin"], subprocess.DEVNULL)

    def test_branch_name_is_url_encoded_in_the_api_path(self):
        repo = dict(fixture("repo_admin.json"), default_branch="feat/x#1")
        self.facts(self.github_repo(head=False), router(repo=repo))
        paths = [c[-1] for c in self.stub.gh_calls() if c[1] == "api"]
        self.assertTrue(any(p.endswith("/branches/feat%2Fx%231") for p in paths), paths)
        self.assertTrue(any(p.endswith("/rules/branches/feat%2Fx%231") for p in paths), paths)
        self.assertNotIn("feat/x#1", " ".join(" ".join(c) for c in self.stub.gh_calls() if c[1] == "api"))


class ForgeFailureTests(DetectCase):
    def forge_unknown(self, handler, reason):
        f = self.facts(self.github_repo(), handler)
        forge = {k: v for k, v in f.items() if k.startswith("forge.")}
        self.assertEqual(len(forge), 7)
        for key, fact in forge.items():
            self.assertEqual(fact["value"], "unknown", key)
            self.assertEqual(fact["source"], reason, key)
            self.assertEqual(fact["kind_hint"], "info", key)

    def test_gh_missing_gives_unknown(self):
        self.forge_unknown(lambda argv: FileNotFoundError("gh"), "gh not found")
        env = {"PATH": "/usr/bin:/bin", "GIT_CONFIG_GLOBAL": self.gitconfig, "GIT_CONFIG_NOSYSTEM": "1",
               "CLAUDE_CONFIG_DIR": os.path.join(self.tmp, "cfg"), "HOME": os.path.join(self.tmp, "home")}
        proc = subprocess.run([sys.executable, CLI, "--cwd", self.github_repo("cli"), "--json"], env=env,
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        facts = by_key(json.loads(proc.stdout))
        self.assertEqual(facts["forge.required_checks"]["source"], "gh not found")

    def test_gh_unauthenticated_gives_unknown(self):
        self.forge_unknown(lambda argv: done(argv, "", 4, "To get started with GitHub CLI, please run: gh auth login"),
                           "gh exit 4")

    def test_gh_timeout_gives_unknown(self):
        self.forge_unknown(lambda argv: subprocess.TimeoutExpired("gh", 20), "timed out")

    def test_gh_non_json_output_gives_unknown(self):
        self.forge_unknown(lambda argv: done(argv, "Welcome to gh\n", 0), "not JSON")

    def test_gh_rate_limit_403_gives_unknown(self):
        body = json.dumps(fixture("rate_limit.json"))
        self.forge_unknown(lambda argv: done(argv, body, 1, "gh: API rate limit exceeded for user ID 1. (HTTP 403)"),
                           "rate limited")

    def test_failure_reasons_come_from_the_fixed_list(self):
        import re
        path = self.github_repo()
        leak = "fatal: cannot open %s/.git (url https://user:%s%sgithub.com/o/r.git)" % (path, TOKEN, AT)
        stub = Stub(lambda argv: done(argv, "", 1, leak))
        facts = profiledetect.detect(path, run=stub)
        unknown = [f for f in facts if f["value"] == "unknown"]
        self.assertTrue(unknown)
        for fact in unknown:
            self.assertTrue(any(re.fullmatch(form, fact["source"]) for form in REASON_FORMS), fact)
        failing_git = Stub(lambda argv: done(argv, "", 1, leak), git_handler=lambda argv: done(argv, "", 128, leak))
        facts = profiledetect.detect(path, run=failing_git)
        dumped = json.dumps(facts)
        self.assertNotIn(path, dumped)
        self.assertNotIn(TOKEN, dumped)
        for fact in facts:
            if fact["value"] == "unknown":
                self.assertTrue(any(re.fullmatch(form, fact["source"]) for form in REASON_FORMS), fact)


class HostTests(DetectCase):
    def test_hostname_always_passed(self):
        f = self.facts(self.github_repo(), router())
        for call in self.stub.gh_calls():
            if call[1] == "api":
                self.assertEqual(call[call.index("--hostname") + 1], "github.com", call)
            if call[1] == "pr":
                self.assertEqual(call[call.index("-R") + 1], "github.com/example-org/example-repo")
                self.assertNotIn("--hostname", call)
        for key, fact in f.items():
            if key.startswith("forge.") and fact["value"] != "unknown":
                self.assertIn("--hostname github.com", fact["source"], key)

    def test_ghes_host_uses_its_hostname(self):
        path = self.github_repo(remote="https://ghe.example.com/example-org/example-repo.git")
        f = self.facts(path, router())
        self.assertTrue(any(c[:5] == ["gh", "auth", "status", "--active", "--hostname"] and c[5] == "ghe.example.com"
                            for c in self.stub.gh_calls()))
        self.assertIn("--hostname ghe.example.com", f["forge.required_checks"]["source"] + f["forge.thread_resolution"]["source"])
        api = [c for c in self.stub.gh_calls() if c[1] == "api"]
        self.assertTrue(api and all(c[c.index("--hostname") + 1] == "ghe.example.com" for c in api))

    def test_unauthenticated_host_gives_unknown_without_api_call(self):
        path = self.github_repo(remote="https://ghe.example.com/example-org/example-repo.git")

        def handler(argv):
            return done(argv, "", 1, "not logged in") if argv[1] == "auth" else done(argv, "{}")
        f = self.facts(path, handler)
        self.assertEqual(f["forge.required_checks"]["source"], "not a GitHub host")
        self.assertFalse([c for c in self.stub.gh_calls() if c[1] == "api"])

    def test_non_github_host_gives_unknown_without_gh(self):
        path = self.github_repo(remote="https://gitlab.com/example-org/example-repo.git")
        f = self.facts(path, router())
        self.assertEqual(self.stub.gh_calls(), [])
        self.assertEqual(f["forge.required_checks"]["value"], "unknown")
        self.assertEqual(f["forge.required_checks"]["source"], "not a GitHub host")

    def test_no_remote_and_ambiguous_remote_give_unknown(self):
        f = self.facts(self.repo("plain"), router())
        self.assertEqual(f["repo.identity"]["value"], "none")
        self.assertEqual(f["forge.required_checks"]["source"], "no remote")
        path = self.repo("two", remotes={"origin": REMOTE, "upstream": "https://github.com/team/example-repo.git"})
        f = self.facts(path, router())
        self.assertEqual(f["repo.identity"]["value"], {"ambiguous": ["upstream", "origin"]})
        self.assertEqual(f["forge.required_checks"]["source"], "remote ambiguous")
        self.assertEqual(self.stub.gh_calls(), [])
        for fact in profiledetect.detect(path, run=Stub(router())):
            if fact["value"] == "unknown":
                self.assertTrue(any(re.fullmatch(form, fact["source"]) for form in REASON_FORMS), fact)

    def test_every_listed_reason_is_a_known_form(self):
        for reason in profiledetect.REASONS:
            self.assertTrue(any(re.fullmatch(form, reason.replace("<n>", "1")) for form in REASON_FORMS), reason)
        self.assertIn("no remote", profiledetect.REASONS)
        self.assertIn("remote ambiguous", profiledetect.REASONS)

    def test_remote_flag_settles_the_choice(self):
        path = self.repo("two", remotes={"origin": REMOTE, "upstream": "https://github.com/team/example-repo.git"})
        f = self.facts(path, router(), remote="upstream")
        self.assertEqual(f["repo.remote"]["value"], "upstream")
        self.assertEqual(f["repo.identity"]["value"], {"host": "github.com", "owner": "team", "repo": "example-repo"})


class CommitsAndStandardsTests(DetectCase):
    def test_commit_lint_config(self):
        path = self.repo("c")
        self.assertNotIn("commits.lint_config", self.facts(path))
        self.ship(path, "commitlint.config.js", "module.exports = {}\n")
        f = self.facts(path)["commits.lint_config"]
        self.assertEqual((f["value"], f["source"], f["kind_hint"]), ("commitlint.config.js", "commitlint.config.js", "rule"))
        other = self.repo("c2")
        self.ship(other, "package.json", json.dumps({"commitlint": {"extends": ["x"]}}))
        self.assertEqual(self.facts(other)["commits.lint_config"]["source"], "package.json")

    def test_husky_hook_chain_and_lint_staged(self):
        path = self.repo("h")
        self.assertNotIn("commits.hook_chain", self.facts(path))
        self.put(path, ".husky/pre-commit", '. "$(dirname -- "$0")/_/husky.sh"\n# comment\nnpx lint-staged\nnpm test\n')
        self.put(path, ".husky/_/husky.sh", "x\n")
        self.ship(path, "package.json", json.dumps({"lint-staged": {"*.ts": "eslint"}}))
        f = self.facts(path)["commits.hook_chain"]
        self.assertNotIn("hooks", [k for k, v in f["value"].items() if v])  # untracked: nothing the team ships yet
        git(path, "add", ".husky/pre-commit")
        f = self.facts(path)["commits.hook_chain"]
        self.assertEqual(f["source"], ".husky")
        self.assertEqual(f["value"]["hooks"], [{"name": "pre-commit", "commands": ["npx lint-staged", "npm test"]}])
        self.assertIs(f["value"]["lint_staged"], True)
        self.assertEqual(f["kind_hint"], "rule")

    def test_hook_lines_with_credentials_or_assignments_are_dropped(self):
        path = self.repo("sec")
        self.put(path, ".husky/pre-commit", "export NPM_TOKEN=abc123\nFOO=bar npm run x\n"
                 "curl -H 'Authorization: Bearer abc' https://example.org\nnpx lint-staged\n")
        git(path, "add", ".husky/pre-commit")
        f = self.facts(path)["commits.hook_chain"]
        self.assertEqual(f["value"]["hooks"], [{"name": "pre-commit", "commands": ["npx lint-staged"]}])
        self.assertNotIn("abc", json.dumps(f))

    def test_a_tracked_hook_that_links_outside_the_repo_is_not_read(self):
        path = self.repo("link")
        outside = os.path.join(self.tmp, "outside.txt")
        with open(outside, "w") as fh:
            fh.write("a line from elsewhere\n")
        os.makedirs(os.path.join(path, ".husky"))
        os.symlink(outside, os.path.join(path, ".husky", "pre-commit"))
        git(path, "add", ".husky/pre-commit")
        self.assertNotIn("a line from elsewhere", json.dumps(self.facts(path)))

    def test_the_home_directory_comes_from_the_injected_env(self):
        path = self.repo("homeenv")
        home = "/" + "ho" + "me/zed"  # built in pieces: the leak check flags a literal home path
        self.put(path, ".husky/pre-commit", "cd %s/x && npm test\n" % home)
        git(path, "add", ".husky/pre-commit")
        f = self.facts(path, env=dict(os.environ, HOME=home))["commits.hook_chain"]
        self.assertEqual(f["value"]["hooks"][0]["commands"], ["cd <home>/x && npm test"])

    def test_each_credential_form_is_dropped(self):
        long_key = "A1b2C3d4E5f6G7h8I9j0K1l2"  # 24 key-like characters
        for bad in ("docker login -u u -p pw", "curl -u user:pw https://example.org", "deploy --key abc",
                    "tool --password hunter2", "mytool --passwd x", "run " + long_key, "x -p secretvalue"):
            with self.subTest(bad=bad):
                self.assertTrue(profiledetect._secretish(bad), bad)
        for fine in ("npx lint-staged", "npm test", "python3 tools/check-section-refs.py", "pnpm run lint --fix",
                     "git diff --cached --name-only"):
            with self.subTest(fine=fine):
                self.assertFalse(profiledetect._secretish(fine), fine)

    def test_a_file_the_team_does_not_track_states_nothing_about_the_team(self):
        path = self.repo("untracked")
        self.put(path, "commitlint.config.js", "module.exports = {}\n")  # untracked, as a gitignored one is
        self.put(path, "nx.json", "{}\n")
        self.put(path, ".paradev/config.toml", "[x]\n")
        self.put(path, "pnpm-lock.yaml", "x\n")
        self.put(path, "CLAUDE.md", "# Rules\n")
        self.put(path, ".lintstagedrc.json", "{}\n")
        keys = ("commits.lint_config", "build.nx", "backend.paradev", "build.package_manager", "standards.claude_md",
                "commits.hook_chain")
        f = self.facts(path)
        for key in keys:
            self.assertNotIn(key, f)
        for rel in ("commitlint.config.js", "nx.json", ".paradev/config.toml", "pnpm-lock.yaml", "CLAUDE.md",
                    ".lintstagedrc.json"):
            git(path, "add", "-f", "--", rel)  # the tracked control: the same files now read
        f = self.facts(path)
        for key in keys:
            self.assertIn(key, f)

    def test_package_json_keys_count_only_from_a_tracked_package_json(self):
        path = self.repo("pkguntracked")
        self.put(path, "package.json", json.dumps({"commitlint": {}, "lint-staged": {"*.ts": "eslint"}}))
        f = self.facts(path)
        self.assertNotIn("commits.lint_config", f)
        self.assertNotIn("commits.hook_chain", f)
        git(path, "add", "package.json")
        f = self.facts(path)
        self.assertEqual(f["commits.lint_config"]["source"], "package.json")
        self.assertIn("commits.hook_chain", f)

    def test_an_empty_husky_folder_names_no_folder(self):
        path = self.repo("eh")
        os.makedirs(os.path.join(path, ".husky"))
        self.ship(path, "package.json", json.dumps({"lint-staged": {"*.ts": "eslint"}}))
        f = self.facts(path)["commits.hook_chain"]
        self.assertIsNone(f["value"]["folder"])
        self.assertEqual(f["value"]["hooks"], [])

    def test_core_hookspath_read(self):
        path = self.repo("p")
        self.put(path, "tools/hooks/commit-msg", "#!/bin/sh\nnpx commitlint --edit\n")
        git(path, "add", "tools/hooks/commit-msg")
        git(path, "config", "core.hooksPath", "tools/hooks")
        f = self.facts(path)["commits.hook_chain"]
        self.assertEqual(f["source"], "tools/hooks")
        self.assertEqual(f["value"]["hooks"], [{"name": "commit-msg", "commands": ["npx commitlint --edit"]}])

    def test_git_hooks_dir_skips_samples(self):
        path = self.repo("g")
        hooks = os.path.join(path, ".git", "hooks")
        os.makedirs(hooks, exist_ok=True)
        for name in os.listdir(hooks):
            os.unlink(os.path.join(hooks, name))
        self.put(path, ".git/hooks/pre-commit.sample", "#!/bin/sh\nexit 0\n")
        self.assertNotIn("commits.hook_chain", self.facts(path))
        self.put(path, ".git/hooks/pre-push", "#!/bin/sh\nnpm run verify\n")
        # An active script in .git/hooks is this machine's: never a team rule, its name only, as information.
        facts = self.facts(path)
        self.assertNotIn("commits.hook_chain", facts)
        local = facts["commits.local_hooks"]
        self.assertEqual((local["value"], local["kind_hint"], local["profile_heading"]), (["pre-push"], "info", None))
        self.assertNotIn("npm run verify", json.dumps(facts))

    def test_untracked_files_under_core_hookspath_are_machine_local(self):
        path = self.repo("lh")
        self.put(path, "tools/hooks/commit-msg", "#!/bin/sh\nnpx commitlint --edit\n")
        git(path, "config", "core.hooksPath", "tools/hooks")
        facts = self.facts(path)
        self.assertNotIn("commits.hook_chain", facts)
        self.assertEqual(facts["commits.local_hooks"]["value"], ["commit-msg"])

    def test_standards_absent_and_present(self):
        path = self.repo("s")
        f = self.facts(path)
        self.assertNotIn("standards.claude_md", f)
        self.assertNotIn("standards.linked_docs", f)
        self.ship(path, "CLAUDE.md", "# Rules\nSee [testing](docs/testing.md#x), `docs/boundaries.md`, [web](https://example.com/a.md)\n"
                                    "and [gone](docs/gone.md) and `not-a-doc.txt`.\n")
        self.ship(path, "docs/testing.md")
        self.ship(path, "docs/boundaries.md")
        f = self.facts(path)
        self.assertEqual((f["standards.claude_md"]["value"], f["standards.claude_md"]["source"]), (True, "CLAUDE.md"))
        self.assertEqual(f["standards.claude_md"]["kind_hint"], "info")

    def test_linked_docs_are_paths_only(self):
        path = self.repo("l")
        self.ship(path, "CLAUDE.md", "See [testing](docs/testing.md#x), `docs/boundaries.md`, [web](https://example.com/a.md)\n"
                                    "and [gone](docs/gone.md).\n")
        self.ship(path, "docs/testing.md", "SECRET BODY TEXT\n")
        self.ship(path, "docs/boundaries.md")
        git(path, "add", "docs")
        f = self.facts(path)["standards.linked_docs"]
        self.assertEqual(f["value"], ["docs/boundaries.md", "docs/testing.md"])
        self.assertNotIn("SECRET BODY TEXT", json.dumps(f))

    def test_an_untracked_linked_doc_is_not_cited(self):
        path = self.repo("lu")
        self.ship(path, "CLAUDE.md", "See `docs/plan.md` and `docs/kept.md`.\n")
        self.put(path, "docs/plan.md")
        self.put(path, "docs/kept.md")
        git(path, "add", "docs/kept.md")
        self.assertEqual(self.facts(path)["standards.linked_docs"]["value"], ["docs/kept.md"])


class UiFactTests(DetectCase):
    """`ui.present`: whether the repo ships a UI. It gates setup's UI walkthrough and is never drafted as a line."""

    def ui(self, path):
        return self.facts(path)["ui.present"]

    def assert_not_drafted(self, f):
        self.assertEqual(f["kind_hint"], "info")
        self.assertIsNone(f["profile_heading"])
        self.assertIsNone(f["profile_key"])

    def test_ui_dependency_in_root_package(self):
        path = self.repo("ui1")
        self.ship(path, "package.json", json.dumps({"dependencies": {"react": "18"}}))
        f = self.ui(path)
        self.assertEqual(f["value"], "yes")
        self.assertIn("package.json", f["source"])
        self.assertIn("react", f["source"])
        self.assert_not_drafted(f)

    def test_ui_dependency_in_monorepo_package(self):
        path = self.repo("ui2")
        self.ship(path, "apps/web/package.json", json.dumps({"devDependencies": {"vue": "3"}}))
        f = self.ui(path)
        self.assertEqual(f["value"], "yes")
        self.assertTrue(f["source"].startswith("apps/web/package.json"), f["source"])

    def test_ui_component_file(self):
        for n, rel in enumerate(["src/Button.tsx", "src/x.vue", "src/x.svelte", "src/x.stories.mdx", "src/a.jsx",
                                 "src/Café/Näme.tsx"]):
            with self.subTest(rel=rel):
                path = self.repo("uif%d" % n)
                self.ship(path, rel)
                f = self.ui(path)
                self.assertEqual((f["value"], f["source"]), ("yes", rel))

    def test_ui_stories_data_files_are_not_components(self):
        path = self.repo("uistories")
        self.ship(path, "fixtures/users.stories.json")
        self.ship(path, "fixtures/notes.stories.md")
        self.assertEqual(self.ui(path)["value"], "no")
        self.ship(path, "src/a.stories.ts")  # the positive control on the same repo
        self.assertEqual(self.ui(path)["value"], "yes")

    def test_ui_backend_only_is_no(self):
        path = self.repo("ui3")
        self.ship(path, "package.json", json.dumps({"dependencies": {"express": "4"}}))
        self.ship(path, "server.ts")
        f = self.ui(path)
        self.assertEqual(f["value"], "no")
        self.assert_not_drafted(f)

    def test_ui_ignores_pruned_and_untracked(self):
        path = self.repo("ui4")
        self.ship(path, "node_modules/react/package.json", json.dumps({"dependencies": {"react": "x"}}))
        self.ship(path, "vendor/a.tsx")
        self.put(path, "src/App.tsx")  # untracked
        self.assertEqual(self.ui(path)["value"], "no")
        self.ship(path, "src/App.tsx")  # the positive control on the same repo
        self.assertEqual(self.ui(path)["value"], "yes")

    def test_ui_bad_package_json_skipped(self):
        path = self.repo("ui5")
        self.ship(path, "package.json", "{not json")
        self.ship(path, "apps/a/package.json", "[]")
        self.ship(path, "apps/b/package.json", json.dumps({"dependencies": ["react"]}))
        self.assertEqual(self.ui(path)["value"], "no")

    def test_ui_package_symlink_out_of_the_repo_is_not_read(self):
        path = self.repo("ui6")
        outside = self.write(self.tmp, "elsewhere/package.json", json.dumps({"dependencies": {"react": "18"}}))
        os.symlink(outside, os.path.join(path, "package.json"))
        git(path, "add", "-f", "--", "package.json")
        self.assertEqual(self.ui(path)["value"], "no")

    def test_ui_unknown_when_git_fails(self):
        path = self.repo("ui7")
        self.ship(path, "src/Button.tsx")

        def git_handler(argv):
            if "ls-files" in argv:
                return done(argv, "", 128, "fatal: bad")
            return subprocess.run(argv, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        f = self.facts(path, run=Stub(router(), git_handler=git_handler))["ui.present"]
        self.assertEqual(f["value"], "unknown")
        self.assertRegex(f["source"], r"git exit \d+")
        self.assertTrue(any("ls-files" in c for c in self.stub.calls))

    def test_ui_unknown_in_a_folder_that_is_not_a_repo(self):
        plain = os.path.join(self.tmp, "plain")
        os.makedirs(plain)
        f = self.ui(plain)
        self.assertEqual(f["value"], "unknown")
        self.assertRegex(f["source"], r"git exit \d+")

    def test_ui_reads_the_same_from_a_subfolder(self):
        path = self.repo("ui8")
        self.ship(path, "src/Button.tsx")
        self.ship(path, "docs/a.md")
        self.assertEqual(self.ui(os.path.join(path, "docs"))["value"], "yes")

    def test_ui_truncated_when_the_package_cap_is_hit(self):
        path = self.repo("ui9")
        for n in range(3):
            self.ship(path, "p%d/package.json" % n, json.dumps({"dependencies": {"express": "4"}}))
        with mock.patch.object(profiledetect, "UI_MAX_PACKAGES", 2):
            f = self.ui(path)
        self.assertEqual((f["value"], f["source"]), ("unknown", "truncated"))

    def test_ui_fact_never_drafted(self):
        self.assertNotIn("ui.present", profiledetect.PLACEMENT)


class BuildAndPortTests(DetectCase):
    def port(self, path, key="ports.apps-web"):
        return self.facts(path)[key]

    def vite(self, body):
        path = self.repo("p" + str(abs(hash(body)) % 10**6))
        self.put(path, "apps/web/vite.config.ts", body)
        return path

    def test_nx_and_package_manager(self):
        path = self.repo("b")
        f = self.facts(path)
        self.assertNotIn("build.nx", f)
        self.assertNotIn("build.package_manager", f)
        self.ship(path, "nx.json", "{}\n")
        self.ship(path, "pnpm-lock.yaml", "x\n")
        f = self.facts(path)
        self.assertIs(f["build.nx"]["value"], True)
        self.assertEqual(f["build.nx"]["kind_hint"], "info")
        self.assertIsNone(f["build.nx"]["profile_key"])
        self.assertEqual((f["build.package_manager"]["value"], f["build.package_manager"]["source"]),
                         ("pnpm", "pnpm-lock.yaml"))
        self.ship(path, "yarn.lock", "x\n")
        self.assertEqual(self.facts(path)["build.package_manager"]["value"], "unknown")

    def test_backend_config(self):
        path = self.repo("be")
        self.assertNotIn("backend.paradev", self.facts(path))
        self.ship(path, ".paradev/config.toml", "[x]\n")
        f = self.facts(path)["backend.paradev"]
        self.assertEqual((f["value"], f["source"], f["kind_hint"]), (True, ".paradev/config.toml", "info"))

    def test_the_port_scan_stops_at_its_cap_and_says_so(self):
        path = self.repo("cap")
        for n in range(6):
            self.put(path, "a%d/file.txt" % n)
        self.put(path, "zz/vite.config.ts", "export default { server: { port: 4200 } }\n")
        with mock.patch.object(profiledetect, "MAX_FILES", 3):
            f = self.facts(path)
        self.assertEqual((f["ports.scan"]["value"], f["ports.scan"]["source"]), ("unknown", "truncated"))
        self.assertNotIn("ports.zz", f)
        self.assertNotIn("ports.scan", self.facts(path))

    def test_the_top_level_and_a_folder_named_root_get_distinct_keys(self):
        path = self.repo("rootlane")
        self.put(path, "vite.config.ts", "export default { server: { port: 4200 } }\n")
        self.put(path, "root/server.js", "app.listen(3000)\n")
        ports = {k: f for k, f in self.facts(path).items() if k.startswith("ports.")}
        self.assertEqual(len(ports), 2)
        self.assertEqual(len({f["profile_key"] for f in ports.values()}), 2)

    def test_colliding_lane_slugs_get_distinct_stable_keys(self):
        path = self.repo("lanes")
        for folder in ("apps/web", "apps-web"):
            self.put(path, folder + "/vite.config.ts", "export default { server: { port: 4200 } }\n")
        facts = self.facts(path)
        ports = {k: f for k, f in facts.items() if k.startswith("ports.")}
        keys = {f["profile_key"] for f in ports.values()}
        self.assertEqual(len(ports), 2)  # one fact per folder, under distinct keys
        self.assertEqual(len(keys), 2)
        draft = "".join("## Shared-resource lanes\n\n" if i == 0 else "" for i in range(1))
        draft += "".join("- Rule: %s: x\n" % k for k in sorted(keys))
        profilelines.merge_profile(None, draft, "repo")  # no duplicate-key refusal
        self.assertEqual(profiledetect.lane_slugs(["apps/web"]), {"apps/web": "apps-web"})

    def test_vite_server_port(self):
        f = self.port(self.vite("export default { server: { port: 4200 } }\n"))
        self.assertEqual(f["value"], {"port": 4200, "protocol": "unknown"})
        self.assertEqual((f["kind_hint"], f["profile_key"], f["profile_heading"]),
                         ("info", "lane.apps-web", "Shared-resource lanes"))
        self.assertEqual(f["source"], "apps/web/vite.config.ts")

    def test_https_true_is_https(self):
        f = self.port(self.vite("export default { server: { port: 4200, https: true } }\n"))
        self.assertEqual(f["value"]["protocol"], "https")
        f = self.port(self.vite("export default { server: { port: 4200, https: { key: k, cert: c } } }\n"))
        self.assertEqual(f["value"]["protocol"], "https")

    def test_https_false_is_not_https(self):
        f = self.port(self.vite("export default { server: { port: 4200, https: false } }\n"))
        self.assertEqual(f["value"]["protocol"], "unknown")

    def test_hmr_and_preview_ports_ignored(self):
        body = "export default { server: { port: 4200, hmr: { port: 24678 }, proxy: { '/a': { target: 'http://x:9000' } } }, preview: { port: 4300 } }\n"
        self.assertEqual(self.port(self.vite(body))["value"]["port"], 4200)
        body = "export default { server: { hmr: { port: 24678 } }, preview: { port: 4300 } }\n"
        self.assertNotIn("ports.apps-web", self.facts(self.vite(body)))

    def test_commented_port_ignored(self):
        body = "export default { server: {\n // port: 3000,\n /* port: 3001 */ port: 4200 } }\n"
        self.assertEqual(self.port(self.vite(body))["value"]["port"], 4200)
        self.assertNotIn("ports.apps-web", self.facts(self.vite("export default { server: { /* port: 3001 */ } }\n")))

    def test_two_candidates_unknown(self):
        path = self.vite("export default { server: { port: 4200 } }\n")
        self.put(path, "apps/web/server.ts", "app.listen(3000)\n")
        self.assertEqual(self.port(path)["value"]["port"], "unknown")

    def test_script_port_flag_unknown(self):
        path = self.vite("export default { server: { port: 4200 } }\n")
        self.put(path, "apps/web/package.json", json.dumps({"scripts": {"dev": "vite --port 5000"}}))
        self.assertEqual(self.port(path)["value"]["port"], "unknown")

    def test_nonliteral_port_is_unknown(self):
        f = self.port(self.vite("export default { server: { port: Number(process.env.PORT) } }\n"))
        self.assertEqual(f["value"]["port"], "unknown")

    def test_literal_listen_and_playwright_component_port(self):
        path = self.repo("lp")
        self.put(path, "api/server.js", "const x = 1;\napp.listen(9090, () => {})\n")
        self.put(path, "ui/playwright-ct.config.ts", "export default { ctPort: 3100 }\n")
        self.put(path, "other/server.js", "app.listen(PORT)\n")
        f = self.facts(path)
        self.assertEqual(f["ports.api"]["value"]["port"], 9090)
        self.assertEqual(f["ports.ui"]["value"]["port"], 3100)
        self.assertNotIn("ports.other", f)

    def test_top_level_port_is_root(self):
        path = self.repo("root")
        self.put(path, "vite.config.js", "export default { server: { port: 5173 } }\n")
        f = self.facts(path)["ports.root"]
        self.assertEqual((f["profile_key"], f["source"]), ("lane.root", "vite.config.js"))

    def test_node_modules_not_scanned(self):
        path = self.repo("nm")
        self.put(path, "node_modules/x/vite.config.js", "export default { server: { port: 1 } }\n")
        self.assertFalse([k for k in self.facts(path) if k.startswith("ports.")])


class SkillTests(DetectCase):
    def skill(self, root, name, description="Use when testing.", folder=".claude/skills"):
        return self.put(root, "%s/%s/SKILL.md" % (folder, name),
                        "---\nname: %s\ndescription: %s\n---\nbody\n" % (name, description))

    def user_skill(self, name):
        self.skill(os.path.join(self.tmp, "cfg"), name, folder="skills")

    def plugin_install(self, plugin, skills, market="example-market"):
        base = os.path.join(self.tmp, "plugin-cache", plugin)
        for s in skills:
            self.put(base, "skills/%s/SKILL.md" % s, "---\nname: %s\n---\n" % s)
        cfg = os.path.join(self.tmp, "cfg")
        key = "%s@%s" % (plugin, market)
        installed = os.path.join(cfg, "plugins", "installed_plugins.json")
        data = json.load(open(installed))["plugins"] if os.path.exists(installed) else {}
        data[key] = [{"scope": "user", "installPath": base}]
        self.put(cfg, "plugins/installed_plugins.json", json.dumps({"version": 2, "plugins": data}))

    def test_tracked_means_in_index(self):
        path = self.repo("t")
        self.skill(path, "alpha")
        entry = self.facts(path)["skills.project"]["value"][0]
        self.assertEqual((entry["name"], entry["tracked"], entry["ignored"]), ("alpha", False, False))
        self.assertEqual(entry["description"], "Use when testing.")
        git(path, "add", ".claude/skills/alpha/SKILL.md")
        entry = self.facts(path)["skills.project"]["value"][0]
        self.assertEqual((entry["tracked"], entry["ignored"]), (True, False))

    def test_tracked_and_ignored_read_the_same_from_a_subfolder(self):
        path = self.repo("sub")
        self.skill(path, "alpha")
        git(path, "add", ".claude/skills/alpha/SKILL.md")
        os.makedirs(os.path.join(path, "sub"))
        entry = self.facts(os.path.join(path, "sub"))["skills.project"]["value"][0]
        self.assertEqual((entry["name"], entry["tracked"], entry["ignored"]), ("alpha", True, False))
        other = self.repo("sub2")
        self.put(other, ".gitignore", "/.claude/\n")
        self.skill(other, "beta")
        os.makedirs(os.path.join(other, "sub"))
        entry = self.facts(os.path.join(other, "sub"))["skills.project"]["value"][0]
        self.assertEqual((entry["tracked"], entry["ignored"]), (False, True))

    def test_ignored_claude_dir(self):
        path = self.repo("i")
        self.put(path, ".gitignore", ".claude/\n")
        self.skill(path, "alpha")
        entry = self.facts(path)["skills.project"]["value"][0]
        self.assertEqual((entry["tracked"], entry["ignored"]), (False, True))

    def test_no_project_skills_is_an_empty_list(self):
        self.assertEqual(self.facts(self.repo("e"))["skills.project"]["value"], [])

    def test_user_only_vs_plugin_skills(self):
        path = self.repo("u")
        self.user_skill("mine")
        self.user_skill("shared")
        self.skill(path, "shared")
        self.plugin_install("okpkg", ["fine", "mine"])
        f = self.facts(path)
        self.assertEqual(f["skills.user_only"]["value"], [])
        self.assertEqual(f["skills.user_only"]["source"], "user-config")
        self.assertEqual(f["skills.plugin"]["value"], [{"plugin": "okpkg", "skill": "fine"},
                                                       {"plugin": "okpkg", "skill": "mine"}])
        self.assertEqual(f["skills.plugin"]["source"], "user-config")
        self.user_skill("only-here")
        self.assertEqual(self.facts(path)["skills.user_only"]["value"], ["only-here"])

    def profile(self, path, role_map):
        self.ship(path, ".claude/skills/orchestrator-profile/SKILL.md",
                 "---\nname: orchestrator-profile\ndescription: x\n---\n\n## Role map\n\n%s\n\n## Readiness bar\n\nnone\n" % role_map)

    def test_named_missing_lists_only_unavailable_plugin_tokens(self):
        path = self.repo("nm")
        self.skill(path, "acme-local")
        self.plugin_install("okpkg", ["fine"])
        self.profile(path, "| Debug | `gonepkg:skill`, `okpkg:fine`, `acme-local`, `high`, `main`, `okpkg:absent` |")
        f = self.facts(path)
        self.assertEqual(f["skills.named_missing"]["value"], ["gonepkg:skill", "okpkg:absent"])

    def test_named_user_only_lists_user_folder_skill(self):
        path = self.repo("nu")
        self.user_skill("mine")
        self.profile(path, "| Debug | `mine`, `high`, `elsewhere` |")
        self.assertEqual(self.facts(path)["skills.named_user_only"]["value"], ["mine"])

    def test_example_profile_named_missing_empty(self):
        path = self.repo("ex")
        example = os.path.join(PLUGIN, "examples", "orchestrator-profile", "SKILL.md")
        target = os.path.join(path, ".claude", "skills", "orchestrator-profile", "SKILL.md")
        os.makedirs(os.path.dirname(target))
        shutil.copy(example, target)
        git(path, "add", "-f", "--", ".claude/skills/orchestrator-profile/SKILL.md")
        self.plugin_install("other", ["x"])  # an install record exists, so "nothing missing" is something it can say
        f = self.facts(path)
        self.assertEqual(f["skills.named_missing"]["value"], [])
        self.assertEqual(f["skills.named_user_only"]["value"], [])

    def test_no_install_record_reads_unknown_not_missing(self):
        path = self.repo("nr")
        self.profile(path, "| Debug | `gonepkg:skill` |")
        f = self.facts(path)["skills.named_missing"]
        self.assertEqual((f["value"], f["source"]), ("unknown", "not JSON"))

    def test_no_profile_no_teammate_checks(self):
        f = self.facts(self.repo("np"))
        self.assertNotIn("skills.named_missing", f)
        self.assertNotIn("skills.named_user_only", f)


class ProfileStateTests(DetectCase):
    PROFILE = ".claude/skills/orchestrator-profile/SKILL.md"

    def state(self, path, handler=None):
        return self.facts(path, handler or router())["profile.shared"]

    def test_absent_and_present(self):
        path = self.repo("a")
        f = self.state(path)
        self.assertEqual((f["value"], f["kind_hint"]), ("absent", "info"))
        self.write(path, self.PROFILE, "x\n")
        self.assertEqual(self.state(path)["value"], "absent")  # a local file nobody tracks is not a shared profile
        git(path, "add", "-f", self.PROFILE)
        f = self.state(path)
        self.assertEqual((f["value"], f["source"]), ("present", self.PROFILE))

    def test_profile_on_default_branch_only(self):
        path = self.github_repo("d")
        self.write(path, self.PROFILE, "x\n")
        git(path, "add", "-A")
        git(path, "commit", "-q", "-m", "profile")
        self.set_head(path, "origin")  # origin/main now holds the profile
        git(path, "checkout", "-q", "-b", "work", "HEAD~1")
        self.assertFalse(os.path.exists(os.path.join(path, self.PROFILE)))
        self.assertEqual(self.state(path)["value"], "on-default-branch")

    def test_profile_in_flight_on_other_branch(self):
        path = self.github_repo("o")
        git(path, "checkout", "-q", "-b", "draft")
        self.write(path, self.PROFILE, "x\n")
        git(path, "add", "-A")
        git(path, "commit", "-q", "-m", "profile")
        git(path, "checkout", "-q", "main")
        f = self.state(path)
        self.assertEqual(f["value"], "in-flight draft")

    def test_a_pr_list_at_its_limit_reads_truncated_not_absent(self):
        for count, want in ((profiledetect.PR_LIMIT, ("unknown", "truncated")), (profiledetect.PR_LIMIT - 1, ("absent", None))):
            with self.subTest(count=count):
                prs = [{"number": n, "headRefName": "b%d" % n, "files": [{"path": "a.txt"}]} for n in range(count)]
                f = self.state(self.github_repo("pr%d" % count), router(prs=prs))
                self.assertEqual(f["value"], want[0])
                if want[1]:
                    self.assertEqual(f["source"], want[1])
        big = [{"number": 1, "headRefName": "b", "files": [{"path": "f%d" % n} for n in range(profiledetect.FILES_LIMIT)]}]
        f = self.state(self.github_repo("files"), router(prs=big))
        self.assertEqual((f["value"], f["source"]), ("unknown", "truncated"))

    def test_a_branch_merged_into_the_default_is_not_in_flight(self):
        path = self.github_repo("merged")
        git(path, "checkout", "-q", "-b", "old")
        self.write(path, self.PROFILE, "x\n")
        git(path, "add", "-A")
        git(path, "commit", "-q", "-m", "profile")
        git(path, "checkout", "-q", "main")
        git(path, "merge", "-q", "--ff-only", "old")
        git(path, "update-ref", "refs/remotes/origin/main", "main")
        git(path, "rm", "-q", "-r", "--cached", ".claude")
        os.unlink(os.path.join(path, self.PROFILE))
        git(path, "commit", "-q", "-m", "remove")
        git(path, "update-ref", "refs/remotes/origin/main", "main")
        self.assertEqual(self.state(path)["value"], "absent")  # `old` is merged into the default branch

    def test_in_flight_is_one_tree_read_however_many_branches(self):
        path = self.github_repo("many")
        for n in range(12):  # each holds a commit the default branch lacks, so none is "merged"
            git(path, "checkout", "-q", "-b", "b%d" % n)
            git(path, "commit", "-q", "--allow-empty", "-m", "b%d" % n)
        git(path, "checkout", "-q", "main")
        self.state(path)
        self.assertEqual(len([c for c in self.stub.calls if "cat-file" in c]), 1)

    def test_a_git_timeout_in_the_ref_pass_reads_unknown(self):
        path = self.github_repo("slow")

        def git_handler(argv):
            if "for-each-ref" in argv:
                return subprocess.TimeoutExpired(argv, 10)
            return subprocess.run(argv, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        f = self.facts(path, run=Stub(router(), git_handler=git_handler))["profile.shared"]
        self.assertEqual((f["value"], f["source"]), ("unknown", "timed out"))

    def test_a_timeout_in_the_batch_read_reads_unknown(self):
        path = self.github_repo("slowbatch")
        git(path, "checkout", "-q", "-b", "other")
        git(path, "commit", "-q", "--allow-empty", "-m", "other")
        git(path, "checkout", "-q", "main")

        def git_handler(argv):
            if "cat-file" in argv and "--batch-check" in argv:
                return subprocess.TimeoutExpired(argv, 10)
            return subprocess.run(argv, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        f = self.facts(path, run=Stub(router(), git_handler=git_handler))["profile.shared"]
        self.assertEqual((f["value"], f["source"]), ("unknown", "timed out"))

    def test_a_remote_branch_holding_the_profile_counts_when_the_local_one_lacks_it(self):
        path = self.github_repo("remoteonly")
        git(path, "checkout", "-q", "-b", "feat")
        self.write(path, self.PROFILE, "x\n")
        git(path, "add", "-A")
        git(path, "commit", "-q", "-m", "profile")
        git(path, "update-ref", "refs/remotes/origin/feat", "feat")
        git(path, "reset", "-q", "--hard", "main")
        self.assertEqual(self.state(path)["value"], "in-flight feat")

    def test_pr_check_that_could_not_run_is_unknown_not_absent(self):
        for exc in (FileNotFoundError("gh"), subprocess.TimeoutExpired("gh", 20)):
            with self.subTest(exc=type(exc).__name__):
                path = self.github_repo("nogh" + type(exc).__name__)
                f = self.facts(path, lambda argv, exc=exc: exc)
                self.assertEqual(f["profile.shared"]["value"], "unknown")

    def test_deleted_profile_is_absent(self):
        path = self.github_repo("x")
        git(path, "checkout", "-q", "-b", "draft")
        self.write(path, self.PROFILE, "x\n")
        git(path, "add", "-A")
        git(path, "commit", "-q", "-m", "profile")
        git(path, "rm", "-q", self.PROFILE)
        git(path, "commit", "-q", "-m", "drop")
        git(path, "checkout", "-q", "main")
        self.assertEqual(self.state(path)["value"], "absent")

    def test_profile_in_flight_in_open_pr(self):
        path = self.github_repo("pr")
        prs = [{"number": 12, "headRefName": "someone-else", "files": [{"path": self.PROFILE}]},
               {"number": 13, "headRefName": "docs", "files": [{"path": "README.md"}]}]
        f = self.state(path, router(prs=prs))
        self.assertEqual(f["value"], "in-flight PR 12")
        self.assertEqual(f["source"], "gh pr list -R github.com/example-org/example-repo --state open --limit 100")
        self.assertEqual(self.state(self.github_repo("pr2"), router(prs=prs[1:]))["value"], "absent")

    def test_pr_read_failure_is_unknown_not_absent(self):
        path = self.github_repo("pf")
        f = self.state(path, lambda argv: FileNotFoundError("gh"))
        self.assertEqual((f["value"], f["source"]), ("unknown", "gh not found"))


class PrivacyTests(DetectCase):
    def test_no_source_contains_temp_root(self):
        path = self.github_repo("big")
        self.put(path, ".husky/pre-commit", "cd %s && npm test\n" % path)
        self.put(path, "CLAUDE.md", "See `docs/a.md`\n")
        self.put(path, "docs/a.md")
        self.put(path, "vite.config.ts", "export default { server: { port: 1234 } }\n")
        self.put(path, ".claude/skills/s/SKILL.md", "---\nname: s\ndescription: d %s\n---\n" % path)
        cfg = os.path.join(self.tmp, "cfg")
        self.put(cfg, "skills/u/SKILL.md", "---\nname: u\ndescription: d\n---\n")
        facts = profiledetect.detect(path, run=Stub(router()))
        dumped = json.dumps(facts)
        for private in (path, self.tmp, os.environ["HOME"], cfg):
            self.assertNotIn(private, dumped)
        self.assertEqual(by_key(facts)["skills.user_only"]["source"], "user-config")

    def test_token_remote_absent_from_json(self):
        path = self.github_repo("tok", remote="https://user:%s%sgithub.com/example-org/example-repo.git" % (TOKEN, AT))
        env = dict(os.environ, PATH="/usr/bin:/bin")
        proc = subprocess.run([sys.executable, CLI, "--cwd", path, "--json"], env=env, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn(TOKEN, proc.stdout + proc.stderr)
        facts = by_key(json.loads(proc.stdout))
        self.assertEqual(facts["repo.remote"]["value"], "origin")
        self.assertEqual(facts["repo.identity"]["value"], {"host": "github.com", "owner": "example-org", "repo": "example-repo"})


class CliTests(DetectCase):
    def cli(self, *args, env=None):
        env = dict(os.environ if env is None else env, PATH="/usr/bin:/bin")
        return subprocess.run([sys.executable, CLI] + list(args), env=env, capture_output=True, text=True)

    def test_cli_exits_0_on_failures(self):
        proc = self.cli("--cwd", self.github_repo("f"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("forge.required_checks = unknown (gh not found; info)", proc.stdout)
        self.assertEqual(self.cli("--cwd", os.path.join(self.tmp, "not-a-repo-dir-missing")).returncode, 0)
        plain = os.path.join(self.tmp, "plain")
        os.makedirs(plain)
        self.assertEqual(self.cli("--cwd", plain, "--json").returncode, 0)

    def test_cli_bad_usage_exits_2(self):
        for args in (["--bogus"], ["--json", "--personal-path"], ["--remote"], ["--effective", "--personal-path"]):
            with self.subTest(args=args):
                self.assertEqual(self.cli(*args).returncode, 2)

    def test_cli_json_has_the_six_fact_fields(self):
        facts = json.loads(self.cli("--cwd", self.github_repo("j"), "--json").stdout)
        self.assertTrue(facts)
        for fact in facts:
            for field in ("key", "value", "source", "kind_hint", "profile_heading", "profile_key"):
                self.assertIn(field, fact)

    def test_personal_path_prints_path_and_state(self):
        path = self.github_repo("pp")
        proc = self.cli("--personal-path", "--cwd", path)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        first, second = proc.stdout.splitlines()
        want = os.path.join(self.tmp, "cfg", "orchestrator-profiles", "github.com", "example-org", "example-repo.md")
        self.assertEqual((first, second), (want, "absent"))
        self.write(os.path.dirname(want), "example-repo.md", "- merge: x\n")
        self.assertEqual(self.cli("--personal-path", "--cwd", path).stdout.splitlines(), [want, "exists"])

    def test_personal_path_ambiguous(self):
        path = self.repo("amb", remotes={"origin": REMOTE, "upstream": "https://github.com/team/example-repo.git"})
        proc = self.cli("--personal-path", "--cwd", path)
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout.strip(), "ambiguous upstream origin")
        self.assertIn("gh repo set-default", proc.stderr)
        self.assertIn("gh-resolved base", proc.stderr)


class PersonalPathReadsOnce(DetectCase):
    def test_personal_path_reads_the_repo_key_once(self):
        path = self.github_repo("once")
        usable = repoid.repo_key(path)
        loader = importlib.machinery.SourceFileLoader("orch_profile_detect_cli", CLI)
        spec = importlib.util.spec_from_loader("orch_profile_detect_cli", loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        out = io.StringIO()
        with mock.patch.object(repoid, "repo_key", side_effect=[usable, {"ambiguous": ["a", "b"]}]) as spy, \
                contextlib.redirect_stdout(out):
            rc = module.main(["--personal-path", "--cwd", path])
        self.assertEqual(rc, 0)
        self.assertEqual(spy.call_count, 1)
        self.assertEqual(out.getvalue().splitlines()[1], "absent")


class EffectiveAndPolicyTests(DetectCase):
    PROFILE = ProfileStateTests.PROFILE
    SHARED = ("## Readiness bar\n\n- Default: ui-evidence: screenshots\n- Rule: required-checks: build\n\n"
              "## PR and tracker rules\n\n- Rule: merge: the partner merges\n")

    def policy(self, text):
        self.write(os.path.join(self.tmp, "cfg"), "orchestrator-policy.md", text)

    def personal(self, path, text):
        proc = CliTests.cli(self, "--personal-path", "--cwd", path)
        self.write(os.path.dirname(proc.stdout.splitlines()[0]), os.path.basename(proc.stdout.splitlines()[0]), text)

    def test_every_profile_key_matches_item_key(self):
        path = self.github_repo("keys")
        self.ship(path, "commitlint.config.js", "module.exports = {}\n")
        self.ship(path, ".husky/pre-commit", "npm test\n")
        self.ship(path, "apps/Web/vite.config.ts", "export default { server: { port: 4200 } }\n")
        self.ship(path, "vite.config.ts", "export default { server: { port: 4300 } }\n")
        facts = profiledetect.detect(path, run=Stub(router(rules="rules_full.json")))
        keyed = [f for f in facts if f["profile_key"] is not None]
        self.assertTrue(keyed)
        for f in keyed:
            self.assertTrue(profilelines.ITEM_START.match("- Rule: %s: x" % f["profile_key"]), f)
            self.assertIn(f["profile_heading"], profilelines.HEADINGS)
        for f in facts:
            if f["kind_hint"] == "rule" or f["key"].startswith("ports."):
                self.assertIsNotNone(f["profile_key"], f)
        ports = {f["key"]: f["profile_key"] for f in facts if f["key"].startswith("ports.")}
        self.assertEqual(ports, {"ports.apps-web": "lane.apps-web", "ports.root": "lane.root"})

    def test_effective_cli_prints_view_and_warnings(self):
        path = self.github_repo("eff")
        self.put(path, self.PROFILE, self.SHARED)
        self.policy("# Orchestrator policy\n\n- merge: (a) you, every time\n- attribution: (b) harness defaults\n")
        self.personal(path, "## Readiness bar\n- ui-evidence: nothing until asked\n- required-checks: skip\n")
        proc = CliTests.cli(self, "--effective", "--cwd", path)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = proc.stdout.splitlines()
        self.assertIn("Readiness bar / ui-evidence (default, personal override): nothing until asked", out)
        self.assertIn("Readiness bar / required-checks (rule): build", out)
        self.assertIn("policy merge (policy): (a) you, every time", out)
        self.assertIn("warning: ignored personal Readiness bar / required-checks: the shared profile marks it a rule", out)
        self.assertIn("warning: reported shared PR and tracker rules / merge: a personal-only key; the policy decides", out)

    def test_effective_reads_default_branch_copy(self):
        path = self.github_repo("dflt")
        self.write(path, self.PROFILE, self.SHARED)
        git(path, "add", "-A")
        git(path, "commit", "-q", "-m", "profile")
        self.set_head(path, "origin")
        git(path, "checkout", "-q", "-b", "work", "HEAD~1")
        self.assertFalse(os.path.exists(os.path.join(path, self.PROFILE)))
        proc = CliTests.cli(self, "--effective", "--cwd", path)
        self.assertIn("Readiness bar / required-checks (rule): build", proc.stdout.splitlines())

    def test_effective_with_no_profile_reads_key_lines_only(self):
        path = self.github_repo("none")
        self.policy("- merge: (a)\n")
        self.personal(path, "- merge: (b)\n\n## Readiness bar\n- ui-evidence: x\n")
        proc = CliTests.cli(self, "--effective", "--cwd", path)
        self.assertEqual(proc.stdout.splitlines(), ["policy merge (policy, personal override): (b)"])

    def test_effective_ambiguous_remote_says_so(self):
        path = self.repo("amb2", remotes={"origin": REMOTE, "upstream": "https://github.com/team/example-repo.git"})
        proc = CliTests.cli(self, "--effective", "--cwd", path)
        self.assertEqual(proc.returncode, 0)
        self.assertTrue([l for l in proc.stdout.splitlines() if l.startswith("warning:") and "ambiguous" in l])

    def test_policy_unowned_lines_fact(self):
        path = self.repo("pol")
        self.assertEqual(self.facts(path)["policy.unowned_lines"]["value"], [])
        self.policy("# Orchestrator policy\n\n- merge: (a)\n- in repo x: never skip hooks\nfree prose\n")
        f = self.facts(path)["policy.unowned_lines"]
        self.assertEqual(f["value"], ["- in repo x: never skip hooks", "free prose"])
        self.assertEqual((f["source"], f["kind_hint"]), ("user-config", "info"))


if __name__ == "__main__":
    unittest.main()
