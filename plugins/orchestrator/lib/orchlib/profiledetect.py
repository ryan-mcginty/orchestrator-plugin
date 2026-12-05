"""The facts `orch-profile-detect` reports about a repo: what the repo, its forge and this machine say, each with where
it came from.

A fact is `{key, value, source, kind_hint, profile_heading, profile_key}`.

- `source` is a path relative to the repo's top level (no line number), a command with every argument that decides its
  answer (for `gh`, the `--hostname`), or the literal `user-config` for anything read outside the repo. Several
  sources are joined with ` + `. Nothing here returns a home-directory path, the config folder's path, the repo's
  absolute path, or a credential from a remote URL: every fact passes through `_scrub` last.
- A value is reported only when a source positively states it. A failed call, a timeout, output that is not the
  expected JSON, an absent key or a rate-limit body gives `"unknown"`, with the reason in `source`, from a fixed list
  (`REASONS`), never a tool's stderr (which can carry absolute paths and remote URLs). The command still exits 0.
- A file-based fact (a commit-lint config, `nx.json`, a backend config, `CLAUDE.md`) is reported only when the file is
  there: an absent file is the absence of the fact, not a value.
- `ui.present` is `yes` (with the first evidence), `no` (no JS UI framework or component file is tracked: "no evidence
  found", not a stated fact) or `unknown`. It carries no profile heading or key and is never drafted as a line.
- `kind_hint`: `rule` for a known forge fact, the commit-lint config and the hook chain; `default`/`personal` are the
  skill's to assign; everything else, and every `unknown`, is `info`. `profile_heading` and `profile_key` say where the
  fact's line goes, so two runs draft the same key for the same fact.
"""
from __future__ import annotations

import json
import os
import re
import hashlib
import subprocess
from urllib.parse import quote

from . import config, ghrun, pluginskills, profilelines, repoid

PROFILE_PATH = ".claude/skills/orchestrator-profile/SKILL.md"
PR_LIMIT, FILES_LIMIT = 100, 100  # the page sizes of `gh pr list --limit` and of a pull request's file list
GH_TIMEOUT = 20
NON_GITHUB_HOSTS = ("gitlab.com", "bitbucket.org", "dev.azure.com", "ssh.dev.azure.com")

# The fixed list of reasons a fact is `unknown`. `no remote` and `remote ambiguous` are the two the design's list leaves
# out: with no remote chosen there is no host to call, and neither "not a GitHub host" nor a git exit says that.
# `truncated` is a read that hit its own limit (a file cap, a page size): what was not read is not "absent".
REASONS = ("gh not found", "gh exit <n>", "timed out", "not JSON", "rate limited", "not visible with this token",
           "classic protection, not visible with this token", "git exit <n>", "not a GitHub host", "no remote",
           "remote ambiguous", "truncated")
HIDDEN = "not visible with this token"
CLASSIC = "classic protection, not visible with this token"

# Where each fact's line goes in a profile: (heading, key). A port fact's key is computed (`lane.<slug>`).
PLACEMENT = {
    "forge.required_checks": ("Readiness bar", "required-checks"),
    "forge.thread_resolution": ("Readiness bar", "thread-resolution"),
    "forge.required_approvals": ("Readiness bar", "required-approvals"),
    "forge.strict_up_to_date": ("Readiness bar", "strict-up-to-date"),
    "forge.merge_methods": ("PR and tracker rules", "merge-methods"),
    "forge.delete_branch_on_merge": ("PR and tracker rules", "delete-branch-on-merge"),
    "forge.merge_queue": ("PR and tracker rules", "merge-queue"),
    "commits.lint_config": ("PR and tracker rules", "commit-lint"),
    "commits.hook_chain": ("PR and tracker rules", "commit-hooks"),
}
FORGE_KEYS = ("forge.required_checks", "forge.thread_resolution", "forge.required_approvals",
              "forge.strict_up_to_date", "forge.merge_methods", "forge.delete_branch_on_merge", "forge.merge_queue")
LANE_HEADING = "Shared-resource lanes"


def fact(key, value, source, kind="info", slot=None):
    heading, pkey = slot if slot else PLACEMENT.get(key, (None, None))
    if value == "unknown":
        kind = "info"
    return {"key": key, "value": value, "source": source, "kind_hint": kind, "profile_heading": heading,
            "profile_key": pkey}


def unknown(key, reason, slot=None):
    return fact(key, "unknown", reason, "info", slot)


def lane_slug(folder):
    """`apps/web` gives `apps-web`; the top level gives `root`. Always a valid item-key tail."""
    return re.sub(r"[^a-z0-9.-]", "-", folder.lower()) if folder else "root"


def lane_slugs(folders):
    """{folder: slug}. Two folders that map to one slug (`apps/web` and `apps-web`, or a case difference) each get a
    short stable hash of the folder as a suffix, so the keyed items never collide."""
    slugs = {f: lane_slug(f) for f in folders}
    counts = {}
    for slug in slugs.values():
        counts[slug] = counts.get(slug, 0) + 1
    return {f: (s if counts[s] == 1 else "%s-%s" % (s, hashlib.sha1(f.encode("utf-8")).hexdigest()[:6]))
            for f, s in slugs.items()}


MAX_READ = 512 * 1024  # characters read from any one file


def _read(path, limit=MAX_READ):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read(limit)
    except OSError:
        return None


def _json_file(path):
    text = _read(path)
    if text is None:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


