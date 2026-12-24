"""`substitutions` (the kill guard's core copy and the close guard's copy) reads a text in one forward pass.

The old reading, kept here as `reference`, rescanned the text from its start for every opener: quadratic in the number of
quotes and backticks. Same verdicts, faster: a seeded differential test compares the two on generated texts, and a CPU-time
test bounds the cost of a backtick-heavy quoted body."""
import os
import random
import re
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGINS = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(PLUGINS, "orchestrator", "lib"))
sys.path.insert(0, os.path.join(PLUGINS, "orchestrator-paradev", "lib"))
sys.dont_write_bytecode = True

import closeverbs
import shellsplit as paradev_shellsplit  # the paradev plugin's copy
from orchlib import killguard, shellsplit

OPENER = re.compile(r"\$\((?!\()|[<>]\(|`")
PIECES = ["'", '"', "\\", "`", "$(", "$((", "<(", ">(", "(", ")", "\n", " ", "a", "echo ", "x y", "\\\\", "''", '""']


def reference(text, quote_at):
    """`substitutions` before the one-pass scan: `quote_at` rescans from character 0 for each opener."""
    out, pos = [], 0
    while True:
        m = OPENER.search(text, pos)
        if not m:
            return out
        quote = quote_at(text, m.start())
        if quote == "'" or shellsplit.escaped(text, m.start()) or (quote and m.group()[0] in "<>"):
            pos = m.end()
            continue
        if m.group() == "`":
            end = m.end()
            while end < len(text) and not (text[end] == "`" and not shellsplit.escaped(text, end)):
                end += 1
            out.append(text[m.end():end])
            pos = end + 1
            continue
        depth, end, q = 1, m.end(), None
        while end < len(text):
            c = text[end]
            if q:
                if c == "\\" and q == '"':
                    end += 1
                elif c == q:
                    q = None
            elif c in "'\"":
                q = c
            elif c == "\\":
                end += 1
            elif c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
                if depth == 0:
                    break
            end += 1
        out.append(text[m.end():end])
        pos = end + 1


class DifferentialTests(unittest.TestCase):
    def test_the_one_pass_scan_gives_the_old_verdicts_on_generated_texts(self):
        rng = random.Random(20261223)
        pairs = ((killguard.substitutions, shellsplit.quote_at), (closeverbs.substitutions, paradev_shellsplit.quote_at))
        for _ in range(4000):
            text = "".join(rng.choice(PIECES) for _ in range(rng.randint(0, 40)))
            for new, quote_at in pairs:
                self.assertEqual(new(text), reference(text, quote_at), "text differs: %r" % text)

    def test_quote_scan_answers_what_quote_at_does_for_every_ascending_position(self):
        rng = random.Random(7)
        for _ in range(500):
            text = "".join(rng.choice(PIECES) for _ in range(rng.randint(0, 30)))
            for mod in (shellsplit, paradev_shellsplit):
                scan = mod.QuoteScan(text)
                for pos in range(len(text) + 1):
                    self.assertEqual(scan.at(pos), mod.quote_at(text, pos), (text, pos))

    def test_the_present_rows_keep_their_results(self):
        for mod in (killguard, closeverbs):
            self.assertEqual(mod.substitutions("echo $(a b) `c d` '$(no)' \"<(no)\" \\$(no)"), ["a b", "c d"])
            self.assertEqual(mod.substitutions("echo $(a $(b))"), ["a $(b)"])
            self.assertEqual(mod.substitutions("echo $(unclosed"), ["unclosed"])
            self.assertEqual(mod.substitutions("echo $((1+2))"), [])


class CostTests(unittest.TestCase):
    BOUND = 3.0  # CPU seconds; the old scan took minutes at this size, the one pass a few hundredths

    def cpu(self, fn, text):
        start = time.process_time()
        fn(text)
        return time.process_time() - start

    def test_a_backtick_heavy_single_quoted_body_of_64_kb_is_cheap(self):
        text = "gh pr comment 1 --body '" + "`a` " * (64 * 1024 // 4) + "'"
        for fn in (killguard.substitutions, closeverbs.substitutions):
            self.assertLess(self.cpu(fn, text), self.BOUND)

    def test_a_double_quoted_body_of_pairs_is_cheap_too(self):
        text = 'gh pr comment 1 --body "' + "`a` " * (16 * 1024 // 4) + '"'
        for fn in (killguard.substitutions, closeverbs.substitutions):
            self.assertLess(self.cpu(fn, text), self.BOUND)


if __name__ == "__main__":
    unittest.main()
