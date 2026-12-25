import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


WORKER = Path(__file__).resolve().parents[1] / "desktop/calendar-notify-worker"


class CalendarNotifyWorkerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="bloodmail-notify-test-")
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.data = self.home / "data"
        self.root = self.home / "root"
        self.bin = self.home / "bin"
        for path in (self.data, self.root, self.bin):
            path.mkdir(mode=0o700)
        self.env = {
            "HOME": str(self.home), "PATH": str(self.bin),
            "BLOODMAIL_DIR": str(self.data), "BLOODMAIL_ROOT": str(self.root),
            "TEST_MODE": "open", "PRIVATE_TEST_VALUE": "must not reach notification",
        }
        self.script(self.bin / "notify-send", """import json, os, sys
from pathlib import Path
home = Path(os.environ["HOME"])
(home / "notification.json").write_text(json.dumps({"args": sys.argv[1:], "env": dict(os.environ)}))
mode = (home / "mode").read_text()
if mode == "fail":
    sys.exit(1)
print("default" if mode == "open" else "")
""")
        self.script(self.root / "run-linux", """import os
from pathlib import Path
(Path(os.environ["HOME"]) / "launched").touch()
""")
        self.record = {
            "key": '{"uid":"event@example.test","organizer":"host@example.test","startMs":1,"lead":5}',
            "delivered": 100, "title": "Planning <team>", "date": "2026-12-25", "time": "10:00",
            "snoozeUntil": 0, "dismissed": False,
        }
        self.ledger(self.record)

    def script(self, path, source):
        path.write_text(f"#!{sys.executable}\n" + source)
        path.chmod(0o700)

    def private_json(self, path, value):
        with os.fdopen(os.open(path, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600), "w") as file:
            json.dump(value, file)

    def ledger(self, record):
        self.private_json(self.data / "google-reminder-ledger.json", {"records": [record]})

    def read_ledger(self):
        return json.loads((self.data / "google-reminder-ledger.json").read_text())["records"][0]

    def run_worker(self, mode="open"):
        request = self.data / "calendar-notify-123.request"
        (self.home / "mode").write_text(mode)
        self.private_json(request, self.record)
        result = subprocess.run([sys.executable, str(WORKER), "123"], env={**self.env, "TEST_MODE": mode},
                                capture_output=True, timeout=10)
        self.assertFalse(request.exists())
        return result.returncode

    def test_open_queues_identity_and_launches_without_exposing_it_to_notify_send(self):
        self.assertEqual(self.run_worker(), 0)
        queue = list((self.data / "calendar-notification-requests").glob("notice-*.json"))
        self.assertEqual(len(queue), 1)
        self.assertEqual(json.loads(queue[0].read_text()),
                         {"key": self.record["key"], "delivered": self.record["delivered"]})
        self.assertEqual(queue[0].stat().st_mode & 0o077, 0)
        for _ in range(100):
            if (self.home / "launched").exists():
                break
            time.sleep(0.02)
        self.assertTrue((self.home / "launched").exists())
        notification = json.loads((self.home / "notification.json").read_text())
        self.assertIn("--action=default=Open event", notification["args"])
        self.assertIn("Planning &lt;team&gt;", notification["args"])
        self.assertNotIn(self.record["key"], json.dumps(notification))
        self.assertNotIn("PRIVATE_TEST_VALUE", notification["env"])

    def test_closing_notification_does_not_open_event_or_change_ledger(self):
        self.assertEqual(self.run_worker("close"), 0)
        self.assertEqual(self.read_ledger(), self.record)
        self.assertFalse((self.home / "launched").exists())
        self.assertFalse((self.data / "calendar-notification-requests").exists())

    def test_failed_delivery_is_retried_after_restart(self):
        before = int(time.time() * 1000)
        self.assertEqual(self.run_worker("fail"), 1)
        record = self.read_ledger()
        self.assertEqual(record["delivered"], 0)
        self.assertGreaterEqual(record["snoozeUntil"], before + 60000)
        self.assertFalse((self.data / "calendar-notification-requests").exists())
        self.assertEqual((self.data / "google-reminder-ledger.json").stat().st_mode & 0o077, 0)

    def test_late_failure_cannot_overwrite_a_newer_or_dismissed_or_snoozed_record(self):
        for changes in ({"delivered": 200}, {"dismissed": True}, {"snoozeUntil": 500}):
            with self.subTest(changes=changes):
                newer = {**self.record, **changes}
                self.ledger(newer)
                self.assertEqual(self.run_worker("fail"), 1)
                self.assertEqual(self.read_ledger(), newer)

    def test_duplicate_keys_cannot_be_retried(self):
        path = self.data / "google-reminder-ledger.json"
        records = [self.record, self.record]
        self.private_json(path, {"records": records})
        self.assertEqual(self.run_worker("fail"), 1)
        self.assertEqual(json.loads(path.read_text())["records"], records)

    def test_unsafe_queue_does_not_launch(self):
        queue = self.data / "calendar-notification-requests"
        queue.mkdir(mode=0o755)
        self.assertEqual(self.run_worker(), 0)
        self.assertFalse((self.home / "launched").exists())
        self.assertEqual(list(queue.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
