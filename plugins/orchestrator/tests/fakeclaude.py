"""A fake `claude` script for the prose-ask tests: it records its argv, stdin, working directory and the judge marker
it was given into seen.json beside it, then answers by the word in the `mode` file (a verdict, sleep, fail, garbage)."""
import sys

from orchlib import proseaskjudge as J

FAKE = """#!%s
import json, os, sys, time
mode = open(os.path.join(os.path.dirname(__file__), "mode")).read().strip()
stdin = sys.stdin.read()
with open(os.path.join(os.path.dirname(__file__), "seen.json"), "w") as fh:
    json.dump({"argv": sys.argv[1:], "stdin": stdin, "marker": os.environ.get("%s"), "cwd": os.getcwd()}, fh)
if mode == "sleep":
    time.sleep(30)
if mode == "fail":
    sys.exit(3)
if mode == "garbage":
    print("not json")
    sys.exit(0)
print(json.dumps({"result": mode, "usage": {"input_tokens": 900, "output_tokens": 2, "service_tier": "x"}}))
""" % (sys.executable, J.CHILD_ENV)
