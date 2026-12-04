# Profile drafting in setup (design, 2026-11-20)

Status: design, 2026-11-20; amended after review.

## Intent and the why

Today a repo profile (`.claude/skills/orchestrator-profile/SKILL.md`) is written by hand from the example. That is the
largest setup cost a new repo pays, and on a team repo it is the step that decides whether teammates adopt the plugin.
The install flow should be seamless: suggest automatic configurations, or ask the user intelligently, so that others
adopt the plugin because it is beneficial for productivity and a good working pattern.

Evidence from the first hand-drafted profile (a real repo, 33 items):
- 19 items were readable from the repo: ports and protocol, the commit-hook chain, the forge's ruleset and merge
  settings, the commit-lint config, which project skills exist, and whether `.claude/skills/` is tracked.
- 9 were carried over from older notes and nothing in the repo confirmed them, but they read as verified. Four of
  those were wrong (a stale repo slug, a wrong dev-server URL, two wrong claims about tracked files).
- 5 needed the person: which PR skill, whether screenshots are optional, how they merge, whether ports are lanes, and
  whether a commit hook may ever be skipped.
- A copied partial list of docs was read as complete. A profile that names skills living only in one person's config
  folder works only on that person's machine.

## Goals

1. `orchestrator-setup` gains a profile step. It detects what the repo can tell it, drafts the shared profile and the
   person's personal profile, asks only what the repo can't answer, and writes each file only after a yes to its diff.
2. **Two layers.** The shared profile is tracked in the repo and holds what is true for anyone working there. The
   personal profile is never tracked and holds one person's workflow for that repo.
3. **Three kinds of line** (the sort is below). A team rule can't be overridden. A team default can be
   overridden by a personal file. A personal-only line never appears in the shared file.
4. **Every drafted line carries a source note** saying where it came from, so a later drift check can re-read it.
5. **A teammate's run** against a repo that already has a shared profile drafts only that person's personal file,
   and checks the shared profile's named skills against their machine.
6. **The old policy format migrates** with a yes: lines in a format setup doesn't own are offered for moving (repo
   rules into the profile, personal ones into key lines).

## Non-goals

- **The drift check** (re-reading sources and reporting mismatches) is a follow-up PR. It includes the model-tier check
  and the annotate pass for a hand-written profile (both below, in the follow-up). This design only makes the drift
  check possible.
- Enabling presets. Setup names the preset plugins the repo would use and gives the install command. Installing a
  plugin stays the person's action.
- Detectors for every ecosystem. The first detectors cover a Node or Nx monorepo on GitHub. Elsewhere the skill reads
  the repo itself and marks what it found as read, not detected. A forge that isn't GitHub gives `unknown` forge facts.
- **What the workspace backend's setup runs.** The detector reports only that a backend config is present (so the
  preset applies); it doesn't parse what that config runs.
- **Skill folders other than the repo's top-level `.claude/skills/`, the user skills folder and installed plugins.**
  Nested `.claude/skills/` folders in a monorepo's packages and any other skill source are not listed; the skill reads
  them itself when a role-map entry points there, and marks the line `read`.
- Editing the shared profile's unkeyed content (prose, tables, the `## Required MCP servers` list). Setup adds and
  replaces keyed items only; the rest is edited by hand.

## Anti-goals (a failure even if it works)

- A shared profile that names a person, a machine, or a skill found only in one person's config folder.
- A line that reads as verified but was carried over from memory or older notes. Every line says its source, and
  `asked` and `carried` are sources too.
- An enumerated copy of a list the repo already holds (the docs CLAUDE.md links, the projects in the workspace). Point
  at the source.
- Any write without a yes to the exact diff, and any commit, push or PR from setup.
- A second copy of a rule the core or a preset already states.
- A source note, or any detector output, that carries a home-directory path, the config folder's path, the repo's
  absolute path, or a credential from a remote URL.
