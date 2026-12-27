#!/usr/bin/env python3
"""Run all upstream backend-api.json contracts against isolated BloodMail."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CASES = json.loads((ROOT / "tests/fixtures/backend-api.json").read_text())["contractCases"]


def at(result, path):
    if path:
        for key in path.split("."):
            if isinstance(result, list):
                result = len(result) if key == "length" else result[int(key)]
            else:
                result = result[key]
    return result


def private(path, data):
    path.write_text(json.dumps(data))
    path.chmod(0o600)


class BackendContract(unittest.TestCase):
    def test_method_inventory(self):
        upstream=json.loads((ROOT / "tests/fixtures/backend-api.json").read_text())
        info=self.request("system.info",{})["result"]
        self.assertEqual(info["apiVersion"],upstream["apiVersion"])
        self.assertCountEqual(info["methods"],upstream["methods"])

    def test_reject_untrusted_event_fields(self):
        p=dict(accountId="a",jobs=[dict(kind="events",accountId="a",id="x",
               messageId="m",state="done",events=[dict(title="Dinner",startMs=1,shell="invalid")])])
        self.assertEqual(self.request("agent.jobsProjection",p)["error"]["message"],"agent_invalid_jobs")

    def seed_history(self):
        # Ten private, completed turns in one conversation for the upstream
        # transcript paging and watched-job cases. No agent process is started.
        root = self.mail / "agent-rpc"
        root.mkdir(mode=0o700, exist_ok=True)
        parent = ""
        for i in range(10):
            key = f"{i+1:032x}"
            path = root / key
            path.mkdir(mode=0o700)
            private(path / "job.json",dict(id=key,conversationId=f"{1:032x}",state="done",
                    sessionId="11111111-2222-3333-4444-555555555555",createdOrder=i+1,
                    kind="message",accountId="contract-account",messageId="42"))
            private(path / "payload.json",dict(prompt=f"question-{i}",parent=parent))
            private(path / "turn-1.ready",dict(answer=f"answer-{i}"))
            parent = key

    def fake_keyring(self):
        # No session bus or system helper. Verify the only secret channel is stdin.
        tool = self.home / "secret-tool"
        tool.write_text("""#!/usr/bin/python3
import os, pathlib, re, sys
verb, *args = sys.argv[1:]
if verb == 'store':
    assert args.pop(0) == '--label=BloodMail CLI credential'
assert args[:3] == ['application','bloodmail-rpc','credential-key']
assert len(args)==4 and re.fullmatch('[0-9a-f]{64}',args[3])
p = pathlib.Path(os.environ['HOME']) / args[3]
if verb=='store':
    with open(p, 'wb', opener=lambda path, flags: os.open(path, flags, 0o600)) as f:
        f.write(sys.stdin.buffer.read())
elif not p.exists():
    sys.exit(1)
elif verb=='lookup':
    sys.stdout.buffer.write(p.read_bytes())
else:
    assert verb=='clear'
    p.unlink()
