# UI rows

Reached from `orchestrator-setup` § The repo profile, step 3, when the repo ships a UI: the detector's `ui.present`
fact reads `yes`, or it reads `no` or `unknown` and the person answered yes to "does this repo ship a UI?". It holds
the two Readiness bar keys `ui-evidence` and `ui-look`. Both are written in the conditional shape: the trigger first,
in bold, then the requirement, so a dispatch can tell from the row's own text when it applies.

## UI rows

Show the person what the detector saw before you ask: the `ui.present` fact's `source` (a file or a dependency), or
that the answer came from them. Accept "that is not a UI we verify" as an answer: it drafts neither row, and step 6's
report says so, in the same words as a no. Ask one question at a time, the suggested default first.

### `ui-evidence`

Question: "Which change triggers a UI check, how is the evidence produced, and who runs the dev server?"

Suggested trigger (the default): **UI PRs only** (new or changed visible UI, a first mount, a flag turned on). Then ask
three things: which verification skill or tool produces the evidence (a browser skill, a screenshot script), in which
environment (a local dev server, a preview deploy), and whether the seat or the partner starts the dev server. The row
ends by saying that logic, test, tooling and docs PRs skip it. Screenshots the seat hands over follow the report rule
under `ui-look`.

A drafted row never names a running server as evidence a seat keeps up while the partner is away: a live look is an
option the orchestrator offers with a stated bound (`orchestrator` § Seat ownership).

Worked example (placeholder command and host):

> - ui-evidence: **UI PRs only** (new or changed visible UI, a first mount, a flag turned on): browser evidence of each
>   changed screen from the seat, taken with `<browser skill>` against `npm run dev` on `localhost:3000`, which the seat
>   starts. Logic, test, tooling and docs PRs skip it.

### `ui-look`

Question: "What does the partner's look at the UI hand-off contain?"

Suggested content (the default): the head SHA, how to run it, the changed screens and any screenshots, handed over
as a markdown report that **embeds every image** (`![<alt text>](<path relative to the report>)`) under its own
heading. The alt text describes the visible state (what is shown, which controls, what they say) and a one-line
"Depicts:" follows each image, because a bare file name or route makes the partner open each file to learn what it is;
the file name, route and viewport may stay beside it. State in the same row that a later push touching the UI voids the pass, and that the partner's look is taken before the PR opens as
well as on the final head. Write it trigger-first like `ui-evidence`.

Worked example:

> - ui-look: **UI PRs only** (new or changed visible UI, a first mount, a flag turned on): the partner's own browser
>   pass, before the PR opens and again on the final head. Hand them the head SHA, `npm run dev`, the changed screens
>   and any screenshots (a report that embeds each image with a "Depicts:" line), and tell them in the same hand-off that a later push touching the UI voids the pass.