- A forge fact reported as a value when no source positively stated it (an absent key, a call that didn't run).
- A file written into the repo that no diff showed (a backup beside the profile).

## The three kinds of line (decided 2026-11-20)

| Kind | Examples | Where |
| --- | --- | --- |
| **Team rule**: the repo or forge enforces it, or it protects something shared | Required checks, resolved threads, merge method; commit and PR title format, closing keywords; which review skill runs and its fix-or-hold rule; plan contracts (standards docs, PII audit, test-plan shape); never skip commit hooks; ports and the build tool are lanes | Shared profile, marked as a rule |
| **Team default**: a workflow choice | How UI work is shown (screenshots, running dev servers, nothing until asked; suggested default running servers, because screenshots cost the most); when the UI look happens; how merging is handed over (a pasted command or the forge's UI); the 0-behind bar where the forge doesn't enforce it; when the bot reviewer is requested and what to do on a quota refusal (the quota is per person); which PR skill and stacked-PR tool | Shared profile, marked as a default; personal file may override |
| **Personal only** | Who may merge, standing authorisations, self re-seat, model tiers, billing, the records folder, how many lanes the machine runs, paths to skills on this machine | Global policy, or the per-repo personal file |

The table sorts lines once they are decided; it doesn't say which are detected. Whether a port is a lane can't be read
from the repo, so setup detects the port and asks whether it is a lane; the answer is written as a rule. The build
tool's lane comes from its preset (the Nx lane preset when `nx.json` is present): setup suggests the preset and the
profile points at it, never restating the preset's rule.

**Precedence:** shared profile, then the global personal policy, then the per-repo personal file; the last one wins.
A personal line that overrides a team rule is ignored, with a one-line warning naming the line.

How that is applied is mechanical, so the orchestrator and every seat read it the same way:
- **A personal item applies only over a team default with the same heading and key.** A personal item is
  `- <key>: <text>` under one of the seven headings. It applies when the shared profile has a `Default:` item under the
  same heading with the same key. Any other personal item under a heading (no matching item, or a matching `Rule:`) is
  ignored, with the one-line warning.
- **Personal-only keys are never set by a shared line, whatever its marking.** These are the policy keys setup asks
  for (`merge`, `reseat-roster`, `reseat-self`, `standing-authorisations`, `records-root`, `model-tiers`, `billing`). A
  shared line that states one is reported, not applied, and the policy decides. `attribution` is the one policy key a
  repo may override, and only with its own rule (its `CLAUDE.md` or a profile `Rule:`), which wins over the answer, as
  setup's policy table already says. A shared `Default: attribution` is reported and not applied, with the one-line
  warning, like a personal-only key: a default is not a rule, promoting it would silently harden a softer line, and
  refusing it would block a whole write over one line.
- **One command prints the result:** `orch-profile-detect --effective` prints the merged view and every warning. The
  skills cite it and don't re-derive the merge.

## Approaches (A chosen)

- **A. A detector command plus the skill (CHOSEN).** A stdlib command reads the machine-readable facts and prints each
  with its source. The skill turns facts into lines, does the judgement parts and asks the rest. Facts are
  deterministic and testable, source notes come from the command, and the drift check is mostly the same command plus a
  comparison. Cost: real code with tests, and detectors that start narrow.
- **B. The skill alone,** with a checklist of where to look. Less code and fits any repo, but it is what produced the
  carried-as-verified lines and the partial list. Every run reads differently, so a drift check has nothing stable to
  compare against.
- **C. A fixed questionnaire with no detection.** Dropped: it is the opposite of "suggest automatically, ask
  intelligently".

Because B's failure was decisions that read differently each run, the decisions that can be made mechanically are made
in the command, not the skill: the precedence merge (`--effective`), whether a shared profile is already in flight, the
teammate's missing-skill check, and which policy lines are in a format setup doesn't own.

## The design

### `orch-profile-detect` (new core command)

`orch-profile-detect [--cwd <repo>] [--remote <name>] [--json]`, stdlib Python 3.9, on the Bash PATH like the other
`bin/` commands. Read-only. Two more modes:
- `--personal-path` prints the personal file's exact path and whether it exists (`exists` or `absent`), or `ambiguous`
  with the candidate remotes when the remote can't be chosen (below). Every reader of the personal file uses this; no
  skill restates the path rule.
- `--effective` prints the effective profile (the shared profile with the policy and the personal file applied by the
  precedence rules above) and one `warning:` line per ignored or reported line.

Each fact is `{key, value, source, kind_hint, profile_heading, profile_key}`. `profile_heading` and `profile_key` say
where the fact's line goes, so two runs draft the same key for the same fact. A `source` is one of:
- a path relative to the repo's top level, with no line number (a line number changes when an unrelated line is added
  above it);
- a command, with every argument that decides its answer (for `gh`, the `--hostname`);
- the literal `user-config` for anything read outside the repo (the user skills folder, the policy file), never a path.

A value is reported only when a source positively states it. A failed call, a timeout, output that isn't the expected
JSON, an absent key, or a rate-limit body gives `unknown`, with the reason in `source`, and the command still exits 0.
The reason comes from a fixed list (`gh not found`, `gh exit <n>`, `timed out`, `not JSON`, `rate limited`, `not visible
with this token`, `classic protection, not visible with this token`, `git exit <n>`, `not a GitHub host`, `no remote`, `remote ambiguous`, `truncated`), never from a tool's stderr, which can carry absolute paths and remote URLs.

First detectors:
- **Repo identity:** host, owner and repo of the chosen remote (`repo.identity`), that remote's name (`repo.remote`,
  never its URL), and the default branch. The remote is chosen by, in order: the remote `gh` has marked as the base
  (`remote.<name>.gh-resolved`, value `base`, in git config), the remote the local default branch tracks, then
  `origin`, or the only remote when there is one. When both
  `upstream` and `origin` exist and neither signal settles it, `repo.identity` is `ambiguous` with both candidates,
  and the skill asks once (setup step 1). URLs are read with `git remote get-url`, so `insteadOf` rewrites apply, and
  any userinfo (`user:token@`) is stripped before anything is returned or printed.
  - **Finding the default branch.** For the remote choice: each candidate remote's `refs/remotes/<r>/HEAD` names a
    branch `b`; `r` is chosen when `branch.<b>.remote` is `r`. For the `repo.default_branch` fact (and the effective view, one function): the
    `default_branch` of the `gh api repos/<o>/<r>` call the forge read already makes; when it differs from the chosen
    remote's `HEAD` symref (a renamed default branch) the forge's wins and the source says they differ; with no forge
    answer, the symref; else `unknown`. A fresh `git init` plus a remote has no such symref, so a fixture sets it.
  - **Leaving `ambiguous`.** The refusal message gives two ways to record the answer: `gh repo set-default`, and
    `git config remote.<name>.gh-resolved base` (for a non-GitHub forge or a machine without `gh`). The detector's
    signal is the value `base`.
