import fcntl
import base64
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
        for item in source.glob("*.blood"):
            if item.is_file():
                shutil.copy2(item, root / item.name)
        subprocess.run(["blood", "build", "mailcli.main", "-o", "bloodmail-cli"], cwd=root, check=True)
        # Keep the standalone CLI build outside the parser workspace.
        (root / "package.blood").rename(root / "cli-package.txt")
        imap = root / "imap"
        imap.mkdir()
        (root / "codecs").mkdir()
        for path in (source.parent / "codecs").glob("*.blood"):
            if path.is_file():
                shutil.copy2(path, root / "codecs" / path.name)
        (root / "workspace.blood").write_text(
            'Workspace {members:["imap","codecs"],toolchain:"0.0.19"}\n'
        )
        for path in (source.parent / "imap").glob("*.blood"):
            if path.is_file():
                shutil.copy2(path, imap / path.name)
        shutil.copy2(source.parent / "imap" / "transport.c", imap / "transport.c")
        subprocess.run(["blood", "build", "bloodmail_imap.main", "-o", "bloodmail-imap"], cwd=imap, check=True)
        cls.binary = root / "bloodmail-cli"
        cls.parser_root = root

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

    def test_message_parse_preserves_mime_tree_without_cache_or_worker(self):
        self.fake_worker()
        self.extra_env["BLOODMAIL_ROOT"] = str(self.parser_root)
        raw = ("From: Ada <ada@example.test>\r\nSubject: =?UTF-8?Q?Hello?=\r\n\tworld\r\n"
               "Content-Type: multipart/mixed; boundary=x\r\n\r\n"
               "--x\r\nContent-Type: multipart/alternative; boundary=y\r\n\r\n"
               "--y\r\nContent-Type: text/plain; charset=iso-8859-1\r\n"
               "Content-Transfer-Encoding: quoted-printable\r\n\r\ncaf=E9\r\n"
               "--y\r\nContent-Type: text/html\r\n\r\n<p>Hello</p>\r\n--y--\r\n"
               "--x\r\nContent-Type: application/octet-stream\r\n"
               "Content-Disposition: attachment; filename*=UTF-8''%E6%8A%A5%E5%91%8A.bin\r\n"
               "Content-Transfer-Encoding: base64\r\n\r\nAP+A\r\n--x--\r\n")
        before = self.cache.read_bytes()
        parsed = self.data("--structured", "message", "parse", data=raw)
        self.assertEqual(parsed, self.data("message", "parse", data=raw))
        self.assertEqual(parsed["mimeType"], "multipart/mixed")
        self.assertEqual(parsed["headers"][1], {"name": "Subject", "value": "=?UTF-8?Q?Hello?= world"})
        alternative, attachment = parsed["parts"]
        plain, html = alternative["parts"]
        def body(part):
            encoded = part["body"]["data"]
            return base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
        self.assertEqual((plain["partId"], body(plain), plain["body"]["size"]), ("1.1", b"caf\xe9", 4))
        self.assertEqual((html["partId"], body(html)), ("1.2", b"<p>Hello</p>"))
        self.assertEqual((attachment["filename"], attachment["body"]["attachmentId"], body(attachment)),
                         ("报告.bin", "part:2", b"\x00\xff\x80"))
        self.assertEqual(self.cache.read_bytes(), before)
        self.assertFalse((self.root / "worker-log").exists())

    def test_message_parse_recovery_errors_and_limits(self):
        self.extra_env["BLOODMAIL_ROOT"] = str(self.parser_root)
        parsed = self.data("message", "parse", data="Content-Type: multipart/alternative; boundary=missing\r\n\r\n<html>hello</html>")
        self.assertEqual(parsed["mimeType"], "text/html")
        self.assertEqual(parsed["body"]["data"], "PGh0bWw-aGVsbG88L2h0bWw-")
        self.assertEqual(self.data("message", "parse", data="\r\nHello")["body"]["data"], "SGVsbG8")
        for raw, code in (("Content-Transfer-Encoding: base64\r\n\r\n%%%", "invalid_transfer_encoding"),
                          ("not a header\r\n\r\nbody", "invalid_message"),
                          ("x" * (16 * 1024 * 1024 + 1), "message_too_large")):
            with self.subTest(code=code):
                result = self.cli("message", "parse", "--json", data=raw, ok=False)
                self.assertEqual(json.loads(result.stdout)["error"]["code"], code)
        del self.extra_env["BLOODMAIL_ROOT"]
        result = self.cli("message", "parse", "--json", data="\r\nHello", ok=False)
        self.assertEqual(json.loads(result.stdout)["error"]["code"], "mime_parser_unavailable")

    def test_message_parse_preserves_legacy_and_utf8_header_values(self):
        env = {"BLOODMAIL_ROOT": str(self.parser_root), "BLOODMAIL_DIR": str(self.base / "absent"),
               "LD_LIBRARY_PATH": os.environ.get("LD_LIBRARY_PATH", ""), "PATH": ""}
        raw = ("From: José <jose@example.test>\r\n".encode() + b"Subject: caf\xe9\r\n"
               b"Content-Type: application/octet-stream\r\n\r\n\x00\xff\x80")
        result = subprocess.run([str(self.binary), "message", "parse", "--json"], input=raw,
                                capture_output=True, env=env, check=True, timeout=10)
        parsed = json.loads(result.stdout)
        self.assertEqual(parsed["headers"][0]["value"], "José <jose@example.test>")
        self.assertEqual(parsed["headers"][1]["value"], "café")
        self.assertEqual(parsed["body"], {"size": 3, "data": "AP-A"})
        self.assertFalse((self.base / "absent").exists())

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

    def test_chronology_uses_received_instants_and_stable_pages_for_each_provider(self):
        accounts = ("gmail:me@example.org", "graph:one", "jmap:two", "imap:three",
                    "outlook:four", "hey")
        self.messages = []
        for account in accounts:
            for ident, date, received in (
                ("unknown", "Unknown", ""),
                ("older", "2026-12-25 01:50", "2026-12-25T01:50:00+04:00"),
                ("newer", "2026-12-24 23:10", "2026-12-24T23:10:00.987Z"),
                ("tie", "Thu, 24 Dec 2026 18:10:00 -0500", ""),
                ("latest", "2026-12-24 23:10", "2026-12-24T23:10:00.988Z"),
            ):
                if account.startswith("gmail:") and ident == "newer":
                    received = "1798153800987"
                self.messages.append({"id": ident, "account": account, "sender": "Ada", "subject": "Test",
                                      "body": "", "folder": "Inbox", "date": date, "receivedAt": received})
        self.write_cache()
        for account in accounts:
            with self.subTest(account=account):
                args = ("list", "--account", account, "--limit", "2")
                ids = []
                token = ""
                while True:
                    page = self.data(*args, *(("--page-token", token) if token else ()))
                    ids.extend(row["id"] for row in page["messages"])
                    token = page["nextPageToken"]
                    if not token:
                        break
                self.assertEqual(ids, ["latest", "newer", "tie", "older", "unknown"])

    def test_pending_drafts_precede_remote_drafts_and_unknown_dates(self):
        self.messages = [
            {"id": ident, "account": "imap", "sender": "Ada", "subject": "Draft", "body": "",
             "folder": "Drafts", "date": date, **extra}
            for ident, date, extra in (
                ("unknown", "Draft", {}),
                ("remote", "2026-12-24T23:00:00Z", {}),
                ("local-1", "Draft", {}),
                ("queued", "Sent", {"sendToken": "1"}),
                ("edited", "Draft", {"localEdits": True}),
            )
        ]
        self.write_cache()
        rows = self.data("list", "--account", "imap", "--mailbox", "drafts")["messages"]
        self.assertEqual([row["id"] for row in rows], ["local-1", "queued", "edited", "remote", "unknown"])

    def test_direction_matches_ui(self):
        source = Path(__file__).resolve().parent
        ui = (source.parent / "text_direction.blood").read_text().split('\ntest "', 1)[0]
        cli = (source / "direction.blood").read_text()
        self.assertEqual(cli.strip(), ui.replace("namespace bloodmail", "namespace mailcli", 1).strip())

    def test_timestamp_parser_matches_ui(self):
        source = Path(__file__).resolve().parent
        ui = (source.parent / "chronology.blood").read_text()
        cli = (source / "chronology.blood").read_text()
        ui_parser = ui[ui.index("struct ChronoStamp"):ui.index("fn chronological_letter_stamp")]
        cli_parser = cli[cli.index("struct ChronoStamp"):cli.index("fn chronological_message_stamp")]
        self.assertEqual(cli_parser.strip(), ui_parser.strip(), "Keep the CLI and UI timestamp parsers in sync")

    def test_structured_provider_discovery_reports_capabilities(self):
        providers = self.data("--structured", "providers", "list")
        self.assertEqual([row["id"] for row in providers], ["gmail", "outlook", "m365", "hey", "jmap", "imap"])
        by_id = {row["id"]: row for row in providers}
        flags = {"labels", "move", "threads", "conversations", "archive", "spam", "star", "batch",
                 "web", "webBox", "search", "manageLabels", "send"}
        for row in providers:
            self.assertEqual(set(row), {"id", "name", "summary", "auth", "capabilities"})
            self.assertEqual(set(row["capabilities"]), flags)
            self.assertTrue(row["capabilities"]["search"])
        self.assertTrue(by_id["gmail"]["capabilities"]["move"])
        self.assertFalse(by_id["hey"]["capabilities"]["archive"])
        self.assertFalse(by_id["m365"]["capabilities"]["spam"])
        self.assertEqual(by_id["imap"]["auth"], "password")
        self.assertEqual(set(self.data("providers", "list")[0]), {"id", "name"})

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
(base / "worker-log").write_text(json.dumps({"account": account, "argv": sys.argv[1:], "request": request,
                                            "heyAccount": os.environ.get("BLOODMAIL_CLI_HEY_ACCOUNT")}))
