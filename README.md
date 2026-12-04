# orchestrator

Long tasks outgrow one context window. Without a discipline, a session either lets auto-compact summarise it and loses
detail silently, or degrades as it fills. This marketplace holds a plugin that keeps the detail:

- a hook warns before a session degrades;
- work hands over through a written, validated **continuation** file instead of a compacted summary;
- when one session coordinates several, one holds state and judgement (the **orchestrator**) and the others do the
  reading and editing (the **seats**).

Platforms: macOS and Linux. Windows is not supported yet.

## What is in the marketplace

| Plugin | What it adds | Needs |
| --- | --- | --- |
| `orchestrator` (the core) | The context-seam hook, the `context-continuation`, `orchestrator`, `orchestrated-seat`, `orchestrator-setup`, `carrying-a-pr`, `orch-questions` and `orch-ask` skills, and the `orch-*` commands (`orch-pr-watch` reads a PR as facts pinned to a head, for a seat's post-readiness watcher and the orchestrator's reads; `orch-questions` records questions for the partner on disk and counts them for a status-line footer; `/orch-questions` answers them; `/orch-ask [auto|footer|form]` switches how the orchestrator asks, live, and with no argument toggles `auto` and `footer`, so a key can be bound to it; `orch-boot` runs the inbox boot in one call (token, online, inbox, questions, `how`) and prints what to do beside each result; `orch-skill-diff` prints which sections of a plugin's skills an update changed, names first, text on request; `orch-continuation-lint` warns when a continuation's State or Next step outgrows its limit and `--archive` snapshots them into a history file beside it; `orch-roster` edits the roster file in the records folder, the one home of which seat is where (`check`, `show`, `me`, `add`, `set`, `retire`, `purge`, `pr`); `orch-check-in` prints one line per roster seat and PR saying what each is doing, read from the session-state hook's files rather than screens, and flags what needs a look (exit 1 means flagged, not failed); `orch-notify` writes a finding into other efforts' inboxes under the records root and prints the `SendMessage` lines to send (`send`, `match`, `scope`; exit 1 means some receiver was skipped, not failed)) | nothing |
| `orchestrator-nx` | A machine-wide lane for Nx runs, so parallel runs across worktrees take turns | the core |
| `orchestrator-paradev` | A Superset/Paradev workspace adapter and the orchestrator's self-re-seat | the core |
| `orchestrator-superpowers` | A role-to-skill map for users of the `superpowers` plugin | the core |

Presets declare the core as a dependency, so installing one installs the core too.

## The two tiers

**Tier 1: one session, no extras.** Works with no repo profile, no Superset and no second session.

- The hook reads the session's context size after each tool call. At the soft tier it tells the session to write its
  continuation and start no new work. At the hard tier it tells it to stop at the next boundary and print the
  continuation's path last.
- The `context-continuation` skill covers what a continuation holds, when to write it, how to validate it cold
  (`orch-continuation-lint`), and how to `/clear` and resume. After a human `/clear`, a `SessionStart` hook injects
  the continuation path, so the new session reads it without a paste.

**Tier 2: orchestration.** The `orchestrator` and `orchestrated-seat` skills build on tier 1.

- The orchestrator dispatches slices to seats, judges what they report, and never does the seats' work itself.
- Seats write every report to a disk **inbox** before they message, so a message is only a doorbell and nothing is lost
  if the orchestrator is replaced mid-flight. The orchestrator acts on an item only after a successful `claim`.
- `carrying-a-pr` is a forge-neutral guide to opening and shepherding a pull request (GitHub is the worked example). It
  is the default when a repo names no PR skill of its own.

## Install

