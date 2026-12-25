#!/usr/bin/env python3
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent
PROGRAM = Path(os.environ.get("WATCH_PROVIDER_BIN", ROOT / "bloodmail-provider.bin"))
CURL = r'''#!/usr/bin/python3
import json, sys
from pathlib import Path
config = {}
for line in sys.stdin.read().splitlines():
    if " = " in line:
        key, value = line.split(" = ", 1)
        if value.startswith('"'):
            config[key] = json.loads(value)
url = config["url"]
root = Path(__file__).resolve().parent
with (root / "calls").open("a") as log:
    log.write(url + "\n")
if url.startswith("https://graph.microsoft.com/v1.0/me/messages/m1/attachments?"):
    result = {"value":[
        {"@odata.type":"#microsoft.graph.fileAttachment", "id":"file", "name":"file.bin",
         "contentType":"application/octet-stream", "size":4},
        {"@odata.type":"#microsoft.graph.itemAttachment", "id":"item", "name":"Forwarded.eml",
         "contentType":None, "size":999},
        {"@odata.type":"#microsoft.graph.referenceAttachment", "id":"link", "name":"Remote",
         "size":10}]}
    sys.stdout.write(json.dumps(result) + "\n200")
elif url.endswith("/attachments/item/$value") or url.endswith("/attachments/file/$value"):
    data = b"From: sender@example.test\r\n\r\nAttached message" if "/item/" in url else b"abcd"
    if (root / "wrong-file").exists() and "/file/" in url:
        data = b"wrong size"
    Path(config["output"]).write_bytes(data)
    sys.stdout.write("\n200")
else:
    sys.stdout.write("{}\n404")
'''


class GraphItemAttachments(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        curl = self.root / "curl"
        curl.write_text(CURL)
        curl.chmod(0o755)
        self.env = {"PATH":str(self.root) + ":/usr/bin:/bin", "HOME":str(self.root),
                    "BLOODMAIL_GRAPH_TOKEN":"synthetic"}

    def cli(self, *args):
        return subprocess.run([PROGRAM, "graph", *args], env=self.env, capture_output=True,
                              text=True, timeout=20)

    def test_item_is_saved_as_returned_mime_and_reference_is_never_fetched(self):
        listed = self.cli("parts", "m1")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        parts = json.loads(listed.stdout)["attachments"]
        self.assertEqual([p["part"] for p in parts], ["file", "item"])
        destination = self.root / "forwarded.eml"
        saved = self.cli("attachment", "m1", "item", str(destination))
        self.assertEqual(saved.returncode, 0, saved.stderr)
        self.assertEqual(destination.read_bytes(), b"From: sender@example.test\r\n\r\nAttached message")
        self.assertEqual(destination.stat().st_mode & 0o777, 0o600)
        self.assertNotEqual(self.cli("attachment", "m1", "link", str(self.root / "link")).returncode, 0)
        self.assertNotIn("/link/", (self.root / "calls").read_text())

    def test_file_size_and_existing_destination_are_still_checked(self):
        (self.root / "wrong-file").touch()
        target = self.root / "file.bin"
        self.assertNotEqual(self.cli("attachment", "m1", "file", str(target)).returncode, 0)
        self.assertFalse(target.exists())
        (self.root / "wrong-file").unlink()
        target.write_bytes(b"existing")
        self.assertNotEqual(self.cli("attachment", "m1", "file", str(target)).returncode, 0)
        self.assertEqual(target.read_bytes(), b"existing")


if __name__ == "__main__":
    unittest.main()
