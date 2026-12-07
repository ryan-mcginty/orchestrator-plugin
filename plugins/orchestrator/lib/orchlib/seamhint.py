"""The one-line hint the soft context-seam notice carries when a person could skip the `/clear`."""
import os

from . import config, pluginskills

# The adapter skill that launches a fresh orchestrator session; its plugin being installed at user scope is what
# "a backend preset that launches sessions is installed" means here.
RESEAT_SKILL = ("orchestrator-paradev", "orchestrator-reseat")
POLICY_NAME = "orchestrator-policy.md"
HINT = ("If you are the orchestrator and the person never chose, tell them once, in one line, that `reseat-self: yes` "
        "in the personal policy lets you re-seat yourself without a /clear (`orchestrator-setup` writes it).")


def reseat_self_hint(env):
    """HINT when a session-launching backend preset is installed and the policy has no `reseat-self` line (an answer
    of either value is a choice and silences it); else None. A lookup that cannot answer returns None."""
    try:
        if RESEAT_SKILL not in pluginskills.installed_skills(env):
            return None
        try:
            with open(os.path.join(config.config_dir(env), POLICY_NAME), encoding="utf-8") as fh:
                text = fh.read()
        except OSError:
            text = ""
        return None if "reseat-self" in config.policy_values(text, ("reseat-self",)) else HINT
    except Exception:  # the seam notice never fails over a hint
        return None
