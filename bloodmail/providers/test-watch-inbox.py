#!/usr/bin/env python3
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent
PROVIDER = Path(os.environ.get("WATCH_PROVIDER_BIN", ROOT / "bloodmail-provider.bin"))

CURL = r'''#!/usr/bin/python3
import json, os, sys
from pathlib import Path
config = {}
for line in sys.stdin.read().splitlines():
    if " = " in line:
        key, value = line.split(" = ", 1)
        if value.startswith('"'):
            config[key] = json.loads(value)
url, method = config["url"], config["request"]
root = Path(__file__).resolve().parent
with (root / "calls").open("a") as log:
    log.write(json.dumps([method, url, config.get("data-binary", "")]) + "\n")
bad = (root / "bad").exists()
configured = (root / "limit").read_text() if (root / "limit").exists() else "50"
limit = int(configured) if configured.isdigit() and 10 <= int(configured) <= 100 else 50
if "graph.microsoft.com" in url:
    assert method == "GET" and "/mailFolders/inbox/messages?" in url
    assert "isRead%20eq%20false" in url
    assert "$top=" + str(limit) + "&" in url
    row = {"id":"g1", "conversationId":"thread", "subject":"Graph",
           "from":{"emailAddress":{"address":"ada@example.test"}},
           "receivedDateTime":"2026-12-25T12:00:00Z", "isRead":False, "bodyPreview":"Preview"}
    result = {"value":[row, row] if bad else [row]}
elif method == "GET":
    result = {"apiUrl":"https://jmap.example.test/api", "primaryAccounts":{"urn:ietf:params:jmap:mail":"account"}}
else:
    body = json.loads(config["data-binary"])
    method_name, args, tag = body["methodCalls"][0]
    if method_name == "Mailbox/get":
        answer = {"list":[{"id":"in", "name":"Inbox", "role":"inbox"}]}
    elif method_name == "Email/query":
        assert args["filter"] == {"inMailbox":"in", "notKeyword":"$seen"}
        assert args["limit"] == limit
        answer = {"ids":["j1"], "queryState":"state"}
    elif method_name == "Email/get":
        assert args["fetchTextBodyValues"] is False and args["fetchHTMLBodyValues"] is False
        row = {"id":"j1", "threadId":"thread", "mailboxIds":{"in":True}, "keywords":{},
               "from":[{"email":"ada@example.test"}], "subject":"JMAP",
               "receivedAt":"2026-12-25T12:00:00Z", "preview":"Preview"}
        answer = {"list":[row, row] if bad else [row], "notFound":[]}
    else:
        raise AssertionError(method_name)
    result = {"methodResponses":[[method_name, answer, tag]]}
sys.stdout.write(json.dumps(result) + "\n200")
'''

HEY = r'''#!/usr/bin/python3
import json, os, sys
from pathlib import Path
assert sys.argv[1:] == ["box", "imbox", "--json", "--limit", "100"]
row = {"id":12, "app_url":"https://app.hey.com/topics/34", "name":"HEY",
       "seen":False, "creator":{"email_address":"ada@example.test", "name":"Ada"},
       "active_at":"2026-12-25T12:00:00Z", "summary":"Preview"}
print(json.dumps({"ok":True, "data":{"postings":[row, row] if (Path(__file__).resolve().parent / "bad").exists() else [row]}}))
'''


class WatchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name, script in [("curl", CURL), ("hey", HEY)]:
            path = self.root / name
            path.write_text(script)
            path.chmod(0o755)
        self.env = {"PATH":str(self.root) + ":/usr/bin:/bin", "HOME":str(self.root),
                    "BLOODMAIL_GRAPH_TOKEN":"synthetic", "BLOODMAIL_JMAP_TOKEN":"synthetic",
                    "BLOODMAIL_JMAP_URL":"https://jmap.example.test/.well-known/jmap"}

    def run_watch(self, provider, bad=False, limit=None):
        env = dict(self.env)
        if limit is not None:
            env["BLOODMAIL_WATCH_LIMIT"] = str(limit)
            (self.root / "limit").write_text(str(limit))
        if bad:
            (self.root / "bad").touch()
        try:
            return subprocess.run([PROVIDER, provider, "watch-inbox"], env=env, text=True,
                                  capture_output=True, timeout=20)
        finally:
            (self.root / "bad").unlink(missing_ok=True)
            (self.root / "limit").unlink(missing_ok=True)

    def test_bounded_unread_metadata(self):
        for provider, identity in [("graph","g1"), ("jmap","j1"), ("hey","12:34")]:
            with self.subTest(provider=provider):
                result = self.run_watch(provider)
                self.assertEqual(result.returncode, 0, result.stderr)
                messages = json.loads(result.stdout)["messages"]
                self.assertEqual(len(messages), 1)
                self.assertEqual(messages[0]["id"], identity)
                self.assertEqual(messages[0]["folder"], "Inbox")
                self.assertTrue(messages[0]["unread"])
                self.assertEqual(messages[0]["body"], "Preview")

    def test_duplicate_server_rows_fail_closed(self):
        for provider in ["graph", "jmap", "hey"]:
            with self.subTest(provider=provider):
                self.assertNotEqual(self.run_watch(provider, bad=True).returncode, 0)

    def test_configured_watch_limit_and_invalid_fallback(self):
        for limit in (10, 75, 100, 101, "invalid"):
            for provider in ("graph", "jmap"):
                with self.subTest(provider=provider, limit=limit):
                    result = self.run_watch(provider, limit=limit)
                    self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
