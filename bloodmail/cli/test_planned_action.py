"""Registered action plans and receipts against isolated synthetic providers."""
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parent

JMAP_TRANSPORT = r'''#!/usr/bin/python3
import base64, json, os, sys
from pathlib import Path
root = Path(__file__).resolve().parent.parent
if sys.argv[1:] == ["hey", "rpc-act"]:
    assert os.environ["BLOODMAIL_HEY_ACCOUNT"] == "me@example.org"
    with (root/"calls").open("a") as log: log.write(json.dumps(["hey",json.load(sys.stdin)])+"\n")
    print('{"ok":true}')
    sys.exit()
assert sys.argv[1:] == ["jmap", "rpc-transport"]
req = json.load(sys.stdin)
mail = "urn:ietf:params:jmap:mail"
core = "urn:ietf:params:jmap:core"
if req["verb"] == "session":
    result = {"capabilities":{core:{"maxObjectsInGet":2,"maxObjectsInSet":2},mail:{},
              "urn:stalwart:jmap":{}}, "primaryAccounts":{mail:"A"},
              "accounts":{"A":{"accountCapabilities":{mail:{"emailQuerySortOptions":["receivedAt"]}}}},
              "apiUrl":"https://mail.example.invalid/api"}
else:
    assert req["verb"] == "call"
    calls = json.loads(base64.b64decode(req["body"]))["methodCalls"]
    responses = []
    boxes = {"E1":{"I":True}, "E2":{"I":True}, "E3":{"R":True},
             "ET":{"T":True}, "EJ":{"J":True}, "ES":{"S":True}}
    for method, args, tag in calls:
        with (root/"calls").open("a") as log:
            log.write(json.dumps([method,args])+"\n")
        if method == "Mailbox/get":
            roles = [("I","inbox"),("R","archive"),("T","trash"),("J","junk"),("S","sent")]
            if (root/"no-archive").exists(): roles = [(i,r) for i,r in roles if r!="archive"]
            result = {"list":[{"id":i,"name":r,"role":r} for i,r in roles]}
        elif method == "Email/get":
            result = {"list":[{"id":i,"threadId":"T1","mailboxIds":boxes[i]}
                              for i in args["ids"] if i in boxes]}
        elif method == "Thread/get":
            ids = list(boxes)
            if (root/"bad-thread").exists(): ids.append(123)
            result = {"list":[{"id":"T1","emailIds":ids}]}
        elif method == "Email/set":
            ids = args["update"]
            if (root/"broken-receipt").exists():
                result = {"updated":{"alien":None},"notUpdated":{}}
            else:
                failed = "E2" if (root/"partial").exists() else None
                result = {"updated":{i:None for i in ids if i!=failed},
                          "notUpdated":{i:{"type":"forbidden"} for i in ids if i==failed}}
        else: raise AssertionError(method)
        responses.append([method,result,tag])
    result = {"methodResponses":responses}
raw = json.dumps(result).encode()
print(json.dumps({"status":200,"body":base64.b64encode(raw).decode(),"redirect":""}))
'''

GMAIL = r'''#!/usr/bin/python3
import json, os, sys
from pathlib import Path
root = Path(os.environ["BLOODMAIL_ROOT"])
assert sys.argv[1:] == ["--account","me@example.org","resource"]
req = json.load(sys.stdin)
with (root/"calls").open("a") as log: log.write(json.dumps(["gmail",req])+"\n")
if (root/"fail").exists(): sys.exit(1)
print(json.dumps({"id":req.get("id","")} if req["method"]=="trash" else {}))
'''

IMAP = r'''#!/usr/bin/python3
import json, os, sys
from pathlib import Path
root=Path(os.environ["BLOODMAIL_ROOT"])
method, account=sys.argv[1:]
p=json.load(sys.stdin)
with (root/"calls").open("a") as log: log.write(json.dumps([method,p])+"\n")
if method=="imap.folders":
    special={"\\trash":"Trash","\\archive":"Archive"}
    if (root/"no-archive").exists(): special.pop("\\archive")
    result={"special":special,"capabilities":[]}
else: result={}
print(json.dumps({"ok":True,"result":result}))
'''

