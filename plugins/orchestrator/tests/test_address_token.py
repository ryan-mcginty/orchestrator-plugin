"""The address file stores a hash of the fencing token, never the raw token (and still reads a legacy raw one)."""
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
CLI = os.path.join(PLUGIN, "bin", "orch-inbox")
sys.path.insert(0, os.path.join(PLUGIN, "lib"))

from orchlib import address, inbox

RAW = "raw-secret-token-0123456789abcdef"
RAW2 = "second-secret-token-fedcba9876543210"


def sha(token):
    return "sha256:" + hashlib.sha256(token.encode("utf-8")).hexdigest()


class NewTokenCase(unittest.TestCase):
    def test_is_32_hex_characters_and_fresh(self):
        a, b = address.new_token(), address.new_token()
        self.assertRegex(a, r"^[0-9a-f]{32}$")
        self.assertNotEqual(a, b)


class TokenHashCase(unittest.TestCase):
    def setUp(self):
        self.records = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.records, True)
        self.path = os.path.join(self.records, "ORCHESTRATOR")

    def file_bytes(self):
        with open(self.path, "rb") as fh:
            return fh.read()

    def stored(self):
        return address.read(self.records)["token"]

    def legacy_file(self, token=RAW, state="online", epoch=1):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("orch-01\nstate: %s\ntoken: %s\nepoch: %d\nbound_minutes: 20\n" % (state, token, epoch))

    def online(self, token, epoch, name="orch-01"):
        return address.set_state(self.records, token=token, expected_epoch=epoch, state="online", name=name)


class WriteStoresHash(TokenHashCase):
    def test_online_stores_sha256_and_never_the_raw_token(self):
        self.online(RAW, 0)
        self.assertEqual(self.stored(), sha(RAW))
        self.assertNotIn(RAW.encode(), self.file_bytes())

    def test_every_writer_keeps_the_raw_token_out_of_the_file(self):
        self.online(RAW, 0)
        address.rename(self.records, RAW, "orch-renamed")
        self.assertNotIn(RAW.encode(), self.file_bytes())
        address.set_state(self.records, token=RAW, expected_epoch=1, state="reseating", bound_minutes=5)
        self.assertNotIn(RAW.encode(), self.file_bytes())
        self.online(RAW2, 1, name="orch-02")
        self.assertNotIn(RAW2.encode(), self.file_bytes())
        self.assertEqual(self.stored(), sha(RAW2))

    def test_a_token_that_looks_hashed_is_still_hashed_when_written(self):
        # a presented token is never taken as a stored hash: the stored form is always one hash of what was presented
        self.online(sha(RAW), 0)
        self.assertEqual(self.stored(), sha(sha(RAW)))


class HolderCheck(TokenHashCase):
    def test_hashed_file_accepts_the_token_and_refuses_others(self):
        self.online(RAW, 0)
        addr = address.read(self.records)
        self.assertTrue(address.is_holder(addr, RAW))
        self.assertFalse(address.is_holder(addr, RAW2))
        self.assertFalse(address.is_holder(addr, sha(RAW)))  # the stored hash is not a credential
        address.require_holder(addr, RAW)
        with self.assertRaises(address.Refused) as ctx:
            address.require_holder(addr, sha(RAW))
        self.assertEqual(ctx.exception.cause, "not-holder")

    def test_legacy_raw_file_accepts_the_token_and_refuses_others(self):
        self.legacy_file()
        addr = address.read(self.records)
        self.assertTrue(address.is_holder(addr, RAW))
        self.assertFalse(address.is_holder(addr, RAW2))
        address.require_holder(addr, RAW)
        with self.assertRaises(address.Refused):
            address.require_holder(addr, RAW2)

    def test_no_token_holds_nothing(self):
        self.assertFalse(address.is_holder({"token": None}, RAW))
        self.assertFalse(address.is_holder({"token": None}, ""))

    def test_a_non_holder_cannot_set_reseating_or_closed_on_either_form(self):
        for writer in (lambda: self.online(RAW, 0), lambda: self.legacy_file()):
            writer()
            with self.assertRaises(address.Refused) as ctx:
                address.set_state(self.records, token=RAW2, expected_epoch=1, state="reseating", bound_minutes=5)
            self.assertEqual(ctx.exception.cause, "not-holder")


