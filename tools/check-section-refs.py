#!/usr/bin/env python3
"""Check that every `§ <heading>` reference in the skills and docs resolves to a heading in the file it names.

Usage: tools/check-section-refs.py [--root DIR]
Exit: 0 when every reference resolves, 1 when one dangles (each is printed as file:line), 2 on bad use.

A reference is the section sign followed by a heading, as in `orchestrator` § Planning the clear. Which file it names
is read from what stands just before the sign:
  - a backticked skill name (`orchestrator`) names that skill's SKILL.md only: a heading that moved into one of its
    references/*.md is cited by the pointer form below, so a reader opening the SKILL.md is never sent to nothing;
  - a path (docs/design.md), README or a doc's bare name (design) names that file. A path that starts with
    `references/` (`references/reseat.md` § Re-seat a seat) names that file in the skill folder of the file the
    reference is written in, from its SKILL.md or from a sibling reference, not the repo root; right after a skill
    name (the `orchestrator` skill's `references/default-adapter.md` (§ Default adapter), or `orchestrator`'s), it
    names that file in the named skill's folder;
  - nothing: the file the reference is written in; in a skill's references/*.md file, then also its SKILL.md and the
    sibling references. When that file has no such heading, the most recent named file in the previous 400
    characters is also accepted, for a list such as "`skill` § A, § B".
A reference resolves when its text, with backticks and asterisks removed, starts with the text of a heading (any level)
in that file, ignoring case. Headings inside fenced code blocks are not headings. Scanned: every skill and its references/*.md, README.md,
CLAUDE.md, CONTRIBUTING.md, REVIEW.md and docs/**/*.md. The example profile describes a fictional repo and is not scanned. Python 3.9, standard library only.
"""
import glob
import os
import re
import sys

NAMED = {"README": "README.md", "design": "docs/design.md", "platform-notes": "docs/platform-notes.md",
         "rule-placement": "docs/rule-placement.md"}
REF = re.compile(r"(?:`?(?P<path>[\w./-]+\.md)`?|`?\b(?P<word>[A-Za-z][A-Za-z0-9-]*)`?)?[ \t]*\(?[ \t]*(?:\n[ \t]*)?"
                 r"§[ \t]*(?P<text>(?:(?!§|`[^`\n]*`[ \t]*\(?[ \t]*§)[^\n])*)")


def phrase_of(text):
    """The heading text a reference names: the starred span, else everything up to the first ) , ; or |."""
    text = text.replace("`", "")
    m = re.match(r"\*([^*]+)\*", text)
    if m:
        return norm(m.group(1))
    return norm(re.split(r"[),;|]", text.split("\n")[0], maxsplit=1)[0])  # unstarred: the first line only


def norm(text):
    return re.sub(r"\s+", " ", text.replace("`", "").replace("*", "")).strip().lower()


def whole(text, prefix):
    """text starts with prefix, ending on a word boundary (so `§ A` doesn't match every heading starting with a)."""
    return text.startswith(prefix) and not text[len(prefix):len(prefix) + 1].isalnum()


def headings(path):
    out, fence = [], False
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if line.lstrip().startswith("```"):
                fence = not fence
            elif not fence:
                m = re.match(r"#{1,6}\s+(.*\S)", line)
                if m:
                    out.append(norm(m.group(1)))
                    bare = re.sub(r"\s*\([^)]*\)\s*$", "", m.group(1))  # "Layers (decided)" is also "Layers"
                    if bare != m.group(1):
                        out.append(norm(bare))
    return out


def scan_files(root):
    files = glob.glob(os.path.join(root, "plugins", "*", "skills", "*", "SKILL.md"))
    files += glob.glob(os.path.join(root, "plugins", "*", "skills", "*", "references", "*.md"))
    files += glob.glob(os.path.join(root, "docs", "**", "*.md"), recursive=True)
    files = [f for f in files if os.sep + os.path.join("docs", "superpowers", "plans") + os.sep not in f]  # not committed
    files += [os.path.join(root, f) for f in ("README.md", "CLAUDE.md", "CONTRIBUTING.md", "REVIEW.md")]
    return sorted(f for f in files if os.path.isfile(f))


