import hashlib
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.parse
import urllib.request

HERE = Path(__file__).resolve()
BINARY = Path(os.environ.get("GCAL_BINARY", HERE.parent.parent / "bloodmail-gcal"))


def fake_browser(url):
    parsed = urllib.parse.urlsplit(url)
    assert parsed.scheme == "https" and parsed.netloc == "accounts.google.com"
    q = urllib.parse.parse_qs(parsed.query)
    scopes = set(q["scope"][0].split())
    basic = {"openid", "email", "https://www.googleapis.com/auth/calendar.events"}
    assert scopes in (basic, basic | {"https://www.googleapis.com/auth/calendar.calendarlist.readonly"})
    assert q["code_challenge_method"] == ["S256"]
    Path(os.environ["MOCK_CHALLENGE"]).write_text(q["code_challenge"][0])
    Path(os.environ["MOCK_CHALLENGE"] + ".scope").write_text(q["scope"][0])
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
        scope = Path(os.environ["MOCK_CHALLENGE"] + ".scope").read_text()
        if os.environ.get("MOCK_OMIT_DISCOVERY_SCOPE"):
            scope = "openid email https://www.googleapis.com/auth/calendar.events"
        result = {"access_token": os.environ.get("MOCK_TOKEN", "test-access"), "refresh_token": "test-refresh", "expires_in": 3600,
                  "scope": scope}
    elif url == "https://openidconnect.googleapis.com/v1/userinfo":
        result = {"email": os.environ.get("MOCK_EMAIL", "reader@example.test"), "email_verified": True}
    elif url == "https://oauth2.googleapis.com/revoke":
        status = 400 if os.environ.get("MOCK_REVOKE_FAIL") else 200
    elif url.startswith("https://www.googleapis.com/calendar/v3/users/me/calendarList?"):
        result = {"items": json.loads(os.environ.get("MOCK_CALENDARS", "[]"))}
        if os.environ.get("MOCK_FAIL_DISCOVERY"):
            status = 503
    elif url.startswith("https://www.googleapis.com/calendar/v3/calendars/"):
        event_path = Path(os.environ["MOCK_EVENT"])
        path = urllib.parse.urlsplit(url)
        calendar = urllib.parse.unquote(path.path.split("/")[4])
        if calendar != "primary":
            event_path = event_path.with_name("event-secondary")
        event = json.loads(event_path.read_text()) if event_path.exists() else {}
        invite_path = Path(os.environ["MOCK_INVITES"])
        invites = json.loads(invite_path.read_text()) if invite_path.exists() else []
        instance_path = invite_path.with_name("instance")
        query = urllib.parse.parse_qs(path.query)
        if method == "GET" and "iCalUID" in query:
            result = {"items": [e for e in invites if e.get("iCalUID") == query["iCalUID"][0]]}
            if os.environ.get("MOCK_INVITE_PAGINATE"):
                result["nextPageToken"] = "more"
        elif method == "GET" and path.path.endswith("/events/invite_1/instances"):
            original = query["originalStart"][0]
            if instance_path.exists():
                instance = json.loads(instance_path.read_text())
            else:
                kind = "date" if len(original) == 10 else "dateTime"
                instance = dict(invites[0], id="invite_instance_1", etag='"instance1"',
                                recurringEventId="invite_1", originalStartTime={kind: original})
                instance.pop("recurrence", None)
                instance_path.write_text(json.dumps(instance))
            if os.environ.get("MOCK_INVITE_BAD_INSTANCE"):
                instance["recurringEventId"] = "another_series"
            result = {"items": [instance]}
            if os.environ.get("MOCK_INVITE_DUP_INSTANCE"):
                result["items"].append(instance)
        elif method == "POST" and path.path.endswith("/events/event_1/move"):
            if os.environ.get("MOCK_MOVE_FAIL"):
                status = int(os.environ["MOCK_MOVE_FAIL"])
            elif f'If-Match: {event.get("etag")}' not in headers:
                status = 412
            else:
                result = dict(event, etag='"moved"')
        elif method == "POST" and path.path.endswith("/events/import"):
            payload = json.loads(body)
            result = dict(payload, id="invite_1", etag='"invite1"')
            invites.append(result)
            invite_path.write_text(json.dumps(invites))
        elif method == "PATCH" and path.path.endswith("/events/invite_instance_1"):
            instance = json.loads(instance_path.read_text())
            if f'If-Match: {instance["etag"]}' not in headers:
                status = 412
            else:
                instance.update(json.loads(body), etag='"instance2"')
                result = instance
                instance_path.write_text(json.dumps(instance))
        elif method == "PATCH" and path.path.endswith("/events/invite_1"):
            if not invites or f'If-Match: {invites[0]["etag"]}' not in headers or os.environ.get("MOCK_INVITE_STALE"):
                status = 412
            else:
                payload = json.loads(body)
                invites[0].update(payload, etag='"invite2"')
                result = invites[0]
                invite_path.write_text(json.dumps(invites))
        elif method == "GET" and path.path.endswith("/events"):
            if os.environ.get("MOCK_FAIL_ACCOUNT") and "Authorization: Bearer test-other" in headers:
                status = 503
            else:
                result = {"items": [event], "defaultReminders": json.loads(os.environ.get("MOCK_DEFAULTS", "[]"))}
        elif method == "GET" and path.path.endswith("/events/series_1"):
            master = event_path.with_name("master")
            if master.exists():
                result = json.loads(master.read_text())
            else:
                status = 404
        elif method == "PATCH" and path.path.endswith("/events/series_1"):
            master_path = event_path.with_name("master")
            master = json.loads(master_path.read_text())
            if f'If-Match: {master["etag"]}' not in headers:
                status = 412
            else:
                master.update(json.loads(body), etag='"master2"')
                master_path.write_text(json.dumps(master))
                result = master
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
                    answer = payload["attendees"][0]
                    for guest in event["attendees"]:
                        if guest["email"].lower() == answer["email"].lower():
                            guest["responseStatus"] = answer["responseStatus"]
                else:
                    for boundary in ("start", "end"):
                        value = payload.get(boundary, {})
                        if value.get("timeZone") and len(value.get("dateTime", "")) == 19:
                            from zoneinfo import ZoneInfo
                            value["dateTime"] = datetime.fromisoformat(value["dateTime"]).replace(
                                tzinfo=ZoneInfo(value["timeZone"])).isoformat()
                        if boundary in payload:
                            merged = dict(event.get(boundary, {}), **value)
                            payload[boundary] = {key: item for key, item in merged.items() if item is not None}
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
        (root / "gmail").mkdir()
        gmail = root / "gmail" / "bloodmail-gmail"
        gmail.write_text(f'#!{sys.executable}\n'
                         'import json, os, sys\n'
                         'assert sys.argv[1:] == ["--account", "reader@example.test", "send-as"]\n'
                         'print(open(os.environ["MOCK_SEND_AS_FILE"]).read())\n')
        gmail.chmod(0o700)
        (root / "send-as").write_text(json.dumps([{"email": "reader@example.test"}]))
        for name, mode in (("curl", "--curl"), ("xdg-open", "--browser")):
            script = root / "bin" / name
            script.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{HERE}" {mode} "$@"\n')
            script.chmod(0o700)
        (root / "bin" / "secret-tool").symlink_to(HERE.parents[2] / "tests" / "fake-google-secret-tool")
        notify = root / "bin" / "notify-send"
        notify.write_text(f'#!/bin/sh\n[ ! -e "{root}/notify-fail" ] || exit 1\n'
                          f'printf "%s\\n" "$*" >> "{root}/notify"\n'
                          f'[ ! -e "{root}/notify-click" ] || echo default\n')
        notify.chmod(0o700)
        (root / "desktop").mkdir()
        (root / "desktop" / "calendar-notify-worker").symlink_to(HERE.parents[2] / "desktop" / "calendar-notify-worker")
        launcher = root / "run-linux"
        launcher.write_text(f'#!/bin/sh\ntouch "{root}/opened"\n')
        launcher.chmod(0o700)
        self.env = dict(os.environ, HOME=str(root / "home"), XDG_DATA_HOME=str(root / "data"),
                        BLOODMAIL_GCAL_DIR=str(root / "gcal"), BLOODMAIL_DIR=str(root / "app"), BLOODMAIL_ROOT=str(root),
                        PATH=str(root / "bin") + ":/usr/bin:/bin",
                        TZ="UTC",
                        BLOODMAIL_NOTIFICATIONS="1",
                        MOCK_CHALLENGE=str(root / "challenge"), MOCK_LOG=str(root / "log"),
                        MOCK_EVENT=str(root / "event"), MOCK_NOTIFY=str(root / "notify"),
                        MOCK_INVITES=str(root / "invites"), MOCK_SEND_AS_FILE=str(root / "send-as"))
        for name in ("DBUS_SESSION_BUS_ADDRESS", "WAYLAND_DISPLAY", "DISPLAY", "XDG_RUNTIME_DIR"):
            self.env.pop(name, None)
        self.env.update(DBUS_SESSION_BUS_ADDRESS="synthetic", MOCK_KEYRING=str(root / "keyring"))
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
        if request.get("operation") == "remind":
            deadline = time.monotonic() + 5
            while list((self.root / "app").glob("calendar-notify-*.request")) and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertFalse(list((self.root / "app").glob("calendar-notify-*.request")))
        result = Path(str(base) + ".result")
        self.assertTrue(result.exists())
        self.assertFalse(file.exists())
        return json.loads(result.read_text())

    def login(self):
        self.call("login", "reader@example.test")

    def enable_discovery(self):
        self.login()
        self.call("enable-calendars", "reader@example.test")
        self.env["MOCK_CALENDARS"] = json.dumps([
            {"id": "reader@example.test", "summary": "Primary", "primary": True, "accessRole": "owner", "selected": True},
            {"id": "team@example.test", "summary": "Team", "accessRole": "writer", "selected": True},
            {"id": "read@example.test", "summary": "Read only", "accessRole": "reader", "selected": False},
            {"id": "busy@example.test", "summary": "Busy", "accessRole": "freeBusyReader"},
        ])
        (self.root / "event-secondary").write_text(json.dumps(self.event))

    def test_keyring_required_and_legacy_migration_is_safe(self):
        path = self.root / "gcal" / "account.json"
        disk = json.loads(path.read_text())
        self.assertTrue(disk["keyring"])
        self.assertFalse(disk["client_secret"] or disk["access_token"] or disk["refresh_token"])
        original = path.read_bytes()
        result = self.call("login", "reader@example.test", ok=False,
                           env=dict(self.env, MOCK_KEYRING_FAIL_LOOKUP="1"))
        self.assertIn("BLOODMAIL_GOOGLE_KEYRING_UNAVAILABLE", result.stderr.splitlines())
        self.assertEqual(path.read_bytes(), original)
        item = self.root / "keyring" / hashlib.sha256(str(path).encode()).hexdigest()
        legacy = json.loads(item.read_text())
        legacy["keyring"] = False
        path.write_text(json.dumps(legacy))
        original = path.read_bytes()
        client = self.root / "client.json"
        env = dict(self.env)
        env.pop("DBUS_SESSION_BUS_ADDRESS")
        result = self.call("setup", str(client), ok=False, env=env)
        self.assertIn("Secret Service", result.stderr)
        self.assertIn("BLOODMAIL_GOOGLE_KEYRING_UNAVAILABLE", result.stderr.splitlines())
        self.assertEqual(path.read_bytes(), original)
        result = self.call("setup", str(client), ok=False, env=dict(self.env, MOCK_KEYRING_FAIL_STORE="1"))
        self.assertIn("BLOODMAIL_GOOGLE_KEYRING_UNAVAILABLE", result.stderr.splitlines())
        self.assertEqual(path.read_bytes(), original)
        self.call("setup", str(client))
        disk = json.loads(path.read_text())
        self.assertTrue(disk["keyring"])
        self.assertFalse(disk["client_secret"] or disk["access_token"] or disk["refresh_token"])
        self.assertEqual(json.loads(item.read_text())["client_secret"], legacy["client_secret"])

    def test_login_requires_keyring_before_opening_browser(self):
        env = dict(self.env)
        env.pop("DBUS_SESSION_BUS_ADDRESS")
        result = self.call("login", "reader@example.test", ok=False, env=env)
        self.assertIn("Secret Service", result.stderr)
        self.assertFalse((self.root / "challenge").exists())
        self.assertFalse((self.root / "gcal" / "account-reader@example.test.json").exists())

    def test_discovery_requires_consent_and_preserves_login_on_failure(self):
        self.login()
        self.call("enable-calendars", "reader@example.test", ok=False,
                  env=dict(self.env, MOCK_OMIT_DISCOVERY_SCOPE="1"))
        self.assertEqual(json.loads(self.call("accounts").stdout)["accounts"], ["reader@example.test"])
        result = self.job({"operation": "sync", "from": "2026-12-25", "to": "2026-12-25"}, 1)
        self.assertTrue(result["ok"])
        self.assertFalse(any("calendarList?" in item["url"] for item in self.log()))
        sources = json.loads((self.root / "app" / "gcal-calendars.json").read_text())["sources"]
        self.assertEqual([source["id"] for source in sources], ["primary"])

    def test_discovered_calendars_are_scoped_and_read_only_is_enforced(self):
        self.enable_discovery()
        result = self.job({"operation": "sync", "from": "2026-12-25", "to": "2026-12-25"}, 1)
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["rows"]), 3)
        primary, team, readonly = result["rows"]
        self.assertEqual(primary["sourceId"].count(":"), 3)
        self.assertTrue(team["sourceId"].endswith(":team%40example.test"))
        self.assertTrue(team["canEdit"])
        self.assertFalse(readonly["canEdit"] or readonly["canReply"] or readonly["canDelete"])
        sources = json.loads((self.root / "app" / "gcal-calendars.json").read_text())["sources"]
        self.assertEqual([s["id"] for s in sources], ["primary", "team@example.test", "read@example.test"])
        self.assertFalse(sources[2]["selected"])
        request = {"operation": "patch", "account": "reader@example.test", "calendarId": "team@example.test",
                   "eventId": "event_1", "etag": '"rev1"', "uid": "uid@example.test",
                   "organizer": "reader@example.test", "guests": ["guest@example.test"], "notify": True}
        self.assertTrue(self.job(request, 2)["ok"])
        writes = [e for e in self.log() if e["method"] == "PATCH"]
        self.assertEqual(len(writes), 1)
        self.assertIn("/calendars/team%40example.test/events/event_1", writes[0]["url"])
        request["calendarId"] = "read@example.test"
        self.assertFalse(self.job(request, 3)["ok"])
        request["calendarId"] = "../primary"
        self.assertFalse(self.job(request, 4)["ok"])
        self.assertEqual(len([e for e in self.log() if e["method"] == "PATCH"]), 1)

    def test_transfer_requires_same_account_writable_destination_and_owned_master(self):
        self.enable_discovery()
        self.event["eventType"] = "default"
        (self.root / "event").write_text(json.dumps(self.event))
        request = {"operation":"move", "account":"reader@example.test", "calendarId":"primary",
                   "destination":"team@example.test", "eventId":"event_1", "etag":'"rev1"',
                   "uid":"uid@example.test", "organizer":"reader@example.test"}
        self.assertTrue(self.job(request, 1)["ok"])
        moves = [e for e in self.log() if e["method"] == "POST" and "/move?" in e["url"]]
        self.assertEqual(len(moves), 1)
        self.assertIn("destination=team%40example.test", moves[0]["url"])
        self.assertIn('If-Match: "rev1"', moves[0]["headers"])
        self.assertFalse(self.job(dict(request, destination="read@example.test"), 2)["ok"])
        self.assertFalse(self.job(dict(request, destination="primary"), 3)["ok"])
        self.assertFalse(self.job(dict(request, etag='"stale"'), 4)["ok"])
        self.event["recurringEventId"] = "series_1"
        (self.root / "event").write_text(json.dumps(self.event))
        self.assertFalse(self.job(request, 5)["ok"])
        self.event.pop("recurringEventId")
        self.event["eventType"] = "fromGmail"
        (self.root / "event").write_text(json.dumps(self.event))
        self.assertFalse(self.job(request, 6)["ok"])
        self.event.pop("eventType")
        (self.root / "event").write_text(json.dumps(self.event))
        self.assertTrue(self.job(request, 7)["ok"])
        self.event["organizer"]["self"] = False
        (self.root / "event").write_text(json.dumps(self.event))
        self.assertFalse(self.job(request, 8)["ok"])
        self.assertEqual(len([e for e in self.log() if e["method"] == "POST" and "/move?" in e["url"]]), 2)

    def test_edit_and_transfer_preflights_and_uses_updated_revision(self):
        self.enable_discovery()
        request = {"operation": "patch-move", "account": "reader@example.test", "calendarId": "primary",
                   "destination": "team@example.test", "eventId": "event_1", "etag": '"rev1"',
                   "uid": "uid@example.test", "organizer": "reader@example.test", "updateGuests": False,
                   "notify": True, "details": {"title": "Updated", "date": "2026-12-25", "time": "09:00",
                       "endTime": "10:00", "endDate": "", "location": "Room", "description": ""}}
        self.assertFalse(self.job(dict(request, destination="read@example.test"), 1)["ok"])
        self.assertFalse([e for e in self.log() if e["method"] in ("PATCH", "POST") and "/calendar/v3/" in e["url"]])
        self.assertTrue(self.job(request, 2)["ok"])
        writes = [e for e in self.log() if "/calendar/v3/" in e["url"] and e["method"] in ("PATCH", "POST")]
        self.assertEqual([e["method"] for e in writes], ["PATCH", "POST"])
        self.assertIn('If-Match: "next"', writes[1]["headers"])
        self.assertIn("sendUpdates=all", writes[0]["url"])
        self.assertIn("sendUpdates=all", writes[1]["url"])

    def test_edit_and_transfer_reports_partial_success_and_refuses_series(self):
        self.enable_discovery()
        request = {"operation": "patch-move", "account": "reader@example.test", "calendarId": "primary",
                   "destination": "team@example.test", "eventId": "event_1", "etag": '"rev1"',
                   "uid": "uid@example.test", "organizer": "reader@example.test", "updateGuests": False,
                   "notify": False, "details": {"title": "Updated", "date": "2026-12-25", "time": "09:00",
                       "endTime": "10:00", "endDate": "", "location": "Room", "description": ""}}
        series = dict(self.event, recurrence=["RRULE:FREQ=WEEKLY"])
        (self.root / "event").write_text(json.dumps(series))
        self.assertFalse(self.job(request, 1)["ok"])
        self.assertFalse([e for e in self.log() if e["method"] == "PATCH"])
        (self.root / "event").write_text(json.dumps(self.event))
        self.env["MOCK_MOVE_FAIL"] = "503"
        result = self.job(request, 2)
        self.assertFalse(result["ok"])
        self.assertIn("Changes were saved", result["error"])
        self.assertIn("unconfirmed", result["error"])
        self.assertEqual(json.loads((self.root / "event").read_text())["summary"], "Updated")

    def test_drag_guards_scope_revision_and_timezone(self):
        self.login()
        request = {"operation": "drag", "account": "reader@example.test", "eventId": "event_1",
                   "etag": '"rev1"', "uid": "uid@example.test", "organizer": "reader@example.test",
                   "updateGuests": False, "notify": False, "details": {"title": "Review", "date": "2026-12-26",
                       "time": "09:30", "endTime": "10:30", "endDate": "", "location": "Room", "description": ""}}
        (self.root / "event").write_text(json.dumps(dict(self.event, recurrence=["RRULE:FREQ=DAILY"])))
        self.assertFalse(self.job(request, 1)["ok"])
        (self.root / "event").write_text(json.dumps(dict(self.event, recurringEventId="series_1")))
        self.assertTrue(self.job(request, 2)["ok"])
        writes = [e for e in self.log() if e["method"] == "PATCH"]
        self.assertEqual(len(writes), 1)
        self.assertIn("sendUpdates=none", writes[0]["url"])
        self.assertEqual(set(json.loads(writes[0]["body"])), {"start", "end"})
        self.assertFalse(self.job(request, 3)["ok"])
        named = dict(self.event, start={"dateTime": "2026-03-07T01:30:00-05:00", "timeZone": "America/New_York"},
                     end={"dateTime": "2026-03-07T03:30:00-05:00", "timeZone": "America/New_York"})
        (self.root / "event").write_text(json.dumps(named))
        self.env["TZ"] = "America/New_York"
        dst = dict(request, details=dict(request["details"], date="2026-03-08", time="02:30", endTime="04:30"))
        self.assertFalse(self.job(dst, 4)["ok"])
        dst = dict(request, details=dict(request["details"], date="2026-11-01", time="01:30", endTime="03:30"))
        self.assertFalse(self.job(dst, 5)["ok"])
        self.assertEqual(len([e for e in self.log() if e["method"] == "PATCH"]), 1)
        valid = dict(request, details=dict(request["details"], date="2026-03-09", time="01:30", endTime="03:30"))
        self.assertTrue(self.job(valid, 6)["ok"])
        saved = json.loads((self.root / "event").read_text())
        self.assertEqual(saved["start"]["dateTime"], "2026-03-09T01:30:00-04:00")

    def test_drag_requires_explicit_guest_notification_choice(self):
        self.login()
        request = {"operation": "drag", "account": "reader@example.test", "eventId": "event_1",
                   "etag": '"rev1"', "uid": "uid@example.test", "organizer": "reader@example.test",
                   "updateGuests": False, "details": {"title": "Review", "date": "2026-12-26",
                       "time": "09:30", "endTime": "10:30", "endDate": "", "location": "Room", "description": ""}}
        self.assertFalse(self.job(request, 1)["ok"])
        self.assertFalse(any(entry["method"] == "PATCH" for entry in self.log()))
        self.assertTrue(self.job(dict(request, notify=True), 2)["ok"])
        writes = [entry for entry in self.log() if entry["method"] == "PATCH"]
        self.assertEqual(len(writes), 1)
        self.assertIn("sendUpdates=all", writes[0]["url"])
        self.assertEqual(set(json.loads(writes[0]["body"])), {"start", "end"})

    def test_edit_series_checks_identity_and_limits_repeat_changes(self):
        self.login()
        occurrence = dict(self.event, recurringEventId="series_1")
        master = dict(self.event, id="series_1", etag='"master1"', recurrence=["RRULE:FREQ=WEEKLY;INTERVAL=2;COUNT=5"])
        (self.root / "event").write_text(json.dumps(occurrence))
        (self.root / "master").write_text(json.dumps(master))
        identity = {"account": "reader@example.test", "eventId": "event_1", "etag": '"rev1"',
                    "uid": "uid@example.test", "organizer": "reader@example.test"}
        result = self.job(dict(identity, operation="edit-series"), 1)
        self.assertTrue(result["ok"])
        self.assertEqual(result["rows"][0]["simpleRepeat"]["interval"], "2")
        repeat = {"frequency": "daily", "interval": "3", "count": "7"}
        self.assertFalse(self.job(dict(identity, operation="patch", updateGuests=False, notify=False, recurrence=repeat), 2)["ok"])
        series = dict(identity, operation="patch", eventId="series_1", etag='"master1"', updateGuests=False,
                      notify=False, recurrence=repeat)
        self.assertTrue(self.job(series, 3)["ok"])
        self.assertEqual(json.loads((self.root / "master").read_text())["recurrence"], ["RRULE:FREQ=DAILY;INTERVAL=3;COUNT=7"])
        master.update(etag='"master2"', recurrence=["RRULE:FREQ=WEEKLY;BYDAY=MO,WE"])
        (self.root / "master").write_text(json.dumps(master))
        self.assertFalse(self.job(dict(series, etag='"master2"'), 4)["ok"])
        master.update(iCalUID="different@example.test")
        (self.root / "master").write_text(json.dumps(master))
        self.assertFalse(self.job(dict(identity, operation="edit-series"), 5)["ok"])

    def test_calendar_availability_and_visibility_are_validated_and_preserved(self):
        self.login()
        identity = {"account": "reader@example.test", "eventId": "event_1", "etag": '"rev1"',
                    "uid": "uid@example.test", "organizer": "reader@example.test", "operation": "patch",
                    "updateGuests": False, "notify": False}
        self.assertFalse(self.job(dict(identity, transparency="invalid"), 1)["ok"])
        self.assertFalse(self.job(dict(identity, operation="drag", visibility="private"), 2)["ok"])
        self.assertFalse(any(entry["method"] == "PATCH" for entry in self.log()))
        self.assertTrue(self.job(dict(identity, transparency="transparent", visibility="private"), 3)["ok"])
        writes = [entry for entry in self.log() if entry["method"] == "PATCH"]
        self.assertEqual(json.loads(writes[0]["body"]), {"transparency": "transparent", "visibility": "private"})
        saved = json.loads((self.root / "event").read_text())
        self.assertEqual(saved["summary"], "Review")
        self.assertEqual(saved["visibility"], "private")

    def test_meet_requires_fresh_calendar_capability_and_preserves_existing_conferences(self):
        self.enable_discovery()
        identity = {"account": "reader@example.test", "eventId": "event_1", "etag": '"rev1"',
                    "uid": "uid@example.test", "organizer": "reader@example.test", "operation": "patch",
                    "updateGuests": False, "notify": False, "meetRequest": "bm123456789"}
        self.assertFalse(self.job(identity, 1)["ok"])
        calendars = json.loads(self.env["MOCK_CALENDARS"])
        calendars[0]["conferenceProperties"] = {"allowedConferenceSolutionTypes": ["hangoutsMeet"]}
        self.env["MOCK_CALENDARS"] = json.dumps(calendars)
        self.assertTrue(self.job(identity, 2)["ok"])
        writes = [entry for entry in self.log() if entry["method"] == "PATCH"]
        self.assertEqual(len(writes), 1)
        self.assertIn("conferenceDataVersion=1", writes[0]["url"])
        self.assertEqual(json.loads(writes[0]["body"])["conferenceData"]["createRequest"],
                         {"requestId": "bm123456789", "conferenceSolutionKey": {"type": "hangoutsMeet"}})
        self.assertFalse(self.job(dict(identity, etag='"next"'), 3)["ok"])
        self.assertEqual(len([entry for entry in self.log() if entry["method"] == "PATCH"]), 1)

    def test_recurring_time_zone_create_and_series_edit_preserve_instants(self):
        self.login()
        create = {"operation": "create", "account": "reader@example.test", "eventId": "bm123456789", "notify": False,
                  "guests": [], "timeZone": "Europe/Paris", "recurrence": {"frequency": "weekly", "interval": "1"},
                  "details": {"title": "Meeting", "date": "2026-12-25", "time": "09:00", "endTime": "10:00",
                              "endDate": "", "location": "", "description": ""}}
        self.assertFalse(self.job(dict(create, timeZone="../../etc/passwd"), 1)["ok"])
        self.assertTrue(self.job(create, 2)["ok"])
        created = json.loads((self.root / "event").read_text())
        self.assertEqual(created["start"]["timeZone"], "Europe/Paris")
        self.assertEqual(created["start"]["dateTime"], "2026-12-25T09:00:00+00:00")
        master = dict(self.event, id="series_1", etag='"master1"', recurrence=["RRULE:FREQ=WEEKLY"],
                      start={"dateTime": "2026-12-25T09:00:00Z", "timeZone": "UTC"},
                      end={"dateTime": "2026-12-25T10:00:00Z", "timeZone": "UTC"})
        (self.root / "master").write_text(json.dumps(master))
        patch = {"operation": "patch", "account": "reader@example.test", "eventId": "series_1", "etag": '"master1"',
                 "uid": "uid@example.test", "organizer": "reader@example.test", "updateGuests": False,
                 "notify": False, "timeZone": "America/New_York"}
        self.assertTrue(self.job(patch, 3)["ok"])
        saved = json.loads((self.root / "master").read_text())
        self.assertEqual(saved["start"], {"dateTime": "2026-12-25T09:00:00Z", "timeZone": "America/New_York"})
        self.assertEqual(saved["end"]["dateTime"], "2026-12-25T10:00:00Z")
        self.assertEqual(saved["recurrence"], ["RRULE:FREQ=WEEKLY"])
        self.assertFalse(self.job(dict(patch, eventId="event_1", etag=created["etag"], uid="new@example.test"), 4)["ok"])
        (self.root / "master").write_text(json.dumps(master))
        details = {"title": "Review", "date": "2026-12-26", "time": "11:00", "endTime": "12:00",
                   "endDate": "", "location": "Room", "description": ""}
        self.assertTrue(self.job(dict(patch, timeZone="Europe/Paris", details=details), 5)["ok"])
        saved = json.loads((self.root / "master").read_text())
        self.assertEqual(saved["start"], {"dateTime": "2026-12-26T11:00:00Z", "timeZone": "Europe/Paris"})
        self.assertEqual(saved["end"], {"dateTime": "2026-12-26T12:00:00Z", "timeZone": "Europe/Paris"})

    def test_single_and_occurrence_time_zone_changes_preserve_instants(self):
        self.login()
        details = {"title": "Meeting", "date": "2026-12-25", "time": "09:00", "endTime": "10:00",
                   "endDate": "", "location": "", "description": ""}
        create = {"operation": "create", "account": "reader@example.test", "eventId": "bm123456789",
                  "notify": False, "guests": [], "timeZone": "Europe/Paris", "details": details}
        self.assertTrue(self.job(create, 1)["ok"])
        created = json.loads((self.root / "event").read_text())
        self.assertEqual(created["start"], {"dateTime": "2026-12-25T09:00:00+00:00", "timeZone": "Europe/Paris"})
        self.assertFalse(self.job(dict(create, details=dict(details, time="", endTime="")), 2)["ok"])
        request = {"operation": "patch", "account": "reader@example.test", "eventId": "event_1", "etag": '"rev1"',
                   "uid": "uid@example.test", "organizer": "reader@example.test", "updateGuests": False,
                   "notify": False, "timeZone": "America/New_York"}
        for index, recurring in enumerate((False, True), 3):
            event = dict(self.event, start={"dateTime": "2026-12-25T09:00:00Z", "timeZone": "UTC"},
                         end={"dateTime": "2026-12-25T10:00:00Z", "timeZone": "UTC"})
            if recurring:
                event["recurringEventId"] = "series_1"
            (self.root / "event").write_text(json.dumps(event))
            self.assertTrue(self.job(request, index)["ok"])
            saved = json.loads((self.root / "event").read_text())
            self.assertEqual(saved["start"], {"dateTime": "2026-12-25T09:00:00Z", "timeZone": "America/New_York"})
            self.assertEqual(saved["end"], {"dateTime": "2026-12-25T10:00:00Z", "timeZone": "America/New_York"})
            self.assertEqual(saved.get("recurringEventId"), event.get("recurringEventId"))
        all_day = dict(self.event, start={"date": "2026-12-25"}, end={"date": "2026-12-26"})
        (self.root / "event").write_text(json.dumps(all_day))
        self.assertFalse(self.job(request, 5)["ok"])

    def test_simple_repeat_edit_preserves_exclusions_and_additions(self):
        self.login()
        extras = ["EXDATE:20261228T090000Z", "RDATE:20261229T090000Z"]
        master = dict(self.event, id="series_1", etag='"master1"',
                      recurrence=["RRULE:FREQ=WEEKLY;INTERVAL=1;COUNT=5", *extras],
                      start={"dateTime": "2026-12-25T09:00:00Z", "timeZone": "UTC"},
                      end={"dateTime": "2026-12-25T10:00:00Z", "timeZone": "UTC"})
        (self.root / "master").write_text(json.dumps(master))
        request = {"operation": "patch", "account": "reader@example.test", "eventId": "series_1",
                   "etag": '"master1"', "uid": "uid@example.test", "organizer": "reader@example.test",
                   "updateGuests": False, "notify": False,
                   "recurrence": {"frequency": "monthly", "interval": "2", "count": "4"}}
        self.assertTrue(self.job(request, 1)["ok"])
        saved = json.loads((self.root / "master").read_text())
        self.assertEqual(saved["recurrence"], ["RRULE:FREQ=MONTHLY;INTERVAL=2;COUNT=4", *extras])
        master["recurrence"].append("RRULE:FREQ=DAILY")
        (self.root / "master").write_text(json.dumps(master))
        self.assertFalse(self.job(request, 2)["ok"])
        master["recurrence"].pop()
        (self.root / "master").write_text(json.dumps(master))
        clear = dict(request, clearRecurrence=True, timeZone="Europe/Paris")
        del clear["recurrence"]
        self.assertTrue(self.job(clear, 3)["ok"])
        saved = json.loads((self.root / "master").read_text())
        self.assertEqual(saved["recurrence"], [])
        self.assertEqual(saved["start"]["timeZone"], "Europe/Paris")

    def test_discovery_failure_and_revoked_write_role_do_not_write(self):
        self.enable_discovery()
        self.env["MOCK_FAIL_DISCOVERY"] = "1"
        self.assertFalse(self.job({"operation": "sync", "from": "2026-12-25", "to": "2026-12-25"}, 1)["ok"])
        request = {"operation": "create", "account": "reader@example.test", "calendarId": "team@example.test",
                   "eventId": "bm123456789", "notify": False, "guests": [], "details": {
                       "title": "New", "date": "2026-12-25", "time": "09:00", "endTime": "10:00",
                       "endDate": "", "location": "", "description": ""}}
        self.assertFalse(self.job(request, 2)["ok"])
        del self.env["MOCK_FAIL_DISCOVERY"]
        calendars = json.loads(self.env["MOCK_CALENDARS"])
        calendars[1]["accessRole"] = "reader"
        self.env["MOCK_CALENDARS"] = json.dumps(calendars)
        self.assertFalse(self.job(request, 3)["ok"])
        self.assertFalse(any(e["method"] in ("POST", "PATCH", "DELETE") and "/events" in e["url"] for e in self.log()))

    def test_secondary_calendar_creation_and_invitation_are_explicitly_targeted(self):
        self.enable_discovery()
        create = {"operation": "create", "account": "reader@example.test", "calendarId": "team@example.test",
                  "eventId": "bm123456789", "notify": False, "guests": [], "details": {
                      "title": "New", "date": "2026-12-25", "time": "09:00", "endTime": "10:00",
                      "endDate": "", "location": "", "description": ""}}
        self.assertTrue(self.job(create, 1)["ok"])
        invite = {"mailbox": "imap:0123456789abcdef|guest@example.test", "uid": "meeting@example.test",
                  "organizer": "host@example.test", "sequence": 1, "answer": "yes", "title": "Meeting",
                  "start": "2026-12-28T14:00:00Z", "end": "2026-12-28T15:00:00Z"}
        request = {"operation": "import-invite", "account": "reader@example.test", "calendarId": "team@example.test",
                   "invitation": invite}
        self.assertTrue(self.job(request, 2)["ok"])
        writes = [e for e in self.log() if e["method"] in ("POST", "PATCH", "DELETE") and "/events" in e["url"]]
        self.assertEqual(len(writes), 2)
        self.assertTrue(all("/calendars/team%40example.test/events" in e["url"] for e in writes))
        request["calendarId"] = "read@example.test"
        self.assertFalse(self.job(request, 3)["ok"])

    def test_private_invitation_import_update_and_remove(self):
        self.login()
        invite = {"mailbox": "imap:0123456789abcdef|guest@example.test", "uid": "meeting@example.test",
                  "organizer": "host@example.test", "sequence": 2, "answer": "yes",
                  "title": 'Review "日本語"', "description": "Line one\nLine two", "location": "Room",
                  "start": "2026-12-28T14:00:00Z", "end": "2026-12-28T15:00:00Z"}
        request = {"operation": "import-invite", "account": "reader@example.test", "invitation": invite}
        self.assertEqual(self.job(request, 1)["status"], "saved")
        writes = [e for e in self.log() if e["method"] in ("POST", "PATCH") and "/events" in e["url"]]
        self.assertEqual(len(writes), 1)
        payload = json.loads(writes[0]["body"])
        self.assertTrue(writes[0]["url"].endswith("/events/import"))
        self.assertEqual(payload["iCalUID"], invite["uid"])
        self.assertEqual(payload["organizer"], {"email": invite["organizer"]})
        self.assertEqual(payload["visibility"], "private")
        self.assertEqual(payload["attendees"], [{"email": "reader@example.test", "responseStatus": "accepted"}])
        self.assertEqual(payload["extendedProperties"]["private"]["bloodmailMailbox"], invite["mailbox"])
        self.assertEqual(payload["description"], invite["description"])
        invite.update(sequence=3, answer="maybe")
        self.assertEqual(self.job(request, 2)["status"], "saved")
        patch = [e for e in self.log() if e["method"] == "PATCH"][-1]
        self.assertIn("sendUpdates=none", patch["url"])
        self.assertIn('If-Match: "invite1"', patch["headers"])
        patch_body = json.loads(patch["body"])
        self.assertTrue(patch_body["attendeesOmitted"])
        self.assertEqual(patch_body["attendees"], [{"email": "reader@example.test", "responseStatus": "tentative"}])
        invite.update(sequence=1, answer="no")
        self.assertEqual(self.job(request, 3)["status"], "newer")
        invite.update(sequence=4)
        self.assertEqual(self.job(request, 4)["status"], "removed")
        self.assertEqual(json.loads((self.root / "invites").read_text())[0]["status"], "cancelled")

    def test_invitation_import_refuses_ambiguous_or_unowned_copies(self):
        self.login()
        invite = {"mailbox": "imap|guest@example.test", "uid": "meeting@example.test",
                  "organizer": "host@example.test", "sequence": 0, "answer": "no"}
        request = {"operation": "import-invite", "account": "reader@example.test", "invitation": invite}
        self.assertEqual(self.job(request, 1)["status"], "absent")
        existing = {"id": "invite_1", "etag": '"invite1"', "iCalUID": invite["uid"],
                    "organizer": {"email": invite["organizer"]}}
        path = self.root / "invites"
        path.write_text(json.dumps([existing]))
        self.assertEqual(self.job(request, 2)["status"], "existing")
        path.write_text(json.dumps([dict(existing, organizer={"email": "other@example.test"})]))
        self.assertFalse(self.job(request, 3)["ok"])
        path.write_text(json.dumps([existing, existing]))
        self.assertFalse(self.job(request, 4)["ok"])
        path.write_text(json.dumps([existing]))
        path.write_text(json.dumps([dict(existing, extendedProperties={"private": {
            "bloodmailMailbox": "imap|another@example.test", "bloodmailSequence": "0"}})]))
        self.assertEqual(self.job(request, 5)["status"], "existing")
        path.write_text(json.dumps([dict(existing, extendedProperties={"private": {
            "bloodmailMailbox": invite["mailbox"], "bloodmailSequence": "0"}})]))
        self.env["MOCK_INVITE_STALE"] = "1"
        self.assertFalse(self.job(request, 6)["ok"])
        del self.env["MOCK_INVITE_STALE"]
        path.write_text(json.dumps([existing]))
        self.env["MOCK_INVITE_PAGINATE"] = "1"
        self.assertFalse(self.job(request, 7)["ok"])
        writes = [e for e in self.log() if e["method"] in ("POST", "PATCH") and "/events" in e["url"]]
        self.assertEqual(len(writes), 1)
        self.assertEqual(writes[0]["method"], "PATCH")

    def test_recurring_invitation_preserves_rule_exclusions_and_targets_exact_instance(self):
        self.login()
        invite = {"mailbox": "imap|guest@example.test", "uid": "series@example.test",
                  "organizer": "host@example.test", "sequence": 1, "answer": "yes",
                  "title": "Weekly", "start": "2026-12-28T14:00:00Z", "end": "2026-12-28T15:00:00Z",
                  "scope": "series", "recurrence": "FREQ=WEEKLY;BYDAY=MO;COUNT=4",
                  "zone": "Europe/Berlin", "exclusions": ["2027-01-04T14:00:00Z"]}
        request = {"operation": "import-invite", "account": "reader@example.test", "invitation": invite}
        self.assertEqual(self.job(request, 1)["status"], "saved")
        master = json.loads((self.root / "invites").read_text())[0]
        self.assertEqual(master["recurrence"], ["RRULE:FREQ=WEEKLY;BYDAY=MO;COUNT=4", "EXDATE:20270104T140000Z"])
        self.assertEqual(master["start"]["timeZone"], "Europe/Berlin")
        occurrence = dict(invite, scope="occurrence", recurrence="", zone="", exclusions=[],
                          originalStart="2027-01-11T14:00:00Z", start="2027-01-11T15:00:00Z",
                          end="2027-01-11T16:00:00Z", sequence=2)
        request["invitation"] = occurrence
        self.assertEqual(self.job(request, 2)["status"], "saved")
        self.assertEqual(json.loads((self.root / "invites").read_text())[0], master)
        writes = [e for e in self.log() if e["method"] == "PATCH"]
        self.assertEqual(len(writes), 1)
        self.assertIn("/events/invite_instance_1?sendUpdates=none", writes[0]["url"])
        self.assertNotIn("recurrence", json.loads(writes[0]["body"]))
        self.assertIn('If-Match: "instance1"', writes[0]["headers"])
        occurrence.update(answer="no", sequence=3)
        self.assertEqual(self.job(request, 3)["status"], "removed")
        self.assertEqual(json.loads((self.root / "invites").read_text())[0], master)
        self.assertEqual(json.loads((self.root / "instance").read_text())["status"], "cancelled")

    def test_occurrence_never_creates_or_changes_a_series_and_scope_must_match(self):
        self.login()
        invite = {"mailbox": "imap|guest@example.test", "uid": "series@example.test",
                  "organizer": "host@example.test", "sequence": 1, "answer": "yes",
                  "title": "Meeting", "start": "2026-12-28T14:00:00Z", "end": "2026-12-28T15:00:00Z",
                  "scope": "occurrence", "originalStart": "2026-12-28T14:00:00Z"}
        request = {"operation": "import-invite", "account": "reader@example.test", "invitation": invite}
        self.assertFalse(self.job(request, 1)["ok"])
        invite.update(scope="series", originalStart="", recurrence="FREQ=WEEKLY", zone="UTC")
        self.assertTrue(self.job(request, 2)["ok"])
        invite.update(scope="single", recurrence="", zone="")
        self.assertFalse(self.job(request, 3)["ok"])
        invite.update(scope="occurrence", originalStart="2026-12-28T14:00:00Z")
        self.env["MOCK_INVITE_BAD_INSTANCE"] = "1"
        self.assertFalse(self.job(request, 4)["ok"])
        del self.env["MOCK_INVITE_BAD_INSTANCE"]
        self.env["MOCK_INVITE_DUP_INSTANCE"] = "1"
        self.assertFalse(self.job(request, 5)["ok"])
        writes = [e for e in self.log() if e["method"] == "PATCH"]
        self.assertEqual(writes, [])

    def test_all_day_series_and_occurrence_use_civil_dates(self):
        self.login()
        invite = {"mailbox": "imap|guest@example.test", "uid": "days@example.test",
                  "organizer": "host@example.test", "sequence": 1, "answer": "maybe",
                  "title": "All day", "start": "2026-12-28", "end": "2026-12-29",
                  "scope": "series", "recurrence": "FREQ=DAILY;COUNT=4",
                  "exclusions": ["2026-12-30"]}
        request = {"operation": "import-invite", "account": "reader@example.test", "invitation": invite}
        self.assertEqual(self.job(request, 1)["status"], "saved")
        master = json.loads((self.root / "invites").read_text())[0]
        self.assertEqual(master["recurrence"], ["RRULE:FREQ=DAILY;COUNT=4", "EXDATE;VALUE=DATE:20261230"])
        self.assertEqual(master["start"], {"date": "2026-12-28"})
        invite.update(scope="occurrence", recurrence="", exclusions=[], originalStart="2026-12-29",
                      start="2026-12-29", end="2026-12-30", sequence=2, answer="no")
        self.assertEqual(self.job(request, 2)["status"], "removed")
        self.assertEqual(json.loads((self.root / "invites").read_text())[0], master)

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

    def test_grid_and_edits_use_computer_zone_without_changing_event_zone(self):
        self.env["TZ"] = "America/New_York"
        self.login()
        original = dict(self.event,
            start={"dateTime": "2026-12-25T00:30:00+02:00", "timeZone": "Europe/Athens"},
            end={"dateTime": "2026-12-25T01:30:00+02:00", "timeZone": "Europe/Athens"})
        (self.root / "event").write_text(json.dumps(original))
        listing = self.job({"operation": "sync", "from": "2026-12-24", "to": "2026-12-25"}, 1)
        self.assertTrue(listing["ok"], listing)
        row = listing["rows"][0]
        self.assertEqual((row["date"], row["time"], row["endTime"], row.get("endDate", "")),
                         ("2026-12-24", "17:30", "18:30", ""))
        identity = {"operation": "patch", "account": "reader@example.test", "eventId": "event_1",
                    "etag": '"rev1"', "uid": "uid@example.test", "organizer": "reader@example.test",
                    "updateGuests": False, "notify": False}
        details = {"title": "Renamed", "date": "2026-12-24", "time": "17:30", "endTime": "18:30",
                   "endDate": "", "location": "Room", "description": ""}
        self.assertTrue(self.job(dict(identity, details=details), 2)["ok"])
        saved = json.loads((self.root / "event").read_text())
        self.assertEqual(saved["start"], original["start"])
        self.assertTrue(self.job(dict(identity, etag='"next"', details=dict(details, time="18:00", endTime="19:00")), 3)["ok"])
        saved = json.loads((self.root / "event").read_text())
        self.assertEqual(saved["start"], {"dateTime": "2026-12-24T18:00:00-05:00", "timeZone": "Europe/Athens"})
        self.assertEqual(saved["end"], {"dateTime": "2026-12-24T19:00:00-05:00", "timeZone": "Europe/Athens"})

    def test_undo_restores_confirmed_private_edit_with_revision_guard(self):
        self.login()
        original = dict(self.event, attendees=[self.event["attendees"][0]])
        (self.root / "event").write_text(json.dumps(original))
        identity = {"account": "reader@example.test", "eventId": "event_1",
                    "etag": '"rev1"', "uid": "uid@example.test", "organizer": "reader@example.test"}
        patch = dict(identity, operation="patch", updateGuests=False, notify=False,
                     details={"title": "Changed", "date": "2026-12-25", "time": "09:00",
                              "endTime": "10:00", "endDate": "", "location": "Room", "description": ""})
        changed = self.job(patch, 1)
        self.assertTrue(changed["ok"])
        snapshot = changed["undo"]
        self.assertEqual(snapshot["etag"], '"next"')
        self.assertEqual(snapshot["details"]["title"], "Review")
        undo = dict(identity, operation="undo", etag=snapshot["etag"], updateGuests=False, undo=snapshot)
        self.assertTrue(self.job(undo, 2)["ok"])
        restored = json.loads((self.root / "event").read_text())
        self.assertEqual(restored["summary"], "Review")
        self.assertEqual(restored["start"], original["start"])
        self.assertFalse(self.job(dict(undo, etag='"rev1"'), 3)["ok"])
        restored["attendees"].append({"email": "guest@example.test"})
        (self.root / "event").write_text(json.dumps(restored))
        self.assertFalse(self.job(undo, 4)["ok"])
        writes = [entry for entry in self.log() if entry["method"] == "PATCH"]
        self.assertEqual(len(writes), 2)
        self.assertIn('If-Match: "next"', writes[1]["headers"])
        self.assertIn("sendUpdates=none", writes[1]["url"])

    def test_undo_not_offered_for_events_with_other_guests(self):
        self.login()
        request = {"operation": "patch", "account": "reader@example.test", "eventId": "event_1",
                   "etag": '"rev1"', "uid": "uid@example.test", "organizer": "reader@example.test",
                   "updateGuests": False, "notify": False, "visibility": "private"}
        result = self.job(request, 1)
        self.assertTrue(result["ok"])
        self.assertIsNone(result.get("undo"))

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

    def test_recurring_rsvp_requires_exact_original_occurrence(self):
        self.login()
        event = dict(self.event, organizer={"email": "host@example.test"}, recurringEventId="series_1",
                     originalStartTime={"dateTime": "2026-12-18T09:00:00Z"})
        (self.root / "event").write_text(json.dumps(event))
        original_ms = int(datetime(2026, 12, 18, 9, tzinfo=timezone.utc).timestamp() * 1000)
        request = {"operation": "respond", "account": "reader@example.test", "eventId": "event_1",
                   "etag": '"rev1"', "uid": "uid@example.test", "organizer": "host@example.test",
                   "answer": "maybe", "expectedOriginalMs": original_ms}
        self.assertFalse(self.job(dict(request, expectedOriginalMs=original_ms + 60000), 1)["ok"])
        self.assertFalse(any(entry["method"] == "PATCH" for entry in self.log()))
        self.assertTrue(self.job(request, 2)["ok"])
        writes = [entry for entry in self.log() if entry["method"] == "PATCH"]
        self.assertEqual(len(writes), 1)
        self.assertEqual(json.loads(writes[0]["body"])["attendees"][0]["email"], "reader@example.test")
        saved = json.loads((self.root / "event").read_text())
        self.assertEqual(saved["originalStartTime"], event["originalStartTime"])

    def test_all_day_recurring_rsvp_checks_original_date(self):
        self.login()
        event = dict(self.event, organizer={"email": "host@example.test"}, recurringEventId="series_1",
                     originalStartTime={"date": "2026-12-18"}, start={"date": "2026-12-25"}, end={"date": "2026-12-26"})
        (self.root / "event").write_text(json.dumps(event))
        request = {"operation": "respond", "account": "reader@example.test", "eventId": "event_1",
                   "etag": '"rev1"', "uid": "uid@example.test", "organizer": "host@example.test",
                   "answer": "yes", "expectedOriginalDate": "2026-12-18"}
        self.assertFalse(self.job(dict(request, expectedOriginalDate="2026-12-25"), 1)["ok"])
        self.assertFalse(any(entry["method"] == "PATCH" for entry in self.log()))
        self.assertTrue(self.job(request, 2)["ok"])

    def test_invitation_lookup_is_read_only_and_targets_exact_original(self):
        self.login()
        master = dict(self.event, id="invite_1", organizer={"email": "host@example.test"},
                      recurrence=["RRULE:FREQ=WEEKLY;COUNT=4"])
        (self.root / "invites").write_text(json.dumps([master]))
        request = {"operation": "lookup-invite", "account": "reader@example.test", "calendarId": "primary",
                   "uid": "uid@example.test", "organizer": "host@example.test",
                   "lookupOriginal": "2026-12-18T09:00:00Z", "inviteAttendees": ["reader@example.test"]}
        result = self.job(request, 1)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["rows"][0]["originalStartMs"], 1797584400000)
        self.assertTrue(result["rows"][0]["canReply"])
        self.env["MOCK_INVITE_BAD_INSTANCE"] = "1"
        self.assertFalse(self.job(request, 2)["ok"])
        del self.env["MOCK_INVITE_BAD_INSTANCE"]
        self.env["MOCK_INVITE_DUP_INSTANCE"] = "1"
        self.assertFalse(self.job(request, 3)["ok"])
        del self.env["MOCK_INVITE_DUP_INSTANCE"]
        self.assertFalse(self.job(dict(request, organizer="other@example.test"), 4)["ok"])
        self.assertFalse(self.job(dict(request, lookupOriginal=""), 5)["ok"])
        self.env["MOCK_INVITE_PAGINATE"] = "1"
        self.assertFalse(self.job(request, 6)["ok"])
        self.assertFalse(any(entry["method"] in ("PATCH", "POST", "DELETE") and "/events" in entry["url"]
                             for entry in self.log()))

    def test_series_invitation_requires_explicit_series_scope(self):
        self.login()
        master = dict(self.event, id="invite_1", organizer={"email": "host@example.test"},
                      recurrence=["RRULE:FREQ=WEEKLY;COUNT=4"])
        (self.root / "invites").write_text(json.dumps([master]))
        lookup = {"operation": "lookup-invite", "account": "reader@example.test", "calendarId": "primary",
                  "uid": "uid@example.test", "organizer": "host@example.test", "lookupSeries": True,
                  "inviteAttendees": ["reader@example.test"]}
        self.assertTrue(self.job(lookup, 1)["ok"])
        self.assertFalse(self.job(dict(lookup, lookupSeries=False), 2)["ok"])
        self.assertFalse(self.job(dict(lookup, lookupOriginal="2026-12-18T09:00:00Z"), 3)["ok"])
        event = dict(master, id="event_1")
        (self.root / "event").write_text(json.dumps(event))
        respond = {"operation": "respond", "account": "reader@example.test", "eventId": "event_1",
                   "etag": '"rev1"', "uid": "uid@example.test", "organizer": "host@example.test",
                   "answer": "maybe", "expectedSeries": True}
        (self.root / "event").write_text(json.dumps(dict(event, recurringEventId="another")))
        self.assertFalse(self.job(respond, 4)["ok"])
        self.assertFalse(any(entry["method"] == "PATCH" for entry in self.log()))
        (self.root / "event").write_text(json.dumps(event))
        self.assertTrue(self.job(respond, 5)["ok"])
        writes = [entry for entry in self.log() if entry["method"] == "PATCH"]
        self.assertEqual(len(writes), 1)
        self.assertEqual(json.loads(writes[0]["body"]), {"attendeesOmitted": True,
                         "attendees": [{"email": "reader@example.test", "responseStatus": "tentative"}]})

    def test_invited_alias_is_verified_again_before_calendar_response(self):
        self.login()
        send_as = self.root / "send-as"
        send_as.write_text(json.dumps([{"email": "reader@example.test"}, {"email": "alias@example.test"}]))
        event = dict(self.event, organizer={"email": "host@example.test"},
                     attendees=[{"email": "alias@example.test", "self": True, "responseStatus": "needsAction"}])
        (self.root / "event").write_text(json.dumps(event))
        (self.root / "invites").write_text(json.dumps([dict(event, id="invite_1")]))
        lookup = {"operation": "lookup-invite", "account": "reader@example.test", "calendarId": "primary",
                  "uid": "uid@example.test", "organizer": "host@example.test", "inviteAttendees": ["alias@example.test"]}
        result = self.job(lookup, 1)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["rows"][0]["replyAddress"], "alias@example.test")
        self.assertFalse(self.job(dict(lookup, inviteAttendees=["reader@example.test", "alias@example.test"]), 2)["ok"])
        self.assertFalse(self.job(dict(lookup, organizer="alias@example.test"), 3)["ok"])
        response = {"operation": "respond", "account": "reader@example.test", "eventId": "event_1", "etag": '"rev1"',
                    "uid": "uid@example.test", "organizer": "host@example.test", "answer": "yes", "inviteResponse": True,
                    "inviteAttendees": ["alias@example.test"], "responseAddress": "alias@example.test"}
        send_as.write_text(json.dumps([{"email": "reader@example.test"}]))
        self.assertFalse(self.job(response, 4)["ok"])
        self.assertFalse(any(entry["method"] == "PATCH" for entry in self.log()))
        send_as.write_text(json.dumps([{"email": "reader@example.test"}, {"email": "alias@example.test"}]))
        self.assertFalse(self.job(dict(response, responseAddress="reader@example.test"), 5)["ok"])
        self.assertFalse(self.job(dict(response, inviteAttendees=["alias@example.test", "reader@example.test"]), 6)["ok"])
        send_as.write_text(json.dumps([{"email": "alias@example.test"}]))
        self.assertFalse(self.job(response, 7)["ok"])
        self.assertFalse(any(entry["method"] == "PATCH" for entry in self.log()))
        send_as.write_text(json.dumps([{"email": "reader@example.test"}, {"email": "alias@example.test"}]))
        self.assertTrue(self.job(response, 8)["ok"])
        writes = [entry for entry in self.log() if entry["method"] == "PATCH"]
        self.assertEqual(json.loads(writes[0]["body"])["attendees"][0]["email"], "alias@example.test")
        self.assertFalse(self.job(dict(response, responseAddress="other@example.test"), 9)["ok"])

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

    def test_event_type_conversion_and_undo_clear_old_time_fields(self):
        self.login()
        original = dict(self.event, attendees=[self.event["attendees"][0]])
        (self.root / "event").write_text(json.dumps(original))
        identity = {"operation":"patch", "account":"reader@example.test", "eventId":"event_1",
                    "etag":'"rev1"', "uid":"uid@example.test", "organizer":"reader@example.test",
                    "updateGuests":False, "notify":False}
        details = {"title":"Review", "date":"2026-12-25", "time":"", "endTime":"",
                   "endDate":"2026-12-26", "location":"Room", "description":""}
        result = self.job(dict(identity, shape="allDay", details=details), 1)
        self.assertTrue(result["ok"], result)
        event = json.loads((self.root / "event").read_text())
        self.assertEqual(event["start"], {"date":"2026-12-25"})
        self.assertEqual(event["end"], {"date":"2026-12-27"})
        undo = dict(identity, operation="undo", etag=result["undo"]["etag"], undo=result["undo"])
        self.assertTrue(self.job(undo, 2)["ok"])
        event = json.loads((self.root / "event").read_text())
        self.assertEqual(event["start"], original["start"])
        self.assertEqual(event["end"], original["end"])
        event.update(start={"date":"2026-12-25"}, end={"date":"2026-12-26"})
        (self.root / "event").write_text(json.dumps(event))
        result = self.job(dict(identity, etag='"next"', shape="timed",
                               details=dict(details, time="09:30", endTime="10:30", endDate="")), 3)
        self.assertTrue(result["ok"], result)
        event = json.loads((self.root / "event").read_text())
        self.assertNotIn("date", event["start"])
        self.assertTrue(event["start"]["dateTime"].startswith("2026-12-25T09:30:00"))
        event.update(etag='"rev1"', recurrence=["RRULE:FREQ=WEEKLY", "EXDATE:20261225T093000Z"])
        (self.root / "event").write_text(json.dumps(event))
        self.assertFalse(self.job(dict(identity, shape="allDay", details=details), 4)["ok"])

    def test_fixed_offset_without_timezone_edits_in_computer_zone(self):
        self.login()
        event = dict(self.event, start={"dateTime": "2026-12-25T09:00:00-05:00"},
                     end={"dateTime": "2026-12-25T10:00:00-05:00"})
        (self.root / "event").write_text(json.dumps(event))
        request = {"operation": "patch", "account": "reader@example.test", "eventId": "event_1",
                   "etag": '"rev1"', "uid": "uid@example.test", "organizer": "reader@example.test",
                   "updateGuests": False, "notify": False, "details": {
                       "title": "Review", "date": "2026-12-26", "time": "09:00", "endTime": "10:00",
                       "endDate": "", "location": "Room", "description": ""}}
        self.assertTrue(self.job(request, 1)["ok"])
        saved = json.loads((self.root / "event").read_text())
        self.assertEqual(saved["start"], {"dateTime": "2026-12-26T09:00:00+00:00"})
        self.assertEqual(saved["end"], {"dateTime": "2026-12-26T10:00:00+00:00"})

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

    def test_recurring_until_uses_selected_zone_not_host_zone(self):
        self.login()
        request = {"operation": "create", "account": "reader@example.test", "eventId": "bm123456789",
                   "guests": [], "notify": False, "timeZone": "Europe/Paris",
                   "details": {"title": "Daily", "date": "2026-12-25", "time": "09:00",
                               "endTime": "10:00", "endDate": "", "location": "", "description": ""},
                   "recurrence": {"frequency": "daily", "until": "2026-12-31"}}
        self.assertTrue(self.job(request, 1)["ok"])
        event = json.loads((self.root / "event").read_text())
        self.assertEqual(event["recurrence"], ["RRULE:FREQ=DAILY;INTERVAL=1;UNTIL=20261231T225959Z"])

    def test_reminder_delivery_deduplicates_and_snoozes(self):
        self.login()
        self.env["MOCK_DEFAULTS"] = json.dumps([{"method": "popup", "minutes": 5},
                                               {"method": "email", "minutes": 10}])
        start = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(minutes=5)
        end = start + timedelta(hours=1)
        event = dict(self.event, start={"dateTime": start.isoformat().replace("+00:00", "Z")},
                     end={"dateTime": end.isoformat().replace("+00:00", "Z")})
        (self.root / "event").write_text(json.dumps(event))
        self.assertTrue(self.job({"operation": "remind"}, 1)["ok"])
        notice = (self.root / "notify").read_text().splitlines()
        self.assertEqual(len(notice), 1)
        ledger = self.root / "app" / "google-reminder-ledger.json"
        self.assertEqual(ledger.stat().st_mode & 0o077, 0)
        record = json.loads(ledger.read_text())["records"][0]
        self.assertEqual(json.loads(record["key"])["lead"], 5)
        self.assertTrue(self.job({"operation": "remind"}, 2)["ok"])
        self.assertEqual(len((self.root / "notify").read_text().splitlines()), 1)
        data = json.loads(ledger.read_text())
        data["records"][0]["snoozeUntil"] = 1
        ledger.write_text(json.dumps(data))
        self.assertTrue(self.job({"operation": "remind"}, 3)["ok"])
        self.assertEqual(len((self.root / "notify").read_text().splitlines()), 2)
        data = json.loads(ledger.read_text())
        data["records"][0]["dismissed"] = True
        data["records"][0]["snoozeUntil"] = 1
        ledger.write_text(json.dumps(data))
        self.assertTrue(self.job({"operation": "remind"}, 4)["ok"])
        self.assertEqual(len((self.root / "notify").read_text().splitlines()), 2)

    def test_reminder_notification_activation_queues_only_ledger_identity(self):
        self.login()
        (self.root / "notify-click").touch()
        start = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(minutes=5)
        event = dict(self.event, start={"dateTime": start.isoformat().replace("+00:00", "Z")},
                     end={"dateTime": (start + timedelta(hours=1)).isoformat().replace("+00:00", "Z")},
                     reminders={"useDefault": False, "overrides": [{"method": "popup", "minutes": 5}]})
        (self.root / "event").write_text(json.dumps(event))
        self.assertTrue(self.job({"operation": "remind"}, 1)["ok"])
        ledger = json.loads((self.root / "app" / "google-reminder-ledger.json").read_text())
        requests = list((self.root / "app" / "calendar-notification-requests").glob("notice-*.json"))
        self.assertEqual(len(requests), 1)
        target = json.loads(requests[0].read_text())
        self.assertEqual(target, {"key": ledger["records"][0]["key"], "delivered": ledger["records"][0]["delivered"]})
        self.assertEqual(requests[0].stat().st_mode & 0o077, 0)
        deadline = time.monotonic() + 2
        while not (self.root / "opened").exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue((self.root / "opened").exists())

    def test_reminder_policy_and_settings_disable_delivery(self):
        self.login()
        self.env["MOCK_DEFAULTS"] = json.dumps([{"method": "popup", "minutes": 5}])
        start = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(minutes=5)
        end = start + timedelta(hours=1)
        event = dict(self.event, start={"dateTime": start.isoformat().replace("+00:00", "Z")},
                     end={"dateTime": end.isoformat().replace("+00:00", "Z")},
                     reminders={"useDefault": False, "overrides": []})
        (self.root / "event").write_text(json.dumps(event))
        self.assertTrue(self.job({"operation": "remind"}, 1)["ok"])
        self.assertFalse((self.root / "notify").exists())
        (self.root / "app" / "google-reminder-events.json").unlink()
        event["reminders"] = {"useDefault": True}
        (self.root / "event").write_text(json.dumps(event))
        settings = self.root / "app" / "calendar-settings.json"
        settings.write_text(json.dumps({"reminders": True, "reminderDisabled": ["gcal:reader@example.test"]}))
        self.assertTrue(self.job({"operation": "remind"}, 2)["ok"])
        self.assertFalse((self.root / "notify").exists())
        settings.write_text(json.dumps({"reminders": False}))
        self.assertTrue(self.job({"operation": "remind"}, 3)["ok"])
        self.assertFalse((self.root / "notify").exists())

    def test_reminder_source_override_respects_hidden_explicit_none_and_decline(self):
        self.login()
        start = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(minutes=7)
        event = dict(self.event, start={"dateTime": start.isoformat().replace("+00:00", "Z")},
                     end={"dateTime": (start + timedelta(hours=1)).isoformat().replace("+00:00", "Z")})
        (self.root / "event").write_text(json.dumps(event))
        settings = self.root / "app" / "calendar-settings.json"
        settings.write_text(json.dumps({"reminders": True, "hidden": [{"id": "gcal:reader@example.test", "name": "Hidden"}],
            "reminderOverrides": [{"id": "gcal:reader@example.test", "minutes": 7}]}))
        self.assertTrue(self.job({"operation": "remind"}, 1)["ok"])
        self.assertEqual(len((self.root / "notify").read_text().splitlines()), 1)
        ledger = json.loads((self.root / "app" / "google-reminder-ledger.json").read_text())
        self.assertEqual(json.loads(ledger["records"][0]["key"])["lead"], 7)
        cache = self.root / "app" / "google-reminder-events.json"
        cache.unlink()
        event["reminders"] = {"useDefault": False, "overrides": []}
        (self.root / "event").write_text(json.dumps(event))
        self.assertTrue(self.job({"operation": "remind"}, 2)["ok"])
        self.assertEqual(len((self.root / "notify").read_text().splitlines()), 1)
        cache.unlink()
        event["reminders"] = {"useDefault": True}
        event["attendees"][0]["responseStatus"] = "declined"
        (self.root / "event").write_text(json.dumps(event))
        self.assertTrue(self.job({"operation": "remind"}, 3)["ok"])
        self.assertEqual(len((self.root / "notify").read_text().splitlines()), 1)

    def test_recurring_reminder_uses_original_identity_and_redelivers_after_reschedule(self):
        self.login()
        now = datetime.now(timezone.utc).replace(microsecond=0)
        original = now + timedelta(days=1)
        self.env["MOCK_DEFAULTS"] = json.dumps([{"method": "popup", "minutes": 5}])
        def occurrence(start):
            return dict(self.event, recurringEventId="series_1",
                originalStartTime={"dateTime": original.isoformat().replace("+00:00", "Z")},
                start={"dateTime": start.isoformat().replace("+00:00", "Z")},
                end={"dateTime": (start + timedelta(hours=1)).isoformat().replace("+00:00", "Z")})
        (self.root / "event").write_text(json.dumps(occurrence(now + timedelta(minutes=4, seconds=35))))
        self.assertTrue(self.job({"operation": "remind"}, 1)["ok"])
        ledger = self.root / "app" / "google-reminder-ledger.json"
        first = json.loads(ledger.read_text())["records"][0]
        (self.root / "app" / "google-reminder-events.json").unlink()
        (self.root / "event").write_text(json.dumps(occurrence(now + timedelta(minutes=4, seconds=50))))
        self.assertTrue(self.job({"operation": "remind"}, 2)["ok"])
        records = json.loads(ledger.read_text())["records"]
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["key"], first["key"])
        self.assertNotEqual(records[0]["startMs"], first["startMs"])
        self.assertEqual(len((self.root / "notify").read_text().splitlines()), 2)

    def test_reminder_read_opens_hidden_readonly_source_without_mutation(self):
        self.enable_discovery()
        request = {"operation": "read", "account": "reader@example.test", "calendarId": "read@example.test",
                   "eventId": "event_1", "uid": "uid@example.test", "organizer": "reader@example.test"}
        result = self.job(request, 1)
        self.assertTrue(result["ok"])
        self.assertFalse(result["rows"][0]["canEdit"])
        self.assertIn("read%40example.test", result["rows"][0]["sourceId"])
        self.assertFalse(self.job(dict(request, uid="different@example.test"), 2)["ok"])
        self.assertFalse([e for e in self.log() if "/calendar/v3/" in e["url"] and e["method"] != "GET"])

    def test_reminder_setting_is_private_and_validated(self):
        self.login()
        request = {"operation": "patch", "account": "reader@example.test", "eventId": "event_1",
                   "etag": '"rev1"', "uid": "uid@example.test", "organizer": "reader@example.test",
                   "updateGuests": False, "notify": True, "reminder": {"mode": "custom", "minutes": 15}}
        self.assertTrue(self.job(request, 1)["ok"])
        writes = [entry for entry in self.log() if entry["method"] == "PATCH"]
        self.assertIn("sendUpdates=none", writes[0]["url"])
        self.assertEqual(json.loads(writes[0]["body"])["reminders"],
                         {"useDefault": False, "overrides": [{"method": "popup", "minutes": 15}]})
        request.update(etag='"next"', reminder={"mode": "custom", "minutes": 40321})
        self.assertFalse(self.job(request, 2)["ok"])

    def test_failed_notification_retries_without_duplicate_claim(self):
        self.login()
        self.env["MOCK_DEFAULTS"] = json.dumps([{"method": "popup", "minutes": 5}])
        start = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(minutes=5)
        event = dict(self.event, start={"dateTime": start.isoformat().replace("+00:00", "Z")},
                     end={"dateTime": (start + timedelta(hours=1)).isoformat().replace("+00:00", "Z")})
        (self.root / "event").write_text(json.dumps(event))
        (self.root / "notify-fail").touch()
        self.assertTrue(self.job({"operation": "remind"}, 1)["ok"])
        ledger = self.root / "app" / "google-reminder-ledger.json"
        data = json.loads(ledger.read_text())
        self.assertEqual(data["records"][0]["delivered"], 0)
        self.assertGreater(data["records"][0]["snoozeUntil"], 0)
        data["records"][0]["snoozeUntil"] = 1
        ledger.write_text(json.dumps(data))
        (self.root / "notify-fail").unlink()
        self.assertTrue(self.job({"operation": "remind"}, 2)["ok"])
        self.assertEqual(len((self.root / "notify").read_text().splitlines()), 1)
        self.assertEqual(len(json.loads(ledger.read_text())["records"]), 1)

    def test_all_day_reminder_cache_uses_local_midnight(self):
        self.login()
        today = datetime.now(timezone.utc).date()
        event = dict(self.event, start={"date": today.isoformat()},
                     end={"date": (today + timedelta(days=1)).isoformat()},
                     reminders={"useDefault": False, "overrides": [{"method": "popup", "minutes": 0}]})
        (self.root / "event").write_text(json.dumps(event))
        self.assertTrue(self.job({"operation": "remind"}, 1)["ok"])
        cache = json.loads((self.root / "app" / "google-reminder-events.json").read_text())
        row = cache["rows"][0]
        self.assertEqual(row["startMs"], int(datetime.combine(today, datetime.min.time(), timezone.utc).timestamp() * 1000))
        self.assertEqual(row["endMs"] - row["startMs"], 86400000)

    def test_point_event_reminds_without_inventing_an_editable_duration(self):
        self.login()
        start = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(minutes=5)
        stamp = start.isoformat().replace("+00:00", "Z")
        event = dict(self.event, start={"dateTime": stamp}, end={"dateTime": stamp},
                     reminders={"useDefault": False, "overrides": [{"method": "popup", "minutes": 5}]})
        (self.root / "event").write_text(json.dumps(event))
        self.assertTrue(self.job({"operation": "remind"}, 1)["ok"])
        row = json.loads((self.root / "app" / "google-reminder-events.json").read_text())["rows"][0]
        self.assertEqual(row["endMs"] - row["startMs"], 60000)
        self.assertFalse(row["canDrag"])
        self.assertEqual(row["endTime"], row["time"])
        self.assertEqual(len((self.root / "notify").read_text().splitlines()), 1)
        event["end"] = {"dateTime": (start - timedelta(minutes=1)).isoformat().replace("+00:00", "Z")}
        (self.root / "event").write_text(json.dumps(event))
        (self.root / "app" / "google-reminder-events.json").unlink()
        self.assertTrue(self.job({"operation": "remind"}, 2)["ok"])
        self.assertEqual(len((self.root / "notify").read_text().splitlines()), 1)

    def test_one_unavailable_account_does_not_block_other_reminders(self):
        self.login()
        self.call("login", "other@example.test", env=dict(self.env, MOCK_EMAIL="other@example.test", MOCK_TOKEN="test-other"))
        self.env.update(MOCK_FAIL_ACCOUNT="1", MOCK_DEFAULTS=json.dumps([{"method": "popup", "minutes": 5}]))
        start = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(minutes=5)
        event = dict(self.event, start={"dateTime": start.isoformat().replace("+00:00", "Z")},
                     end={"dateTime": (start + timedelta(hours=1)).isoformat().replace("+00:00", "Z")})
        (self.root / "event").write_text(json.dumps(event))
        self.assertFalse(self.job({"operation": "remind"}, 1)["ok"])
        self.assertEqual(len((self.root / "notify").read_text().splitlines()), 1)
        self.assertFalse((self.root / "app" / "google-reminder-events.json").exists())


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--curl":
        fake_curl()
    elif len(sys.argv) > 1 and sys.argv[1] == "--browser":
        fake_browser(sys.argv[2])
    else:
        unittest.main()
