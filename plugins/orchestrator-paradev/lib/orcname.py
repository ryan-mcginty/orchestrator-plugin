"""The orchestrator's Paradev workspace name: `[orc] <domain>`, with the `<domain>-orchestrator` form it replaced
still recognised, and the two marks a sidebar row can carry. Every name check and every printed name goes through
here, so the forms live in one place.

The third mark is the sign of a seat waiting at a prompt. It stands directly before the bare name, after a `? ` or a
speech balloon, so the two older marks are put on and taken off as before, in sessions of an older version too."""

LABEL = "[orc] "
LEGACY_SUFFIX = "-orchestrator"
MARK = "? "
# A seat's own row while it waits on the partner (the speech balloon, U+1F4AC, and a space). Distinct from `MARK`, so
# the two marks never strip each other, and not dropped by `parse`: a seat mark on an orchestrator row is a name
# fault the own-workspace check reports with its rename fix. Every other file takes it from here.
SEAT_MARK = "\U0001F4AC "
# U+26A0 with the emoji selector U+FE0F and a space, the bytes the host gives back; the bare U+26A0 is read too.
SIGN = "\u26a0\ufe0f "
SIGNS = (SIGN, "\u26a0 ")


def workspace_name(domain):
    return LABEL + domain


def legacy_name(domain):
    return domain + LEGACY_SUFFIX


def _split(name):
    """`(marks, rest)`: the marks and signs in front of the bare name, in order."""
    marks = []
    while True:
        for mark in (MARK, SEAT_MARK) + SIGNS:
            if name.startswith(mark):
                marks.append(mark)
                name = name[len(mark):]
                break
        else:
            return marks, name


def bare_name(name):
    """`name` without the marks and signs in front of it."""
    return _split(name)[1]


def has_sign(name):
    return any(mark in SIGNS for mark in _split(name)[0])


def without_sign(name):
    """`name` with every sign in front of it removed, in either byte form and any place among the other marks."""
    marks, rest = _split(name)
    return "".join(mark for mark in marks if mark not in SIGNS) + rest


def with_sign(name):
    """`name` with one sign, directly before the bare name."""
    marks, rest = _split(name)
    return "".join(mark for mark in marks if mark not in SIGNS) + SIGN + rest


def parse(name):
    """`(rest, form)` with `form` `"label"` or `"legacy"`, or None. One leading `? ` (the question mark the mark puts
    on) and then one sign are dropped first. `rest` is the raw remainder: nonempty, no leading or trailing space, and no rule on its
    characters (a tag is any text the sidebar takes)."""
    if not isinstance(name, str):
        return None
    if name.startswith(MARK):
        name = name[len(MARK):]
    for sign in SIGNS:
        if name.startswith(sign):
            name = name[len(sign):]
            break
    if name.startswith(LABEL):
        rest, form = name[len(LABEL):], "label"
    elif name.endswith(LEGACY_SUFFIX):
        rest, form = name[:-len(LEGACY_SUFFIX)], "legacy"
    else:
        return None
    if not rest or rest != rest.strip(" "):
        return None
    return rest, form