- **Forge (GitHub, through `gh api --hostname <host>`):** required checks, thread resolution, required approvals,
  strict up-to-date, allowed merge methods, delete-branch-on-merge, and whether a merge queue is on. The reads, in
  order: `gh api --hostname <h> repos/<o>/<r>` (the merge keys); `gh api --hostname <h> repos/<o>/<r>/branches/<b>` (it
  confirms the default branch exists, and its `protection` object is classic protection; a 404 makes every branch fact
  `unknown` and the rules are not read); `gh api --hostname <h> --paginate --slurp repos/<o>/<r>/rules/branches/<b>`
  (the rulesets, all pages). A host other than `github.com` is GitHub only when `gh auth status` names it. Required
  checks are `none` only when both sources say so. When classic protection is enabled (`protection.enabled: true`, or
  the branch is protected and the read doesn't say) and no ruleset states thread resolution, required approvals or
  strict up-to-date, each is `unknown` ("classic protection, not visible with this token"), never `false`: classic
  protection hides them from the branch read. When classic protection is stated off (the branch is unprotected, or
  protected only by rulesets and the read says `protection.enabled: false`), both sources have answered: a fact the
  rulesets don't state reads as not required (`false`, `0` approvals, required checks `none`). Merge methods are the repo's allowed methods narrowed by any
  ruleset's allowed methods; a merge-setting key the token can't see is `unknown` ("not visible with this token"),
  never `false`. A host that is a known non-GitHub forge gives `unknown: not a GitHub host` without calling `gh`; a
  GitHub host `gh` isn't signed in to gives `unknown`.
- **Commits:** commit-lint config; the hook chain (husky or `core.hooksPath`, tracked files only; lint-staged) and the
  commands it runs, minus any line that assigns a variable or holds a credential. Hooks that are not tracked
  (`.git/hooks`, untracked files under `core.hooksPath`) are this machine's: reported by name as information
  (`commits.local_hooks`), never a rule and never drafted.
- **Truncation:** a read that hits its own limit (the port scan's file cap, `gh pr list --limit`, a pull request's file
  list) reads `unknown: truncated`, never absent.
- **Build tool:** `nx.json` present (information that leads to suggesting the Nx lane preset, not a profile line), the
  package manager from the lockfile.
- **File-presence facts are about what the team ships:** a config file counts as present only when it is tracked. An
  untracked or ignored file is this machine's and is not a fact about the repo.
- **Ports:** dev-server ports from the common config files (Vite's `server` block, a server's literal listen call,
  Playwright component-test ports), named by the config file's repo-relative folder. Comments and other blocks (HMR,
  preview, a proxy target) are not ports. More than one candidate, a package script passing `--port`, or a non-literal
  value gives `unknown`. The protocol is `https` only for a present, non-false `https` value, else `unknown`. Ports are
  information: whether one is a lane is asked. A port fact carries its item key, `profile_key: lane.<slug>`, the slug
  being the folder lowercased with every character outside `a-z`, `0-9`, `.` and `-` turned into `-` (`apps/web` gives
  `lane.apps-web`; the top level gives `lane.root`), so the key is always a valid item key. Two folders that map to
  one slug each get a short stable hash of the folder as a suffix, and the `ports.<slug>` fact key uses the same
  disambiguated slug. A port scan that hits its file cap adds `ports.scan`, `unknown: truncated`.