""")
        tool.chmod(0o700)
        self.env["PATH"] = str(self.home)

    def test_keyring_roundtrip(self):
        self.fake_keyring()
        key = dict(kind="google-refresh-token",accountId="test@example.org",clientId="private")
        secret = "synthetic token\nwith whitespace "
        def run(op, **changes):
            return self.request("credentials."+op,dict(key,**changes))["result"]
        self.assertEqual(run("get"),{"found":False})
        self.assertEqual(run("put",secret=secret),{"stored":True})
        self.assertEqual(run("get",clientId="other"),{"found":False})
        self.assertEqual(run("get"),{"found":True,"secret":secret})
        self.assertEqual(run("delete"),{"deleted":True})
        self.assertEqual(run("get"),{"found":False})

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.home = root
        self.mail = root / "data"
        self.mail.mkdir(mode=0o700)
        self.gmail = root / "gmail"
        self.gmail.mkdir(mode=0o700)
        # Only the local parser is visible. A refusal must never reach a provider.
        (root / "imap").mkdir()
        shutil.copy2(ROOT / "imap/bloodmail-imap",root / "imap/bloodmail-imap")
        self.env = dict(HOME=str(root), PATH="", BLOODMAIL_DIR=str(self.mail),
                        BLOODMAIL_ROOT=str(root), BLOODMAIL_GMAIL_DIR=str(self.gmail),
                        LD_LIBRARY_PATH=os.environ.get("LD_LIBRARY_PATH",""))

    def register(self):
        private(self.gmail / "account-contract@example.org.json",dict(email="contract@example.org"))
        for key in ("imap","outlook","hey","graph"):
            private(self.mail / (key+".profile"),dict(account="sender@example.org",fromAddress="sender@example.org"))
        private(self.mail / "imap:1111111111111111.profile",
                dict(fromAddress="named@example.org",displayName="Jane Example"))

    def request(self,method,params):
        data = json.dumps(dict(id=1,jsonrpc="2.0",method=method,params=params))+"\n"
        r = subprocess.run([ROOT / "cli/bloodmail-cli","serve"],input=data,text=True,env=self.env,
                           capture_output=True,timeout=12)
        self.assertEqual(r.returncode,0,r.stderr)
        replies = [json.loads(line) for line in r.stdout.splitlines()]
        if method.startswith("outbox."):
            for event in replies[1:]:
                self.assertEqual(event["method"],"outbox.changed")
                self.assertNotIn("payload",json.dumps(event))
                self.assertNotIn("lease",json.dumps(event))
            replies = replies[:1]
        if method in ("gmail.trash","gmail.batchModify"):
            self.assertEqual(len(replies),2,replies)
            self.assertEqual(replies[1]["method"],"gmail.settled")
            self.assertFalse(replies[1]["params"]["ok"])  # No provider in this sandbox
            self.assertEqual(replies[1]["params"]["ticket"],replies[0]["result"]["ticket"])
        else:
            self.assertEqual(len(replies),1)
        return replies[0]

    def test_reference(self):
        revision = None
        total = 0
        cases = CASES
        # Empty-home mail contracts are run before adding the synthetic registry.
        for seeded in (False, True):
            if seeded:
                self.register()
            for case in cases:
                if seeded == (case.get("equals",{}).get("message")=="mail_account_unknown"):
                    continue
                method = case["method"]
                params = case["params"].copy()
                if method=="agent.jobShow" and "before" not in params:
                    self.seed_history()
                if method=="compose.recoverySave" and "expectedRevision" not in params:
                    self.assertTrue(revision)
                    params["expectedRevision"]=revision
                total += 1
                with self.subTest(name=case["name"]):
                    reply=self.request(method,params)
                    if "errorCode" in case:
                        self.assertEqual(reply.get("error",{}).get("code"),case["errorCode"],reply)
                        result=reply["error"]
                    else:
                        self.assertIn("result",reply)
                        result=reply["result"]
                        if method.startswith("compose."):
                            revision=result["revision"]
                    for k,v in case.get("equals",{}).items():
                        self.assertEqual(at(result,k),v,k)
                    for k,v in case.get("types",{}).items():
                        self.assertIsInstance(at(result,k),{"object":dict,"array":list,"string":str,"boolean":bool,"number":(int,float)}[v])
        print(f"{total} upstream backend cases exercised")
        self.assertEqual(total,len(cases))

    def test_recovery_conflict(self):
        start=self.request("compose.recoveryRead",{})["result"]["revision"]
        p={"expectedRevision":start,"record":{"version":1,"active":True,"draft":{"subject":"First"}}}
        saved=self.request("compose.recoverySave",p)["result"]
        p["record"]["draft"]["subject"]="Stale"
        self.assertEqual(self.request("compose.recoverySave",p)["error"]["message"],"recovery_conflict")
        self.assertEqual(self.request("compose.recoveryRead",{})["result"],saved)
        self.assertEqual((self.mail / "compose-recovery.json").stat().st_mode & 0o777,0o600)

if __name__ == "__main__":
    unittest.main()
