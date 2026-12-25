#!/usr/bin/env python3
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

PROGRAM = os.environ.get("BLOODMAIL_TEST_GRAPH_BINARY", str(Path(__file__).with_name("bloodmail-provider")))

FAKE_CURL = r'''#!/usr/bin/env python3
import base64, json, os, sys, urllib.parse
from pathlib import Path
root=Path(__file__).resolve().parent
config={}
headers=[]
for line in sys.stdin.read().splitlines():
    if " = " not in line: continue
    key,value=line.split(" = ",1)
    if not value.startswith('"'): continue
    value=json.loads(value)
    if key=="header": headers.append(value)
    else: config[key]=value
url=urllib.parse.urlsplit(config["url"])
assert url.hostname=="graph.microsoft.com"
method=config["request"]
path=url.path.split("/me/messages",1)[1]
body=json.loads(config.get("data-binary","{}"))
db=root/"state.json"
state=json.loads(db.read_text()) if db.exists() else {}
with (root/"calls").open("a") as f: f.write(json.dumps([method,path,headers])+"\n")
status=200
result={}
if path=="" and method=="POST":
    id="draft"+str(len(state)+1)
    result=dict(body,id=id,isDraft=True,changeKey="v1",**{"@odata.etag":'W/"v1"'})
    state[id]=result
    if (root/"change-old").exists() and "draft1" in state and id!="draft1":
        state["draft1"]["changeKey"]="v2"
        state["draft1"]["@odata.etag"]='W/"v2"'
elif path.startswith("/"):
    pieces=path.strip("/").split("/")
    id=pieces[0]
    if id not in state: status=404
    elif len(pieces)>1 and pieces[1]=="attachments":
        result={"value":[dict(a,id="a"+str(i),isInline=a.get("isInline",False),
                  size=len(base64.b64decode(a["contentBytes"]))) for i,a in enumerate(state[id].get("attachments",[]))]}
    elif method=="DELETE" or (len(pieces)>1 and pieces[1]=="send") or method=="PATCH":
        if 'If-Match: '+state[id]["@odata.etag"] not in headers: status=412
        elif method=="DELETE": del state[id]; status=204
        elif method=="PATCH":
            state[id].update(body)
            state[id]["changeKey"]="v2"; state[id]["@odata.etag"]='W/"v2"'
            result=state[id]
        else: (root/"sent").write_text(id); status=202
    else: result=state[id]
else: status=400
db.write_text(json.dumps(state))
sys.stdout.write(json.dumps(result)+"\n"+str(status))
'''


class DraftFileEdits(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        curl = self.root / "curl"
        curl.write_text(FAKE_CURL)
        curl.chmod(0o755)
        self.env = {"PATH":str(self.root)+os.pathsep+os.environ["PATH"], "HOME":str(self.root),
                    "BLOODMAIL_GRAPH_TOKEN":"synthetic-token", "FAKE_GRAPH_DIR":str(self.root)}
        self.old = self.root / "old.bin"
        self.old.write_bytes(b"old\x00bytes")
        self.new = self.root / "new.bin"
        self.new.write_bytes(b"new\xffbytes")

    def call(self, *args, data, ok=True):
        run = subprocess.run([PROGRAM, "graph", *args], input=json.dumps(data), text=True,
                             capture_output=True, env=self.env, timeout=30)
        if ok: self.assertEqual(run.returncode, 0, run.stderr)
        else: self.assertNotEqual(run.returncode, 0)
        return json.loads(run.stdout) if ok else None

    def create(self):
        return self.call("draft", data={"recipient":"a@example.org", "body":"First", "attachments":[str(self.old)]})

    def edit(self, stamp, **changes):
        return dict({"recipient":"a@example.org", "body":"Edited", "draftId":stamp,
                     "draftRevision":"draft1", "draftOriginalFiles":[str(self.old)],
                     "attachments":[str(self.new)]}, **changes)

    def test_copy_and_delete_after_verified_save(self):
        first = self.create()
        saved = self.call("draft", data=self.edit(first["id"]))
        self.assertEqual(saved["draftRevision"], "draft2")
        self.assertEqual(saved["warning"], "")
        state = json.loads((self.root / "state.json").read_text())
        self.assertNotIn("draft1", state)
        self.assertIn("draft2", state)

    def test_stale_revision_or_changed_local_snapshot_never_writes(self):
        first = self.create()
        self.call("draft", data=self.edit(first["id"], draftRevision="different"), ok=False)
        self.old.write_bytes(b"changed")
        self.call("draft", data=self.edit(first["id"]), ok=False)
        state = json.loads((self.root / "state.json").read_text())
        self.assertEqual(list(state), ["draft1"])
        self.assertFalse(any(json.loads(line)[0] in ("DELETE", "PATCH")
                             for line in (self.root / "calls").read_text().splitlines()))

    def test_changed_original_is_kept_after_accepted_send(self):
        first = self.create()
        (self.root / "change-old").touch()
        edit = self.edit(first["id"])
        del edit["draftId"]
        sent = self.call("draft-send", first["id"], data=edit)
        self.assertTrue(sent["accepted"])
        self.assertEqual(sent["warning"], "older-copy")
        self.assertEqual((self.root / "sent").read_text(), "draft2")
        self.assertIn("draft1", json.loads((self.root / "state.json").read_text()))
        self.assertFalse(any(json.loads(line)[0]=="DELETE"
                             for line in (self.root / "calls").read_text().splitlines()))


if __name__ == "__main__":
    unittest.main()