The marketplace is a git repository. Add it by a git URL served over smart HTTP (`https://`) or ssh, then install
the core and the presets you use. A `file://` URL is rejected ("Invalid
marketplace source format"), and a plain dumb-HTTP file server fails on the shallow clone:

```sh
claude plugin marketplace add https://github.com/ryan-mcginty/orchestrator-plugin.git
claude plugin install orchestrator@orchestrator-marketplace
claude plugin install orchestrator-nx@orchestrator-marketplace          # optional
claude plugin install orchestrator-paradev@orchestrator-marketplace     # optional
claude plugin install orchestrator-superpowers@orchestrator-marketplace  # optional
```

Each plugin carries a `version` (all four share it), and `claude plugin update` picks up a new release when the version moves; see Versions and releases below.
Installing writes only Claude Code's own plugin records (the enabled plugin and the marketplace entry in `settings.json`) and edits no other config file. Enabling the plugin is the opt-in: it turns on the warning hook.

### Updating

The plugins are user-scope. Either use `/plugin` → Marketplaces → Update marketplace, which updates the plugins, or
from a shell:

```sh
claude plugin marketplace update orchestrator-marketplace
claude plugin update orchestrator@orchestrator-marketplace     # and each other plugin you installed
```

`claude plugin list` shows the new version. **A running session keeps the version it started on** until
`/reload-plugins` or a restart, so a seat started before an update runs the old skills (the orchestrator judges that:
the `orchestrator` skill's `references/plugin-update.md`). Your `userConfig` options persist across an update.
Per-marketplace auto-update is off by default for a third-party marketplace, and it needs git authentication that
doesn't prompt. The authority for all of this is the Claude Code docs (Plugins: install, loading, and host a
marketplace), not this README's own probing.

### Versions and releases

Releases are automatic. When a pull request is squash merged to `main`, CI tests the merge commit and then the
release job reads the commit subjects since the last tag: a `fix` or `revert` is a patch bump, a `feat` a minor
bump, a `!` after the type or a `BREAKING CHANGE:` line a major bump; `docs`, `chore`, `test`, `ci`, `refactor`, `style`, `build` and
`perf` release nothing. A release sets the version in all four manifests, adds a section to `CHANGELOG.md`, tags
`v<x.y.z>` and publishes a GitHub Release. The table of types is in `CONTRIBUTING.md`.

### Options (`userConfig`)

The token defaults live in one place, the core manifest (`plugins/orchestrator/.claude-plugin/plugin.json`), so this table does not repeat them.

| Option | Plugin | Default | Meaning |
| --- | --- | --- | --- |
| `seam_soft` | core | the manifest default | Context size (input tokens) at which the soft warning fires |
| `seam_hard` | core | the manifest default | Context size at which the hard stop fires |
| `seam_warn_enabled` | core | true | Turns the warning hook on or off |
| `nx_wait_enabled` | nx | false | Turns the Nx wait hook on |
| `nx_wait_seconds` | nx | 60 | How long the hook waits for the lane before blocking |
| `nx_wait_extra_match` | nx | empty | A regex over the command text; a match also waits for the lane, applied before data commands are skipped |
| `reseat_bound_minutes` | paradev | 20 | How long a `reseating` may stand before seats tell their human |

**A shell install sets no option value, and the defaults apply.** The hook reads its defaults from the plugin's own
`plugin.json`, so the warning is on after a plain `claude plugin install`. To change a value, either use
`/plugin configure` in a session, or from a shell:

```sh
claude plugin configure orchestrator@orchestrator-marketplace --values-stdin <<'EOF'
{"seam_soft": "150000", "seam_hard": "220000"}
EOF
```

(values are single-line strings; options you leave out keep their values). `configure` needs the full id
`<name>@orchestrator-marketplace`: in the Claude Code release this was written against, the bare name failed with
"No installed plugin has the id ...", while `install` took the bare name. A plain install may print a "N userConfig
options not yet set" message; that is expected, and the defaults apply. You can also set one at install time, for
example `claude plugin install orchestrator@orchestrator-marketplace --config seam_soft=150000`. The thresholds live in exactly
one place, the core's `plugin.json`; skills say "the soft tier your hook is set to" and never a number.

### The 200k note

The hook cannot tell a 200k-window model from a 1M-window one: no window size reaches a hook. With the defaults, a
session on a 200k-window model hits the wall before the soft warning fires. **If you use a 200k-window model, lower
`seam_soft` and `seam_hard`** (for example 120000 and 170000) with `/plugin configure`.

## What each hook reads and stores

The plugins ship four hooks. None sends anything over the network, and none edits a settings file.

| Hook | Runs | Reads | Writes |
| --- | --- | --- | --- |
| Context seam (core) | after every tool call (`PostToolUse`) | the hook's input; the last 1 MiB of the session's transcript, only to find the newest input-token count (if that tail holds no usable entry it falls back to reading the whole transcript, and it keeps only the count); the plugin's own `plugin.json` for the thresholds; Claude Code's settings files, to see whether a hand-installed seam hook exists and whether auto-compact is on, and the first 256 KiB of any file a configured hook command names, to recognise a seam script | empty marker files under `${CLAUDE_PLUGIN_DATA}/seam` (under `$TMPDIR/orchestrator-seam`, or `/tmp/orchestrator-seam` if `TMPDIR` is unset, when the plugin data variable is unset): one per session per 20k-token tier, so a tier warns once, and one per session per configuration notice. It never stores transcript text |
| Resume pointer (core) | at session start after a `/clear` (`SessionStart`, source `clear`) | the hook's input, and the pointer recorded for the project directory | deletes that pointer once it has been read, and deletes any pointer older than 24 hours. It creates nothing |
| Session state (core) | in every session with the plugin enabled: `SessionStart`, `UserPromptSubmit`, `Stop`, `StopFailure`, `SessionEnd` | the hook's input; the process list, to find the session's Claude process | one small JSON file per session under `${CLAUDE_PLUGIN_DATA}/sessions`: the session id, the event and its time, whether a turn is open, the backend's terminal id, the Claude process's pid and start time, the transcript path and working directory, and the **last assistant message's first line** (80 characters). Files older than 14 days are deleted. The directory is `0700` and each file `0600`, because they hold session content |
| Nx wait (`orchestrator-nx`) | before a Bash call (`PreToolUse`), only when you switch it on (off by default) | the hook's input, its own `plugin.json`, Claude Code's `installed_plugins.json` (to find the core's `bin/`), `git config core.hooksPath`, and the process list, to see whether an Nx run is going | nothing. It lets the call run, or blocks it for a bounded wait |

The resume pointer itself is written by `orch-resume-pointer set` (a command a skill runs, not a hook), as a small JSON
file under `${CLAUDE_PLUGIN_DATA}/pointers`, named by a hash of the project directory. It holds the continuation file's
path, the project directory and a creation time. Continuation files are written where the session is told to put them,
by default outside the worktree under the plugin data directory, and are never committed.

### The one command that writes into other folders

`orch-notify` is a command, not a hook. `orch-notify send` writes an inbox item into the records folder of each other effort it is told to reach, under the records root. It sends no message and nothing over the network; `orch-notify match` and `scope` only read.

## Setup

Run the `orchestrator-setup` skill once per machine for the machine steps, and once per repo for that repo's profile (see
the steps and "The repo profile entry" below). It changes nothing without a yes: every write shows the exact diff,
backs the file up first, merges rather than overwrites, is idempotent and re-parses the result. A second run with the
same answers reports "no change". It:

1. checks prerequisites (`orch-prereqs`): `superset`/`paradev`, `gh` signed in, the `superpowers` plugin, and any MCP
   servers a repo profile names. It installs nothing;
2. finds a hand-installed context-seam hook in your settings and offers to retire it, so two warnings never fire. It
   then lists the hook scripts that stay on disk and moves nothing;
3. offers to turn auto-compact off (your call; "leave it" needs no write; a value already set in the legacy
   `~/.claude.json` counts as set, and that file is read, never written);
4. asks the policy questions and writes your answers to `$CLAUDE_CONFIG_DIR/orchestrator-policy.md` (default
   `~/.claude/orchestrator-policy.md`);
5. asks for the soft seam threshold, suggesting 200000 with the trade-off, and gives you the `claude plugin configure`
   command to apply it. Setup writes no threshold itself.

**The machine steps write user-level config, wherever you run them:** `settings.json` under `$CLAUDE_CONFIG_DIR`
(default `~/.claude`) and the policy file. They leave a repo's own `.claude/settings.local.json` and
`.claude/settings.json` alone. Running them inside one repo doesn't scope anything to that repo.

**The repo profile entry is per repo.** It runs alone ("set up this repo's profile") or after the machine steps. It reads
what the repo already states (`orch-profile-detect`), drafts the shared profile, and drafts your own per-repo file. It
writes the shared profile at `.claude/skills/orchestrator-profile/SKILL.md` and your personal file at
`$CLAUDE_CONFIG_DIR/orchestrator-profiles/<host>/<owner>/<repo>.md` (`orch-profile-detect --personal-path` prints the
path; it is keyed by the repo's chosen remote, so every worktree finds the same file). Each write shows its diff first.
**Setup never commits:** the shared profile is ready to commit through the repo's normal PR flow. A teammate starting
in a repo that already has a profile skips the shared draft and only drafts their own file.

Setup never sets a permission mode and never writes `~/.claude.json`. Seats run in whatever mode you chose.

### Policy options

Personal choices live in the policy file, one `- <key>: <answer>` line each. An unanswered question writes no line, and
the skills fall back to conservative defaults: you merge, and nothing is pre-authorised.

| Key | Decides |
| --- | --- |
| `merge` | Whether only you merge, or an explicit "merge it" lets the orchestrator run that one PR's prepared merge |
| `reseat-roster` | Whether the orchestrator may re-seat its own roster seats without asking each time |
| `reseat-self` | Whether the orchestrator may re-seat itself at a boundary (off unless you say yes) |
| `standing-authorisations` | Recurring outward-facing actions authorised in advance |
| `records-root` | The directory holding each effort's records folder (created at `<root>/<domain>`); default `$HOME/orch-records` |
| `ask-mode` | How the orchestrator asks you: `auto` (default), `footer` or `form`; `/orch-ask` switches it live per effort |
| `model-tiers` | Your top, mid and cheapest models, each an alias or a full ID (default `opus`, `sonnet`, `haiku`) |
| `billing` | Subscription, per-token API or a cloud provider |
| `attribution` | Which attribution lines go on commits and PR bodies (a repo's own rule overrides it) |

An orchestrator booted before the update shows no mode row until it re-sets its address (the row needs the session id the address records); `/orch-ask` still works in that pane.

### The questions footer

An orchestrator can leave questions for you on disk instead of interrupting you. A status-line segment shows them:
`questions: N here (/orch-questions)` in the orchestrator's own pane, the count across every orchestrator, and
`ask:<mode>` (`/orch-ask` switches how it asks). It reads the policy's `records-root` (default `$HOME/orch-records`)
and counts only folders that hold an `ORCHESTRATOR` file or a `questions/` folder.

The plugin never edits your status line, so an existing install adds the segment by hand. Print the lines to paste:

```sh
orch-questions snippet --payload-var <the variable your script reads stdin into> [--leading-newline]
```

Leave out `--payload-var` when your script has not read stdin into a variable. Add `--leading-newline` when the
script's own output ends without a newline. Paste the output into your script, before or after its last output
line (both render). The `orchestrator-setup` skill's footer step does the same fitting for you. Questions are answered with
`/orch-questions`.

## Write a repo profile

What is true in any repo is in the core. What names a tool many repos share is in a preset. What names *your* repo's
bots, channels and skills goes in a **repo profile**: an `orchestrator-profile` skill your repo commits. Setup drafts it
for you (see Setup). To write one by hand, start from `plugins/orchestrator/examples/orchestrator-profile/SKILL.md` (a
fictional repo): copy it to `.claude/skills/orchestrator-profile/SKILL.md` in your repo and replace each section's
content.

- **The profile must be tracked in git under `.claude/skills/`**, because that is the only place Claude Code discovers
  project skills. If your repo ignores `.claude/`, add a negation line such as `!.claude/skills/orchestrator-profile/`.
- Keep all seven headings; the core reads them by name, and a section whose answer is "none" still says so:
  `## Role map`, `## Readiness bar`, `## Review channel`, `## Plan contracts`, `## Shared-resource lanes`,
  `## PR and tracker rules`, `## Required MCP servers` (a fenced `text` list of names that `orch-prereqs --profile`
  checks).
- **A review-channel fallback.** The example's *Review channel* has a `Review channel fallback:` line: what to do when
  the reviewer refuses (quota, account). Write "none: ask the partner" if the repo has none.
- **The review row.** The role map's review row says which skill reviews a local branch and how it runs, in four
  fields: `Runs` (where: a mid-tier subagent, or the skill's own fan-out), `Findings` (where they go), `Outcome rule`
  (whose rule decides which findings the caller fixes) and `Also runs the built-in review` (yes or no). Without a
  profile the core runs the built-in `code-review` at `high` in a mid-tier subagent, findings to a file.
- Shared machine-wide resources (a build-tool lane) go in `## Shared-resource lanes` **as scripts**, never as prose a
  session retypes: hand-written busy-probes failed by matching themselves and by waiting on idle servers.
- **A profile that names a user-level skill** (a PR skill under `~/.claude/skills/`, for one) isn't portable: another
  machine, or a teammate, doesn't have it, and the role-map row then points at nothing. Name a skill the repo commits
  or a plugin ships, or put that line in your personal file.
- **Two layers per repo.** The committed profile is the team's. Your own overrides for one repo go in the personal file
  (path above): `- <key>: <text>` items under the same headings, and key lines for per-repo personal choices. A personal
  line never overrides a team `Rule`; `orch-profile-detect --effective` prints the merged view. Precedence: shared
  profile, then your global policy, then the personal file; the last wins, except that a personal line never
  overrides a team `Rule`.
- Layering when several apply: a profile overrides a preset, and a preset overrides a core default. With no profile the
  core uses your project's own review, PR and test skills if it has them, then `carrying-a-pr`, and otherwise asks you.

## Adapters

How a seat's workspace is created, re-seated and closed depends on the backend.

- **Plain git worktrees plus a human `/clear` (core, the default).** One worktree per slice. To replace the
  orchestrator, it sets the address file to `reseating`, writes and lints its continuation, records a resume pointer
  (`orch-resume-pointer set`, used only when no orchestrator holds the session) and prints the continuation path last.
  You `/clear`; the `SessionStart` hook injects "Read <path> and continue from it", once. A pointer is keyed by the
  project directory and expires after 24 hours.
- **Superset/Paradev (`orchestrator-paradev`).** Creates a workspace per seat, makes a new session visible
  (`terminals list` then `panes new-tab`), re-seats a seat as a fresh session with `--model` (never `/model`), closes a
  replaced session through its pane, and archives a finished workspace. It also supplies `orch-session-alive`, which prints one line saying whether a seat's terminal still holds a live session, and `orch-own-workspace`, which reads the session's own workspace after a boot, classifies the predecessor's terminal and prints (never runs) the close command where the rules allow one, and `orch-workspace-mark`, which puts a `? ` on the orchestrator's own
  sidebar row while it has open questions, and `orch-reseat`, the
  orchestrator's **self-re-seat**: at a boundary, when no subagent or background task is running and no question waits
  on you, the orchestrator writes `reseating`, launches its successor, reads back the banner and the address epoch, and
  closes. The successor sets `online` with a new token and processes the inbox. This is a standing authorisation, so
  it is off unless your policy says `reseat-self: yes`. Without it, take the human path above.

Self-re-seat is designed so that a report sent before or during a hand-over is acted on exactly once: only the session
holding the current token can claim an item, and a report written under `reseating` waits on disk for the successor.

## Presets

- `orchestrator-nx`: `orch-nx-lane busy|wait|run`. One Nx invocation at a time across every worktree on the machine, by
  default. A bigger machine can raise that: set `ORCH_NX_LANE_SLOTS` (a whole number from 1 to 64, default 1) in
  `settings.json`'s `env` block and restart the sessions. One job is a launcher and its nx child together; more slots
  need more memory, and the wait hook follows the same count.
  A `git commit` whose hooks run Nx is a lane user too. `busy` prints each process it matched, with its argv and
  working directory, so a false holder gets an `--exclude` instead of a wait.
  It also ships an **opt-in wait hook**, off by default (`nx_wait_enabled`): with it on, a Bash call that runs Nx waits
  up to `nx_wait_seconds` (default 60, capped 10 s below the hook's 90 s timeout) for the lane to clear, then is blocked with the holders named and the advice to
  retry through `orch-nx-lane run`. `nx_wait_extra_match` (a regex, empty by default, e.g. `^git (commit|push)`) adds
  commands whose hooks run Nx. A call whose Nx mentions are all data (a commit message, a heredoc that writes a file, a
  `grep`) is not waited for; a call it cannot parse, or that hands text to a program off its short data list, waits. Limits: it reads the command text only (package
  scripts, script files the call does not write and other sessions are not seen), two waiters can both start, and a
  background call is waited for at its start only.
- `orchestrator-paradev`: the adapter and self-re-seat above.
- `orchestrator-superpowers`: maps roles (debugging, TDD, planning, brainstorming, code review, plan execution) to the
  `superpowers` skills. Without it the core uses your project's own skills or asks you.

## Who rules what

An FYI on how decisions flow when an orchestrator runs seats. The skills hold the rules; this says where to look.

- **Adjudication vs escalation.** The orchestrator rules on what seats report: it takes their data, re-derives the one
  claim a decision rests on, and decides. It brings you only what is yours: scope, anything irreversible or outward
  facing, and choices whose options have different consequences (`orchestrator` § The boundary, § Adjudicating).
- **Questions.** Each one that needs you arrives in a structured question form, with options and a recommendation, and
  as one line of prose in the same reply, so a form that vanished on a stray click can be recovered. An answer you say
  you didn't see is not a ruling, and "please clarify" leaves the question open (`orchestrator` § Surfacing a decision).
- **Standing authorisations.** One recurring outward-facing action with a fixed format and trigger can be authorised
  in advance. It is recorded in your policy file and in the orchestrator's continuation, and it never covers
  merging (`orchestrator` § The boundary).
- **Who merges.** You do, by default. The policy's `merge` choice lets the orchestrator run one PR's prepared,
  head-pinned merge after your explicit "merge it". A seat never merges (`orchestrated-seat` § Ready to merge).

**Your own memory is a second source of rules, and it can disagree with the skills.** Auto memory and its `MEMORY.md`
index are loaded by sessions that know nothing of the effort's rules:

- A recalled rule can be stale. When it conflicts with a skill or the repo's own rules, the skill and the repo win;
  fix the memory.
- The index is shared by every session that loads it, so an edit lands in all of them, not only the one you meant.
- A correction you give goes into the effort's durable record (the continuation) first. A correction held only in
  memory is lost to a successor that doesn't load it.
- A generic rule that lives only in memory is invisible to anyone without that memory, seats included. If it is
  generic, it belongs in a skill.

## Troubleshooting

**Two warnings fire.** A hand-installed seam hook is still in your settings next to the plugin's. The plugin's hook
defers to a hand hook it finds in user, project or local settings and prints one `[context-seam:config]` line per
session instead. Run `orchestrator-setup` and say yes to retiring the hand hook. A hand hook in a managed settings
file is reported and never edited: ask the administrator who owns it.

**No warning.** Check in this order: `seam_warn_enabled` is true (`/plugin configure`); the plugin is enabled
(`claude plugin list`); the session has crossed `seam_soft` (a 200k-window model may hit its limit first, see
*The 200k note*); you are looking at the main session, since the hook stays silent inside a subagent; and the warning
fires once per 20k-token step above each threshold in a session, not on every tool call. A `[context-seam:config]` line is informational (it says why
the hook stood down); only `[context-seam]` and `[context-seam:hard]` are instructions. The hook prints nothing and
exits 0 on a malformed transcript, by design.

**A cross-session message was held or refused.** A message is only a doorbell. The report is already on disk, so run
`orch-inbox list` against the records directory: the orchestrator does that at every boundary and every wake, and an
item stays there until it is claimed. A send to a session held for its human (a different permission-mode class), or to
one that refuses peer messages, still reports success to the sender, and any delivery notice arrives only after the
sender's turn ends. So never treat a send result as proof of delivery. Run all sessions in one permission-mode class.

**A stale `reseating`.** The address file has stood at `reseating` past `reseat_bound_minutes`, so a seat's
`orch-inbox address wait-online` exited 2 and told you. The successor did not come online (a failed launch or a slow
boot). Check `orch-inbox address get`. If a session is alive, have it set `online` with a fresh token
(`orch-inbox token`, then `address set --state online` from the epoch `get` shows). If not, start a fresh
orchestrator from the continuation file; any item left under `claimed/` from the old epoch is listed for
reconciliation. The old session never reclaims `online` itself.

**The Nx lane reads busy and will not clear.** Run `orch-nx-lane busy`: it names every holder. If one is not really
using the lane, add `--exclude <substring of its argv>` rather than waiting. Known limits, all documented in the
`nx-lane` skill: a node process that renames its title is not seen; a lock directory shared across users is not
supported; the lane tracks a command's pid, not its process tree, so after killing a run check `busy` before starting
another; and a few builds started outside the lane are hidden as dev servers (`nx test nx serve`).

**Plugin environment and the Bash tool.** Do not rely on `CLAUDE_PLUGIN_*` variables reaching commands the Bash tool
runs. Pass what a command needs as a flag (`--bound-minutes`, `--data-dir`).

## Development

Python 3.9 and the standard library only; shell is POSIX `sh`. The unit suite is
`python3 -m unittest discover -s plugins/orchestrator/tests`, plus the two shell suites (`plugins/orchestrator/tests/test_lane.sh` and `test_prereqs.sh`),
`tools/test_leak_check.sh`, `tools/check-section-refs.py` and the lint (`tools/lint.sh`: ruff and shellcheck at the versions pinned in `tools/lint-requirements.txt`, which prints `lint: skipped (...)` where they are not installed) with its tests (`tools/test_lint.sh`). `sh tools/ci-suites.sh` runs all of them and judges each by its own pass line (each suite's last line
must show a count above zero and no failure), and it is what CI runs on every pull request and every
push to `main`. On a machine where another session may hold the lane lock, `CI_SUITES_SKIP=lane` leaves out the lane suite. `tools/leak-check.sh` scans the tree and the history for personal or private content and
must pass before every commit. `tools/acceptance.sh` runs the automatable acceptance checks, and
`docs/acceptance-manual.md` is the checklist for a real install on another machine. See `docs/design.md` for the
design and `docs/platform-notes.md` for what was read and probed on a real install.

## License

MIT. See `LICENSE`. Created by Ryan McGinty.
