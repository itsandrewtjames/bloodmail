"""Durable sends with a synthetic executable and isolated profiles only."""
import json
from pathlib import Path
import time
import unittest
import test_contract

class Outbox(unittest.TestCase):
    def setUp(self):
        test_contract.BackendContract.setUp(self)
        test_contract.BackendContract.register(self)
        self.root = self.mail / "outbox-rpc"
        self.log = self.home / "requests"
        helper = self.gmail / "bloodmail-gmail"
        helper.write_text("""#!/usr/bin/python3
import json, os, sys
from pathlib import Path
assert sys.argv[1:]==['--account','contract@example.org','resource']
req=json.load(sys.stdin)
with (Path(os.environ['HOME'])/'requests').open('a') as f:
    f.write(json.dumps(req)+'\\n')
if req.get('raw')=='bG9zdA':
    sys.exit(1)
if req.get('raw')=='aW52YWxpZA':
    print('{}')
    sys.exit(0)
print(json.dumps({'id':'ok','sensitive':'hidden'}))
""")
        helper.chmod(0o700)

    request = test_contract.BackendContract.request

    def op(self, method, **fields):
        r=self.request("outbox."+method,dict(accountId="contract@example.org",**fields))
        return r.get("result",r.get("error"))

    def enqueue(self,key,delay=60,body="aGVsbG8"):
        return self.op("enqueue",provider="gmail",sendId=key,delaySeconds=delay,payload=dict(raw=body))

    def wait(self,key,expected):
        for _ in range(80):
            state=self.op("snapshot",sendId=key)["entries"][0]
            if state["state"]==expected:
                return state
            time.sleep(.05)
        self.fail(state)

    def tearDown(self):
        for _ in range(40):
            if not list(self.root.glob("*.lease")):
                break
            time.sleep(.03)

    def test_abandon_cancels_queued_messages(self):
        self.enqueue("one")
        self.enqueue("two")
        rows = self.op("abandon")["snapshot"]["entries"]
        self.assertEqual([row["state"] for row in rows], ["cancelled", "cancelled"])
        self.assertFalse(self.log.exists())

    def test_undo_and_privacy(self):
        r=self.enqueue("one")
        self.assertEqual(r["snapshot"]["entries"][0]["state"],"queued")
        self.assertNotIn("payload",r["snapshot"]["entries"][0])
        self.assertEqual(self.op("snapshot",includePayloads=True)["message"],"outbox_payload_id_required")
        self.assertEqual(self.op("forget",sendId="one")["message"],"outbox_not_finished")
        self.assertEqual(self.op("undo")["id"],"one")
        saved=self.op("snapshot",sendId="one",includePayloads=True)["entries"][0]
        self.assertEqual(saved["payload"],dict(raw="aGVsbG8"))
        self.assertEqual(saved["state"],"cancelled")
        self.assertFalse(self.op("forget",sendId="one")["snapshot"]["entries"])
        self.assertFalse(self.log.exists())
        self.assertEqual((self.root/"entries.json").stat().st_mode & 0o777,0o600)

    def test_order_duplicate_and_unknown(self):
        self.enqueue("one")
        self.assertTrue(self.enqueue("one")["duplicate"])
        self.assertEqual(self.enqueue("one",body="bG9zdA")["message"],"outbox_send_id_conflict")
        self.enqueue("two",0,"bG9zdA")
        time.sleep(.35)
        self.assertFalse(self.log.exists())
        self.op("flush")
        self.assertEqual(self.wait("one","sent")["result"],{"id":"ok"})
        self.wait("two","unknown")
        self.assertTrue(self.enqueue("two",0,"bG9zdA")["duplicate"])
        self.assertEqual([json.loads(line)["raw"] for line in self.log.read_text().splitlines()],["aGVsbG8","bG9zdA"])

    def test_crash_recovery(self):
        self.root.mkdir(mode=0o700)
        rows=[dict(id=key,accountId="contract@example.org",provider="gmail",state=key,
                   payload=dict(raw="aGVsbG8"),lease="0"*32) for key in ("queued","sending")]
        (self.root/"entries.json").write_text(json.dumps(dict(revision=4,entries=rows)))
        got=self.op("snapshot")
        self.assertEqual([r["state"] for r in got["entries"]],["cancelled","unknown"])
        self.assertEqual(got["revision"],5)
        self.assertFalse(self.log.exists())

    def test_unconfirmed_receipt_never_removes_a_draft(self):
        self.op("enqueue",provider="gmail",sendId="unconfirmed",delaySeconds=0,
                payload=dict(raw="aW52YWxpZA",draftId="draft123"))
        state=self.wait("unconfirmed","unknown")
        self.assertNotIn("result",state)
        saved=self.op("snapshot",sendId="unconfirmed",includePayloads=True)["entries"][0]
        self.assertEqual(saved["payload"]["draftId"],"draft123")
        self.assertEqual(len(self.log.read_text().splitlines()),1)

    def test_confirmed_send_retains_unversioned_draft(self):
        self.op("enqueue",provider="gmail",sendId="retained",delaySeconds=0,
                payload=dict(raw="aGVsbG8",draftId="draft123"))
        state=self.wait("retained","sent")
        self.assertIn("warning",state["result"])
        self.assertNotIn("draftRemoved",state["result"])
        self.assertEqual(len(self.log.read_text().splitlines()),1)

    def test_malformed_parked_fields_never_reach_provider(self):
        for key, extra in (("thread", dict(threadId=12)),
                           ("files", dict(attachments=["/private/file"])),
                           ("draft", dict(draftId=42))):
            self.op("enqueue", provider="gmail", sendId=key, delaySeconds=0,
                    payload=dict(raw="aGVsbG8", **extra))
            self.wait(key, "failed")
        self.assertFalse(self.log.exists())

if __name__ == "__main__":
    unittest.main()