class Ctx:
    def __init__(self, cwd, run, env, remote):
        self.run, self.env = run, env
        self.cwd = os.path.abspath(cwd)
        top = repoid.git_out(self.cwd, ["rev-parse", "--show-toplevel"], run) if os.path.isdir(self.cwd) else None
        self.top = os.path.realpath(top) if top else os.path.realpath(self.cwd)
        self.remote_arg = remote
        self.choice = None  # {"remote": name|None} or {"ambiguous": [...]}
        self.key = None  # repoid.repo_key result for the chosen remote
        self.default_branch = None
        self._gh_repo = None
        self._forge = None

    def git(self, args):
        return repoid.run_git(self.cwd, args, self.run)

    def out(self, args):
        return repoid.git_out(self.cwd, args, self.run)

    def path(self, rel):
        return os.path.join(self.top, rel)

    @property
    def remote(self):
        return (self.choice or {}).get("remote")

    def gh_run(self, argv):
        """(CompletedProcess or None, reason or None): every `gh` call of the detector, through `ghrun.run_gh`: no
        prompt, no colour, no stdin and a timeout."""
        return ghrun.run_gh(self.run, self.env, argv, GH_TIMEOUT)

    def gh(self, argv):
        """(parsed JSON or None, reason or None) for a `gh` call: every failure maps to a reason from REASONS."""
        proc, why = self.gh_run(argv)
        if proc is None:
            return None, why
        text = (proc.stdout or "") + "\n" + (proc.stderr or "")
        if proc.returncode != 0:
            return None, "rate limited" if "rate limit" in text.lower() else "gh exit %d" % proc.returncode
        try:
            data = json.loads(proc.stdout)
        except ValueError:
            return None, "not JSON"
        if isinstance(data, dict) and "rate limit" in str(data.get("message", "")).lower():
            return None, "rate limited"
        return data, None

    def forge(self):
        """("ok", host) when `gh` can be asked about the chosen remote, else ("no", reason)."""
        if self._forge is not None:
            return self._forge
        if "ambiguous" in (self.choice or {}):
            self._forge = ("no", "remote ambiguous")
        elif self.remote is None:
            self._forge = ("no", "no remote")
        elif not self.key or self.key.get("host") is None or "/" in self.key["owner"]:
            self._forge = ("no", "not a GitHub host")
        elif self.key["host"] in NON_GITHUB_HOSTS:
            self._forge = ("no", "not a GitHub host")
        elif self.key["host"] == "github.com":
            self._forge = ("ok", "github.com")
        else:
            # The active account only: `auth status` exits non-zero when any stored account for the host is invalid.
            proc, why = self.gh_run(["auth", "status", "--active", "--hostname", self.key["host"]])
            if proc is None:
                self._forge = ("no", why)
            else:
                self._forge = ("ok", self.key["host"]) if proc.returncode == 0 else ("no", "not a GitHub host")
        return self._forge

    def api(self, tail, flags=()):
        """(data, reason, command) for `gh api --hostname <h> [flags] repos/<o>/<r><tail>`."""
        state, host = self.forge()
        if state == "no":
            return None, host, None
        path = "repos/%s/%s%s" % (self.key["owner"], self.key["repo"], tail)
        data, reason = self.gh(["api", "--hostname", host] + list(flags) + [path])
        return data, reason, "gh api --hostname %s %s" % (host, path)

    def gh_repo(self):
        if self._gh_repo is None:
            data, reason, cmd = self.api("")
            if reason is None and not isinstance(data, dict):
                data, reason = None, "not JSON"
            self._gh_repo = (data, reason, cmd)
        return self._gh_repo


# ---------------------------------------------------------------------------------------------------------- identity

def identity_facts(ctx):
    facts = []
    choice = repoid.choose_remote(ctx.cwd, ctx.run) if ctx.remote_arg is None else {"remote": ctx.remote_arg}
    ctx.choice = choice
    if "ambiguous" in choice:
        facts.append(fact("repo.identity", {"ambiguous": choice["ambiguous"]}, "git remote"))
        facts.append(unknown("repo.remote", "remote ambiguous"))
        return facts
    if choice["remote"] is None:
        facts.append(fact("repo.identity", "none", "git remote"))
        facts.append(fact("repo.remote", "none", "git remote"))
        return facts
    ctx.key = repoid.repo_key(ctx.cwd, choice["remote"], ctx.run)
    if ctx.key.get("host"):
        value = {"host": ctx.key["host"], "owner": ctx.key["owner"], "repo": ctx.key["repo"]}
    else:
        value = "local"
    facts.append(fact("repo.identity", value, "git remote get-url %s" % choice["remote"]))
    facts.append(fact("repo.remote", choice["remote"], "git remote"))
    return facts


def resolve_default_branch(ctx):
    """(branch or None, source, reason): the forge's `default_branch` when it is reachable, else the clone's
    `refs/remotes/<remote>/HEAD`. When the two disagree (a renamed default branch), the forge's wins and the source says
    so. One function for the detector and `effective_view`."""
    local = repoid.head_branch(ctx.cwd, ctx.remote, ctx.run) if ctx.remote is not None else None
    symref = "git symbolic-ref refs/remotes/%s/HEAD" % ctx.remote if ctx.remote is not None else None
    data, reason, cmd = ctx.gh_repo()
    if reason is None:
        branch = data.get("default_branch")
        if isinstance(branch, str) and branch:
            if local and local != branch:
                return branch, "%s (differs from %s)" % (cmd, symref), None
            return branch, cmd, None
        reason = "not JSON"
    if local:
        return local, symref, None
    return None, None, reason


