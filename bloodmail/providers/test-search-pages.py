#!/usr/bin/env python3
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parent
FAKE_CURL = r'''#!/usr/bin/env python3
import json
from pathlib import Path
import sys
from urllib.parse import parse_qs, urlsplit

root = Path(__file__).resolve().parent
values = {}
for line in sys.stdin.read().splitlines():
    if " = " in line:
        key, value = line.split(" = ", 1)
        if value.startswith('"'):
            values[key] = json.loads(value)
url = values["url"]
body = values.get("data-binary", "")
with (root / "calls").open("a") as log:
    log.write(json.dumps({"url":url, "body":body}) + "\n")
parts = urlsplit(url)
if parts.netloc == "graph.microsoft.com":
    if "/mailFolders/" in parts.path:
        role = parts.path.rsplit("/", 1)[-1]
        result = {"id":{"inbox":"in","sentitems":"sent","drafts":"drafts","archive":"archive",
                        "deleteditems":"trash","junkemail":"junk"}[role]}
    elif parts.path.endswith("/mailFolders"):
        result = {"value":[{"id":"in","displayName":"Inbox"}]}
    elif parts.path.endswith("/messages"):
        query = parse_qs(parts.query)
        if "$skiptoken" in query:
            result = {"value":[{"id":"g3","subject":"Third","parentFolderId":"in"}]}
        else:
            result = {"value":[{"id":"g1","subject":"First","parentFolderId":"in"},
                               {"id":"g2","subject":"Second","parentFolderId":"in"}],
                      "@odata.nextLink":url + "&$skiptoken=next"}
            if (root / "evil").exists():
                result["@odata.nextLink"] = "https://evil.example/v1.0/me/messages?steal=1"
    else:
        sys.exit(1)
elif parts.netloc == "mail.example.test":
    if parts.path == "/session":
        result = {"apiUrl":"https://mail.example.test/api","primaryAccounts":{"urn:ietf:params:jmap:mail":"acct"}}
    elif parts.path == "/api":
        method, args, tag = json.loads(body)["methodCalls"][0]
        if method == "Mailbox/get":
            data = {"list":[{"id":"in","name":"Inbox","role":"inbox"},{"id":"trash","name":"Trash","role":"trash"}]}
        elif method == "Email/query":
            position = args["position"]
            ids = ["j1","j2","j3"]
            data = {"ids":ids[position:position+args["limit"]],"position":position,"total":3,
                    "queryState":"changed" if (root / "changed").exists() else "state"}
        elif method == "Email/get":
            data = {"list":[{"id":i,"threadId":"t"+i,"mailboxIds":{"in":True},"keywords":{},"subject":i}
                            for i in reversed(args["ids"])],"notFound":[]}
        else:
            sys.exit(1)
        result = {"methodResponses":[[method,data,tag]]}
    else:
        sys.exit(1)
else:
    sys.exit(1)
sys.stdout.write(json.dumps(result) + "\n200")
'''


class SearchPagesTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="bloodmail-search-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        curl = self.root / "curl"
        curl.write_text(FAKE_CURL)
        curl.chmod(0o755)
        self.env = {
            "PATH": str(self.root) + os.pathsep + os.environ["PATH"],
            "BLOODMAIL_GRAPH_TOKEN": "synthetic",
            "BLOODMAIL_JMAP_URL": "https://mail.example.test/session",
            "BLOODMAIL_JMAP_TOKEN": "synthetic",
        }

    def page(self, provider, request):
        return subprocess.run([str(ROOT / "bloodmail-provider"), provider, "search-page"],
                              input=json.dumps(request), text=True, capture_output=True, env=self.env, timeout=45)

    def success(self, provider, request):
        result = self.page(provider, request)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_graph_pages_and_untrusted_links(self):
        request = {"query":"invoice 雪","pageToken":"","pageSize":2}
        first = self.success("graph", request)
        self.assertEqual([m["id"] for m in first["messages"]], ["g1","g2"])
        self.assertTrue(first["nextPageToken"])
        next_request = dict(request, pageToken=first["nextPageToken"])
        second = self.success("graph", next_request)
        self.assertEqual([m["id"] for m in second["messages"]], ["g3"])
        self.assertEqual(second["nextPageToken"], "")
        for invalid in (dict(next_request, query="other"), dict(next_request, pageSize=3),
                        dict(next_request, pageToken="bad token")):
            self.assertNotEqual(self.page("graph", invalid).returncode, 0)
        (self.root / "evil").touch()
        self.assertNotEqual(self.page("graph", request).returncode, 0)
        calls = [json.loads(line) for line in (self.root / "calls").read_text().splitlines()]
        self.assertTrue(all(call["url"].startswith("https://graph.microsoft.com/") for call in calls))

    def test_jmap_pages_order_and_state_change(self):
        request = {"query":"invoice 雪","pageToken":"","pageSize":2}
        first = self.success("jmap", request)
        self.assertEqual([m["id"] for m in first["messages"]], ["j1","j2"])
        self.assertEqual(first["estimate"], 3)
        next_request = dict(request, pageToken=first["nextPageToken"])
        second = self.success("jmap", next_request)
        self.assertEqual([m["id"] for m in second["messages"]], ["j3"])
        self.assertEqual(second["nextPageToken"], "")
        (self.root / "changed").touch()
        self.assertNotEqual(self.page("jmap", next_request).returncode, 0)
        self.assertNotEqual(self.page("jmap", dict(next_request, query="other")).returncode, 0)
        self.assertNotEqual(self.page("graph", next_request).returncode, 0)


if __name__ == "__main__":
    unittest.main()
