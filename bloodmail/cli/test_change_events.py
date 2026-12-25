"""Check a persistent reader against a second, isolated writer."""
import json
import select
import subprocess
import unittest
import test_contract
import test_outbox_rpc

class Changes(unittest.TestCase):
    def setUp(self):
        test_outbox_rpc.Outbox.setUp(self)
        self.proc = subprocess.Popen([test_contract.ROOT / "cli/bloodmail-cli", "serve"],
            env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)

    def tearDown(self):
        self.proc.stdin.close()
        self.proc.wait(timeout=6)
        self.proc.stdout.close()
        self.proc.stderr.close()
        test_outbox_rpc.Outbox.tearDown(self)
        self.assertEqual(self.proc.returncode, 0)

    def read(self):
        self.assertTrue(select.select([self.proc.stdout], [], [], 6)[0])
        return json.loads(self.proc.stdout.readline())

    def request(self, method, **params):
        frame = dict(jsonrpc="2.0", id=1, method=method, params=params)
        self.proc.stdin.write((json.dumps(frame)+"\n").encode())
        reply = self.read()
        self.assertEqual(reply.get("id"), 1, reply)
        return reply["result"]

    def test_account_revision_only(self):
        first = self.request("accounts.read")
        registry = dict(version=1, accounts=[dict(email="private@example.org")], clientSecret="hidden")
        saved = test_contract.BackendContract.request(self, "accounts.save",
            dict(registry=registry,revision=first["revision"]))["result"]
        self.assertEqual(self.read(),dict(jsonrpc="2.0",method="accounts.changed",
                                         params=dict(revision=saved["revision"])))

    def test_outbox_settlement_while_idle(self):
        receipt = self.request("outbox.enqueue", accountId="contract@example.org",provider="gmail",
            payload=dict(raw="aGVsbG8"),sendId="sandbox", delaySeconds=1)
        event = self.read()
        self.assertEqual(event,dict(jsonrpc="2.0",method="outbox.changed",params=receipt["snapshot"]))
        for _ in range(3):
            self.assertNotIn("payload",json.dumps(event))
            self.assertNotIn("lease",json.dumps(event))
            if event["params"]["entries"][0]["state"]=="sent":
                break
            event=self.read()
            self.assertEqual(event["method"],"outbox.changed")
        self.assertEqual(event["params"]["entries"][0]["state"],"sent")
        self.assertEqual(len(self.log.read_text().splitlines()),1)

if __name__ == "__main__":
    unittest.main()