def default_branch_fact(ctx):
    branch, source, reason = resolve_default_branch(ctx)
    if branch is None:
        return unknown("repo.default_branch", reason)
    ctx.default_branch = branch
    return fact("repo.default_branch", branch, source)


# ------------------------------------------------------------------------------------------------------------ forge

def _rule_params(rules, kind):
    return [r.get("parameters") if isinstance(r.get("parameters"), dict) else {} for r in rules
            if isinstance(r, dict) and r.get("type") == kind]


def _flatten_pages(data):
    if not isinstance(data, list):
        return None
    rules = []
    for page in data:
        if isinstance(page, list):
            rules.extend(page)
        elif isinstance(page, dict):
            rules.append(page)
        else:
            return None
    return rules


def _method_order(methods):
    return [m for m in ("merge", "squash", "rebase") if m in methods]


def forge_facts(ctx):
    state, why = ctx.forge()
    if state == "no":
        return [unknown(k, why) for k in FORGE_KEYS]
    repo, repo_reason, repo_cmd = ctx.gh_repo()
    branch_data = rules = None
    branch_reason = rules_reason = None
    branch_cmd = rules_cmd = None
    if ctx.default_branch is None:
        branch_reason = repo_reason or "not JSON"
    else:
        branch_data, branch_reason, branch_cmd = ctx.api("/branches/%s" % quote(ctx.default_branch, safe=""))
        if branch_reason is None and not isinstance(branch_data, dict):
            branch_data, branch_reason = None, "not JSON"
        if branch_reason is None:
            raw, rules_reason, rules_cmd = ctx.api("/rules/branches/%s" % quote(ctx.default_branch, safe=""),
                                                   ["--paginate", "--slurp"])
            if rules_reason is None:
                rules = _flatten_pages(raw)
                if rules is None:
                    rules_reason = "not JSON"
    facts = {}
    # Merge settings: the repo read, narrowed by any ruleset's allowed methods.
    if repo_reason is not None:
        facts["forge.merge_methods"] = unknown("forge.merge_methods", repo_reason)
        facts["forge.delete_branch_on_merge"] = unknown("forge.delete_branch_on_merge", repo_reason)
    else:
        flags = [(m, repo.get(k)) for m, k in (("merge", "allow_merge_commit"), ("squash", "allow_squash_merge"),
                                                ("rebase", "allow_rebase_merge"))]
        if any(not isinstance(v, bool) for _m, v in flags):
            facts["forge.merge_methods"] = unknown("forge.merge_methods", HIDDEN)
        else:
            allowed = [m for m, v in flags if v]
            source = repo_cmd
            narrowed = None
            if branch_reason is None and rules_reason is None:
                for params in _rule_params(rules, "pull_request"):
                    methods = params.get("allowed_merge_methods")
                    if isinstance(methods, list):
                        narrowed = set(methods) if narrowed is None else narrowed & set(methods)
                if narrowed is not None:
                    allowed = [m for m in allowed if m in narrowed]
                    source = "%s + %s" % (repo_cmd, rules_cmd)
                facts["forge.merge_methods"] = fact("forge.merge_methods", _method_order(allowed), source, "rule")
            else:
                facts["forge.merge_methods"] = unknown("forge.merge_methods", rules_reason or branch_reason)
        dbm = repo.get("delete_branch_on_merge")
        facts["forge.delete_branch_on_merge"] = (fact("forge.delete_branch_on_merge", dbm, repo_cmd, "rule")
                                                 if isinstance(dbm, bool) else
                                                 unknown("forge.delete_branch_on_merge", HIDDEN))
    branch_keys = ("forge.required_checks", "forge.thread_resolution", "forge.required_approvals",
                   "forge.strict_up_to_date", "forge.merge_queue")
    reason = branch_reason or rules_reason
    if reason is not None:
        for key in branch_keys:
            facts[key] = unknown(key, reason)
    else:
        facts.update(_branch_facts(branch_data, rules, rules_cmd, branch_cmd))
    return [facts[k] for k in FORGE_KEYS]


