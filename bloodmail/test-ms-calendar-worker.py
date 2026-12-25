#!/usr/bin/env python3
"""Exercise local Microsoft calendar job handling with a fake runner."""
import json
import os
import runpy
from pathlib import Path
import subprocess
import tempfile
import unittest

WORKER = Path(__file__).resolve().parent / "ms-calendar-worker"
FAKE = r'''#!/usr/bin/python3
import json, sys
from pathlib import Path
root = Path(__file__).resolve().parent
account, action = sys.argv[1:]
request = json.load(sys.stdin) if action == "calendar-request" else None
with (root / "calls").open("a") as f:
    f.write(json.dumps([account, action, request]) + "\n")
if action == "calendar-browser-login":
    print("Open this URL to sign in to Microsoft.", file=sys.stderr)
    print("https://login.microsoftonline.com/common/oauth2/v2.0/authorize?state=fake", file=sys.stderr)
    print(json.dumps({"signedIn": True}))
elif action == "calendar-login":
    print("Open https://microsoft.com/devicelogin and enter ABCD-1234", file=sys.stderr)
    print(json.dumps({"signedIn": True}))
elif action == "calendar-logout":
    print(json.dumps({"signedIn": False}))
elif request["operation"] == "sync":
    if (root / "fail").exists(): sys.exit(1)
    print(json.dumps({"ok": True, "sources": [{"account": account, "id": "cal", "name": "Work", "writable": True, "primary": True}],
                      "rows": [{"sourceId": "mscal:" + account.replace(":", "%3A") + ":cal:evt:rev"}]}))
else:
    if (root / "fail").exists(): sys.exit(1)
    print(json.dumps({"ok": True}))
'''


class WorkerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="mscal-worker-test-")
        self.root = Path(self.temp.name)
        self.data = self.root / "data"
        self.data.mkdir(mode=0o700)
        runner = self.root / "run-linux"
        runner.write_text(FAKE)
        runner.chmod(0o755)
        self.env = {"BLOODMAIL_ROOT": str(self.root), "BLOODMAIL_DIR": str(self.data), "PATH": "/usr/bin:/bin"}
        self.token = 0

    def tearDown(self):
        self.temp.cleanup()

    def job(self, **request):
        self.token += 1
        stem = self.data / ("mscal-job-" + str(self.token))
        path = stem.with_suffix(".request")
        path.write_text(json.dumps(request))
        path.chmod(0o600)
        subprocess.run([str(WORKER), str(self.token)], env=self.env, check=True, timeout=10)
        self.assertFalse(path.exists())
        self.assertFalse(stem.with_suffix(".progress").exists())
        return json.loads(stem.with_suffix(".result").read_text())

    def test_login_progress_contains_only_validated_code_or_url(self):
        module = runpy.run_path(str(WORKER))
        progress = self.root / "progress"
        module["call"](self.root, "graph", "browser-login", progress=progress)
        self.assertEqual(json.loads(progress.read_text()),
                         {"url":"https://login.microsoftonline.com/common/oauth2/v2.0/authorize?state=fake"})
        module["call"](self.root, "graph", "login", progress=progress)
        self.assertEqual(json.loads(progress.read_text()), {"code":"ABCD-1234"})

    def test_link_sync_mutation_and_disconnect_are_scoped(self):
        first, second = "graph:0123456789abcdef", "outlook:fedcba9876543210"
        self.assertTrue(self.job(action="browser-login", account=first)["ok"])
        self.assertTrue(self.job(action="login", account=second)["ok"])
        result = self.job(action="sync", **{"from":"2026-12-24", "to":"2026-12-25"})
        self.assertEqual([s["account"] for s in result["sources"]], [first, second])
        cache = self.data / "mscal-cache.json"
        before = cache.read_text()
        (self.root / "fail").touch()
        self.assertFalse(self.job(action="sync", **{"from":"2026-12-24", "to":"2026-12-25"})["ok"])
        self.assertEqual(cache.read_text(), before)
        request = {"operation":"delete", "calendarId":"cal", "eventId":"evt", "etag":"rev"}
        self.assertTrue(self.job(action="request", account=first, request=request)["uncertain"])
        (self.root / "fail").unlink()
        self.assertTrue(self.job(action="request", account=first, request=request)["ok"])
        self.assertTrue(self.job(action="logout", account=first)["ok"])
        linked = json.loads((self.data / "mscal-linked.json").read_text())["accounts"]
        self.assertEqual(linked, [second])
        self.assertFalse(self.job(action="request", account=first, request=request)["ok"])
        self.assertEqual([s["account"] for s in json.loads(cache.read_text())["sources"]], [second])


if __name__ == "__main__":
    unittest.main()
