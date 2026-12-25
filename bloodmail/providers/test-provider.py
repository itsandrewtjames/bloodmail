#!/usr/bin/env python3
import base64
import email
import email.policy
import http.server
import json
import os
import pathlib
import ssl
import shutil
import subprocess
import tempfile
import threading
import unittest

ROOT = pathlib.Path(__file__).resolve().parent
PROGRAM = ROOT / "bloodmail-provider"
FAKE_HEY = (ROOT / "fake-hey.py").read_text()
FAKE_CURL = (ROOT / "fake-curl.py").read_text()


class JmapPeer(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, data):
        raw = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.server.calls.append((self.path, self.headers.get("Authorization")))
        if self.path.startswith("/blob/"):
            blob = self.path.split("/")[3]
            data = self.server.blobs.get(blob)
            if data is None:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if self.path != "/session":
            self.send_error(404)
            return
        self.reply({
            "username": "ada@example.test",
            "apiUrl": self.server.api_url,
            "uploadUrl": self.server.upload_url,
            "downloadUrl": self.server.download_url,
            "capabilities": {"urn:ietf:params:jmap:core":{}, "urn:ietf:params:jmap:mail":{},
                             **({"urn:stalwart:jmap":{}} if getattr(self.server, "learns_junk", False) else {}),
                             **({} if getattr(self.server, "receive_only", False) else {"urn:ietf:params:jmap:submission":{}})},
            "accounts": {"acct":{"isReadOnly":getattr(self.server, "read_only", False),"accountCapabilities":{"urn:ietf:params:jmap:mail":{"emailQuerySortOptions":["receivedAt"]},
                         **({} if getattr(self.server, "receive_only", False) else {"urn:ietf:params:jmap:submission":{}})}}},
            "primaryAccounts": {"urn:ietf:params:jmap:mail": "acct", "urn:ietf:params:jmap:submission": "acct"},
        })

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path == "/upload/acct":
            self.server.uploads.append((raw, self.headers.get("Authorization"), self.headers.get("Content-Type")))
            self.reply({"accountId":"acct", "blobId":"blob1", "size":len(raw), "type":self.headers.get("Content-Type")})
            return
        request = json.loads(raw)
        self.server.calls.append((self.path, self.headers.get("Authorization"), request))
        method, args, tag = request["methodCalls"][0]
        if method == "Mailbox/get":
            data = {"list": [{"id": "in", "name": "Boîte de réception" if getattr(self.server, "localized", False) else "Inbox", "role": "inbox"},
                             {"id": "ar", "name": "Archivado" if getattr(self.server, "localized", False) else "Archive", "role": "archive"},
                             {"id": "tr", "name": "Trash", "role": "trash"},
                             {"id": "junk", "name": "Junk", "role": "junk"},
                             {"id": "dr", "name": "Drafts", "role": "drafts"},
                             {"id": "se", "name": "Sent", "role": "sent"}]}
            if hasattr(self.server, "boxes_override"):
                data["list"] = self.server.boxes_override
            if getattr(self.server, "folder_mode", False):
                data["list"].append({"id":"project", "parentId":"in", "name":"Projects"})
        elif method == "Email/query":
            if getattr(self.server, "folder_mode", False) and args.get("filter", {}).get("inMailbox") == "project":
                data = {"ids":["m1"] if args["position"] == 0 else [], "queryState":"folder-state"}
            elif getattr(self.server, "search_pages", False) and "filter" in args:
                pos = args["position"]
                data = {"ids":["m1"] if pos == 0 else ["m2"] if pos == 1 else [],
                        "queryState":"state2" if getattr(self.server, "search_change", False) and pos else "state1"}
            else:
                data = {"ids": ["m1", "m2"] if args["position"] == 0 else [],
                        "queryState": "state1"}
        elif method == "Email/get" and getattr(self.server, "draft_mode", False) and "blobId" in args["properties"] and "textBody" not in args["properties"]:
            ids = args["ids"]
            rows = [self.server.draft_records[i] for i in ids if i in self.server.draft_records]
            data = {"state":str(self.server.draft_version), "list":rows,
                    "notFound":[i for i in ids if i not in self.server.draft_records]}
        elif method == "Email/get" and "blobId" in args["properties"] and "textBody" not in args["properties"]:
            data = {"state":"state1", "list":[{"id":"draft1", "blobId":"blob1",
                    "mailboxIds":{"dr":True}, "keywords":{"$draft":True}}], "notFound":[]}
        elif method == "Email/set" and getattr(self.server, "draft_mode", False):
            state = str(self.server.draft_version)
            if "ifInState" in args and args["ifInState"] != state:
                self.reply({"methodResponses": [["error", {"type":"stateMismatch"}, tag]]})
                return
            if "destroy" in args:
                ids = args["destroy"]
                if getattr(self.server, "draft_change_before_destroy", False):
                    self.server.draft_version += 1
                    self.reply({"methodResponses": [["error", {"type":"stateMismatch"}, tag]]})
                    return
                for i in ids:
                    self.server.draft_records.pop(i, None)
                self.server.draft_version += 1
                data = {"destroyed":ids, "newState":str(self.server.draft_version)}
            else:
                self.server.draft_version += 1
                id = "draft" + str(self.server.draft_version)
                created = args["create"]["c"]
                self.server.draft_records[id] = {"id":id, "blobId":"blob" + str(self.server.draft_version),
                    "keywords":created["keywords"], "mailboxIds":created["mailboxIds"], "compose":created}
                data = {"created":{"c":{"id":id}}, "newState":str(self.server.draft_version)}
        elif method == "EmailSubmission/set" and getattr(self.server, "draft_mode", False):
            if getattr(self.server, "draft_send_fail", False):
                self.reply({"methodResponses":[["error", {"type":"serverFail"}, tag]]})
                return
            self.server.sent_record = self.server.draft_records[args["create"]["s"]["emailId"]]["compose"]
            data = {"created":{"s":{"id":"submission1"}}}
        elif method == "Email/get":
            if "attachments" in args["properties"] and "textBody" not in args["properties"]:
                data = {"list": [{"id":"m1", "attachments":self.server.parts}], "notFound":[]}
                self.reply({"methodResponses": [[method, data, tag]]})
                return
            if "textBody" not in args["properties"]:
                self.reply({"methodResponses": [[method, {"list": [self.server.state], "notFound": []}, tag]]})
                return
            data = {"list": [
                {"id": "m1", "threadId": "t1", "mailboxIds": {"in": True},
                 "keywords": {"$flagged": True}, "from": [{"name": "Ada", "email": "ada@example.org"}],
                 "subject": "Hello", "receivedAt": "2026-01-01T12:00:00Z",
                 "textBody": [{"partId": "p1"}], "bodyValues": {"p1": {"value": "Hi 雪"}}},
                {"id": "m2", "threadId": "t2", "mailboxIds": {"ar": True},
                 "keywords": {"$seen": True}, "from": [{"email": "b@example.org"}],
                 "subject": None, "receivedAt": "2026-01-02T12:00:00Z",
                 "textBody": [], "bodyValues": {}},
            ], "notFound": []}
            if getattr(self.server, "folder_mode", False):
                data["list"] = [row for row in data["list"] if row["id"] in args["ids"]]
                for row in data["list"]:
                    if row["id"] == "m1": row["mailboxIds"]["project"] = True
            if getattr(self.server, "unsubscribe", False):
                data["list"][0].update({"header:List-Unsubscribe:asRaw:all":[" <https://news.example.org/leave>", " <mailto:leave@example.org>"],
                                        "header:List-Unsubscribe-Post:asRaw:all":[" List-Unsubscribe=One-Click"]})
            if getattr(self.server, "reply_metadata", False):
                data["list"][0].update({
                    "to":[{"email":"to@example.org"}], "cc":[{"email":"cc@example.org"}],
                    "replyTo":[{"email":"reply@example.org"}, {"email":"team@example.org"}],
                    "messageId":["current@example.org"], "inReplyTo":["parent@example.org"],
                    "references":["first@example.org", "parent@example.org"]})
            if getattr(self.server, "attachment_flag", False):
                data["list"][0]["attachments"] = [{"partId":"p2", "type":"application/pdf", "name":"report.pdf"}]
            if getattr(self.server, "search_pages", False):
                data["list"] = [row for row in data["list"] if row["id"] in args["ids"]]
                for row in data["list"]:
                    if row["id"] == "m2": row["mailboxIds"] = {"tr":True}
            if getattr(self.server, "sync_draft", False):
                for i, row in enumerate(data["list"]):
                    row.update({"mailboxIds":{"dr":True}, "keywords":{"$draft":True}, "blobId":"blob" + str(i),
                        "to":[{"email":"to@example.org"}], "cc":[{"email":"cc@example.org"}],
                        "bcc":[{"email":"bcc@example.org"}], "attachments":[],
                        "bodyStructure":{"partId":"p1", "type":"text/plain"}})
                data["list"][1]["attachments"] = [{"partId":"file", "type":"application/octet-stream"}]
                if getattr(self.server, "rich_draft", False):
                    row = data["list"][0]
                    plain = {"partId":"p1", "type":"text/plain"}
                    html = {"partId":"h1", "type":"text/html"}
                    row.update(bodyStructure={"type":"multipart/alternative", "subParts":[plain, html]},
                               textBody=[plain], htmlBody=[html])
                    row["bodyValues"]["h1"] = {"value":"<div><h2>Hi</h2></div>",
                                               "isTruncated":getattr(self.server, "rich_truncated", False)}
            if self.server.html_body:
                data["list"][0]["htmlBody"] = [{"partId":"html"}]
                data["list"][0]["bodyValues"]["html"] = {"value":"<p>Hi &amp; 雪</p>"}
                data["list"][1]["htmlBody"] = [{"partId":"only-html"}]
                data["list"][1]["bodyValues"]["only-html"] = {"value":"<p>Only &amp; HTML</p>"}
        elif method == "Identity/get":
            data = {"list": [{"id": "ident", "email": "me@example.org", "name": "Me"}]}
        elif method == "Email/set":
            if "update" in args:
                state = self.server.state
                for key, value in args["update"]["m1"].items():
                    if key == "mailboxIds":
                        state[key] = value
                    else:
                        kind, member = key.split("/", 1)
                        member = member.replace("~1", "/").replace("~0", "~")
                        if value is None:
                            state[kind].pop(member, None)
                        else:
                            state[kind][member] = value
                data = {"updated": {"m1": None}}
            else:
                data = {"created": {"c": {"id": "draft1"}}}
        elif method == "EmailSubmission/set":
            data = {"created": {"s": {"id": "submission1"}}}
        else:
            self.send_error(400)
            return
        self.reply({"methodResponses": [[method, data, tag]]})




