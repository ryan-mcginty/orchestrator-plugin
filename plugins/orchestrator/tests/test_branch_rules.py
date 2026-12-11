"""Tests for `branchrules`: the required checks of a branch from its rulesets and its classic protection, each with the
app it is pinned to, and whether the set is known (classic protection can hide checks a token cannot read)."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))

from orchlib import branchrules

OFF = {"protected": True, "protection": {"enabled": False, "required_status_checks": {"enforcement_level": "off",
                                                                                     "contexts": [], "checks": []}}}


def ruleset(*checks):
    return [{"type": "required_status_checks", "parameters": {"required_status_checks": list(checks)}}]


def classic(contexts=(), checks=(), block=True):
    protection = {"enabled": True}
    if block:
        protection["required_status_checks"] = {"contexts": list(contexts), "checks": list(checks)}
    return {"protected": True, "protection": protection}


class RequiredChecks(unittest.TestCase):
    def test_ruleset_contexts_keep_integration_id(self):
        got = branchrules.required_checks(OFF, ruleset({"context": "lint", "integration_id": 15368}, {"context": "ext"}))
        self.assertEqual(got, {"known": True, "checks": [("ext", None), ("lint", 15368)]})

    def test_classic_checks_app_id_minus_one_is_any(self):
        branch = classic(contexts=["b"], checks=[{"context": "a", "app_id": -1}, {"context": "c", "app_id": 7},
                                                 {"context": "d", "app_id": None}])
        got = branchrules.required_checks(branch, [])
        self.assertEqual(got, {"known": True, "checks": [("a", None), ("b", None), ("c", 7), ("d", None)]})

    def test_classic_on_without_required_block_is_unknown(self):
        self.assertEqual(branchrules.required_checks(classic(block=False), []), {"known": False, "checks": []})

    def test_rules_named_but_classic_unstated_is_unknown(self):
        got = branchrules.required_checks({"protected": True}, ruleset({"context": "lint", "integration_id": 15368}))
        self.assertEqual(got, {"known": False, "checks": [("lint", 15368)]})

    def test_unprotected_is_known_and_empty(self):
        self.assertEqual(branchrules.required_checks({"protected": False}, []), {"known": True, "checks": []})

    def test_duplicates_and_junk_entries_are_dropped(self):
        got = branchrules.required_checks(OFF, ruleset({"context": "lint", "integration_id": 1}, {"context": "lint",
                                                       "integration_id": 1}, "junk", {"integration_id": 2},
                                                       {"context": "x", "integration_id": True}))
        self.assertEqual(got, {"known": True, "checks": [("lint", 1), ("x", None)]})


class Pages(unittest.TestCase):
    def test_flatten_pages(self):
        self.assertEqual(branchrules.flatten_pages([[1, 2], {"a": 1}]), [1, 2, {"a": 1}])
        self.assertIsNone(branchrules.flatten_pages({"a": 1}))
        self.assertIsNone(branchrules.flatten_pages([[1], "x"]))

    def test_rule_params(self):
        rules = [{"type": "pull_request", "parameters": {"x": 1}}, {"type": "pull_request"}, "junk",
                 {"type": "other", "parameters": {"y": 2}}]
        self.assertEqual(branchrules.rule_params(rules, "pull_request"), [{"x": 1}, {}])


if __name__ == "__main__":
    unittest.main()
