"""Exercise HEY conversion against a private fake executable only."""
import base64
from email.message import EmailMessage
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parent


class HeyOutbox(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "cli").mkdir()
        (self.root / "providers").mkdir()
        shutil.copy(HERE / "outbox_hey.py", self.root / "cli/outbox_hey.py")
        self.provider = self.root / "providers/bloodmail-provider"
        self.provider.write_text("""#!/usr/bin/python3
import json, os, pathlib, sys
assert sys.argv[1:] == ['hey', 'send']
assert os.environ['BLOODMAIL_HEY_ACCOUNT'] == 'sender@example.org'
req=json.load(sys.stdin)
files=[]
for path in req.get('attachments', []):
    p=pathlib.Path(path)
    files.append(dict(name=p.name, data=p.read_bytes().hex(), mode=p.stat().st_mode & 0o777))
pathlib.Path(os.environ['HOME'], 'observed').write_text(json.dumps(dict(request=req, files=files)))
print(json.dumps(dict(accepted=not pathlib.Path(os.environ['HOME'], 'reject').exists())))
""")
        self.provider.chmod(0o700)

    def run_message(self, msg, account="sender@example.org", thread="", reject=False):
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode().rstrip("=")
        if reject:
            (self.root / "reject").touch()
        env = dict(HOME=str(self.root), PATH="")
        result = subprocess.run(["/usr/bin/python3", "-I", self.root / "cli/outbox_hey.py"],
                                input=json.dumps(dict(account=account, raw=raw, threadId=thread)),
                                text=True, capture_output=True, env=env, timeout=10, check=True)
        return json.loads(result.stdout)["status"]

    @staticmethod
    def message():
        msg = EmailMessage()
        msg["From"] = "Sender <sender@example.org>"
        msg["To"] = "One <one@example.org>, two@example.org"
        msg["Cc"] = "copy@example.org"
        msg["Bcc"] = "blind@example.org"
        msg["Subject"] = "Hello 世界"
        msg.set_content("Private body")
        return msg

    def test_private_attachment_and_cleanup(self):
        msg = self.message()
        msg.add_attachment(b"private bytes", maintype="application", subtype="octet-stream",
                           filename="résumé.txt")
        self.assertEqual(self.run_message(msg), "sent")
        observed = json.loads((self.root / "observed").read_text())
        request = observed["request"]
        self.assertEqual(request["to"], "one@example.org, two@example.org")
        self.assertEqual(request["bcc"], "blind@example.org")
        self.assertEqual(request["subject"], "Hello 世界")
        self.assertEqual(observed["files"], [dict(name="résumé.txt", data=b"private bytes".hex(), mode=0o600)])
        self.assertFalse(Path(request["attachments"][0]).exists())

    def test_reply_and_unconfirmed_submission(self):
        self.assertEqual(self.run_message(self.message(), thread="123:456", reject=True), "unknown")
        request = json.loads((self.root / "observed").read_text())["request"]
        self.assertEqual(request["threadId"], "456")
        self.assertNotIn("to", request)
        self.assertNotIn("subject", request)

    def test_unsupported_or_wrong_identity_never_starts_provider(self):
        self.assertEqual(self.run_message(self.message(), account="other@example.org"), "refused")
        self.assertEqual(self.run_message(self.message(), thread="123:bad"), "refused")
        html = self.message()
        html.add_alternative("<b>formatted</b>", subtype="html")
        self.assertEqual(self.run_message(html), "refused")
        unsafe = self.message()
        unsafe.add_attachment(b"x", maintype="application", subtype="octet-stream", filename="../x")
        self.assertEqual(self.run_message(unsafe), "refused")
        self.assertFalse((self.root / "observed").exists())


if __name__ == "__main__":
    unittest.main()