class ProviderTests(unittest.TestCase):
    def run_cli(self, args, env, data=None):
        return subprocess.run([str(PROGRAM), *args], input=data, text=True,
                              capture_output=True, env=env, timeout=45)

    def test_public_image_validates_destination_and_response(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            getent = root / "getent"
            getent.write_text("""#!/usr/bin/python3
import pathlib, sys
root = pathlib.Path(__file__).parent
assert sys.argv[1:] == ["ahostsv4", "news.example.org"]
(root / "dns").touch()
print("10.0.0.1 STREAM" if (root / "private").exists() else "8.8.8.8 STREAM")
""")
            curl = root / "curl"
            curl.write_text("""#!/usr/bin/python3
import json, os, pathlib, sys
root = pathlib.Path(__file__).parent
config = sys.stdin.read()
values = dict(line.split(" = ", 1) for line in config.splitlines() if " = " in line)
pathlib.Path(json.loads(values["output"])).write_bytes(b"synthetic raster")
(root / "request").write_text(json.dumps({"args":sys.argv[1:], "config":config, "env":dict(os.environ)}))
print("302\\nimage/png" if (root / "redirect").exists() else
      "200\\ntext/html" if (root / "html").exists() else "200\\nimage/png", end="")
""")
            getent.chmod(0o755)
            curl.chmod(0o755)
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"], BLOODMAIL_SECRET="private")
            output = root / "image"
            url = "https://news.example.org/image?token=private"
            for invalid in ["http://news.example.org/image", "https://127.0.0.1/image",
                            "https://news.example.org@evil.org/image", "https://news.example.org:443/image"]:
                result = self.run_cli(["public-image", str(output)], env, invalid)
                self.assertEqual(result.returncode, 2)
                self.assertFalse((root / "dns").exists())
            (root / "private").touch()
            result = self.run_cli(["public-image", str(output)], env, url)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((root / "request").exists())
            (root / "private").unlink()
            result = self.run_cli(["public-image", str(output)], env, url)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {"kind":"png"})
            request = json.loads((root / "request").read_text())
            self.assertIn("news.example.org:443:8.8.8.8", request["args"])
            self.assertIn("--max-filesize", request["args"])
            self.assertIn("--noproxy", request["args"])
            self.assertNotIn(url, request["args"])
            self.assertNotIn("BLOODMAIL_SECRET", request["env"])
            self.assertNotIn("--location", request["args"])
            result = self.run_cli(["public-image", str(output)], env, url)
            self.assertEqual(result.returncode, 2)
            output.unlink()
            for mode in ["redirect", "html"]:
                (root / mode).touch()
                result = self.run_cli(["public-image", str(output)], env, url)
                self.assertNotEqual(result.returncode, 0)
                output.unlink(missing_ok=True)
                (root / mode).unlink()

    def test_public_image_worker_decodes_only_approved_requests(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            providers, imap, data = root / "providers", root / "imap", root / "data"
            providers.mkdir()
            imap.mkdir()
            data.mkdir()
            worker = providers / "public-image-worker"
            shutil.copy(ROOT / worker.name, worker)
            shutil.copy(ROOT.parent / "imap" / "preview-image", imap / "preview-image")
            fake = providers / "bloodmail-provider"
            fake.write_text("""#!/usr/bin/python3
import pathlib, struct, sys, zlib
root = pathlib.Path(__file__).parent
url = sys.stdin.read()
with (root / "calls").open("a") as log: log.write(url + "\\n")
assert sys.argv[1] == "public-image"
def chunk(kind, data):
    return struct.pack(">I",len(data)) + kind + data + struct.pack(">I",zlib.crc32(kind+data))
png = b"\\x89PNG\\r\\n\\x1a\\n" + chunk(b"IHDR",struct.pack(">IIBBBBB",1,1,8,6,0,0,0))
png += chunk(b"IDAT",zlib.compress(b"\\x00\\xff\\x00\\x00\\xff")) + chunk(b"IEND",b"")
pathlib.Path(sys.argv[2]).write_bytes(png)
print('{"kind":"png"}')
""")
            fake.chmod(0o755)
            env = dict(os.environ, BLOODMAIL_DIR=str(data))
            request = data / "remote-1.request"
            request.write_text(json.dumps({"urls":["https://news.example.org/image"]}))
            (data / "remote-1.cancel").touch()
            subprocess.run([str(worker), "1"], env=env, check=True, timeout=30)
            self.assertFalse((providers / "calls").exists())
            self.assertFalse((data / "remote-1.0.rgba").exists())
            (data / "remote-1.ready").unlink()
            (data / "remote-2.request").write_text(json.dumps({"urls":["https://news.example.org/image"]}))
            subprocess.run([str(worker), "2"], env=env, check=True, timeout=30)
            self.assertEqual((providers / "calls").read_text().splitlines(), ["https://news.example.org/image"])
            self.assertEqual(json.loads((data / "remote-2.0.json").read_text()), {"width":1,"height":1})
            self.assertEqual((data / "remote-2.0.rgba").read_bytes(), bytes([255, 0, 0, 255]))

            import base64, struct, zlib
            def chunk(name, payload):
                return struct.pack(">I",len(payload))+name+payload+struct.pack(">I",zlib.crc32(name+payload))
            png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR",struct.pack(">IIBBBBB",1,1,8,6,0,0,0))
            png += chunk(b"IDAT",zlib.compress(b"\x00\xff\x00\x00\xff")) + chunk(b"IEND",b"")
            for index, src in enumerate(("data:image/png;base64,"+base64.b64encode(png).decode(),
                                         "data:image/png;base64,ZmFrZQ==", "data:image/svg+xml;base64,ZmFrZQ=="), 3):
                (data / f"remote-{index}.request").write_text(json.dumps({"urls":[src]}))
                subprocess.run([str(worker), str(index)], env=env, check=True, timeout=30)
                self.assertEqual((data / f"remote-{index}.0.rgba").exists(), index==3)
            self.assertEqual((providers / "calls").read_text().splitlines(), ["https://news.example.org/image"])

    def test_unsubscribe_pins_public_dns_and_refuses_redirects(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            getent = root / "getent"
            getent.write_text("""#!/usr/bin/python3
import pathlib, sys
root = pathlib.Path(__file__).parent
assert sys.argv[1:] == ["ahostsv4", "news.example.org"]
assert "BLOODMAIL_SECRET" not in __import__("os").environ
(root / "dns").touch()
print("127.0.0.1 STREAM" if (root / "private").exists() else "8.8.8.8 STREAM")
if (root / "mixed").exists(): print("10.0.0.1 STREAM")
""")
            curl = root / "curl"
            curl.write_text("""#!/usr/bin/python3
import json, os, pathlib, sys
root = pathlib.Path(__file__).parent
config = sys.stdin.read()
(root / "request").write_text(json.dumps({"args":sys.argv[1:], "config":config, "env":dict(os.environ)}))
print("302" if (root / "redirect").exists() else "204", end="")
""")
            getent.chmod(0o755)
            curl.chmod(0o755)
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"], BLOODMAIL_SECRET="not-for-network")
            url = "https://news.example.org/leave?token=private"
            for invalid in ["http://news.example.org/leave", "https://127.0.0.1/leave",
                            "https://news.example.org@evil.org/leave", "https://news.example.org:443/leave",
                            "https://news.example.org/leave\n"]:
                result = self.run_cli(["unsubscribe"], env, invalid)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertFalse((root / "dns").exists())
                self.assertFalse((root / "request").exists())
            for mode in ["private", "mixed"]:
                (root / mode).touch()
                result = self.run_cli(["unsubscribe"], env, url)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse((root / "request").exists())
                (root / mode).unlink()
            result = self.run_cli(["unsubscribe"], env, url)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {"accepted":True})
            request = json.loads((root / "request").read_text())
            self.assertIn("--globoff", request["args"])
            self.assertIn("--noproxy", request["args"])
            self.assertIn("news.example.org:443:8.8.8.8", request["args"])
            self.assertNotIn(url, request["args"])
            self.assertIn("List-Unsubscribe=One-Click", request["config"])
            self.assertIn(url, request["config"])
            self.assertNotIn("BLOODMAIL_SECRET", request["env"])
            self.assertFalse(any("Authorization" in arg or "Cookie" in arg for arg in request["args"]))
            (root / "redirect").touch()
            result = self.run_cli(["unsubscribe"], env, url)
            self.assertEqual(result.returncode, 6, result.stderr)
            self.assertEqual(result.stdout, "")

    def test_jmap_over_verified_tls(self):
        with tempfile.TemporaryDirectory() as tmp:
            cert = pathlib.Path(tmp) / "cert.pem"
            key = pathlib.Path(tmp) / "key.pem"
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                            "-keyout", str(key), "-out", str(cert), "-days", "1",
                            "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), JmapPeer)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            server.socket = context.wrap_socket(server.socket, server_side=True)
            server.calls = []
            server.uploads = []
            server.state = {"id":"m1", "mailboxIds":{"in":True}, "keywords":{}}
            server.html_body = False
            server.api_url = f"https://localhost:{server.server_port}/api"
            server.upload_url = f"https://localhost:{server.server_port}/upload/{{accountId}}"
            server.download_url = f"https://localhost:{server.server_port}/blob/{{accountId}}/{{blobId}}/{{name}}?type={{type}}"
            calendar = (b"BEGIN:VCALENDAR\r\nMETHOD:REQUEST\r\nBEGIN:VEVENT\r\nUID:test-1\r\n"
                        b"SUMMARY:Project review\r\nDTSTART:20261228T140000Z\r\n"
                        b"DTEND:20261228T150000Z\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
            server.blobs = {"blob-a":b"\x00\xffbinary\n", "blob-cal":calendar}
            server.parts = [
                {"partId":"p2", "blobId":"blob-a", "name":"report.bin", "type":"application/octet-stream", "size":9},
                {"partId":"p3", "blobId":"blob-cal", "name":"meeting.ics", "type":"text/calendar", "size":len(calendar)},
            ]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                env = dict(os.environ, BLOODMAIL_JMAP_URL=server.api_url.replace("/api", "/session"),
                           BLOODMAIL_JMAP_TOKEN="synthetic-token", CURL_CA_BUNDLE=str(cert),
                           NO_PROXY="localhost,127.0.0.1")
                result = self.run_cli(["jmap", "sync"], env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), {"messages": [
                    {"id":"m1","sender":"Ada <ada@example.org>","subject":"Hello","body":"Hi 雪",
                     "date":"2026-01-01T12:00:00Z","unread":True,"starred":True,"folder":"Inbox","thread":"t1"},
                    {"id":"m2","sender":"b@example.org","subject":"","body":"",
                     "date":"2026-01-02T12:00:00Z","unread":False,"starred":False,"folder":"Archive","thread":"t2"},
                ]})
                self.assertTrue(all(call[1] == "Bearer synthetic-token" for call in server.calls))
                self.assertTrue(any(call[0] == "/api" for call in server.calls))
                server.calls.clear()
                basic = base64.b64encode(b"ada:synthetic").decode()
                basic_env = dict(env, BLOODMAIL_JMAP_AUTH="basic", BLOODMAIL_JMAP_TOKEN=basic,
                                 BLOODMAIL_JMAP_ACCOUNT="acct")
                result = self.run_cli(["jmap", "sync"], basic_env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(all(call[1] == "Basic " + basic for call in server.calls))
                server.calls.clear()
                result = self.run_cli(["jmap", "sync"], dict(basic_env, BLOODMAIL_JMAP_ACCOUNT="other"))
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(any(len(call) == 3 for call in server.calls))
                server.calls.clear()
                result = self.run_cli(["jmap", "sync"], dict(basic_env, BLOODMAIL_JMAP_SESSION_USER="different"))
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(any(len(call) == 3 for call in server.calls))
                server.receive_only = True
                result = self.run_cli(["jmap", "sync"], env)
                self.assertEqual(result.returncode, 0, result.stderr)
                server.calls.clear()
                result = self.run_cli(["jmap", "send"], env, json.dumps({"recipient":"a@example.org","body":"Hello"}))
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(any(len(call) == 3 for call in server.calls))
                server.receive_only = False
                server.attachment_flag = True
                result = self.run_cli(["jmap", "sync"], env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(json.loads(result.stdout)["messages"][0]["hasAttachments"])
                server.attachment_flag = False
                server.folder_mode = True
                result = self.run_cli(["jmap", "mailboxes"], env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)["mailboxes"][-1],
                                 {"id":"project", "parentId":"in", "name":"Projects", "folder":"JMAP folder project", "kind":"folder"})
                server.folder_mode = False
                server.read_only = True
                result = self.run_cli(["jmap", "mailboxes"], env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(json.loads(result.stdout)["readOnly"])
                server.calls.clear()
                for op in ["read", "star", "archive", "trash"]:
                    result = self.run_cli(["jmap", "action", op, "m1"], env)
                    self.assertNotEqual(result.returncode, 0)
                self.assertFalse(any(len(call) == 3 for call in server.calls))
                server.read_only = False
                server.boxes_override = [
                    {"id":"in","name":"Inbox","role":"inbox"},
                    {"id":"nested","name":"Archive","parentId":"in"},
                    {"id":"ar","name":"All Mail"},
                ]
                result = self.run_cli(["jmap", "mailboxes"], env)
                self.assertEqual(result.returncode, 0, result.stderr)
                boxes = {b["id"]:b for b in json.loads(result.stdout)["mailboxes"]}
                self.assertEqual(boxes["ar"]["folder"], "Archive")
                self.assertEqual(boxes["nested"]["kind"], "folder")
                server.calls.clear()
                result = self.run_cli(["jmap", "action", "trash", "m1"], env)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(any(len(call) == 3 and call[2]["methodCalls"][0][0] == "Email/set"
                                     for call in server.calls))
                del server.boxes_override
                server.folder_mode = True
                server.calls.clear()
                result = self.run_cli(["jmap", "sync-box", "project"], env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual([(m["id"],m["folder"]) for m in json.loads(result.stdout)["messages"]],
                                 [("m1", "JMAP folder project")])
                queries = [c[2]["methodCalls"][0][1] for c in server.calls if len(c) == 3 and c[2]["methodCalls"][0][0] == "Email/query"]
                self.assertEqual([q["position"] for q in queries], [0, 1])
                self.assertTrue(all(q["filter"] == {"inMailbox":"project"} for q in queries))
                server.calls.clear()
                self.assertNotEqual(self.run_cli(["jmap", "sync-box", "missing"], env).returncode, 0)
                self.assertFalse(any(len(c) == 3 and c[2]["methodCalls"][0][0] == "Email/query" for c in server.calls))
                server.folder_mode = False
                server.localized = True
                result = self.run_cli(["jmap", "sync"], env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual([m["folder"] for m in json.loads(result.stdout)["messages"]], ["Inbox", "Archive"])
                server.localized = False
                server.unsubscribe = True
                result = self.run_cli(["jmap", "sync"], env)
                self.assertEqual(result.returncode, 0, result.stderr)
                first = json.loads(result.stdout)["messages"][0]
                self.assertEqual(first["listUnsubscribe"], "<https://news.example.org/leave>, <mailto:leave@example.org>")
                self.assertEqual(first["listUnsubscribePost"], "List-Unsubscribe=One-Click")
                server.unsubscribe = False
                server.reply_metadata = True
                result = self.run_cli(["jmap", "sync"], env)
                self.assertEqual(result.returncode, 0, result.stderr)
                first = json.loads(result.stdout)["messages"][0]
                self.assertEqual([first[k] for k in ("recipient","cc","replyTo","messageId","inReplyTo","references")],
                                 ["to@example.org","cc@example.org","reply@example.org, team@example.org",
                                  "<current@example.org>","<parent@example.org>","<first@example.org> <parent@example.org>"])
                server.reply_metadata = False
                server.html_body = True
                result = self.run_cli(["jmap", "sync"], env)
                self.assertEqual(result.returncode, 0, result.stderr)
                messages = json.loads(result.stdout)["messages"]
                self.assertEqual((messages[0]["body"], messages[0]["html"]), ("Hi 雪", "<p>Hi &amp; 雪</p>"))
                self.assertEqual((messages[1]["body"], messages[1]["html"]), ("Only & HTML", "<p>Only &amp; HTML</p>"))
                server.html_body = False
                result = self.run_cli(["jmap", "parts", "m1"], env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), {"attachments":[
                    {"part":"p2","name":"report.bin","contentType":"application/octet-stream","size":9},
                    {"part":"p3","name":"meeting.ics","contentType":"text/calendar","size":len(calendar)},
                ]})
                server.parts.append({"partId":"p4", "blobId":"blob-a", "name":"logo.png", "type":"image/png",
                                     "size":9, "disposition":"inline", "cid":"<Logo@example>"})
                result = self.run_cli(["jmap", "parts", "m1"], env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)["attachments"][-1],
                                 {"part":"p4", "name":"logo.png", "contentType":"image/png", "size":9, "contentId":"Logo@example"})
                server.parts.pop()
                destination = pathlib.Path(tmp) / "saved.bin"
                result = self.run_cli(["jmap", "attachment", "m1", "p2", str(destination)], env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), {"ok":True})
                self.assertEqual(destination.read_bytes(), server.blobs["blob-a"])
                self.assertEqual(destination.stat().st_mode & 0o777, 0o600)
                self.assertNotEqual(self.run_cli(["jmap", "attachment", "m1", "p2", str(destination)], env).returncode, 0)
                self.assertEqual(destination.read_bytes(), server.blobs["blob-a"])
                large = b"x" * (16 * 1024 * 1024 + 1)
                server.blobs["blob-large"] = large
                server.parts.append({"partId":"p-large", "blobId":"blob-large", "name":"large.bin",
                                     "type":"application/octet-stream", "size":len(large)})
                large_path = pathlib.Path(tmp) / "large.bin"
                result = self.run_cli(["jmap", "attachment", "m1", "p-large", str(large_path)], env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(large_path.read_bytes(), large)
                server.parts[-1]["size"] = 32 * 1024 * 1024 + 1
                server.calls.clear()
                rejected_path = pathlib.Path(tmp) / "rejected.bin"
                self.assertNotEqual(self.run_cli(["jmap", "attachment", "m1", "p-large", str(rejected_path)], env).returncode, 0)
                self.assertFalse(rejected_path.exists())
                self.assertFalse(any(isinstance(call, tuple) and call[0].startswith("/blob/") for call in server.calls))
                server.parts.pop()
                del server.blobs["blob-large"]
                result = self.run_cli(["jmap", "invitation", "m1"], env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)["events"][0]["summary"], "Project review")
                server.download_url = "https://evil.example/blob/{accountId}/{blobId}"
                server.calls.clear()
                self.assertNotEqual(self.run_cli(["jmap", "parts", "m1"], env).returncode, 0)
                self.assertEqual(len(server.calls), 1)
                server.download_url = f"https://localhost:{server.server_port}/blob/{{accountId}}/{{blobId}}/{{name}}?type={{type}}"
                server.calls.clear()
                payload = {"recipient":"a@example.org", "cc":"b@example.org", "bcc":"c@example.org",
                           "subject":"Hello", "body":"Hello 雪"}
                result = self.run_cli(["jmap", "send"], env, json.dumps(payload))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), {"accepted": True})
                calls = [call[2]["methodCalls"][0] for call in server.calls if len(call) == 3]
                self.assertEqual([call[0] for call in calls],
                                 ["Mailbox/get", "Identity/get", "Email/set", "Email/get", "EmailSubmission/set"])
                draft = calls[2][1]["create"]["c"]
                self.assertEqual(draft["mailboxIds"], {"dr": True})
                self.assertEqual(draft["keywords"], {"$draft": True})
                self.assertEqual(draft["from"][0]["email"], "me@example.org")
                self.assertEqual(draft["to"][0]["email"], "a@example.org")
                self.assertEqual(draft["cc"][0]["email"], "b@example.org")
                self.assertEqual(draft["bcc"][0]["email"], "c@example.org")
                self.assertEqual(draft["bodyValues"]["body"]["value"], "Hello 雪")
                self.assertEqual(draft["textBody"], [{"partId":"body", "type":"text/plain"}])
                self.assertNotIn("htmlBody", draft)
                submission = calls[4][1]
                self.assertEqual(submission["create"]["s"], {"emailId":"draft1", "identityId":"ident"})
                self.assertEqual(submission["onSuccessUpdateEmail"]["#s"],
                                 {"keywords/$draft":None, "mailboxIds/dr":None, "mailboxIds/se":True})
                attachment = pathlib.Path(tmp) / "report.bin"
                attachment.write_bytes(b"binary\x00\xff\n")
                server.calls.clear()
                html = '<p>Hello <strong>雪 &amp; friends</strong></p>'
                result = self.run_cli(["jmap", "send"], env,
                                      json.dumps(dict(payload, htmlBody=html, attachments=[str(attachment)])))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(server.uploads, [(b"binary\x00\xff\n", "Bearer synthetic-token", "application/octet-stream")])
                created = [call[2]["methodCalls"][0] for call in server.calls if len(call) == 3
                           and call[2]["methodCalls"][0][0] == "Email/set"][0][1]["create"]["c"]
                self.assertEqual(created["attachments"], [{"blobId":"blob1","type":"application/octet-stream",
                                                          "name":"report.bin","disposition":"attachment"}])
                self.assertEqual(created["textBody"], [{"partId":"body", "type":"text/plain"}])
                self.assertEqual(created["htmlBody"], [{"partId":"html", "type":"text/html"}])
                self.assertEqual(created["bodyValues"], {"body":{"value":"Hello 雪"}, "html":{"value":html}})
                text_file = pathlib.Path(tmp) / "note.txt"
                text_file.write_text("hello 雪")
                result = self.run_cli(["jmap", "send"], env, json.dumps(dict(payload, attachments=[str(text_file)])))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(server.uploads[-1], ("hello 雪".encode(), "Bearer synthetic-token", "text/plain"))
                large = pathlib.Path(tmp) / "large.bin"
                large.write_bytes(b"x" * (2 * 1024 * 1024 + 1))
                before = len(server.uploads)
                result = self.run_cli(["jmap", "send"], env, json.dumps(
                    dict(payload, attachments=[str(large)] + [str(attachment)] * 10)))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(len(server.uploads), before + 11)
                self.assertEqual(server.uploads[before][0], large.read_bytes())
                before = len(server.uploads)
                result = self.run_cli(["jmap", "send"], env, json.dumps(
                    dict(payload, attachments=[str(attachment)] * 33)))
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(len(server.uploads), before)
                server.calls.clear()
                server.upload_url = "https://evil.example/upload/{accountId}"
                result = self.run_cli(["jmap", "send"], env, json.dumps(dict(payload, attachments=[str(attachment)])))
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(len(server.uploads), before)
                self.assertFalse(any(len(call) == 3 and call[2]["methodCalls"][0][0] == "Email/set"
                                     for call in server.calls))
                server.calls.clear()
                unsupported = self.run_cli(["jmap", "action", "spam", "m1"], env)
                self.assertNotEqual(unsupported.returncode, 0)
                self.assertIn("cannot learn from Junk", unsupported.stderr)
                self.assertFalse(any(len(call) == 3 for call in server.calls))
                server.learns_junk = True
                for action, expected in [
                    ("read", {"id":"m1", "mailboxIds":{"in":True}, "keywords":{"$seen":True}}),
                    ("unread", {"id":"m1", "mailboxIds":{"in":True}, "keywords":{}}),
                    ("star", {"id":"m1", "mailboxIds":{"in":True}, "keywords":{"$flagged":True}}),
                    ("unstar", {"id":"m1", "mailboxIds":{"in":True}, "keywords":{}}),
                    ("archive", {"id":"m1", "mailboxIds":{"ar":True}, "keywords":{}}),
                    ("restore", {"id":"m1", "mailboxIds":{"in":True}, "keywords":{}}),
                    ("trash", {"id":"m1", "mailboxIds":{"tr":True}, "keywords":{}}),
                    ("restore", {"id":"m1", "mailboxIds":{"in":True}, "keywords":{}}),
                    ("spam", {"id":"m1", "mailboxIds":{"junk":True}, "keywords":{"$junk":True}}),
                    ("unspam", {"id":"m1", "mailboxIds":{"in":True}, "keywords":{"$notjunk":True}}),
                ]:
                    result = self.run_cli(["jmap", "action", action, "m1"], env)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(json.loads(result.stdout), {"applied":True})
                    self.assertEqual(server.state, expected)
                    server.calls.clear()
                    result = self.run_cli(["jmap", "action", action, "m1"], env)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertFalse(any(len(call) == 3 and call[2]["methodCalls"][0][0] == "Email/set"
                                         for call in server.calls))
                server.upload_url = f"https://localhost:{server.server_port}/upload/{{accountId}}"
                server.search_pages = True
                server.calls.clear()
                result = self.run_cli(["jmap", "search", 'invoice "雪"'], env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual([row["id"] for row in json.loads(result.stdout)["messages"]], ["m1"])
                queries = [call[2]["methodCalls"][0][1] for call in server.calls if len(call) == 3
                           and call[2]["methodCalls"][0][0] == "Email/query"]
                self.assertEqual([q["position"] for q in queries], [0, 1, 2])
                self.assertEqual(queries[0]["filter"], {"operator":"AND","conditions":[
                    {"text":'invoice "雪"'}, {"inMailboxOtherThan":["tr", "junk"]}]})
                server.search_change = True
                result = self.run_cli(["jmap", "search", "invoice"], env)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")
                server.search_change = False
                server.search_pages = False
                server.sync_draft = True
                result = self.run_cli(["jmap", "sync"], env)
                self.assertEqual(result.returncode, 0, result.stderr)
                rows = json.loads(result.stdout)["messages"]
                self.assertEqual(rows[0]["draftId"], "m1~blob0")
                self.assertNotIn("draftUnsafe", rows[0])
                self.assertEqual((rows[0]["recipient"], rows[0]["cc"], rows[0]["bcc"]),
                                 ("to@example.org", "cc@example.org", "bcc@example.org"))
                self.assertTrue(rows[1]["draftUnsafe"])
                server.rich_draft = True
                result = self.run_cli(["jmap", "sync"], env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(json.loads(result.stdout)["messages"][0]["draftRichCandidate"])
                server.rich_truncated = True
                result = self.run_cli(["jmap", "sync"], env)
                self.assertNotEqual(result.returncode, 0)
                server.rich_draft = False
                server.rich_truncated = False
                server.sync_draft = False
                server.draft_mode = True
                server.draft_records = {}
                server.draft_version = 0
                initial = {"recipient":"", "subject":"Draft", "body":"First"}
                result = self.run_cli(["jmap", "draft"], env, json.dumps(initial))
                self.assertEqual(result.returncode, 0, result.stderr)
                first = json.loads(result.stdout)["id"]
                first_id = first.split("~")[0]
                self.assertIn(first_id, server.draft_records)
                self.assertEqual(server.draft_records[first_id]["compose"]["to"], [])
                updated = dict(payload, draftId=first, body="Revised", htmlBody="<p>Revised</p>",
                               attachments=[str(attachment)])
                result = self.run_cli(["jmap", "draft"], env, json.dumps(updated))
                self.assertEqual(result.returncode, 0, result.stderr)
                second = json.loads(result.stdout)["id"]
                second_id = second.split("~")[0]
                self.assertNotIn(first_id, server.draft_records)
                self.assertEqual(server.draft_records[second_id]["compose"]["bcc"], [{"name":None, "email":"c@example.org"}])
                server.calls.clear()
                stale = second_id + "~other-blob"
                result = self.run_cli(["jmap", "draft-send", stale], env, json.dumps(payload))
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(any(len(call) == 3 and call[2]["methodCalls"][0][0] == "Email/set"
                                     for call in server.calls))
                server.draft_send_fail = True
                result = self.run_cli(["jmap", "draft-send", second], env, json.dumps(dict(payload, body="Reviewed")))
                self.assertEqual(result.returncode, 6, result.stderr)
                self.assertIn(second_id, server.draft_records)
                server.draft_send_fail = False
                server.draft_change_before_destroy = True
                result = self.run_cli(["jmap", "draft-send", second], env, json.dumps(dict(payload, body="Reviewed")))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), {"accepted":True, "warning":"older-copy"})
                self.assertEqual(server.sent_record["bodyValues"]["body"]["value"], "Reviewed")
                self.assertIn(second_id, server.draft_records)
                server.draft_change_before_destroy = False
                image = {"cid":"sig1@bloodmail", "mimeType":"image/png", "data":"iVBORw0KGgo="}
                signed = dict(payload, htmlBody='<p>Signed<img src="cid:sig1@bloodmail"></p>', inlineImages=[image])
                result = self.run_cli(["jmap", "send"], env, json.dumps(signed))
                self.assertEqual(result.returncode, 0, result.stderr)
                part = server.sent_record["attachments"][-1]
                self.assertEqual(part, {"blobId":"blob1", "type":"image/png", "disposition":"inline", "cid":"sig1@bloodmail"})
                self.assertEqual(server.uploads[-1][0], base64.b64decode(image["data"]))
                server.draft_change_before_destroy = True
                result = self.run_cli(["jmap", "draft"], env, json.dumps(dict(updated, draftId=second)))
                self.assertEqual(result.returncode, 0, result.stderr)
                receipt = json.loads(result.stdout)
                self.assertEqual(receipt["warning"], "older-copy")
                self.assertIn(second_id, server.draft_records)
                self.assertIn(receipt["id"].split("~")[0], server.draft_records)
                server.calls.clear()
                server.api_url = "https://evil.example/api"
                result = self.run_cli(["jmap", "sync"], env)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(len(server.calls), 1)
            finally:
                server.shutdown()
                server.server_close()
                thread.join()

    def test_graph_inbound_parts_and_html(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            curl = root / "curl"
            curl.write_text(FAKE_CURL)
            curl.chmod(0o755)
            calendar = (b"BEGIN:VCALENDAR\r\nMETHOD:REQUEST\r\nBEGIN:VEVENT\r\nUID:test-1\r\n"
                        b"SUMMARY:Project review\r\nDTSTART:20261228T140000Z\r\n"
                        b"DTEND:20261228T150000Z\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
            (root / "calendar.ics").write_bytes(calendar)
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"], BLOODMAIL_GRAPH_TOKEN="synthetic-token")
            result = self.run_cli(["graph", "parts", "m1"], env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {"attachments":[
                {"part":"a1","name":"report.bin","contentType":"application/octet-stream","size":9},
                {"part":"cal","name":"meeting.ics","contentType":"text/calendar","size":len(calendar)},
                {"part":"item","name":"item","contentType":"message/rfc822","size":10},
            ]})
            (root / "inline-cid").touch()
            result = self.run_cli(["graph", "parts", "m1"], env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["attachments"][-1]["contentId"], "Logo@example")
            (root / "inline-cid").unlink()
            destination = root / "saved.bin"
            result = self.run_cli(["graph", "attachment", "m1", "a1", str(destination)], env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {"ok":True})
            self.assertEqual(destination.read_bytes(), b"\x00\xffbinary\n")
            self.assertEqual(destination.stat().st_mode & 0o777, 0o600)
            link = root / "link"
            link.symlink_to(root, target_is_directory=True)
            for path in (destination, link / "new.bin", root / ".." / "outside.bin"):
                self.assertNotEqual(self.run_cli(["graph", "attachment", "m1", "a1", str(path)], env).returncode, 0)
            self.assertFalse((root / "new.bin").exists())
            self.assertEqual(destination.read_bytes(), b"\x00\xffbinary\n")
            missing = root / "missing.bin"
            self.assertNotEqual(self.run_cli(["graph", "attachment", "m1", "unknown", str(missing)], env).returncode, 0)
            self.assertFalse(missing.exists())
            result = self.run_cli(["graph", "invitation", "m1"], env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["events"][0]["summary"], "Project review")
            (root / "evil-parts").touch()
            self.assertNotEqual(self.run_cli(["graph", "parts", "m1"], env).returncode, 0)
            calls = [json.loads(line) for line in (root / "calls.jsonl").read_text().splitlines()]
            self.assertFalse(any("evil.example" in call["url"] for call in calls))
            (root / "html-body").touch()
            result = self.run_cli(["graph", "sync"], env)
            self.assertEqual(result.returncode, 0, result.stderr)
            message = json.loads(result.stdout)["messages"][0]
            self.assertEqual(message["html"], "<p>Hello &amp; 雪</p><script>bad()</script>")
            self.assertEqual(message["body"], "Hello & 雪")

    def test_graph_sync_send_and_refusals(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            curl = root / "curl"
            curl.write_text(FAKE_CURL)
            curl.chmod(0o755)
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"], BLOODMAIL_GRAPH_TOKEN="synthetic-token")
            result = self.run_cli(["graph", "sync"], env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {"messages": [
                {"id":"m1","sender":"Ada <ada@example.org>","subject":"Hello","body":"Hi 雪",
                 "date":"2026-01-01T12:00:00Z","unread":True,"starred":True,"folder":"Inbox","thread":"t1"}
            ]})
            calls_path = root / "calls.jsonl"
            calls = [json.loads(line) for line in calls_path.read_text().splitlines()]
            self.assertTrue(calls)
            self.assertTrue(all(not c["leaked"] for c in calls))
            self.assertTrue(all("Authorization: Bearer synthetic-token" in c["headers"] for c in calls))
            (root / "attachment-flag").touch()
            result = self.run_cli(["graph", "sync"], env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(json.loads(result.stdout)["messages"][0]["hasAttachments"])
            (root / "attachment-flag").unlink()
            (root / "localized").touch()
            result = self.run_cli(["graph", "sync"], env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["messages"][0]["folder"], "Inbox")
            (root / "localized").unlink()
            (root / "unsubscribe").touch()
            result = self.run_cli(["graph", "sync"], env)
            self.assertEqual(result.returncode, 0, result.stderr)
            first = json.loads(result.stdout)["messages"][0]
            self.assertEqual(first["listUnsubscribe"], "<https://news.example.org/leave>, <mailto:leave@example.org>")
            self.assertEqual(first["listUnsubscribePost"], "List-Unsubscribe=One-Click")
            (root / "unsubscribe").unlink()
            (root / "reply-metadata").touch()
            result = self.run_cli(["graph", "sync"], env)
            self.assertEqual(result.returncode, 0, result.stderr)
            first = json.loads(result.stdout)["messages"][0]
            self.assertEqual([first[k] for k in ("recipient","cc","replyTo","messageId","inReplyTo","references")],
                             ["to@example.org","cc@example.org","reply@example.org, team@example.org",
                              "<current@example.org>","<parent@example.org>","<first@example.org> <parent@example.org>"])
            (root / "reply-metadata").unlink()
            calls_path.unlink()
            payload = {"recipient":"a@example.org","cc":"b@example.org","bcc":"c@example.org",
                       "subject":"Hello","body":"Line 1\nLine 2"}
            result = self.run_cli(["graph", "send"], env, json.dumps(payload))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {"accepted": True})
            calls = [json.loads(line) for line in calls_path.read_text().splitlines()]
            self.assertEqual(len(calls), 2)
            self.assertIn("Content-Type: text/plain", calls[1]["headers"])
            message = email.message_from_bytes(base64.b64decode(calls[1]["body"]), policy=email.policy.default)
            self.assertEqual(str(message["To"]), "a@example.org")
            self.assertEqual(str(message["Cc"]), "b@example.org")
            self.assertEqual(str(message["Bcc"]), "c@example.org")
            self.assertEqual(message.get_body().get_content().strip(), "Line 1\r\nLine 2")
            attachment = root / "report.bin"
            attachment.write_bytes(b"binary\x00\xff")
            html = '<p>Hello <strong>雪 &amp; friends</strong></p>'
            calls_path.unlink()
            result = self.run_cli(["graph", "send"], env,
                                  json.dumps(dict(payload, htmlBody=html, attachments=[str(attachment)])))
            self.assertEqual(result.returncode, 0, result.stderr)
            calls = [json.loads(line) for line in calls_path.read_text().splitlines()]
            self.assertEqual(len(calls), 2)
            message = email.message_from_bytes(base64.b64decode(calls[1]["body"]), policy=email.policy.default)
            self.assertEqual(message.get_body(preferencelist=("html",)).get_content().strip(), html)
            self.assertEqual(list(message.iter_attachments())[0].get_payload(decode=True), attachment.read_bytes())
            calls_path.unlink()
            (root / "reject").touch()
            result = self.run_cli(["graph", "send"], env, json.dumps(payload))
            self.assertEqual(result.returncode, 6)
            self.assertEqual(len(calls_path.read_text().splitlines()), 2)
            calls_path.unlink()
            result = self.run_cli(["graph", "send"], env, json.dumps(dict(payload, recipient="bad\r\nBcc: x@y")))
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(calls_path.exists())
            (root / "evil").touch()
            result = self.run_cli(["graph", "sync"], env)
            self.assertNotEqual(result.returncode, 0)
            calls = [json.loads(line) for line in calls_path.read_text().splitlines()]
            self.assertTrue(all(c["url"].startswith("https://graph.microsoft.com/") for c in calls))

    def test_hey_profile_binding_refuses_a_different_active_account(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            hey = root / "hey"
            hey.write_text(FAKE_HEY)
            hey.chmod(0o755)
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"],
                       BLOODMAIL_HEY_ACCOUNT="OWNER@example.org")
            result = self.run_cli(["hey", "profile"], env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {"email":"owner@example.org"})
            self.assertEqual(self.run_cli(["hey", "sync-box", "label:71"], env).returncode, 0)
            calls = root / "hey-calls.jsonl"
            calls.unlink()
            (root / "hey-other-account").touch()
            for command in (["hey", "mailboxes"], ["hey", "sync"], ["hey", "action", "trash", "12:34"],
                            ["hey", "send"]):
                result = self.run_cli(command, env, json.dumps({"recipient":"to@example.org"}))
                self.assertEqual(result.returncode, 4, result.stderr)
            self.assertEqual([json.loads(line)["args"] for line in calls.read_text().splitlines()],
                             [["accounts", "list", "--json"]] * 4)
            calls.unlink()
            for action, message_id in [("star", "12:34"), ("archive", "12:34"), ("unspam", "12:34"),
                                       ("read", "12:bad"), ("trash", "12:34:56")]:
                self.assertEqual(self.run_cli(["hey", "action", action, message_id], env).returncode, 2)
            self.assertFalse(calls.exists())
            result = self.run_cli(["hey", "profile"], env)
            self.assertEqual(json.loads(result.stdout), {"email":"other@example.org"})

    def test_hey_official_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            hey = root / "hey"
            hey.write_text(FAKE_HEY)
            hey.chmod(0o755)
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"],
                       BLOODMAIL_GRAPH_TOKEN="must-not-reach-hey")
            result = self.run_cli(["hey", "sync"], env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {"messages": [
                {"id":"12:34","sender":"Ada <ada@example.org>","subject":"Hello",
                 "body":"First\n\n---\n\nSecond","date":"2026-01-01",
                 "unread":True,"starred":False,"folder":"Inbox","thread":"34"}
            ]})
            (root / "hey-attachment").touch()
            result = self.run_cli(["hey", "sync"], env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(json.loads(result.stdout)["messages"][0]["hasAttachments"])
            (root / "hey-attachment").unlink()
            calls_path = root / "hey-calls.jsonl"
            calls = [json.loads(line) for line in calls_path.read_text().splitlines()]
            self.assertTrue(all(not call["leaked"] for call in calls))
            self.assertTrue(any(call["args"] == ["box","imbox","--json","--page","2"] for call in calls))
            calls_path.unlink()
            for action, expected in [("read", ["seen", "12", "--json"]),
                                     ("unread", ["unseen", "12", "--json"]),
                                     ("trash", ["trash", "12", "--json"]),
                                     ("spam", ["spam", "12", "--json"]),
                                     ("restore", ["move", "12", "--to", "imbox", "--json"])]:
                result = self.run_cli(["hey", "action", action, "12:34"], env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), {"applied":True})
                self.assertEqual(json.loads(calls_path.read_text().splitlines()[-1])["args"], expected)
            calls_path.unlink()
            for action, message_id in [("star", "12:34"), ("archive", "12:34"),
                                       ("unspam", "12:34"), ("read", "12:bad")]:
                self.assertEqual(self.run_cli(["hey", "action", action, message_id], env).returncode, 2)
            self.assertFalse(calls_path.exists())
            payload = {"recipient":"a@example.org","subject":"Hello","body":"Private body","cc":"b@example.org"}
            result = self.run_cli(["hey", "send"], env, json.dumps(payload))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {"accepted": True})
            calls = [json.loads(line) for line in calls_path.read_text().splitlines()]
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["body"], "Private body")
            self.assertNotIn("Private body", calls[0]["args"])
            self.assertIn("b@example.org", calls[0]["args"])
            calls_path.unlink()
            result = self.run_cli(["hey", "send"], env, json.dumps(dict(payload, htmlBody="<p>HTML</p>")))
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertFalse(calls_path.exists())
            (root / "hey-reject").touch()
            result = self.run_cli(["hey", "send"], env, json.dumps(payload))
            self.assertEqual(result.returncode, 6)
            self.assertEqual(len(calls_path.read_text().splitlines()), 1)

    def test_hey_drafts_replies_and_attachment_capabilities(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            hey = root / "hey"
            hey.write_text(FAKE_HEY)
            hey.chmod(0o755)
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"])
            log = root / "hey-calls.jsonl"
            attachment = root / "report.txt"
            attachment.write_text("synthetic attachment")
            payload = {"recipient":"a@example.org", "cc":"b@example.org", "subject":"Hello",
                       "body":"Private body\nsecond line", "attachments":[str(attachment)]}

            def calls():
                result = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
                if log.exists():
                    log.unlink()
                return result

            result = self.run_cli(["hey", "draft"], env, json.dumps(payload))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {"id":"draft:82"})
            recorded = calls()
            self.assertEqual(recorded[0]["args"], ["compose", "--help"])
            self.assertIn("--draft", recorded[1]["args"])
            self.assertIn(str(attachment), recorded[1]["args"])
            self.assertEqual(recorded[1]["body"], payload["body"])
            self.assertNotIn(payload["body"], recorded[1]["args"])

            result = self.run_cli(["hey", "draft"], env, json.dumps(dict(payload, draftId="draft:81", attachments=[])))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {"id":"draft:81"})
            recorded = calls()
            self.assertEqual(recorded[0]["args"], ["draft", "edit", "--help"])
            self.assertEqual(recorded[1]["args"][:3], ["draft", "edit", "81"])
            self.assertEqual(recorded[1]["body"], payload["body"])
            (root / "hey-no-stdin").touch()
            result = self.run_cli(["hey", "draft"], env, json.dumps(dict(payload, draftId="draft:81", attachments=[])))
            self.assertEqual(result.returncode, 2)
            self.assertEqual([c["args"] for c in calls()], [["draft", "edit", "--help"]])
            (root / "hey-no-stdin").unlink()

            reply = {"threadId":"12:34", "body":payload["body"], "attachments":[str(attachment)]}
            result = self.run_cli(["hey", "send"], env, json.dumps(reply))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {"accepted":True})
            recorded = calls()
            self.assertEqual(recorded[0]["args"], ["reply", "--help"])
            self.assertEqual(recorded[1]["args"][:2], ["reply", "34"])
            self.assertEqual(recorded[1]["body"], payload["body"])
            for action, changes in (("send", {"recipient":"a@example.org"}),
                                    ("send", {"cc":"b@example.org"}),
                                    ("send", {"bcc":"c@example.org"}),
                                    ("send", {"subject":"Changed"}),
                                    ("draft", {"subject":"Changed"}),
                                    ("send", {"draftId":"draft:81"})):
                result = self.run_cli(["hey", action], env, json.dumps(dict(reply, **changes)))
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(calls(), [])
            (root / "hey-no-attach").touch()
            result = self.run_cli(["hey", "send"], env, json.dumps(payload))
            self.assertEqual(result.returncode, 2)
            self.assertEqual([c["args"] for c in calls()], [["compose", "--help"]])
            (root / "hey-no-attach").unlink()
            (root / "hey-no-draft").touch()
            result = self.run_cli(["hey", "draft"], env, json.dumps(dict(payload, attachments=[])))
            self.assertEqual(result.returncode, 2)
            self.assertEqual([c["args"] for c in calls()], [["compose", "--help"]])

            link = root / "link"
            link.symlink_to(attachment)
            large = root / "large"
            with large.open("wb") as f:
                f.truncate(20 * 1024 * 1024 + 1)
            for changes in ({"attachments":[str(link)]}, {"attachments":[str(large)]},
                            {"draftId":"draft:--bad"}, {"threadId":"12:bad"}):
                result = self.run_cli(["hey", "draft"], env, json.dumps(dict(payload, **changes)))
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(calls(), [])

    def test_hey_mailboxes_and_folder_routes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            hey = root / "hey"
            hey.write_text(FAKE_HEY)
            hey.chmod(0o755)
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"])
            result = self.run_cli(["hey", "mailboxes"], env)
            self.assertEqual(result.returncode, 0, result.stderr)
            boxes = json.loads(result.stdout)["mailboxes"]
            self.assertEqual([b["folder"] for b in boxes[:8]],
                             ["Inbox", "Feed", "Aside", "Later", "Trail", "Bubble", "Trash", "Drafts"])
            self.assertEqual(boxes[-1], {"id":"label:72", "name":"Inbox", "folder":"HEY label 72", "kind":"label"})
            for box, folder, message_id in [("imbox", "Inbox", "12:34"),
                                             ("label:71", "HEY label 71", "12:34"),
                                             ("trash", "Trash", "13:35"),
                                             ("drafts", "Drafts", "draft:81")]:
                result = self.run_cli(["hey", "sync-box", box], env)
                self.assertEqual(result.returncode, 0, (box, result.stderr))
                message = json.loads(result.stdout)["messages"][0]
                self.assertEqual((message["folder"], message["id"]), (folder, message_id))
                if box == "drafts":
                    self.assertEqual((message["body"], message["recipient"], message["cc"], message["bcc"]),
                                     ("Draft body", "to@example.org", "cc@example.org", "bcc@example.org"))
                    self.assertFalse(message.get("draftUnsafe", False))
                    self.assertEqual(message["draftId"], "draft:81")
            calls_path = root / "hey-calls.jsonl"
            calls = [json.loads(line)["args"] for line in calls_path.read_text().splitlines()]
            self.assertIn(["labels", "--json", "--all"], calls)
            self.assertIn(["label", "71", "--json"], calls)
            self.assertIn(["search", "--in", "trash", "--json", "--page", "2"], calls)
            self.assertIn(["draft", "show", "81", "--json"], calls)
            calls_path.unlink()
            for invalid in ["--help", "label:--help", "label:71;echo", "archive", "label:"]:
                self.assertNotEqual(self.run_cli(["hey", "sync-box", invalid], env).returncode, 0)
            self.assertFalse(calls_path.exists())

    def test_graph_drafts_preserve_revision_and_send_reviewed_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            curl = root / "curl"
            curl.write_text(FAKE_CURL)
            curl.chmod(0o755)
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"],
                       BLOODMAIL_GRAPH_TOKEN="synthetic-token")
            initial = {"recipient":"", "subject":"Draft", "body":"First"}
            result = self.run_cli(["graph", "draft"], env, json.dumps(initial))
            self.assertEqual(result.returncode, 0, result.stderr)
            first = json.loads(result.stdout)["id"]
            self.assertEqual(first, "draft1~v1")
            (root / "sync-draft").touch()
            result = self.run_cli(["graph", "sync"], env)
            self.assertEqual(result.returncode, 0, result.stderr)
            draft = json.loads(result.stdout)["messages"][1]
            self.assertEqual(draft["draftId"], first)
            self.assertNotIn("draftUnsafe", draft)
            attachment = root / "report.bin"
            attachment.write_bytes(b"binary\x00\xff")
            reviewed = {"recipient":"a@example.org", "cc":"b@example.org", "bcc":"c@example.org",
                        "subject":"Reviewed", "body":"Final", "htmlBody":"<p>Final</p>",
                        "attachments":[str(attachment)]}
            result = self.run_cli(["graph", "draft"], env, json.dumps(dict(reviewed, draftId=first)))
            self.assertEqual(result.returncode, 0, result.stderr)
            second = json.loads(result.stdout)["id"]
            self.assertEqual(second, "draft1~v3")
            result = self.run_cli(["graph", "sync"], env)
            self.assertTrue(json.loads(result.stdout)["messages"][1]["draftUnsafe"])
            calls = root / "calls.jsonl"
            calls.unlink()
            result = self.run_cli(["graph", "draft-send", first], env, json.dumps(reviewed))
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(any(c["method"] in ("PATCH", "POST") for c in
                                 map(json.loads, calls.read_text().splitlines())))
            (root / "draft-send-fail").touch()
            result = self.run_cli(["graph", "draft-send", second], env, json.dumps(reviewed))
            self.assertEqual(result.returncode, 6, result.stderr)
            self.assertFalse((root / "graph-sent.json").exists())
            state = json.loads((root / "graph-draft.json").read_text())
            current = state["id"] + "~" + state["changeKey"]
            (root / "draft-send-fail").unlink()
            result = self.run_cli(["graph", "draft-send", current], env,
                                  json.dumps(dict(reviewed, subject="Approved")))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {"accepted":True})
            sent = json.loads((root / "graph-sent.json").read_text())
            self.assertEqual(sent["subject"], "Approved")
            self.assertEqual(sent["bccRecipients"], [{"emailAddress":{"address":"c@example.org"}}])
            self.assertEqual(base64.b64decode(sent["attachments"][0]["contentBytes"]), attachment.read_bytes())
            calls.unlink()
            result = self.run_cli(["graph", "draft-send", "../bad"], env, json.dumps(reviewed))
            self.assertEqual(result.returncode, 2)
            self.assertFalse(calls.exists())

    def test_graph_rich_candidate_requires_no_attachments(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            curl = root / "curl"
            curl.write_text(FAKE_CURL)
            curl.chmod(0o755)
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"], BLOODMAIL_GRAPH_TOKEN="synthetic-token")
            compose = {"recipient":"a@example.org", "body":"Title", "htmlBody":"<div><h2>Title</h2></div>"}
            result = self.run_cli(["graph", "draft"], env, json.dumps(compose))
            self.assertEqual(result.returncode, 0, result.stderr)
            (root / "sync-draft").touch()
            result = self.run_cli(["graph", "sync"], env)
            self.assertEqual(result.returncode, 0, result.stderr)
            draft = json.loads(result.stdout)["messages"][1]
            self.assertTrue(draft["draftUnsafe"])
            self.assertTrue(draft["draftRichCandidate"])
            attachment = root / "file.txt"
            attachment.write_text("file")
            result = self.run_cli(["graph", "draft"], env, json.dumps(dict(compose, attachments=[str(attachment)])))
            self.assertEqual(result.returncode, 0, result.stderr)
            result = self.run_cli(["graph", "sync"], env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(json.loads(result.stdout)["messages"][1].get("draftRichCandidate", False))

    def test_graph_mime_draft_restores_large_files_and_checks_revision(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            curl = root / "curl"
            curl.write_text(FAKE_CURL)
            curl.chmod(0o755)
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"], BLOODMAIL_GRAPH_TOKEN="synthetic-token")
            large, small = root / "large.bin", root / "small.txt"
            large.write_bytes(b"x" * (2 * 1024 * 1024 + 1))
            small.write_bytes(b"notes")
            files = [str(large)] + [str(small)] * 10
            compose = {"recipient":"a@example.org", "bcc":"blind@example.org", "subject":"Draft",
                       "body":"Title", "htmlBody":"<div><h2>Title</h2></div>", "attachments":files}
            result = self.run_cli(["graph", "draft"], env, json.dumps(compose))
            self.assertEqual(result.returncode, 0, result.stderr)
            stamp = json.loads(result.stdout)["id"]
            raw = (root / "graph-draft-raw.eml").read_bytes()
            message = email.message_from_bytes(raw, policy=email.policy.default)
            self.assertEqual(len(list(message.iter_attachments())), 11)
            self.assertEqual(list(message.iter_attachments())[0].get_payload(decode=True), large.read_bytes())
            (root / "sync-draft").touch()
            result = self.run_cli(["graph", "sync"], env)
            self.assertEqual(result.returncode, 0, result.stderr)
            draft = json.loads(result.stdout)["messages"][1]
            self.assertTrue(draft["draftNeedsFiles"])
            self.assertTrue(draft["draftRichCandidate"])
            reviewed = dict(compose, draftRevision="draft1", draftOriginalFiles=files, subject="Reviewed")
            result = self.run_cli(["graph", "draft-send", stamp], env, json.dumps(reviewed))
            self.assertEqual(result.returncode, 0, result.stderr)
            sent = json.loads((root / "graph-sent.json").read_text())
            self.assertEqual(sent["subject"], "Reviewed")
            self.assertEqual(base64.b64decode(sent["attachments"][0]["contentBytes"]), large.read_bytes())
            calls = root / "calls.jsonl"
            calls.unlink()
            result = self.run_cli(["graph", "draft-send", stamp], env, json.dumps(reviewed))
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(any(r["method"] in ("PATCH", "POST") for r in
                                 map(json.loads, calls.read_text().splitlines())))

    def test_graph_mime_replacement_preserves_changed_original(self):
        for changed in (False, True):
            with self.subTest(changed=changed), tempfile.TemporaryDirectory() as tmp:
                root = pathlib.Path(tmp)
                curl = root / "curl"
                curl.write_text(FAKE_CURL)
                curl.chmod(0o755)
                env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"], BLOODMAIL_GRAPH_TOKEN="synthetic-token")
                compose = {"recipient":"a@example.org", "subject":"Draft", "body":"Original"}
                result = self.run_cli(["graph", "draft"], env, json.dumps(compose))
                self.assertEqual(result.returncode, 0, result.stderr)
                old = json.loads(result.stdout)["id"]
                large = root / "large.bin"
                large.write_bytes(b"x" * (2 * 1024 * 1024 + 1))
                if changed:
                    (root / "change-old-draft").touch()
                result = self.run_cli(["graph", "draft"], env, json.dumps(
                    dict(compose, draftId=old, attachments=[str(large)], subject="New")))
                self.assertEqual(result.returncode, 0, result.stderr)
                receipt = json.loads(result.stdout)
                self.assertEqual(receipt["id"], "draft2~v1")
                self.assertEqual(receipt["warning"], "older-copy" if changed else "")
                self.assertTrue((root / "graph-draft-2.json").exists())
                self.assertEqual((root / "graph-draft.json").exists(), changed)
                calls = [json.loads(line) for line in (root / "calls.jsonl").read_text().splitlines()]
                deletes = [call for call in calls if call["method"] == "DELETE"]
                self.assertEqual(len(deletes), 0 if changed else 1)

    def test_graph_mailboxes_and_folder_scoped_sync(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            curl = root / "curl"
            curl.write_text(FAKE_CURL)
            curl.chmod(0o755)
            (root / "folder-mode").touch()
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"], BLOODMAIL_GRAPH_TOKEN="synthetic-token")
            result = self.run_cli(["graph", "mailboxes"], env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["mailboxes"][-1],
                             {"id":"child", "parentId":"in", "name":"Projects", "folder":"Graph folder child", "kind":"folder"})
            (root / "folder-pages").touch()
            calls = root / "calls.jsonl"
            calls.unlink()
            result = self.run_cli(["graph", "sync-box", "child"], env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual([(m["id"],m["folder"]) for m in json.loads(result.stdout)["messages"]],
                             [("project1", "Graph folder child"), ("project2", "Graph folder child")])
            urls = [json.loads(line)["url"] for line in calls.read_text().splitlines()]
            self.assertTrue(any("/child/messages?" in url for url in urls))
            self.assertFalse(any("/in/messages?" in url for url in urls))
            calls.unlink()
            self.assertNotEqual(self.run_cli(["graph", "sync-box", "missing"], env).returncode, 0)
            urls = [json.loads(line)["url"] for line in calls.read_text().splitlines()]
            self.assertFalse(any("/messages?" in url for url in urls))

    def test_graph_search_follows_safe_pages_and_excludes_trash_and_junk(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            curl = root / "curl"
            curl.write_text(FAKE_CURL)
            curl.chmod(0o755)
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"], BLOODMAIL_GRAPH_TOKEN="synthetic-token")
            result = self.run_cli(["graph", "search", 'invoice" OR from:evil*'], env)
            self.assertEqual(result.returncode, 0, result.stderr)
            rows = json.loads(result.stdout)["messages"]
            self.assertEqual([(row["id"], row["folder"]) for row in rows], [("hit1","Inbox"),("hit2","Graph folder child")])
            from urllib.parse import parse_qs, urlsplit
            calls = [json.loads(line) for line in (root / "calls.jsonl").read_text().splitlines()]
            queries = [parse_qs(urlsplit(c["url"]).query) for c in calls if "$search=" in c["url"]]
            self.assertEqual(len(queries), 2)
            self.assertEqual(queries[0]["$search"], ['"invoice or from evil"'])
            self.assertEqual(queries[1]["$skiptoken"], ["next"])
            (root / "evil-search").touch()
            result = self.run_cli(["graph", "search", "invoice"], env)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "")
            calls = [json.loads(line) for line in (root / "calls.jsonl").read_text().splitlines()]
            self.assertTrue(all(c["url"].startswith("https://graph.microsoft.com/") for c in calls))

    def test_hey_search_pages_and_rejects_flags_and_stalls(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            hey = root / "hey"
            hey.write_text(FAKE_HEY)
            hey.chmod(0o755)
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"])
            result = self.run_cli(["hey", "search", "invoice 雪"], env)
            self.assertEqual(result.returncode, 0, result.stderr)
            rows = json.loads(result.stdout)["messages"]
            self.assertEqual([(r["id"],r["sender"],r["body"]) for r in rows],
                             [("12:34","Ada <ada@example.org>","First\n\n---\n\nSecond"),
                              ("13:35","Bea <bea@example.org>","Second body")])
            calls = [json.loads(line)["args"] for line in (root / "hey-calls.jsonl").read_text().splitlines()]
            self.assertIn(["search","invoice 雪","--json","--page","3"], calls)
            result = self.run_cli(["hey", "search", "--help"], env)
            self.assertEqual(result.returncode, 2)
            (root / "hey-repeat").touch()
            result = self.run_cli(["hey", "search", "invoice"], env)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "")

    def test_graph_actions_are_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            curl = root / "curl"
            curl.write_text(FAKE_CURL)
            curl.chmod(0o755)
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"],
                       BLOODMAIL_GRAPH_TOKEN="synthetic-token")
            for action, field, value in [
                ("read", "isRead", True), ("unread", "isRead", False),
                ("star", "flag", {"flagStatus":"flagged"}),
                ("unstar", "flag", {"flagStatus":"notFlagged"}),
                ("archive", "parentFolderId", "ar"), ("restore", "parentFolderId", "in"),
                ("trash", "parentFolderId", "tr"), ("restore", "parentFolderId", "in"),
                ("spam", "parentFolderId", "junk"), ("unspam", "parentFolderId", "in"),
            ]:
                result = self.run_cli(["graph", "action", action, "m1"], env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), {"applied":True})
                self.assertEqual(json.loads((root / "graph-state.json").read_text())[field], value)
                calls = root / "calls.jsonl"
                calls.unlink()
                result = self.run_cli(["graph", "action", action, "m1"], env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(all(json.loads(line)["method"] == "GET"
                                    for line in calls.read_text().splitlines()))
                calls.unlink()
            result = self.run_cli(["graph", "action", "trash", ".."], env)
            self.assertEqual(result.returncode, 2)
            self.assertFalse(calls.exists())

    def test_inline_signature_graph_and_hey(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            curl = root / "curl"
            curl.write_text(FAKE_CURL)
            curl.chmod(0o755)
            hey = root / "hey"
            hey.write_text("#!/bin/sh\ntouch \"$MOCK_HEY_CALLED\"\nexit 1\n")
            hey.chmod(0o755)
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"],
                       BLOODMAIL_GRAPH_TOKEN="synthetic-token", MOCK_HEY_CALLED=str(root / "hey-called"))
            image = {"cid":"sig1@bloodmail", "mimeType":"image/png", "data":"iVBORw0KGgo="}
            payload = {"recipient":"a@example.org", "subject":"Signed", "body":"Hello",
                       "htmlBody":'<p>Hello<img src="cid:sig1@bloodmail"></p>', "inlineImages":[image]}
            result = self.run_cli(["graph", "send"], env, json.dumps(payload))
            self.assertEqual(result.returncode, 0, result.stderr)
            calls = root / "calls.jsonl"
            request = json.loads(calls.read_text().splitlines()[-1])
            message = email.message_from_bytes(base64.b64decode(request["body"]), policy=email.policy.default)
            part = next(p for p in message.walk() if p["Content-ID"])
            self.assertEqual((part["Content-ID"], part.get_content_type()), ("<" + image["cid"] + ">", image["mimeType"]))
            self.assertEqual(part.get_payload(decode=True), base64.b64decode(image["data"]))
            calls.unlink()
            for invalid in (dict(image, mimeType="image/jpeg"), dict(image, cid="bad\r\n@bloodmail"),
                            dict(image, data="iVBORw0KGgo")):
                result = self.run_cli(["graph", "send"], env, json.dumps(dict(payload, inlineImages=[invalid])))
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(calls.exists())
            result = self.run_cli(["graph", "draft"], env, json.dumps(payload))
            self.assertEqual(result.returncode, 0, result.stderr)
            draft = json.loads(result.stdout)["id"]
            result = self.run_cli(["graph", "draft"], env, json.dumps(dict(payload, draftId=draft, subject="Updated")))
            self.assertEqual(result.returncode, 0, result.stderr)
            updated = json.loads(result.stdout)["id"]
            result = self.run_cli(["graph", "draft-send", updated], env, json.dumps(payload))
            self.assertEqual(result.returncode, 0, result.stderr)
            sent = json.loads((root / "graph-sent.json").read_text())
            self.assertEqual(sent["attachments"][0]["contentId"], image["cid"])
            for action in ("send", "draft"):
                result = self.run_cli(["hey", action], env, json.dumps(payload))
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse((root / "hey-called").exists())

    def test_graph_attachments_are_encoded_and_unsafe_files_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            curl = root / "curl"
            curl.write_text(FAKE_CURL)
            curl.chmod(0o755)
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"],
                       BLOODMAIL_GRAPH_TOKEN="synthetic-token")
            attachment = root / 'report "雪".bin'
            attachment.write_bytes(b"\x00\xffbinary\n")
            payload = {"recipient":"a@example.org", "subject":"Hello", "body":"Body",
                       "attachments":[str(attachment)]}
            result = self.run_cli(["graph", "send"], env, json.dumps(payload))
            self.assertEqual(result.returncode, 0, result.stderr)
            calls = root / "calls.jsonl"
            messages = [json.loads(line) for line in calls.read_text().splitlines()]
            self.assertEqual(len(messages), 2)
            message = email.message_from_bytes(base64.b64decode(messages[1]["body"]), policy=email.policy.default)
            file = list(message.iter_attachments())[0]
            self.assertEqual(file.get_filename(), attachment.name)
            self.assertEqual(file.get_payload(decode=True), attachment.read_bytes())
            calls.unlink()
            link = root / "link"
            link.symlink_to(attachment)
            dirlink = root / "dirlink"
            dirlink.symlink_to(root, target_is_directory=True)
            fifo = root / "fifo"
            os.mkfifo(fifo)
            oversized = root / "large.bin"
            with oversized.open("wb") as file:
                file.truncate(20971521)
            for path in [link, dirlink / attachment.name, fifo, root, oversized, pathlib.Path("relative")]:
                with self.subTest(path=path):
                    result = self.run_cli(["graph", "send"], env,
                                          json.dumps(dict(payload, attachments=[str(path)])))
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertFalse(calls.exists())
            large = root / "larger.bin"
            large.write_bytes(b"x" * (2 * 1024 * 1024 + 1))
            result = self.run_cli(["graph", "send"], env, json.dumps(
                dict(payload, attachments=[str(large)] + [str(attachment)] * 10)))
            self.assertEqual(result.returncode, 0, result.stderr)
            requests = [json.loads(line) for line in calls.read_text().splitlines()]
            message = email.message_from_bytes(base64.b64decode(requests[-1]["body"]), policy=email.policy.default)
            files = list(message.iter_attachments())
            self.assertEqual(len(files), 11)
            self.assertEqual(files[0].get_payload(decode=True), large.read_bytes())

    def test_outlook_graph_consent_is_separate_and_never_falls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "imap").mkdir()
            imap = root / "imap" / "bloodmail-imap"
            imap.write_text("#!/usr/bin/python3\nimport pathlib,sys\n"
                            "if sys.argv[1]=='send': pathlib.Path(__file__).with_name('smtp-sent').touch()\n"
                            "print('{\"verified\":true}' if sys.argv[1]=='verify-outlook' else '{}')\n")
            imap.chmod(0o755)
            for name, source in [("curl", FAKE_CURL), ("secret-tool", (ROOT / "fake-secret-tool.py").read_text())]:
                path = root / name
                path.write_text(source)
                path.chmod(0o755)
            env = {key:value for key, value in os.environ.items() if not key.startswith("BLOODMAIL_")}
            env.update(PATH=tmp + os.pathsep + os.environ["PATH"], BLOODMAIL_ROOT=tmp,
                       BLOODMAIL_OUTLOOK_CLIENT_ID="12345678-1234-1234-1234-123456789abc",
                       BLOODMAIL_OUTLOOK_ACCOUNT="me@example.org", BLOODMAIL_OUTLOOK_WORK="1",
                       BLOODMAIL_OUTLOOK_GRAPH="1", BLOODMAIL_MS_PROFILE="outlook:" + "a" * 16)
            attachment = root / "synthetic.txt"
            attachment.write_text("attachment content")
            payload = json.dumps({"fromAddress":"me@example.org", "fromName":'世界, "Studio"', "recipient":"to@example.org",
                                  "cc":"cc@example.org", "bcc":"blind@example.org", "replyTo":"reply@example.org",
                                  "inReplyTo":"<original@example.org>", "references":"<older@example.org> <original@example.org>",
                                  "subject":"Résumé", "body":"Synthetic", "htmlBody":"<p>Synthetic</p>",
                                  "attachments":[str(attachment)]})
            def call(op, data=None, custom=env):
                return self.run_cli(["outlook", op], custom, data)
            def requests():
                return [json.loads(line) for line in (root / "calls.jsonl").read_text().splitlines()]
            self.assertEqual(call("login").returncode, 0)
            self.assertEqual(json.loads(call("graph-probe").stdout), {"granted":False})
            self.assertNotEqual(call("send", payload).returncode, 0)
            self.assertFalse((root / "imap" / "smtp-sent").exists())
            (root / "wrong-account").touch()
            self.assertNotEqual(call("graph-login").returncode, 0)
            (root / "wrong-account").unlink()
            (root / "missing-graph-scope").touch()
            self.assertNotEqual(call("graph-login").returncode, 0)
            (root / "missing-graph-scope").unlink()
            result = call("graph-login")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(call("graph-probe").stdout), {"granted":True})
            result = call("send", payload)
            self.assertEqual(result.returncode, 0, result.stderr)
            sends = [r for r in requests() if r["url"].endswith("/me/sendMail")]
            self.assertEqual(len(sends), 1)
            self.assertIn("Content-Type: text/plain", sends[0]["headers"])
            message = email.message_from_bytes(base64.b64decode(sends[0]["body"]), policy=email.policy.default)
            self.assertEqual(message["From"].addresses[0].display_name, '世界, "Studio"')
            self.assertEqual(message["From"].addresses[0].addr_spec, "me@example.org")
            for header, value in {"To":"to@example.org", "Cc":"cc@example.org",
                                  "Bcc":"blind@example.org", "Reply-To":"reply@example.org", "Subject":"Résumé",
                                  "In-Reply-To":"<original@example.org>",
                                  "References":"<older@example.org> <original@example.org>"}.items():
                self.assertEqual(str(message[header]), value)
            self.assertEqual(message.get_body(preferencelist=("plain",)).get_content().strip(), "Synthetic")
            self.assertEqual(message.get_body(preferencelist=("html",)).get_content().strip(), "<p>Synthetic</p>")
            files = list(message.iter_attachments())
            self.assertEqual([(f.get_filename(), f.get_payload(decode=True)) for f in files],
                             [("synthetic.txt", b"attachment content")])
            for invalid in [{"fromAddress":"other@example.org"}, {"references":"bad\r\nBcc: x@example.org"},
                            {"fromName":"Ada\r\nBcc: hidden@example.org"}, {"fromName":"Ada\u0085"}, {"fromName":"x" * 257}]:
                self.assertNotEqual(call("send", json.dumps(dict(json.loads(payload), **invalid))).returncode, 0)
            (root / "wrong-account").touch()
            self.assertNotEqual(call("send", payload).returncode, 0)
            (root / "wrong-account").unlink()
            self.assertEqual(len([r for r in requests() if r["url"].endswith("/me/sendMail")]), 1)
            self.assertIn("Mail.Send", (root / "device-scope").read_text())
            self.assertTrue(any("IMAP.AccessAsUser.All" in r["body"] for r in requests()))
            self.assertTrue(all("/organizations/" in r["url"] for r in requests() if "login.microsoftonline.com" in r["url"]))
            (root / "reject").touch()
            self.assertNotEqual(call("send", payload).returncode, 0)
            self.assertFalse((root / "imap" / "smtp-sent").exists())
            self.assertNotEqual(call("send", payload, dict(env, BLOODMAIL_OUTLOOK_WORK="0")).returncode, 0)
            other = dict(env, BLOODMAIL_MS_PROFILE="outlook:" + "b" * 16)
            self.assertEqual(json.loads(call("graph-probe", custom=other).stdout), {"granted":False})
            self.assertEqual(call("logout").returncode, 0)
            self.assertEqual(json.loads(call("graph-probe").stdout), {"granted":False})

    def test_outlook_device_login_and_mail_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "imap").mkdir()
            imap = root / "imap" / "bloodmail-imap"
            imap.write_text("""#!/usr/bin/python3
import sys,os,json,pathlib
assert os.environ["BLOODMAIL_IMAP_HOST"]=="outlook.office365.com"
assert os.environ["BLOODMAIL_MAIL_AUTH"]=="xoauth2"
assert os.environ["BLOODMAIL_IMAP_USER"]=="me@example.org"
assert os.environ["BLOODMAIL_SMTP_HOST"] in ("smtp-mail.outlook.com", "smtp.office365.com")
assert "BLOODMAIL_GRAPH_TOKEN" not in os.environ
assert os.environ["BLOODMAIL_IMAP_PASSWORD"] in (("access-login", "access-rotated") if sys.argv[1]=="verify-outlook" else ("access-rotated",))
if sys.argv[1]=="verify-outlook":
    if pathlib.Path(__file__).with_name("disabled").exists():
        print('{"error":"outlook-imap-disabled"}')
        sys.exit(7)
    print('{"verified":true}')
    sys.exit()
if sys.argv[1]=="send":
    assert json.load(sys.stdin)["body"]=="synthetic"
if sys.argv[1]=="idle-inbox":
    assert sys.argv[2:]==["/private/job-1.idle"]
    print("changed")
    sys.exit()
if sys.argv[1]=="search":
    assert sys.argv[2:]==["synthetic query"]
if sys.argv[1]=="search-page":
    assert len(sys.argv)==2
    assert json.load(sys.stdin)=={"query":"forest","pageToken":"opaque","pageSize":25}
    print(json.dumps({"messages":[],"nextPageToken":"more","estimate":43}))
    sys.exit()
if sys.argv[1]=="sync-box":
    assert sys.argv[2:]==["Projects"]
if sys.argv[1]=="move":
    assert sys.argv[2:]==["42.7:Inbox", "Projects"]
if sys.argv[1]=="create-folder":
    assert sys.argv[2:]==["Projects", "子"]
print('{"messages":[]}')
""")
            imap.chmod(0o755)
            for name, source in [("curl", FAKE_CURL), ("secret-tool", (ROOT / "fake-secret-tool.py").read_text())]:
                path = root / name
                path.write_text(source)
                path.chmod(0o755)
            env = dict(PATH=tmp + os.pathsep + os.environ["PATH"], BLOODMAIL_ROOT=tmp,
                       BLOODMAIL_OUTLOOK_CLIENT_ID="12345678-1234-1234-1234-123456789abc",
                       BLOODMAIL_OUTLOOK_ACCOUNT="me@example.org", BLOODMAIL_GRAPH_TOKEN="different")
            (root / "imap" / "disabled").touch()
            for work in ("0", "1"):
                result = self.run_cli(["outlook", "login"], dict(env, BLOODMAIL_OUTLOOK_WORK=work))
                self.assertEqual(result.returncode, 7, result.stderr)
                self.assertFalse((root / "outlook-keyring-token").exists())
                self.assertNotIn("access-login", result.stdout + result.stderr)
            (root / "imap" / "disabled").unlink()
            for op in ["login", "sync", "send"]:
                result = self.run_cli(["outlook",op], env, '{"body":"synthetic"}' if op=="send" else None)
                self.assertEqual(result.returncode, 0, (op, result.stderr))
                self.assertNotIn("access-", result.stdout + result.stderr)
            idle = self.run_cli(["outlook", "idle-inbox", "/private/job-1.idle"], env)
            self.assertEqual((idle.returncode,idle.stdout.strip()),(0,"changed"))
            result = self.run_cli(["outlook", "search", "synthetic query"], env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {"messages":[]})
            page = json.dumps({"query":"forest","pageToken":"opaque","pageSize":25})
            result = self.run_cli(["outlook","search-page"], env, page)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {"messages":[],"nextPageToken":"more","estimate":43})
            for invalid in ['{}', '{"query":"x","pageSize":0}', '[]']:
                self.assertEqual(self.run_cli(["outlook","search-page"], env, invalid).returncode, 2)
            for op in [["mailboxes"], ["sync-box", "Projects"], ["move", "42.7:Inbox", "Projects"],
                       ["create-folder", "Projects", "子"]]:
                result = self.run_cli(["outlook", *op], env)
                self.assertEqual(result.returncode, 0, (op, result.stderr))
            result = self.run_cli(["outlook", "logout"], env)
            self.assertEqual(result.returncode, 0, result.stderr)
            calls = (root / "calls.jsonl").read_text()
            self.assertIn("IMAP.AccessAsUser.All", calls)
            self.assertIn("SMTP.Send", calls)
            self.assertNotIn("graph.microsoft.com", calls)
            self.assertFalse((root / "outlook-keyring-token").exists())

    def test_graph_device_login_refresh_keyring_and_logout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            for name, source in [("curl", FAKE_CURL),
                                 ("secret-tool", (ROOT / "fake-secret-tool.py").read_text())]:
                path = root / name
                path.write_text(source)
                path.chmod(0o755)
            env = {key:value for key, value in os.environ.items() if not key.startswith("BLOODMAIL_")}
            env.update(PATH=tmp + os.pathsep + os.environ["PATH"],
                       BLOODMAIL_GRAPH_CLIENT_ID="12345678-1234-1234-1234-123456789abc",
                       BLOODMAIL_GRAPH_ACCOUNT="me@example.org")
            result = self.run_cli(["graph", "login"], env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {"signedIn":True})
            self.assertIn("ABCD-1234", result.stderr)
            self.assertNotIn("device-secret", result.stderr)
            self.assertNotIn("refresh-login", result.stdout + result.stderr)
            self.assertEqual((root / "keyring-token").read_text(), "refresh-login")
            result = self.run_cli(["graph", "sync"], env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((root / "keyring-token").read_text(), "refresh-rotated")
            calls = [json.loads(line) for line in (root / "calls.jsonl").read_text().splitlines()]
            self.assertTrue(all(not call["leaked"] for call in calls))
            self.assertTrue(any("Authorization: Bearer access-rotated" in call["headers"] for call in calls))
            (root / "wrong-account").touch()
            result = self.run_cli(["graph", "login"], env)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual((root / "keyring-token").read_text(), "refresh-rotated")
            result = self.run_cli(["graph", "logout"], env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse((root / "keyring-token").exists())
            result = self.run_cli(["graph", "sync"], env)
            self.assertNotEqual(result.returncode, 0)

    def test_named_microsoft_profiles_isolate_keyring_and_reject_wrong_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "imap").mkdir()
            imap = root / "imap" / "bloodmail-imap"
            imap.write_text("#!/usr/bin/python3\nimport sys,os\n"
                            "assert os.environ['BLOODMAIL_IMAP_USER']=='me@example.org'\n"
                            "assert os.environ['BLOODMAIL_IMAP_PASSWORD'] in ('access-login','access-rotated')\n"
                            "print('{\"verified\":true}' if sys.argv[1]=='verify-outlook' else '{\"messages\":[]}')\n")
            imap.chmod(0o755)
            for name, source in [("curl", FAKE_CURL),
                                 ("secret-tool", (ROOT / "fake-secret-tool.py").read_text())]:
                path = root / name
                path.write_text(source)
                path.chmod(0o755)
            env = {key:value for key, value in os.environ.items() if not key.startswith("BLOODMAIL_")}
            env.update(PATH=tmp + os.pathsep + os.environ["PATH"], BLOODMAIL_ROOT=tmp,
                       BLOODMAIL_GRAPH_CLIENT_ID="12345678-1234-1234-1234-123456789abc",
                       BLOODMAIL_GRAPH_ACCOUNT="me@example.org",
                       BLOODMAIL_OUTLOOK_CLIENT_ID="12345678-1234-1234-1234-123456789abc",
                       BLOODMAIL_OUTLOOK_ACCOUNT="me@example.org",
                       BLOODMAIL_GRAPH_TOKEN="must-not-bypass-keyring")
            for provider in ("graph", "outlook"):
                a, b = provider + ":" + "a" * 16, provider + ":" + "b" * 32
                def invoke(profile, op):
                    return self.run_cli([provider, op], dict(env, BLOODMAIL_MS_PROFILE=profile))
                for key in (a, b):
                    result = invoke(key, "login")
                    self.assertEqual(result.returncode, 0, result.stderr)
                key_a = root / ("named-keyring-" + a.replace(":", "-"))
                key_b = root / ("named-keyring-" + b.replace(":", "-"))
                self.assertTrue(key_a.exists() and key_b.exists())
                result = invoke(a, "logout")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(key_a.exists())
                self.assertTrue(key_b.exists())
                self.assertNotEqual(invoke(a, "sync").returncode, 0)
                result = invoke(b, "sync")
                self.assertEqual(result.returncode, 0, result.stderr)
                wrong = ("outlook" if provider == "graph" else "graph") + ":" + "b" * 32
                for invalid in (wrong, provider + ":../bad", provider + ":" + "A" * 16):
                    self.assertNotEqual(invoke(invalid, "sync").returncode, 0)
                self.assertEqual(invoke(b, "logout").returncode, 0)
            self.assertFalse((root / "keyring-token").exists())
            self.assertFalse((root / "outlook-keyring-token").exists())
            calls = [json.loads(line) for line in (root / "calls.jsonl").read_text().splitlines()]
            self.assertTrue(all(not call["leaked"] for call in calls))


if __name__ == "__main__":
    unittest.main()
