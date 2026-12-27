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
if (root / "rich-message").exists() and ("get" in args or "get-message" in args):
    message = json.loads((root / "rich-message").read_text())
    message["id"] = args[-1]
    print(json.dumps(message))
    sys.exit(0)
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
        if (root / "rich-provider").exists():
            result["body"] = {"content":'<p><a href="https://news.example.org/?a=1&amp;b=2">Read <b>more</b></a>'
                              '<script>privateScript</script><img src="https://tracker.example/p"></p>',
                              "contentType":"html"}
            result["internetMessageHeaders"] = [
                {"name":"List-Unsubscribe","value":"<https://news.example.org/leave>"},
                {"name":"List-Unsubscribe-Post","value":"List-Unsubscribe=One-Click"}]
    else: sys.exit(3)
elif parts.netloc == "mail.example.test":
    if parts.path == "/session":
        result = {"apiUrl":"https://mail.example.test/api","primaryAccounts":{"urn:ietf:params:jmap:mail":"acct"}}
    elif parts.path == "/api":
        method_name, args, tag = json.loads(values["data-binary"])["methodCalls"][0]
        with (root / "jmap-calls").open("a") as log:
            log.write(json.dumps({"method":method_name,"args":args}) + "\\n")
        if method_name == "Mailbox/get":
            data = {"list":[{"id":"in","name":"Inbox","role":"inbox"},{"id":"trash","name":"Trash","role":"trash"}]}
            if (root / "thread-provider").exists():
                data["list"].append({"id":"junk","name":"Junk","role":"junk"})
        elif method_name == "Thread/get":
            data = {"list":[{"id":i,"emailIds":(["j1","j2","jtrash","jspam"] if (root / "thread-provider").exists()
                                                 else [i[1:]])} for i in args["ids"]],"notFound":[]}
        elif method_name == "Email/query":
            ids = ["j1","j2"]; pos = args["position"]
            data = {"ids":ids[pos:pos+args["limit"]],"queryState":"stable","total":2}
        elif method_name == "Email/get":
            data = {"list":[{"id":i,"threadId":"t"+i,"mailboxIds":{"in":True},"keywords":{},"subject":"JMAP"}
                            for i in args["ids"]],"notFound":[]}
            if (root / "thread-provider").exists():
                boxes = {"j1":"in","j2":"sent","jtrash":"trash","jspam":"junk"}
                data["list"] = [{"id":i,"threadId":"foreign" if i == "j2" and (root / "bad-thread").exists() else "tj1",
                                 "mailboxIds":{boxes[i]:True},"keywords":{},"subject":"JMAP"}
                                for i in args["ids"]]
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
    data = [{"id":900,"body":"HEY body"},{"id":901,"body":"Another entry"}]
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
        proc = subprocess.run([self.cli_bin, "--structured", "--json", *args], env=self.env,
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

    def test_safe_rich_read_and_unsubscribe_metadata(self):
        fixture = {
            "sender": "Ada <ada@example.org>", "subject": "Rich", "body": "שלום",
            "html": ('<p>Leave <a href="https://news.example.org/leave?a=1&amp;b=2" '
                     'onclick="evil-handler">the <strong>list</strong></a>'
                     '<a href="javascript:evil">bad</a>'
                     '<a href="http://127.0.0.1/private">private</a>'
                     '<a href="mailto:leave@example.org">mail</a>'
                     '<script>forbiddenScript</script><img src="https://tracker.example/pixel"></p>'),
            "listUnsubscribe": ("<https://news.example.org/unsub?a=1&b=2>, "
                                "<mailto:leave@example.org>, <http://127.0.0.1/private>, "
                                "<mailto:leave@example.org>, <javascript:evil>"),
            "listUnsubscribePost": "List-Unsubscribe=One-Click"
        }
        (self.root / "rich-message").write_text(json.dumps(fixture))
        for kind in ("gmail", "imap", "outlook", "graph", "jmap", "hey"):
            with self.subTest(kind=kind):
                identity = {"imap": "42.7:Inbox", "outlook": "42.7:Inbox", "hey": "12:34"}.get(kind, "m1")
                result = self.cli("read", identity, "--account", self.accounts[kind])
                message = result["message"]
                self.assertEqual(message["links"], [
                    {"text": "the list", "url": "https://news.example.org/leave?a=1&b=2"},
                    {"text": "mail", "url": "mailto:leave@example.org"}])
                self.assertEqual(message["unsubscribe"], {
                    "urls": ["https://news.example.org/unsub?a=1&b=2", "mailto:leave@example.org"],
                    "oneClick": True})
                self.assertEqual(message["nativeContent"]["body"]["bodyDirection"], "rtl")
                self.assertEqual(message["nativeContent"]["body"]["source"], "html" if kind == "graph" else "")
                serialized = json.dumps(result)
                for secret in ("evil-handler", "forbiddenScript", "tracker.example", "javascript:evil",
                               "127.0.0.1", "onclick"):
                    self.assertNotIn(secret, serialized)
                doc = message["nativeRender"]["document"]
                def check(node):
                    if node["type"] == "element":
                        self.assertEqual(node["attrs"], [])
                    for child in node.get("children", []):
                        check(child)
                check(doc)
                self.assertEqual(result["conversation"], [])
        calls = [json.loads(line) for line in (self.root / "calls").read_text().splitlines()]
        self.assertEqual(len(calls), 6)
        self.assertTrue(all("get" in c["args"] or "get-message" in c["args"] for c in calls))

    def test_unsubscribe_requires_header_declaration_and_https(self):
        fixture = {"body": "Plain", "listUnsubscribe": "<mailto:leave@example.org>, <http://example.org/leave>",
                   "listUnsubscribePost": "List-Unsubscribe=One-Click"}
        path = self.root / "rich-message"
        path.write_text(json.dumps(fixture))
        message = self.cli("read", "m1", "--account", self.accounts["gmail"])["message"]
        self.assertEqual(message["links"], [])
        self.assertFalse(message["unsubscribe"]["oneClick"])
        self.assertEqual(message["nativeContent"]["body"]["source"], "plain")
        fixture["listUnsubscribe"] = "<https://example.org/leave>"
        fixture["listUnsubscribePost"] = "List-Unsubscribe=One-Click; unexpected"
        path.write_text(json.dumps(fixture))
        message = self.cli("read", "m1", "--account", self.accounts["gmail"])["message"]
        self.assertFalse(message["unsubscribe"]["oneClick"])
        for declaration in ("List-Unsubscribe=One-Click, invalid", "\nList-Unsubscribe=One-Click"):
            fixture["listUnsubscribePost"] = declaration
            path.write_text(json.dumps(fixture))
            message = self.cli("read", "m1", "--account", self.accounts["gmail"])["message"]
            self.assertFalse(message["unsubscribe"]["oneClick"])

    def test_graph_reader_uses_provider_html_and_headers_without_fetching_links(self):
        (self.root / "rich-provider").touch()
        result = self.cli("read", "g1", "--account", self.accounts["graph"])
        message = result["message"]
        self.assertEqual(message["nativeContent"]["body"]["source"], "html")
        self.assertEqual(message["links"], [{"text":"Read more", "url":"https://news.example.org/?a=1&b=2"}])
        self.assertEqual(message["unsubscribe"], {"urls":["https://news.example.org/leave"], "oneClick":True})
        self.assertNotIn("privateScript", json.dumps(result))
        self.assertNotIn("tracker.example", json.dumps(result))
        calls = [json.loads(line) for line in (self.root / "http-calls").read_text().splitlines()]
        self.assertTrue(all(c["url"].startswith("https://graph.microsoft.com/") for c in calls))
        self.assertTrue(all(c["method"] == "GET" for c in calls))

    def test_public_ip_destinations_and_private_forms(self):
        fixture = {"body":"links", "html":('<a href="http://8.8.8.8:8080/">public</a>'
                   '<a href="http://127.0.0.1/">private</a><a href="http://2130706433/">numeric</a>'
                   '<a href="http://192.0.2.1/">documentation</a>'
                   '<a href="https://[2606:4700:4700::1111]:443/">IPv6</a>'
                   '<a href="https://[::1]/">loopback</a><a href="https://[2001:db8::1]/">reserved</a>'
                   '<a href="https://[::ffff:127.0.0.1]/">mapped</a>'),
                   "listUnsubscribe":"<http://8.8.8.8:8080/>, <http://127.0.0.1/>"}
        (self.root / "rich-message").write_text(json.dumps(fixture))
        message = self.cli("read", "m1", "--account", self.accounts["gmail"])["message"]
        self.assertEqual(message["links"], [{"text":"public", "url":"http://8.8.8.8:8080/"},
                                            {"text":"IPv6", "url":"https://[2606:4700:4700::1111]:443/"}])
        self.assertEqual(message["unsubscribe"], {"urls":["http://8.8.8.8:8080/"], "oneClick":False})

    def test_html_only_fallback_uses_inert_content(self):
        fixture = {"html":"<p>Visible</p><script>privateUnclosedScript"}
        (self.root / "rich-message").write_text(json.dumps(fixture))
        message = self.cli("read", "m1", "--account", self.accounts["gmail"])["message"]
        self.assertEqual(message["nativeContent"]["body"]["source"], "html")
        self.assertEqual(message["nativeContent"]["body"]["text"], "Visible")
        self.assertNotIn("privateUnclosedScript", json.dumps(message))

    def test_jmap_conversation_uses_verified_visible_members(self):
        (self.root / "thread-provider").touch()
        account = self.accounts["jmap"]
        self.assertEqual(self.cli("read", "j1", "--account", account)["conversation"], ["j1", "j2"])
        self.assertEqual(self.cli("read", "jtrash", "--account", account)["conversation"], ["jtrash"])
        self.assertEqual(self.cli("read", "jspam", "--account", account)["conversation"], ["jspam"])
        calls = [json.loads(line) for line in (self.root / "jmap-calls").read_text().splitlines()]
        self.assertEqual(sum(c["method"] == "Thread/get" for c in calls), 3)
        metadata = [c["args"] for c in calls if c["method"] == "Email/get" and
                    c["args"].get("properties") == ["id", "threadId", "mailboxIds"]]
        self.assertEqual(len(metadata), 3)
        self.assertTrue(all(c["ids"] == ["j1","j2","jtrash","jspam"] for c in metadata))
        (self.root / "bad-thread").touch()
        self.assertEqual(self.cli("read", "j1", "--account", account)["conversation"], [])

    def test_hey_thread_entry_ids_are_not_routable_posting_ids(self):
        result = self.cli("read", "12:34", "--account", self.accounts["hey"])
        self.assertEqual(result["conversation"], [])
        self.assertIn("HEY body", result["message"]["nativeContent"]["body"]["text"])
        self.assertIn("Another entry", result["message"]["nativeContent"]["body"]["text"])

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
