import base64
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.parse
import urllib.request
from email import policy
from email.parser import BytesParser
from pathlib import Path

HERE = Path(__file__).resolve()
BINARY = Path(os.environ.get("GMAIL_BINARY", HERE.parent.parent / "bloodmail-gmail"))


def b64(data):
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def unb64(data):
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def mime_part(message):
    part = {
        "mimeType": message.get_content_type(),
        "filename": message.get_filename() or "",
        "headers": [{"name": name, "value": str(value)} for name, value in message.items()],
    }
    if message.is_multipart():
        part["parts"] = [mime_part(child) for child in message.iter_parts()]
    else:
        data = message.get_payload(decode=True) or b""
        part["body"] = {"data": b64(data), "size": len(data)}
    return part


def draft_store():
    path = Path(os.environ["MOCK_DRAFTS"])
    return json.loads(path.read_text()) if path.exists() else {}


def save_drafts(drafts):
    Path(os.environ["MOCK_DRAFTS"]).write_text(json.dumps(drafts))


def draft_message(raw, draft_id, revision, thread):
    message = BytesParser(policy=policy.default).parsebytes(unb64(raw))
    return {
        "id": f"message{draft_id}_{revision}", "threadId": thread or "thread1",
        "labelIds": ["DRAFT"], "payload": mime_part(message),
    }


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
    if url == "https://oauth2.googleapis.com/revoke":
        if os.environ.get("MOCK_REVOKE_FAIL"):
            sys.stdout.write("{}\n400")
            return
        sys.stdout.write("\n200")
        return
    if url == "https://oauth2.googleapis.com/token":
        form = urllib.parse.parse_qs(body)
        if form["grant_type"] == ["authorization_code"]:
            challenge = Path(os.environ["MOCK_CHALLENGE"]).read_text()
            actual = b64(hashlib.sha256(form["code_verifier"][0].encode()).digest())
            if actual != challenge or form["code"] != ["synthetic-code"]:
                sys.stdout.write("{}\n400")
                return
        result = {"access_token": "synthetic-access", "refresh_token": "synthetic-refresh", "expires_in": 3600}
        if os.environ.get("MOCK_CONTACTS") and form["grant_type"] == ["authorization_code"]:
            result["scope"] = ("https://www.googleapis.com/auth/gmail.modify "
                               "https://www.googleapis.com/auth/contacts.readonly "
                               "https://www.googleapis.com/auth/contacts.other.readonly")
    elif url.startswith("https://people.googleapis.com/v1/people/me/connections?"):
        if "pageToken=" in url:
            result = {"connections": [{"names": [{"displayName": "Grace"}],
                                       "emailAddresses": [{"value": "grace@example.org"}]}]}
        else:
            result = {"connections": [{"names": [{"displayName": "Ada"}],
                                       "emailAddresses": [{"value": "ada@example.org"}]}],
                      "nextPageToken": "next+page"}
    elif url.startswith("https://people.googleapis.com/v1/otherContacts?"):
        result = {"otherContacts": [{"emailAddresses": [{"value": "ada@example.org"},
                                                        {"value": "other@example.org"}]}]}
    elif url.endswith("/profile"):
        result = {"emailAddress": os.environ.get("MOCK_EMAIL", "me@example.com")}
    elif url.endswith("/settings/sendAs"):
        if os.environ.get("MOCK_ALIASES_FAIL"):
            sys.stdout.write("{}\n403")
            return
        result = {"sendAs": [
            {"sendAsEmail": os.environ.get("MOCK_EMAIL", "me@example.com"), "displayName": "Primary",
             "isPrimary": True, "verificationStatus": "pending"},
            {"sendAsEmail": "support@example.org", "displayName": "Support 世界",
             "isDefault": True, "verificationStatus": "pending" if os.environ.get("MOCK_ALIAS_REVOKED") else "accepted",
             "replyToAddress": "reply@example.org"},
            {"sendAsEmail": "waiting@example.org", "verificationStatus": "pending"},
            {"sendAsEmail": "unknown@example.org"},
            {"sendAsEmail": "invalid", "verificationStatus": "accepted"},
            {"sendAsEmail": "SUPPORT@example.org", "verificationStatus": "pending" if os.environ.get("MOCK_ALIAS_REVOKED") else "accepted"},
        ]}
    elif "/labels/" in url:
        labels_path = Path(os.environ["MOCK_LABELS"])
        labels = json.loads(labels_path.read_text()) if labels_path.exists() else [
            {"id": "Label_1", "name": "Work"}, {"id": "INBOX", "name": "INBOX"}]
        identity = url.rsplit("/", 1)[-1]
        label = next((item for item in labels if item["id"] == identity), None)
        if not label:
            sys.stdout.write("{}\n404")
            return
        if method == "PATCH":
            label["name"] = json.loads(body)["name"]
            labels_path.write_text(json.dumps(labels))
            result = label
        elif method == "DELETE":
            labels.remove(label)
            labels_path.write_text(json.dumps(labels))
            result = {}
        else:
            result = dict(label, messagesUnread=2, messagesTotal=5)
        if method in ("PATCH", "DELETE") and os.environ.get("MOCK_LABEL_LOST_ACK"):
            sys.stdout.write("{}\n503")
            return
    elif url.endswith("/labels"):
        labels_path = Path(os.environ["MOCK_LABELS"])
        labels = json.loads(labels_path.read_text()) if labels_path.exists() else [
            {"id": "Label_1", "name": "Work"}, {"id": "INBOX", "name": "INBOX"}]
        if method == "POST":
            label = json.loads(body)
            if label["labelListVisibility"] != "labelShow" or label["messageListVisibility"] != "show":
                sys.stdout.write("{}\n400")
                return
            result = {"id": f"Label_{len(labels)}", "name": label["name"]}
            labels.append(result)
            labels_path.write_text(json.dumps(labels))
            if os.environ.get("MOCK_LABEL_LOST_ACK"):
                sys.stdout.write("{}\n503")
                return
        else:
            result = {"labels": labels}
    elif url.endswith("/drafts?maxResults=100") or "/drafts?maxResults=100&pageToken=" in url:
        drafts = list(draft_store().values())
        if len(drafts) > 1 and "pageToken=" not in url:
            result = {"drafts": [{"id": drafts[0]["id"], "message": {
                "id": drafts[0]["message"]["id"]}}], "nextPageToken": "next+page"}
        else:
            remaining = drafts[1:] if "pageToken=" in url else drafts
            result = {"drafts": [{"id": item["id"], "message": {
                "id": item["message"]["id"]}} for item in remaining]}
    elif "/drafts/" in url and url.endswith("?format=full"):
        draft_id = url.split("/drafts/", 1)[1].split("?")[0]
        result = draft_store().get(draft_id)
        if result is None:
            sys.stdout.write("{}\n404")
            return
    elif "/drafts/" in url and method == "DELETE":
        drafts = draft_store()
        if drafts.pop(url.rsplit("/", 1)[1], None) is None:
            sys.stdout.write("{}\n404")
            return
        save_drafts(drafts)
        sys.stdout.write("\n204")
        return
    elif url.endswith("/drafts") or ("/drafts/" in url and method == "PUT"):
        drafts = draft_store()
        draft_id = f"draft{len(drafts) + 1}" if method == "POST" else url.rsplit("/", 1)[1]
        if method == "PUT" and draft_id not in drafts:
            sys.stdout.write("{}\n404")
            return
        revision = drafts.get(draft_id, {}).get("revision", 0) + 1
        message = json.loads(body)["message"]
        result = {"id": draft_id, "revision": revision, "message": draft_message(
            message["raw"], draft_id, revision, message.get("threadId"))}
        drafts[draft_id] = result
        save_drafts(drafts)
    elif url.endswith("/drafts/send"):
        request = json.loads(body)
        drafts = draft_store()
        if request["id"] not in drafts or "message" not in request:
            sys.stdout.write("{}\n404")
            return
        del drafts[request["id"]]
        save_drafts(drafts)
        result = {"id": "sent1", "threadId": "thread1"}
    elif os.environ.get("MOCK_PARTIAL") and (url.endswith("/messages/m2?format=full") or
            (os.environ.get("MOCK_PARTIAL_ALL") and url.endswith("/messages/m1?format=full"))):
        sys.stdout.write("{}\n404")
        return
    elif "/messages?" in url:
        if "labelIds=INBOX" in url and "labelIds=UNREAD" in url:
            result = {"messages":[{"id":"m1"}]}
            if os.environ.get("MOCK_WATCH_DUPLICATE"):
                result["messages"].append({"id":"m1"})
        elif os.environ.get("MOCK_LIST_DRAFTS"):
            result = {"messages": [{"id": item["message"]["id"]} for item in draft_store().values()]}
        elif os.environ.get("MOCK_PARTIAL"):
            result = {"messages": [{"id": "m1"}, {"id": "m2"}], "resultSizeEstimate": 2}
        elif os.environ.get("MOCK_SEARCH_PAGE"):
            second = "pageToken=" in url
            result = {"messages": [{"id": "m2" if second else "m1"}], "resultSizeEstimate": 4}
            if not second or os.environ.get("MOCK_PAGE_LOOP"):
                result["nextPageToken"] = "page+2"
            if os.environ.get("MOCK_PAGE_UNSAFE"):
                result["nextPageToken"] = "unsafe\nheader"
            if os.environ.get("MOCK_PAGE_DUPLICATE"):
                result["messages"].append(result["messages"][0])
        elif "pageToken=" in url:
            result = {"messages": [{"id": "m2"}]}
        else:
            result = {"messages": [{"id": "m1"}], "nextPageToken": "page+2"}
    elif "/attachments/" in url and url.endswith("/syntheticDraftFile"):
        data = (Path(os.environ["MOCK_DRAFTS"]).parent / "remote-file").read_bytes()
        result = {"data": b64(data), "size": len(data)}
    elif "/attachments/" in url:
        result = {"data": b64(bytes([0, 255, 1, 2])), "size": 4}
    elif "/threads/" in url:
        assert url.endswith("/threads/thread1?format=minimal")
        if os.environ.get("MOCK_THREAD_HOLD"):
            signal = Path(os.environ["MOCK_THREAD_HOLD"])
            signal.touch()
            for _ in range(500):
                if not signal.exists():
                    break
                time.sleep(.02)
            assert not signal.exists()
        result = {"id":"thread1", "messages":[
            {"id":"d1", "threadId":"thread1", "labelIds":["DRAFT"], "snippet":"Review tonight"},
            {"id":"m1", "threadId":"thread1", "labelIds":["INBOX"]},
            {"id":"d2", "threadId":"other", "labelIds":["DRAFT"]},
            {"id":"d3", "threadId":"thread1", "labelIds":["DRAFT","TRASH"]}]}
    elif "?format=metadata&" in url:
        mid = url.split("/")[-1].split("?")[0]
        result = {"id":mid, "threadId":"thread1", "internalDate":"1760000000000",
                  "labelIds":["INBOX","UNREAD"], "snippet":"Preview",
                  "payload":{"headers":[{"name":"From","value":"Ada <ada@example.test>"},
                                        {"name":"Subject","value":"Synthetic"}]}}
    elif url.endswith("?format=full"):
        mid = url.split("/")[-1].split("?")[0]
        matching = [item["message"] for item in draft_store().values() if item["message"]["id"] == mid]
        result = matching[0] if matching else {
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
        if os.environ.get("MOCK_REPLY_METADATA") and not matching:
            result["payload"]["headers"].extend([
                {"name":"To", "value":"me@example.com,\r\n other@example.com"},
                {"name":"Cc", "value":"team@example.com"},
                {"name":"Reply-To", "value":"backup@example.com"},
                {"name":"In-Reply-To", "value":"<parent@example.com>"},
                {"name":"List-Unsubscribe", "value":"<https://example.com/one>"},
                {"name":"List-Unsubscribe", "value":"<mailto:leave@example.com>"}])
        if mid == "m2" and not matching:
            result["payload"]["headers"].extend([
                {"name": "List-Unsubscribe", "value": "<mailto:list@example.com>,\r\n <https://example.com/unsubscribe>"},
                {"name": "List-Unsubscribe-Post", "value": "List-Unsubscribe=One-Click"}])
        if os.environ.get("MOCK_INLINE") and not matching:
            result["payload"]["parts"].extend([
                {"partId":"2", "mimeType":"image/png", "headers":[{"name":"Content-ID","value":"<Logo@example>"}],
                 "body":{"attachmentId":"inline1", "size":4}},
                {"partId":"3", "mimeType":"image/png", "headers":[{"name":"Content-ID","value":"<small@example>"}],
                 "body":{"data":b64(b"PNG!"), "size":4}},
                {"partId":"4", "mimeType":"image/png", "filename":"file.png", "headers":[
                    {"name":"Content-ID","value":"<file@example>"},
                    {"name":"Content-Disposition","value":"attachment"}], "body":{"attachmentId":"file1", "size":4}},
            ])
    elif url.endswith("/messages/send"):
        result = {"id": "sent1", "threadId": "thread1"}
    elif url.endswith("/messages/batchModify"):
        sys.stdout.write("\n204")
        return
    elif url.endswith(("/modify", "/trash", "/untrash")):
        result = {"id": "m1"}
    else:
        sys.stdout.write("{}\n404")
        return
    if os.environ.get("MOCK_BAD_RECEIPT") and method in ("POST", "PUT") and (
            url.endswith(("/drafts", "/messages/send")) or "/drafts/" in url):
        result = {"id": "wrong/id"}
    sys.stdout.write(json.dumps(result) + "\n200")


def fake_secret():
    args = sys.argv[2:]
    path = args[args.index("gmail-store") + 1]
    directory = Path(os.environ["MOCK_KEYRING"])
    directory.mkdir(exist_ok=True)
    item = directory / hashlib.sha256(path.encode()).hexdigest()
    if args[0] == "store":
        if os.environ.get("MOCK_KEYRING_FAIL_STORE"):
            return 1
        item.write_text(sys.stdin.read())
        item.chmod(0o600)
    elif args[0] == "lookup":
        if os.environ.get("MOCK_KEYRING_FAIL_LOOKUP") or not item.exists():
            return 1
        sys.stdout.write(item.read_text())
    elif args[0] == "clear":
        fail_path = os.environ.get("MOCK_KEYRING_FAIL_PATH", "")
        if os.environ.get("MOCK_KEYRING_CLEAR_FAIL") or (fail_path and path.endswith(fail_path)) or not item.exists():
            return 1
        item.unlink()
    else:
        return 2
    return 0


def fake_open(url):
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    assert query["code_challenge_method"] == ["S256"]
    expected = ["https://www.googleapis.com/auth/gmail.modify"]
    if os.environ.get("MOCK_CONTACTS") and "login_hint" in query:
        expected.extend(["https://www.googleapis.com/auth/contacts.readonly",
                         "https://www.googleapis.com/auth/contacts.other.readonly"])
    assert query["scope"][0].split(" ") == expected
    Path(os.environ["MOCK_CHALLENGE"]).write_text(query["code_challenge"][0])
    answer = {"state": query["state"][0], "error": "access_denied"} if os.environ.get("MOCK_CANCEL") else {
        "state": query["state"][0], "code": "synthetic-code"}
    callback = query["redirect_uri"][0] + "?" + urllib.parse.urlencode(answer)
    subprocess.Popen([sys.executable, str(HERE), "--callback", callback], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


class ProviderTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for program, arg in [("curl", "--fake-curl"), ("xdg-open", "--fake-open"),
                             ("secret-tool", "--fake-secret")]:
            script = self.bin / program
            script.write_text("#!/bin/sh\nexec " + shlex.quote(sys.executable) + " " +
                              shlex.quote(str(HERE)) + " " + arg + ' "$@"\n')
            script.chmod(0o755)
        self.env = dict(os.environ, PATH=str(self.bin) + os.pathsep + os.environ["PATH"],
                        BLOODMAIL_GMAIL_DIR=str(self.root / "state"), MOCK_LOG=str(self.root / "requests"),
                        MOCK_CHALLENGE=str(self.root / "challenge"), MOCK_DRAFTS=str(self.root / "drafts"),
                        MOCK_LABELS=str(self.root / "labels"))
        self.env.update(DBUS_SESSION_BUS_ADDRESS="synthetic", MOCK_KEYRING=str(self.root / "keyring"))
        self.client = self.root / "client.json"
        self.client.write_text(json.dumps({"installed": {"client_id": "123456-synthetic.apps.googleusercontent.com", "client_secret": "synthetic-secret"}}))
        self.client.chmod(0o600)

    def cli(self, *args, data=None, ok=True):
        result = subprocess.run([str(BINARY), *args], input=data, text=True, capture_output=True, env=self.env, timeout=20)
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0)
        return result

    def store_state(self, path):
        disk = json.loads(path.read_text())
        if not disk["keyring"]:
            return disk
        item = Path(self.env["MOCK_KEYRING"]) / hashlib.sha256(str(path).encode()).hexdigest()
        return json.loads(item.read_text())

    def update_store(self, path, state):
        disk = json.loads(path.read_text())
        if disk["keyring"]:
            item = Path(self.env["MOCK_KEYRING"]) / hashlib.sha256(str(path).encode()).hexdigest()
            item.write_text(json.dumps(state))
        else:
            path.write_text(json.dumps(state))

    def connect(self):
        self.cli("setup", str(self.client))
        self.cli("login")
        store = self.root / "state" / "account.json"
        self.assertEqual(store.stat().st_mode & 0o077, 0)
        return store

    def test_replace_client_preserves_linked_accounts_and_canceled_configuration(self):
        self.connect()
        self.env["MOCK_EMAIL"] = "second@example.com"
        self.cli("login")
        state = self.root / "state"
        original = {p.name: p.read_bytes() for p in state.glob("*.json")}
        replacement = self.root / "replacement.json"
        replacement.write_text(json.dumps({"installed": {"client_id": "654321-replacement.apps.googleusercontent.com",
                                                         "client_secret": "replacement-secret"}}))
        replacement.chmod(0o600)
        self.cli("setup", str(replacement), ok=False)
        self.env["MOCK_CANCEL"] = "1"
        canceled = self.cli("replace-client", str(replacement), ok=False)
        self.assertNotIn("replacement-secret", canceled.stdout + canceled.stderr)
        self.assertEqual({p.name: p.read_bytes() for p in state.glob("*.json")}, original)
        del self.env["MOCK_CANCEL"]
        count = len(self.requests())
        for malformed in ['{', '{"web":{"client_id":"654321-replacement.apps.googleusercontent.com","client_secret":"secret"}}',
                          '{"installed":{"client_id":"not-a-google-client","client_secret":"secret"}}',
                          '{"installed":{"client_id":"654321-replacement.apps.googleusercontent.com","client_secret":"bad\\nsecret"}}']:
            replacement.write_text(malformed)
            self.cli("replace-client", str(replacement), ok=False)
            self.assertEqual({p.name: p.read_bytes() for p in state.glob("*.json")}, original)
        self.assertEqual(len(self.requests()), count)
        replacement.write_text(json.dumps({"installed": {"client_id": "654321-replacement.apps.googleusercontent.com",
                                                         "client_secret": "replacement-secret"}}))
        self.env["MOCK_EMAIL"] = "third@example.com"
        self.cli("replace-client", str(replacement))
        self.assertEqual((state / "account-me@example.com.json").read_bytes(), original["account-me@example.com.json"])
        self.assertEqual((state / "account-second@example.com.json").read_bytes(), original["account-second@example.com.json"])
        self.assertEqual(set(json.loads(self.cli("accounts").stdout)["accounts"]),
                         {"me@example.com", "second@example.com", "third@example.com"})
        self.env["MOCK_EMAIL"] = "me@example.com"
        self.cli("replace-client", str(replacement))
        first = json.loads((state / "account-me@example.com.json").read_text())
        second = self.store_state(state / "account-second@example.com.json")
        self.assertEqual(first["client_id"], "654321-replacement.apps.googleusercontent.com")
        self.assertEqual(second["client_id"], "123456-synthetic.apps.googleusercontent.com")
        second["expires_at"] = 0
        self.update_store(state / "account-second@example.com.json", second)
        self.cli("--account", "second@example.com", "get", "m1")
        self.assertIn("client_id=123456-synthetic.apps.googleusercontent.com", self.requests()[-2]["body"])

    def test_desktop_client_without_secret_can_be_verified_and_refreshed(self):
        self.client.write_text(json.dumps({"installed": {"client_id": "123456-public.apps.googleusercontent.com"}}))
        self.cli("replace-client", str(self.client))
        state = self.root / "state" / "account-me@example.com.json"
        saved = self.store_state(state)
        self.assertEqual(saved["client_secret"], "")
        saved["expires_at"] = 0
        self.update_store(state, saved)
        self.cli("--account", "me@example.com", "get", "m1")
        form = urllib.parse.parse_qs(self.requests()[-2]["body"], keep_blank_values=True)
        self.assertEqual(form["client_id"], ["123456-public.apps.googleusercontent.com"])
        self.assertNotIn("client_secret", form)

    def test_canceled_replacement_preserves_keyring(self):
        tool = self.bin / "secret-tool"
        tool.write_text("#!/bin/sh\nexec " + shlex.quote(sys.executable) + " " +
                        shlex.quote(str(HERE)) + ' --fake-secret "$@"\n')
        tool.chmod(0o755)
        keyring = self.root / "keyring"
        self.env.update(DBUS_SESSION_BUS_ADDRESS="synthetic", MOCK_KEYRING=str(keyring))
        self.connect()
        state = self.root / "state"
        before = {p.name: p.read_bytes() for p in state.glob("*.json")}
        secrets = {p.name: p.read_bytes() for p in keyring.iterdir()}
        replacement = self.root / "replacement.json"
        replacement.write_text(json.dumps({"installed": {"client_id": "654321-replacement.apps.googleusercontent.com",
                                                         "client_secret": "replacement-secret"}}))
        replacement.chmod(0o600)
        self.env["MOCK_CANCEL"] = "1"
        self.cli("replace-client", str(replacement), ok=False)
        self.assertEqual({p.name: p.read_bytes() for p in state.glob("*.json")}, before)
        self.assertEqual({p.name: p.read_bytes() for p in keyring.iterdir()}, secrets)

    def test_keyring_required_and_legacy_migration_is_safe(self):
        self.connect()
        state = self.root / "state" / "account.json"
        original = state.read_bytes()
        self.env["MOCK_KEYRING_FAIL_LOOKUP"] = "1"
        result = self.cli("login", ok=False)
        self.assertIn("BLOODMAIL_GOOGLE_KEYRING_UNAVAILABLE", result.stderr.splitlines())
        self.assertEqual(state.read_bytes(), original)
        self.env.pop("MOCK_KEYRING_FAIL_LOOKUP")
        legacy = self.store_state(state)
        legacy["keyring"] = False
        state.write_text(json.dumps(legacy))
        original = state.read_bytes()
        self.env.pop("DBUS_SESSION_BUS_ADDRESS")
        result = self.cli("setup", str(self.client), ok=False)
        self.assertIn("Secret Service", result.stderr)
        self.assertIn("BLOODMAIL_GOOGLE_KEYRING_UNAVAILABLE", result.stderr.splitlines())
        self.assertEqual(state.read_bytes(), original)
        self.env.update(DBUS_SESSION_BUS_ADDRESS="synthetic", MOCK_KEYRING_FAIL_STORE="1")
        result = self.cli("setup", str(self.client), ok=False)
        self.assertIn("BLOODMAIL_GOOGLE_KEYRING_UNAVAILABLE", result.stderr.splitlines())
        self.assertEqual(state.read_bytes(), original)
        self.env.pop("MOCK_KEYRING_FAIL_STORE")
        self.cli("setup", str(self.client))
        disk = json.loads(state.read_text())
        self.assertTrue(disk["keyring"])
        self.assertFalse(disk["client_secret"] or disk["access_token"] or disk["refresh_token"])
        self.assertEqual(self.store_state(state)["refresh_token"], legacy["refresh_token"])

    def test_expired_legacy_token_never_refreshes_without_keyring(self):
        self.connect()
        path = self.root / "state" / "account-me@example.com.json"
        legacy = self.store_state(path)
        legacy.update(keyring=False, expires_at=0)
        path.write_text(json.dumps(legacy))
        original = path.read_bytes()
        self.env.pop("DBUS_SESSION_BUS_ADDRESS")
        count = len(self.requests())
        self.cli("--account", "me@example.com", "get", "m1", ok=False)
        self.assertEqual(len(self.requests()), count)
        self.assertEqual(path.read_bytes(), original)

    def test_watch_inbox_uses_metadata_and_rejects_duplicates(self):
        self.connect()
        start = len(self.requests())
        result = json.loads(self.cli("watch-inbox").stdout)
        self.assertEqual([row["id"] for row in result["messages"]], ["m1"])
        self.assertTrue(result["messages"][0]["unread"])
        calls = self.requests()[start:]
        self.assertTrue(any("format=metadata" in call["url"] for call in calls))
        self.assertFalse(any("format=full" in call["url"] for call in calls))
        self.assertTrue(any("maxResults=50" in call["url"] for call in calls))
        self.env["BLOODMAIL_WATCH_LIMIT"] = "100"
        start = len(self.requests())
        self.cli("watch-inbox")
        self.assertTrue(any("maxResults=100" in call["url"] for call in self.requests()[start:]))
        self.env["BLOODMAIL_WATCH_LIMIT"] = "101"
        start = len(self.requests())
        self.cli("watch-inbox")
        self.assertTrue(any("maxResults=50" in call["url"] for call in self.requests()[start:]))
        self.env["MOCK_WATCH_DUPLICATE"] = "1"
        self.cli("watch-inbox", ok=False)

    def requests(self):
        path = self.root / "requests"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_login_sync_refresh_and_get(self):
        store = self.connect()
        messages = json.loads(self.cli("sync").stdout)["messages"]
        self.assertEqual(len(messages), 2)
        self.assertEqual(messages[0], {
            "labelIds": ["INBOX", "UNREAD", "STARRED"], "id": "m1", "sender": "Example <a@example.com>", "subject": "Synthetic subject",
            "body": "Hello, 世界\nSecond line", "date": "1760000000000", "unread": True,
            "starred": True, "folder": "Inbox", "thread": "thread1",
            "recipient": "", "cc": "", "replyTo": "reply@example.com",
            "messageId": "<message@example.com>", "references": "<previous@example.com>",
            "bcc": "", "html": "", "draftId": "", "draftUnsafe": False, "draftNeedsFiles": False, "inReplyTo": "", "hasAttachments": True
        })
        self.assertFalse(messages[1]["unread"])
        self.assertTrue(messages[1]["hasAttachments"])
        self.assertEqual(json.loads(self.cli("get", "m1").stdout), messages[0])
        store = self.root / "state" / "account-me@example.com.json"
        state = self.store_state(store)
        state["expires_at"] = 0
        self.update_store(store, state)
        self.cli("get", "m2")
        self.assertIn("grant_type=refresh_token", self.requests()[-2]["body"])
        self.assertGreater(self.store_state(store)["expires_at"], 0)

    def test_list_unsubscribe_headers_are_unfolded_and_optional(self):
        self.connect()
        first = json.loads(self.cli("get", "m1").stdout)
        self.assertNotIn("listUnsubscribe", first)
        self.assertNotIn("listUnsubscribePost", first)
        second = json.loads(self.cli("get", "m2").stdout)
        self.assertEqual(second["listUnsubscribe"], "<mailto:list@example.com>, <https://example.com/unsubscribe>")
        self.assertEqual(second["listUnsubscribePost"], "List-Unsubscribe=One-Click")
        synced = json.loads(self.cli("sync").stdout)["messages"]
        self.assertEqual(synced[1]["listUnsubscribe"], second["listUnsubscribe"])

    def test_reply_and_repeated_list_headers_are_preserved(self):
        self.connect()
        self.env["MOCK_REPLY_METADATA"] = "1"
        message = json.loads(self.cli("get", "m1").stdout)
        self.assertEqual([message[k] for k in ("recipient", "cc", "replyTo", "messageId", "inReplyTo", "references")],
                         ["me@example.com, other@example.com", "team@example.com", "reply@example.com, backup@example.com",
                          "<message@example.com>", "<parent@example.com>", "<previous@example.com>"])
        self.assertEqual(message["listUnsubscribe"], "<https://example.com/one>, <mailto:leave@example.com>")

    def test_google_contacts_require_consent_and_stay_bound_to_account(self):
        self.connect()
        app = self.root / "app"
        (app / "contacts").mkdir(parents=True)
        (app / "gmail").mkdir()
        for name in ("carddav", "google"):
            shutil.copy2(HERE.parents[2] / "contacts" / name, app / "contacts" / name)
        shutil.copy2(BINARY, app / "gmail" / BINARY.name)
        data = self.root / "contacts-state"
        data.mkdir(mode=0o700)
        self.env.update(BLOODMAIL_ROOT=str(app), BLOODMAIL_DIR=str(data), MOCK_CONTACTS="1",
                        PYTHONDONTWRITEBYTECODE="1")
        adapter = app / "contacts" / "google"

        def contact_command(*args, ok=True):
            result = subprocess.run([str(adapter), *args], env=self.env, capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode == 0, ok, result.stderr)
            return json.loads(result.stdout) if result.stdout else None

        before = len(self.requests())
        self.cli("--account", "me@example.com", "contacts-list", "a" * 32, ok=False)
        self.assertEqual(len(self.requests()), before)
        nonce = contact_command("grant", "me@example.com")["nonce"]
        contact_command("validate", "other@example.com", nonce, ok=False)
        contact_command("job", "123", "find", "me@example.com", nonce)
        result = contact_command("read", "me@example.com")
        self.assertTrue(result["enabled"])
        self.assertEqual([c["email"] for c in result["contacts"]],
                         ["ada@example.org", "grace@example.org", "other@example.org"])
        self.assertFalse(contact_command("read", "other@example.com")["enabled"])
        self.assertEqual(sum(r["url"].startswith("https://people.googleapis.com/") for r in self.requests()), 3)
        contact_command("forget", "me@example.com")
        contact_command("validate", "me@example.com", nonce, ok=False)
        self.cli("--account", "me@example.com", "contacts-list", nonce, ok=False)
        self.assertFalse(contact_command("read", "me@example.com")["enabled"])
        self.assertEqual(sum(r["url"].startswith("https://people.googleapis.com/") for r in self.requests()), 3)

    def test_actions_and_send(self):
        self.connect()
        expected = {
            "archive": {"removeLabelIds": ["INBOX"], "addLabelIds": []},
            "spam": {"removeLabelIds": ["INBOX"], "addLabelIds": ["SPAM"]},
            "unspam": {"removeLabelIds": ["SPAM"], "addLabelIds": ["INBOX"]},
            "unarchive": {"removeLabelIds": [], "addLabelIds": ["INBOX"]},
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
        self.assertEqual(json.loads(self.cli("move", "m1", "Label_2").stdout), {"ok": True, "id": "m1"})
        self.assertEqual(json.loads(self.requests()[-1]["body"]),
                         {"addLabelIds": ["Label_2"], "removeLabelIds": ["INBOX"]})
        self.cli("move", "m1", "Label_2", "Label_1")
        self.assertEqual(json.loads(self.requests()[-1]["body"]),
                         {"addLabelIds": ["Label_2"], "removeLabelIds": ["INBOX", "Label_1"]})
        before = len(self.requests())
        for args in [("m1", "INBOX"), ("m1", "Label_2", "Label_2"), ("m1", "Label_2", "../x")]:
            self.cli("move", *args, ok=False)
        self.assertFalse(any(r["url"].endswith("/modify") for r in self.requests()[before:]))
        self.cli("sync", "Label_1")
        self.assertTrue(any("labelIds=Label_1" in r["url"] for r in self.requests()))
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

    def test_label_creation_checks_hierarchy_and_reconciles_lost_receipts(self):
        self.connect()
        before = len(self.requests())
        for invalid in ("", "Work//Child", " Work", "Work/ Child", "Work/Child\r\nX", "x" * 226):
            self.cli("create-label", invalid, ok=False)
        self.assertEqual(len(self.requests()), before)
        child = json.loads(self.cli("--account", "me@example.com", "create-label", "Work/客户").stdout)
        self.assertEqual(child["name"], "Work/客户")
        nested = json.loads(self.cli("create-label", "Work/客户/项目").stdout)
        self.assertEqual(nested["name"], "Work/客户/项目")
        before = len(self.requests())
        for invalid in ("Work/客户", "work/客户", "Missing/Child", "INBOX/Child", "INBOX"):
            self.cli("create-label", invalid, ok=False)
        self.assertFalse(any(r["method"] == "POST" for r in self.requests()[before:]))
        self.env["MOCK_LABEL_LOST_ACK"] = "1"
        result = self.cli("create-label", "Work/Unconfirmed", ok=False)
        self.assertIn("Refresh labels", result.stderr)
        self.env.pop("MOCK_LABEL_LOST_ACK")
        before = len(self.requests())
        self.cli("create-label", "Work/Unconfirmed", ok=False)
        self.assertFalse(any(r["method"] == "POST" for r in self.requests()[before:]))
        names = [row["name"] for row in json.loads(self.cli("labels").stdout)["labels"]]
        self.assertEqual(names.count("Work/Unconfirmed"), 1)

    def test_label_management_checks_tree_and_refreshes_after_lost_ack(self):
        self.connect()
        labels = Path(self.env["MOCK_LABELS"])
        labels.write_text(json.dumps([
            {"id": "Label_1", "name": "Work"}, {"id": "Label_2", "name": "Work/Team"},
            {"id": "Label_3", "name": "Work/Team/Notes"}, {"id": "Label_4", "name": "Personal"},
            {"id": "INBOX", "name": "INBOX"}]))
        counts = json.loads(self.cli("label-counts", "INBOX").stdout)
        self.assertEqual(counts, {"id": "INBOX", "unread": 2, "total": 5})
        before = len(self.requests())
        for args in (("rename-label", "INBOX", "INBOX", "Other"),
                     ("rename-label", "Label_1", "Work", "Work/Team/New"),
                     ("rename-label", "Label_2", "Old", "Personal/Team"),
                     ("delete-label", "INBOX", "INBOX")):
            self.cli(*args, ok=False)
        self.assertFalse(any(r["method"] in ("PATCH", "DELETE") for r in self.requests()[before:]))
        self.cli("rename-label", "Label_2", "Work/Team", "Personal/Team")
        names = {item["id"]: item["name"] for item in json.loads(labels.read_text())}
        self.assertEqual(names["Label_2"], "Personal/Team")
        self.assertEqual(names["Label_3"], "Personal/Team/Notes")
        self.cli("delete-label", "Label_2", "Personal/Team")
        remaining = {item["id"] for item in json.loads(labels.read_text())}
        self.assertEqual(remaining, {"Label_1", "Label_4", "INBOX"})
        self.env["MOCK_LABEL_LOST_ACK"] = "1"
        self.cli("rename-label", "Label_1", "Work", "Projects", ok=False)
        self.env.pop("MOCK_LABEL_LOST_ACK")
        before = len(self.requests())
        self.cli("rename-label", "Label_1", "Work", "Projects", ok=False)
        self.assertFalse(any(r["method"] == "PATCH" for r in self.requests()[before:]))

    def test_calendar_reply_rechecks_all_verified_invited_addresses(self):
        self.connect()
        compose = {"recipient": "host@example.org", "subject": "Accepted: Review", "body": "Accepted",
                   "fromAddress": "support@example.org",
                   "calendar": {"method": "REPLY", "text": "BEGIN:VCALENDAR\r\nMETHOD:REPLY\r\nEND:VCALENDAR\r\n"},
                   "rsvpAttendees": ["support@example.org", "guest@example.org"],
                   "rsvpOrganizer": "host@example.org"}
        self.cli("--account", "me@example.com", "send", data=json.dumps(compose))
        sent = self.requests()[-1]
        self.assertTrue(sent["url"].endswith("/messages/send"))
        for changes in ({"rsvpAttendees": ["support@example.org", "me@example.com"]},
                        {"rsvpAttendees": ["support@example.org", "SUPPORT@example.org"]},
                        {"rsvpOrganizer": "me@example.com"}, {"rsvpOrganizer": "support@example.org"},
                        {"fromAddress": "me@example.com"}, {"rsvpAttendees": []}):
            before = len(self.requests())
            self.cli("--account", "me@example.com", "send", data=json.dumps(dict(compose, **changes)), ok=False)
            self.assertFalse(any(r["url"].endswith("/messages/send") for r in self.requests()[before:]))
        self.env["MOCK_ALIAS_REVOKED"] = "1"
        before = len(self.requests())
        self.cli("--account", "me@example.com", "send", data=json.dumps(compose), ok=False)
        self.assertFalse(any(r["url"].endswith("/messages/send") for r in self.requests()[before:]))
        self.env["MOCK_ALIASES_FAIL"] = "1"
        before = len(self.requests())
        before = len(self.requests())
        self.cli("--account", "me@example.com", "send", data=json.dumps(dict(compose,
                 fromAddress="me@example.com", rsvpAttendees=["me@example.com"])), ok=False)
        self.assertFalse(any(r["url"].endswith("/messages/send") for r in self.requests()[before:]))

    def test_send_as_is_verified_and_reply_to_is_preserved(self):
        self.connect()
        aliases = json.loads(self.cli("--account", "me@example.com", "send-as").stdout)
        self.assertEqual([a["email"] for a in aliases], ["me@example.com", "support@example.org"])
        self.assertTrue(aliases[0]["isPrimary"])
        self.assertEqual(aliases[1]["replyToAddress"], "reply@example.org")
        self.assertTrue(aliases[1]["isDefault"])
        compose = {"recipient": "a@example.com", "body": "Hello",
                   "fromAddress": "SUPPORT@example.org", "replyTo": "reply@example.org, other@example.org"}
        for action in ("send", "draft"):
            self.cli("--account", "me@example.com", action, data=json.dumps(compose))
            request = self.requests()[-1]
            value = json.loads(request["body"])
            raw = value["raw"] if action == "send" else value["message"]["raw"]
            message = BytesParser(policy=policy.default).parsebytes(unb64(raw))
            self.assertEqual(message["From"].addresses[0].addr_spec, "support@example.org")
            self.assertEqual(message["From"].addresses[0].display_name, "Support 世界")
            self.assertEqual([a.addr_spec for a in message["Reply-To"].addresses],
                             ["reply@example.org", "other@example.org"])
            if action == "draft":
                reopened = json.loads(self.cli("draft-get", json.loads(request["body"]).get("id", "draft1")).stdout)
                self.assertEqual(reopened["fromAddress"], "support@example.org")
                self.assertEqual(reopened["replyTo"], compose["replyTo"])
        for address in ("waiting@example.org", "unknown@example.org", "evil@example.org", "x\r\nBcc: y"):
            before = len(self.requests())
            self.cli("send", data=json.dumps(dict(compose, fromAddress=address)), ok=False)
            self.assertFalse(any(r["url"].endswith("/messages/send") for r in self.requests()[before:]))
        before = len(self.requests())
        self.cli("send", data=json.dumps(dict(compose, replyTo="x@example.org\r\nBcc: y@example.org")), ok=False)
        self.assertEqual(len(self.requests()), before)
        self.env["MOCK_ALIASES_FAIL"] = "1"
        self.cli("send-as", ok=False)
        self.cli("send", data=json.dumps(dict(compose, fromAddress="support@example.org")), ok=False)
        self.cli("send", data=json.dumps(dict(compose, fromAddress="me@example.com")))

    def test_disconnect_requires_confirmation_and_preserves_other_accounts(self):
        self.connect()
        self.env["MOCK_EMAIL"] = "other@example.com"
        self.cli("login")
        first = self.root / "state" / "account-me@example.com.json"
        second = self.root / "state" / "account-other@example.com.json"
        data = self.store_state(first)
        data["refresh_token"] = "first-synthetic-refresh"
        self.update_store(first, data)
        before = len(self.requests())
        self.cli("--account", "me@example.com", "disconnect", ok=False)
        self.cli("--account", "me@example.com", "disconnect", "yes", ok=False)
        self.cli("disconnect", "CONFIRM", ok=False)
        self.assertEqual(len(self.requests()), before)
        result = json.loads(self.cli("--account", "me@example.com", "disconnect", "CONFIRM").stdout)
        self.assertEqual(result, {"disconnected": True, "revoked": True, "keyringCleared": True})
        self.assertEqual(self.requests()[-1]["url"], "https://oauth2.googleapis.com/revoke")
        self.assertEqual(urllib.parse.parse_qs(self.requests()[-1]["body"]), {"token": ["first-synthetic-refresh"]})
        self.assertFalse(first.exists())
        self.assertTrue(second.exists())
        self.assertEqual(json.loads(self.cli("accounts").stdout)["accounts"], ["other@example.com"])
        self.cli("--account", "me@example.com", "sync", ok=False)
        self.cli("--account", "other@example.com", "sync")
        self.env["MOCK_REVOKE_FAIL"] = "1"
        result = json.loads(self.cli("--account", "other@example.com", "disconnect", "CONFIRM").stdout)
        self.assertEqual(result, {"disconnected": True, "revoked": False, "keyringCleared": True})
        self.assertEqual(json.loads(self.cli("accounts").stdout)["accounts"], [])
        self.cli("--account", "other@example.com", "sync", ok=False)
        self.env.pop("MOCK_REVOKE_FAIL")
        self.cli("login")

    def test_disconnect_keyring_failure_leaves_only_a_disabled_retry(self):
        script = self.bin / "secret-tool"
        script.write_text("#!/bin/sh\nexec " + shlex.quote(sys.executable) + " " +
                          shlex.quote(str(HERE)) + ' --fake-secret "$@"\n')
        script.chmod(0o755)
        self.env.update(DBUS_SESSION_BUS_ADDRESS="synthetic", MOCK_KEYRING=str(self.root / "keyring"))
        self.connect()
        account = self.root / "state" / "account-me@example.com.json"
        self.assertTrue(json.loads(account.read_text())["keyring"])
        self.env["MOCK_KEYRING_CLEAR_FAIL"] = "1"
        result = json.loads(self.cli("--account", "me@example.com", "disconnect", "CONFIRM").stdout)
        self.assertEqual(result, {"disconnected": True, "revoked": True, "keyringCleared": False})
        disabled = json.loads(account.read_text())
        self.assertTrue(disabled["disabled"])
        self.assertFalse(disabled["access_token"] or disabled["refresh_token"] or disabled["client_secret"])
        listing = json.loads(self.cli("accounts").stdout)
        self.assertEqual(listing["accounts"], [])
        self.assertEqual(listing["cleanup"], ["me@example.com"])
        self.cli("--account", "me@example.com", "sync", ok=False)
        self.env.pop("MOCK_KEYRING_CLEAR_FAIL")
        result = json.loads(self.cli("--account", "me@example.com", "disconnect", "CONFIRM").stdout)
        self.assertTrue(result["keyringCleared"])
        self.assertFalse(result["revoked"])
        self.assertFalse(account.exists())
        self.assertEqual(list((self.root / "keyring").iterdir()), [])

    def test_disconnect_retries_only_uncleared_keyring_entries(self):
        script = self.bin / "secret-tool"
        script.write_text("#!/bin/sh\nexec " + shlex.quote(sys.executable) + " " +
                          shlex.quote(str(HERE)) + ' --fake-secret "$@"\n')
        script.chmod(0o755)
        self.env.update(DBUS_SESSION_BUS_ADDRESS="synthetic", MOCK_KEYRING=str(self.root / "keyring"))
        self.connect()
        self.env["MOCK_KEYRING_FAIL_PATH"] = "/account.json"
        result = json.loads(self.cli("--account", "me@example.com", "disconnect", "CONFIRM").stdout)
        self.assertFalse(result["keyringCleared"])
        account = self.root / "state" / "account-me@example.com.json"
        self.assertFalse(json.loads(account.read_text())["keyring"])
        self.env.pop("MOCK_KEYRING_FAIL_PATH")
        result = json.loads(self.cli("--account", "me@example.com", "disconnect", "CONFIRM").stdout)
        self.assertTrue(result["keyringCleared"])
        self.assertFalse(account.exists())
        self.assertEqual(list((self.root / "keyring").iterdir()), [])

    def test_search_page_fetches_only_requested_page_and_rejects_bad_tokens(self):
        self.connect()
        self.env["MOCK_SEARCH_PAGE"] = "1"
        query = "from:alice subject:世界 & invoice"
        request = {"query": query, "pageToken": "", "pageSize": 2}
        start = len(self.requests())
        first = json.loads(self.cli("--account", "me@example.com", "search-page", data=json.dumps(request)).stdout)
        self.assertEqual([m["id"] for m in first["messages"]], ["m1"])
        self.assertEqual((first["nextPageToken"], first["estimate"]), ("page+2", 4))
        calls = self.requests()[start:]
        listings = [urllib.parse.parse_qs(urllib.parse.urlsplit(r["url"]).query)
                    for r in calls if "/messages?" in r["url"]]
        self.assertEqual(listings, [{"maxResults": ["2"], "q": [query]}])
        second = json.loads(self.cli("--account", "me@example.com", "search-page",
                                     data=json.dumps(dict(request, pageToken=first["nextPageToken"]))).stdout)
        self.assertEqual([m["id"] for m in second["messages"]], ["m2"])
        self.assertEqual(second["nextPageToken"], "")
        self.assertTrue(any("pageToken=page%2B2" in r["url"] for r in self.requests()))
        for flag in ("MOCK_PAGE_LOOP", "MOCK_PAGE_UNSAFE", "MOCK_PAGE_DUPLICATE"):
            self.env[flag] = "1"
            self.cli("search-page", data=json.dumps(dict(request, pageToken="page+2")), ok=False)
            del self.env[flag]
        before = len(self.requests())
        for invalid in (dict(request, pageSize=0), dict(request, pageSize=101),
                        dict(request, query="\ninvalid"), dict(request, pageToken="bad token")):
            self.cli("search-page", data=json.dumps(invalid), ok=False)
        self.assertEqual(len(self.requests()), before)

    def test_partial_message_reads_keep_successes_and_report_unavailable(self):
        self.connect()
        self.env["MOCK_PARTIAL"] = "1"
        request = {"query": "subject:synthetic", "pageToken": "", "pageSize": 2}
        page = json.loads(self.cli("search-page", data=json.dumps(request)).stdout)
        self.assertEqual([message["id"] for message in page["messages"]], ["m1"])
        self.assertEqual(page["warning"], "partial")
        self.assertEqual(page["estimate"], 2)
        sync = json.loads(self.cli("sync").stdout)
        self.assertEqual([message["id"] for message in sync["messages"]], ["m1"])
        self.assertEqual(sync["warning"], "partial")
        self.env["MOCK_PARTIAL_ALL"] = "1"
        empty = json.loads(self.cli("search-page", data=json.dumps(request)).stdout)
        self.assertEqual(empty["messages"], [])
        self.assertEqual(empty["warning"], "partial")

    def test_thread_cards_fetch_only_minimal_metadata(self):
        self.connect()
        before = len(self.requests())
        cards = json.loads(self.cli("thread-drafts","thread1").stdout)
        self.assertEqual(cards, {"drafts":[{"id":"d1","snippet":"Review tonight"}]})
        self.cli("thread-drafts","../messages",ok=False)
        self.assertEqual(len(self.requests()),before+1)

    def test_thread_lookup_does_not_block_mark_read(self):
        self.connect()
        signal = self.root / "thread-held"
        self.env["MOCK_THREAD_HOLD"] = str(signal)
        with subprocess.Popen([str(BINARY), "thread-drafts", "thread1"],
                              text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.env) as job:
            try:
                for _ in range(300):
                    if signal.exists() or job.poll() is not None:
                        break
                    time.sleep(.02)
                self.assertTrue(signal.exists())
                self.cli("read", "m1")
            finally:
                signal.unlink(missing_ok=True)
                job.communicate(timeout=15)
            self.assertEqual(job.returncode, 0)

    def test_open_conversation_loads_only_missing_nondraft_members(self):
        self.connect()
        before = len(self.requests())
        request = {"thread": "thread1", "known": ["older"]}
        first = json.loads(self.cli("thread-open", data=json.dumps(request)).stdout)
        self.assertEqual(first["drafts"], [{"id":"d1", "snippet":"Review tonight"}])
        self.assertEqual([m["id"] for m in first["messages"]], ["m1"])
        self.assertTrue(first["messages"][0]["unread"])
        self.assertEqual(len(self.requests()), before+2)
        request["known"].append("m1")
        again = json.loads(self.cli("thread-open", data=json.dumps(request)).stdout)
        self.assertEqual(again["messages"], [])
        self.assertEqual(len(self.requests()), before+3)
        self.cli("thread-open", data=json.dumps({**request, "thread": "../messages"}), ok=False)
        self.assertEqual(len(self.requests()), before+3)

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

    def test_inline_image_metadata_and_embedded_download(self):
        self.connect()
        self.env["MOCK_INLINE"] = "1"
        items = json.loads(self.cli("attachments", "m1").stdout)["attachments"]
        by_id = {item["id"]: item for item in items}
        self.assertEqual(by_id["inline1"]["contentId"], "Logo@example")
        self.assertEqual(by_id["inline~3"]["contentId"], "small@example")
        self.assertEqual(by_id["file1"]["contentId"], "")
        destination = self.root / "inline.png"
        self.cli("download", "m1", "inline~3", str(destination))
        self.assertEqual(destination.read_bytes(), b"PNG!")
        self.cli("download", "m1", "inline~4", str(self.root / "blocked"), ok=False)
        self.assertFalse((self.root / "blocked").exists())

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

    def test_html_alternative_survives_send_and_draft_with_attachments(self):
        self.connect()
        attachment = self.root / "résumé.bin"
        attachment.write_bytes(b"\x00\xff")
        payload = {"recipient": "a@example.com", "subject": "Formatted", "body": "Hello 世界\nNext",
                   "htmlBody": "<p>Hello <b>世界</b></p>\n<p>Next</p>"}
        for attached in (False, True):
            if attached:
                payload["attachments"] = [str(attachment)]
            for action in ("send", "draft"):
                self.cli(action, data=json.dumps(payload))
                request = json.loads(self.requests()[-1]["body"])
                raw = request["raw"] if action == "send" else request["message"]["raw"]
                message = BytesParser(policy=policy.default).parsebytes(unb64(raw))
                if attached:
                    self.assertEqual(message.get_content_type(), "multipart/mixed")
                    alternative, file = list(message.iter_parts())
                    self.assertEqual(file.get_filename(), attachment.name)
                    self.assertEqual(file.get_payload(decode=True), attachment.read_bytes())
                else:
                    alternative = message
                self.assertEqual(alternative.get_content_type(), "multipart/alternative")
                plain, html = list(alternative.iter_parts())
                self.assertEqual(plain.get_content_type(), "text/plain")
                self.assertEqual(plain.get_content(), payload["body"])
                self.assertEqual(html.get_content_type(), "text/html")
                self.assertEqual(html.get_content(), payload["htmlBody"])

    def test_inline_signature_is_related_and_draft_preserves_the_image(self):
        self.connect()
        image = {"cid":"sig1@bloodmail", "mimeType":"image/png", "data":"iVBORw0KGgo="}
        payload = {"recipient":"a@example.com", "subject":"Signature", "body":"Hello",
                   "htmlBody":'<p>Hello<img src="cid:sig1@bloodmail"></p>', "inlineImages":[image]}
        self.cli("send", data=json.dumps(payload))
        raw = json.loads(self.requests()[-1]["body"])["raw"]
        message = BytesParser(policy=policy.default).parsebytes(unb64(raw))
        plain, related = list(message.iter_parts())
        self.assertEqual(plain.get_content(), "Hello")
        self.assertEqual(related.get_content_type(), "multipart/related")
        html, part = list(related.iter_parts())
        self.assertEqual(html.get_content(), payload["htmlBody"])
        self.assertEqual(part["Content-ID"], "<sig1@bloodmail>")
        self.assertEqual(part.get_content_disposition(), "inline")
        self.assertEqual(part.get_payload(decode=True), base64.b64decode(image["data"]))
        draft = json.loads(self.cli("draft", data=json.dumps(payload)).stdout)["id"]
        changed = dict(payload, draftId=draft, inlineImages=[dict(image, data="aGVsbG8=")])
        self.cli("draft", data=json.dumps(changed), ok=False)
        updated = json.loads(self.cli("draft", data=json.dumps(dict(payload, draftId=draft, body="Updated"))).stdout)["id"]
        self.cli("draft-send", updated, data=json.dumps(payload))

    def test_remote_draft_lifecycle_uses_draft_ids_and_reviewed_content(self):
        self.connect()
        compose = {
            "recipient": "a@example.com", "cc": "c@example.com", "bcc": "b@example.com",
            "subject": "Re: Thread 世界", "body": "First version",
            "threadId": "thread1", "inReplyTo": "<message@example.com>",
            "references": "<previous@example.com> <message@example.com>"
        }
        created = json.loads(self.cli("draft", data=json.dumps(compose)).stdout)
        draft_id = created["id"]
        first_message_id = created["draftRevision"]
        self.assertNotEqual(draft_id, first_message_id)
        resumed = json.loads(self.cli("draft-get", draft_id).stdout)
        self.assertEqual(resumed["draftId"], draft_id)
        self.assertEqual(resumed["id"], first_message_id)
        self.assertEqual(resumed["bcc"], compose["bcc"])
        self.assertEqual(resumed["inReplyTo"], compose["inReplyTo"])
        self.assertEqual(resumed["references"], compose["references"])
        self.assertFalse(resumed["draftUnsafe"])
        self.assertEqual(json.loads(self.cli("sync", "drafts").stdout)["messages"], [resumed])
        self.env["MOCK_LIST_DRAFTS"] = "1"
        self.assertEqual(json.loads(self.cli("get", first_message_id).stdout), resumed)
        self.assertEqual(json.loads(self.cli("sync", "all").stdout)["messages"], [resumed])
        self.env.pop("MOCK_LIST_DRAFTS")

        compose.update(draftId=draft_id, body="Edited draft")
        updated = json.loads(self.cli("draft", data=json.dumps(compose)).stdout)
        self.assertEqual(updated["id"], draft_id)
        self.assertNotEqual(updated["draftRevision"], first_message_id)
        self.assertEqual(self.requests()[-1]["method"], "PUT")
        self.assertTrue(self.requests()[-1]["url"].endswith("/drafts/" + draft_id))
        self.assertEqual(json.loads(self.cli("draft-get", draft_id).stdout)["body"], "Edited draft")

        compose.pop("draftId")
        compose["body"] = "Reviewed final text"
        self.cli("draft-send", draft_id, data=json.dumps(compose))
        request = self.requests()[-1]
        self.assertTrue(request["url"].endswith("/drafts/send"))
        sent = json.loads(request["body"])
        self.assertEqual(sent["id"], draft_id)
        self.assertEqual(sent["message"]["threadId"], "thread1")
        message = BytesParser(policy=policy.default).parsebytes(unb64(sent["message"]["raw"]))
        self.assertEqual(message.get_content(), "Reviewed final text")
        self.assertEqual(message["Bcc"], "b@example.com")
        self.assertEqual(message["In-Reply-To"], compose["inReplyTo"])
        self.assertEqual(json.loads(self.cli("sync", "drafts").stdout)["messages"], [])

    def test_draft_pagination_and_incomplete_drafts(self):
        self.connect()
        first = json.loads(self.cli("draft", data=json.dumps({"body": "Unaddressed"})).stdout)
        second = json.loads(self.cli("draft", data=json.dumps({"recipient": "a@example.com"})).stdout)
        messages = json.loads(self.cli("sync", "drafts").stdout)["messages"]
        self.assertEqual([m["draftId"] for m in messages], [first["id"], second["id"]])
        self.assertEqual(messages[0]["recipient"], "")
        self.assertEqual(messages[0]["body"], "Unaddressed")
        self.assertFalse(messages[0]["draftUnsafe"])
        self.assertTrue(any("pageToken=next%2Bpage" in r["url"] for r in self.requests()))
        count = len(self.requests())
        self.cli("draft-send", first["id"], data=json.dumps({"body": "Unaddressed"}), ok=False)
        self.cli("draft-send", "../bad", data=json.dumps({"recipient": "a@example.com"}), ok=False)
        self.cli("draft", data=json.dumps({"recipient": "a@example.com", "draftId": "../bad"}), ok=False)
        self.cli("send", data=json.dumps({"recipient": "a@example.com", "draftId": first["id"]}), ok=False)
        self.assertEqual(len(self.requests()), count)

    def test_remote_html_and_unsafe_drafts(self):
        self.connect()
        raw_html = '<p>Hello <strong>world</strong></p><img src="https://example.invalid/track">'
        plain = {"mimeType": "text/plain", "body": {"data": b64(b"Hello world"), "size": 11}}
        html = {"mimeType": "text/html", "body": {"data": b64(raw_html.encode()), "size": len(raw_html)}}
        attachment = {"mimeType": "text/html", "filename": "file.html",
                      "body": {"data": b64(b"<p>Attachment</p>"), "size": 17}}
        fixtures = {
            "html": {"mimeType": "multipart/alternative", "parts": [plain, html, attachment]},
            "truncated": {"mimeType": "text/plain", "body": {"data": b64(b"Hi"), "size": 100}},
            "missing": {"mimeType": "text/plain"},
            "missing-body": {"mimeType": "text/plain", "body": {}},
            "missing-data": {"mimeType": "text/plain", "body": {"size": 5}},
            "attached": {"mimeType": "multipart/mixed", "parts": [plain, attachment]},
            "only-attachment": {"mimeType": "multipart/mixed", "parts": [attachment]},
        }
        drafts = {}
        for key, payload in fixtures.items():
            drafts[key] = {"id": key, "message": {"id": "message_" + key, "threadId": "thread1",
                          "labelIds": ["DRAFT"], "payload": payload}}
        Path(self.env["MOCK_DRAFTS"]).write_text(json.dumps(drafts))
        for key in fixtures:
            view = json.loads(self.cli("draft-get", key).stdout)
            self.assertTrue(view["draftUnsafe"], key)
            self.assertEqual(view["html"], raw_html if key == "html" else "")
        self.assertEqual(json.loads(self.cli("draft-get", "html").stdout)["body"], "Hello world")

    def test_draft_updates_preserve_remote_attachments(self):
        self.connect()
        first = self.root / "report.bin"
        first.write_bytes(b"first\x00\xff")
        remote = self.root / "remote-file"
        remote.write_bytes(first.read_bytes())
        compose = {"recipient": "a@example.org", "subject": "Report", "body": "First",
                   "attachments": [str(first)]}
        created = json.loads(self.cli("draft", data=json.dumps(compose)).stdout)
        draft_id = created["id"]
        path = Path(self.env["MOCK_DRAFTS"])
        drafts = json.loads(path.read_text())
        part = drafts[draft_id]["message"]["payload"]["parts"][1]
        part["body"] = {"attachmentId": "syntheticDraftFile", "size": len(remote.read_bytes())}
        path.write_text(json.dumps(drafts))
        compose.update(body="Edited", draftId=draft_id)
        updated = json.loads(self.cli("draft", data=json.dumps(compose)).stdout)
        self.assertEqual(updated["id"], draft_id)
        self.assertTrue(any(r["url"].endswith("/attachments/syntheticDraftFile") for r in self.requests()))

        for replacement in ([], [str(self.root / "different.bin")]):
            (self.root / "different.bin").write_bytes(first.read_bytes())
            before = path.read_text()
            count = len(self.requests())
            bad = dict(compose, attachments=replacement)
            self.cli("draft", data=json.dumps(bad), ok=False)
            bad.pop("draftId")
            self.cli("draft-send", draft_id, data=json.dumps(bad), ok=False)
            self.assertEqual(path.read_text(), before)
            self.assertFalse(any(r["method"] in ("PUT", "POST") and "/drafts" in r["url"]
                                 for r in self.requests()[count:]))
        first.write_bytes(b"changed")
        self.cli("draft", data=json.dumps(compose), ok=False)
        first.write_bytes(b"first\x00\xff")
        compose.pop("draftId")
        self.cli("draft-send", draft_id, data=json.dumps(compose))

    def test_draft_file_edits_require_matching_original_revision(self):
        self.connect()
        original = self.root / "original.bin"
        original.write_bytes(b"old bytes")
        (self.root / "remote-file").write_bytes(original.read_bytes())
        added = self.root / "added.bin"
        added.write_bytes(b"new bytes")
        compose = {"recipient": "a@example.org", "body": "First", "attachments": [str(original)]}
        created = json.loads(self.cli("draft", data=json.dumps(compose)).stdout)
        path = Path(self.env["MOCK_DRAFTS"])
        drafts = json.loads(path.read_text())
        part = drafts[created["id"]]["message"]["payload"]["parts"][1]
        part["body"] = {"attachmentId": "syntheticDraftFile", "size": len(original.read_bytes())}
        path.write_text(json.dumps(drafts))
        edit = dict(compose, draftId=created["id"], draftRevision=created["draftRevision"],
                    draftOriginalFiles=[str(original)], attachments=[str(added)])
        count = len(self.requests())
        self.cli("draft", data=json.dumps(dict(edit, draftRevision="stale")), ok=False)
        self.assertFalse(any(r["method"] == "PUT" for r in self.requests()[count:]))
        saved = json.loads(self.cli("draft", data=json.dumps(edit)).stdout)
        self.assertEqual(saved["id"], created["id"])
        self.assertNotEqual(saved["draftRevision"], created["draftRevision"])
        updated = json.loads(path.read_text())[saved["id"]]["message"]["payload"]["parts"][1]
        self.assertEqual(updated["filename"], "added.bin")

    def test_inline_encoded_file_can_be_restored_from_a_draft(self):
        self.connect()
        original = self.root / "original.bin"
        original.write_bytes(b"original\x00\xff")
        compose = {"recipient": "a@example.org", "body": "First", "attachments": [str(original)]}
        created = json.loads(self.cli("draft", data=json.dumps(compose)).stdout)
        path = Path(self.env["MOCK_DRAFTS"])
        drafts = json.loads(path.read_text())
        message = drafts[created["id"]]["message"]
        message["payload"]["parts"][1]["partId"] = "1"
        path.write_text(json.dumps(drafts))
        view = json.loads(self.cli("draft-get", created["id"]).stdout)
        self.assertTrue(view["draftNeedsFiles"])
        self.assertFalse(view["draftUnsafe"])
        parts = json.loads(self.cli("attachments", message["id"]).stdout)["attachments"]
        self.assertEqual(parts[0]["id"], "file~1")
        dest = self.root / "restored"
        self.cli("download", message["id"], "file~1", str(dest))
        self.assertEqual(dest.read_bytes(), original.read_bytes())

    def test_typed_unicode_draft_file_is_restored_and_checked_before_edit(self):
        self.connect()
        original = self.root / "résumé.pdf"
        original.write_bytes(b"%PDF-1.7\x00synthetic")
        compose = {"recipient": "a@example.org", "body": "First", "attachments": [str(original)]}
        receipt = json.loads(self.cli("draft", data=json.dumps(compose)).stdout)
        path = Path(self.env["MOCK_DRAFTS"])
        drafts = json.loads(path.read_text())
        message = drafts[receipt["id"]]["message"]
        part = message["payload"]["parts"][1]
        part["partId"] = "1"
        self.assertEqual(part["filename"], original.name)
        self.assertEqual(part["mimeType"], "application/pdf")
        path.write_text(json.dumps(drafts))
        view = json.loads(self.cli("draft-get", receipt["id"]).stdout)
        self.assertTrue(view["draftNeedsFiles"])
        parts = json.loads(self.cli("attachments", message["id"]).stdout)["attachments"]
        dest = self.root / "restored"
        self.cli("download", message["id"], parts[0]["id"], str(dest))
        self.assertEqual(dest.read_bytes(), original.read_bytes())
        edit = dict(compose, draftId=receipt["id"], draftRevision=receipt["draftRevision"],
                    draftOriginalFiles=[str(original)], body="Edited")
        original.write_bytes(b"changed")
        count = len(self.requests())
        self.cli("draft", data=json.dumps(edit), ok=False)
        self.assertFalse(any(r["method"] == "PUT" for r in self.requests()[count:]))
        original.write_bytes(dest.read_bytes())
        self.cli("draft", data=json.dumps(edit))

    def test_stale_unsafe_or_non_draft_cannot_be_replaced(self):
        self.connect()
        compose = {"recipient": "a@example.org", "body": "Original"}
        draft_id = json.loads(self.cli("draft", data=json.dumps(compose)).stdout)["id"]
        path = Path(self.env["MOCK_DRAFTS"])
        original = json.loads(path.read_text())
        for change in ("html", "not-draft", "wrong-id"):
            drafts = json.loads(json.dumps(original))
            message = drafts[draft_id]["message"]
            if change == "html":
                message["payload"] = {"mimeType": "text/html", "body": {"data": b64(b"<p>Hi</p>"), "size": 9}}
            elif change == "not-draft":
                message["labelIds"] = ["SENT"]
            else:
                drafts[draft_id]["id"] = "another"
            path.write_text(json.dumps(drafts))
            count = len(self.requests())
            self.cli("draft", data=json.dumps(dict(compose, draftId=draft_id)), ok=False)
            self.cli("draft-send", draft_id, data=json.dumps(compose), ok=False)
            self.assertEqual(json.loads(path.read_text()), drafts)
            self.assertFalse(any(r["method"] in ("PUT", "POST") and "/drafts" in r["url"]
                                 for r in self.requests()[count:]))

    def test_rich_draft_requires_html_to_be_preserved(self):
        self.connect()
        attachment = self.root / "report.bin"
        attachment.write_bytes(b"report")
        for files in ([], [str(attachment)]):
            compose = {"recipient": "a@example.org", "body": "Hello", "htmlBody": "<b>Hello</b>",
                       "attachments": files}
            draft_id = json.loads(self.cli("draft", data=json.dumps(compose)).stdout)["id"]
            self.assertTrue(json.loads(self.cli("draft-get", draft_id).stdout)["draftUnsafe"])
            count = len(self.requests())
            self.cli("draft", data=json.dumps(dict(compose, draftId=draft_id, htmlBody="")), ok=False)
            self.assertFalse(any(r["method"] == "PUT" for r in self.requests()[count:]))
            edited = dict(compose, draftId=draft_id, body="Edited", htmlBody="<b>Edited</b>")
            self.cli("draft", data=json.dumps(edited))
            edited.pop("draftId")
            self.cli("draft-send", draft_id, data=json.dumps(edited))

    def test_rich_draft_candidate_requires_complete_unattached_alternatives(self):
        self.connect()
        compose = {"recipient":"a@example.org", "body":"Title", "htmlBody":"<div><h2>Title</h2></div>"}
        draft_id = json.loads(self.cli("draft", data=json.dumps(compose)).stdout)["id"]
        view = json.loads(self.cli("draft-get", draft_id).stdout)
        self.assertTrue(view["draftUnsafe"])
        self.assertTrue(view["draftRichCandidate"])
        path = Path(self.env["MOCK_DRAFTS"])
        drafts = json.loads(path.read_text())
        payload = drafts[draft_id]["message"]["payload"]
        payload["parts"][1]["body"]["size"] += 1
        path.write_text(json.dumps(drafts))
        view = json.loads(self.cli("draft-get", draft_id).stdout)
        self.assertTrue(view["draftUnsafe"])
        self.assertFalse(view.get("draftRichCandidate", False))

    def test_rich_draft_with_files_preserves_both_before_replacement(self):
        self.connect()
        attachment = self.root / "report.bin"
        attachment.write_bytes(b"report\x00\xff")
        compose = {"recipient":"a@example.org", "body":"Title", "htmlBody":"<div><h2>Title</h2></div>",
                   "attachments":[str(attachment)]}
        receipt = json.loads(self.cli("draft", data=json.dumps(compose)).stdout)
        path = Path(self.env["MOCK_DRAFTS"])
        drafts = json.loads(path.read_text())
        drafts[receipt["id"]]["message"]["payload"]["parts"][1]["partId"] = "1"
        path.write_text(json.dumps(drafts))
        view = json.loads(self.cli("draft-get", receipt["id"]).stdout)
        self.assertTrue(view["draftNeedsFiles"])
        self.assertTrue(view["draftRichCandidate"])
        edit = dict(compose, draftId=receipt["id"], draftRevision=receipt["draftRevision"],
                    draftOriginalFiles=[str(attachment)], body="Edited", htmlBody="<div><h2>Edited</h2></div>")
        self.cli("draft", data=json.dumps(edit))
        drafts = json.loads(path.read_text())
        drafts[receipt["id"]]["message"]["payload"]["parts"][0]["parts"][1]["body"]["size"] += 1
        path.write_text(json.dumps(drafts))
        view = json.loads(self.cli("draft-get", receipt["id"]).stdout)
        self.assertFalse(view.get("draftRichCandidate", False))
        self.assertFalse(view.get("draftNeedsFiles", False))

    def test_draft_subject_decodes_rfc2047_words(self):
        self.connect()
        payload = {
            "mimeType": "text/plain", "body": {"data": b64(b"Hello"), "size": 5},
            "headers": [{"name": "Subject", "value": "=?UTF-8?B?SGVsbG8g4pyT?=  =?UTF-8?Q?_world?="}],
        }
        Path(self.env["MOCK_DRAFTS"]).write_text(json.dumps({
            "draft1": {"id": "draft1", "message": {"id": "message1", "labelIds": ["DRAFT"], "payload": payload}}
        }))
        view = json.loads(self.cli("draft-get", "draft1").stdout)
        self.assertEqual(view["subject"], "Hello ✓ world")
        self.assertFalse(view["draftUnsafe"])

    def test_unconfirmed_draft_effects_report_uncertainty(self):
        self.connect()
        compose = {"recipient": "a@example.com", "body": "Draft"}
        created = json.loads(self.cli("draft", data=json.dumps(compose)).stdout)
        self.env["MOCK_BAD_RECEIPT"] = "1"
        result = self.cli("draft", data=json.dumps(dict(compose, draftId=created["id"])), ok=False)
        self.assertIn("Check Drafts", result.stderr)
        result = self.cli("draft-send", created["id"], data=json.dumps(compose), ok=False)
        self.assertIn("Check Sent", result.stderr)
        result = self.cli("send", data=json.dumps(compose), ok=False)
        self.assertIn("Check Sent", result.stderr)

    def test_attachment_boundaries_refuse_before_network(self):
        self.connect()
        regular = self.root / "regular"
        regular.write_bytes(b"hello")
        symlink = self.root / "link"
        symlink.symlink_to(regular)
        large = self.root / "large"
        with large.open("wb") as file:
            file.truncate(20971521)
        bad_paths = [str(symlink), str(self.root), str(large), "regular", str(self.root / "bad\nname")]
        count = len(self.requests())
        for path in bad_paths:
            self.cli("send", data=json.dumps({"recipient": "a@example.com", "attachments": [path]}), ok=False)
        self.assertEqual(len(self.requests()), count)
        self.cli("draft", data=json.dumps({"recipient": "a@example.com", "attachments": [str(regular)] * 33}), ok=False)
        self.assertEqual(len(self.requests()), count)

    def test_draft_accepts_more_than_ten_files_and_two_mib(self):
        self.connect()
        small = self.root / "small.bin"
        small.write_bytes(b"file")
        large = self.root / "large.bin"
        large.write_bytes(b"x" * (2 * 1024 * 1024 + 1))
        paths = [str(large)] + [str(small)] * 10
        receipt = json.loads(self.cli("draft", data=json.dumps({
            "recipient": "a@example.com", "body": "Files", "attachments": paths})).stdout)
        drafts = json.loads(Path(self.env["MOCK_DRAFTS"]).read_text())
        parts = drafts[receipt["id"]]["message"]["payload"]["parts"]
        self.assertEqual(len(parts), 12)
        self.assertEqual(parts[1]["body"]["size"], large.stat().st_size)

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
    if len(sys.argv) > 1 and sys.argv[1] == "--fake-secret":
        sys.exit(fake_secret())
    elif len(sys.argv) > 1 and sys.argv[1] == "--fake-curl":
        fake_curl()
    elif len(sys.argv) > 1 and sys.argv[1] == "--fake-open":
        fake_open(sys.argv[2])
    elif len(sys.argv) > 1 and sys.argv[1] == "--callback":
        urllib.request.urlopen(sys.argv[2], timeout=10).read()
    else:
        unittest.main()