def _branch_facts(branch, rules, rules_cmd, branch_cmd):
    protected = branch.get("protected") if isinstance(branch.get("protected"), bool) else None
    protection = branch.get("protection") if isinstance(branch.get("protection"), dict) else {}
    classic_on = protection.get("enabled") is True
    # Classic protection is stated absent when the branch is unprotected, or protected only by rulesets (the branch
    # read then carries `protection.enabled: false`): either way it hides nothing, so a fact the rulesets don't state
    # is an answer ("not required"), not an absence.
    classic_off = protected is False or protection.get("enabled") is False
    both = "%s + %s" % (rules_cmd, branch_cmd)
    out = {}

    def stated_or_absent(key, rule_value, absent_value, rule_kind="rule"):
        """A ruleset's positive setting states it. A ruleset that leaves it off, or no ruleset, is an absence: stated
        only when classic protection is off, else classic protection may hide the real value."""
        if rule_value is not None and rule_value != absent_value:
            return fact(key, rule_value, rules_cmd, rule_kind)
        if classic_off:
            return fact(key, absent_value, both, "rule" if absent_value is not False else "info")
        return unknown(key, CLASSIC)

    pulls = _rule_params(rules, "pull_request")
    out["forge.thread_resolution"] = stated_or_absent(
        "forge.thread_resolution", any(p.get("required_review_thread_resolution") is True for p in pulls) if pulls else None,
        False)
    counts = [p.get("required_approving_review_count") for p in pulls if isinstance(p.get("required_approving_review_count"), int)]
    top_count = max(counts) if counts else None
    if classic_on and top_count:
        # Classic protection combines with the ruleset and may require more: the ruleset's count is only a floor.
        out["forge.required_approvals"] = unknown("forge.required_approvals", CLASSIC)
    else:
        out["forge.required_approvals"] = stated_or_absent("forge.required_approvals", top_count, 0)
    checks = _rule_params(rules, "required_status_checks")
    strict = any(p.get("strict_required_status_checks_policy") is True for p in checks) if checks else None
    strict_fact = stated_or_absent("forge.strict_up_to_date", strict, False)
    out["forge.strict_up_to_date"] = fact(strict_fact["key"], strict_fact["value"], strict_fact["source"],
                                          "rule" if strict_fact["value"] is True else "info")
    # Required checks: the rulesets' contexts and classic protection's, `none` only when both sources say so.
    from_rules = sorted({c.get("context") for p in checks for c in (p.get("required_status_checks") or [])
                         if isinstance(c, dict) and isinstance(c.get("context"), str)})
    classic = protection.get("required_status_checks") if isinstance(protection.get("required_status_checks"), dict) else None
    from_classic = []
    if classic_on and classic is not None:
        from_classic = sorted({c for c in classic.get("contexts") or [] if isinstance(c, str)} |
                              {c.get("context") for c in classic.get("checks") or []
                               if isinstance(c, dict) and isinstance(c.get("context"), str)})
    if from_rules or from_classic:
        source = rules_cmd if from_rules and not from_classic else branch_cmd if from_classic and not from_rules else both
        out["forge.required_checks"] = fact("forge.required_checks", sorted(set(from_rules) | set(from_classic)),
                                            source, "rule")
    elif classic_off or (classic_on and classic is not None):
        out["forge.required_checks"] = fact("forge.required_checks", "none", both, "rule")
    else:
        out["forge.required_checks"] = unknown("forge.required_checks", CLASSIC)
    queue = any(isinstance(r, dict) and r.get("type") == "merge_queue" for r in rules)
    if queue:
        out["forge.merge_queue"] = fact("forge.merge_queue", True, rules_cmd, "rule")
    elif classic_on or protected is None:
        out["forge.merge_queue"] = unknown("forge.merge_queue", CLASSIC)
    else:
        out["forge.merge_queue"] = fact("forge.merge_queue", False, rules_cmd, "rule")
    return out


# --------------------------------------------------------------------------------------------------------- commits

LINT_FILES = ("commitlint.config.js", "commitlint.config.cjs", "commitlint.config.mjs", "commitlint.config.ts",
              ".commitlintrc", ".commitlintrc.json", ".commitlintrc.yaml", ".commitlintrc.yml", ".commitlintrc.js",
              ".commitlintrc.cjs", ".commitlintrc.mjs", ".commitlintrc.ts")
LINT_STAGED_FILES = (".lintstagedrc", ".lintstagedrc.json", ".lintstagedrc.yaml", ".lintstagedrc.yml",
                     ".lintstagedrc.js", ".lintstagedrc.cjs", ".lintstagedrc.mjs", "lint-staged.config.js",
                     "lint-staged.config.cjs", "lint-staged.config.mjs")


# A hook line that assigns an environment variable or names a credential is dropped: the chain is drafted into a
# shared profile, and a hook script can carry a token inline.
SECRETISH = re.compile(r"^(?:export\s+)?[A-Za-z_][A-Za-z0-9_]*=|token|secret|passw|api[_-]?key|authorization|bearer|"
                       r"credential|--key\b|--password|(?:^|\s)-p\s+\S|(?:^|\s)-u\s+\S*:\S", re.IGNORECASE)
_LONG_ARG = re.compile(r"[A-Za-z0-9+/=_-]{20,}")


def _secretish(line):
    """A hook line that holds a credential: an assignment, a credential word or flag, or an argument of 20 or more
    characters that are all key-like (`[A-Za-z0-9+/=_-]`)."""
    return bool(SECRETISH.search(line)) or any(_LONG_ARG.fullmatch(arg) for arg in line.split())


def _tracked(ctx, path):
    """The set of repo-relative paths git tracks under `path` (empty when git cannot say)."""
    proc = ctx.git(["ls-files", "--full-name", "--", path])
    return set(proc.stdout.splitlines()) if proc.returncode == 0 else set()


def _hook_files(folder, ctx, tracked_only=True):
    """The hook scripts in `folder`: only the tracked ones by default (a shared profile may describe only what the repo
    ships). With `tracked_only=False` every non-sample script, which is the machine-local view: names only are used."""
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return []
    tracked = _tracked(ctx, folder) if tracked_only else None
    out = []
    for name in names:
        if name.startswith((".", "_")) or name.endswith(".sample") or not os.path.isfile(os.path.join(folder, name)):
            continue
        if tracked is not None and os.path.relpath(os.path.join(folder, name), ctx.top).replace(os.sep, "/") not in tracked:
            continue
        if not _inside(ctx.top, os.path.join(folder, name))[0]:  # a tracked symlink out of the repo is not the repo's
            continue
        commands = []
        for raw in (_read(os.path.join(folder, name)) or "").splitlines():
            line = raw.strip()
            if line and not line.startswith("#") and "husky.sh" not in line and not _secretish(line):
                commands.append(line[:200])
        out.append({"name": name, "commands": commands[:20]})
    return out


