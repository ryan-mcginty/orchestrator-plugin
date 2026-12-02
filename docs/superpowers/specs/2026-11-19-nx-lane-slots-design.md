# Nx lane slots (short design, 2026-11-19)

Status: design, 2026-11-19.

## Intent
A bigger machine can run more than one Nx job at a time. The Nx lane should allow N jobs at once, set per machine.
The default stays 1, so the machine-load rule (one heavy run at a time) stays the out-of-the-box behaviour.

## Goals / non-goals / anti-goals
- Goal: `orch-nx-lane busy|wait|run` and the wait hook all honour one per-machine slot count.
- Goal: the generic `orch-lane` gains `--slots N` (default 1). A port lane stays at 1 unless its caller says otherwise.
- Non-goal: auto-sizing N from cores or memory (that belongs to the future setup-suggestion work).
- Anti-goal: one `pnpm nx build` counting as two jobs. The launcher and its nx child both name nx, so N=2 would
  silently mean one job.
- Anti-goal: a second lock mechanism. Slots are the existing mkdir lock, repeated N times.

## Approaches
1. **The env var in settings.json `env` (CHOSEN).** `ORCH_NX_LANE_SLOTS`, read by `orch-nx-lane`. It reaches Bash and
   hooks (probed, `docs/platform-notes.md`). One standard Claude Code mechanism.
2. A plugin config file written by setup. More plumbing; setup could suggest N later. Not now.
3. The plugin's userConfig. Rejected: it doesn't reach bin/ from the Bash tool (probed, count 0).

## Design
- `orch-lane --slots N`: whole number, 1 to 64, else exit 2. `run` takes any free slot lock of the N (`<lane>.lock` for
  slot 0, `<lane>.slot<k>.lock` above it; slot 0 keeps today's lock name so a mixed old and new run still serialises at
  N=1). Every slot gets dead-holder recovery. The process condition is "fewer than N matched JOBS" instead of "none".
  `wait` and `busy` use the same job count. `busy` reports `slots: <jobs> of <N> in use` along with the holders.
- **A job is a matched process with no matched ancestor.** Matched descendants collapse into their topmost matched
  ancestor (the launcher plus nx is one job). If the ps ancestry can't be read, the count is the safe side (every
  match counts, so the lane reads busier, never freer).
- `orch-nx-lane` passes `--slots ${ORCH_NX_LANE_SLOTS:-1}`. An invalid value is a usage error naming the variable.
- The wait hook needs no change of its own beyond calling `wait`. Its tests gain an N=2 case.
- Docs: the nx-lane skill and the README say how to set it (settings.json `env`), that the default is 1, and the
  machine-load trade-off.

## Decisions made in the build (left open by the design)
- Poll ordering: each round tries slot 0, 1, ... in order, and a round that takes none waits one poll. A command already
  running under a lane run (a slot held by one of its ancestors) takes no further slot, free or not.
- `busy` at N above 1 prints the holders, then `slots: <jobs> of <N> in use`, busy or free. At N=1 its output is
  unchanged.
- `--slots` above 1 is accepted for any lane without a warning.
