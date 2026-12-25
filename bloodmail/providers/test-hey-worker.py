#!/usr/bin/env python3
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


class HeyWorkerTest(unittest.TestCase):
    def test_supported_actions_require_receipts_and_unknown_results_are_uncertain(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            shutil.copy2(Path(__file__).resolve().parent.parent / "worker", root / "worker")
            runner = root / "run-linux"
            runner.write_text("""#!/usr/bin/python3
import json, os, sys
from pathlib import Path
root = Path(os.environ['XDG_DATA_HOME'])
with (root / 'calls').open('a') as f:
    f.write(json.dumps(sys.argv[1:]) + '\\n')
identity = sys.argv[-1]
if identity == '13:35': sys.exit(6)
if identity == '14:36': sys.exit(4)
if identity == '15:37': print('{\"applied\":false}')
else: print('{\"applied\":true}')
""")
            runner.chmod(0o755)
            data = root / "data"
            mailbox = data / "bloodmail"
            mailbox.mkdir(parents=True)
            request = mailbox / "job-123.request"
            request.write_text(json.dumps({"items": [
                {"account": "hey", "id": identity, "verb": verb}
                for identity, verb in [("12:34", "read"), ("13:35", "spam"),
                                       ("14:36", "trash"), ("15:37", "restore"),
                                       ("16:38", "archive"), ("17:39", "star"),
                                       ("18:bad", "unread")]
            ]}))
            env = {"HOME": str(root), "XDG_DATA_HOME": str(data), "PATH": "/usr/bin:/bin"}
            subprocess.run([str(root / "worker"), "123", "batch", "hey"], env=env, check=True)
            receipt = json.loads((mailbox / "job-123.ready").read_text())
            self.assertEqual(receipt, {"indexes": [0], "moves": [], "uncertain": [1, 3]})
            calls = [json.loads(line) for line in (data / "calls").read_text().splitlines()]
            self.assertEqual(calls, [["hey", "action", verb, identity] for identity, verb in
                                     [("12:34", "read"), ("13:35", "spam"),
                                      ("14:36", "trash"), ("15:37", "restore")]])
            self.assertFalse(request.exists())


if __name__ == "__main__":
    unittest.main()
