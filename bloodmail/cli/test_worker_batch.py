"""Exercise the batch worker with a local fake run-linux and synthetic requests."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class WorkerBatchTest(unittest.TestCase):
    def test_direct_move_preserves_uncertainty_without_claiming_success(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            app = base / "app"
            data = base / "bloodmail"
            app.mkdir()
            data.mkdir()
            worker = app / "worker"
            shutil.copy2(Path(__file__).resolve().parent.parent / "worker", worker)
            fake = app / "run-linux"
            fake.write_text("#!" + sys.executable + """
import json, os, sys
mode = os.environ["MODE"]
if mode == "success":
    print(json.dumps({"ok": True, "id": "55.99:Archive"}))
elif mode == "uncertain":
    print(json.dumps({"ok": False, "uncertain": True}))
    sys.exit(1)
else:
    sys.exit(1)
""")
            fake.chmod(0o755)
            for token, mode in enumerate(("success", "uncertain", "refused"), 1):
                job = data / ("job-" + str(token))
                Path(str(job) + ".request").write_text(json.dumps({"id": "42.7:Inbox", "target": "Archive"}))
                result = subprocess.run(["/bin/bash", str(worker), str(token), "move", "imap"],
                                        env={"PATH": os.defpath, "HOME": str(base), "XDG_DATA_HOME": str(base), "MODE": mode},
                                        timeout=15)
                if mode == "refused":
                    self.assertNotEqual(result.returncode, 0)
                    self.assertTrue(Path(str(job) + ".failed").exists())
                    self.assertFalse(Path(str(job) + ".ready").exists())
                else:
                    self.assertEqual(result.returncode, 0)
                    expected = {"ok": True, "id": "55.99:Archive"} if mode == "success" else {"ok": False, "uncertain": True}
                    self.assertEqual(json.loads(Path(str(job) + ".ready").read_text()), expected)

    def test_moves_report_only_valid_acknowledgements(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            app = base / "app"
            data = base / "bloodmail"
            app.mkdir()
            data.mkdir()
            worker = app / "worker"
            shutil.copy2(Path(__file__).resolve().parent.parent / "worker", worker)
            fake = app / "run-linux"
            fake.write_text("#!" + sys.executable + """
import json, sys
from pathlib import Path
with Path("calls").open("a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[-1] == "42.7:Inbox":
    print(json.dumps({"ok": True, "id": "55.99:Archive"}))
elif sys.argv[-1] == "42.8:Inbox":
    print(json.dumps({"ok": True, "id": ""}))
elif sys.argv[-1] == "42.9:Inbox":
    print(json.dumps({"ok": False, "id": "55.100:Trash"}))
elif sys.argv[-1] == "42.10:Inbox":
    sys.exit(1)
elif sys.argv[-1] == "42.11:Inbox":
    print(json.dumps({"ok": False, "uncertain": True}))
    sys.exit(1)
else:
    print("{}")
""")
            fake.chmod(0o755)
            items = [
                {"account": "imap:0123456789abcdef", "id": "42.7:Inbox", "verb": "archive"},
                {"account": "outlook:0123456789abcdef", "id": "42.8:Inbox", "verb": "trash"},
                {"account": "imap", "id": "42.9:Inbox", "verb": "trash"},
                {"account": "imap", "id": "42.10:Inbox", "verb": "archive"},
                {"account": "gmail:ada@example.test", "id": "gmail-id", "verb": "archive"},
                {"account": "imap", "id": "42.11:Inbox", "verb": "archive"},
            ]
            (data / "job-123.request").write_text(json.dumps({"items": items}))
            subprocess.run(["/bin/bash", str(worker), "123", "batch", "imap"],
                           env={"PATH": os.defpath, "HOME": str(base), "XDG_DATA_HOME": str(base)},
                           check=True, timeout=15)
            self.assertEqual(json.loads((data / "job-123.ready").read_text()),
                             {"indexes": [0, 1, 4], "moves": [
                                 {"index": 0, "id": "55.99:Archive"}, {"index": 1, "id": ""}],
                              "uncertain": [5]})
            calls = [json.loads(line) for line in (app / "calls").read_text().splitlines()]
            self.assertEqual(calls[0], ["imap:0123456789abcdef", "archive", "42.7:Inbox"])
            self.assertEqual(calls[1], ["outlook:0123456789abcdef", "trash", "42.8:Inbox"])
            self.assertEqual(calls[-2], ["gmail", "--account", "ada@example.test", "archive", "gmail-id"])
            self.assertFalse((data / "job-123.failed").exists())


if __name__ == "__main__":
    unittest.main()
