"""A branch's rules as GitHub's REST reads give them: the rulesets (`rules/branches/<b>`, slurped pages) and the branch
read (`branches/<b>`, which carries classic protection). Pure functions over parsed JSON; the reads are the caller's.

Classic protection that is on but whose `required_status_checks` block the reader cannot see may require checks no
read here shows, so a required set is `known` only when classic protection is stated off, or on with that block
present.
"""
from __future__ import annotations


def flatten_pages(data):
    """The items of `gh api --paginate --slurp` pages (a list page is spread, an object page is one item), or None when
    the body is not a list of pages."""
    if not isinstance(data, list):
        return None
    items = []
    for page in data:
        if isinstance(page, list):
            items.extend(page)
        elif isinstance(page, dict):
            items.append(page)
        else:
            return None
    return items


def rule_params(rules, kind):
    """The `parameters` of every rule of type `kind` ({} where a rule carries none)."""
    return [r.get("parameters") if isinstance(r.get("parameters"), dict) else {} for r in rules
            if isinstance(r, dict) and r.get("type") == kind]


def classic_state(branch):
    """(protection, on, off) of the branch read's classic protection. Classic protection is stated off when the branch
    is unprotected, or protected only by rulesets (`protection.enabled: false`); neither `on` nor `off` when the read
    does not say."""
    protected = branch.get("protected") if isinstance(branch.get("protected"), bool) else None
    protection = branch.get("protection") if isinstance(branch.get("protection"), dict) else {}
    return protection, protection.get("enabled") is True, protected is False or protection.get("enabled") is False


# The rule types known to put no check on a PR. Any other (`workflows`, `code_scanning`, `required_deployments`,
# `merge_queue`, a new one) may report late, so beside it a lock does not explain BLOCKED.
_NO_CHECK_RULES = ("update", "deletion", "non_fast_forward", "creation", "pull_request", "required_status_checks",
                   "required_linear_history", "commit_message_pattern", "commit_author_email_pattern",
                   "committer_email_pattern", "branch_name_pattern")


def update_lock(rules):
    """True when an `update` rule is active (only a bypass actor may move the branch, so every PR on it reads BLOCKED)
    and every active rule is of a type known to add no check."""
    kinds = [r.get("type") if isinstance(r, dict) else None for r in rules]
    return "update" in kinds and all(k in _NO_CHECK_RULES for k in kinds)


def _app(value):
    """An app id, or None for "any app" (classic protection writes -1 for that; a bool is not an id)."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value != -1 else None


def ruleset_checks(rules):
    """(context, integration_id or None) of every ruleset's required status check."""
    return [(c["context"], _app(c.get("integration_id"))) for p in rule_params(rules, "required_status_checks")
            for c in (p.get("required_status_checks") or [])
            if isinstance(c, dict) and isinstance(c.get("context"), str)]


def classic_checks(branch):
    """(context, app_id or None) of classic protection's required checks, [] unless classic protection is on and its
    block is readable."""
    protection, on, _off = classic_state(branch)
    block = protection.get("required_status_checks")
    if not on or not isinstance(block, dict):
        return []
    return ([(c, None) for c in block.get("contexts") or [] if isinstance(c, str)]
            + [(c["context"], _app(c.get("app_id"))) for c in block.get("checks") or []
               if isinstance(c, dict) and isinstance(c.get("context"), str)])


def required_checks(branch, rules):
    """{"known", "checks"}: the sorted, deduplicated (context, app id or None) pairs the rulesets and classic protection
    require. `known` is false when classic protection may hide more, even when the rulesets name checks."""
    protection, on, off = classic_state(branch)
    known = off or (on and isinstance(protection.get("required_status_checks"), dict))
    pairs = set(ruleset_checks(rules)) | set(classic_checks(branch))
    return {"known": bool(known), "checks": sorted(pairs, key=lambda p: (p[0], -1 if p[1] is None else p[1]))}
