#!/usr/bin/env python3
"""Exercise an isolated CLI and parser build with synthetic mail only."""
import base64
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "cli/bloodmail-cli"

def encode(data):
    return base64.urlsafe_b64encode(data).decode().rstrip("=")

class Methods(unittest.TestCase):
    def test_identities_and_threads(self):
        boxes = [dict(id="x",ready=True,aliases=[dict(email="A@example.org"),dict(email="a@example.org")]),
                 dict(id="y",ready=True,email="a@example.org"),dict(id="z",ready=True,canSend=False,email="z@example.org")]
        choices = self.call("account.identities",dict(mailboxes=boxes))["identities"]
        self.assertEqual([row["accountId"] for row in choices], ["x","y"])
        message = dict(id="b",labelIds=["SENT","UNREAD","STARRED"])
        req = dict(operation="seed",thread=dict(id="t",memberIds=["a","b","c"]),selectedId="b",
                   mailboxKey="starred",mailboxes=[dict(key="sent",label="Sent")],
                   conversations=True,messages=[message],previewMessages=[dict(id="a")])
        result = self.call("account.conversation",req)
        self.assertEqual(result["missing"],["c"])
        self.assertEqual(result["caption"],"3 messages · 1 unread")
        self.assertEqual(result["navigation"]["b"],dict(previous="c",next="a",neighbor="c"))
        self.assertEqual(result["stops"][1]["mailbox"],"Sent")
        self.assertTrue(result["stops"][1]["flagged"])
        self.assertTrue(result["showsRail"])
        req.update(operation="select",selectedId="missing")
        self.assertIsNone(self.call("account.conversation",req)["thread"])

    def test_registry(self):
        first=self.call("accounts.read",{})
        accounts = [dict(email="me@example.org"),dict(provider="imap",imap=dict(username="me@example.org"))]
        reg=dict(version=1,accounts=accounts,activeId="imap:me@example.org")
        write=dict(registry=reg,revision=first["revision"])
        version=self.call("accounts.save",write)["revision"]
        self.assertEqual(self.call("accounts.save",write,False),"accounts_conflict")
        self.assertEqual(self.call("accounts.list",{})["activeId"],"imap:me@example.org")
        self.assertEqual(self.call("accounts.read",{})["registry"],reg)
        accounts.pop()
        write.update(revision=version)
        self.assertEqual(self.call("accounts.save",write,False),"accounts_unexpected_removal")
        write.update(releasedIds=["imap:me@example.org"])
        self.call("accounts.save",write)
        self.assertEqual((self.root/"rpc-accounts.json").stat().st_mode & 0o777,0o600)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.env = {"HOME": folder.name, "BLOODMAIL_ROOT": str(ROOT), "BLOODMAIL_DIR": folder.name,
                    "PATH": "", "LD_LIBRARY_PATH": os.environ.get("LD_LIBRARY_PATH", "")}
        self.mail = self.root / "mail.json"
        self.mail.write_text(json.dumps({"messages": [{"id":"one", "account":"imap", "folder":"Inbox",
            "sender":"Example", "subject":"Review", "body":"Draft note", "unread":True}]}))
        self.mail.chmod(0o600)
        (self.root / "mail.json.lock").touch(mode=0o600)

    def call(self, method, params, ok=True):
        r = subprocess.run([CLI, "call", method, "--json"], input=json.dumps(params), text=True,
                           capture_output=True, timeout=12, env=self.env)
        self.assertEqual(r.returncode, 0 if ok else 1, (r.stdout, r.stderr))
        self.assertFalse(r.stderr)
        reply = json.loads(r.stdout)
        return reply["result"] if ok else reply["error"]["code"]

    def pipe(self, inputs):
        text = "".join(json.dumps(dict(jsonrpc="2.0",id=i,method=m,params=p))+"\n" for i,(m,p) in enumerate(inputs))
        r = subprocess.run([CLI, "serve"], input=text, text=True, capture_output=True, timeout=15, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = [json.loads(v) for v in r.stdout.splitlines()]
        self.assertEqual([v["id"] for v in rows],list(range(len(inputs))),r.stdout)
        return rows

    def test_attachment_upload_and_owned_cleanup(self):
        self.env.update(XDG_RUNTIME_DIR=str(self.root), XDG_DOWNLOAD_DIR=str(self.root))
        raw = b"sample file"
        rows = self.pipe([("upload.begin", {"size": len(raw)}),
                          ("upload.append", dict(upload="upload-1", offset=0, data=encode(raw))),
                          ("attachment.storeUpload", dict(upload="upload-1", filename="sample.txt", open=False)),
                          ("system.quit", {})])
        self.assertEqual(Path(rows[2]["result"]["path"]).read_bytes(), raw)
        self.assertTrue(rows[3]["result"]["quitReady"])
        staged = self.root / "bloodmail-rpc-attachments" / "paste-20260101-120000-1.png"
        staged.parent.mkdir(mode=0o700)
        staged.write_bytes(raw)
        staged.chmod(0o600)
        self.assertTrue(self.call("attachment.forget", {"path": str(staged)})["ok"])
        self.assertFalse(staged.exists())

    def test_google_contacts_without_consent(self):
        self.env["PATH"] = "/usr/bin"
        self.env["BLOODMAIL_GMAIL_DIR"] = str(self.root)
        profile = self.root / "account-me@example.org.json"
        profile.write_text(json.dumps({"email": "me@example.org"}))
        profile.chmod(0o600)
        self.assertEqual(self.call("contacts.google", {"accountId": "me@example.org"}),
                         {"granted": False, "contacts": []})

    def test_send_attachment_preflight(self):
        file = self.root / "upload"
        file.write_bytes(b"sample")
        request = dict(to=["reader@example.test"], body="Review")
        def refuse(error, **overrides):
            entry = dict(path=str(file), name="notes.txt", size=6)
            entry.update(overrides)
            self.assertEqual(self.call("mail.send", dict(request, attachments=[entry]), False), error)
        refuse("mail_send_attachment_changed", size=7)
        refuse("mail_send_attachment_name", name="../notes.txt")
        refuse("invalid_params", name=None)
        refuse("invalid_params", other=True)
        link = self.root / "link"
        link.symlink_to(file)
        refuse("mail_send_attachment_not_regular", path=str(link))
        self.assertEqual(file.read_bytes(), b"sample")

    def test_guarded_calls(self):
        self.assertIn("gmail", [provider["id"] for provider in self.call("providers.list", {})])
        before = self.mail.read_bytes()
        self.assertIn("mail.act", self.call("system.info", {})["methods"])
        self.assertEqual(self.call("accounts.list", {})["accounts"][0]["id"], "imap")
        self.assertEqual(self.call("mail.read", {"id":"one"})["message"]["summary"]["subject"],"Review")
        self.assertEqual(self.call("mail.list", {})["messages"][0]["id"], "one")
        for op in ("read","unread","star","unstar","archive","trash","spam"):
            action=self.call("mail.act", {"operation":op,"ids":["one"]})
            self.assertTrue(action["dryRun"])
        self.assertTrue(self.call("mail.send", {"to":["reader@example.test"], "body":"Synthetic"})["dryRun"])
        for p in ({"operation":"star","ids":["--execute"]}, {"execute": True, "unknown": True}):
            self.assertEqual(self.call("mail.act", p, False), "invalid_params")
        self.assertEqual(self.mail.read_bytes(), before)

    def test_consumption_and_offset(self):
        raw = b"Subject: Hi\r\n\r\nBody"
        expected = self.call("message.parse", {"raw":encode(raw)})
        self.assertEqual(expected["headers"][0]["value"], "Hi")
        ref = {"upload":"upload-1"}
        rows = self.pipe([("upload.begin", {"size":len(raw)}),
                          ("upload.append", dict(ref,offset=1,data=encode(raw))),
                          ("upload.append", dict(ref,offset=0,data=encode(raw[:3]))),
                          ("message.parseUpload", ref),
                          ("upload.append",dict(ref,offset=3,data=encode(raw[3:]))),
                          ("message.parseUpload",ref),("message.parseUpload",ref)])
        self.assertEqual(rows[0]["result"]["upload"],"upload-1")
        self.assertEqual(rows[1]["error"]["message"],"upload_offset_mismatch")
        self.assertEqual(rows[2]["result"]["offset"],3)
        self.assertEqual(rows[3]["error"]["message"],"upload_incomplete")
        self.assertEqual(rows[5]["result"],expected)
        self.assertEqual(rows[6]["error"]["message"],"upload_not_found")
        self.assertEqual(self.call("message.parseUpload",ref,False),"upload_not_found")

    def test_provider_and_content_mapping(self):
        snapshot = self.call("providers.snapshot", {})
        self.assertEqual(snapshot["gmail"]["queries"]["inbox"], "in:inbox")
        self.assertEqual(self.call("providers.resolve", {"operation":"query","provider":"imap",
            "search":'from:amy subject:"Board notes" test'})["value"], 'search:FROM "amy" SUBJECT "Board notes" TEXT "test"')
        self.assertEqual(self.call("providers.resolve",{"operation":"webBoxUrl","value":"a/b +?"})["value"],
                         "https://mail.google.com/mail/u/0/#search/a%2Fb%20%2B%3F")
        rtl = self.call("message.direction", {"text":"שלום"})
        self.assertEqual(rtl, dict(direction="rtl", attribute=' dir="rtl"', startEdge="right", endEdge="left"))
        reply = self.call("message.composeText", {"summary":{"subject":"Plans","from":{"display":"Ada"},"fullTime":"Monday"},
                                                 "body":"One\nTwo","signature":" Thank you "})
        self.assertEqual(reply, dict(replySubject="Re: Plans",quote="On Monday, Ada wrote:\n> One\n> Two",
                                     body="\n\nThank you\n\nOn Monday, Ada wrote:\n> One\n> Two"))

    def test_uploaded_cache_body(self):
        body = {"text":"Synthetic body","html":"<p>Synthetic body</p>","attachments":[]}
        raw = json.dumps(body).encode()
        ref = {"upload":"upload-1"}
        key = {"accountId":"imap:reader@example.test","id":"1.2:INBOX"}
        rows = self.pipe([("upload.begin", {"size":len(raw)}),
                          ("upload.append", dict(ref,offset=0,data=encode(raw))),
                          ("cache.bodyPutUpload",dict(ref,**key)),("cache.bodyRead",key),
                          ("cache.bodyPutUpload",dict(ref,**key))])
        self.assertNotIn("error",rows[2])
        self.assertEqual(rows[3]["result"]["text"],body["text"])
        self.assertEqual(rows[4]["error"]["message"],"upload_not_found")

    def test_session_limits(self):
        requests = [("upload.begin",{"size":0})]*9
        requests += [("upload.discard",{"upload":"upload-1"}),("upload.begin",{"size":2}),
                     ("upload.append",{"upload":"upload-9","offset":0,"data":encode(b"{}")}),
                     ("request.upload",{"upload":"upload-9","method":"system.quit"}),
                     ("request.upload",{"upload":"upload-9","method":"system.info"})]
        rows = self.pipe(requests)
        self.assertIn("error", rows[8])
        self.assertTrue(rows[9]["result"]["discarded"])
        self.assertIn("error", rows[-2])
        self.assertEqual(rows[-1]["result"]["name"],"bloodmail")

if __name__ == "__main__":
    unittest.main()
