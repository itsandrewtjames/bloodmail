import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class WorkerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.worker = self.root / "worker"
        shutil.copy2(ROOT / "worker", self.worker)
        fake = self.root / "bloodmail-assistant"
        fake.write_text(
            f"#!{sys.executable}\n"
            "import json, sys\n"
            "request = json.load(sys.stdin)\n"
            "assert sys.argv[1:] == ['ask']\n"
            "assert request['consent'] is True\n"
            "if request.get('fail'): sys.exit(1)\n"
            "print(json.dumps({'answer':'Synthetic response'}))\n"
        )
        fake.chmod(0o755)
        self.path = self.root / "turn-123"

    def test_success_removes_request_and_publishes_result(self):
        request = Path(str(self.path) + ".request")
        request.write_text(json.dumps({"consent": True, "body": "Synthetic"}))
        subprocess.run([str(self.worker), str(self.path)], check=True)
        self.assertFalse(request.exists())
        self.assertEqual(json.loads(Path(str(self.path) + ".ready").read_text())["answer"], "Synthetic response")

    def test_failure_removes_request_and_does_not_publish_answer(self):
        request = Path(str(self.path) + ".request")
        request.write_text(json.dumps({"consent": True, "fail": True}))
        result = subprocess.run([str(self.worker), str(self.path)])
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(request.exists())
        self.assertTrue(Path(str(self.path) + ".failed").exists())
        self.assertFalse(Path(str(self.path) + ".ready").exists())

    def test_cancel_before_start_never_runs_agent(self):
        Path(str(self.path) + ".request").write_text(json.dumps({"consent": True}))
        Path(str(self.path) + ".cancel").touch()
        result = subprocess.run([str(self.worker), str(self.path)], timeout=5)
        self.assertEqual(result.returncode, 0)
        self.assertTrue(Path(str(self.path) + ".cancelled").exists())
        self.assertFalse(Path(str(self.path) + ".ready").exists())
        self.assertFalse(Path(str(self.path) + ".request").exists())

    def test_cancel_stops_the_agent_and_its_children(self):
        fake = self.root / "bloodmail-assistant"
        fake.write_text(
            f"#!{sys.executable}\n"
            "import os, subprocess, sys, time\n"
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            "open(os.environ['PID_FILE'], 'w').write(str(os.getpid()) + ' ' + str(child.pid))\n"
            "time.sleep(60)\n"
        )
        fake.chmod(0o755)
        Path(str(self.path) + ".request").write_text(json.dumps({"consent": True}))
        pid_file = self.root / "pids"
        process = subprocess.Popen([str(self.worker), str(self.path)], env=dict(os.environ, PID_FILE=str(pid_file)))
        self.addCleanup(lambda: process.poll() is None and process.kill())
        for _ in range(200):
            if pid_file.exists() and pid_file.read_text():
                break
            time.sleep(0.025)
        self.assertTrue(pid_file.exists())
        pids = [int(pid) for pid in pid_file.read_text().split()]
        Path(str(self.path) + ".cancel").touch()
        self.assertEqual(process.wait(timeout=5), 0)
        self.assertTrue(Path(str(self.path) + ".cancelled").exists())
        self.assertFalse(Path(str(self.path) + ".ready").exists())
        self.assertFalse(Path(str(self.path) + ".request").exists())
        for pid in pids:
            stat = Path(f"/proc/{pid}/stat")
            self.assertTrue(not stat.exists() or stat.read_text().split()[2] == "Z", f"{pid} is still running")


if __name__ == "__main__":
    unittest.main()
