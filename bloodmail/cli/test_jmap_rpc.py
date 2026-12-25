import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import tempfile
import threading
import unittest

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent
CORE = "urn:ietf:params:jmap:core"
MAIL = "urn:ietf:params:jmap:mail"
SUB = "urn:ietf:params:jmap:submission"
RAW = b"From: me@example.invalid\r\nTo: other@example.invalid\r\nSubject: Test\r\n\r\nHello"


class Peer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, cert, key):
        super().__init__(("127.0.0.1", 0), Handler)
        self.base = "https://127.0.0.1:" + str(self.server_port)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        self.socket = context.wrap_socket(self.socket, server_side=True)
        self.calls = []
        self.bad = []
        self.fail_submit = False
        self.fail_implicit = False
        self.membership = {}
        self.thread = threading.Thread(target=self.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.shutdown()
        self.server_close()
        self.thread.join(timeout=3)
        if self.bad:
            raise AssertionError(self.bad)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, status, body, content_type="application/json", **headers):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError):
            pass

    def authenticated(self):
        return self.headers.get("Authorization") == "Bearer synthetic-token"

    def do_GET(self):
        p = self.server
        if not self.authenticated():
            self.send(401, b"No Authorization header")
            return
        if self.path == "/session":
            self.send(200, {"username": "me@example.invalid", "state": "s1",
                "capabilities": {CORE: {}, MAIL: {}, SUB: {}},
                "primaryAccounts": {MAIL: "A"},
                "accounts": {"A": {"accountCapabilities": {MAIL: {"emailQuerySortOptions": ["receivedAt"]}, SUB: {}}}},
                "apiUrl": p.base + "/api", "uploadUrl": p.base + "/upload/{accountId}",
                "downloadUrl": p.base + "/blob/{accountId}/{blobId}/{name}?type={type}",
                "eventSourceUrl": p.base + "/events?types={types}&closeafter={closeafter}&ping={ping}"})
        elif self.path.startswith("/blob/"):
            self.send(200, b"\x00\xffattachment", "application/octet-stream")
        elif self.path.startswith("/events"):
            self.send(200, b'event: state\ndata: {"changed":{"A":{"Email":"e2"}}}\n\n', "text/event-stream")
        elif self.path == "/redirect":
            self.send(302, b"", Location="https://example.invalid/steal")
        else:
            self.send(404, {})

    def do_POST(self):
        p = self.server
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        if not self.authenticated():
            self.send(401, {})
            return
        if self.path.startswith("/upload/"):
            p.calls.append(("upload", raw))
            self.send(201, {"blobId": "B"})
            return
        if self.path != "/api":
            self.send(404, {})
            return
        try:
            request = json.loads(raw)
            replies = []
            for method, args, tag in request["methodCalls"]:
                p.calls.append((method, args))
                if method == "Mailbox/get":
                    result = {"accountId": "A", "state": "m1", "list": [
                        {"id": k, "name": role.title(), "role": role, "unreadEmails": 1}
                        for k, role in (("I", "inbox"), ("D", "drafts"), ("S", "sent"),
                                        ("T", "trash"), ("J", "junk"), ("R", "archive"))]}
                elif method == "Email/query":
                    result = {"accountId": "A", "ids": ["E"], "position": 0, "total": 1, "queryState": "q1"}
                elif method == "Email/get":
                    wanted = args.get("ids") or []
                    result = {"accountId": "A", "state": "e1", "list": [
                        {"id": i, "threadId": "T1", "mailboxIds": p.membership.get(i, {"D": True} if i == "D1" else {"I": True}),
                         "keywords": {"$draft": True} if i == "D1" else {},
                         "from": [{"email": "other@example.invalid", "name": "Other"}],
                         "subject": "Synthetic", "receivedAt": "2025-01-01T00:00:00Z",
                         "bodyStructure": {"partId": "1", "type": "text/plain"},
                         "bodyValues": {"1": {"value": "Hello"}}} for i in wanted]}
                elif method == "Thread/get":
                    result = {"accountId": "A", "state": "t1", "list": [{"id": "T1", "emailIds": ["E"]}]}
                elif method == "Identity/get":
                    result = {"accountId": "A", "state": "i1", "list": [{"id": "I1", "email": "me@example.invalid", "name": "Me"}]}
                elif method == "Email/import":
                    result = {"accountId": "A", "created": {"draft": {"id": "NEW"}}}
                elif method == "Email/set":
                    result = {"accountId": "A", "newState": "e3", "updated": {i: None for i in args.get("update", {})},
                              "destroyed": args.get("destroy", [])}
                elif method == "EmailSubmission/set":
                    if p.fail_submit:
                        replies.append(["error", {"type": "serverPartialFail"}, tag])
                        continue
                    result = {"accountId": "A", "created": {"send": {"id": "SUB1"}}}
                    if p.fail_implicit:
                        replies.append([method, result, tag])
                        replies.append(["error", {"type": "forbidden"}, tag])
                        continue
                else:
                    p.bad.append(method)
                    result = {"accountId": "A"}
                replies.append([method, result, tag])
            self.send(200, {"methodResponses": replies, "sessionState": "s1"})
        except Exception as e:
            p.bad.append(repr(e))
            self.send(500, {})


class JmapRpcTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name)
        for name in ("cli", "providers"):
            dest = cls.root / name
            dest.mkdir()
            for path in (SOURCE / name).glob("*.blood"):
                if not path.is_file():
                    continue
                shutil.copy2(path, dest / path.name)
            pkg = dest / "package.blood"
            pkg.write_text(pkg.read_text().replace('toolchain: "0.0.19"', ''))
        (cls.root / "workspace.blood").write_text('Workspace {members:["cli","providers"],toolchain:"0.0.19"}\n')
        for name, entry, binary in (("cli", "mailcli.main", "bloodmail-cli"),
                                    ("providers", "bloodmail_provider.main", "bloodmail-provider")):
            subprocess.run(["blood", "build", entry, "-o", binary], cwd=cls.root / name, check=True)
        shutil.copy2(HERE / "jmap_rpc_worker.py", cls.root / "cli/jmap_rpc_worker.py")
        shutil.copy2(HERE / "jmap_rpc_stream.py", cls.root / "cli/jmap_rpc_stream.py")
        cls.cert, cls.key = cls.root / "cert.pem", cls.root / "key.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", cls.key,
                        "-out", cls.cert, "-days", "1", "-subj", "/CN=localhost",
                        "-addext", "subjectAltName=IP:127.0.0.1,DNS:localhost"],
                       check=True, capture_output=True)
        helper = cls.root / "account-helper"
        helper.write_text('#!/bin/sh\n[ "$1" = run ] && [ "$2" = jmap:0123456789abcdef ] || exit 2\nshift 2\nexec "$@"\n')
        helper.chmod(0o700)

    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.dir = Path(self.tempdir.name)
        profile = self.dir / "jmap:0123456789abcdef.profile"
        profile.write_text(json.dumps({"identityEmail": "me@example.invalid"}))
        profile.chmod(0o600)
        self.peer = Peer(self.cert, self.key)
        self.addCleanup(self.peer.close)
        self.env = {"HOME": str(self.dir), "BLOODMAIL_DIR": str(self.dir), "BLOODMAIL_ROOT": str(self.root),
                    "BLOODMAIL_JMAP_URL": self.peer.base + "/session", "BLOODMAIL_JMAP_TOKEN": "synthetic-token",
                    "BLOODMAIL_JMAP_ACCOUNT": "A", "BLOODMAIL_JMAP_SESSION_USER": "me@example.invalid",
                    "SSL_CERT_FILE": str(self.cert), "CURL_CA_BUNDLE": str(self.cert),
                    "PATH": os.environ["PATH"], "LD_LIBRARY_PATH": os.environ.get("LD_LIBRARY_PATH", "")}
        self.proc = subprocess.Popen([self.root / "cli/bloodmail-cli", "serve"], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=self.env)
        self.addCleanup(self.stop)
        self.seq = 0
        self.account = "jmap:me@example.invalid"

    def stop(self):
        if self.proc.poll() is None:
            self.proc.stdin.close()
            self.proc.wait(timeout=10)
        self.proc.stdout.close()
        self.proc.stderr.close()

    def rpc(self, method, params, error=None):
        self.seq += 1
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.seq, "method": method, "params": params}) + "\n")
        self.proc.stdin.flush()
        response = json.loads(self.proc.stdout.readline())
        if error:
            self.assertEqual(response.get("error", {}).get("message"), error, response)
            return
        self.assertNotIn("error", response, response)
        return response["result"]

    def call(self, method, **params):
        return self.rpc(method, {"accountId": self.account, **params})

    def test_profile_listing_read_and_attachment(self):
        profile = self.call("jmap.profile")
        self.assertEqual(profile["data"]["email"], "me@example.invalid")
        page = self.call("jmap.list", query="role:inbox unseen", maxResults=5)
        self.assertEqual(page["data"]["ids"], ["E"])
        query = next(args for method, args in self.peer.calls if method == "Email/query")
        self.assertEqual(query["filter"], {"inMailbox": "I", "notKeyword": "$seen"})
        messages = self.call("jmap.messages", ids=["E"])["data"]
        self.assertEqual(messages[0]["thread"]["memberIds"], ["E"])
        message = self.call("jmap.read", id="E")["data"]
        self.assertEqual(message["payload"]["body"]["data"], "SGVsbG8")
        attachment = self.call("jmap.attachment", attachmentId="blob")["data"]
        self.assertEqual(base64.urlsafe_b64decode(attachment["data"] + "=" * (-len(attachment["data"]) % 4)), b"\x00\xffattachment")
        labels = self.call("jmap.labels")["data"]
        self.assertEqual(len(labels), 6)
        self.assertEqual(self.call("jmap.labelCounts", id="I")["data"]["unread"], 1)

    def test_mutations_and_unconfirmed_submission(self):
        self.call("jmap.modify", ids=["E"], addLabelIds=["STARRED"], removeLabelIds=["UNREAD"])
        update = [args for method, args in self.peer.calls if method == "Email/set"][-1]["update"]["E"]
        self.assertEqual(update, {"keywords/$flagged": True, "keywords/$seen": True})
        self.assertEqual(self.call("jmap.sendAs")["data"][0]["email"], "me@example.invalid")
        encoded = base64.urlsafe_b64encode(RAW).decode().rstrip("=")
        self.assertTrue(self.call("jmap.saveDraft", raw=encoded)["data"]["saved"])
        sent = self.call("jmap.send", raw=encoded, draftId="D1")["data"]
        self.assertTrue(sent["draftRemoved"])
        self.assertIn(("upload", RAW), self.peer.calls)
        self.peer.fail_submit = True
        self.rpc("jmap.send", {"accountId": self.account, "raw": encoded}, "jmap_submission_unconfirmed")

    def test_session_batch_modify_and_trash_round_trip(self):
        session = self.call("jmap.session")
        self.assertEqual(session["data"], {})
        self.assertEqual(session["state"]["session"]["primaryAccounts"][MAIL], "A")
        self.assertEqual({b["role"] for b in session["state"]["mailboxes"]},
                         {"inbox", "drafts", "sent", "trash", "junk", "archive"})
        self.peer.calls.clear()
        batch = self.call("jmap.batchModify", ids=["E1", "E2"],
                          addLabelIds=["STARRED"], removeLabelIds=["UNREAD"])
        self.assertIsNone(batch["data"])
        updates = [args["update"] for method, args in self.peer.calls if method == "Email/set"]
        self.assertEqual(updates, [{"E1": {"keywords/$flagged": True, "keywords/$seen": True},
                                    "E2": {"keywords/$flagged": True, "keywords/$seen": True}}])
        self.peer.calls.clear()
        self.assertIsNone(self.call("jmap.trash", ids=["E1"])["data"])
        update = [args["update"] for method, args in self.peer.calls if method == "Email/set"][-1]
        self.assertEqual(update, {"E1": {"mailboxIds": {"T": True}}})
        self.peer.membership["E1"] = {"T": True}
        self.peer.calls.clear()
        self.assertIsNone(self.call("jmap.untrash", ids=["E1"])["data"])
        update = [args["update"] for method, args in self.peer.calls if method == "Email/set"][-1]
        self.assertEqual(update, {"E1": {"mailboxIds/I": True, "mailboxIds/T": None}})

    def test_redirect_and_credentials_are_confined(self):
        cred = {"scheme": "bearer", "username": "", "secret": "synthetic-token"}
        result = self.rpc("jmap.request", {"accountId": self.account, "verb": "session",
            "url": self.peer.base + "/redirect", "credential": cred})
        self.assertEqual(result["status"], 302)
        self.assertEqual(result["redirect"], "https://example.invalid/steal")
        self.rpc("jmap.request", {"accountId": self.account, "verb": "session",
            "url": self.peer.base + "/session", "credential": {"scheme": "none", "username": "", "secret": ""}},
            "jmap_destination_refused")
        self.rpc("jmap.profile", {"accountId": "jmap:other@example.invalid"}, "auth_account_missing")

    def test_accepted_send_with_failed_implicit_update(self):
        self.peer.fail_implicit = True
        encoded = base64.urlsafe_b64encode(RAW).decode().rstrip("=")
        result = self.call("jmap.send", raw=encoded)["data"]
        self.assertEqual(result["warning"], "Sent, but the Sent folder update failed")
        self.assertEqual(sum(method == "EmailSubmission/set" for method, _ in self.peer.calls), 1)

    def test_watch_filters_known_state_and_closes(self):
        self.call("jmap.list", query="role:inbox")
        self.assertTrue(self.call("jmap.watch", streamId="watch")["data"]["opened"])
        try:
            events = self.rpc("jmap.stream.poll", {"streamId": "watch"})["events"]
            self.assertEqual(events[0], {"kind": "connected"})
            self.assertEqual(events[1], {"kind": "change", "plan": {"mail": True, "mailboxes": False}})
        finally:
            self.rpc("jmap.stream.close", {"streamId": "watch"})

    def test_verification_destination_and_stream(self):
        verified = self.rpc("jmap.verify", {"address": "me@example.invalid", "secret": "synthetic-token",
            "settings": {"sessionUrl": self.peer.base + "/session", "authScheme": "bearer"}})
        self.assertTrue(verified["canSend"])
        cred = {"scheme": "bearer", "username": "", "secret": "synthetic-token"}
        self.rpc("jmap.request", {"accountId": self.account, "verb": "download",
                 "url": "https://example.invalid/steal", "credential": cred}, "jmap_destination_refused")
        self.rpc("jmap.stream.open", {"accountId": self.account, "verb": "stream", "streamId": "test",
                 "url": self.peer.base + "/events", "credential": cred})
        events = self.rpc("jmap.stream.poll", {"streamId": "test"})["events"]
        self.assertEqual(events[0]["kind"], "connected")
        self.assertEqual(events[1]["kind"], "event")
        self.assertTrue(self.rpc("jmap.stream.close", {"streamId": "test"})["closed"])
        self.rpc("jmap.invalidate", {"accountId": self.account})
        self.assertEqual(self.rpc("jmap.cancel", {"requestId": "synthetic"}), {"cancelled": True})


if __name__ == "__main__":
    unittest.main()
