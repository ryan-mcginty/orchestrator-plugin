#!/usr/bin/env python3
"""Run the unit suite as parallel shards, or time it file by file.

usage: unit-shards.py [--shards N] [--timing] [--times FILE] [--dir DIR]

Default: split the `test*.py` files of DIR (plugins/orchestrator/tests) into N shards balanced by the seconds in FILE
(tools/unit-times.txt), run one `unittest` process per shard at once, and print one unittest-shaped summary:
`Ran <n> tests in <s>s`, then `OK` or `OK (skipped=<k>)` (the pass line tools/ci-suites.sh judges), or `FAILED (...)`
after every failing shard's own output. N=1 is one process over every file, as `unittest discover` runs them.
--timing: run each file alone, one after another, and print the files by seconds, longest first (the numbers FILE holds).
Each shard gets its own TMPDIR, so a test that writes its temp folder's top level cannot meet another shard's.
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
SKIPPED = re.compile(r"skipped=(\d+)")


class Parser(argparse.ArgumentParser):
    def error(self, message):
        sys.stderr.write("unit-shards: %s\n" % message)
        sys.exit(2)


def modules(test_dir):
    return sorted(os.path.basename(p)[:-3] for p in glob.glob(os.path.join(test_dir, "test*.py")))


def read_times(path):
    """{module: seconds} from lines of `<seconds> <module>`; blank lines and `#` lines are skipped."""
    times = {}
    with open(path) as fh:
        for line in fh:
            line = line.strip()
            if line and not line.startswith("#"):
                secs, name = line.split()
                times[name] = float(secs)
    return times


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


def start(mods, test_dir, tmp):
    env = dict(os.environ, TMPDIR=tmp, PYTHONPATH=test_dir + os.pathsep + os.environ.get("PYTHONPATH", ""))
    return subprocess.Popen([sys.executable, "-B", "-m", "unittest"] + mods, cwd=REPO, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)


def summary(output):
    """(tests, skipped) read from one unittest run's output; (0, 0) when it printed no `Ran` line."""
    ran = RAN.findall(output)
    tail = output.strip().splitlines()[-1] if output.strip() else ""
    skipped = SKIPPED.search(tail)
    return (int(ran[-1][0]) if ran else 0), (int(skipped.group(1)) if skipped else 0)


def run_shards(mods, test_dir, times, n):
    t0 = time.time()
    shards = split(mods, times, n)
    with tempfile.TemporaryDirectory() as root:
        procs = []
        for i, group in enumerate(shards):
            tmp = os.path.join(root, "shard%d" % i)
            os.mkdir(tmp)
            procs.append((group, start(group, test_dir, tmp)))
        results = [(group, p.communicate()[0], p.returncode) for group, p in procs]
    tests = skipped = 0
    failed = False
    for i, (group, out, rc) in enumerate(results):
        count, skips = summary(out)
        tests += count
        skipped += skips
        bad = rc != 0 or count == 0
        failed = failed or bad
        print("shard %d: %d files, %d tests, exit %d" % (i, len(group), count, rc))
        if bad:
            print("----- shard %d output -----" % i)
            print(out)
            print("----- end of shard %d -----" % i)
    print("\n" + "-" * 70)
    print("Ran %d tests in %.3fs\n" % (tests, time.time() - t0))
    print("FAILED (a shard failed)" if failed else ("OK (skipped=%d)" % skipped if skipped else "OK"))
    return 1 if failed else 0


def run_timing(mods, test_dir):
    rows = []
    with tempfile.TemporaryDirectory() as tmp:
        for m in mods:
            t0 = time.time()
            p = start([m], test_dir, tmp)
            out = p.communicate()[0]
            rows.append((time.time() - t0, m, summary(out)[0], p.returncode))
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
