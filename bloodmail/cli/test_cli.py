import fcntl
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


class MailCliTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build_dir = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.build_dir.cleanup)
        root = Path(cls.build_dir.name)
        source = Path(__file__).resolve().parent
        for name in ("package.blood", "mailcli.blood"):
            shutil.copy2(source / name, root / name)
        subprocess.run(["blood", "build", "mailcli.main", "-o", "bloodmail-cli"], cwd=root, check=True)
        cls.binary = root / "bloodmail-cli"

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cache = self.root / "mail.json"
        self.lock = self.root / "mail.json.lock"
        self.messages = [
            {"id": "m1", "sender": "Ada <ada@example.org>", "subject": "Budget",
             "body": "Budget details\nSecond line", "account": "gmail:me@example.org",
             "folder": "Inbox", "date": "2026-12-20 12:00", "unread": True, "starred": True},
            {"id": "m2", "sender": "Grace <grace@example.org>", "subject": "Report",
             "body": "Quarterly budget", "account": "gmail:me@example.org",
             "folder": "Archive", "date": "2026-12-19 12:00", "unread": False},
            {"id": "m3", "sender": "Spam", "subject": "Budget spam", "body": "Budget",
             "account": "gmail:me@example.org", "folder": "Spam", "date": "2026-12-18 12:00"},
            {"id": "m1", "sender": "Other", "subject": "Other account", "body": "Private",
             "account": "imap", "folder": "Inbox", "date": "2026-12-21 12:00"},
        ]
        self.write_cache()

    def write_cache(self):
        self.cache.write_text(json.dumps({"messages": self.messages}))
        self.lock.touch(exist_ok=True)

    def cli(self, *args, ok=True):
        env = {"BLOODMAIL_DIR": str(self.root), "PATH": "",
               "LD_LIBRARY_PATH": os.environ.get("LD_LIBRARY_PATH", "")}
        result = subprocess.run([str(self.binary), *args], env=env, text=True,
                                capture_output=True, timeout=10)
        self.assertEqual(result.returncode == 0, ok, (result.stdout, result.stderr))
        return result

    def data(self, *args):
        return json.loads(self.cli(*args, "--json").stdout)

    def test_accounts_and_mailboxes_are_local(self):
        accounts = self.data("accounts", "list")
        self.assertEqual(accounts["source"], "cache")
        self.assertIsNone(accounts["activeId"])
        self.assertEqual([a["id"] for a in accounts["accounts"]], ["gmail:me@example.org", "imap"])
        self.assertEqual(accounts["accounts"][0]["email"], "me@example.org")
        boxes = self.data("mailboxes", "list")
        self.assertEqual([box["id"] for box in boxes],
                         ["inbox", "unread", "starred", "sent", "drafts", "archive", "spam", "trash"])
        self.assertEqual(self.cli("--version").stdout.strip(), "bloodmail-cli 0.1.0")
        self.assertEqual(self.data("version"), {"version": "0.1.0"})
        self.assertTrue(self.data("info")["readOnly"])
        self.assertEqual([p["id"] for p in self.data("providers", "list")],
                         ["gmail", "outlook", "m365", "hey", "jmap", "imap"])
        self.cli("list", "--json", ok=False)

    def test_list_search_read_and_account_isolation(self):
        args = ("--account", "me@example.org")
        page = self.data("list", *args)
        self.assertEqual([m["id"] for m in page["messages"]], ["m1"])
        self.assertTrue(page["messages"][0]["unread"])
        self.assertEqual(page["messages"][0]["from"]["email"], "ada@example.org")
        self.assertEqual([m["id"] for m in self.data("list", *args, "--mailbox", "archive")["messages"]], ["m2"])
        self.assertEqual([m["id"] for m in self.data("search", "budget", *args)["messages"]], ["m1", "m2"])
        self.assertEqual([m["id"] for m in self.data("search", "in:spam budget", *args)["messages"]], ["m3"])
        self.assertEqual(self.data("read", "m1", *args)["message"]["nativeContent"]["body"]["text"],
                         "Budget details\nSecond line")
        self.assertEqual(self.data("show", "m1", "--account", "imap")["message"]["nativeContent"]["body"]["text"], "Private")
        self.cli("read", "m2", "--account", "imap", "--json", ok=False)
        self.assertTrue(json.loads(self.cache.read_text())["messages"][0]["unread"])

    def test_paging_rejects_changed_cache_or_query(self):
        args = ("--account", "me@example.org", "--query", "budget", "--limit", "1")
        first = self.data("list", *args)
        self.assertEqual(first["estimate"], 2)
        token = first["nextPageToken"]
        self.assertTrue(token)
        second = self.data("list", *args, "--page-token", token)
        self.assertEqual([m["id"] for m in second["messages"]], ["m2"])
        self.assertEqual(second["nextPageToken"], "")
        self.cli("list", "--account", "me@example.org", "--query", "report",
                 "--page-token", token, "--json", ok=False)
        self.messages[0]["subject"] = "Changed"
        self.write_cache()
        self.cli("list", *args, "--page-token", token, "--json", ok=False)

    def test_exclusive_lock_blocks_read_without_writes(self):
        before = self.cache.read_bytes()
        with self.lock.open("r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.cli("accounts", "list", "--json", ok=False)
            self.assertEqual(json.loads(result.stdout)["error"]["code"], "cache_busy_or_unavailable")
        self.assertEqual(self.cache.read_bytes(), before)
        self.data("accounts", "list")

    def test_missing_or_symlink_lock_and_cache_are_refused(self):
        self.lock.unlink()
        self.cli("accounts", "list", "--json", ok=False)
        self.lock.symlink_to(self.cache)
        self.cli("accounts", "list", "--json", ok=False)
        self.lock.unlink()
        self.lock.touch()
        target = self.root / "target"
        self.cache.rename(target)
        self.cache.symlink_to(target)
        self.cli("accounts", "list", "--json", ok=False)

    def test_empty_cache_is_not_created_and_bad_cache_is_refused(self):
        empty = self.root / "absent"
        result = self.cli("accounts", "list", "--cache", str(empty), "--json")
        self.assertEqual(json.loads(result.stdout)["accounts"], [])
        self.assertFalse(empty.exists())
        self.assertFalse(Path(str(empty) + ".lock").exists())
        self.cache.write_text("{}")
        self.cli("accounts", "list", "--json", ok=False)

    def test_invalid_commands_and_terminal_controls(self):
        for args in (("send",), ("mark", "read", "m1"), ("list", "--limit", "0"),
                     ("list", "--limit", "101"), ("list", "--mailbox", "bad"), ("search", "")):
            result = self.cli(*args, "--json", ok=False)
            self.assertFalse(json.loads(result.stdout)["ok"])
        self.messages[0]["subject"] = "Bad\u001b[31m\nInjected"
        self.messages[0]["body"] = "Hello\n\u001b[31mWorld"
        self.write_cache()
        listing = self.cli("list", "--account", "me@example.org").stdout
        body = self.cli("read", "m1", "--account", "me@example.org").stdout
        self.assertNotIn("\x1b", listing + body)
        self.assertIn("Hello\n", body)

    def test_explicit_cache_path_and_duplicate_message_refusal(self):
        other = self.root / "alternate"
        self.cache.rename(other)
        self.lock.rename(Path(str(other) + ".lock"))
        page = self.data("list", "--account", "imap", "--cache", str(other))
        self.assertEqual(page["messages"][0]["subject"], "Other account")
        self.messages.append(dict(self.messages[0]))
        other.write_text(json.dumps({"messages": self.messages}))
        self.cli("read", "m1", "--account", "me@example.org", "--cache", str(other), "--json", ok=False)


if __name__ == "__main__":
    unittest.main()