GRAPH = r'''#!/usr/bin/python3
import json, os, sys
from pathlib import Path
root=Path(os.environ["BLOODMAIL_ROOT"])
req=json.load(sys.stdin)
with (root/"calls").open("a") as log: log.write(json.dumps(["graph",req])+"\n")
method=req["method"]; p=req["params"]
if method=="m365.verify":
    roles=[{}, {}, {}, {}, {}, None if (root/"no-archive").exists() else {}]
    result={"roles":roles,"refusals":{"archive":"unavailable"} if roles[5] is None else {}}
else:
    ids=p["ids"]; result={"succeeded":ids[:1] if (root/"partial").exists() else ids,
                          "failed":ids[1:] if (root/"partial").exists() else []}
print(json.dumps({"ok":True,"result":result}))
'''

def executable(path, source):
    path.write_text(source)
    path.chmod(0o700)


class PlannedActionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build = tempfile.TemporaryDirectory(prefix="bloodmail-plan-build-")
        cls.addClassCleanup(cls.build.cleanup)
        root = Path(cls.build.name)
        for src in HERE.glob("*.blood"):
            if src.is_file():
                shutil.copy2(src, root / src.name)
        subprocess.run(["blood", "build", "mailcli.main", "-o", "bloodmail-cli"], cwd=root, check=True)
        cls.binary = root / "bloodmail-cli"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="bloodmail-plan-fixture-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.mail = self.root / "bloodmail"; self.mail.mkdir(mode=0o700)
        self.gmail = self.root / "gmail"; self.gmail.mkdir(mode=0o700)
        (self.root / "cli").mkdir()
        (self.root / "providers").mkdir()
        (self.root / "bin").mkdir()
        (self.root / "bin" / "jq").symlink_to(shutil.which("jq"))
        executable(self.root / "bin" / "secret-tool", "#!/bin/sh\nexit 1\n")
        executable(self.root / "account-helper", '#!/bin/sh\nshift 2\nexec "$@"\n')
        executable(self.root / "providers" / "bloodmail-provider", JMAP_TRANSPORT)
        executable(self.root / "gmail" / "bloodmail-gmail", GMAIL)
        executable(self.root / "cli" / "imap_rpc_worker.py", IMAP)
        executable(self.root / "run-linux", "#!/usr/bin/python3\n" + GRAPH.split("\n", 1)[1])
        shutil.copy2(HERE / "jmap_rpc_worker.py", self.root / "cli")
        self.profile("jmap:0123456789abcdef", {"identityEmail":"me@example.org"})
        self.profile("imap:0123456789abcdef", {"fromAddress":"me@example.org"})
        self.profile("graph:0123456789abcdef", {"account":"me@example.org"})
        self.profile("hey", {"account":"me@example.org"})
        self.profile("account-me@example.org.json", {"email":"me@example.org"}, self.gmail)
        self.env = {"HOME":str(self.root), "XDG_DATA_HOME":str(self.root),
                    "BLOODMAIL_ROOT":str(self.root), "BLOODMAIL_DIR":str(self.mail),
                    "BLOODMAIL_GMAIL_DIR":str(self.gmail),
                    "BLOODMAIL_JMAP_URL":"https://mail.example.invalid/session",
                    "BLOODMAIL_JMAP_TOKEN":"synthetic", "PATH":str(self.root/"bin"),
                    "LD_LIBRARY_PATH":os.environ.get("LD_LIBRARY_PATH","")}

    def profile(self, name, data, directory=None):
        p = (directory or self.mail) / (name if name.endswith(".json") else name+".profile")
        p.write_text(json.dumps(data)); p.chmod(0o600)

    def cli(self, *args, ok=True):
        run = subprocess.run([self.binary, "--json", "--structured", *args], env=self.env,
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode == 0, ok, (run.stdout, run.stderr))
        return json.loads(run.stdout)

    def call(self, operation, ids, account, execute=False, ok=True):
        params = {"operation":operation, "ids":ids, "account":account, "execute":execute}
        run = subprocess.run([self.binary, "call", "mail.act", "--json"], input=json.dumps(params),
                             env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode == 0, ok, (run.stdout, run.stderr))
        return json.loads(run.stdout)

    def calls(self):
        p = self.root / "calls"
        return [json.loads(s) for s in p.read_text().splitlines()] if p.exists() else []

    def serve(self, operation, ids, account, execute=False):
        frame = {"jsonrpc":"2.0", "id":1, "method":"mail.act", "params":
                 {"operation":operation, "ids":ids, "account":account, "execute":execute}}
        run = subprocess.run([self.binary, "serve"], input=json.dumps(frame)+"\n", env=self.env,
                             capture_output=True, text=True, timeout=30, check=True)
        return json.loads(run.stdout)["result"]

    def test_jmap_conversation_scope_and_no_cache_required(self):
        account = "jmap:me@example.org"
        preview = self.call("archive", ["E1","E2","E1"], account)["result"]
        self.assertEqual(preview, {"dryRun":True,"executed":False,"operation":"archive",
            "accountId":account,"requestedIds":["E1","E2","E1"],"targetIds":["E1","E2"]})
        self.assertFalse(any(method=="Email/set" for method,_ in self.calls()))
        self.assertFalse((self.mail/"jmap-rpc-state").exists())
        self.assertEqual(self.cli("mark","read","E1","--account",account)["result"]["targetIds"],
                         ["E1","E2","E3","ES"])
        self.assertEqual(self.cli("mark","star","E1","--account",account)["result"]["targetIds"], ["E1"])
        self.assertEqual(self.cli("spam","E1","--account",account)["result"]["targetIds"], ["E1","E2","E3"])
        self.assertEqual(self.cli("trash","ET","--account",account)["result"]["targetIds"], ["ET"])

    def test_jmap_partial_and_malformed_acknowledgements(self):
        account="jmap:me@example.org"
        (self.root/"partial").touch()
        receipt=self.serve("archive",["E1"],account,True)
        self.assertEqual(receipt["targetIds"],["E1","E2"])
        self.assertEqual(receipt["succeededIds"],["E1"])
        self.assertEqual(receipt["failedIds"],["E2"])
        updates=[args["update"] for method,args in self.calls() if method=="Email/set"]
        self.assertEqual(updates,[{i:{"mailboxIds/R":True,"mailboxIds/I":None} for i in ("E1","E2")}])
        (self.root/"broken-receipt").touch()
        receipt=self.cli("archive","E1","--account",account,"--execute",ok=False)["result"]
        self.assertEqual(receipt["succeededIds"],[])
        self.assertEqual(receipt["failedIds"],["E1","E2"])

    def test_jmap_refusals_and_invalid_ids_never_mutate(self):
        account="jmap:me@example.org"
        (self.root/"no-archive").touch()
        self.assertEqual(self.call("archive",["E1"],account,True,False)["error"]["code"],"mail_action_unavailable")
        (self.root/"no-archive").unlink()
        (self.root/"bad-thread").touch()
        self.assertEqual(self.call("read",["E1"],account,True,False)["error"]["code"],"mail_action_invalid_target")
        (self.root/"bad-thread").unlink()
        self.assertEqual(self.call("read",["missing"],account,False,False)["error"]["code"],"mail_action_target_unknown")
        self.assertEqual(self.call("read",["E1","bad\u202e"],account,True,False)["error"]["code"],"invalid_params")
        self.assertFalse(any(method=="Email/set" for method,_ in self.calls()))

    def test_gmail_imap_and_graph_destinations_and_uncached_targets(self):
        gmail="me@example.org"
        self.assertEqual(self.call("star",["G1","G1","G2"],gmail)["result"]["targetIds"],["G1","G2"])
        self.assertFalse(self.calls())
        result=self.call("star",["G1","G2"],gmail,True)["result"]
        self.assertEqual(result["succeededIds"],["G1","G2"])
        self.assertEqual(self.calls()[-1][1]["method"],"batchModify")
        (self.root/"fail").touch()
        result=self.call("trash",["G1"],gmail,True,False)["result"]
        self.assertEqual(result["failedIds"],["G1"])
        imap="imap:me@example.org"
        self.assertEqual(self.call("archive",["42.7:Inbox"],imap,True)["result"]["succeededIds"],["42.7:Inbox"])
        self.assertEqual([c[0] for c in self.calls()[-2:]],["imap.folders","imap.modify"])
        (self.root/"no-archive").touch()
        self.assertEqual(self.call("archive",["42.7:Inbox"],imap,True,False)["error"]["code"],
                         "mail_action_destination_unavailable")
        graph="m365:me@example.org"
        gid=base64.b32encode(b"AAMkMessage12345").decode().lower().rstrip("=")
        self.assertEqual(self.call("archive",[gid],graph,True,False)["error"]["code"],"mail_action_unavailable")
        (self.root/"no-archive").unlink()
        self.assertEqual(self.call("archive",[gid],graph,True)["result"]["succeededIds"],[gid])

    def test_option_shaped_ids_remain_data(self):
        account = "me@example.org"
        preview = self.serve("star", ["--execute"], account)
        self.assertTrue(preview["dryRun"])
        self.assertEqual(preview["targetIds"], ["--execute"])
        self.assertFalse(self.calls())
        receipt = self.serve("star", ["--subject"], account, True)
        self.assertEqual(receipt["succeededIds"], ["--subject"])
        self.assertEqual(self.calls()[-1][1]["ids"], ["--subject"])
        direct = self.cli("--account", "gmail:me@example.org", "mark", "star", "--", "--execute")
        self.assertEqual(direct["result"]["requestedIds"], ["--execute"])
        self.assertTrue(direct["result"]["dryRun"])

    def test_capability_ceiling_and_hey_direct_spam(self):
        self.assertEqual(self.call("spam", ["42.7:Inbox"], "imap:me@example.org", True, False)
                         ["error"]["code"], "mail_action_unavailable")
        self.assertEqual(self.call("archive", ["12:34"], "hey:me@example.org", True, False)
                         ["error"]["code"], "mail_action_unavailable")
        self.assertFalse(self.calls())
        preview = self.serve("spam", ["12:34"], "hey:me@example.org")
        self.assertEqual(preview["targetIds"], ["12:34"])
        self.assertFalse(self.calls())
        receipt = self.serve("spam", ["12:34"], "hey:me@example.org", True)
        self.assertEqual(receipt["succeededIds"], ["12:34"])
        self.assertEqual(self.calls(), [["hey", {"verb":"spam", "ids":["12:34"]}]])

    def test_cache_lock_and_reconciliation(self):
        import fcntl
        cache=self.mail/"mail.json"; lock=self.mail/"mail.json.lock"
        cache.write_text(json.dumps({"messages":[{"id":"G1","account":"gmail:me@example.org",
            "sender":"Ada","subject":"Test","body":"Body","folder":"Inbox","unread":True},
            {"id":"G1","account":"other","sender":"Other","subject":"Other","body":"Other"}]}))
        cache.chmod(0o600); lock.touch(mode=0o600)
        with lock.open("r+") as held:
            fcntl.flock(held,fcntl.LOCK_EX|fcntl.LOCK_NB)
            self.assertEqual(self.call("read",["G1"],"me@example.org",True,False)["error"]["code"],
                             "cache_busy_or_unavailable")
            self.assertFalse(self.calls())
        self.assertEqual(self.call("read",["G1"],"me@example.org",True)["result"]["succeededIds"],["G1"])
        rows=json.loads(cache.read_text())["messages"]
        self.assertFalse(rows[0]["unread"]); self.assertEqual(rows[1]["account"],"other")

if __name__=="__main__":
    unittest.main()
