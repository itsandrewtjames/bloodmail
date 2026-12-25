#!/usr/bin/env python3
"""Offline calendar RPC contract and native bridge tests."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent

CURL = '''#!/usr/bin/python3
import json, os, sys
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
root = Path(os.environ["FIXTURE_DIR"])
config = sys.stdin.read()
values = {}
for line in config.splitlines():
    if " = " in line:
        k, v = line.split(" = ", 1)
        if v.startswith('"') and k not in values:
            values[k] = json.loads(v)
url, method = values["url"], values["request"]
u = urlsplit(url)
with (root / "calls").open("a") as f:
    f.write(json.dumps({"url": url, "method": method}) + "\\n")
if u.netloc == "calendar.example.test" and method == "PROPFIND":
    sys.stdout.write("<ok/>\\n207\\n\\n")
    sys.exit(0)
if u.netloc == "calendar.example.test" and method in ("REPORT", "PUT", "DELETE"):
    sys.stdout.write("<ok/>\\n207\\n\\n")
    sys.exit(0)
if u.netloc != "www.googleapis.com":
    sys.exit(3)
if "/calendarList" in u.path:
    data = {"items": [{"id": "me@example.org", "summary": "Primary", "primary": True,
                       "accessRole": "owner", "selected": True}]}
else:
    event = {"id": "event1", "etag": '"v1"', "iCalUID": "uid1", "summary": "Meeting",
             "organizer": {"email": "host@example.org"},
             "attendees": [{"email": "me@example.org", "self": True, "responseStatus": "needsAction"}],
             "start": {"dateTime": "2026-12-25T09:00:00Z"},
             "end": {"dateTime": "2026-12-25T10:00:00Z"}}
    state = root / "event"
    if state.exists(): event = json.loads(state.read_text())
    if method == "POST" and u.path.endswith("/events/import"):
        data = json.loads(values["data-binary"])
        data.update(id="event1", etag='"v1"')
        state.write_text(json.dumps(data))
    elif method == "PATCH":
        body = json.loads(values["data-binary"])
        body.pop("attendeesOmitted", None)
        if "attendees" in body:
            body["attendees"][0]["self"] = True
        event.update(body)
        state.write_text(json.dumps(event))
        data = event
    elif method == "GET" and "iCalUID" in parse_qs(u.query):
        data = {"items": [event] if parse_qs(u.query)["iCalUID"] == [event["iCalUID"]] else []}
    elif method == "GET" and u.path.endswith("/event1"):
        data = event
    elif method == "GET":
        data = {"items": [event]}
    else:
        sys.exit(4)
sys.stdout.write(json.dumps(data) + "\\n200")
'''

SECRET = '''#!/usr/bin/python3
import sys
if sys.argv[1] != "lookup": sys.exit(3)
print("synthetic-password")
'''

GMAIL = '''#!/usr/bin/python3
import json, sys
assert sys.argv[1:] == ["--account", "me@example.org", "send-as"]
print(json.dumps([{"email":"me@example.org"}]))
'''

def exe(path, source):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source)
    path.chmod(0o755)


class CalendarRpcTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build = tempfile.TemporaryDirectory(prefix="bm-calendar-build-")
        cls.addClassCleanup(cls.build.cleanup)
        dest = Path(cls.build.name)
        for name, entry in (("cli", "mailcli.main"), ("gcal", "gcal.main"), ("caldav", "caldav.main")):
            stage = dest / name
            stage.mkdir()
            for src in (ROOT / name).glob("*.blood"):
                if src.is_file():
                    shutil.copy2(src, stage / src.name)
            subprocess.run(["blood", "build", entry, "-o", "fixture-bin"], cwd=stage, check=True,
                           stdout=subprocess.DEVNULL)
        cls.cli = dest / "cli/fixture-bin"
        cls.gcal = dest / "gcal/fixture-bin"
        cls.caldav = dest / "caldav/fixture-bin"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="bm-calendar-fixture-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for name in ("mail", "gmail-reg", "gcal", "cache", "bin", "home", "gmail"):
            (self.root / name).mkdir(mode=0o700)
        exe(self.root / "bin/curl", CURL)
        exe(self.root / "bin/secret-tool", SECRET)
        exe(self.root / "gmail/bloodmail-gmail", GMAIL)
        (self.root / "gcal/bloodmail-gcal").symlink_to(self.gcal)
        (self.root / "caldav").mkdir()
        (self.root / "caldav/bloodmail-caldav").symlink_to(self.caldav)
        for path, obj in (
            (self.root / "gmail-reg/account-me@example.org.json", {"email": "me@example.org"}),
            (self.root / "gcal/account-me@example.org.json", {
                "email": "me@example.org", "access_token": "fixture-token",
                "expires_at": 4102444800, "calendar_list": True,
            }),
            (self.root / "mail/native-caldav-sources.json", {"sources": [{
                "id": "cd12345", "name": "Fixture", "url": "https://calendar.example.test/dav/",
                "username": "fixture", "writable": True,
            }]}),
        ):
            path.write_text(json.dumps(obj))
            path.chmod(0o600)
        self.env = {
            "PATH": str(self.root / "bin") + os.pathsep + os.environ["PATH"],
            "LD_LIBRARY_PATH": os.environ.get("LD_LIBRARY_PATH", ""),
            "HOME": str(self.root / "home"), "XDG_CACHE_HOME": str(self.root / "cache"),
            "BLOODMAIL_DIR": str(self.root / "mail"), "BLOODMAIL_ROOT": str(self.root),
            "BLOODMAIL_GMAIL_DIR": str(self.root / "gmail-reg"),
            "BLOODMAIL_GCAL_DIR": str(self.root / "gcal"), "FIXTURE_DIR": str(self.root),
        }

    def rpc(self, method, params):
        request = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        p = subprocess.run([self.cli, "serve"], input=json.dumps(request) + "\n",
                           text=True, capture_output=True, env=self.env, timeout=20)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def test_contract_validation_without_provider_calls(self):
        cases = [
            ("calendar.reminders", {"operation": "dismiss", "now": 1, "key": "../outside"}, -32602, "Invalid params", None),
            ("calendar.saveInvitation", {"source": {"kind": "caldav", "url": "https://attacker.example/calendar"},
                "mailbox": "imap:owner@example.org", "uid": "meeting", "organizer": "host@example.org",
                "response": "cancelled", "sequence": 0}, -32602, "Invalid params", None),
            ("calendar.request", {"source": {"kind": "google", "accountId": "missing@example.org", "calendarId": ".."},
                "operation": "import", "body": "{}"}, -32000, "calendar_invalid_input",
                {"provider": "google", "operation": "import", "stage": "validation"}),
            ("calendar.attendance", {"accountId": "missing@example.org", "uid": "invite",
                "organizer": "organizer@example.org", "response": "yes"}, -32602, "Invalid params", None),
            ("calendar.attendance", {"accountId": "missing@example.org", "uid": "invite", "response": "accepted"},
                -32602, "Invalid params", None),
            ("calendar.request", {"source": {"kind": "google", "accountId": "missing@example.org", "calendarId": ".."},
                "operation": "get", "eventId": "event"}, -32000, "calendar_invalid_input",
                {"provider": "google", "operation": "get", "stage": "validation"}),
            ("calendar.request", {"source": {"kind": "icloud", "accountId": "imap:missing@icloud.com",
                "url": "https://example.org/calendar/"}, "operation": "list", "body": "report"},
                -32000, "calendar_origin_refused", None),
            ("calendar.request", {"source": {"kind": "imap", "accountId": "imap:missing@example.org",
                "url": "http://example.org/calendar/"}, "operation": "list", "body": "report"},
                -32000, "calendar_invalid_url", None),
            ("calendar.request", {"source": {"kind": "imap", "accountId": "imap:missing@example.org",
                "url": "https://example.org/calendar/"}, "operation": "list", "body": "report"},
                -32000, "auth_account_missing", None),
            ("calendar.discover", {}, -32602, "Invalid params", None),
            ("calendar.discover", {"accountId": "m365:absent@example.org"}, -32000, "auth_account_missing", None),
            ("calendar.saveInvitation", {"source": {"kind": "google", "accountId": "synthetic@example.org"}},
                -32000, "calendar_invalid_input", {"provider": "google", "operation": "saveInvitation", "stage": "validation"}),
            ("calendar.request", {"source": {"kind": "google"}, "operation": "lookup", "uid": "synthetic"},
                -32602, "Invalid params", {"provider": "google", "operation": "lookup", "stage": "authentication"}),
            ("calendar.verify", {"source": {"kind": "caldav", "url": "http://calendar.example.invalid/dav/",
                "username": "synthetic"}, "password": "synthetic-secret"}, -32000, "calendar_invalid_url",
                {"provider": "caldav", "operation": "verify", "stage": "validation"}),
            ("calendar.verify", {"source": {"kind": "caldav", "url": "https://calendar.example.invalid/dav/",
                "username": "synthetic"}}, -32000, "calendar_invalid_input",
                {"provider": "caldav", "operation": "verify", "stage": "validation"}),
        ]
        for method, params, code, message, data in cases:
            with self.subTest(method=method, params=params):
                error = self.rpc(method, params)["error"]
                self.assertEqual((error["code"], error["message"]), (code, message))
                if data is not None:
                    self.assertEqual(error["data"], data)
        self.assertFalse((self.root / "calls").exists())

    def test_reminder_claim_snooze_and_corruption(self):
        candidates = [{"key": f"contract-{n}", "occurrence": f"contract-{n}", "eventId": str(n),
                       "sourceId": "calendar", "accountId": "synthetic", "title": f"Meeting {n}",
                       "start": 2000000, "end": 5600000, "due": 1400000} for n in (1, 2)]
        poll = {"operation": "poll", "now": 1400000, "lastCheck": 1300000, "candidates": candidates}
        notices = self.rpc("calendar.reminders", poll)["result"]["notifications"]
        self.assertEqual(len(notices), 2)
        for row, source in zip(notices, candidates):
            self.assertEqual(row["key"], hashlib.sha256(source["key"].encode()).hexdigest())
            self.assertEqual(row["occurrence"], hashlib.sha256(source["occurrence"].encode()).hexdigest())
            self.assertFalse(row["pending"])
        self.assertEqual(self.rpc("calendar.reminders", poll)["result"]["notifications"], [])
        self.rpc("calendar.reminders", {"operation": "snooze", "now": 1400000, "key": notices[0]["key"], "minutes": 1})
        poll["now"] = 1460000
        self.assertEqual(len(self.rpc("calendar.reminders", poll)["result"]["notifications"]), 1)
        ledger = self.root / "cache/bloodmail-rpc-v1/calendar-reminders.json"
        ledger.write_text("invalid")
        self.assertEqual(self.rpc("calendar.reminders", poll)["error"]["message"], "calendar_reminders_invalid")
        self.assertEqual(ledger.read_text(), "invalid")

    def test_google_invitation_import_and_sequence(self):
        request = dict(source=dict(kind="google", accountId="me@example.org", calendarId="primary"),
                       mailbox="mailbox1", uid="meeting2", organizer="host@example.org",
                       response="accepted", sequence=2,
                       event=dict(summary="Planning", start=dict(dateTime="2026-12-25T09:00:00Z"),
                                  end=dict(dateTime="2026-12-25T10:00:00Z")))
        result = self.rpc("calendar.saveInvitation", request)
        self.assertEqual(result.get("result"), {"status": "saved"}, result)
        saved = json.loads((self.root / "event").read_text())
        self.assertEqual(saved["iCalUID"], "meeting2")
        self.assertEqual(saved["attendees"][0]["responseStatus"], "accepted")
        older = self.rpc("calendar.saveInvitation", dict(request, sequence=1))
        self.assertEqual(older.get("result"), {"status": "newer"}, older)

    def test_google_read_attendance_and_discovery(self):
        source = {"kind": "google", "accountId": "me@example.org", "calendarId": "primary"}
        result = self.rpc("calendar.discover", {"accountId": "me@example.org"})["result"]
        self.assertEqual(result["provider"], "google")
        self.assertTrue(result["calendars"][0]["isDefault"])
        result = self.rpc("calendar.request", {"source": source, "operation": "get", "eventId": "event1"})["result"]
        self.assertEqual(json.loads(result["body"])["id"], "event1")
        request = {"accountId": "me@example.org", "uid": "uid1", "organizer": "host@example.org"}
        result = self.rpc("calendar.attendance", request)["result"]
        self.assertEqual(result["response"], "needsAction")
        result = self.rpc("calendar.attendance", dict(request, response="accepted"))["result"]
        self.assertEqual(result["response"], "accepted")
        bad = self.rpc("calendar.attendance", dict(request, organizer="attacker@example.org", response="declined"))
        self.assertEqual(bad["error"]["message"], "calendar_organizer_mismatch")
        calls = [json.loads(line) for line in (self.root / "calls").read_text().splitlines()]
        self.assertEqual(sum(c["method"] == "PATCH" for c in calls), 1)

    def test_caldav_scoped_requests_and_verification(self):
        source = {"kind": "caldav", "id": "cd12345", "url": "https://calendar.example.test/dav/",
                  "username": "fixture"}
        self.assertTrue(self.rpc("calendar.verify", {"source": source, "password": "synthetic-password"})["result"]["verified"])
        result = self.rpc("calendar.request", {"source": source, "operation": "list", "body": "<report/>"})["result"]
        self.assertEqual(result["status"], 207)
        bad = self.rpc("calendar.request", {"source": source, "operation": "delete",
                                           "href": "https://attacker.example/item.ics"})
        self.assertEqual(bad["error"]["message"], "calendar_origin_refused")
        forged = dict(source, url="https://attacker.example/dav/")
        bad = self.rpc("calendar.request", {"source": forged, "operation": "list", "body": "<report/>"})
        self.assertEqual(bad["error"]["message"], "calendar_origin_refused")
        calls = [json.loads(line) for line in (self.root / "calls").read_text().splitlines()]
        self.assertEqual([c["method"] for c in calls], ["PROPFIND", "REPORT"])
        self.assertTrue(all(c["url"].startswith("https://calendar.example.test/") for c in calls))


if __name__ == "__main__":
    unittest.main()
