#!/usr/bin/env python3
"""Exercise prepared mail with a synthetic Gmail identity and an isolated outbox."""
import base64
from email import policy
from email.parser import BytesParser
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest

SOURCE = Path(__file__).resolve().parent.parent
GMAIL = '''#!/usr/bin/python3
import json, os, sys
from pathlib import Path
assert sys.argv[1:] == ["--account", "me@example.invalid", "resource"]
p = json.load(sys.stdin)
with (Path(os.environ["BLOODMAIL_ROOT"]) / "calls").open("a") as f:
    f.write(p["method"] + "\\n")
if p["method"] == "sendAs":
    print(json.dumps({"sendAs":[
        {"sendAsEmail":"me@example.invalid","displayName":"Me","isPrimary":True},
        {"sendAsEmail":"alias@example.invalid","displayName":"Alias","isDefault":True},
        {"sendAsEmail":"pending@example.invalid","verificationStatus":"pending"}]}))
elif p["method"] == "send":
    print(json.dumps({} if os.environ.get("FAKE_SEND_UNKNOWN") else {"id":"sent-fixture"}))
else:
    sys.exit(2)
'''


class PreparedSendTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.build.cleanup)
        cls.root = Path(cls.build.name)
        for name in ("cli", "providers"):
            dest = cls.root / name
            dest.mkdir()
            for path in (SOURCE / name).glob("*.blood"):
                if path.is_file():
                    shutil.copy2(path, dest / path.name)
            package = dest / "package.blood"
            package.write_text(package.read_text().replace('toolchain: "0.0.19"', ''))
        (cls.root / "workspace.blood").write_text('Workspace {members:["cli","providers"],toolchain:"0.0.19"}\n')
        subprocess.run(["blood", "build", "mailcli.main", "-o", "bloodmail-cli"],
                       cwd=cls.root / "cli", check=True)
        gmail = cls.root / "gmail" / "bloodmail-gmail"
        gmail.parent.mkdir()
        gmail.write_text(GMAIL)
        gmail.chmod(0o700)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)
        self.dir.chmod(0o700)
        registry = self.dir / "gmail"
        registry.mkdir(mode=0o700)
        profile = registry / "account-me@example.invalid.json"
        profile.write_text(json.dumps({"email": "me@example.invalid"}))
        profile.chmod(0o600)
        self.env = {"HOME": str(self.dir), "BLOODMAIL_DIR": str(self.dir),
                    "BLOODMAIL_GMAIL_DIR": str(registry), "BLOODMAIL_ROOT": str(self.root),
                    "PATH": os.environ["PATH"],
                    "LD_LIBRARY_PATH": os.environ.get("LD_LIBRARY_PATH", "")}
        self.proc = subprocess.Popen([self.root / "cli/bloodmail-cli", "serve"], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=self.env)
        self.addCleanup(self.stop)
        self.seq = 0
        self.account = "me@example.invalid"

    def stop(self):
        if self.proc.poll() is None:
            self.proc.stdin.close()
            self.proc.wait(timeout=15)
        self.proc.stdout.close()
        self.proc.stderr.close()

    def rpc(self, method, params, error=None):
        self.seq += 1
        self.proc.stdin.write(json.dumps({"jsonrpc":"2.0", "id":self.seq, "method":method, "params":params}) + "\n")
        self.proc.stdin.flush()
        while True:
            response = json.loads(self.proc.stdout.readline())
            if response.get("id") == self.seq:
                break
        if error:
            expected = "Invalid params" if error == "invalid_params" else error
            self.assertEqual(response.get("error", {}).get("message"), expected, response)
            return
        self.assertNotIn("error", response, response)
        return response["result"]

    def test_preview_sender_and_validation(self):
        p = {"account": self.account, "to":["Reader <reader@example.invalid>"],
             "cc":["reader@example.invalid"], "bcc":["hidden@example.invalid"],
             "subject":"A plan", "body":"First\nSecond\n", "sendId":"preview-id"}
        result = self.rpc("mail.send", p)
        self.assertEqual(result["from"], "Alias <alias@example.invalid>")
        self.assertEqual(result["to"], ["Reader <reader@example.invalid>"])
        self.assertEqual(result["cc"], [])
        self.assertFalse(result["executed"])
        self.assertFalse((self.dir / "outbox-rpc").exists())
        self.rpc("mail.send", {**p, "from":"pending@example.invalid"}, "mail_send_sender_unavailable")
        self.rpc("mail.send", {**p, "from":"other@example.invalid"}, "mail_send_sender_unavailable")
        self.rpc("mail.send", {**p, "subject":"injected\r\nBcc: bad@example.invalid"}, "mail_send_invalid_header")
        self.rpc("mail.send", {**p, "sendId":"bad\n"}, "invalid_params")
        self.rpc("mail.send", {**p, "sendId":"bad\u202e"}, "invalid_params")
        special = self.rpc("mail.send", {"account":self.account, "to":["a!b%tag@example.invalid"]})
        self.assertEqual(special["to"], ["a!b%tag@example.invalid"])

    def test_imap_configured_sender_name(self):
        profile = self.dir / "imap:1111111111111111.profile"
        profile.write_text(json.dumps({"fromAddress":"named@example.invalid", "displayName":"Jane Example"}))
        profile.chmod(0o600)
        result = self.rpc("mail.send", {"account":"imap:named@example.invalid", "to":["reader@example.invalid"]})
        self.assertEqual(result["from"], "Jane Example <named@example.invalid>")

    def test_immutable_mime_and_idempotence(self):
        path = self.dir / "backing.bin"
        path.write_bytes(b"original\x00\xff")
        p = {"account":self.account, "from":"me@example.invalid", "to":["reader@example.invalid"],
             "cc":["cc@example.invalid"], "bcc":["hidden@example.invalid"], "subject":"Résumé",
             "body":"Line one\nLine two\n", "attachments":[{"path":str(path), "name":"reviewed.txt", "size":10}],
             "execute":True, "sendId":"stable-id"}
        try:
            first = self.rpc("mail.send", p)
            self.assertTrue(first["executed"])
            self.assertEqual(first["sendId"], "stable-id")
            second = self.rpc("mail.send", p)
            self.assertEqual(second["sendId"], "stable-id")
            snapshot = self.rpc("outbox.snapshot", {"accountId":self.account, "sendId":"stable-id", "includePayloads":True})
            self.assertEqual(len(snapshot["entries"]), 1)
            payload = snapshot["entries"][0]["payload"]
            raw = base64.urlsafe_b64decode(payload["raw"] + "=" * (-len(payload["raw"]) % 4))
            msg = BytesParser(policy=policy.default).parsebytes(raw)
            self.assertEqual(str(msg["From"]), "Me <me@example.invalid>")
            self.assertEqual(str(msg["Bcc"]), "hidden@example.invalid")
            self.assertEqual(str(msg["Subject"]), "Résumé")
            self.assertEqual(msg.get_body().get_content(), p["body"])
            attachment = next(msg.iter_attachments())
            self.assertEqual(attachment.get_filename(), "reviewed.txt")
            self.assertEqual(attachment.get_payload(decode=True), path.read_bytes())
            self.rpc("mail.send", {**p, "body":"Changed"}, "outbox_send_id_conflict")
            path.write_bytes(b"replaced!!")
            self.assertEqual(len(path.read_bytes()), 10)
            frozen = self.rpc("outbox.snapshot", {"accountId":self.account, "sendId":"stable-id", "includePayloads":True})
            self.assertEqual(frozen["entries"][0]["payload"]["raw"], payload["raw"])
            path.unlink()
            self.rpc("mail.send", p, "mail_send_attachment_unreadable")
        finally:
            self.rpc("outbox.undo", {"accountId":self.account, "sendId":"stable-id"})
        self.assertNotIn("send\n", (self.root / "calls").read_text())

    def test_attachment_size_and_symlink_refused(self):
        path = self.dir / "file"
        path.write_bytes(b"abc")
        link = self.dir / "link"
        link.symlink_to(path)
        p = {"account":self.account, "to":["reader@example.invalid"]}
        self.rpc("mail.send", {**p, "attachments":[{"path":str(path), "name":"a", "size":2}]},
                 "mail_send_attachment_changed")
        self.rpc("mail.send", {**p, "attachments":[{"path":str(link), "name":"a", "size":3}]},
                 "mail_send_attachment_not_regular")
        self.rpc("mail.send", {**p, "attachments":[{"path":str(path), "name":"../a", "size":3}]},
                 "mail_send_attachment_name")

    def once(self, args, data, env=None):
        return subprocess.run([self.root / "cli/bloodmail-cli", *args], input=data, text=True,
                              capture_output=True, env=env or self.env, timeout=15)

    def test_one_shot_preview_and_completion(self):
        preview = self.once(["send", "--omamail", "--json", "--account", self.account,
                             "--to", "reader@example.invalid"], "Private body")
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertFalse(json.loads(preview.stdout)["result"]["executed"])
        self.assertFalse((self.dir / "outbox-rpc").exists())

        for generic in (True, False):
            for unknown in (False, True):
                with self.subTest(generic=generic, unknown=unknown):
                    env = dict(self.env)
                    if unknown:
                        env["FAKE_SEND_UNKNOWN"] = "1"
                    if generic:
                        args = ["call", "mail.send", "--json"]
                        data = json.dumps({"account":self.account, "to":["reader@example.invalid"],
                                           "body":"Private body", "execute":True,
                                           "sendId":"unknown" if unknown else "confirmed"})
                    else:
                        args = ["send", "--omamail", "--json", "--account", self.account,
                                "--to", "reader@example.invalid", "--execute"]
                        data = "Private body"
                    child = subprocess.Popen([self.root / "cli/bloodmail-cli", *args], stdin=subprocess.PIPE,
                                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
                    try:
                        child.stdin.write(data)
                        child.stdin.close()
                        child.stdin = None
                        deadline = time.monotonic() + 8
                        ledger = self.dir / "outbox-rpc/entries.json"
                        previous = len(json.loads(ledger.read_text())["entries"]) if ledger.exists() else 0
                        while time.monotonic() < deadline:
                            if ledger.exists():
                                rows = json.loads(ledger.read_text())["entries"]
                                if any(row["state"] == "queued" for row in rows):
                                    break
                            self.assertIsNone(child.poll(), "one-shot exited while queued")
                            time.sleep(.02)
                        else:
                            self.fail("one-shot did not queue")
                        self.assertIsNone(child.poll(), "one-shot returned before confirmation")
                        flush = self.once(["call", "outbox.flush", "--json"],
                                          json.dumps({"accountId":self.account}))
                        self.assertEqual(flush.returncode, 0, flush.stdout + flush.stderr)
                        stdout, stderr = child.communicate(timeout=12)
                        value = json.loads(stdout)
                        state = value["result"]["outbox"]["entries"][-1]["state"]
                        self.assertEqual(state, "unknown" if unknown else "sent", (value, stderr))
                        self.assertNotIn("Private body", stdout)
                        if generic or not unknown:
                            self.assertEqual(child.returncode, 0, (value, stderr))
                            self.assertTrue(value["ok"])
                        else:
                            self.assertEqual(child.returncode, 1)
                            self.assertEqual(value["error"]["code"], "outbox_delivery_unknown")
                    finally:
                        if child.poll() is None:
                            child.kill()
                            child.communicate()


if __name__ == "__main__":
    unittest.main()
