import json
import shutil
import subprocess
import sys
import tempfile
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


if __name__ == "__main__":
    unittest.main()
