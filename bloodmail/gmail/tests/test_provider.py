import base64
import hashlib
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
import urllib.parse
import urllib.request
from email import policy
from email.parser import BytesParser
from pathlib import Path

HERE = Path(__file__).resolve()
BINARY = HERE.parent.parent / "bloodmail-gmail"


def b64(data):
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def unb64(data):
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def fake_curl():
    config = {}
    for line in sys.stdin.read().splitlines():
        if " = " in line:
            key, value = line.split(" = ", 1)
            if value.startswith('"'):
                config[key] = json.loads(value)
    url = config["url"]
    method = config["request"]
    body = config.get("data-binary", "")
    with open(os.environ["MOCK_LOG"], "a") as log:
        log.write(json.dumps({"url": url, "method": method, "body": body, "header": config.get("header", "")}) + "\n")
    result = {}
    if url == "https://oauth2.googleapis.com/token":
        form = urllib.parse.parse_qs(body)
        if form["grant_type"] == ["authorization_code"]:
            challenge = Path(os.environ["MOCK_CHALLENGE"]).read_text()
            actual = b64(hashlib.sha256(form["code_verifier"][0].encode()).digest())
            if actual != challenge or form["code"] != ["synthetic-code"]:
                sys.stdout.write("{}\n400")
                return
        result = {"access_token": "synthetic-access", "refresh_token": "synthetic-refresh", "expires_in": 3600}
    elif url.endswith("/profile"):
        result = {"emailAddress": os.environ.get("MOCK_EMAIL", "me@example.com")}
    elif url.endswith("/labels"):
        result = {"labels": [{"id": "Label_1", "name": "Work"}]}
    elif "/messages?" in url:
        if "pageToken=" in url:
            result = {"messages": [{"id": "m2"}]}
        else:
            result = {"messages": [{"id": "m1"}], "nextPageToken": "page+2"}
    elif "/attachments/" in url:
        result = {"data": b64(bytes([0, 255, 1, 2])), "size": 4}
    elif url.endswith("?format=full"):
        mid = url.split("/")[-1].split("?")[0]
        result = {
            "id": mid, "threadId": "thread1", "internalDate": "1760000000000",
            "labelIds": ["INBOX", "UNREAD", "STARRED"] if mid == "m1" else ["INBOX"],
            "snippet": "fallback",
            "payload": {
                "mimeType": "multipart/alternative",
                "headers": [{"name": "From", "value": "Example <a@example.com>"},
                            {"name": "Subject", "value": "Synthetic subject"},
                            {"name": "Message-ID", "value": "<message@example.com>"},
                            {"name": "References", "value": "<previous@example.com>"},
                            {"name": "Reply-To", "value": "reply@example.com"}],
                "parts": [{"mimeType": "text/plain", "body": {"data": b64("Hello, 世界\nSecond line".encode())}},
                          {"mimeType": "application/octet-stream", "filename": "file.bin", "body": {"attachmentId": "att1", "size": 4}}]
            }
        }
    elif url.endswith("/drafts"):
        result = {"id": "draft1"}
    elif url.endswith("/messages/send"):
        result = {"id": "sent1", "threadId": "thread1"}
    elif url.endswith(("/modify", "/trash", "/untrash")):
        result = {"id": "m1"}
    else:
        sys.stdout.write("{}\n404")
        return
    sys.stdout.write(json.dumps(result) + "\n200")