- **Workspace backend:** a `.paradev/` or `.superset/` config is present (the Paradev preset applies).
- **Skills:** each project skill under `.claude/skills/` with its description, whether it is tracked (in git's index)
  and, separately, whether it is ignored; the user-level skill names (used for the portability check, shown only as a
  count in setup's summary); the skills of installed plugins, with their plugin; and two teammate checks over an
  existing shared profile's role map, listing only what the command can know. A hand-written role map cannot tell a
  skill name from any other backticked word, so a bare word that matches no known skill is never reported:
  - `skills.named_missing`: the `` `<plugin>:<skill>` `` tokens whose plugin or skill is not installed here (the rule
    `orch-prereqs --profile` uses, in shared code; see § Calls made, Plugin skills).
  - `skills.named_user_only`: bare tokens equal to a skill found only in `user-config` (the portability case: the
    teammate may not have it).
  - An absent or unreadable plugin install record gives `skills.named_missing` the reason `not JSON`.
- **Standards:** `CLAUDE.md` exists, and the docs it links (as a pointer list for the skill, never copied whole into
  the profile).
- **Profile state:** `profile.shared` is `present` (working tree), `on-default-branch` (the chosen remote's default
  branch has it, the tree is stale), `in-flight` (the file exists at the tip of another branch, or an open PR touches
  it; the value names the branch or PR), or `absent`. In flight is read from branch tips (each local branch other than
  the current one, and each remote-tracking branch of the chosen remote, holding the file), never from history, so a
  profile that was added and later deleted is `absent`. Open PRs are read with `gh pr list -R <host>/<owner>/<repo> --state open --limit 100`
  (that command has no `--hostname`). `policy.unowned_lines` lists the global policy's lines that are not a known policy key's line
  (headings and blank lines are skipped).

Unit tests use fixture repos, and forge tests use real `gh` responses, captured and sanitised. Each detector has a
positive case and an absent case, and every failure form above comes out as `unknown`.

### The setup entry: drafting a repo profile

Profile drafting is its own entry point in `orchestrator-setup`. It runs alone ("set up this repo's profile") or after
the machine steps, before the report. It is per repo: running it in a second repo doesn't repeat the machine steps.

1. **Detect, and settle the remote.** Run `orch-profile-detect --json`. If `repo.identity` is `ambiguous`, ask once
   which remote the team's PRs go to, and print the commands that record the answer for every later run and seat
   (§ `orch-profile-detect`, Leaving `ambiguous`); the person runs one. Every later read needs the settled remote, the
   teammate path included.
2. **Is there a shared profile?** Read `profile.shared`. `present` or `on-default-branch`: skip to step 5 (the teammate
   path). `in-flight`: say "a profile is in flight on <branch or PR>", draft no shared profile, and offer the personal
   file only. A hand-written profile with no keyed items takes the teammate path as it is. Otherwise show a short
   summary of what was found, grouped by profile heading.
3. **Draft the shared profile** as keyed items under the seven headings of the example. Each detected fact becomes an
   item at its `profile_heading` and `profile_key`, marked rule or default by its `kind_hint`. The judgement parts are
   the skill's: which project skill fills each role-map entry, from the skills' descriptions, and which docs the plan
   contracts point at. Each judgement line is marked `source: read <repo-relative file>`. Ask only for what is missing,
   one question at a time with the suggested default first; each question has a fixed key (a table in the skill). Each
   asked line is marked `source: asked <date>`. No personal-only key goes in the draft.
4. **Portability check.** For each skill the draft names that exists only in the person's config folder, offer two
   choices: copy the skill into the repo's `.claude/skills/` (setup prints the command and the file list; the person runs
   it), or move that line to the personal file.
5. **Draft the personal file** (both paths): the team defaults the person wants different, the personal-only lines
   that are per-repo (local skill paths), and the overrides. On the teammate path, report `skills.named_missing` and `skills.named_user_only` first.
   Lines already in the global policy aren't repeated. (The lane count is per machine: settings `env`, not this file.)
6. **Write each file** through `orch-settings-merge` (new ops, below): plan, show the exact diff, wait for a yes,
   apply with the fingerprint. For the shared profile, then tell the person the file is ready to commit through the
   repo's normal PR flow. Setup never commits.
7. **Old policy format.** If `policy.unowned_lines` is not empty, list those lines to the person in the conversation
   and offer the move: a personal choice goes into its key line (the policy or the personal file). A repo rule is never
   drafted from a global policy line into a shared file: the person says it in that repo's own words, or it stays where
   it is. A line that belongs to a different repo is listed and left alone, as are unmoved lines. A policy bullet's
   indented continuation lines belong to the bullet above them: they are owned, replaced and read with it.

### Keyed items and the source note

A drafted line is a **keyed item**: a bullet `- Rule: <key>: <text>` or `- Default: <key>: <text>`, plus its
continuation lines (indented lines up to the next bullet, blank line, heading or fence), so a wrapped bullet is one
item. The source note is the last thing in the item:
`<!-- source: <repo-relative file> | <command> | read <repo-relative file> | read user-config | asked <YYYY-MM-DD> |
carried -->`. It doesn't render, and the orchestrator ignores it. The kind is marked in the visible text (`Rule:` /
`Default:`), because the orchestrator must act on it. A hand-edited item without a note is valid; the drift check
reports it as unsourced.

