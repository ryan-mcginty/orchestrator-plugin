#!/usr/bin/env python3
"""Run the unit suite as parallel shards, or time it file by file.

usage: unit-shards.py [--shards N] [--timing] [--times FILE] [--dir DIR]

Default: split the `test*.py` files of DIR (plugins/orchestrator/tests) into N shards balanced by the seconds in FILE
(tools/unit-times.txt), run one `unittest` process per shard at once, and print one unittest-shaped summary:
`Ran <n> tests in <s>s`, then `OK` or `OK (skipped=<k>)` (the pass line tools/ci-suites.sh judges), or `FAILED (...)`
after every failing shard's own output. N=1 is one process over every file, as `unittest discover` runs them.
--timing: run each file alone, one after another, and print the files by seconds, longest first (the numbers FILE holds).
N is capped at twice the machine's cpu count (a shard spends part of its time asleep in a timeout test).
Each shard gets its own TMPDIR, so a test that writes its temp folder's top
level cannot meet another shard's.
Bad arguments are one line on stderr and exit 2. Python 3.9, standard library only.
"""
import argparse
import glob
import os
import re
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
DEFAULT_DIR = os.path.join(REPO, "plugins", "orchestrator", "tests")
DEFAULT_TIMES = os.path.join(HERE, "unit-times.txt")
RAN = re.compile(r"^Ran (\d+) tests? in ([0-9.]+)s$", re.M)
VERDICT = re.compile(r"^(OK|FAILED)( \((.*)\))?$")
SKIPPED = re.compile(r"skipped=(\d+)")
# Puts the tests folder on this process's sys.path, as `unittest discover -s` does, without exporting it to the bins and
# hooks the tests start (PYTHONPATH would reach every child).
BOOT = "import sys, unittest; sys.path.insert(0, sys.argv[1]); unittest.main(module=None, argv=['unittest'] + sys.argv[2:])"


class Parser(argparse.ArgumentParser):
    def error(self, message):
        sys.stderr.write("unit-shards: %s\n" % message)
        sys.exit(2)


def modules(test_dir):
    return sorted(os.path.basename(p)[:-3] for p in glob.glob(os.path.join(test_dir, "test*.py")))


def read_times(path):
    """{module: seconds} from lines of `<seconds> <module>`; blank lines, `#` lines and a trailing `# comment` (the
    shape --timing prints, so its output can be pasted in) are skipped."""
    times = {}
    with open(path) as fh:
        for line in fh:
            line = line.split("#", 1)[0].strip()
            if line:
                secs, name = line.split()
                times[name] = float(secs)
    return times


def shard_count(n):
    """n, capped at twice the cpu count: far more processes than cores lets the wall-clock bounds in some tests (a 2 s
    limit) run late."""
    return max(1, min(n, 2 * (os.cpu_count() or 1)))


