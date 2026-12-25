import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.parse
import urllib.request

HERE = Path(__file__).resolve()
BINARY = Path(os.environ.get("GCAL_BINARY", HERE.parent.parent / "bloodmail-gcal"))


def fake_browser(url):
    parsed = urllib.parse.urlsplit(url)
    assert parsed.scheme == "https" and parsed.netloc == "accounts.google.com"
    q = urllib.parse.parse_qs(parsed.query)
    assert set(q["scope"][0].split()) == {
        "openid", "email", "https://www.googleapis.com/auth/calendar.events"
    }
    assert q["code_challenge_method"] == ["S256"]
    Path(os.environ["MOCK_CHALLENGE"]).write_text(q["code_challenge"][0])
    redirect = urllib.parse.urlsplit(q["redirect_uri"][0])
    assert redirect.hostname == "127.0.0.1" and redirect.scheme == "http"
    callback = q["redirect_uri"][0] + "?" + urllib.parse.urlencode({"code": "test-code", "state": q["state"][0]})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(callback, timeout=3) as response:
        response.read()


def fake_curl():
    config = {}
    headers = []
    for line in sys.stdin.read().splitlines():
        if " = " not in line:
            continue
        key, raw = line.split(" = ", 1)
        if not raw.startswith('"'):
            continue
        value = json.loads(raw)
        if key == "header":
            headers.append(value)
        else:
            config[key] = value
    url, method, body = config["url"], config["request"], config.get("data-binary", "")
    with open(os.environ["MOCK_LOG"], "a") as log:
        log.write(json.dumps({"url": url, "method": method, "body": body, "headers": headers}) + "\n")
    status, result = 200, {}
    if url == "https://oauth2.googleapis.com/token":
        form = urllib.parse.parse_qs(body)
        if form["grant_type"] == ["authorization_code"]:
            import base64
            verifier = form["code_verifier"][0]
            actual = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
            if actual != Path(os.environ["MOCK_CHALLENGE"]).read_text() or form["code"] != ["test-code"]:
                status = 400
        result = {"access_token": "test-access", "refresh_token": "test-refresh", "expires_in": 3600,
                  "scope": "openid email https://www.googleapis.com/auth/calendar.events"}
    elif url == "https://openidconnect.googleapis.com/v1/userinfo":
        result = {"email": os.environ.get("MOCK_EMAIL", "reader@example.test"), "email_verified": True}
    elif url == "https://oauth2.googleapis.com/revoke":
        status = 400 if os.environ.get("MOCK_REVOKE_FAIL") else 200
    elif url.startswith("https://www.googleapis.com/calendar/v3/calendars/primary/events"):
        event_path = Path(os.environ["MOCK_EVENT"])
        event = json.loads(event_path.read_text())
        path = urllib.parse.urlsplit(url)
        if method == "GET" and path.path.endswith("/events"):
            result = {"items": [event]}
        elif method == "GET" and path.path.endswith("/events/series_1"):
            master = event_path.with_name("master")
            if master.exists():
                result = json.loads(master.read_text())
            else:
                status = 404
        elif method == "GET" and path.path.endswith("/events/event_1"):
            result = event
        elif method == "POST" and path.path.endswith("/events"):
            payload = json.loads(body)
            result = dict(payload, etag='"created"', iCalUID="new@example.test",
                          organizer={"email": "reader@example.test", "self": True})
            event_path.write_text(json.dumps(result))
        elif method == "DELETE" and (path.path.endswith("/events/event_1") or path.path.endswith("/events/series_1")):
            target = event if path.path.endswith("/events/event_1") else json.loads(event_path.with_name("master").read_text())
            if f'If-Match: {target["etag"]}' not in headers:
                status = 412
            else:
                status = 204
        elif method == "PATCH" and path.path.endswith("/events/event_1"):
            if f'If-Match: {event["etag"]}' not in headers:
                status = 412
            else:
                payload = json.loads(body)
                if payload.get("attendeesOmitted"):
                    event["attendees"][0]["responseStatus"] = payload["attendees"][0]["responseStatus"]
                else:
                    event.update(payload)
                event["etag"] = '"next"'
                event_path.write_text(json.dumps(event))
                result = event
        else:
            status = 404
    else:
        status = 400
    sys.stdout.write(json.dumps(result) + "\n" + str(status))


class CalendarTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="bloodmail-gcal-test-")
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        (root / "bin").mkdir()
        for name, mode in (("curl", "--curl"), ("xdg-open", "--browser")):
            script = root / "bin" / name
            script.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{HERE}" {mode} "$@"\n')
            script.chmod(0o700)
        self.env = dict(os.environ, HOME=str(root / "home"), XDG_DATA_HOME=str(root / "data"),
                        BLOODMAIL_GCAL_DIR=str(root / "gcal"), BLOODMAIL_DIR=str(root / "app"),
                        PATH=str(root / "bin") + ":/usr/bin:/bin",
                        TZ="UTC",
                        MOCK_CHALLENGE=str(root / "challenge"), MOCK_LOG=str(root / "log"),
                        MOCK_EVENT=str(root / "event"))
        for name in ("DBUS_SESSION_BUS_ADDRESS", "WAYLAND_DISPLAY", "DISPLAY", "XDG_RUNTIME_DIR"):
            self.env.pop(name, None)
        (root / "app").mkdir(mode=0o700)
        self.root = root
        self.event = {
            "id": "event_1", "etag": '"rev1"', "iCalUID": "uid@example.test", "summary": "Review",
            "description": "", "location": "Room", "start": {"dateTime": "2026-12-25T09:00:00Z"},
            "end": {"dateTime": "2026-12-25T10:00:00Z"}, "organizer": {"email": "reader@example.test", "self": True},
            "attendees": [{"email": "reader@example.test", "self": True, "responseStatus": "accepted"},
                          {"email": "guest@example.test", "optional": True, "responseStatus": "tentative"}]
        }
        (root / "event").write_text(json.dumps(self.event))
        client = root / "client.json"
        client.write_text(json.dumps({"installed": {"client_id": "test-client", "client_secret": "test-secret"}}))
        client.chmod(0o600)
        self.call("setup", str(client))

    def call(self, *args, ok=True, env=None):
        p = subprocess.run([str(BINARY), *args], env=env or self.env, capture_output=True, text=True, timeout=15)
        self.assertEqual(p.returncode == 0, ok, (args, p.stdout, p.stderr))
        return p

    def job(self, request, token):
        base = self.root / "app" / f"gcal-job-{token}"
        file = Path(str(base) + ".request")
        file.write_text(json.dumps(request))
        file.chmod(0o600)
        self.call("job", str(token))
        result = Path(str(base) + ".result")
        self.assertTrue(result.exists())
        self.assertFalse(file.exists())
        return json.loads(result.read_text())

    def login(self):
        self.call("login", "reader@example.test")

    def log(self):
        return [json.loads(line) for line in (self.root / "log").read_text().splitlines()]

    def test_identity_scope_and_logout(self):
        wrong = dict(self.env, MOCK_EMAIL="other@example.test")
        self.call("login", "reader@example.test", ok=False, env=wrong)
        self.assertEqual(json.loads(self.call("accounts").stdout)["accounts"], [])
        self.login()
        self.assertEqual(json.loads(self.call("accounts").stdout)["accounts"], ["reader@example.test"])
        result = json.loads(self.call("logout", "reader@example.test", env=dict(self.env, MOCK_REVOKE_FAIL="1")).stdout)
        self.assertTrue(result["disconnected"])
        self.assertFalse(result["revoked"])
        self.assertEqual(json.loads(self.call("accounts").stdout)["accounts"], [])

    def test_list_patch_and_revision_guard(self):
        self.login()
        listing = self.job({"operation": "sync", "from": "2026-12-25", "to": "2026-12-25"}, 1)
        self.assertTrue(listing["ok"])
        row = listing["rows"][0]
        self.assertEqual(row["uid"], "uid@example.test")
        self.assertTrue(row["canEdit"])
        patch = {"operation": "patch", "account": "reader@example.test", "eventId": "event_1",
                 "etag": '"rev1"', "uid": "uid@example.test", "organizer": "reader@example.test",
                 "guests": ["guest@example.test", "new@example.test"], "notify": False}
        self.assertTrue(self.job(patch, 2)["ok"])
        writes = [entry for entry in self.log() if entry["method"] == "PATCH"]
        self.assertEqual(len(writes), 1)
        self.assertIn("sendUpdates=none", writes[0]["url"])
        guests = json.loads(writes[0]["body"])["attendees"]
        self.assertEqual(guests[0]["responseStatus"], "tentative")
        self.assertTrue(guests[0]["optional"])
        self.assertFalse(self.job(patch, 3)["ok"])
        patch.update(etag='"next"', uid="wrong")
        self.assertFalse(self.job(patch, 4)["ok"])
        patch.update(uid="uid@example.test", notify=None)
        self.assertFalse(self.job(patch, 5)["ok"])
        self.assertEqual(len([entry for entry in self.log() if entry["method"] == "PATCH"]), 1)

    def test_rsvp_only_updates_self(self):
        self.login()
        event = dict(self.event, organizer={"email": "host@example.test"})
        (self.root / "event").write_text(json.dumps(event))
        request = {"operation": "respond", "account": "reader@example.test", "eventId": "event_1",
                   "etag": '"rev1"', "uid": "uid@example.test", "organizer": "host@example.test",
                   "answer": "maybe"}
        self.assertTrue(self.job(request, 1)["ok"])
        write = [entry for entry in self.log() if entry["method"] == "PATCH"][0]
        self.assertIn("sendUpdates=all", write["url"])
        self.assertEqual(json.loads(write["body"]), {"attendeesOmitted": True,
                         "attendees": [{"email": "reader@example.test", "responseStatus": "tentative"}]})
        self.assertEqual(json.loads((self.root / "event").read_text())["attendees"][1], self.event["attendees"][1])

    def test_details_edit_preserves_guests_and_guards_revision(self):
        self.login()
        request = {"operation": "patch", "account": "reader@example.test", "eventId": "event_1",
                   "etag": '"rev1"', "uid": "uid@example.test", "organizer": "reader@example.test",
                   "updateGuests": False, "notify": False, "details": {
                       "title": "Updated", "date": "2026-12-26", "time": "09:30", "endTime": "10:30",
                       "endDate": "", "location": "Room 2", "description": "Notes"}}
        self.assertTrue(self.job(request, 1)["ok"])
        writes = [entry for entry in self.log() if entry["method"] == "PATCH"]
        self.assertEqual(len(writes), 1)
        payload = json.loads(writes[0]["body"])
        self.assertNotIn("attendees", payload)
        self.assertEqual(payload["start"]["dateTime"], "2026-12-26T09:30:00Z")
        self.assertEqual(payload["end"]["dateTime"], "2026-12-26T10:30:00Z")
        self.assertEqual(json.loads((self.root / "event").read_text())["attendees"], self.event["attendees"])
        self.assertFalse(self.job(request, 2)["ok"])
        self.assertEqual(len([entry for entry in self.log() if entry["method"] == "PATCH"]), 1)

    def test_fixed_offset_without_timezone_rejects_date_change(self):
        self.login()
        event = dict(self.event, start={"dateTime": "2026-12-25T09:00:00-05:00"},
                     end={"dateTime": "2026-12-25T10:00:00-05:00"})
        (self.root / "event").write_text(json.dumps(event))
        request = {"operation": "patch", "account": "reader@example.test", "eventId": "event_1",
                   "etag": '"rev1"', "uid": "uid@example.test", "organizer": "reader@example.test",
                   "updateGuests": False, "notify": False, "details": {
                       "title": "Review", "date": "2026-12-26", "time": "09:00", "endTime": "10:00",
                       "endDate": "", "location": "Room", "description": ""}}
        self.assertFalse(self.job(request, 1)["ok"])
        self.assertFalse([entry for entry in self.log() if entry["method"] == "PATCH"])

    def test_guest_list_requires_organizer_even_with_edit_permission(self):
        self.login()
        event = dict(self.event, organizer={"email": "host@example.test"}, guestsCanModify=True)
        (self.root / "event").write_text(json.dumps(event))
        request = {"operation": "patch", "account": "reader@example.test", "eventId": "event_1",
                   "etag": '"rev1"', "uid": "uid@example.test", "organizer": "host@example.test",
                   "guests": ["new@example.test"], "notify": True}
        self.assertFalse(self.job(request, 1)["ok"])
        self.assertFalse([entry for entry in self.log() if entry["method"] == "PATCH"])

    def test_create_uses_stable_id_and_explicit_notification(self):
        self.login()
        request = {"operation": "create", "account": "reader@example.test", "eventId": "bm123456789",
                   "guests": ["guest@example.test"], "notify": True, "details": {
                       "title": "New meeting", "date": "2026-12-25", "time": "09:00",
                       "endTime": "10:00", "endDate": "", "location": "Room", "description": ""}}
        self.assertTrue(self.job(request, 1)["ok"])
        writes = [entry for entry in self.log() if entry["method"] == "POST" and "/events?" in entry["url"]]
        self.assertEqual(len(writes), 1)
        self.assertIn("sendUpdates=all", writes[0]["url"])
        body = json.loads(writes[0]["body"])
        self.assertEqual(body["id"], "bm123456789")
        self.assertEqual(body["start"]["dateTime"], "2026-12-25T09:00:00+00:00")
        self.assertEqual(body["attendees"][0]["email"], "guest@example.test")
        request["eventId"] = "../bad"
        self.assertFalse(self.job(request, 2)["ok"])

    def test_create_all_day_and_reject_ambiguous_local_time(self):
        self.login()
        request = {"operation": "create", "account": "reader@example.test", "eventId": "bm123456789",
                   "guests": [], "notify": False, "details": {"title": "Holiday", "date": "2026-12-25",
                   "time": "", "endTime": "", "endDate": "2026-12-26", "location": "", "description": ""}}
        self.assertTrue(self.job(request, 1)["ok"])
        event = json.loads((self.root / "event").read_text())
        self.assertEqual(event["end"], {"date": "2026-12-27"})
        request["eventId"] = "bm987654321"
        request["details"].update(date="2026-11-01", time="01:30", endTime="02:30", endDate="")
        with_env = self.env
        self.env = dict(with_env, TZ="America/New_York")
        self.assertFalse(self.job(request, 2)["ok"])
        writes = [entry for entry in self.log() if entry["method"] == "POST" and "/events?" in entry["url"]]
        self.assertEqual(len(writes), 1)

    def test_delete_requires_current_identity_and_series_review(self):
        self.login()
        event = dict(self.event, recurringEventId="series_1")
        master = dict(self.event, id="series_1", etag='"master"', recurrence=["RRULE:FREQ=WEEKLY"])
        (self.root / "event").write_text(json.dumps(event))
        (self.root / "master").write_text(json.dumps(master))
        request = {"operation": "series", "account": "reader@example.test", "eventId": "event_1",
                   "etag": '"rev1"', "uid": "uid@example.test", "organizer": "reader@example.test"}
        series = self.job(request, 1)
        self.assertTrue(series["ok"])
        self.assertTrue(series["rows"][0]["sourceId"].startswith("gcal:"))
        delete = dict(request, operation="delete", eventId="series_1", etag='"master"', notify=False)
        self.assertTrue(self.job(delete, 2)["ok"])
        self.assertFalse(self.job(dict(delete, etag='"stale"'), 3)["ok"])
        writes = [entry for entry in self.log() if entry["method"] == "DELETE"]
        self.assertEqual(len(writes), 1)
        self.assertIn("sendUpdates=none", writes[0]["url"])
        self.assertIn('If-Match: "master"', writes[0]["headers"])
        (self.root / "master").write_text(json.dumps(dict(master, iCalUID="other")))
        self.assertFalse(self.job(request, 4)["ok"])

    def test_nonorganizer_cannot_suppress_delete_notifications(self):
        self.login()
        (self.root / "event").write_text(json.dumps(dict(self.event, organizer={"email": "host@example.test"})))
        request = {"operation": "delete", "account": "reader@example.test", "eventId": "event_1",
                   "etag": '"rev1"', "uid": "uid@example.test", "organizer": "host@example.test", "notify": False}
        self.assertFalse(self.job(request, 1)["ok"])
        self.assertTrue(self.job(dict(request, notify=True), 2)["ok"])
        self.assertEqual(len([entry for entry in self.log() if entry["method"] == "DELETE"]), 1)

    def test_recurring_create_uses_timezone_and_validates_rule(self):
        self.login()
        request = {"operation": "create", "account": "reader@example.test", "eventId": "bm123456789",
                   "guests": [], "notify": False, "details": {"title": "Weekly review", "date": "2026-12-25",
                   "time": "09:00", "endTime": "10:00", "endDate": "", "location": "", "description": ""},
                   "recurrence": {"frequency": "weekly", "interval": "2", "days": "MO,FR", "count": "5"}}
        self.assertTrue(self.job(request, 1)["ok"])
        event = json.loads((self.root / "event").read_text())
        self.assertEqual(event["start"]["timeZone"], "UTC")
        self.assertEqual(event["recurrence"], ["RRULE:FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,FR;COUNT=5"])
        request["recurrence"]["until"] = "2027-02-01"
        self.assertFalse(self.job(request, 2)["ok"])
        request["recurrence"] = {"frequency": "weekly", "days": "MO,MO"}
        self.assertFalse(self.job(request, 3)["ok"])
        self.assertEqual(len([entry for entry in self.log() if entry["method"] == "POST" and "/events?" in entry["url"]]), 1)

    def test_recurring_until_is_utc_for_timed_events(self):
        self.login()
        request = {"operation": "create", "account": "reader@example.test", "eventId": "bm123456789",
                   "guests": [], "notify": False, "details": {"title": "Daily", "date": "2026-12-25",
                   "time": "09:00", "endTime": "10:00", "endDate": "", "location": "", "description": ""},
                   "recurrence": {"frequency": "weekdays", "until": "2026-12-31"}}
        self.env["TZ"] = "America/New_York"
        self.assertTrue(self.job(request, 1)["ok"])
        event = json.loads((self.root / "event").read_text())
        self.assertEqual(event["start"]["timeZone"], "America/New_York")
        self.assertEqual(event["recurrence"], ["RRULE:FREQ=WEEKLY;INTERVAL=1;BYDAY=MO,TU,WE,TH,FR;UNTIL=20270101T045959Z"])


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--curl":
        fake_curl()
    elif len(sys.argv) > 1 and sys.argv[1] == "--browser":
        fake_browser(sys.argv[2])
    else:
        unittest.main()