class LegacyRewrite(TokenHashCase):
    def test_holder_set_rewrites_a_legacy_file_hashed(self):
        self.legacy_file()
        address.set_state(self.records, token=RAW, expected_epoch=1, state="reseating", bound_minutes=5)
        self.assertEqual(self.stored(), sha(RAW))
        self.assertNotIn(RAW.encode(), self.file_bytes())
        self.assertEqual(address.read(self.records)["epoch"], 1)  # the same holder: the epoch does not move

    def test_rename_rewrites_a_legacy_file_hashed(self):
        self.legacy_file()
        address.rename(self.records, RAW, "orch-renamed")
        self.assertEqual(self.stored(), sha(RAW))
        self.assertNotIn(RAW.encode(), self.file_bytes())

    def test_the_holders_own_online_set_over_a_legacy_file_keeps_the_epoch(self):
        self.legacy_file()
        self.online(RAW, 1)
        self.assertEqual((self.stored(), address.read(self.records)["epoch"]), (sha(RAW), 1))

    def test_a_new_token_online_over_a_legacy_file_takes_over(self):
        self.legacy_file()
        self.online(RAW2, 1, name="orch-02")
        addr = address.read(self.records)
        self.assertEqual((addr["token"], addr["epoch"]), (sha(RAW2), 2))
        self.assertFalse(address.is_holder(addr, RAW))

    def test_reopen_refuses_the_closing_holders_own_token_on_either_form(self):
        for legacy in (True, False):
            if os.path.exists(self.path):
                os.remove(self.path)
            if legacy:
                self.legacy_file(state="closed")
            else:
                self.online(RAW, 0)
                inbox.close_address(self.records, RAW, 1)
            with self.assertRaises(address.BadInput):
                address.set_state(self.records, token=RAW, expected_epoch=1, state="online", name="x", reopen=True)


class OlderVersionSeesAHashedFile(TokenHashCase):
    def test_an_older_holder_check_refuses_a_hashed_file(self):
        # the pre-hash check was `presented == stored`: against `sha256:<hex>` no real token matches
        self.online(RAW, 0)
        with open(self.path, encoding="utf-8") as fh:
            on_disk = [l.partition(": ")[2] for l in fh.read().splitlines() if l.startswith("token: ")][0]
        for presented in (RAW, RAW2):  # the older check, read off the raw file text
            self.assertNotEqual(presented, on_disk)


class CliOutput(TokenHashCase):
    def cli(self, *args):
        return subprocess.run([sys.executable, CLI, "address", args[0], "--dir", self.records] + list(args[1:]),
                              capture_output=True, text=True, timeout=30)

    def test_get_prints_no_raw_token_and_holder_still_answers(self):
        proc = self.cli("set", "--token", RAW, "--epoch", "0", "--state", "online", "--name", "orch-01")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn(RAW.encode(), self.file_bytes())
        for extra in ((), ("--token", RAW)):
            out = self.cli("get", *extra)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertNotIn(RAW, out.stdout + out.stderr)
        yes = self.cli("get", "--token", RAW).stdout.splitlines()
        no = self.cli("get", "--token", RAW2).stdout.splitlines()
        self.assertIn("holder: yes", yes)
        self.assertIn("holder: no", no)

    def test_holder_yes_on_a_legacy_file(self):
        self.legacy_file()
        self.assertIn("holder: yes", self.cli("get", "--token", RAW).stdout.splitlines())
        self.assertIn("holder: no", self.cli("get", "--token", RAW2).stdout.splitlines())


class FindSession(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        for name in ("a", "b"):
            folder = os.path.join(self.root, name)
            os.mkdir(folder)
            with open(os.path.join(folder, "ORCHESTRATOR"), "w", encoding="utf-8") as fh:
                fh.write("orch-%s\nstate: online\nsession: S\nepoch: 1\n" % name)

    def test_find_session_ignores_an_address_that_vanishes_after_the_check(self):
        real_read = address.read
        calls = []

        def read(folder):
            calls.append(folder)
            return None if len(calls) == 1 else real_read(folder)

        with mock.patch.object(address, "read", side_effect=read):
            matches, skipped = address.find_session(self.root, "S")
        self.assertEqual(len(calls), 2)
        self.assertEqual(skipped, [])
        self.assertEqual(matches, [(os.path.join(self.root, "b"), "online", "session")])


if __name__ == "__main__":
    unittest.main()
