---
name: orch-ask-mode
description: For the partner to type in an orchestrator's pane: switches how the orchestrator asks its questions (auto, footer or form), live, from the next question on. With no argument it toggles auto and footer, so a key can be bound to it.
disable-model-invocation: true
---

# How the orchestrator asks

The partner typed `/orch-ask-mode [auto|footer|form]` (or `/orc-ask-mode`, or `/orchestrator:orch-ask-mode`; the older names `/orch-ask` and `/orc-ask` still work), or pressed a key bound to it, in this
pane. Rules and commands only; `orchestrator` § Surfacing a decision holds the why. This turn switches, says the new
mode in one line, and ends. Ask nothing.

1. **The holder check, first.** Find the records folder (your continuation's records path) and run
   `orch-inbox address get --dir <records> --token <yours>`. Run nothing else unless it prints `holder: yes` and
   `state: online`. Otherwise change nothing and say which of these it is:
   - **No records folder or no token:** this is not an orchestrator's pane, so the switch belongs in the
     orchestrator's pane. Name the address's session when a folder is known.
   - **Another session holds the address:** name it and its state; the switch belongs in that pane.
   - **`state: reseating`:** a successor is booting. Switch in the successor's pane once it is online.
2. **With an argument** `auto`, `footer` or `form`:
   `orch-questions mode --dir <records> --token <yours> --set <it>`.
   **With none** (a key binding passes none): `orch-questions mode --dir <records> --token <yours> --toggle`, which goes
   `auto` to `footer` and `footer` back to `auto`; from `form` or an unreadable mode it goes to `auto`. `form` is
   reached only by typing `/orch-ask-mode form`. **Anything else:** say the three values and change nothing. A switch pins this effort: the mode
   file then outranks the policy's `ask-mode`, and `/orch-ask-mode` is how to change it afterwards.
3. **Say the new mode in one line, and what it means, and that it applies from the next question:**
   - `auto`: the form when no seat is running; otherwise on disk with the footer row, plus one notification when the
     question blocks or the footer is not showing. Either way the question is on disk, so the footer and the backend's
     mark count it.
   - `footer`: on disk with the footer row, plus one notification when the question blocks or the footer is not
     showing; the form only when no seat is running and the footer is not showing.
   - `form`: always the form, even with seats running, so nothing watches the seats while a form is open (the hooks file each form question on disk; a to-do of your partner's is filed with `add`).
4. **Exit 3** from the command repeats step 1's answer (it names the session that holds the address); exit 2 says
   what it printed. Neither changes anything.
