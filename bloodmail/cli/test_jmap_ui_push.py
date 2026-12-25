"""Exercise the UI worker against a private loopback TLS JMAP peer."""
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import queue
import shutil
import ssl
import subprocess
import tempfile
import threading
import time
import unittest

SOURCE = Path(__file__).resolve().parent.parent
CORE = "urn:ietf:params:jmap:core"
MAIL = "urn:ietf:params:jmap:mail"


class PushHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_json(self, value):
        raw = json.dumps(value).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.headers.get("Authorization") != "Bearer synthetic-token":
            self.send_error(401)
            return
        if self.path == "/session":
            doc = {"username": "reader@example.test", "capabilities": {CORE: {}, MAIL: {}},
                   "primaryAccounts": {MAIL: "A"}, "accounts": {"A": {"accountCapabilities": {
                       MAIL: {"emailQuerySortOptions": ["receivedAt"]}}}}, "apiUrl": self.server.base + "/api"}
            if not self.server.unsupported:
                doc["eventSourceUrl"] = self.server.base + "/events?types={types}&closeafter={closeafter}&ping={ping}"
            self.send_json(doc)
        elif self.path.startswith("/events?"):
            self.server.connected.set()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            try:
                while not self.server.stopping.is_set():
                    try:
                        payload = self.server.events.get(timeout=.1)
                    except queue.Empty:
                        continue
                    self.wfile.write(b"event: state\ndata: " + json.dumps(payload).encode() + b"\n\n")
                    self.wfile.flush()
            except (OSError, ssl.SSLError):
                pass
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path != "/api" or self.headers.get("Authorization") != "Bearer synthetic-token":
            self.send_error(401)
            return
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        calls = json.loads(raw)["methodCalls"]
        replies = []
        for method, args, tag in calls:
            if method not in ("Email/get", "Mailbox/get") or args != {"accountId": "A", "ids": []}:
                self.send_error(400)
                return
            replies.append([method, {"accountId": "A", "state": "e1" if method == "Email/get" else "m1",
                                     "list": [], "notFound": []}, tag])
        self.send_json({"methodResponses": replies})


TRANSPORT = '''#!/usr/bin/python3
import base64, json, os, ssl, sys, urllib.request, urllib.parse
req=json.load(sys.stdin)
url=req["url"]
assert urllib.parse.urlsplit(url).hostname == "127.0.0.1"
cred=req["credential"]
assert cred == {"scheme":"bearer","username":"","secret":"synthetic-token"}
body=base64.b64decode(req["body"]) if req["verb"]=="call" else None
request=urllib.request.Request(url, data=body, headers={"Authorization":"Bearer synthetic-token",
    "Content-Type":"application/json"})
opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),
    urllib.request.HTTPSHandler(context=ssl.create_default_context()))
with opener.open(request, timeout=3) as response:
    raw=response.read()
    print(json.dumps({"status":response.status,"redirect":"","body":base64.b64encode(raw).decode()}))
'''


class PushTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "cli").mkdir()
        (self.root / "providers").mkdir()
        for name in ("jmap_ui_push.py", "jmap_rpc_worker.py", "jmap_rpc_stream.py"):
            shutil.copy2(SOURCE / "cli" / name, self.root / "cli" / name)
        shutil.copy2(SOURCE / "worker", self.root / "worker")
        provider = self.root / "providers/bloodmail-provider"
        provider.write_text(TRANSPORT)
        provider.chmod(0o700)
        helper = self.root / "account-helper"
        helper.write_text('#!/bin/sh\n[ "$1" = run ] && [ "$2" = jmap:0123456789abcdef ] || exit 2\nshift 2\nexec "$@"\n')
        helper.chmod(0o700)
        cert, key = self.root / "cert", self.root / "key"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key,
                        "-out", cert, "-days", "1", "-subj", "/CN=localhost",
                        "-addext", "subjectAltName=IP:127.0.0.1"], check=True, capture_output=True)
        self.peer = ThreadingHTTPServer(("127.0.0.1", 0), PushHandler)
        self.peer.daemon_threads = True
        self.peer.base = "https://127.0.0.1:" + str(self.peer.server_port)
        self.peer.events = queue.Queue()
        self.peer.connected = threading.Event()
        self.peer.stopping = threading.Event()
        self.peer.unsupported = False
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        self.peer.socket = context.wrap_socket(self.peer.socket, server_side=True)
        self.thread = threading.Thread(target=self.peer.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_peer)
        self.directory = self.root / "data/bloodmail"
        self.directory.mkdir(parents=True, mode=0o700)
        self.env = {"PATH": os.environ["PATH"], "HOME": str(self.root),
                    "XDG_DATA_HOME": str(self.root / "data"), "BLOODMAIL_DIR": str(self.directory),
                    "BLOODMAIL_ROOT": str(self.root), "BLOODMAIL_JMAP_URL": self.peer.base + "/session",
                    "BLOODMAIL_JMAP_TOKEN": "synthetic-token", "BLOODMAIL_JMAP_ACCOUNT": "A",
                    "BLOODMAIL_JMAP_SESSION_USER": "reader@example.test", "SSL_CERT_FILE": str(cert)}
        self.lease = self.directory / "job-123.idle"
        self.lease.write_text("active")
        self.lease.chmod(0o600)

    def close_peer(self):
        self.peer.stopping.set()
        self.peer.shutdown()
        self.peer.server_close()
        self.thread.join(timeout=3)

    def launch(self):
        process = subprocess.Popen([self.root / "worker", "123", "idle-inbox", "jmap:0123456789abcdef"],
                                   env=self.env, cwd=self.root)
        def cleanup():
            self.lease.unlink(missing_ok=True)
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        self.addCleanup(cleanup)
        return process

    def wait_file(self, path):
        until = time.monotonic() + 6
        while time.monotonic() < until:
            if path.exists():
                return
            time.sleep(.03)
        self.fail(f"Timed out waiting for {path.name}")

    def test_scoped_changes_wake_and_lease_cancels(self):
        process = self.launch()
        signal = Path(str(self.lease) + ".signal")
        self.wait_file(signal)
        self.assertTrue(self.peer.connected.is_set())
        self.assertEqual(signal.read_text(), "changed")
        signal.unlink()
        self.peer.events.put({"changed": {"OTHER": {"Email": "e2"}, "A": {"Email": "e1"}}})
        time.sleep(.3)
        self.assertFalse(signal.exists())
        self.peer.events.put({"changed": {"A": {"Email": "e2"}}})
        self.wait_file(signal)
        signal.unlink()
        self.peer.events.put({"changed": {"A": {"Email": "e2"}}})
        time.sleep(.3)
        self.assertFalse(signal.exists())
        self.lease.unlink()
        self.assertEqual(process.wait(timeout=5), 0)
        self.assertFalse((self.directory / "job-123.ready").exists())

    def test_missing_capability_falls_back(self):
        self.peer.unsupported = True
        process = self.launch()
        self.assertEqual(process.wait(timeout=5), 0)
        self.assertEqual((self.directory / "job-123.ready").read_text(), "unsupported")
        self.assertFalse(self.peer.connected.is_set())


if __name__ == "__main__":
    unittest.main()