mode = os.environ["FAKE_MODE"]
if mode == "lost":
    sys.exit(1)
if operation == "send":
    cache = json.loads((base / "mail.json").read_text())
    staged = [m for m in cache["messages"] if m.get("sendToken") == token]
    assert len(staged) == 1 and staged[0]["folder"] == "Drafts"
    assert staged[0]["account"] == account and staged[0]["body"] == request["body"]
    assert Path(str(job) + ".request").stat().st_mode & 0o077 == 0
    receipt = {} if mode == "empty" else {"messages": ["invalid"]} if mode == "invalid" else {"messages": []}
    Path(str(job) + ".ready").write_text(json.dumps(receipt))
    sys.exit(0)
indexes = list(range(len(request["items"])))
if mode == "partial":
    indexes = indexes[:1]
if mode == "invalid":
    indexes = [999]
if mode in ("refused", "uncertain"):
    indexes = indexes[1:]
receipt = {"indexes": indexes}
moves = []
for index in indexes:
    if index >= len(request["items"]):
        continue
    item = request["items"][index]
    if item["account"].split(":")[0] in ("imap", "outlook") and item["verb"] in ("archive", "trash", "restore"):
        folder = {"archive": "Archive", "trash": "Trash", "restore": "Inbox"}[item["verb"]]
        new_id = "55." + str(99 + index) + ":" + folder
        moves.append({"index": index, "id": "" if mode == "noid" else "bad" if mode == "badid" else new_id})