def split(mods, times, n):
    """n shards of module names: longest first, each to the lightest shard. A module without a time weighs the median."""
    known = sorted(times[m] for m in mods if m in times)
    default = known[len(known) // 2] if known else 1.0
    weight = {m: times.get(m, default) for m in mods}
    shards = [[0.0, []] for _ in range(n)]
    for m in sorted(mods, key=lambda x: (-weight[x], x)):
        lightest = min(shards, key=lambda s: s[0])
        lightest[0] += weight[m]
        lightest[1].append(m)
    return [sorted(s[1]) for s in shards if s[1]]


def start(mods, test_dir, tmp, out):
    """One shard's process; its output goes to the file `out`, which the parent reads when the shard exits."""
    env = dict(os.environ, TMPDIR=tmp)
    return subprocess.Popen([sys.executable, "-B", "-c", BOOT, test_dir] + mods, cwd=REPO, env=env,
                            stdout=out, stderr=subprocess.STDOUT, universal_newlines=True)


def summary(output):
    """(tests, skipped, passed) from one unittest run's output. The verdict is the first non-empty line after the last
    `Ran` line, so a line printed after it (an atexit message, a late child write) cannot hide a skip count; with no
    `Ran` line or no verdict line there, passed is False and tests is 0 or the count read."""
    ran = list(RAN.finditer(output))
    if not ran:
        return 0, 0, False
    after = [l.strip() for l in output[ran[-1].end():].splitlines() if l.strip()]
    verdict = VERDICT.match(after[0]) if after else None
    skipped = SKIPPED.search(verdict.group(3) or "") if verdict else None
    return int(ran[-1].group(1)), (int(skipped.group(1)) if skipped else 0), bool(verdict and verdict.group(1) == "OK")


def run_shards(mods, test_dir, times, n):
    t0 = time.time()
    shards = split(mods, times, shard_count(n))
    print("unit-shards: %d shards over %d files on %s cpus" % (len(shards), len(mods), os.cpu_count()), flush=True)
    for i, group in enumerate(shards):  # printed first, so a hung run names what each shard held
        print("shard %d: %s" % (i, " ".join(group)), flush=True)
    with tempfile.TemporaryDirectory() as root:
        running = {}
        for i, group in enumerate(shards):
            tmp = os.path.join(root, "shard%d" % i)
            os.mkdir(tmp)
            fh = open(os.path.join(root, "out%d.txt" % i), "w")
            running[i] = (start(group, test_dir, tmp, fh), fh, time.time())
        secs, codes = {}, {}
        while running:
            for i, (p, fh, t1) in list(running.items()):
                if p.poll() is not None:
                    fh.close()
                    secs[i] = time.time() - t1
                    codes[i] = p.returncode
                    del running[i]
            time.sleep(0.2)
        results = []
        for i, group in enumerate(shards):
            with open(os.path.join(root, "out%d.txt" % i)) as fh:
                results.append((group, fh.read(), secs[i]))
    tests = skipped = 0
    failed = False
    for i, (_group, out, secs_i) in enumerate(results):
        count, skips, passed = summary(out)
        tests += count
        skipped += skips
        rc = codes[i]
        bad = rc != 0 or count == 0 or not passed
        failed = failed or bad
        print("shard %d done: %d tests in %.0fs, exit %d%s" % (i, count, secs_i, rc, "" if passed else ", no OK verdict"))
        if bad:
            print("----- shard %d output -----" % i)
            print(out)
            print("----- end of shard %d -----" % i)
    # ci-suites.sh shows only the tail of a failed suite, so name each failed test there too
    digest = [l for _, out, _ in results for l in out.splitlines() if re.match(r"^(FAIL|ERROR): ", l)]
    if digest:
        print("\nfailed tests:")
        print("\n".join(digest))
    print("\n" + "-" * 70)
    print("Ran %d tests in %.3fs\n" % (tests, time.time() - t0))
    print("FAILED (a shard failed)" if failed else ("OK (skipped=%d)" % skipped if skipped else "OK"))
    return 1 if failed else 0


def run_timing(mods, test_dir):
    rows = []
    with tempfile.TemporaryDirectory() as tmp:
        for m in mods:
            t0 = time.time()
            with tempfile.TemporaryFile("w+") as fh:
                p = start([m], test_dir, tmp, fh)
                p.wait()
                fh.seek(0)
                out = fh.read()
            tests, _, passed = summary(out)
            rows.append((time.time() - t0, m, tests, p.returncode or (0 if passed else 1)))
    for secs, m, count, rc in sorted(rows, reverse=True):
        print("%8.2f %s  # %d tests%s" % (secs, m, count, "" if rc == 0 else ", EXIT %d" % rc))
    print("# total %.1fs over %d files" % (sum(r[0] for r in rows), len(rows)))
    return 1 if any(r[3] for r in rows) else 0


def main(argv):
    ap = Parser(prog="unit-shards.py", description="Run the unit suite as parallel shards, or time it file by file.")
    ap.add_argument("--shards", type=int, default=1)
    ap.add_argument("--timing", action="store_true")
    ap.add_argument("--times", default=DEFAULT_TIMES)
    ap.add_argument("--dir", default=DEFAULT_DIR)
    args = ap.parse_args(argv)
    if args.shards < 1:
        ap.error("--shards must be at least 1")
    args.dir = os.path.abspath(args.dir)
    mods = modules(args.dir)
    if not mods:
        ap.error("no test*.py file in %s" % args.dir)
    if args.timing:
        return run_timing(mods, args.dir)
    try:
        times = read_times(args.times)
    except (OSError, ValueError) as exc:
        ap.error("cannot read %s: %s" % (args.times, exc))
    return run_shards(mods, args.dir, times, args.shards)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
