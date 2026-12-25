import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


class SearchWorkerTest(unittest.TestCase):
    def test_gmail_search_page_routes_private_request_and_binds_account(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            shutil.copy2(Path(__file__).resolve().parents[2] / "worker", root / "worker")
            runner = root / "run-linux"
            runner.write_text("""#!/usr/bin/python3
import json, os, sys
from pathlib import Path
root = Path(os.environ['XDG_DATA_HOME'])
(root / 'call').write_text(json.dumps({'args': sys.argv[1:], 'request': json.load(sys.stdin) if 'search-page' in sys.argv else None}))
print(json.dumps({'messages': [{'id': 'm1', 'date': '1760000000000'}],
                  'nextPageToken': 'page+2', 'estimate': 4, 'warning': 'partial'}))
""")
            runner.chmod(0o755)
            data = root / "data"
            mailbox = data / "bloodmail"
            mailbox.mkdir(parents=True)
            request = {"query": "from:ada & report", "pageToken": "page+1", "pageSize": 25}
            path = mailbox / "job-123.request"
            path.write_text(json.dumps(request))
            env = {"HOME": str(root), "XDG_DATA_HOME": str(data), "PATH": "/usr/bin:/bin"}
            subprocess.run([str(root / "worker"), "123", "search-page", "gmail:me@example.org"],
                           env=env, check=True)
            receipt = json.loads((mailbox / "job-123.ready").read_text())
            self.assertEqual(receipt["nextPageToken"], "page+2")
            self.assertEqual(receipt["warning"], "partial")
            self.assertEqual(receipt["messages"][0]["account"], "gmail:me@example.org")
            self.assertEqual(json.loads((data / "call").read_text()),
                             {"args": ["gmail", "--account", "me@example.org", "search-page"], "request": request})
            self.assertFalse(path.exists())
            (data / "call").unlink()
            path.write_text(json.dumps(dict(request, pageToken="bad\n")))
            subprocess.run([str(root / "worker"), "123", "search-page", "gmail:me@example.org"], env=env)
            self.assertTrue((mailbox / "job-123.failed").exists())
            self.assertFalse((data / "call").exists())
            subprocess.run([str(root / "worker"), "124", "sync", "gmail:me@example.org"],
                           env=env, check=True)
            sync = json.loads((mailbox / "job-124.ready").read_text())
            self.assertEqual(sync["warning"], "partial")
            self.assertEqual(sync["messages"][0]["account"], "gmail:me@example.org")


if __name__ == "__main__":
    unittest.main()
