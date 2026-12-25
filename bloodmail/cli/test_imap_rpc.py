import base64
from contextlib import ExitStack
import datetime
import json
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

import imap_rpc_worker as worker

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent
RAW = (b"From: Ada <ada@example.invalid>\r\nTo: me@example.invalid\r\n"
       b"Bcc: hidden@example.invalid\r\nSubject: Synthetic\r\n"
       b"Content-Type: text/plain\r\n\r\nHello\r\n")


def url64(data):
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


class Peer:
    def __init__(self, cert, key, smtp=False):
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(cert, key)
        self.smtp = smtp
        self.commands, self.messages, self.errors = [], [], []
        self.fail_append = False
        self.move_outcome = "ok"
        self.stop = threading.Event()
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.sock.listen()
        self.sock.settimeout(.2)
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()
        self.thread.join(timeout=3)
        self.sock.close()
        if self.errors:
            raise AssertionError(self.errors)

    def serve(self):
        while not self.stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            try:
                with conn:
                    conn.settimeout(4)
                    self.handle(conn)
            except Exception as e:
                self.errors.append(repr(e))

    def handle(self, conn):
        stream = conn.makefile("rb")
        conn.sendall(b"220 ready\r\n" if self.smtp else b"* OK ready\r\n")
        if self.smtp:
            line = stream.readline()
            assert line.startswith(b"EHLO "), line
            conn.sendall(b"250-localhost\r\n250 STARTTLS\r\n")
            assert stream.readline() == b"STARTTLS\r\n"
            conn.sendall(b"220 start TLS\r\n")
        else:
            assert stream.readline() == b"B001 STARTTLS\r\n"
            conn.sendall(b"B001 OK start TLS\r\n")
        stream.close()
        with self.context.wrap_socket(conn, server_side=True) as tls:
            stream = tls.makefile("rb")
            while line := stream.readline():
                cmd = line.rstrip(b"\r\n")
                # Never record authentication material.
                self.commands.append(b"AUTH" if b"LOGIN " in cmd or b"AUTH " in cmd else cmd)
                if cmd.startswith(b"B001 LOGIN "):
                    tls.sendall(b"B001 OK login\r\n")
                elif cmd == b"B001 CAPABILITY":
                    tls.sendall(b"* CAPABILITY IMAP4rev1 MOVE UIDPLUS SPECIAL-USE\r\nB001 OK caps\r\n")
                elif cmd.startswith(b"B001 LIST "):
                    tls.sendall(b'* LIST (\\HasNoChildren) "/" "INBOX"\r\n'
                                b'* LIST (\\Sent) "/" "Sent"\r\n'
                                b'* LIST (\\Drafts) "/" "Drafts"\r\n'
                                b'* LIST (\\Trash) "/" "Trash"\r\nB001 OK list\r\n')
                elif cmd.startswith((b"B001 SELECT ", b"B001 EXAMINE ")):
                    tls.sendall(b"* OK [UIDVALIDITY 42] selected\r\nB001 OK selected\r\n")
                elif cmd.startswith(b"B001 UID SEARCH "):
                    tls.sendall(b"* SEARCH 7\r\nB001 OK search\r\n")
                elif cmd.startswith(b"B001 UID FETCH "):
                    if b"BODY.PEEK[" in cmd:
                        body = RAW if b"BODY.PEEK[]" in cmd else RAW.split(b"\r\n\r\n")[0] + b"\r\n\r\n"
                        tls.sendall(b'* 1 FETCH (UID 7 FLAGS (\\Flagged) INTERNALDATE "01-Jan-2025 00:00:00 +0000" '
                                    b'RFC822.SIZE 200 BODY[] {' + str(len(body)).encode() + b"}\r\n" +
                                    body + b")\r\nB001 OK fetch\r\n")
                    else:
                        tls.sendall(b'* 1 FETCH (UID 7 FLAGS (\\Draft) INTERNALDATE "01-Jan-2025 00:00:00 +0000")\r\n'
                                    b"B001 OK fetch\r\n")
                elif cmd.startswith(b"B001 STATUS "):
                    tls.sendall(b'* STATUS INBOX (UNSEEN 1 MESSAGES 1 UIDNEXT 8 UIDVALIDITY 42)\r\nB001 OK status\r\n')
                elif cmd.startswith(b"B001 APPEND "):
                    if self.fail_append:
                        tls.sendall(b"B001 NO refused\r\n")
                        continue
                    n = int(cmd.rsplit(b"{", 1)[1][:-1])
                    tls.sendall(b"+ ready\r\n")
                    self.messages.append(stream.read(n))
                    assert stream.read(2) == b"\r\n"
                    tls.sendall(b"B001 OK [APPENDUID 42 8] appended\r\n")
                elif cmd.startswith((b"B001 UID STORE ", b"B001 UID MOVE ", b"B001 UID EXPUNGE ",
                                     b"B001 CREATE ", b"B001 RENAME ", b"B001 DELETE ")):
                    if cmd.startswith(b"B001 UID MOVE ") and self.move_outcome != "ok":
                        if self.move_outcome == "refused":
                            tls.sendall(b"B001 NO move refused\r\n")
                        return
                    tls.sendall(b"B001 OK done\r\n")
                elif cmd.startswith(b"EHLO "):
                    tls.sendall(b"250-localhost\r\n250 AUTH PLAIN\r\n")
                elif cmd.startswith(b"AUTH PLAIN "):
                    tls.sendall(b"235 authenticated\r\n")
                elif cmd.startswith((b"MAIL FROM:", b"RCPT TO:")):
                    tls.sendall(b"250 accepted\r\n")
                elif cmd == b"DATA":
                    tls.sendall(b"354 continue\r\n")
                    data = bytearray()
                    while (part := stream.readline()) != b".\r\n":
                        assert part
                        data.extend(part)
                    self.messages.append(bytes(data))
                    tls.sendall(b"250 queued\r\n")
                else:
                    raise AssertionError(cmd)


class ImapRpcTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name)
        for name in ("cli", "imap", "codecs"):
            dest = cls.root / name
            dest.mkdir()
            for path in (SOURCE / name).glob("*.blood"):
                if path.is_file():
                    shutil.copy2(path, dest / path.name)
        shutil.copy2(SOURCE / "imap/transport.c", cls.root / "imap/transport.c")
        shutil.copy2(HERE / "imap_rpc_worker.py", cls.root / "cli/imap_rpc_worker.py")
        package = cls.root / "cli/package.blood"
        package.write_text(package.read_text().replace('toolchain: "0.0.19"', ""))
        (cls.root / "workspace.blood").write_text('Workspace {members:["cli","imap","codecs"],toolchain:"0.0.19"}\n')
        for directory, entry, binary in (("cli", "mailcli.main", "bloodmail-cli"),
                                         ("imap", "bloodmail_imap.main", "bloodmail-imap")):
            subprocess.run(["blood", "build", entry, "-o", binary], cwd=cls.root / directory,
                           check=True)
        cls.cert, cls.key = cls.root / "cert.pem", cls.root / "key.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                        "-keyout", cls.key, "-out", cls.cert, "-days", "1", "-subj", "/CN=localhost",
                        "-addext", "subjectAltName=IP:127.0.0.1,DNS:localhost"],
                       check=True, capture_output=True)

    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.env = {"HOME": self.tempdir.name, "XDG_DATA_HOME": self.tempdir.name,
                    "BLOODMAIL_DIR": self.tempdir.name, "BLOODMAIL_ROOT": str(self.root),
                    "SSL_CERT_FILE": str(self.cert), "PATH": os.environ["PATH"],
                    "LD_LIBRARY_PATH": os.environ.get("LD_LIBRARY_PATH", "")}
        self.proc = subprocess.Popen([self.root / "cli/bloodmail-cli", "serve"], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=self.env)
        self.addCleanup(self.stop)
        self.seq = 0

    def stop(self):
        if self.proc.poll() is None:
            self.proc.stdin.close()
            self.proc.wait(timeout=10)
        self.proc.stdout.close()
        self.proc.stderr.close()

    def rpc(self, method, params, error=None, code=None):
        self.seq += 1
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.seq,
                                          "method": method, "params": params}) + "\n")
        self.proc.stdin.flush()
        response = json.loads(self.proc.stdout.readline())
        if error is not None:
            self.assertEqual(response.get("error", {}).get("message"), error, response)
            if code is not None:
                self.assertEqual(response["error"]["code"], code, response)
            return
        self.assertNotIn("error", response, response)
        return response["result"]

    def peer(self, smtp=False):
        peer = Peer(self.cert, self.key, smtp)
        self.addCleanup(peer.close)
        return peer

    def config(self, imap, smtp=None):
        settings = {"username": "synthetic", "imapHost": "127.0.0.1", "imapPort": imap.port}
        if smtp:
            settings.update(smtpHost="127.0.0.1", smtpPort=smtp.port)
        return {"settings": settings, "credential": "synthetic:secret"}

    def test_upstream_contract_rejects_before_connection(self):
        self.rpc("imap.messages", {"accountId": "imap:synthetic@example.invalid", "ids": ["42:17:Archive"]},
                 "imap_message_expired", -32000)
        p = {"query": "search:ALL", "settings": {"username": "synthetic", "imapHost": "imap.example.invalid",
                                               "imapPort": 993}, "credential": "synthetic:secret"}
        self.rpc("imap.list", {**p, "continuation": "expired-snapshot"}, "imap_search_expired", -32000)
        self.rpc("imap.list", {**p, "pageToken": "not-a-page-cursor"}, "Invalid params", -32602)
        self.assertEqual(self.rpc("outlook.connectionCheck", {"accountId": "outlook:missing@example.org"}),
                         {"mail": False, "graph": False, "calendar": False})

    def test_loopback_read_list_and_identity(self):
        peer = self.peer()
        p = self.config(peer)
        self.assertEqual(self.rpc("imap.check", p)["estimate"], 1)
        page = self.rpc("imap.list", {**p, "query": "ALL", "limit": 10})["page"]
        self.assertEqual(page["ids"], ["42.7:INBOX"])
        msg = self.rpc("imap.messages", {**p, "ids": ["42.7:INBOX"], "full": True})["messages"][0]
        self.assertEqual(msg["id"], "42.7:INBOX")
        self.assertIn("STARRED", msg["labelIds"])
        self.assertEqual(base64.urlsafe_b64decode(msg["payload"]["body"]["data"] + "=="), b"Hello\r\n")
        self.rpc("imap.messages", {**p, "ids": ["41.7:INBOX"], "full": True},
                 "imap_message_expired", -32000)
        self.rpc("imap.request", {**p, "commands": ["NOOP\r\nDELETE \"Inbox\""]}, "Invalid params", -32602)

    def test_loopback_account_search_pages(self):
        peer = self.peer()
        p = {**self.config(peer), "query": "search:ALL", "limit": 2, "requestToken": "search"}
        first = self.rpc("imap.list", p)
        while "continuation" in first:
            first = self.rpc("imap.listContinue", {**p, "continuation": first["continuation"]})
        self.assertEqual(first["page"]["ids"], ["42.7:Drafts", "42.7:INBOX"])
        token = first["page"]["nextPageToken"]
        self.assertTrue(token)
        second = self.rpc("imap.list", {**p, "pageToken": token})
        self.assertEqual(second["page"]["ids"], ["42.7:Sent"])
        self.rpc("imap.list", {**p, "query": "search:UNSEEN", "pageToken": token},
                 "imap_search_expired", -32000)

    def test_accepted_send_is_success_even_if_sent_copy_fails(self):
        imap, smtp = self.peer(), self.peer(smtp=True)
        imap.fail_append = True
        result = self.rpc("imap.send", {**self.config(imap, smtp), "raw": url64(RAW)})
        self.assertTrue(result["sent"])
        self.assertTrue(result["warning"])
        self.assertEqual(len(smtp.messages), 1)
        self.assertNotIn(b"Bcc:", smtp.messages[0])
        self.assertIn(b"RCPT TO:<hidden@example.invalid>", smtp.commands)

    def test_draft_append_and_guarded_mutation(self):
        peer = self.peer()
        p = self.config(peer)
        result = self.rpc("imap.saveDraft", {**p, "raw": url64(RAW), "draftId": "42.7:Drafts"})
        self.assertTrue(result["saved"])
        self.assertEqual(result["warning"], "")
        self.assertEqual(peer.messages, [RAW])
        self.assertIn(b"B001 UID EXPUNGE 7", peer.commands)
        self.assertEqual(self.rpc("imap.trash", {**p, "ids": ["42.7:INBOX"]}), {})
        self.assertIn(b'B001 UID MOVE 7 "Trash"', peer.commands)

    def test_move_refusal_and_lost_reply_are_distinct(self):
        peer = self.peer()
        p = {**self.config(peer), "ids": ["42.7:INBOX"]}
        peer.move_outcome = "refused"
        self.rpc("imap.trash", p, "imap_command_failed", -32000)
        peer.move_outcome = "lost"
        self.rpc("imap.trash", p, "imap_mutation_unconfirmed", -32000)


