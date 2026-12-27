import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


HERE = Path(__file__).resolve().parent


def private_json(path, value):
    path.write_text(json.dumps(value))
    path.chmod(0o600)


class AccountRegistryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.build.cleanup)
        root = Path(cls.build.name)
        for source in HERE.glob("*.blood"):
            if source.is_file():
                shutil.copy2(source, root / source.name)
        subprocess.run(["blood", "build", "mailcli.main", "-o", "bloodmail-cli"],
                       cwd=root, check=True, capture_output=True)
        cls.binary = root / "bloodmail-cli"

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.mail = self.root / "mail"
        self.gmail = self.root / "gmail"
        self.mail.mkdir(mode=0o700)
        self.gmail.mkdir(mode=0o700)
        self.env = {
            "BLOODMAIL_DIR": str(self.mail), "BLOODMAIL_GMAIL_DIR": str(self.gmail),
            "HOME": str(self.root), "XDG_DATA_HOME": str(self.root),
            "PATH": "", "LD_LIBRARY_PATH": os.environ.get("LD_LIBRARY_PATH", ""),
        }
        self.imap = "imap:0123456789abcdef"
        self.graph = "graph:abcdef0123456789"
        private_json(self.mail / (self.imap + ".profile"),
                     {"fromAddress": "same@example.org", "user": "private-user"})
        private_json(self.mail / (self.graph + ".profile"),
                     {"account": "same@example.org", "client": "private-client"})
        private_json(self.mail / "jmap.profile", {"user": "off@example.org", "disabled": True})
        private_json(self.gmail / "account-me@example.org.json",
                     {"email": "me@example.org", "refresh_token": "private-token"})
        private_json(self.mail / "mail.json", {"messages": [
            {"id": "m1", "account": self.imap, "sender": "Ada", "subject": "IMAP",
             "body": "Hello", "folder": "Inbox"},
            {"id": "m1", "account": "jmap", "sender": "Other", "subject": "Old",
             "body": "Disabled", "folder": "Inbox"},
        ]})
        (self.mail / "mail.json.lock").touch(mode=0o600)
        private_json(self.mail / "mail.json.settings", {"selectedAccount": self.imap})

    def cli(self, *args, ok=True, body=""):
        result = subprocess.run([self.binary, *args], input=body, text=True,
                                capture_output=True, env=self.env, timeout=10)
        self.assertEqual(result.returncode == 0, ok, (result.stdout, result.stderr))
        return json.loads(result.stdout)

    def test_registry_includes_empty_accounts_and_excludes_disabled(self):
        result = self.cli("accounts", "list", "--json")
        self.assertEqual(result["source"], "registry")
        self.assertEqual(result["activeId"], self.imap)
        self.assertEqual({row["id"] for row in result["accounts"]},
                         {self.imap, self.graph, "gmail:me@example.org"})
        self.assertNotIn("private-", json.dumps(result))

    def test_registry_listing_does_not_require_a_readable_mail_cache(self):
        (self.mail / "mail.json").unlink()
        (self.mail / "mail.json.lock").unlink()
        (self.mail / "mail.json").mkdir()
        result = self.cli("accounts", "list", "--json")
        self.assertEqual(result["activeId"], self.imap)
        self.assertEqual(len(result["accounts"]), 3)

    def test_active_and_provider_qualified_aliases_are_unambiguous(self):
        self.assertEqual(self.cli("list", "--json")["accountId"], self.imap)
        self.assertEqual(self.cli("list", "--account=m365:same@example.org", "--json")["accountId"], self.graph)
        self.assertEqual(self.cli("list", "--account=imap:same@example.org", "--json")["accountId"], self.imap)
        self.assertEqual(self.cli("list", "--account", "same@example.org", "--json", ok=False)["error"]["code"],
                         "account_missing_or_ambiguous")
        self.assertEqual(self.cli("list", "--account", "jmap", "--json", ok=False)["error"]["code"],
                         "account_missing_or_ambiguous")
        public = self.cli("--structured", "accounts", "list", "--json")
        self.assertEqual(public["activeId"], "imap:same@example.org")
        self.assertEqual({row["id"] for row in public["accounts"]},
                         {"imap:same@example.org", "m365:same@example.org", "me@example.org"})

    def test_flags_accept_equals_and_end_of_options(self):
        self.assertEqual(self.cli("list", "--account=" + self.imap, "--limit=1", "--json")["accountId"], self.imap)
        self.assertEqual(self.cli("list", "--account=" + self.imap, "--query=--literal", "--json")["messages"], [])
        self.assertEqual(self.cli("read", "--account=" + self.imap, "--json", "--", "m1")["message"]["id"], "m1")
        self.assertEqual(self.cli("list", "--limit=1", "--limit=2", "--json", ok=False)["error"]["code"],
                         "invalid_arguments")
        self.assertEqual(self.cli("--structured", "accounts", "list", "--account", self.imap, "--json", ok=False)["error"]["code"],
                         "invalid_arguments")

    def test_untrusted_profiles_fail_closed(self):
        path = self.mail / (self.imap + ".profile")
        path.chmod(0o644)
        self.assertEqual(self.cli("accounts", "list", "--json", ok=False)["error"]["code"], "accounts_unavailable")
        path.chmod(0o600)
        path.unlink()
        path.symlink_to(self.gmail / "account-me@example.org.json")
        self.assertEqual(self.cli("accounts", "list", "--json", ok=False)["error"]["code"], "accounts_unavailable")

    def test_custom_cache_does_not_select_desktop_accounts(self):
        other = self.root / "other.json"
        private_json(other, {"messages": [{"id": "other", "account": "imap", "sender": "A",
                                          "subject": "B", "body": "C", "folder": "Inbox"}]})
        Path(str(other) + ".lock").touch(mode=0o600)
        result = self.cli("accounts", "list", "--cache", str(other), "--json")
        self.assertEqual(result["source"], "cache")
        self.assertEqual(result["activeId"], "imap")
        self.assertEqual([row["id"] for row in result["accounts"]], ["imap"])


if __name__ == "__main__":
    unittest.main()