if mode != "missingmove":
    receipt["moves"] = moves
if mode == "uncertain":
    receipt["uncertain"] = [0]
if mode == "empty":
    receipt = {}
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

    def test_imap_moves_reconcile_uid_and_isolate_other_accounts(self):
        self.messages.extend([
            {"id": "42.7:Inbox", "account": "imap:0123456789abcdef", "folder": "Inbox", "body": "move", "sender": "Ada", "subject": "Test"},
            {"id": "42.7:Inbox", "account": "outlook:0123456789abcdef", "folder": "Inbox", "body": "other", "sender": "Ada", "subject": "Test"},
        ])
        self.write_cache()
        self.fake_worker()
        result = self.data("archive", "42.7:Inbox", "--account", "imap:0123456789abcdef", "--confirm")
        self.assertEqual(result["succeededIds"], ["42.7:Inbox"])
        self.assertEqual(result["refreshRequiredIds"], [])
        messages = json.loads(self.cache.read_text())["messages"]
        self.assertEqual((messages[-2]["id"], messages[-2]["folder"]), ("55.99:Archive", "Archive"))
        self.assertEqual((messages[-1]["id"], messages[-1]["folder"]), ("42.7:Inbox", "Inbox"))
        self.assertEqual(json.loads(self.cache.read_text())["reverse"]["items"], [])
        self.data("read", "55.99:Archive", "--account", "imap:0123456789abcdef")
        self.cli("read", "42.7:Inbox", "--account", "imap:0123456789abcdef", "--json", ok=False)

    def test_imap_move_without_uid_evicts_and_invalid_receipts_stay_pending(self):
        self.messages.append({"id": "42.7:Inbox", "account": "imap", "folder": "Inbox", "sender": "Ada", "subject": "Test", "body": "Test"})
        self.write_cache()
        self.fake_worker("noid")
        result = self.data("trash", "42.7:Inbox", "--account", "imap", "--confirm")
        self.assertEqual(result["refreshRequiredIds"], ["42.7:Inbox"])
        self.assertFalse(any(m["id"] == "42.7:Inbox" for m in json.loads(self.cache.read_text())["messages"]))
        for mode in ("badid", "missingmove"):
            with self.subTest(mode=mode):
                self.write_cache()
                self.extra_env["FAKE_MODE"] = mode
                result = json.loads(self.cli("archive", "42.7:Inbox", "--account", "imap", "--confirm", "--json", ok=False).stdout)
                self.assertTrue(result["pending"])
                cache = json.loads(self.cache.read_text())
                self.assertTrue(cache["batchToken"])
                self.assertEqual(cache["messages"][-1]["folder"], "Inbox")

    def test_imap_refusal_preserves_cache_but_uncertain_move_evicts(self):
        self.messages.append({"id": "42.7:Inbox", "account": "imap", "folder": "Inbox",
                              "sender": "Ada", "subject": "Test", "body": "Test"})
        self.write_cache()
        self.fake_worker("refused")
        result = json.loads(self.cli("archive", "42.7:Inbox", "--account", "imap",
                                     "--confirm", "--json", ok=False).stdout)
        self.assertEqual(result["failedIds"], ["42.7:Inbox"])
        self.assertEqual(result["refreshRequiredIds"], [])
        self.assertEqual(json.loads(self.cache.read_text())["messages"][-1]["id"], "42.7:Inbox")
        self.extra_env["FAKE_MODE"] = "uncertain"
        result = json.loads(self.cli("archive", "42.7:Inbox", "--account", "imap",
                                     "--confirm", "--json", ok=False).stdout)
        self.assertEqual(result["refreshRequiredIds"], ["42.7:Inbox"])
        self.assertFalse(any(m["id"] == "42.7:Inbox" for m in json.loads(self.cache.read_text())["messages"]))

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
        self.assertGreater(updated["readUntil"], 0)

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

    def test_send_previews_stdin_without_writes_or_worker(self):
        self.fake_worker()
        attachment = self.base / "report.txt"
        attachment.write_text("synthetic file")
        before = self.cache.read_bytes()
        result = self.data("send", "--account", "me@example.org", "--to", "Ada@example.org",
                           "--to", "ada@example.org", "--cc", "cc@example.org",
                           "--bcc", "hidden@example.org", "--subject", "Quarterly",
                           "--attach", str(attachment), data="private synthetic body\n")
        self.assertTrue(result["dryRun"])
        self.assertFalse(result["executed"])
        self.assertEqual(result["from"], "me@example.org")
        self.assertEqual(result["to"], ["Ada@example.org"])
        self.assertEqual(result["cc"], ["cc@example.org"])
        self.assertEqual(result["bcc"], ["hidden@example.org"])
        self.assertEqual(result["body"], "private synthetic body\n")
        self.assertEqual(result["attachments"], [{"name": "report.txt", "size": 14}])
        self.assertEqual(self.cache.read_bytes(), before)
        self.assertFalse((self.root / "worker-log").exists())
        self.assertEqual(list(self.root.glob("job-*")), [])

    def test_confirmed_send_stages_then_reconciles_native_sent_record(self):
        self.fake_worker()
        data = json.loads(self.cache.read_text())
        data["futureMetadata"] = {"keep": True}
        self.cache.write_text(json.dumps(data))
        result = self.data("send", "--account", "me@example.org", "--to", "to@example.org",
                           "--bcc", "hidden@example.org", "--subject", "private subject",
                           "--confirm", data="private synthetic body")
        self.assertTrue(result["executed"])
        self.assertFalse(result["dryRun"])
        self.assertFalse(result["pending"])
        self.assertEqual(result["body"], "")
        stored = json.loads(self.cache.read_text())
        self.assertEqual(stored["futureMetadata"], {"keep": True})
        sent = stored["messages"][0]
        self.assertEqual(sent["id"], result["localId"])
        self.assertEqual((sent["folder"], sent["sendToken"], sent["sendDue"]), ("Sent", "", 0))
        self.assertEqual(sent["body"], "private synthetic body")
        self.assertFalse(sent["localEdits"])
        log = json.loads((self.root / "worker-log").read_text())
        self.assertEqual(log["account"], "gmail:me@example.org")
        self.assertEqual(log["argv"][1:], ["send", "gmail:me@example.org"])
        self.assertTrue(log["argv"][0].isdigit())
        self.assertNotIn("private", " ".join(log["argv"]))
        self.assertEqual(log["request"]["body"], "private synthetic body")
        self.assertEqual(log["request"]["bcc"], "hidden@example.org")
        self.assertEqual(list(self.root.glob("job-*")), [])

    def test_send_unconfirmed_or_invalid_receipts_keep_pending_draft(self):
        for mode in ("lost", "empty", "invalid"):
            with self.subTest(mode=mode):
                self.write_cache()
                if not (self.base / "app").exists():
                    self.fake_worker(mode)
                self.extra_env["FAKE_MODE"] = mode
                result = json.loads(self.cli("send", "--account", "me@example.org", "--to",
                                             "to@example.org", "--confirm", "--json", data="body", ok=False).stdout)
                self.assertTrue(result["pending"])
                self.assertTrue(result["executed"])
                draft = json.loads(self.cache.read_text())["messages"][0]
                self.assertEqual(draft["folder"], "Drafts")
                self.assertTrue(draft["sendToken"].isdigit())
                self.assertEqual(draft["id"], result["localId"])
                self.assertEqual(draft["body"], "body")
                previous = self.cache.read_bytes()
                retry = self.cli("send", "--account", "me@example.org", "--to", "to@example.org",
                                 "--confirm", "--json", data="body", ok=False)
                self.assertEqual(json.loads(retry.stdout)["error"]["code"], "delivery_pending")
                self.assertEqual(self.cache.read_bytes(), previous)

    def test_send_rejects_invalid_input_without_writes_or_leaking_values(self):
        self.fake_worker()
        before = self.cache.read_bytes()
        for args in (
            ("--to", "not-an-address"), ("--to", "bad@example.org\r\nBcc:evil@example.org"),
            ("--to", "x@-example.org"), ("--to", "a..b@example.org"),
            ("--to", "to@example.org", "--subject", "private\nInjected"),
            ("--to", "to@example.org", "--attach", "relative"),
            ("--to", "to@example.org", "--attach", str(self.base / "missing")),
        ):
            with self.subTest(args=args):
                result = self.cli("send", "--account", "me@example.org", *args, "--confirm",
                                  "--json", data="private body", ok=False)
                self.assertNotIn("private", result.stdout + result.stderr)
        result = self.cli("send", "--account", "me@example.org", "--to", "to@example.org",
                          "--confirm", "--json", data="bad\0body", ok=False)
        self.assertEqual(json.loads(result.stdout)["error"]["code"], "mail_send_invalid_body")
        self.assertEqual(self.cache.read_bytes(), before)
        self.assertFalse((self.root / "worker-log").exists())

    def test_send_rejects_linked_attachments_and_read_only_cache(self):
        self.fake_worker()
        real = self.base / "file"
        real.write_text("file")
        link = self.base / "link"
        link.symlink_to(real)
        directory_link = self.base / "linked-directory"
        directory_link.symlink_to(self.root, target_is_directory=True)
        (self.root / "attachment").write_text("file")
        for path in (link, directory_link / "attachment", self.base / ".." / self.base.name / "file"):
            self.cli("send", "--account", "me@example.org", "--to", "to@example.org",
                     "--attach", str(path), "--confirm", "--json", data="body", ok=False)
        self.cli("send", "--account", "me@example.org", "--to", "to@example.org",
                 "--cache", str(self.cache), "--confirm", "--json", data="body", ok=False)
        with self.lock.open("r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.cli("send", "--account", "me@example.org", "--to", "to@example.org",
                     "--confirm", "--json", data="body", ok=False)
        self.assertFalse((self.root / "worker-log").exists())

    def test_named_accounts_keep_full_id_for_actions_and_send(self):
        self.fake_worker()
        for provider in ("imap", "jmap", "graph", "outlook"):
            account = provider + ":0123456789abcdef"
            self.messages = [dict(self.messages[0], account=account)]
            self.write_cache()
            self.assertEqual(self.data("accounts", "list")["accounts"][0]["provider"], provider)
            self.data("mark", "read", "m1", "--account", account, "--confirm")
            self.assertEqual(json.loads((self.root / "worker-log").read_text())["account"], account)
            self.data("send", "--account", account, "--to", "to@example.org", "--confirm", data="body")
            self.assertEqual(json.loads((self.root / "worker-log").read_text())["account"], account)
            if provider == "jmap":
                preview = self.data("send", "--account", account, "--to", "to@example.org",
                                    "--from", "alias@example.org", data="body")
                self.assertEqual(preview["from"], "alias@example.org")
                self.assertTrue(preview["senderVerificationRequired"])
                self.data("send", "--account", account, "--to", "to@example.org",
                          "--from", "alias@example.org", "--execute", data="body")
                self.assertEqual(json.loads((self.root / "worker-log").read_text())["request"]["fromAddress"],
                                 "alias@example.org")
            else:
                self.cli("send", "--account", account, "--to", "to@example.org", "--from", "me@example.org",
                         "--json", data="body", ok=False)

    def test_gmail_alias_is_marked_for_provider_verification(self):
        result = self.data("send", "--account", "me@example.org", "--to", "to@example.org",
                           "--from", "alias@example.org", data="body")
        self.assertEqual(result["from"], "alias@example.org")
        self.assertTrue(result["senderVerificationRequired"])
        self.cli("list", "--to", "to@example.org", "--json", ok=False)
        self.messages = [dict(self.messages[0], account="hey")]
        self.write_cache()
        self.fake_worker()
        self.cli("send", "--to", "to@example.org", "--json", data="private body", ok=False)
        profile = self.root / "hey.profile"
        profile.write_text(json.dumps({"account": "hey-owner@example.org", "disabled": True}))
        profile.chmod(0o600)
        self.cli("send", "--to", "to@example.org", "--json", data="private body", ok=False)
        profile.write_text(json.dumps({"account": "hey-owner@example.org", "disabled": False}))
        before = self.cache.read_bytes()
        preview = self.data("send", "--to", "to@example.org", data="private body")
        self.assertTrue(preview["dryRun"])
        self.assertEqual(preview["from"], "hey-owner@example.org")
        self.assertEqual(preview["warning"], "hey-headers-in-process-arguments")
        self.assertEqual(self.cache.read_bytes(), before)
        self.assertFalse((self.root / "worker-log").exists())
        sent = self.data("send", "--to", "to@example.org", "--execute", data="private body")
        self.assertTrue(sent["executed"])
        log = json.loads((self.root / "worker-log").read_text())
        self.assertEqual(log["account"], "hey")
        self.assertEqual(log["heyAccount"], "hey-owner@example.org")
        self.assertEqual(log["request"]["body"], "private body")
        self.assertNotIn("private body", " ".join(log["argv"]))

    def test_structured_envelopes_and_execute_preserve_native_mode(self):
        self.fake_worker()
        account = ("--account", "me@example.org")
        native = self.data("list", *account)
        compat = self.data("--structured", "list", *account)
        self.assertEqual(compat, {"ok": True, "result": native})
        self.assertEqual(self.data("--structured", "list", *account, "--query", "budget")["result"]["estimate"], 1)
        self.assertEqual(self.data("--structured", "read", "m1", *account)["result"]["message"]["id"], "m1")
        preview = self.data("--structured", "mark", "read", "m1", *account)
        self.assertEqual(preview["result"], {"dryRun": True, "executed": False, "operation": "read",
                                            "accountId": "gmail:me@example.org", "requestedIds": ["m1"],
                                            "targetIds": ["m1"]})
        self.assertFalse((self.root / "worker-log").exists())
        done = self.data("--structured", "mark", "read", "m1", *account, "--execute")
        self.assertEqual(done["result"]["succeededIds"], ["m1"])
        self.assertFalse(done["result"]["dryRun"])
        self.extra_env["FAKE_MODE"] = "refused"
        failed = json.loads(self.cli("--structured", "trash", "m2", *account, "--execute", "--json", ok=False).stdout)
        self.assertFalse(failed["ok"])
        self.assertEqual(failed["error"]["code"], "mail_action_failed")
        self.assertEqual(failed["result"]["failedIds"], ["m2"])

    def test_send_size_limits_and_invalid_named_accounts(self):
        self.fake_worker()
        for account, body in (
            ("gmail:me@example.org", "x" * (8388608 + 1)),
            ("jmap:0123456789abcdef", "x" * (4194304 + 1)),
            ("imap:0123456789abcdef", "x" * (16777216 + 1)),
            ("imap:bad", "body"),
            ("gmail:invalid", "body"),
        ):
            with self.subTest(account=account):
                self.messages = [dict(self.messages[0], account=account)]
                self.write_cache()
                before = self.cache.read_bytes()
                self.cli("send", "--account", account, "--to", "to@example.org",
                         "--confirm", "--json", data=body, ok=False)
                self.assertEqual(self.cache.read_bytes(), before)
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
