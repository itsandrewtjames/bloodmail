#!/usr/bin/env python3
"""Offline end-to-end CLI tests with isolated profiles and synthetic providers."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent

RUNNER = '''#!/usr/bin/python3
import json, os, subprocess, sys
from pathlib import Path
root = Path(os.environ["BLOODMAIL_ROOT"])
args = sys.argv[1:]
data = sys.stdin.read()
with (root / "calls").open("a") as log:
    log.write(json.dumps({"args":args,"input":json.loads(data) if data else None}) + "\\n")
if args[0].split(":",1)[0] in ("graph", "jmap", "hey"):
    p = subprocess.run([str(root / "provider"), args[0].split(":",1)[0], *args[1:]], input=data, text=True)
    sys.exit(p.returncode)
if args[0] == "gmail":
    assert args[1:3] == ["--account", "me@example.org"]
    op = args[3]
else:
    assert args[0].startswith("imap:") or args[0].startswith("outlook:")
    op = args[1]
if op in ("get", "get-message"):
    print(json.dumps({"id":args[-1],"sender":"Ada <ada@example.org>","subject":"Private","body":"Hello","date":"2026-01-01"}))
else:
    req = json.loads(data)
    identity = "42.7:Inbox" if args[0].startswith(("imap:","outlook:")) else "m1"
    print(json.dumps({"messages":[{"id":identity,"sender":"Ada <ada@example.org>","subject":"First","body":"One"}],
                      "nextPageToken":"next" if not req["pageToken"] else "", "estimate":2}))
'''

CURL = '''#!/usr/bin/python3
import json, os, sys
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
root = Path(__file__).resolve().parent
values = {}
for line in sys.stdin.read().splitlines():
    if " = " in line:
        k,v = line.split(" = ",1)
        if v.startswith('"'): values[k] = json.loads(v)
url = values["url"]; method = values["request"]; parts = urlsplit(url)
with (root / "http-calls").open("a") as log:
    log.write(json.dumps({"url":url,"method":method}) + "\\n")
if parts.netloc == "graph.microsoft.com":
    if "/mailFolders/" in parts.path and not parts.path.endswith("/messages"):
        name = parts.path.rsplit("/",1)[-1]
        result = {"id":{"inbox":"in","sentitems":"sent","drafts":"drafts","archive":"archive","deleteditems":"trash","junkemail":"junk"}[name]}
    elif parts.path.endswith("/messages"):
        q = parse_qs(parts.query)
        second = "$skiptoken" in q
        result = {"value":[{"id":"g2" if second else "g1","subject":"Graph","parentFolderId":"in",
                             "from":{"emailAddress":{"address":"ada@example.org"}},"body":{"content":"Graph body","contentType":"text"}}]}
        if not second: result["@odata.nextLink"] = url + "&$skiptoken=next"
    elif parts.path.endswith("/messages/g1/attachments"):
        result = {"value":[{"@odata.type":"#microsoft.graph.fileAttachment", "id":"a1", "name":"report.pdf",
                            "contentType":"application/pdf", "size":42}]}
    elif parts.path.endswith("/messages/g1"):
        result = {"id":"g1","subject":"Graph","parentFolderId":"in", "hasAttachments":True,
                  "body":{"content":"Graph body","contentType":"text"}}
    else: sys.exit(3)
elif parts.netloc == "mail.example.test":
    if parts.path == "/session":
        result = {"apiUrl":"https://mail.example.test/api","primaryAccounts":{"urn:ietf:params:jmap:mail":"acct"}}
    elif parts.path == "/api":
        method_name, args, tag = json.loads(values["data-binary"])["methodCalls"][0]
        if method_name == "Mailbox/get":
            data = {"list":[{"id":"in","name":"Inbox","role":"inbox"},{"id":"trash","name":"Trash","role":"trash"}]}
        elif method_name == "Email/query":
            ids = ["j1","j2"]; pos = args["position"]
            data = {"ids":ids[pos:pos+args["limit"]],"queryState":"stable","total":2}
        elif method_name == "Email/get":
            data = {"list":[{"id":i,"threadId":"t"+i,"mailboxIds":{"in":True},"keywords":{},"subject":"JMAP"}
                            for i in args["ids"]],"notFound":[]}
        else: sys.exit(4)
        result = {"methodResponses":[[method_name,data,tag]]}
    else: sys.exit(4)
else: sys.exit(5)
sys.stdout.write(json.dumps(result) + "\\n200")
'''

HEY = '''#!/usr/bin/python3
import json, sys
args = sys.argv[1:]
if args == ["accounts","list","--json"]:
    data = [{"id":1,"email":"me@example.org"}]
elif args[:2] == ["box","imbox"]:
    data = [{"id":12,"topic_id":34,"subject":"HEY","messages":[{"creator":{"email_address":"ada@example.org"}}]}]
elif args[:2] == ["threads","34"]:
    data = [{"body":"HEY body"}]
else: sys.exit(3)
print(json.dumps({"ok":True,"data":data}))
'''


def executable(path, source):
    path.write_text(source)
    path.chmod(0o755)


class RemoteCliTest(unittest.TestCase):
    def test_persistent_watch(self):
        import select
        proc = subprocess.Popen([self.cli_bin, "serve"], env=self.env, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
        def receive():
            self.assertTrue(select.select([proc.stdout],[],[],10)[0], "server timed out")
            line = proc.stdout.readline()
            self.assertTrue(line, "server unexpectedly closed")
            return json.loads(line)
        def call(method, **params):
            params["accountId"] = "me@example.org"
            request=dict(id=1,jsonrpc="2.0",method="mail."+method,params=params)
            proc.stdin.write((json.dumps(request)+"\n").encode())
            return receive()
        try:
            self.assertEqual(call("watch",query="",intervalSec=1)["error"]["code"],-32602)
            first=call("watch",query="",intervalSec=30,pageSize=1)["result"]
            self.assertEqual(first["checkedAt"],0)
            update=receive()
            self.assertEqual(update["method"],"mail.updated")
            self.assertEqual(update["params"]["error"],"")
            self.assertEqual(len(update["params"]["messages"]),1)
            self.assertEqual(call("snapshot")["result"],update["params"])
            self.assertTrue(call("check")["result"]["checking"])
            self.assertGreater(receive()["params"]["sequence"],update["params"]["sequence"])
            self.assertTrue(call("unwatch")["result"]["unwatched"])
            self.assertEqual(call("snapshot")["error"]["message"],"mail_watch_unknown")
        finally:
            proc.stdin.close()
            proc.wait(timeout=5)
            proc.stdout.close()
            proc.stderr.close()
        self.assertEqual(proc.returncode,0)
        self.assertFalse(list(self.root.rglob("watch-*.active")))

    @classmethod
    def setUpClass(cls):
        cls.build = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.build.cleanup)
        root = Path(cls.build.name)
        for group in ("cli", "providers"):
            dest = root / group
            dest.mkdir()
            for source in (ROOT / group).glob("*.blood"):
                if source.is_file():
                    shutil.copy2(source, dest / source.name)
        subprocess.run(["blood", "build", "mailcli.main", "-o", "cli-bin"], cwd=root / "cli", check=True)
        subprocess.run(["blood", "build", "--release", "-o", "provider"], cwd=root / "providers", check=True)
        cls.cli_bin = root / "cli" / "cli-bin"
        cls.provider = root / "providers" / "provider"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.mail = self.root / "mail"
        self.gmail = self.root / "gmail"
        self.mail.mkdir(mode=0o700)
        self.gmail.mkdir(mode=0o700)
        (self.root / "cli").mkdir()
        shutil.copy2(ROOT / "cli" / "remote-worker", self.root / "cli" / "remote-worker")
        (self.root / "provider").symlink_to(self.provider)
        executable(self.root / "run-linux", RUNNER)
        executable(self.root / "curl", CURL)
        executable(self.root / "hey", HEY)
        self.accounts = {"imap":"imap:0123456789abcdef", "outlook":"outlook:0123456789abcdef",
                         "graph":"graph:0123456789abcdef", "jmap":"jmap:0123456789abcdef", "hey":"hey", "gmail":"gmail:me@example.org"}
        for kind, account in self.accounts.items():
            if kind == "gmail":
                path = self.gmail / "account-me@example.org.json"
                profile = {"email":"me@example.org"}
            else:
                path = self.mail / (account + ".profile")
                profile = {"account":"me@example.org","fromAddress":"me@example.org","user":"me@example.org"}
            path.write_text(json.dumps(profile)); path.chmod(0o600)
        self.env = {"PATH":str(self.root) + ":/usr/bin:/bin", "HOME":str(self.root), "XDG_DATA_HOME":str(self.root),
                    "BLOODMAIL_ROOT":str(self.root), "BLOODMAIL_DIR":str(self.mail), "BLOODMAIL_GMAIL_DIR":str(self.gmail),
                    "BLOODMAIL_GRAPH_TOKEN":"synthetic", "BLOODMAIL_JMAP_URL":"https://mail.example.test/session",
                    "BLOODMAIL_JMAP_TOKEN":"synthetic", "LD_LIBRARY_PATH":os.environ.get("LD_LIBRARY_PATH", "")}

    def cli(self, *args, success=True):
        proc = subprocess.run([self.cli_bin, "--omamail", "--json", *args], env=self.env,
                              text=True, capture_output=True, timeout=60)
        self.assertEqual(proc.returncode == 0, success, (proc.stdout, proc.stderr))
        result = json.loads(proc.stdout)
        return result["result"] if success and "result" in result else result

    def test_all_provider_routes_and_no_cache_writes(self):
        for kind, account in self.accounts.items():
            with self.subTest(kind=kind):
                page = self.cli("list", "--account", account, "--limit", "1")
                self.assertEqual(page["source"], "provider")
                self.assertEqual(len(page["messages"]), 1)
                identity = page["messages"][0]["id"]
                message = self.cli("read", identity, "--account", account)
                self.assertEqual(message["message"]["id"], identity)
                self.assertEqual(message["source"], "provider")
                self.assertEqual(message["message"]["nativeRender"]["document"]["type"], "root")
                if kind == "graph":
                    self.assertEqual(message["message"]["nativeContent"]["attachments"],
                                     [{"attachmentId":"a1", "filename":"report.pdf", "mimeType":"application/pdf", "size":42}])
        self.assertFalse((self.mail / "mail.json").exists())
        self.assertEqual(list(self.mail.glob("cli-read-*")), [])

    def test_provider_cursors_and_queries(self):
        for kind in ("graph", "jmap"):
            account = self.accounts[kind]
            first = self.cli("list", "--account", account, "--limit", "1")
            self.assertTrue(first["nextPageToken"])
            second = self.cli("list", "--account", account, "--limit", "1", "--page-token", first["nextPageToken"])
            self.assertNotEqual(first["messages"][0]["id"], second["messages"][0]["id"])
            self.cli("list", "--account", account, "--limit", "2", "--page-token", first["nextPageToken"], success=False)
        self.cli("search", "invoice", "--account", self.accounts["gmail"])
        self.cli("list", "--account", self.accounts["imap"], "--mailbox", "trash")
        calls = [json.loads(line) for line in (self.root / "calls").read_text().splitlines()]
        self.assertTrue(any(c["input"] and c["input"]["query"] == "invoice" for c in calls))
        self.assertTrue(any(c["input"] and c["input"]["query"] == "in:trash" for c in calls))
        http = [json.loads(line) for line in (self.root / "http-calls").read_text().splitlines()]
        self.assertTrue(all(c["method"] == "GET" or c["url"].endswith("/api") for c in http))

    def test_worker_rejects_bad_request_and_identity(self):
        worker = self.root / "cli" / "remote-worker"
        token = "1234567890123456789"
        req = self.mail / ("cli-read-" + token + ".request")
        data = {"operation":"read", "account":self.accounts["imap"], "accountEmail":"me@example.org", "query":"",
                "mailbox":"inbox", "pageToken":"", "pageSize":1, "id":"m1"}
        for change in ({"operation":"send"}, {"account":"--help"}, {"id":"-x"}, {"query":"x"}):
            req.write_text(json.dumps(dict(data, **change))); req.chmod(0o600)
            self.assertNotEqual(subprocess.run([worker, token], env=self.env, capture_output=True).returncode, 0)
        req.write_text(json.dumps(data)); req.chmod(0o644)
        self.assertNotEqual(subprocess.run([worker, token], env=self.env, capture_output=True).returncode, 0)
        req.unlink(); req.symlink_to(self.mail / (self.accounts["imap"] + ".profile"))
        self.assertNotEqual(subprocess.run([worker, token], env=self.env, capture_output=True).returncode, 0)
        self.assertFalse((self.root / "calls").exists())


if __name__ == "__main__":
    unittest.main()
