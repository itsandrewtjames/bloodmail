import fcntl
import json
import os
import shutil
import subprocess
import sys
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
        self.base = Path(self.temp.name)
        self.root = self.base / "bloodmail"
        self.root.mkdir(mode=0o700)
        self.extra_env = {}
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

    def cli(self, *args, ok=True, data=""):
        env = {"BLOODMAIL_DIR": str(self.root), "XDG_DATA_HOME": str(self.base), "PATH": "",
               "LD_LIBRARY_PATH": os.environ.get("LD_LIBRARY_PATH", ""), **self.extra_env}
        result = subprocess.run([str(self.binary), *args], env=env, text=True, input=data,
                                capture_output=True, timeout=10)
        self.assertEqual(result.returncode == 0, ok, (result.stdout, result.stderr))
        return result

    def data(self, *args, data=""):
        return json.loads(self.cli(*args, "--json", data=data).stdout)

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
        self.assertTrue(self.data("info")["confirmationRequired"])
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

    def fake_worker(self, mode="all"):
        app = self.base / "app"
        app.mkdir(exist_ok=True)
        worker = app / "worker"
        worker.write_text("#!" + sys.executable + "\n" + """import json, os, sys
from pathlib import Path
token, operation, account = sys.argv[1:]
assert token.isdigit() and operation in ("batch", "send")
base = Path(os.environ["BLOODMAIL_DIR"])
job = base / ("job-" + token)
request = json.loads(Path(str(job) + ".request").read_text())
(base / "worker-log").write_text(json.dumps({"account": account, "argv": sys.argv[1:], "request": request}))
mode = os.environ["FAKE_MODE"]
if mode == "lost":
    sys.exit(1)
if operation == "send":
    receipt = {} if mode == "empty" else {"messages": ["invalid"]} if mode == "invalid" else {"messages": []}
    Path(str(job) + ".ready").write_text(json.dumps(receipt))
    sys.exit(0)
indexes = list(range(len(request["items"])))
if mode == "partial":
    indexes = indexes[:1]
if mode == "invalid":
    indexes = [999]
receipt = {} if mode == "empty" else {"indexes": indexes}
Path(str(job) + ".ready").write_text(json.dumps(receipt))
""")
        worker.chmod(0o755)
        tools = self.base / "tools"
        tools.mkdir(exist_ok=True)
        jq = shutil.which("jq")
        self.assertIsNotNone(jq)
        (tools / "jq").symlink_to(jq)
        self.extra_env.update(BLOODMAIL_ROOT=str(app), PATH=str(tools), FAKE_MODE=mode)

    def test_actions_preview_without_worker_or_writes(self):
        before = self.cache.read_bytes()
        result = self.data("archive", "m1", "--account", "me@example.org")
        self.assertFalse(result["executed"])
        self.assertEqual(result["plannedIds"], ["m1"])
        self.assertEqual(self.cache.read_bytes(), before)
        self.assertFalse((self.root / "worker-log").exists())
        result = self.data("mark", "star", "m1", "--account", "me@example.org")
        self.assertEqual(result["skippedIds"], ["m1"])
        self.assertEqual(result["plannedIds"], [])
        self.cli("mark", "bad", "m1", "--json", ok=False)
        self.cli("trash", "m1", "missing", "--account", "me@example.org", "--confirm", "--json", ok=False)
        self.cli("send", "--confirm", "--json", ok=False)
        self.cli("list", "--confirm", "--json", ok=False)
        self.assertEqual(self.cache.read_bytes(), before)

    def test_confirmed_actions_apply_only_acknowledged_indexes(self):
        self.fake_worker("partial")
        data = json.loads(self.cache.read_text())
        data["futureMetadata"] = {"keep": True}
        data["messages"][0]["extra"] = "preserved"
        self.cache.write_text(json.dumps(data))
        result = json.loads(self.cli("trash", "m1", "m2", "--account", "me@example.org",
                                     "--confirm", "--json", ok=False).stdout)
        self.assertTrue(result["executed"])
        self.assertFalse(result["pending"])
        self.assertEqual(result["succeededIds"], ["m1"])
        self.assertEqual(result["failedIds"], ["m2"])
        updated = json.loads(self.cache.read_text())
        self.assertEqual(updated["futureMetadata"], {"keep": True})
        self.assertEqual(updated["messages"][0]["extra"], "preserved")
        self.assertEqual(updated["messages"][0]["folder"], "Trash")
        self.assertEqual(updated["messages"][1]["folder"], "Archive")
        self.assertEqual(updated["messages"][3]["folder"], "Inbox")
        self.assertEqual(updated["batch"]["items"], [])
        self.assertEqual(updated["batchToken"], "")
        self.assertEqual(updated["reverse"]["items"][0]["verb"], "restore")
        log = json.loads((self.root / "worker-log").read_text())
        self.assertEqual(log["account"], "gmail:me@example.org")
        self.assertEqual([c["id"] for c in log["request"]["items"]], ["m1", "m2"])
        self.assertEqual(list(self.root.glob("job-*")), [])

    def test_confirmed_mark_archive_spam_follow_native_cache_rules(self):
        self.fake_worker()
        self.data("mark", "unread", "m2", "--account", "me@example.org", "--confirm")
        self.assertTrue(json.loads(self.cache.read_text())["messages"][1]["unread"])
        self.data("archive", "m1", "--account", "me@example.org", "--confirm")
        self.assertEqual(json.loads(self.cache.read_text())["messages"][0]["folder"], "Archive")
        self.data("spam", "m2", "--account", "me@example.org", "--confirm")
        self.assertEqual(json.loads(self.cache.read_text())["messages"][1]["folder"], "Spam")
        self.data("mark", "unstar", "m1", "--account", "me@example.org", "--confirm")
        self.assertFalse(json.loads(self.cache.read_text())["messages"][0]["starred"])

    def test_unconfirmed_and_invalid_receipts_leave_recoverable_batch(self):
        self.fake_worker("lost")
        result = json.loads(self.cli("archive", "m1", "--account", "me@example.org",
                                     "--confirm", "--json", ok=False).stdout)
        self.assertTrue(result["pending"])
        stored = json.loads(self.cache.read_text())
        self.assertTrue(stored["batchToken"])
        self.assertEqual(stored["batch"]["items"][0]["id"], "m1")
        self.assertEqual(stored["messages"][0]["folder"], "Inbox")
        self.extra_env["FAKE_MODE"] = "invalid"
        again = self.cli("trash", "m2", "--account", "me@example.org", "--confirm", "--json", ok=False)
        self.assertEqual(json.loads(again.stdout)["error"]["code"], "mail_batch_pending")

    def test_confirmed_change_preserves_large_cached_bodies(self):
        self.fake_worker()
        data = json.loads(self.cache.read_text())
        data["messages"][0]["body"] = "x" * 2_000_000
        self.cache.write_text(json.dumps(data))
        self.data("mark", "read", "m1", "--account", "me@example.org", "--confirm")
        updated = json.loads(self.cache.read_text())["messages"][0]
        self.assertEqual(len(updated["body"]), 2_000_000)
        self.assertFalse(updated["unread"])

    def test_invalid_worker_receipts_never_change_cached_messages(self):
        self.fake_worker("empty")
        result = json.loads(self.cli("archive", "m1", "--account", "me@example.org",
                                     "--confirm", "--json", ok=False).stdout)
        self.assertTrue(result["pending"])
        stored = json.loads(self.cache.read_text())
        self.assertEqual(stored["messages"][0]["folder"], "Inbox")
        self.assertEqual(stored["batch"]["items"][0]["id"], "m1")

    def test_missing_worker_does_not_create_a_batch(self):
        before = self.cache.read_bytes()
        self.extra_env["BLOODMAIL_ROOT"] = str(self.base / "missing")
        result = self.cli("archive", "m1", "--account", "me@example.org", "--confirm", "--json", ok=False)
        self.assertEqual(json.loads(result.stdout)["error"]["code"], "worker_unavailable")
        self.assertEqual(self.cache.read_bytes(), before)

    def test_confirmed_actions_require_default_private_unlocked_cache(self):
        self.fake_worker()
        self.cli("trash", "m1", "--account", "me@example.org", "--cache", str(self.cache),
                 "--confirm", "--json", ok=False)
        with self.lock.open("r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.cli("trash", "m1", "--account", "me@example.org", "--confirm", "--json", ok=False)
        self.root.chmod(0o755)
        self.cli("trash", "m1", "--account", "me@example.org", "--confirm", "--json", ok=False)
        self.assertFalse((self.root / "worker-log").exists())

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
