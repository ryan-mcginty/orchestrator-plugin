"""Text from another session, made safe to print: a copy of the core's `pointer.shown` and what it uses (plugins
install separately, so this one never imports the core). Change both together; `test_promptwait` checks they agree."""
import re

HIDDEN = re.compile(
    "[\\x00-\\x1f\\x7f-\\x9f\\u00ad\\u034f\\u061c\\u115f\\u1160\\u17b4\\u17b5\\u180b-\\u180f\\u200b-\\u200f\\u2028-\\u202e"
    "\\u2060-\\u206f\\u3164\\ud800-\\udfff\\ufe00-\\ufe0f\\ufeff\\uffa0\\ufff0-\\ufffb"
    "\\U0001bca0-\\U0001bca3\\U0001d173-\\U0001d17a\\U000e0000-\\U000e0fff]")
UNSAFE = re.compile(
    "[\\x00-\\x1f\\x7f-\\x9f\\u2028\\u2029\\ud800-\\udfff\\u061c\\u200e\\u200f\\u202a-\\u202e\\u2066-\\u2069"
    "\\U000e0000-\\U000e0fff]|(?:%s){3}" % HIDDEN.pattern)
HIDDEN_MAX = 16
SHOWN_MAX = 200


def unsafe(text):
    return UNSAFE.search(text) is not None or len(HIDDEN.findall(text)) > HIDDEN_MAX


def escaped(text, limit=SHOWN_MAX):
    body = "".join(ascii(c)[1:-1] for c in text).replace("'", "\\x27").replace('"', "\\x22")
    return "'%s'" % (body if len(body) <= limit else body[:limit] + "...")


def shown(text):
    """`text` whole and unchanged when safe, else on one line, escaped, between quotes of its own."""
    return escaped(text) if unsafe(text) else text