def skill_files(root):
    out = {}
    for f in scan_files(root):
        if os.path.basename(f) == "SKILL.md":
            out[os.path.basename(os.path.dirname(f))] = f
    return out


def skill_dir(path):
    """The skill folder a SKILL.md or a references/*.md file belongs to, else None."""
    here = os.path.dirname(path)
    if os.path.basename(path) == "SKILL.md":
        return here
    if os.path.basename(here) == "references" and os.path.isfile(os.path.join(os.path.dirname(here), "SKILL.md")):
        return os.path.dirname(here)
    return None


def skill_group(folder):
    """A skill's SKILL.md first, then its references."""
    return [os.path.join(folder, "SKILL.md")] + sorted(glob.glob(os.path.join(folder, "references", "*.md")))


def check(root):
    skills = skill_files(root)
    cache = {}

    def heads(path):
        if path not in cache:
            cache[path] = headings(path)
        return cache[path]

    def resolve(word, path, here, backticked, owner=None):
        """The files a reference names (a list), or None for an unknown backticked name."""
        if path:
            if owner is not None and owner not in skills:
                return None  # `name`'s references/x.md with no such skill: never read as the citing skill's file
            folder = os.path.dirname(skills[owner]) if owner else skill_dir(here)
            if path.startswith("references/") and folder:
                return [os.path.join(folder, path)]  # the skill folder of the file it is written in
            return [os.path.join(root, path)]
        if word in skills:
            return [skills[word]]
        if word in NAMED:
            return [os.path.join(root, NAMED[word])]
        if backticked:
            return None  # a backticked name that is no skill and no doc: a misspelt reference
        folder = skill_dir(here)
        if folder and os.path.basename(here) != "SKILL.md":
            return [here] + [p for p in skill_group(folder) if p != here]  # a reference: its own file, then the skill's
        return [here]

    def ok(targets, text):
        want, phrase = norm(text), phrase_of(text)
        for target in targets or []:
            if os.path.isfile(target) and any(
                    h and (whole(want, h) or (len(phrase.split()) >= 2 and whole(h, phrase))) for h in heads(target)):
                return True
        return False

    bad, total = [], [0]
    for f in scan_files(root):
        with open(f, encoding="utf-8") as fh:
            content = fh.read()
        last_named, last_pos = None, -10 ** 9
        for m in REF.finditer(content):
            total[0] += 1
            line = content.count("\n", 0, m.start("text")) + 1
            text = "\n".join(content[m.start("text"):].split("\n")[:2])  # a heading may wrap onto the next line
            word, path = m.group("word"), m.group("path")
            owner = re.search(r"`([A-Za-z][A-Za-z0-9-]*)`(?: skill)?'s\s+$", content[max(0, m.start() - 80):m.start()])
            owner = owner.group(1) if owner and path else None
            target = resolve(word, path, f, bool(word) and m.group(0).lstrip().startswith("`") and "(" not in m.group(0).split("§")[0],
                             owner)
            # A named skill is explicit even when it names the file the reference sits in: no earlier pointer may
            # rescue it.
            explicit = bool(path) or word in skills or (target != [f] and not (target and target[0] == f))
            if ok(target, text):
                good = True
            elif not explicit and last_named and m.start() - last_pos <= 400:
                good = ok(last_named, text)  # "`skill` § A, § B": the second names the same file
            else:
                good = False
            if explicit:
                last_named, last_pos = target, m.end()
            if not good:
                bad.append("%s:%d: § %s  (file named: %s)" % (os.path.relpath(f, root), line,
                                                                m.group("text").strip()[:70],
                                                                os.path.relpath(target[0], root) if target else "unknown name '%s'" % (owner or word)))
    return bad, total[0]


def main(argv):
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if argv and argv[0] == "--root" and len(argv) == 2:
        root = os.path.abspath(argv[1])
    elif argv:
        sys.stderr.write(__doc__.split("\n\n")[0] + "\n")
        return 2
    bad, total = check(root)
    for line in bad:
        print("dangling: " + line)
    print("%d dangling of %d reference(s) checked" % (len(bad), total))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
