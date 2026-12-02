"""The row formats `orch-inbox list`, `orch-questions list` and `orch-boot` share, so a row is written in one place."""
import calendar
import datetime

from orchlib import questioncount, questions


def inbox_row(kind, path, epoch):
    """One `orch-inbox list` row."""
    return "%s %s epoch=%d" % (kind, path, epoch) if epoch is not None else "%s %s" % (kind, path)


def _age(row, now):
    created = row.get("created")
    try:
        stamp = calendar.timegm(datetime.datetime.strptime(created, "%Y-%m-%dT%H:%M:%SZ").timetuple())
    except (TypeError, ValueError):
        return "?"
    return questioncount.format_age(now - stamp)


def _header(row):
    return (row.get("question") or {}).get("header", "?")


def question_rows(records, now):
    """The `orch-questions list` rows in print order: (kind, [lines]) with kind `orphan-withdrawn`, `answered`,
    `open` or `unreadable`. An open row's second line is its context, when it has one."""
    out = []
    for row in questions.list_orphaned(records):
        withdrawn = row.get("withdrawn") or {}
        out.append(("orphan-withdrawn", ["orphan-withdrawn %s %s %s" % (
            row["path"], _header(row), withdrawn.get("reason", "?"))]))
    for row in questions.list_answered(records):
        answer = row.get("answer") or {}
        out.append(("answered", ["answered %s %s %s" % (row["path"], _header(row), answer.get("choice", "?"))]))
    for row in questions.list_open(records):
        if row.get("unreadable"):
            out.append(("unreadable", ["unreadable %s" % row["path"]]))
            continue
        lines = ["open %s %s %s%s" % (row["path"], _header(row), _age(row, now),
                                      " blocking" if row.get("blocking") else "")]
        if row.get("context"):
            lines.append("  context: %s" % row["context"])
        out.append(("open", lines))
    return out
