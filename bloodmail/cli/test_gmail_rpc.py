"""Real native provider behind the RPC server, synthetic keyring and HTTP only."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "gmail/tests"))
import test_provider


class GmailRPC(unittest.TestCase):
    def setUp(self):
        fixture = test_provider.ProviderTest()
        fixture.setUp()
        (fixture.bin / "chmod").symlink_to("/usr/bin/chmod")
        self.addCleanup(fixture.doCleanups)
        self.root = fixture.root
        self.env = fixture.env
        self.env.update(PATH=str(fixture.bin), HOME=str(self.root), BLOODMAIL_ROOT=str(ROOT),
                        BLOODMAIL_DIR=str(self.root), MOCK_SEARCH_PAGE="1")
        fixture.connect()
        self.log = Path(self.env["MOCK_LOG"])

    def rpc(self, *requests):
        data = "".join(json.dumps(dict(id=i, jsonrpc="2.0", method="gmail."+name,
                                        params=dict(accountId="me@example.com", **p)))+"\n"
                       for i, (name, p) in enumerate(requests))
        result = subprocess.run([ROOT / "cli/bloodmail-cli", "serve"], env=self.env,
                                text=True, capture_output=True, input=data, timeout=30, check=True)
        return [json.loads(line) for line in result.stdout.splitlines()]

    def test_read(self):
        replies = self.rpc(("profile", {}), ("list", dict(query="a & b", pageSize=2)),
                           ("list", dict(pageToken="page+2")), ("sendAs", {}),
                           ("threadDrafts", dict(threadId="thread1")))
        profile, first, second, senders, drafts = [r["result"] for r in replies]
        self.assertEqual(profile["email"], "me@example.com")
        self.assertEqual(first, dict(ids=["m1"],threadIds=[""],nextPageToken="page+2",estimate=4))
        self.assertEqual(second["ids"], ["m2"])
        self.assertIn("pageToken=page%2B2", self.log.read_text())
        self.assertTrue(senders[0]["isPrimary"])
        self.assertFalse(any("pending" in a["email"] for a in senders))
        self.assertIn("drafts", drafts)

    def test_queue(self):
        replies = self.rpc(("trash", dict(id="m1")), ("batchModify",
                           dict(ids=["m1","m2"],addLabelIds=["STARRED"],removeLabelIds=["UNREAD"])))
        self.assertEqual(len(replies), 4, replies)
        for index in (0,2):
            ticket = replies[index]["result"]["ticket"]
            event = replies[index+1]
            self.assertEqual(event["method"], "gmail.settled")
            self.assertEqual(event["params"]["ticket"],ticket)
            self.assertTrue(event["params"]["ok"],event)
        self.assertNotEqual(replies[0]["result"],replies[2]["result"])
        req = json.loads(self.log.read_text().splitlines()[-1])
        self.assertTrue(req["url"].endswith("/messages/batchModify"))
        self.assertEqual(json.loads(req["body"])["ids"],["m1","m2"])

    def test_invalid(self):
        before = self.log.read_text()
        replies = self.rpc(("trash",dict(id="../profile")),("batchModify",dict(ids=[])),
                           ("deleteDraft",dict(id="a",extra=True)),("send",dict(raw="!")),
                           ("read",dict(id="x",full=1)),("list",dict(pageSize=101)))
        self.assertEqual([r["error"]["code"] for r in replies], [-32602]*6)
        self.assertEqual(before,self.log.read_text())


if __name__ == "__main__":
    unittest.main()