- Lines inside a fenced block are never items and never headings.
- A merge replaces or adds whole items; no op removes one. An added item goes immediately after the last non-blank
  line of the section's last item (its continuation lines included), or, when the section has no item, after the
  section's last non-blank line; the blank line before the next heading stays where it is. A draft holds each item on one line, unwrapped, and the
  merge wraps every item it inserts. An item whose kind, key and text are unchanged is unchanged, and keeps its
  existing note, so a rerun on another day with the same answers prints `no change`. Text is compared with each run of
  whitespace collapsed, so an editor's re-wrap of an item does not read as a change. Line endings follow the existing
  file, a file with no final newline gets one before appended content, unkeyed content is kept byte for byte, and a
  merge is idempotent.
- The same key twice under one heading, the same heading twice, or a draft heading outside the seven is refused.
- A heading the file has that isn't one of the seven is kept as unkeyed content. A missing heading is appended at the
  end of the file, in the example's order.

### The personal file

- Path: `<config folder>/orchestrator-profiles/<host>/<owner>/<repo>.md`, where the config folder is
  `$CLAUDE_CONFIG_DIR` (default `~/.claude`). It is keyed by the chosen remote (above), so every worktree and every
  seat of a repo finds the same file. Readers get the path from `orch-profile-detect --personal-path`.
- Host, owner and repo are lowercased (forges treat them case-insensitively), `.git` is dropped, and the forms are
  normalised: https, scp-style ssh, `ssh://` with or without a port, GitLab subgroups (the owner is every part but the
  last), and Azure's ssh and https forms (which spell the path differently). An ssh alias host is resolved with
  `ssh -G` only when the literal host isn't a known forge host, with a short timeout and no stdin; the ssh-over-443
  hostnames (`ssh.github.com`, `altssh.gitlab.com`) map back to their forge. A local-path or `file://` remote, an
  unparseable URL, or a path part that is empty, `.` or `..` falls back to a key from the main checkout's path
  (`git rev-parse --git-common-dir`, resolved against the cwd), under `_local/`.
- Format: `- <key>: <text>` items under the shared profile's headings, holding only the defaults the person overrides,
  plus `- <key>: <value>` lines before the first heading for the per-repo personal-only keys. No `Rule:` or `Default:`
  marker: a personal item is an override, nothing else.
