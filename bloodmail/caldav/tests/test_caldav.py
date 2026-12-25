import fcntl
import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
BINARY = HERE.parent / "bloodmail-caldav"
WRITE = "https://calendar.example.test/dav/"
READ = "https://calendar.example.test/read/"


class CalDAVTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="bloodmail-caldav-test-")
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.dir.chmod(0o700)
        bin_dir = self.dir / "bin"
        bin_dir.mkdir()
        (bin_dir / "curl").symlink_to(HERE / "fake_curl.py")
        (bin_dir / "secret-tool").symlink_to(HERE / "fake_secret_tool.py")
        self.fixture = self.dir / "fixture.json"
        self.log = self.dir / "requests.jsonl"
        self.keyring = self.dir / "keyring.json"
        self.fixture.write_text(json.dumps({"revision": 0, "sources": {
            WRITE: {"user": "reader", "password": "one", "writable": True, "events": {}},
            READ: {"user": "reader", "password": "one", "writable": False, "events": {}},
        }}))
        self.env = dict(os.environ, BLOODMAIL_DIR=str(self.dir), CALDAV_FIXTURE=str(self.fixture),
                        CALDAV_LOG=str(self.log), CALDAV_KEYRING=str(self.keyring), TZ="UTC",
                        PATH=str(bin_dir) + ":/usr/local/bin:/usr/bin:/bin",
                        HTTP_PROXY="http://127.0.0.1:1", HTTPS_PROXY="http://127.0.0.1:1",
                        NO_PROXY="", ALL_PROXY="http://127.0.0.1:1")

    def run_cli(self, *args, password=None, **env):
        result = subprocess.run([str(BINARY), *args], input=None if password is None else password + "\n",
                                text=True, capture_output=True, env=dict(self.env, **env), timeout=30)
        return result.returncode, json.loads(result.stdout) if result.stdout else {}

    def connect(self, ident="cd1234", url=WRITE):
        code, data = self.run_cli("connect", ident, "Test", url, "reader", password="one")
        self.assertEqual(code, 0, data)
        self.assertTrue(data["ok"])

    def job(self, operation, **fields):
        if operation == "discover" and "source" not in fields:
            fields["source"] = self.discovery_consent
        token = str(self.counter)
        self.counter += 1
        req = self.dir / ("native-caldav-job-" + token + ".request")
        req.write_text(json.dumps(dict(operation=operation, **fields)))
        req.chmod(0o600)
        subprocess.run([str(BINARY), "job", token], env=self.env, capture_output=True, timeout=30)
        result = self.dir / ("native-caldav-job-" + token + ".result")
        data = json.loads(result.read_text())
        result.unlink()
        return data

    counter = 0

    def test_connect_rotate_remove_and_cleanup(self):
        self.connect()
        self.connect("cd5678", READ)
        code, store = self.run_cli("status")
        self.assertEqual(code, 0)
        self.assertEqual([s["writable"] for s in store["sources"]], [True, False])
        code, result = self.run_cli("rotate", "cd1234", password="wrong")
        self.assertNotEqual(code, 0)
        self.assertFalse(result["ok"])
        self.assertEqual(json.loads(self.keyring.read_text())["cd1234"], "one")
        state = json.loads(self.fixture.read_text())
        state["sources"][WRITE]["password"] = "two"
        self.fixture.write_text(json.dumps(state))
        code, result = self.run_cli("rotate", "cd1234", password="two")
        self.assertEqual(code, 0, result)
        self.assertEqual(json.loads(self.keyring.read_text())["cd1234"], "two")
        code, result = self.run_cli("remove", "cd1234", CALDAV_FAIL_CLEAR="1")
        self.assertNotEqual(code, 0)
        _, store = self.run_cli("status")
        self.assertEqual(store["cleanup"], ["cd1234"])
        self.assertEqual([s["id"] for s in store["sources"]], ["cd5678"])
        code, result = self.run_cli("remove", "cd1234")
        self.assertEqual(code, 0, result)
        _, store = self.run_cli("status")
        self.assertEqual(store["cleanup"], [])
        self.assertNotIn("cd1234", json.loads(self.keyring.read_text()))
        requests = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertTrue(all(r["method"] == "PROPFIND" for r in requests))

    def test_event_crud_etag_and_readonly(self):
        self.connect()
        self.connect("cd5678", READ)
        create = self.job("create", id="cd1234", title="Planning, review", date="2026-12-25",
                          time="09:00", endTime="10:00", location="Office", description="One\nTwo")
        self.assertTrue(create["ok"], create)
        self.assertFalse(self.job("create", id="cd5678", title="No", date="2026-12-25",
                                  time="09:00", endTime="10:00")["ok"])
        listing = self.job("list", **{"from": "2026-12-01", "to": "2026-12-31"})
        self.assertTrue(listing["ok"], listing)
        event = listing["rows"][0]
        self.assertEqual(event["title"], "Planning, review")
        self.assertTrue(event["canEdit"])
        old = event["sourceId"]
        update = self.job("update", source=old, title="Updated", date="2026-12-25",
                          time="09:30", endTime="10:30")
        self.assertTrue(update["ok"], update)
        self.assertFalse(self.job("delete", source=old)["ok"])
        listing = self.job("list", **{"from": "2026-12-01", "to": "2026-12-31"})
        self.assertEqual(listing["rows"][0]["title"], "Updated")
        self.assertTrue(self.job("delete", source=listing["rows"][0]["sourceId"])["ok"])
        self.assertEqual(self.job("list", **{"from": "2026-12-01", "to": "2026-12-31"})["rows"], [])

    def test_recurring_is_readonly_and_invalid_rules_rejected(self):
        self.connect()
        details = dict(id="cd1234", title="Weekly", date="2026-12-25", allDay=True,
                       repeat="weekly", days="MO,WE", count="5")
        self.assertTrue(self.job("create", **details)["ok"])
        listing = self.job("list", **{"from": "2026-12-01", "to": "2026-12-31"})
        event = listing["rows"][0]
        self.assertTrue(event["recurring"])
        self.assertFalse(event["canEdit"])
        self.assertFalse(self.job("delete", source=event["sourceId"])["ok"])
        self.assertFalse(self.job("create", **dict(details, days="MO,MO"))["ok"])
        self.assertFalse(self.job("create", **dict(details, until="2027-01-01"))["ok"])

    def test_edit_converts_event_shape_in_both_directions(self):
        self.connect()
        self.assertTrue(self.job("create", id="cd1234", title="Review", date="2026-12-25",
                                 allDay=True)["ok"])

        def listed():
            return self.job("list", **{"from": "2026-12-01", "to": "2026-12-31"})["rows"][0]

        original = listed()
        self.assertTrue(original["allDay"])
        self.assertTrue(self.job("update", source=original["sourceId"], title="Review", date="2026-12-25",
                                 time="09:15", endTime="10:45", allDay=False)["ok"])
        timed = listed()
        self.assertFalse(timed["allDay"])
        self.assertEqual((timed["time"], timed["endTime"]), ("09:15", "10:45"))
        self.assertFalse(self.job("update", source=original["sourceId"], title="Stale", date="2026-12-25",
                                  allDay=True)["ok"])
        self.assertTrue(self.job("update", source=timed["sourceId"], title="Review", date="2026-12-25",
                                 endDate="2026-12-26", allDay=True)["ok"])
        converted = listed()
        self.assertTrue(converted["allDay"])
        self.assertEqual(converted["endDate"], "2026-12-26")

    def test_no_cross_origin_or_unsafe_source(self):
        self.connect()
        self.assertNotEqual(self.run_cli("connect", "cd3333", "Bad", "http://example.test/", "reader",
                                         password="one")[0], 0)
        self.assertNotEqual(self.run_cli("connect", "cd3333", "Bad",
                                         "https://calendar.example.test/dav/../", "reader", password="one")[0], 0)
        self.env["CALDAV_BAD_HREF"] = "1"
        listing = self.job("list", **{"from": "2026-12-01", "to": "2026-12-31"})
        self.assertFalse(listing["ok"])
        self.assertTrue(all("other.example.test" not in r["url"]
                            for r in map(json.loads, self.log.read_text().splitlines())))

    def test_lock_contention_reports_failure_without_action(self):
        self.connect()
        with (self.dir / ".native-caldav.lock").open("r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.job("delete", source="ncd:cd1234:abcd:1234")
            self.assertFalse(result["ok"])
            self.assertIn("progress", result["message"])

    def test_guest_review_preserves_original_times_and_increments_sequence(self):
        self.connect()
        state = json.loads(self.fixture.read_text())
        href = WRITE + "guest.ics"
        original = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:guest\r\n"
                    "DTSTART;TZID=America/New_York:20261225T090012\r\n"
                    "DTEND;TZID=America/New_York:20261225T100034\r\n"
                    "SUMMARY:Original\r\nATTENDEE:mailto:guest@example.test\r\n"
                    "SEQUENCE:7\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
        state["sources"][WRITE]["events"][href] = {"etag": '"guest1"', "body": original}
        self.fixture.write_text(json.dumps(state))
        event = self.job("list", **{"from": "2026-12-01", "to": "2026-12-31"})["rows"][0]
        self.assertTrue(event["hasOtherGuests"])
        self.assertEqual(event["time"], "14:00")
        update = dict(source=event["sourceId"], title="Updated", date=event["date"],
                      time=event["time"], endTime=event["endTime"])
        self.assertFalse(self.job("update", **update)["ok"])
        self.assertFalse(self.job("delete", source=event["sourceId"])["ok"])
        self.assertTrue(self.job("update", reviewed=True, **update)["ok"])
        body = json.loads(self.fixture.read_text())["sources"][WRITE]["events"][href]["body"]
        self.assertIn("DTSTART;TZID=America/New_York:20261225T090012", body)
        self.assertIn("DTEND;TZID=America/New_York:20261225T100034", body)
        self.assertIn("ATTENDEE:mailto:guest@example.test", body)
        self.assertIn("SEQUENCE:8", body)

    def test_expanded_occurrences_and_readonly_sources_are_visible(self):
        self.connect()
        self.connect("cd5678", READ)
        state = json.loads(self.fixture.read_text())
        event = ("BEGIN:VEVENT\r\nUID:repeat\r\nDTSTART;VALUE=DATE:20261225\r\n"
                 "DTEND;VALUE=DATE:20261226\r\nSUMMARY:First\r\nEND:VEVENT\r\n")
        second = event.replace("20261225", "20261227").replace("20261226", "20261228").replace("First", "Second")
        state["sources"][WRITE]["events"][WRITE + "repeat.ics"] = {
            "etag": '"r1"', "body": "BEGIN:VCALENDAR\r\n" + event + second + "END:VCALENDAR\r\n"}
        state["sources"][READ]["events"][READ + "single.ics"] = {
            "etag": '"r2"', "body": "BEGIN:VCALENDAR\r\n" + event + "END:VCALENDAR\r\n"}
        self.fixture.write_text(json.dumps(state))
        listing = self.job("list", **{"from": "2026-12-01", "to": "2026-12-31"})
        self.assertTrue(listing["ok"])
        self.assertEqual(len(listing["rows"]), 3)
        self.assertTrue(all(not row["canEdit"] for row in listing["rows"]))
        self.assertEqual(sum(row["recurring"] for row in listing["rows"]), 2)

    def setup_discovery(self, icloud=False):
        root = self.dir / "app"
        (root / "caldav").mkdir(parents=True)
        (root / "caldav" / "bloodmail-caldav").symlink_to(BINARY)
        (root / "account-helper").symlink_to(HERE / "fake_account_helper.py")
        accounts = self.dir / "accounts.json"
        user = "reader@icloud.com" if icloud else "reader"
        host = "imap.mail.me.com" if icloud else "imap.example.test"
        accounts.write_text(json.dumps({"imap:0123456789abcdef": {
            "host": host, "user": user, "password": "one", "address": user}}))
        self.env.update(BLOODMAIL_ROOT=str(root), CALDAV_ACCOUNTS=str(accounts))
        base = "https://p37-caldav.icloud.com" if icloud else "https://imap.example.test"
        principal, home, calendar, readonly = (base + suffix for suffix in
                                               ("/principal/", "/home/", "/home/work/", "/home/shared/"))
        start = "https://caldav.icloud.com/" if icloud else base + "/.well-known/caldav"
        self.discovery_consent = "https://caldav.icloud.com/" if icloud else base + "/"
        state = json.loads(self.fixture.read_text())
        state["discoveryCredential"] = user + ":one"
        state["discovery"] = {
            start: {"body": '<d:multistatus xmlns:d="DAV:"><d:response><d:propstat><d:prop>'
                            '<d:current-user-principal><d:href>' + principal + '</d:href>'
                            '</d:current-user-principal></d:prop></d:propstat></d:response></d:multistatus>'},
            principal: {"body": '<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
                                '<d:response><d:propstat><d:prop><c:calendar-home-set><d:href>' + home +
                                '</d:href></c:calendar-home-set></d:prop></d:propstat></d:response></d:multistatus>'},
            home: {"body": '<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">' +
                   "".join('<d:response><d:href>' + url + '</d:href><d:propstat><d:prop>'
                           '<d:displayname>' + name + '</d:displayname><d:resourcetype><c:calendar/>'
                           '</d:resourcetype><c:supported-calendar-component-set><c:comp name="VEVENT"/>'
                           '</c:supported-calendar-component-set><d:current-user-privilege-set>'
                           '<d:privilege>' + privilege + '</d:privilege></d:current-user-privilege-set>'
                           '</d:prop></d:propstat></d:response>'
                           for url, name, privilege in ((calendar, "Work", "<d:write/>"),
                                                        (readonly, "Shared", "<d:read/>"))) + '</d:multistatus>'},
        }
        for url, writable in ((calendar, True), (readonly, False)):
            state["sources"][url] = {"user": user, "password": "one", "writable": writable, "events": {}}
        self.fixture.write_text(json.dumps(state))
        return accounts, start, calendar, readonly

    def test_mailbox_discovery_adoption_and_disconnect(self):
        accounts, _, calendar, _ = self.setup_discovery()
        account = "imap:0123456789abcdef"
        discovered = self.job("discover", id=account)
        self.assertTrue(discovered["ok"], discovered)
        self.assertEqual([s["writable"] for s in discovered["sources"]], [True, False])
        self.assertTrue(all(s["authAccount"] == account for s in discovered["sources"]))
        self.assertTrue(self.job("adopt", id=account, sources=discovered["sources"])["ok"])
        self.assertFalse(self.keyring.exists())
        source = discovered["sources"][0]
        self.assertEqual(source["url"], calendar)
        self.assertTrue(self.job("create", id=source["id"], title="Work", date="2026-12-25", allDay=True)["ok"])
        listing = self.job("list", **{"from": "2026-12-01", "to": "2026-12-31"})
        self.assertTrue(listing["ok"])
        self.assertEqual(listing["rows"][0]["title"], "Work")
        data = json.loads(accounts.read_text())
        data[account]["disabled"] = True
        accounts.write_text(json.dumps(data))
        self.assertFalse(self.job("list", **{"from": "2026-12-01", "to": "2026-12-31"})["ok"])
        self.assertEqual(self.run_cli("remove", source["id"])[0], 0)
        self.assertFalse(self.keyring.exists())
        self.assertIn(calendar, json.loads(self.fixture.read_text())["sources"])

    def test_icloud_partition_redirect_and_origin_refusal(self):
        _, start, _, _ = self.setup_discovery(icloud=True)
        account = "imap:0123456789abcdef"
        state = json.loads(self.fixture.read_text())
        original = state["discovery"][start]
        partition = "https://p37-caldav.icloud.com/root/"
        state["discovery"][partition] = original
        state["discovery"][start] = {"status": 307, "location": partition}
        self.fixture.write_text(json.dumps(state))
        self.assertTrue(self.job("discover", id=account)["ok"])
        state = json.loads(self.fixture.read_text())
        state["discovery"][start]["location"] = "https://p37-caldav.icloud.com.evil.example/stolen/"
        self.fixture.write_text(json.dumps(state))
        self.assertFalse(self.job("discover", id=account)["ok"])
        self.assertNotIn("evil.example", self.log.read_text())

    def test_discovered_sources_cannot_change_credential_origin(self):
        _, _, _, _ = self.setup_discovery()
        account = "imap:0123456789abcdef"
        self.assertFalse(self.job("discover", id=account, source="https://other.example.test/")["ok"])
        self.assertFalse(self.log.exists())
        discovered = self.job("discover", id=account)["sources"]
        stolen = dict(discovered[0], url="https://other.example.test/stolen/")
        self.assertFalse(self.job("adopt", id=account, sources=[stolen])["ok"])
        mismatched = dict(discovered[0], authAccount="imap:abcdef0123456789")
        self.assertFalse(self.job("adopt", id=account, sources=[mismatched])["ok"])
        self.assertNotIn("other.example.test", self.log.read_text())

    def test_generic_discovery_fallback_and_mailbox_scope(self):
        _, start, _, _ = self.setup_discovery()
        state = json.loads(self.fixture.read_text())
        principal = state["discovery"][start]
        state["discovery"][start] = {"status": 404}
        state["discovery"]["https://imap.example.test/"] = principal
        self.fixture.write_text(json.dumps(state))
        account = "imap:0123456789abcdef"
        discovery = self.job("discover", id=account)
        self.assertTrue(discovery["ok"])
        self.assertTrue(self.job("adopt", id=account, sources=discovery["sources"])["ok"])
        self.log.unlink()
        self.assertTrue(self.job("list", id="gmail:other@example.test",
                                 **{"from": "2026-12-01", "to": "2026-12-31"})["ok"])
        self.assertFalse(self.log.exists())
        self.assertTrue(self.job("list", id=account, **{"from": "2026-12-01", "to": "2026-12-31"})["ok"])
        self.assertTrue(self.log.exists())

    def test_real_account_helper_binds_discovery_to_the_saved_profile(self):
        self.setup_discovery()
        app = Path(self.env["BLOODMAIL_ROOT"])
        (app / "account-helper").unlink()
        helper = HERE.parents[1] / "account-helper"
        (app / "account-helper").symlink_to(helper)
        account = "imap:0123456789abcdef"
        credential_id = "a" * 32
        profile = {"host": "imap.example.test", "port": "993", "user": "reader",
                   "smtpHost": "", "smtpPort": "465", "fromAddress": "reader",
                   "url": "", "identity": "", "disabled": False, "credentialId": credential_id,
                   "authScheme": "bearer", "canSend": False, "learnsJunk": False}
        profile_file = self.dir / (account + ".profile")
        profile_file.write_text(json.dumps(profile))
        profile_file.chmod(0o600)
        attrs = runpy.run_path(str(helper))["key_attrs"](account, credential_id, profile)
        self.env["CALDAV_KEY_BINDING"] = attrs[attrs.index("account-binding") + 1]
        self.keyring.write_text(json.dumps({credential_id: "one"}))
        self.assertTrue(self.job("discover", id=account)["ok"])
        self.log.unlink()
        profile["host"] = "other.example.test"
        profile_file.write_text(json.dumps(profile))
        self.assertFalse(self.job("discover", id=account)["ok"])
        self.assertFalse(self.log.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
