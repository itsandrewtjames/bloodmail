import hashlib
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = True


def load(name, filename):
    loader = importlib.machinery.SourceFileLoader(name, str(Path(__file__).with_name(filename)))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


discover = load("bloodmail_discover_test", "discover")
google = load("bloodmail_google_test", "google")


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.home = self.base / "home"
        self.home.mkdir()
        self.data = self.base / "data"
        self.data.mkdir(mode=0o700)
        self.env = mock.patch.dict(os.environ, {"HOME": str(self.home), "BLOODMAIL_DIR": str(self.data),
                                                "XDG_CACHE_HOME": str(self.base / "cache"),
                                                "XDG_CONFIG_HOME": str(self.base / "config")})
        self.env.start()
        self.addCleanup(self.env.stop)

    def database(self, path, values):
        path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE properties (card TEXT, name TEXT, value TEXT)")
            db.executemany("INSERT INTO properties VALUES (?, ?, ?)", values)

    def test_address_book_consent_excludes_message_caches(self):
        cache = self.base / "cache/bloodmail-rpc-v1"
        cache.mkdir(parents=True)
        row = dict(replyTo=dict(email="sender@example.org", display="Sender"))
        (cache/"store-test.json").write_text(json.dumps(dict(queries=dict(inbox=dict(summaries=[row])))))
        self.assertEqual(discover.main(["scan", "imap"])["contacts"], [])
        self.assertEqual(discover.main(["suggest"]), [dict(email="sender@example.org", name="Sender")])
        self.assertEqual(discover.main(["read", "imap"])["contacts"], [])

    def test_explicit_scan_is_readonly_scoped_and_removable(self):
        root = self.home / ".thunderbird"
        db = root / "Profiles" / "one" / "abook.sqlite"
        self.database(db, [("1", "DisplayName", "Ada\nLovelace"), ("1", "PrimaryEmail", "ada@example.org"),
                           ("1", "SecondEmail", "ada@work.example.org"), ("2", "PrimaryEmail", "bad\n@example.org")])
        before = hashlib.sha256(db.read_bytes()).digest()
        with mock.patch.object(discover, "scan", side_effect=AssertionError("unexpected scan")):
            self.assertFalse(discover.main(["read", "gmail:first@example.org"])["enabled"])
        first = discover.main(["scan", "gmail:first@example.org"])
        self.assertEqual(len(first["contacts"]), 2)
        self.assertEqual(first["contacts"][0]["name"], "AdaLovelace")
        self.assertFalse(discover.main(["read", "imap:aaaaaaaaaaaaaaaa"])["enabled"])
        discover.main(["scan", "imap:aaaaaaaaaaaaaaaa"])
        discover.main(["forget", "gmail:first@example.org"])
        self.assertFalse(discover.main(["read", "gmail:first@example.org"])["enabled"])
        self.assertTrue(discover.main(["read", "imap:aaaaaaaaaaaaaaaa"])["enabled"])
        self.assertEqual(hashlib.sha256(db.read_bytes()).digest(), before)
        self.assertEqual(sorted(p.name for p in db.parent.iterdir()), ["abook.sqlite"])
        self.assertEqual((self.data / "local-contacts.json").stat().st_mode & 0o077, 0)

    def test_symlink_and_outside_profile_are_not_read(self):
        root = self.home / ".betterbird"
        root.mkdir()
        outside = self.base / "outside" / "abook.sqlite"
        self.database(outside, [("1", "PrimaryEmail", "secret@example.org")])
        (root / "profiles.ini").write_text(f"[Profile0]\nIsRelative=0\nPath={outside.parent}\n")
        (root / "linked").symlink_to(outside.parent, target_is_directory=True)
        inside = root / "safe"
        inside.mkdir()
        (inside / "abook.sqlite").symlink_to(outside)
        self.assertEqual(discover.main(["scan", "imap"])["contacts"], [])

    def test_omamail_address_files_are_deduplicated_and_private(self):
        config = self.base / "config" / "omamail"
        config.mkdir(parents=True)
        (config / "contacts.json").write_text(json.dumps({"Ada": "ada@example.org", "lee@example.org": "Lee"}))
        (config / "contacts.vcf").write_text("BEGIN:VCARD\nFN:Ada\nEMAIL:ada@example.org\nEND:VCARD\n"
                                            "BEGIN:VCARD\nFN:Zoe\nEMAIL:zoe@example.org\nEND:VCARD\n")
        result = discover.main(["scan", "imap"])
        self.assertEqual([p["email"] for p in result["contacts"]], ["ada@example.org", "lee@example.org", "zoe@example.org"])
        self.assertFalse(discover.main(["read", "gmail:other@example.org"])["enabled"])

    def test_google_revocation_fences_late_results_and_preserves_other_account(self):
        first, second = "first@example.org", "second@example.org"
        old = google.grant(first)["nonce"]
        other = google.grant(second)["nonce"]
        google.forget(first)
        result = {"contacts": [{"email": "ada@example.org", "name": "Ada"}]}
        self.assertFalse(google.finish(first, old, result, "", True)["enabled"])
        self.assertTrue(google.finish(second, other, result, "", True)["enabled"])
        failed = google.finish(second, other, None, "contacts_unavailable", False)
        self.assertTrue(failed["enabled"])
        self.assertEqual(failed["contacts"][0]["email"], "ada@example.org")
        self.assertFalse(google.read(first)["enabled"])
        with mock.patch.object(google, "run_child", side_effect=AssertionError("unexpected provider call")):
            self.assertFalse(google.perform("refresh", first, old, "123")["enabled"])


if __name__ == "__main__":
    unittest.main()
