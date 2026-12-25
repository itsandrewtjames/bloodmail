import fcntl
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


WORKER = Path(__file__).resolve().parents[1] / "calendar-dav-worker"


class CalendarDavWorkerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bin = self.root / "bin"
        self.data = self.root / "private"
        self.bin.mkdir()
        self.data.mkdir(mode=0o700)
        self.log = self.root / "calls.jsonl"
        self.env = {"PATH": str(self.bin), "HOME": str(self.root), "BLOODMAIL_DIR": str(self.data),
                    "FAKE_LOG": str(self.log), "PYTHONDONTWRITEBYTECODE": "1"}
        self.fake("pinentry-qt", '''
import os, sys
sys.stdin.buffer.read()
with open(os.environ["FAKE_LOG"], "a") as log: log.write('"pinentry"\\n')
if os.environ.get("CANCEL"): print("OK\\nERR 1 canceled")
else: print("OK\\nD synthetic%25password\\nOK")
''')
        self.fake("bloodcal", '''
import json, os, sys
secret = sys.stdin.buffer.read()
with open(os.environ["FAKE_LOG"], "a") as log: log.write(json.dumps(sys.argv[1:]) + "\\n")
if secret != b"synthetic%password\\n": sys.exit(4)
sys.exit(1 if os.environ.get("FAIL") else 0)
''')

    def fake(self, name, code):
        path = self.bin / name
        path.write_text(f"#!{sys.executable}\n" + code)
        path.chmod(0o700)

    def request(self, value=None, token="123"):
        path = self.data / f"caldav-setup-{token}.request"
        path.write_text(json.dumps(value if value is not None else {
            "url": "https://calendar.example.test/dav/", "username": "user@example.test"}))
        path.chmod(0o600)
        return path

    def run_worker(self, token="123", **env):
        return subprocess.run([sys.executable, str(WORKER), token], env={**self.env, **env},
                              capture_output=True, timeout=10)

    def result(self, token="123"):
        path = self.data / f"caldav-setup-{token}.result"
        self.assertEqual(path.stat().st_mode & 0o077, 0)
        return json.loads(path.read_text())

    def test_success_password_only_on_stdin(self):
        request = self.request()
        run = self.run_worker()
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertTrue(self.result()["ok"])
        self.assertFalse(request.exists())
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual(calls, ["pinentry", ["dav", "setup", "caldav",
                                              "https://calendar.example.test/dav/", "user@example.test"]])
        for path in [*self.data.iterdir(), self.log]:
            if path.is_file():
                self.assertNotIn(b"synthetic%password", path.read_bytes())
        self.assertNotIn(b"synthetic", run.stdout + run.stderr)

    def test_cancel_and_server_failure_are_reported(self):
        for token, env, expected_calls in [("1", {"CANCEL": "1"}, 1), ("2", {"FAIL": "1"}, 2)]:
            with self.subTest(env=env):
                if self.log.exists(): self.log.unlink()
                self.request(token=token)
                self.assertEqual(self.run_worker(token, **env).returncode, 0)
                self.assertFalse(self.result(token)["ok"])
                self.assertEqual(len(self.log.read_text().splitlines()), expected_calls)

    def test_invalid_input_never_prompts_or_invokes_bloodcal(self):
        for i, url in enumerate(["http://calendar.example.test/", "https://user:pass@example.test/",
                                 "https://example.test/?token=secret", "https://example.test/\n"]):
            token = str(i)
            self.request({"url": url, "username": "user"}, token)
            self.assertEqual(self.run_worker(token).returncode, 0)
            self.assertFalse(self.result(token)["ok"])
        self.assertFalse(self.log.exists())

    def test_concurrent_setup_reports_busy_without_prompt(self):
        with (self.data / ".caldav-setup.lock").open("w") as lock:
            os.chmod(lock.name, 0o600)
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            request = self.request()
            self.assertEqual(self.run_worker().returncode, 0)
            self.assertFalse(self.result()["ok"])
            self.assertIn("in progress", self.result()["message"])
            self.assertFalse(request.exists())
        self.assertFalse(self.log.exists())

    def test_symlink_or_public_request_is_not_read(self):
        target = self.root / "outside"
        target.write_text('{}')
        (self.data / "caldav-setup-1.request").symlink_to(target)
        self.assertNotEqual(self.run_worker("1").returncode, 0)
        request = self.request(token="2")
        request.chmod(0o644)
        self.assertNotEqual(self.run_worker("2").returncode, 0)
        self.assertFalse(self.log.exists())
        self.assertEqual(target.read_text(), '{}')

    def test_malformed_json_returns_safe_failure(self):
        request = self.request()
        request.write_text("{")
        self.assertEqual(self.run_worker().returncode, 0)
        self.assertFalse(self.result()["ok"])
        self.assertFalse(self.log.exists())

    def test_timeout_is_unconfirmed_and_never_retried(self):
        worker = runpy.run_path(str(WORKER))
        request = {"url": "https://calendar.example.test/dav/", "username": "user"}
        globals_ = worker["setup"].__globals__
        with patch.dict(globals_, {"prompt_password": lambda _: (b"synthetic", "")}):
            with patch("shutil.which", return_value="/fake/bloodcal"), patch(
                    "subprocess.run", side_effect=subprocess.TimeoutExpired("fake", 180)) as run:
                ok, message = worker["setup"](request)
        self.assertFalse(ok)
        self.assertIn("unconfirmed", message)
        self.assertEqual(run.call_count, 1)

    def test_missing_bloodcal_never_prompts(self):
        (self.bin / "bloodcal").unlink()
        self.request()
        self.assertEqual(self.run_worker().returncode, 0)
        self.assertFalse(self.result()["ok"])
        self.assertFalse(self.log.exists())

    def test_native_source_lifecycle_keeps_password_off_arguments_and_results(self):
        companion = self.root / "caldav" / "bloodmail-caldav"
        companion.parent.mkdir()
        companion.write_text(f"#!{sys.executable}\n" + """
import json, os, sys
password = sys.stdin.buffer.read()
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps([sys.argv[1:], password == b"synthetic%password\\n"]) + "\\n")
print(json.dumps({"ok": True, "message": "Source updated."}))
""")
        companion.chmod(0o700)
        for token, operation in enumerate(("connect", "rotate", "remove"), 1):
            self.request({"operation": operation, "id": "cd1234", "name": "Work",
                          "url": "https://calendar.example.test/dav/", "username": "reader"}, str(token))
            self.assertEqual(self.run_worker(str(token), BLOODMAIL_ROOT=str(self.root)).returncode, 0)
            self.assertTrue(self.result(str(token))["ok"])
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual(calls[0], "pinentry")
        self.assertEqual(calls[1], [["connect", "cd1234", "Work", "https://calendar.example.test/dav/", "reader"], True])
        self.assertEqual(calls[2], "pinentry")
        self.assertEqual(calls[3], [["rotate", "cd1234"], True])
        self.assertEqual(calls[4], [["remove", "cd1234"], False])
        for path in [*self.data.iterdir(), self.log]:
            if path.is_file():
                self.assertNotIn(b"synthetic%password", path.read_bytes())

    def test_native_invalid_source_never_prompts(self):
        for token, url in enumerate(("http://example.test/", "https://user:pass@example.test/",
                                     "https://example.test/a/%2e%2e/", "https://example.test/a/%0a/"), 1):
            self.request({"operation": "connect", "id": "cd1234", "name": "Work",
                          "url": url, "username": "reader"}, str(token))
            self.assertEqual(self.run_worker(str(token), BLOODMAIL_ROOT=str(self.root)).returncode, 0)
            self.assertFalse(self.result(str(token))["ok"])
        self.assertFalse(self.log.exists())


if __name__ == "__main__":
    unittest.main()