class SearchPeer:
    def __init__(self, boxes, caps=b"OBJECTID"):
        self.boxes = boxes
        self.caps = caps
        self.validity = {name: 42 for name in boxes}
        self.calls = []

    def folders(self):
        self.calls.append(("LIST",))
        return [{"id": name, "role": role} for name, (role, _) in self.boxes.items()]

    def wire(self, folder="", validity=0, commands=(), **kwargs):
        self.calls.append((folder, tuple(commands)))
        if not folder:
            return b"* CAPABILITY " + self.caps + b"\r\n", 0, ""
        if validity and validity != self.validity[folder]:
            worker.fail("imap_message_expired")
        if not commands:
            return b"", self.validity[folder], ""
        entries = self.boxes[folder][1]
        output = bytearray()
        for command in commands:
            if command.startswith("UID SEARCH "):
                output.extend(b"* SEARCH " + b" ".join(str(uid).encode() for uid in entries) + b"\r\n")
            elif command.startswith("UID FETCH "):
                selector = command.split()[2]
                if selector == "1:*":
                    chosen = set(entries)
                elif ":" in selector:
                    first, last = map(int, selector.split(":"))
                    chosen = {uid for uid in entries if first <= uid <= last}
                else:
                    chosen = set(map(int, selector.split(",")))
                for uid in sorted(chosen & entries.keys()):
                    date, global_id, body = entries[uid]
                    stamp = datetime.datetime(2025, 1, 1, tzinfo=datetime.timezone.utc) + datetime.timedelta(minutes=date)
                    meta = (f"* {uid} FETCH (UID {uid} FLAGS (\\Seen) INTERNALDATE \""
                            f"{stamp.strftime('%d-%b-%Y %H:%M:%S %z')}\" RFC822.SIZE {len(body)}")
                    if "EMAILID" in command:
                        meta += f" EMAILID ({global_id})"
                    if "BODY.PEEK[" in command:
                        data = body if "BODY.PEEK[]" in command else body.split(b"\r\n\r\n")[0] + b"\r\n\r\n"
                        output.extend(meta.encode() + f" BODY[] {{{len(data)}}}\r\n".encode() + data + b")\r\n")
                    else:
                        output.extend(meta.encode() + b")\r\n")
            else:
                raise AssertionError(command)
        return bytes(output), self.validity[folder], ""