def _inside(top, path):
    real = os.path.realpath(path)
    return real == top or real.startswith(top + os.sep), os.path.relpath(real, top)


def _shipped(ctx, rel):
    """True when `rel` is a file the repo tracks. A fact that drafts as a shared rule, or reads as a shared file being
    present, is about what the team has: an untracked or ignored local file is this machine's."""
    path = ctx.path(rel)
    return os.path.isfile(path) and rel in _tracked(ctx, path)


def commit_facts(ctx):
    facts = []
    package = (_json_file(ctx.path("package.json")) or {}) if _shipped(ctx, "package.json") else {}
    lint = next((n for n in LINT_FILES if _shipped(ctx, n)), None)
    if lint is None and "commitlint" in package:
        lint = "package.json"
    if lint:
        facts.append(fact("commits.lint_config", lint, lint, "rule"))
    folder, hooks, local = None, [], []
    if os.path.isdir(ctx.path(".husky")):
        hooks = _hook_files(ctx.path(".husky"), ctx)
        folder = ".husky" if hooks else None
    if not hooks:
        configured = ctx.out(["config", "--get", "core.hooksPath"])
        if configured:
            target = configured if os.path.isabs(configured) else os.path.join(ctx.top, configured)
            inside, rel = _inside(ctx.top, target)
            if inside:
                hooks = _hook_files(target, ctx)
                folder = rel if hooks else None
                if not hooks:
                    local = [h["name"] for h in _hook_files(target, ctx, tracked_only=False)]
    if not hooks and not local:
        git_path = ctx.out(["rev-parse", "--git-path", "hooks"])
        if git_path:
            real = os.path.realpath(os.path.join(ctx.cwd, git_path))
            if os.path.basename(os.path.dirname(real)) == ".git":
                local = [h["name"] for h in _hook_files(real, ctx, tracked_only=False)]
    if local:
        # Untracked hooks are this machine's, not the team's: reported by name only, as information, never a rule.
        facts.append(fact("commits.local_hooks", local, "git hooks folder (untracked: this machine only)"))
    staged_file = next((n for n in LINT_STAGED_FILES if _shipped(ctx, n)), None)
    if staged_file is None and "lint-staged" in package:
        staged_file = "package.json"
    if hooks or staged_file:
        facts.append(fact("commits.hook_chain", {"folder": folder, "hooks": hooks, "lint_staged": bool(staged_file)},
                          folder or staged_file, "rule"))
    return facts


# ----------------------------------------------------------------------------------------------- build and backend

LOCKFILES = (("package-lock.json", "npm"), ("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"), ("bun.lockb", "bun"),
             ("bun.lock", "bun"))
BACKEND_FILES = (".paradev/config.toml", ".paradev/config.json", ".superset/config.json", ".superset/config.toml")


def build_facts(ctx):
    facts = []
    if _shipped(ctx, "nx.json"):
        facts.append(fact("build.nx", True, "nx.json"))
    found = [(f, pm) for f, pm in LOCKFILES if _shipped(ctx, f)]
    if len(found) == 1 or (found and len({pm for _f, pm in found}) == 1):
        facts.append(fact("build.package_manager", found[0][1], found[0][0]))
    elif found:
        facts.append(fact("build.package_manager", "unknown", ", ".join(f for f, _pm in found)))
    return facts


def backend_facts(ctx):
    for rel in BACKEND_FILES:
        if _shipped(ctx, rel):
            return [fact("backend.paradev", True, rel)]
    return []


# ------------------------------------------------------------------------------------------------------------- ui

# `ui.present` says whether tracked files show a JavaScript UI. Both lists are short on purpose: a framework or file kind
# that is missing reads `no`, and setup then asks the person (a `no` is "no evidence found", not a stated fact). A UI
# inside a submodule is one gitlink line in the listing and is not seen. The filter is `PRUNE` segments only, wider than
# the port walk's depth and file caps: a vendored folder that is not in `PRUNE` can count, and a source folder that is
# named like one (`src/build/`) is skipped, so a `no` can be wrong and setup asks the person.
UI_DEPS = ("react", "react-dom", "vue", "svelte", "@angular/core", "solid-js", "preact", "lit", "next", "nuxt",
           "@sveltejs/kit", "astro")
UI_FILE = re.compile(r"\.(?:tsx|jsx|vue|svelte)$|\.stories\.(?:[cm]?[jt]sx?|mdx|vue|svelte)$")
UI_MAX_PACKAGES = 200


def ui_facts(ctx):
    """One `ui.present` fact: `yes` with the first evidence as its source, `no`, or `unknown` with the reason. It has no
    profile heading or key: it gates a walkthrough and is never drafted as a profile line."""
    proc = ctx.git(["ls-files", "-z", "--full-name", "--", ctx.top])
    if proc.returncode != 0:
        return [unknown("ui.present", _git_reason(proc))]
    paths = sorted(p for p in proc.stdout.split("\0") if p and not PRUNE.intersection(p.split("/")))
    for rel in paths:
        if UI_FILE.search(rel):
            return [fact("ui.present", "yes", rel)]
    packages = [p for p in paths if p == "package.json" or p.endswith("/package.json")]
    for rel in packages[:UI_MAX_PACKAGES]:
        if not _inside(ctx.top, ctx.path(rel))[0]:  # a tracked symlink out of the repo is not the repo's
            continue
        data = _json_file(ctx.path(rel)) or {}
        for field in ("dependencies", "devDependencies", "peerDependencies"):
            deps = data.get(field)
            for name in UI_DEPS:
                if isinstance(deps, dict) and name in deps:
                    return [fact("ui.present", "yes", "%s: %s" % (rel, name))]
    if len(packages) > UI_MAX_PACKAGES:
        return [unknown("ui.present", "truncated")]
    return [fact("ui.present", "no", "no UI dependency or component file tracked")]


