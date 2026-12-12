"""The orchestrator's Paradev workspace name: `[orc] <domain>`, with the `<domain>-orchestrator` form it replaced
still recognised, and the two marks a sidebar row can carry. Every name check and every printed name goes through
here, so the forms live in one place."""

LABEL = "[orc] "
LEGACY_SUFFIX = "-orchestrator"
MARK = "? "
# A seat's own row while it waits on the partner (the speech balloon, U+1F4AC, and a space). Distinct from `MARK`, so
# the two marks never strip each other, and not dropped by `parse`: a seat mark on an orchestrator row is a name
# fault the own-workspace check reports with its rename fix. Every other file takes it from here.
SEAT_MARK = "\U0001F4AC "


def workspace_name(domain):
    return LABEL + domain


def legacy_name(domain):
    return domain + LEGACY_SUFFIX


def parse(name):
    """`(rest, form)` with `form` `"label"` or `"legacy"`, or None. One leading `? ` (the question mark the mark puts
    on) is dropped first. `rest` is the raw remainder: nonempty, no leading or trailing space, and no rule on its
    characters (a tag is any text the sidebar takes)."""
    if not isinstance(name, str):
        return None
    if name.startswith(MARK):
        name = name[len(MARK):]
    if name.startswith(LABEL):
        rest, form = name[len(LABEL):], "label"
    elif name.endswith(LEGACY_SUFFIX):
        rest, form = name[:-len(LEGACY_SUFFIX)], "legacy"
    else:
        return None
    if not rest or rest != rest.strip(" "):
        return None
    return rest, form
