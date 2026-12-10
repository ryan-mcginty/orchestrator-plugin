"""The `orc-*` alias names: every `orc-<x>` command is the same program as `orch-<x>`."""
import os


def canonical(word):
    """`word` with a basename that starts `orc-` rewritten to `orch-`; the directory part is kept and nothing else
    changes (`orchestrator` and `xorc-a` stay)."""
    head, base = os.path.split(word)
    if base.startswith("orc-"):
        base = "orch-" + base[len("orc-"):]
    return os.path.join(head, base) if head else base