# ----------------------------------------------------------------------------------------------------------- ports

PRUNE = {"node_modules", "dist", "build", "coverage", "out", "target", "vendor"}
EXT = r"(?:ts|js|mjs|cjs|mts|cts)"
VITE = re.compile(r"^vite\.config\.%s$" % EXT)
PLAYWRIGHT = re.compile(r"^playwright[\w.-]*\.config\.%s$" % EXT)
SERVER = re.compile(r"^(?:server|app|main|index)\.(?:js|mjs|cjs|ts|mts)$")
MAX_DEPTH, MAX_FILES = 6, 5000


def _strip_comments(text):
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"(?<![:\w])//[^\n]*", "", text)


def _block_after(text, pattern):
    """The text directly inside the first `{...}` block that `pattern` opens (the pattern ends at the opening brace),
    with each nested block collapsed to `{}`; None when the pattern is absent or the block never closes."""
    match = re.search(pattern, text)
    if not match:
        return None
    depth, out = 1, []
    for ch in text[match.end():]:
        if ch == "{":
            depth += 1
            if depth == 2:
                out.append("{}")
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return "".join(out)
        elif depth == 1:
            out.append(ch)
    return None


def _vite_candidate(text):
    block = _block_after(_strip_comments(text), r"\bserver\s*:\s*\{")
    if block is None:
        return None
    port = re.search(r"\bport\s*:\s*([^,}\n]+)", block)
    if not port:
        return None
    value = port.group(1).strip()
    https = re.search(r"\bhttps\s*:\s*(\{\}|[^,}\n]+)", block)
    secure = bool(https) and https.group(1).strip() not in ("false", "undefined", "null", "0", "''", '""')
    return {"port": int(value) if re.fullmatch(r"\d+", value) else "unknown", "https": secure}


def port_facts(ctx):
    by_dir = {}
    seen = 0
    truncated = False
    for root, dirs, files in os.walk(ctx.top):
        if truncated:
            break
        rel = os.path.relpath(root, ctx.top)
        depth = 0 if rel == "." else rel.count(os.sep) + 1
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in PRUNE)
        if depth >= MAX_DEPTH:
            dirs[:] = []
        for name in sorted(files):
            seen += 1
            if seen > MAX_FILES:
                truncated = True
                break
            candidates = []
            if VITE.match(name):
                text = _read(os.path.join(root, name))
                found = _vite_candidate(text) if text else None
                candidates = [found] if found else []
            elif PLAYWRIGHT.match(name):
                text = _strip_comments(_read(os.path.join(root, name)) or "")
                candidates = [{"port": int(m), "https": False} for m in re.findall(r"\bctPort\s*:\s*(\d+)\b", text)]
            elif SERVER.match(name):
                text = _strip_comments(_read(os.path.join(root, name)) or "")
                candidates = [{"port": int(m), "https": False} for m in re.findall(r"\.listen\(\s*(\d+)\b", text)]
            if candidates:
                folder = "" if rel == "." else rel.replace(os.sep, "/")
                for cand in candidates:
                    by_dir.setdefault(folder, []).append(dict(cand, file=(folder + "/" if folder else "") + name))
    facts = []
    slugs = lane_slugs(list(by_dir))
    for folder in sorted(by_dir):
        cands = by_dir[folder]
        package = _json_file(os.path.join(ctx.top, folder, "package.json")) or {}
        flagged = any(isinstance(v, str) and "--port" in v for v in (package.get("scripts") or {}).values())
        single = len(cands) == 1 and not flagged
        port = cands[0]["port"] if single else "unknown"
        https = all(c["https"] for c in cands) and not flagged
        facts.append(fact("ports." + slugs[folder], {"port": port, "protocol": "https" if https else "unknown"},
                          ", ".join(sorted({c["file"] for c in cands})), "info",
                          (LANE_HEADING, "lane." + slugs[folder])))
    if truncated:
        facts.append(unknown("ports.scan", "truncated"))
    return facts


# ---------------------------------------------------------------------------------------------- skills and standards

def _description(text):
    match = re.match(r"^---\r?\n(.*?)\r?\n---", text or "", re.S)
    if not match:
        return ""
    lines = match.group(1).splitlines()
    for i, line in enumerate(lines):
        if line.startswith("description:"):
            value = line.split(":", 1)[1].strip()
            if value in (">", "|", ">-", "|-", ">+", "|+"):
                parts = []
                for follow in lines[i + 1:]:
                    if follow[:1] in (" ", "\t"):
                        parts.append(follow.strip())
                    else:
                        break
                value = " ".join(parts)
            return value.strip("'\"")[:300]
    return ""


def _skill_names(folder):
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return []
    return [n for n in names if os.path.isfile(os.path.join(folder, n, "SKILL.md"))]


