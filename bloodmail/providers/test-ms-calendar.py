#!/usr/bin/env python3
"""Exercise Microsoft calendar transport using isolated fake tools."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent
CURL = r'''#!/usr/bin/python3
import json, sys
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit
root = Path(__file__).resolve().parent
values = {}
for line in sys.stdin.read().splitlines():
    if " = " in line:
        key, value = line.split(" = ", 1)
        if value.startswith('"'):
            values.setdefault(key, []).append(json.loads(value))
url, method = values["url"][0], values["request"][0]
headers = values.get("header", [])
body = values.get("data-binary", [""])[0]
with (root / "calls").open("a") as f:
    f.write(json.dumps({"url": url, "method": method, "headers": headers, "body": body}) + "\n")
def respond(value, status=200):
    sys.stdout.write(json.dumps(value) + "\n" + str(status))
    sys.exit()
if url.endswith("/oauth2/v2.0/devicecode"):
    (root / "scope").write_text(parse_qs(body)["scope"][0])
    respond({"device_code":"device-secret","user_code":"ABCD-1234","verification_uri":"https://microsoft.com/devicelogin","expires_in":60,"interval":1})
if url.endswith("/oauth2/v2.0/token"):
    scope = (root / "scope").read_text() if "device_code" in body else parse_qs(body)["scope"][0]
    if (root / "deny").exists(): scope = "User.Read"
    respond({"access_token":"fake-access","refresh_token":"fake-refresh","scope":scope})
if "/me?" in url:
    respond({"mail":"reader@example.test","userPrincipalName":"reader@example.test"})
if "/me/calendars?" in url:
    page = {"value":[{"id":"cal+/=","name":"Work","canEdit":True,"isDefaultCalendar":True},
                     {"id":"read","name":"Shared","canEdit":False}]}
    if (root / "bad-next").exists(): page["@odata.nextLink"]="https://evil.example.test/calendars?x=1"
    respond(page)
if "/calendars/read/calendarView?" in url: respond({"value":[]})
if "/calendarView?" in url:
    respond({"value":[{"id":"evt+/=","@odata.etag":'W/"rev1"',"type":"singleInstance",
      "subject":"Planning","isAllDay":True,"start":{"dateTime":"2026-12-24T00:00:00.0000000","timeZone":"UTC"},
      "end":{"dateTime":"2026-12-25T00:00:00.0000000","timeZone":"UTC"},
      "body":{"content":"Notes"},"location":{"displayName":"Room"},"organizer":{"emailAddress":{"address":"reader@example.test"}}}]})
if "/events/" in url and method == "GET":
    timed = (root / "timed").exists()
    respond({"id":"evt+/=","@odata.etag":'W/"rev2"' if (root / "conflict").exists() else 'W/"rev1"',
       "type":"singleInstance","subject":"Planning","isAllDay":not timed,
       "start":{"dateTime":"2026-12-24T09:00:00" if timed else "2026-12-24T00:00:00"},
       "end":{"dateTime":"2026-12-24T10:00:00" if timed else "2026-12-25T00:00:00"},
       "body":{"content":"Notes"},"location":{"displayName":"Room"}})
if method in ("POST", "PATCH", "DELETE") and "/events" in url:
    if (root / "server-failure").exists(): respond({}, 503)
    respond({"id":"new"}, 201 if method == "POST" else 200)
sys.exit(7)
'''
SECRET = r'''#!/usr/bin/python3
import hashlib, json, sys
from pathlib import Path
root = Path(__file__).resolve().parent
args = [a for a in sys.argv[2:] if not a.startswith("--label=")]
key = hashlib.sha256(json.dumps(args).encode()).hexdigest()
path = root / ("secret-" + key)
if sys.argv[1] == "store": path.write_text(sys.stdin.read())
elif sys.argv[1] == "lookup" and path.exists(): print(path.read_text())
elif sys.argv[1] == "clear" and path.exists(): path.unlink()
else: sys.exit(1)
'''


class MicrosoftCalendarTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="blood-ms-calendar-test-")
        cls.root = Path(cls.temp.name)
        project = cls.root / "provider"
        project.mkdir()
        for path in ROOT.glob("*.blood"):
            if not path.is_file(): continue
            shutil.copy2(path, project / path.name)
        for name in ("package.blood", "package.lock"):
            if (ROOT / name).exists():
                shutil.copy2(ROOT / name, project / name)
        cls.env = {"PATH": str(cls.root) + ":" + os.environ["PATH"], "HOME": str(cls.root),
                   "LD_LIBRARY_PATH": os.environ.get("LD_LIBRARY_PATH", ""), "TZ": "UTC",
                   "BLOODMAIL_GRAPH_CLIENT_ID": "11111111-1111-1111-1111-111111111111",
                   "BLOODMAIL_GRAPH_ACCOUNT": "reader@example.test",
                   "BLOODMAIL_MS_PROFILE": "graph:0123456789abcdef"}
        for name, source in (("curl", CURL), ("secret-tool", SECRET)):
            file = cls.root / name
            file.write_text(source)
            file.chmod(0o755)
        subprocess.run(["blood", "build", "--release", "-o", str(cls.root / "provider-bin")], cwd=project,
                       env=cls.env, check=True, stdout=subprocess.DEVNULL)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        for path in self.root.glob("secret-[0-9a-f]*"):
            path.unlink()
        for name in ("deny", "conflict", "server-failure", "bad-next", "calls", "timed"):
            (self.root / name).unlink(missing_ok=True)

    def invoke(self, action, request=None, provider="graph"):
        proc = subprocess.run([str(self.root / "provider-bin"), provider, "calendar-" + action],
                              input=json.dumps(request) if request is not None else "",
                              text=True, capture_output=True, env=self.env, timeout=30)
        return proc, json.loads(proc.stdout) if proc.returncode == 0 else None

    def test_calendar_consent_sync_and_mutations(self):
        proc, result = self.invoke("probe")
        self.assertFalse(result["granted"])
        proc, result = self.invoke("login")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(result["signedIn"])
        self.assertIn("ABCD-1234", proc.stderr)
        scope = (self.root / "scope").read_text()
        self.assertIn("Calendars.ReadWrite", scope)
        self.assertNotIn("Mail.ReadWrite", scope)
        self.assertTrue(self.invoke("probe")[1]["granted"])
        _, result = self.invoke("request", {"operation":"sync","from":"2026-12-24","to":"2026-12-25"})
        self.assertTrue(result["ok"], result)
        self.assertEqual([s["writable"] for s in result["sources"]], [True, False])
        self.assertEqual(len(result["rows"]), 1)
        self.assertIn("mscal:graph%3A0123456789abcdef:cal%2B%2F%3D:evt%2B%2F%3D:", result["rows"][0]["sourceId"])
        details = {"title":"Changed","date":"2026-12-24","time":"","endTime":"","endDate":"",
                   "location":"Room","description":"Notes"}
        req = {"operation":"update","calendarId":"cal+/=","eventId":"evt+/=",'etag':'W/"rev1"', "details":details}
        _, result = self.invoke("request", req)
        self.assertTrue(result["ok"], result)
        calls = [json.loads(line) for line in (self.root / "calls").read_text().splitlines()]
        patch = [c for c in calls if c["method"] == "PATCH"][-1]
        self.assertEqual(json.loads(patch["body"]), {"subject":"Changed"})
        self.assertIn('If-Match: W/"rev1"', patch["headers"])
        (self.root / "conflict").touch()
        _, result = self.invoke("request", dict(req, operation="delete"))
        self.assertFalse(result["ok"])
        (self.root / "conflict").unlink()
        _, result = self.invoke("request", dict(req, calendarId="read"))
        self.assertFalse(result["ok"])
        _, result = self.invoke("request", dict(req, operation="create", allDay=True, transactionId="txn-1"))
        self.assertTrue(result["ok"], result)
        (self.root / "server-failure").touch()
        _, result = self.invoke("request", dict(req, operation="delete"))
        self.assertTrue(result["uncertain"], result)
        (self.root / "server-failure").unlink()
        (self.root / "bad-next").touch()
        _, result = self.invoke("request", {"operation":"sync","from":"2026-12-24","to":"2026-12-25"})
        self.assertFalse(result["ok"])
        (self.root / "bad-next").unlink()
        self.assertFalse(self.invoke("logout")[1]["signedIn"])
        self.assertFalse(self.invoke("probe")[1]["granted"])

    def test_timed_create_and_invalid_times(self):
        self.assertEqual(self.invoke("login")[0].returncode, 0)
        details = {"title":"Review","date":"2026-12-24","time":"09:30","endTime":"10:15",
                   "endDate":"","location":"","description":"Agenda"}
        request = {"operation":"create","calendarId":"cal+/=","transactionId":"txn-timed",
                   "allDay":False,"details":details}
        self.assertTrue(self.invoke("request", request)[1]["ok"])
        calls = [json.loads(line) for line in (self.root / "calls").read_text().splitlines()]
        post = [c for c in calls if c["method"] == "POST" and "/events" in c["url"]][-1]
        body = json.loads(post["body"])
        self.assertEqual(body["start"], {"dateTime":"2026-12-24T09:30:00","timeZone":"UTC"})
        self.assertEqual(body["end"], {"dateTime":"2026-12-24T10:15:00","timeZone":"UTC"})
        self.assertEqual(body["transactionId"], "txn-timed")
        self.assertFalse(self.invoke("request", dict(request, details=dict(details, endTime="09:00")))[1]["ok"])

    def test_event_type_conversion_requires_explicit_choice(self):
        self.assertEqual(self.invoke("login")[0].returncode, 0)
        details = {"title":"Planning","date":"2026-12-24","time":"09:30","endTime":"10:30",
                   "endDate":"","location":"Room","description":"Notes"}
        request = {"operation":"update","calendarId":"cal+/=","eventId":"evt+/=",
                   "etag":'W/"rev1"',"changeShape":True,"allDay":False,"details":details}
        self.assertTrue(self.invoke("request", request)[1]["ok"])
        calls = [json.loads(line) for line in (self.root / "calls").read_text().splitlines()]
        body = json.loads([call for call in calls if call["method"] == "PATCH"][-1]["body"])
        self.assertEqual(body["isAllDay"], False)
        self.assertEqual(body["start"]["dateTime"], "2026-12-24T09:30:00")
        self.assertFalse(self.invoke("request", dict(request, allDay=True))[1]["ok"])
        (self.root / "timed").touch()
        request.update(allDay=True, details=dict(details, time="", endTime=""))
        self.assertTrue(self.invoke("request", request)[1]["ok"])
        calls = [json.loads(line) for line in (self.root / "calls").read_text().splitlines()]
        body = json.loads([call for call in calls if call["method"] == "PATCH"][-1]["body"])
        self.assertEqual(body["isAllDay"], True)
        self.assertEqual(body["end"]["dateTime"], "2026-12-25T00:00:00")
        self.assertFalse(self.invoke("request", dict(request, operation="create"))[1]["ok"])

    def test_missing_calendar_scope_is_not_stored(self):
        (self.root / "deny").touch()
        proc, _ = self.invoke("login")
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse(self.invoke("probe")[1]["granted"])
        (self.root / "deny").unlink()


if __name__ == "__main__":
    unittest.main()