def fake_open(url):
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    assert query["code_challenge_method"] == ["S256"]
    assert query["scope"] == ["https://www.googleapis.com/auth/gmail.modify"]
    Path(os.environ["MOCK_CHALLENGE"]).write_text(query["code_challenge"][0])
    callback = query["redirect_uri"][0] + "?" + urllib.parse.urlencode({"state": query["state"][0], "code": "synthetic-code"})
    subprocess.Popen([sys.executable, str(HERE), "--callback", callback], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


class ProviderTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for program, arg in [("curl", "--fake-curl"), ("xdg-open", "--fake-open")]:
            script = self.bin / program
            script.write_text("#!/bin/sh\nexec " + shlex.quote(sys.executable) + " " +
                              shlex.quote(str(HERE)) + " " + arg + ' "$@"\n')
            script.chmod(0o755)
        self.env = dict(os.environ, PATH=str(self.bin) + os.pathsep + os.environ["PATH"],
                        BLOODMAIL_GMAIL_DIR=str(self.root / "state"), MOCK_LOG=str(self.root / "requests"),
                        MOCK_CHALLENGE=str(self.root / "challenge"))
        self.env.pop("DBUS_SESSION_BUS_ADDRESS", None)
        self.client = self.root / "client.json"
        self.client.write_text(json.dumps({"installed": {"client_id": "synthetic-client", "client_secret": "synthetic-secret"}}))
        self.client.chmod(0o600)

    def cli(self, *args, data=None, ok=True):
        result = subprocess.run([str(BINARY), *args], input=data, text=True, capture_output=True, env=self.env, timeout=20)
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0)
        return result

    def connect(self):
        self.cli("setup", str(self.client))
        self.cli("login")
        store = self.root / "state" / "account.json"
        self.assertEqual(store.stat().st_mode & 0o077, 0)
        return store

    def requests(self):
        path = self.root / "requests"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_login_sync_refresh_and_get(self):
        store = self.connect()
        messages = json.loads(self.cli("sync").stdout)["messages"]
        self.assertEqual(len(messages), 2)
        self.assertEqual(messages[0], {
            "id": "m1", "sender": "Example <a@example.com>", "subject": "Synthetic subject",
            "body": "Hello, 世界\nSecond line", "date": "1760000000000", "unread": True,
            "starred": True, "folder": "Inbox", "thread": "thread1",
            "recipient": "", "cc": "", "replyTo": "reply@example.com",
            "messageId": "<message@example.com>", "references": "<previous@example.com>"
        })
        self.assertFalse(messages[1]["unread"])
        self.assertEqual(json.loads(self.cli("get", "m1").stdout), messages[0])
        store = self.root / "state" / "account-me@example.com.json"
        state = json.loads(store.read_text())
        state["expires_at"] = 0
        store.write_text(json.dumps(state))
        self.cli("get", "m2")
        self.assertIn("grant_type=refresh_token", self.requests()[-2]["body"])
        self.assertGreater(json.loads(store.read_text())["expires_at"], 0)

    def test_actions_and_send(self):
        self.connect()
        expected = {
            "archive": {"removeLabelIds": ["INBOX"], "addLabelIds": []},
            "read": {"removeLabelIds": ["UNREAD"], "addLabelIds": []},
            "unread": {"removeLabelIds": [], "addLabelIds": ["UNREAD"]},
            "star": {"removeLabelIds": [], "addLabelIds": ["STARRED"]},
            "unstar": {"removeLabelIds": ["STARRED"], "addLabelIds": []}
        }
        for action, labels in expected.items():
            self.assertEqual(json.loads(self.cli(action, "m1").stdout), {"ok": True})
            self.assertEqual(json.loads(self.requests()[-1]["body"]), labels)
        for action, endpoint in [("trash", "/trash"), ("restore", "/untrash")]:
            self.cli(action, "m1")
            self.assertTrue(self.requests()[-1]["url"].endswith(endpoint))
        self.assertEqual(json.loads(self.cli("labels").stdout)["labels"][0]["id"], "Label_1")
        self.cli("label", "m1", "add", "Label_1")
        self.assertEqual(json.loads(self.requests()[-1]["body"])["addLabelIds"], ["Label_1"])
        self.cli("label", "m1", "remove", "Label_1")
        self.assertEqual(json.loads(self.requests()[-1]["body"])["removeLabelIds"], ["Label_1"])
        self.cli("sync", "trash")
        self.assertTrue(any("includeSpamTrash=true" in r["url"] and "labelIds=TRASH" in r["url"] for r in self.requests()))
        self.cli("send", data=json.dumps({"recipient": "a@example.com", "cc": "c@example.com",
                                        "bcc": "b@example.com", "subject": "Hello 世界", "body": "Hello\nWorld"}))
        request = self.requests()[-1]
        message = BytesParser(policy=policy.default).parsebytes(unb64(json.loads(request["body"])["raw"]))
        self.assertEqual(str(message["Subject"]), "Hello 世界")
        self.assertEqual(message["From"], "me@example.com")
        self.assertEqual(message["To"], "a@example.com")
        self.assertEqual(message["Cc"], "c@example.com")
        self.assertEqual(message["Bcc"], "b@example.com")
        self.assertEqual(message.get_content(), "Hello\nWorld")

    def test_accounts_search_drafts_and_attachments(self):
        self.connect()
        self.env["MOCK_EMAIL"] = "other@example.com"
        self.cli("login")
        accounts = json.loads(self.cli("accounts").stdout)["accounts"]
        self.assertEqual(set(accounts), {"me@example.com", "other@example.com"})
        self.cli("--account", "me@example.com", "search", "from:alice subject:hello")
        self.assertTrue(any("q=from%3Aalice" in r["url"] for r in self.requests()))
        payload = {"recipient": "a@example.com", "subject": "Re: Test", "body": "Reply",
                   "threadId": "thread1", "inReplyTo": "<m@example.com>", "references": "<m@example.com>"}
        self.cli("--account", "me@example.com", "draft", data=json.dumps(payload))
        request = json.loads(self.requests()[-1]["body"])["message"]
        self.assertEqual(request["threadId"], "thread1")
        message = BytesParser(policy=policy.default).parsebytes(unb64(request["raw"]))
        self.assertEqual(message["From"], "me@example.com")
        self.assertEqual(message["In-Reply-To"], "<m@example.com>")
        self.assertEqual(message["References"], "<m@example.com>")
        info = json.loads(self.cli("reply-info", "m1").stdout)
        self.assertEqual(info["recipient"], "reply@example.com")
        self.assertEqual(info["inReplyTo"], "<message@example.com>")
        self.assertEqual(info["references"], "<previous@example.com> <message@example.com>")
        attachments = json.loads(self.cli("attachments", "m1").stdout)["attachments"]
        self.assertEqual(attachments[0]["id"], "att1")
        dest = self.root / "download.bin"
        self.cli("download", "m1", "att1", str(dest))
        self.assertEqual(dest.read_bytes(), bytes([0, 255, 1, 2]))
        self.assertEqual(dest.stat().st_mode & 0o077, 0)
        self.cli("download", "m1", "att1", str(dest), ok=False)
        self.assertEqual(dest.read_bytes(), bytes([0, 255, 1, 2]))

    def test_send_and_draft_with_attachments(self):
        self.connect()
        attachment = self.root / "résumé; test.bin"
        attachment.write_bytes(bytes(range(256)) + b"\x00\xff")
        payload = {"recipient": "a@example.com", "subject": "Files", "body": "Hello",
                   "attachments": [str(attachment)]}
        for action in ("send", "draft"):
            self.cli(action, data=json.dumps(payload))
            request = json.loads(self.requests()[-1]["body"])
            raw = request["raw"] if action == "send" else request["message"]["raw"]
            message = BytesParser(policy=policy.default).parsebytes(unb64(raw))
            self.assertEqual(message.get_content_type(), "multipart/mixed")
            parts = list(message.iter_parts())
            self.assertEqual(parts[0].get_content(), "Hello")
            self.assertEqual(parts[1].get_filename(), attachment.name)
            self.assertEqual(parts[1].get_payload(decode=True), attachment.read_bytes())

    def test_attachment_boundaries_refuse_before_network(self):
        self.connect()
        regular = self.root / "regular"
        regular.write_bytes(b"hello")
        symlink = self.root / "link"
        symlink.symlink_to(regular)
        large = self.root / "large"
        with large.open("wb") as file:
            file.truncate(8388609)
        bad_paths = [str(symlink), str(self.root), str(large), "regular", str(self.root / "bad\nname")]
        count = len(self.requests())
        for path in bad_paths:
            self.cli("send", data=json.dumps({"recipient": "a@example.com", "attachments": [path]}), ok=False)
        self.assertEqual(len(self.requests()), count)
        self.cli("draft", data=json.dumps({"recipient": "a@example.com", "attachments": [str(regular)] * 11}), ok=False)
        self.assertEqual(len(self.requests()), count)

    def test_secret_service_storage_and_failure(self):
        tool = self.bin / "secret-tool"
        tool.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "with open(os.environ['KEYRING_LOG'], 'a') as log: log.write(json.dumps(sys.argv[1:]) + '\u005cn')\n"
            "if os.environ.get('KEYRING_FAIL'): sys.exit(1)\n"
            "path = Path(os.environ['KEYRING_DIR']) / Path(sys.argv[-1]).name\n"
            "if sys.argv[1] == 'store':\n"
            "    path.write_text(sys.stdin.read()); path.chmod(0o600)\n"
            "elif sys.argv[1] == 'lookup':\n"
            "    if not path.exists(): sys.exit(1)\n"
            "    print(path.read_text())\n"
            "else: sys.exit(1)\n"
        )
        tool.chmod(0o755)
        keyring = self.root / "keyring"
        keyring.mkdir(mode=0o700)
        self.env.update(DBUS_SESSION_BUS_ADDRESS="synthetic", KEYRING_DIR=str(keyring),
                        KEYRING_LOG=str(self.root / "keyring-argv"))
        self.connect()
        self.cli("sync")
        for disk in (self.root / "state").glob("*.json"):
            state = json.loads(disk.read_text())
            self.assertTrue(state["keyring"])
            self.assertEqual(state["client_secret"], "")
            self.assertEqual(state["access_token"], "")
            self.assertEqual(state["refresh_token"], "")
        arguments = (self.root / "keyring-argv").read_text()
        self.assertNotIn("synthetic-secret", arguments)
        self.assertNotIn("synthetic-refresh", arguments)
        self.env["KEYRING_FAIL"] = "1"
        count = len(self.requests())
        self.cli("sync", ok=False)
        self.assertEqual(len(self.requests()), count)
        self.env["BLOODMAIL_GMAIL_DIR"] = str(self.root / "failed-state")
        self.cli("setup", str(self.client), ok=False)
        self.assertFalse((self.root / "failed-state" / "account.json").exists())

    def test_rejects_header_injection_and_invalid_ids_before_network(self):
        self.connect()
        count = len(self.requests())
        self.cli("send", data=json.dumps({"recipient": "a@example.com\r\nBcc: evil@example.com"}), ok=False)
        self.cli("send", data=json.dumps({"recipient": "a@example.com", "subject": "test\nInjected"}), ok=False)
        self.cli("trash", "../../other", ok=False)
        self.cli("get", "m1?x=1", ok=False)
        self.assertEqual(len(self.requests()), count)

    def test_rejects_public_store(self):
        store = self.connect()
        store.chmod(0o644)
        count = len(self.requests())
        self.cli("sync", ok=False)
        self.assertEqual(len(self.requests()), count)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--fake-curl":
        fake_curl()
    elif len(sys.argv) > 1 and sys.argv[1] == "--fake-open":
        fake_open(sys.argv[2])
    elif len(sys.argv) > 1 and sys.argv[1] == "--callback":
        urllib.request.urlopen(sys.argv[2], timeout=10).read()
    else:
        unittest.main()