def skill_facts(ctx, profile_text):
    facts = []
    # Absolute pathspecs: the repo top, whatever folder detect was started in (`--full-name` keeps the output top-relative).
    tracked_out = ctx.git(["ls-files", "--full-name", "--", ctx.path(".claude/skills")])
    tracked = set(tracked_out.stdout.splitlines()) if tracked_out.returncode == 0 else None
    project = []
    for name in _skill_names(ctx.path(".claude/skills")):
        rel = ".claude/skills/%s/SKILL.md" % name
        ignore = ctx.git(["check-ignore", "-q", "--", ctx.path(rel)]).returncode
        project.append({"name": name, "description": _description(_read(ctx.path(rel)) if _inside(ctx.top, ctx.path(rel))[0] else ""),
                        "tracked": "unknown" if tracked is None else rel in tracked,
                        "ignored": True if ignore == 0 else False if ignore == 1 else "unknown"})
    facts.append(fact("skills.project", project, ".claude/skills"))
    user = _skill_names(os.path.join(config.config_dir(ctx.env), "skills"))
    plugin = pluginskills.installed_skills(ctx.env)
    only = [n for n in user if n not in {p["name"] for p in project} and n not in {s for _p, s in plugin}]
    facts.append(fact("skills.user_only", only, "user-config"))
    facts.append(fact("skills.plugin", [{"plugin": p, "skill": s} for p, s in plugin], "user-config"))
    if profile_text is not None and not pluginskills.installs_readable(ctx.env):
        facts.append(unknown("skills.named_missing", "not JSON"))  # no install record to read: nothing is known missing
    elif profile_text is not None:
        missing = [(p, s, m) for p, s, m in pluginskills.role_map_skills_text(profile_text)
                   if pluginskills.skill_status(ctx.env, p, s, m) != "ok"]
        facts.append(fact("skills.named_missing", ["%s:%s" % (p, s) for p, s, _m in missing], "user-config"))
    if profile_text is not None:
        bare = [t for t in pluginskills.role_map_bare_tokens_text(profile_text) if t in only]
        facts.append(fact("skills.named_user_only", bare, "user-config"))
    return facts


def standards_facts(ctx):
    text = _read(ctx.path("CLAUDE.md")) if _shipped(ctx, "CLAUDE.md") else None
    if text is None:
        return []
    found = set()
    for target in re.findall(r"\]\(([^)\s]+)\)", text) + re.findall(r"`([^`\s]+\.md)`", text):
        if re.match(r"^[a-z][a-z0-9+.-]*:", target) or target.startswith(("#", "/")):
            continue
        path = os.path.realpath(os.path.join(ctx.top, target.split("#", 1)[0]))
        if os.path.isfile(path) and path.startswith(ctx.top + os.sep):
            rel = os.path.relpath(path, ctx.top).replace(os.sep, "/")
            if rel in _tracked(ctx, path):  # a doc teammates do not have (an untracked plan) is not cited
                found.add(rel)
    return [fact("standards.claude_md", True, "CLAUDE.md"), fact("standards.linked_docs", sorted(found), "CLAUDE.md")]


# ------------------------------------------------------------------------------------------------------ profile state

def profile_state(ctx):
    """(fact, the shared profile's text or None)."""
    key = "profile.shared"
    if _shipped(ctx, PROFILE_PATH):
        return fact(key, "present", PROFILE_PATH), _read(ctx.path(PROFILE_PATH))
    remote, branch = ctx.remote, ctx.default_branch
    if remote and branch:
        ref = "refs/remotes/%s/%s" % (remote, branch)
        shown = ctx.git(["show", "%s:%s" % (ref, PROFILE_PATH)])
        if shown.returncode == 0:
            return fact(key, "on-default-branch", "git show %s/%s:%s" % (remote, branch, PROFILE_PATH)), shown.stdout
    inflight = _in_flight(ctx, remote, branch)
    if isinstance(inflight, tuple):  # (reason,): the ref pass could not run
        return unknown(key, inflight[0]), None
    if inflight:
        return fact(key, "in-flight %s" % inflight, "git for-each-ref refs/heads refs/remotes/%s" % remote
                    if remote else "git for-each-ref refs/heads"), None
    state, host = ctx.forge()
    if state == "ok":
        repo_arg = "%s/%s/%s" % (host, ctx.key["owner"], ctx.key["repo"])
        data, reason = ctx.gh(["pr", "list", "-R", repo_arg, "--state", "open", "--limit", str(PR_LIMIT), "--json",
                               "number,headRefName,files"])
        if reason is not None:
            return unknown(key, reason), None
        source = "gh pr list -R %s --state open --limit %d" % (repo_arg, PR_LIMIT)
        prs = [pr for pr in (data if isinstance(data, list) else []) if isinstance(pr, dict)]
        for pr in prs:
            if any(isinstance(f, dict) and f.get("path") == PROFILE_PATH for f in pr.get("files") or []):
                return fact(key, "in-flight PR %s" % pr.get("number"), source), None
        # A result at its limit, or a file list at its limit, may be hiding the PR: not "absent".
        if len(prs) >= PR_LIMIT or any(len(pr.get("files") or []) >= FILES_LIMIT for pr in prs):
            return unknown(key, "truncated"), None
    return fact(key, "absent", "git for-each-ref refs/heads"), None


def _git_reason(proc):
    return "timed out" if proc.returncode == 124 else "git exit %d" % proc.returncode