- With no shared profile visible (none, or in flight), only the lines before the first heading are read.

### `orch-settings-merge` ops

- `plan write-profile <draft file>`: writes or merges `.claude/skills/orchestrator-profile/SKILL.md` in the cwd's
  repo. The draft holds only keyed items under headings; anything else in it is refused.
  - **A new file** gets a skeleton the op builds: frontmatter with `name: orchestrator-profile` and a description
    derived from the repo's name (the main checkout's folder name, never a path), a title, the seven headings, and an empty `text` block under `## Required MCP
    servers`, so the file is a skill from its first write and `orch-prereqs --profile` reads it. The draft's items go
    under their headings.
  - **An existing file** keeps every byte the draft doesn't touch, and replaces or adds keyed items by heading and key.
  - It refuses when `git` is missing or `--cwd` is not a repo.
  - It refuses when the target is ignored, and on any `git check-ignore` exit other than "not ignored" (a symlink
    in the path makes git exit with an error), with git's message. It refuses when the target's resolved path is not
    inside the repo's resolved top level, and the plan prints the resolved path. The ignore refusal names where the
    matching rule lives (the repo's `.gitignore` and its line, or "your local exclude file" or "your global excludes
    file", without that file's path) and prints the narrowest `.gitignore` lines that un-ignore only the profile
    folder, with what else they expose.
  - It refuses a draft that contains the home directory, the config folder or the repo's absolute top level, each
    matched only at a path boundary (a home of `/` is skipped, so `apps/root/...` is not a hit), or a URL with
    userinfo: a scheme `://`, then characters that are not a slash, whitespace or `@`, then `@`. A
    `` `<plugin>@<marketplace>` `` name is not a URL.
  - It refuses an item whose key is a personal-only key.
  - The backup goes under `$CLAUDE_CONFIG_DIR/orchestrator-backups/`, never in the repo, and its path is printed.
    Atomic write and fingerprint as the existing ops. The backup can sit on another filesystem than the repo, so a
    failed apply restores the original by writing the backup's bytes back, not by renaming the backup.
- `plan write-profile-local <draft file>`: the same merge for the personal file (no skeleton, no path guard: local
  skill paths belong there). It refuses while the remote is ambiguous (the message gives both ways to settle it,
  § `orch-profile-detect`, Leaving `ambiguous`), so
  every later reader finds the same file. Otherwise it refuses only when the target is inside a git work tree and not
  ignored there; the refusal names the ignore line to add. A config folder kept in a dotfiles repo that ignores
  `orchestrator-profiles/` is fine.
- `plan remove-policy <file>`: removes the listed lines from the global policy, each line's first occurrence, compared
  after splitting lines (so a CRLF policy file matches an LF list); no other line changes. A policy line counts as a
  known key's line by the same rule the policy writer uses to find a key (a `-` or `*` bullet, any indentation, any
  case), so the writer and the classifier never disagree about a line. All lines present: the diff.
  All absent: `no change`. Some present and some absent: refused.

### The core skills and docs

- `orchestrator` § What this skill reads first: add the personal file (path from `--personal-path`), the precedence
  order and the mechanical override rule (cite `--effective`), and that a personal file with no visible shared profile
  is read for its key lines only. The default-branch profile check uses the remote `orch-profile-detect` names
  (`repo.remote`), not a fixed `origin`.