class ImapSearchTest(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.stack.enter_context(patch.dict(os.environ, {"BLOODMAIL_DIR": self.root}))
        self.stack.enter_context(patch.object(worker, "PROFILE", ""))
        self.params = {"accountId": "imap:synthetic@example.invalid", "query": "search:ALL",
                       "requestToken": "synthetic", "settings": {"username": "synthetic"}}

    def peer(self, boxes, caps=b"OBJECTID"):
        peer = SearchPeer(boxes, caps)
        self.stack.enter_context(patch.object(worker, "wire", side_effect=peer.wire))
        self.stack.enter_context(patch.object(worker, "folders", side_effect=peer.folders))
        return peer

    def complete(self, params):
        for _ in range(20):
            result = worker.list_page(params)
            if "continuation" not in result:
                return result["page"]
            params = {**params, "continuation": result["continuation"]}
        self.fail("Search did not finish")

    def test_continuation_dedup_paging_and_binding(self):
        boxes = {name: ("", {1: (i, f"id{i}", RAW)}) for i, name in enumerate("ABCDEF")}
        boxes["INBOX"] = ("inbox", {1: (10, "id0", RAW), 2: (9, "same", RAW), 3: (8, "same", RAW)})
        boxes["Trash"] = ("trash", {1: (11, "id5", RAW)})
        peer = self.peer(boxes)
        start = worker.list_page({**self.params, "limit": 2})
        self.assertIn("continuation", start)
        count = len(peer.calls)
        with self.assertRaisesRegex(worker.Failure, "imap_search_expired"):
            worker.list_page({**self.params, "query": "search:UNSEEN", "continuation": start["continuation"]})
        self.assertEqual(len(peer.calls), count)
        with self.assertRaisesRegex(worker.Failure, "imap_search_expired"):
            worker.list_page({**self.params, "requestToken": "other", "continuation": start["continuation"]})
        page = self.complete({**self.params, "limit": 2, "continuation": start["continuation"]})
        self.assertEqual(page["ids"], ["42.1:INBOX", "42.2:INBOX"])
        self.assertEqual(page["estimate"], 8)
        self.assertTrue(page["nextPageToken"])
        peer.calls.clear()
        second = self.complete({**self.params, "limit": 2, "pageToken": page["nextPageToken"]})
        self.assertEqual(second["ids"][0], "42.3:INBOX")
        self.assertFalse(any("UID SEARCH" in cmd for _, cmds in (x for x in peer.calls if len(x) == 2)
                             for cmd in cmds))
        with self.assertRaisesRegex(worker.Failure, "imap_search_expired"):
            worker.list_page({**self.params, "accountId": "imap:other", "pageToken": page["nextPageToken"]})
        peer.validity["INBOX"] = 43
        with self.assertRaisesRegex(worker.Failure, "imap_search_expired"):
            worker.list_page({**self.params, "pageToken": page["nextPageToken"]})

    def test_all_mail_fallback_compares_content_before_dropping(self):
        other = RAW.replace(b"Hello", b"Other")
        boxes = {"All": ("all", {1: (0, "", RAW), 2: (1, "", other)}),
                 "Trash": ("trash", {3: (2, "", RAW)})}
        peer = self.peer(boxes, b"IMAP4rev1")
        page = self.complete(self.params)
        self.assertEqual(page["ids"], ["42.2:All"])
        self.assertTrue(any("BODY.PEEK[]" in cmd for _, cmds in (x for x in peer.calls if len(x) == 2)
                            for cmd in cmds))

    def test_page_verification_yields_after_four_folders(self):
        boxes = {name: ("", {1: (i, f"id{i}", RAW)}) for i, name in enumerate("ABCDEFG")}
        peer = self.peer(boxes)
        page = self.complete({**self.params, "limit": 1})
        peer.calls.clear()
        p = {**self.params, "limit": 6, "pageToken": page["nextPageToken"]}
        start = worker.list_page(p)
        self.assertIn("continuation", start)
        with self.assertRaisesRegex(worker.Failure, "imap_search_expired"):
            worker.list_page({**p, "limit": 5, "continuation": start["continuation"]})
        result = self.complete({**p, "continuation": start["continuation"]})
        self.assertEqual(result["ids"], [f"42.1:{name}" for name in "FEDCBA"])
        self.assertFalse(any("UID SEARCH" in cmd for _, cmds in (x for x in peer.calls if len(x) == 2)
                             for cmd in cmds))
        with self.assertRaisesRegex(worker.Failure, "imap_search_expired"):
            worker.list_page({**p, "continuation": start["continuation"]})

    def test_message_requests_deduplicate_and_keep_order(self):
        self.peer({"INBOX": ("inbox", {1: (0, "one", RAW), 2: (1, "two", RAW)})})
        with patch.object(worker, "mime_payload", return_value={"mimeType": "text/plain", "body": {}}):
            result = worker.messages({"ids": ["42.2:INBOX", "42.2:INBOX", "42.1:INBOX"], "full": True})
        self.assertEqual([m["id"] for m in result["messages"]], ["42.2:INBOX", "42.1:INBOX"])

    def test_native_write_timeout_is_unconfirmed(self):
        with patch.object(worker.subprocess, "run", side_effect=subprocess.TimeoutExpired("synthetic", 1)):
            with self.assertRaisesRegex(worker.Failure, "imap_mutation_unconfirmed"):
                worker.native("rpc-wire", {"writable": True, "commands": ["UID MOVE 1 \"Trash\""]})
            with self.assertRaisesRegex(worker.Failure, "imap_append_unconfirmed"):
                worker.native("rpc-wire", {"body": "eA=="})


if __name__ == "__main__":
    unittest.main()