def _in_flight(ctx, remote, default_branch):
    """The name of a local branch (other than the current one) or remote-tracking branch of `remote` that holds the
    profile file and is not merged into the default branch; "" when none does; `(reason,)` when git could not say. One
    ref listing and one `git cat-file --batch-check` read, however many branches there are."""
    current = ctx.out(["rev-parse", "--abbrev-ref", "HEAD"])
    patterns = ["refs/heads"] + (["refs/remotes/%s" % remote] if remote else [])
    args = ["for-each-ref", "--format=%(refname)"]
    if remote and default_branch:
        base = "refs/remotes/%s/%s" % (remote, default_branch)
        if ctx.git(["rev-parse", "--verify", "-q", base]).returncode == 0:
            args.append("--no-merged=" + base)
    listing = ctx.git(args + patterns)
    if listing.returncode != 0:
        return (_git_reason(listing),)
    prefix = "refs/remotes/%s/" % remote if remote else None
    names = []
    for ref in listing.stdout.splitlines():
        name = ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ref[len(prefix):] if prefix else ref
        if ref.startswith("refs/heads/") and name == current:
            continue  # the working tree check covers the current branch's own copy; its remote-tracking ref may differ
        if name not in ("HEAD", default_branch):
            names.append((ref, name))
    if not names:
        return ""
    argv = ["git", "-C", ctx.cwd, "cat-file", "--batch-check"]
    try:
        proc = ctx.run(argv, input="".join("%s:%s\n" % (ref, PROFILE_PATH) for ref, _n in names), capture_output=True,
                       text=True, errors="replace", timeout=repoid.GIT_TIMEOUT)
    except subprocess.TimeoutExpired:
        return ("timed out",)
    except (OSError, subprocess.SubprocessError):
        return ("git exit 127",)
    if proc.returncode != 0:
        return ("git exit %d" % proc.returncode,)
    answers = (proc.stdout or "").splitlines()
    for (_ref, name), line in zip(names, answers):
        if not line.endswith(" missing") and " blob " in line:
            return name
    return ""


# ---------------------------------------------------------------------------------------------------------- policy

def policy_path(env):
    return os.path.join(config.config_dir(env), "orchestrator-policy.md")


def policy_facts(ctx):
    text = _read(policy_path(ctx.env))
    unowned = profilelines.classify_policy(text)[1] if text is not None else []
    return [fact("policy.unowned_lines", unowned, "user-config")]


def effective_view(cwd, run=subprocess.run, env=os.environ, remote=None):
    """(view lines, warnings): the shared profile (the working tree's, else the chosen remote's default branch copy)
    with the global policy and the per-repo personal file applied by the precedence rules."""
    ctx = Ctx(cwd, run, env, remote)
    identity_facts(ctx)
    shared = _read(ctx.path(PROFILE_PATH))
    if shared is None and ctx.remote:
        branch = resolve_default_branch(ctx)[0]
        if branch:
            shown = ctx.git(["show", "refs/remotes/%s/%s:%s" % (ctx.remote, branch, PROFILE_PATH)])
            shared = shown.stdout if shown.returncode == 0 else None
    policy = _read(policy_path(env))
    warnings, personal = [], None
    path = repoid.personal_profile_path(env, ctx.cwd, ctx.remote, run) if "ambiguous" not in (ctx.choice or {}) else None
    if path is None:
        warnings.append("warning: the remote is ambiguous; the personal file is not read (settle it with `gh repo set-default`, "
                        "or `git config remote.<name>.gh-resolved base`)")
    else:
        personal = _read(path)
    view, more = profilelines.effective(shared, policy, personal)
    return view, warnings + more


# ----------------------------------------------------------------------------------------------------------- scrub

_USERINFO = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)[^/\s@]*@")


def _roots(ctx):
    home = ctx.env.get("HOME") or os.path.expanduser("~")
    roots = [(ctx.top, "<repo>"), (ctx.cwd, "<repo>"), (os.path.realpath(ctx.cwd), "<repo>"),
             (config.config_dir(ctx.env), "<config>"), (home, "<home>"), (os.path.realpath(home), "<home>")]
    roots = [(r.rstrip(os.sep), label) for r, label in roots if r and r.rstrip(os.sep)]
    return sorted(set(roots), key=lambda item: -len(item[0]))


def _scrub(value, roots):
    if isinstance(value, str):
        for root, label in roots:
            value = re.sub(r"(?<![A-Za-z0-9_.-])%s(?![A-Za-z0-9_-])" % re.escape(root), label, value)
        return _USERINFO.sub(r"\1", value)
    if isinstance(value, list):
        return [_scrub(v, roots) for v in value]
    if isinstance(value, dict):
        return {k: _scrub(v, roots) for k, v in value.items()}
    return value


# ----------------------------------------------------------------------------------------------------------- detect

def detect(cwd, run=subprocess.run, env=os.environ, remote=None):
    """Every fact for the repo at `cwd`. `run` is the seam for `gh` and `git`; `remote` settles the remote choice."""
    ctx = Ctx(cwd, run, env, remote)
    facts = identity_facts(ctx)
    facts.append(default_branch_fact(ctx))
    facts.extend(forge_facts(ctx))
    facts.extend(commit_facts(ctx))
    facts.extend(build_facts(ctx))
    facts.extend(backend_facts(ctx))
    facts.extend(ui_facts(ctx))
    facts.extend(port_facts(ctx))
    state, text = profile_state(ctx)
    facts.extend(skill_facts(ctx, text))
    facts.extend(standards_facts(ctx))
    facts.extend(policy_facts(ctx))
    facts.append(state)
    roots = _roots(ctx)
    return [dict(f, value=_scrub(f["value"], roots), source=_scrub(f["source"], roots)) for f in facts]


def format_fact(f):
    value = f["value"] if isinstance(f["value"], str) else json.dumps(f["value"], sort_keys=True)
    return "%s = %s (%s; %s)" % (f["key"], value, f["source"], f["kind_hint"])