- `orchestrated-seat`: a seat reads the same personal file (it is keyed by the remote, so the worktree doesn't matter).
- The example profile: show a few keyed items (one wrapped) and one source note; the rest stays hand-written content,
  which is valid. Drop its line about who merges (a personal-only key), and word its attribution line as the repo's
  own rule, citing its `CLAUDE.md`.
- README § Setup and `docs/reference.md` § Write a repo profile, and `docs/design.md` (the layers table and setup's decided behaviour):
  the two layers, the personal file's path, that setup never commits, that profile drafting runs per repo, and that a
  personal-only skill goes in the personal file.

## Follow-up (its own PR): the drift check

- `orch-profile-detect --check <profile>`: re-run the detectors, compare against each line's source note, and report
  changed, gone and unsourced lines. `asked` lines are re-asked only on request.
- **The annotate pass** for an existing hand-written shared profile: match detected facts to existing lines and
  propose the markers and source notes as exact `old item -> new item` pairs, each refused unless the old text occurs
  verbatim once, through the same plan, diff and fingerprint path. It uses the drift check's matching.
- **Model tiers:** the policy stores each tier as an alias plus the ID it last resolved to. At setup and
  at each orchestrator boot, compare the pinned IDs with the session's own environment model list (free), and say once
  if a newer model in the same family has appeared. A new family gets a question about which tier it belongs in, if
  any. On "update", confirm with one headless alias resolve (`claude -p --model <alias>`), which is account-true on a
  cloud provider too, then setup's diff-then-yes. Never switch automatically: a change takes effect at the next seat
  boundary.

## Left to the builder

- The JSON layout of `--json` beyond the six fact fields, and which `kind_hint` each detector assigns within the rules
  above.
- Which literal-port patterns to support first, as long as unknown stays unknown.
- How the skill groups and phrases questions, as long as it asks one at a time, with the default first, under fixed
  keys.
- Whether the new ops share code with `write-policy`.

## Calls made after the builder check

- **A line's key:** § Keyed items and the source note. The example's role-map and lane tables stay valid hand-written
  content; drafted role-map and lane entries are keyed items.
- **An existing hand-written shared profile.** An unmarked line is read as a **rule**: today's profiles are
  authoritative, and overriding needs an explicit `Default:`. The exception is a personal-only key, which no shared
  line sets (§ The three kinds of line). The annotate pass moved to the drift-check follow-up: `write-profile` can't
  mark an existing unkeyed line without stating the rule twice. Setup runs the teammate path on such a profile as it
  is.
- **Which remote:** § `orch-profile-detect` (Repo identity). Never guess `upstream`: a fork or template repo often keeps
  one the team never opens PRs against.
- **An ignored `.claude/`:** § `orch-settings-merge` ops (`write-profile`). The person adds the printed lines; it's a
  team file and lands through the same PR.
- **Plugin skills.** A skill from an installed marketplace plugin is portable: the shared profile names it as
  `` `<plugin>:<skill>` `` in a role-map item, with `` `<plugin>@<marketplace>` `` when known. `orch-prereqs
  --profile` checks only such names in `## Role map`, as `skill:<plugin>:<skill>` rows: `ok` only when an install of
  that plugin applies here (a user-scope install; any other scope reads `missing`, "installed for another scope", until a
  project-scope install's shape has been seen on a real install) and its folder has that skill; otherwise `missing`, with the install command, or
  "plugin <plugin> is installed but has no skill <skill>" when the folder lacks it, or
  "marketplace not named in the profile" when the profile doesn't name one. Only a skill found solely under
  `$CLAUDE_CONFIG_DIR/skills` (or another path outside the repo and the plugins) gets the portability choice.
- **Policy migration.** A move is two diffs and two yeses: the profile draft first, then `remove-policy` with the moved
  line. Which lines are offered is decided by the known policy keys, not by a line's shape, so a free-form
  `- text: text` line is offered and the file's heading and blank lines are not. A policy line that belongs to a
  different repo is listed and left alone.
- **Mechanical overrides:** § The three kinds of line (Precedence).
- **Backups of the shared profile:** § `orch-settings-merge` ops (`write-profile`): under the config folder, never beside
  the target.
- **Per-repo personal keys.** They are text the orchestrator reads (local skill paths, personal overrides). No code
  reads them in this PR except `--effective`, and the drift check reads them later. The lane count is per machine, not
  per repo, so it stays where the lane-slots design put it (`ORCH_NX_LANE_SLOTS` in settings `env`) and is dropped from
  the per-repo list.
- **Repo-side changes besides the profile (decided 2026-11-20: show the commands).** For copying a skill into the
  repo, for `.gitignore` negation lines, and for `gh repo set-default`, setup prints the exact commands with the full
  file list and the reason. The person runs them. No write op is added for any of them.
- **Core `orchestrator`: in-process subagent or seat.** Planning judgement (what to accept, how to rule) is the
  orchestrator's, but editing a spec or plan to apply a ruling is a seat's, because an in-process subagent lives and
  dies with the orchestrator's session (it blocks a self re-seat at a seam, or dies mid-edit, and the partner cannot see
  it). In-process subagents are for short read-only checks whose loss at a seam costs nothing; document edits, applying
  review findings to a document, and re-review rounds go to a seat with a dispatch file.
