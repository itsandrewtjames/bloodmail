#!/usr/bin/env python3
"""Native Microsoft 365 RPC tests with an isolated keyring and Graph peer."""
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
CLIENT = "00000000-1111-2222-3333-444444444444"
ADDRESS = "sender@example.org"
ACCOUNT = "m365:" + ADDRESS
PROFILE = "graph:0123456789abcdef"
GRAPH_ID = "AAMkMessage12345"
DRAFT_ID = "AAMkDraft1234567"
FOLDERS = ["inbox", "sentitems", "drafts", "deleteditems", "junkemail", "archive"]
MIME = b"From: Sender <sender@example.org>\r\nTo: Reader <reader@example.org>\r\nSubject: Fixture\r\nContent-Type: text/plain\r\n\r\nHello fixture"

def encode_id(s):
    return base64.b32encode(s.encode()).decode().lower().rstrip("=")

def b64(data):
    return base64.urlsafe_b64encode(data).decode().rstrip("=")

def executable(path, content):
    path.write_text(content)
    path.chmod(0o755)

RUNNER = '''#!/usr/bin/python3
import json, os, subprocess, sys
from pathlib import Path
root=Path(os.environ["BLOODMAIL_ROOT"])
if sys.argv[1:]==["outlook:fedcba9876543210","raw-send"]:
    (root/"outlook-send").write_bytes(sys.stdin.buffer.read())
    print('{"sent":true}')
    sys.exit(0)
assert sys.argv[1]=="graph:0123456789abcdef"
env=dict(os.environ, BLOODMAIL_GRAPH_CLIENT_ID="00000000-1111-2222-3333-444444444444",
         BLOODMAIL_GRAPH_ACCOUNT="sender@example.org", BLOODMAIL_MS_PROFILE="graph:0123456789abcdef")
p=subprocess.run([str(root/"provider"),"graph",*sys.argv[2:]],env=env,input=sys.stdin.buffer.read(),capture_output=True)
with (root/"runner-log").open("a") as f: f.write(repr((p.returncode,p.stdout[:300],p.stderr[:300]))+"\\n")
sys.stdout.buffer.write(p.stdout)
sys.exit(p.returncode)
'''
SECRET = '''#!/usr/bin/python3
import os, sys
from pathlib import Path
root=Path(__file__).resolve().parent
action=sys.argv[1]
if "bloodmail-rpc" in sys.argv:
    path=root/("credential-"+sys.argv[-1])
    if action=="lookup":
        if not path.exists(): sys.exit(1)
        print(path.read_text(),end="")
    elif action=="store":
        path.write_text(sys.stdin.read())
    elif action=="clear":
        if not path.exists(): sys.exit(1)
        path.unlink()
    else: sys.exit(2)
else:
    with (root/"keyring-calls").open("a") as f: f.write(action+"\\n")
    if action=="lookup": print("fixture-refresh")
    elif action!="clear": sys.exit(2)
'''
CURL = '''#!/usr/bin/python3
import base64, json, os, sys
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
root=Path(__file__).resolve().parent
values={}
for line in sys.stdin.read().splitlines():
    if " = " in line:
        k,v=line.split(" = ",1)
        if v.startswith('"') and k not in values: values[k]=json.loads(v)
url, method=values["url"], values.get("request","GET")
u=urlsplit(url)
with (root/"http-calls").open("a") as f: f.write(json.dumps({"url":url,"method":method})+"\\n")
def answer(data,status=200):
    print(json.dumps(data,separators=(",",":"))+"\\n"+str(status),end="")
    sys.exit(0)
if u.netloc=="login.microsoftonline.com":
    if u.path.endswith("/devicecode"):
        answer({"device_code":"fixture-device","user_code":"ABCD-EFGH","verification_uri":"https://microsoft.com/devicelogin","expires_in":600,"interval":1})
    data={"access_token":"fixture-access","scope":"Mail.ReadWrite Mail.Send Calendars.ReadWrite User.Read"}
    form=values.get("data-raw",values.get("data-binary",""))
    if "grant_type=refresh_token" not in form: data["refresh_token"]="fixture-refresh"
    if "grant_type=authorization_code" in form:
        import hashlib
        verifier=parse_qs(form)["code_verifier"][0].encode()
        (root/"pkce").write_text(base64.urlsafe_b64encode(hashlib.sha256(verifier).digest()).decode().rstrip("="))
    answer(data)
if u.netloc!="graph.microsoft.com": sys.exit(5)
if u.path=="/v1.0/me": answer({"mail":"sender@example.org"})
if "/mailFolders/" in u.path and not u.path.endswith("/messages"):
    folder=u.path.rsplit("/",1)[-1]
    if folder=="archive" and (root/"no-archive").exists(): answer({},404)
    answer({"id":"folder-"+folder,"totalItemCount":7,"unreadItemCount":2})
if u.path.endswith("/messages") and method=="GET":
    second="$skiptoken" in parse_qs(u.query)
    msg={"id":"AAMkMessage67890" if second else "AAMkMessage12345", "parentFolderId":"folder-inbox",
         "subject":"Fixture","from":{"emailAddress":{"name":"Sender","address":"sender@example.org"}},
         "toRecipients":[{"emailAddress":{"address":"reader@example.org"}}],
         "receivedDateTime":"2026-01-01T10:00:00Z","isRead":False,"bodyPreview":"Hello <world>"}
    result={"value":[msg]}
    if not second: result["@odata.nextLink"]=url+"&$skiptoken=next"
    answer(result)
if u.path.endswith("/$value"):
    Path(values["output"]).write_bytes((root/"mime").read_bytes())
    print("\\n200",end="");sys.exit(0)
if u.path.endswith("/sendMail"): print("\\n202",end="");sys.exit(0)
if u.path.endswith("/move"):
    (root/"last-move").write_text(values.get("data-raw",values.get("data-binary","")))
if method=="POST" and (u.path.endswith("/messages") or u.path.endswith("/createReply")):
    answer({"id":"AAMkDraft1234567","isDraft":True},201)
if method in ("PATCH","DELETE") or u.path.endswith("/move"):
    print("\\n204",end="");sys.exit(0)
if "/messages/" in u.path:
    identity=u.path.rsplit("/",1)[-1]
    if identity=="AAMkMissing12345": answer({},404)
    draft=identity=="AAMkDraft1234567"
    answer({"id":identity,"parentFolderId":"folder-drafts" if draft else "folder-inbox",
            "isDraft":draft,"isRead":False,"subject":"Fixture","receivedDateTime":"2026-01-01T10:00:00Z"})
sys.exit(4)
'''

class M365Rpc(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build=tempfile.TemporaryDirectory(prefix="bm-m365-build-")
        cls.addClassCleanup(cls.build.cleanup)
        stage=Path(cls.build.name)
        for group in ("cli","providers","imap","codecs"):
            dest=stage/group;dest.mkdir()
            for src in (ROOT/group).glob("*.blood"):
                if src.is_file(): shutil.copy2(src,dest/src.name)
        for group in ("cli","providers"):
            package=stage/group/"package.blood"
            package.write_text(package.read_text().replace('toolchain: "0.0.19"', ''))
        shutil.copy2(ROOT/"imap/transport.c",stage/"imap/transport.c")
        shutil.copy2(ROOT/"cli/imap_rpc_worker.py",stage/"cli/imap_rpc_worker.py")
        (stage/"workspace.blood").write_text('Workspace {members:["cli","providers","imap","codecs"],toolchain:"0.0.19"}\n')
        for group,entry in (("cli","mailcli.main"),("providers","bloodmail_provider.main"),("imap","bloodmail_imap.main")):
            args=["blood","build","--release",entry,"-o","fixture-bin"]
            subprocess.run(args,cwd=stage/group,check=True,stdout=subprocess.DEVNULL)
        cls.cli=stage/"cli/fixture-bin"
        cls.provider=stage/"providers/fixture-bin"
        cls.imap=stage/"imap/fixture-bin"

    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix="bm-m365-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.mail=self.root/"mail";self.mail.mkdir(mode=0o700)
        self.gmail=self.root/"gmail";self.gmail.mkdir(mode=0o700)
        (self.root/"cli").symlink_to(self.cli.parent, target_is_directory=True)
        (self.root/"imap").mkdir()
        (self.root/"imap/bloodmail-imap").symlink_to(self.imap)
        (self.root/"provider").symlink_to(self.provider)
        (self.root/"providers").mkdir()
        (self.root/"providers/bloodmail-provider").symlink_to(self.provider)
        (self.root/"mime").write_bytes(MIME)
        profile=self.mail/(PROFILE+".profile")
        profile.write_text(json.dumps({"account":ADDRESS,"client":CLIENT}));profile.chmod(0o600)
        executable(self.root/"run-linux",RUNNER)
        executable(self.root/"curl",CURL)
        executable(self.root/"secret-tool",SECRET)
        self.env={"PATH":str(self.root),"HOME":str(self.root),"BLOODMAIL_ROOT":str(self.root),
                  "BLOODMAIL_DIR":str(self.mail),"BLOODMAIL_GMAIL_DIR":str(self.gmail),
                  "XDG_DATA_HOME":str(self.root),"TMPDIR":str(self.root),"LD_LIBRARY_PATH":os.environ.get("LD_LIBRARY_PATH","")}

    def rpc(self,*requests):
        lines="".join(json.dumps({"jsonrpc":"2.0","id":i,"method":method if "." in method else "m365."+method,
                                   "params":{"accountId":ACCOUNT,**params}})+"\n"
                      for i,(method,params) in enumerate(requests))
        p=subprocess.run([self.cli,"serve"],input=lines,text=True,capture_output=True,env=self.env,timeout=180,check=True)
        frames=[json.loads(line) for line in p.stdout.splitlines()]
        replies=[]
        chunks=[]
        for frame in frames:
            if frame.get("method")=="transport.chunk":
                part=frame["params"]
                self.assertEqual(part["index"],len(chunks))
                chunks.append(part["data"])
                if len(chunks)==part["total"]:
                    raw="".join(chunks)
                    self.assertEqual(len(raw.encode()),part["size"])
                    replies.append(json.loads(raw))
                    chunks=[]
            else:
                self.assertFalse(chunks)
                replies.append(frame)
        self.assertFalse(chunks)
        if os.environ.get("M365_TEST_DEBUG"):
            print("reply IDs",[r.get("id") for r in replies],flush=True)
            for path in self.root.iterdir():
                if path.name in ("http-calls","keyring-calls","runner-log"): print(path.name,path.read_text()[-1500:],flush=True)
        return replies

    def test_verify_list_read_and_attachment(self):
        verify,first=self.rpc(("verify",{}),("list",dict(query="role:inbox",limit=1)))
        self.assertEqual(verify["result"]["roles"]["inbox"],{"total":7,"unread":2},verify)
        page=first["result"]["page"]
        self.assertEqual(page["ids"],[encode_id(GRAPH_ID)])
        self.assertEqual(page["estimate"],7)
        second,read,headers=self.rpc(("list",dict(query="role:inbox",limit=1,pageToken=page["nextPageToken"])),
                                     ("read",dict(id=encode_id(GRAPH_ID),full=True)),
                                     ("messages",dict(ids=[encode_id(GRAPH_ID)],full=False)))
        self.assertEqual(second["result"]["page"]["ids"],[encode_id("AAMkMessage67890")],second)
        self.assertEqual(read["result"]["payload"]["mimeType"],"text/plain",read)
        self.assertEqual(headers["result"]["messages"][0]["id"],encode_id(GRAPH_ID),headers)

    def test_mutations_drafts_and_send(self):
        raw=b64(MIME)
        modify,trash,save,reply,delete,send=self.rpc(
            ("modify",dict(ids=[encode_id(GRAPH_ID)],addLabelIds=["STARRED"],removeLabelIds=["UNREAD"])),
            ("trash",dict(ids=[encode_id(GRAPH_ID)])),("saveDraft",dict(raw=raw)),
            ("createReply",dict(id=encode_id(GRAPH_ID),raw=raw)),
            ("deleteDraft",dict(id=encode_id(DRAFT_ID))),("send",dict(raw=raw)))
        self.assertEqual(modify["result"]["succeededIds"],[encode_id(GRAPH_ID)],modify)
        self.assertEqual(trash["result"]["succeededIds"],[encode_id(GRAPH_ID)],trash)
        self.assertEqual(save["result"]["id"],encode_id(DRAFT_ID),save)
        self.assertTrue(reply["result"]["saved"],reply)
        self.assertEqual(delete["result"],{},delete)
        self.assertTrue(send["result"]["sent"],send)
        calls=[json.loads(s) for s in (self.root/"http-calls").read_text().splitlines()]
        self.assertTrue(any(c["method"]=="PATCH" for c in calls))
        self.assertTrue(any(c["url"].endswith("/createReply") for c in calls))
        self.assertTrue(any(c["url"].endswith("/sendMail") for c in calls))

    def test_untrash_and_invalidate(self):
        untrash,invalidated=self.rpc(("untrash",dict(ids=[encode_id(GRAPH_ID)])),("invalidate",{}))
        self.assertEqual(untrash["result"]["succeededIds"],[encode_id(GRAPH_ID)],untrash)
        self.assertEqual(invalidated["result"],{"invalidated":True},invalidated)
        self.assertEqual(json.loads((self.root/"last-move").read_text()),{"destinationId":"folder-inbox"})
        before=(self.root/"http-calls").read_text()
        rejected=self.rpc(("invalidate",dict(accountId="invalid")))[0]
        self.assertEqual(rejected["error"]["code"],-32602,rejected)
        self.assertEqual((self.root/"http-calls").read_text(),before)
        read=self.rpc(("read",dict(id=encode_id(GRAPH_ID),full=True)))[0]
        self.assertIn("result",read)

    def test_outlook_graph_send(self):
        profile="outlook:fedcba9876543210"
        file=self.mail/(profile+".profile")
        file.write_text(json.dumps({"account":ADDRESS,"work":True,"graph":True}))
        file.chmod(0o600)
        reply=self.rpc(("outlook.graphSend",dict(accountId="outlook:"+ADDRESS,raw=b64(MIME))))[0]
        self.assertNotIn("error",reply,reply)
        self.assertEqual(reply["result"],{"sent":True},reply)
        self.assertEqual(json.loads((self.root/"outlook-send").read_text()),
                         {"accountId":"outlook:"+ADDRESS,"raw":b64(MIME)})
        (self.root/"outlook-send").unlink()
        reply=self.rpc(("outlook.graphSend",dict(accountId="outlook:"+ADDRESS,raw="not base64!")))[0]
        self.assertEqual(reply["error"]["code"],-32602,reply)
        extra=self.rpc(("outlook.graphSend",dict(accountId="outlook:"+ADDRESS,raw=b64(MIME),extra=True)))[0]
        self.assertEqual(extra["error"]["code"],-32602,extra)
        wrong=self.rpc(("outlook.graphSend",dict(accountId=ACCOUNT,raw=b64(MIME))))[0]
        self.assertEqual(wrong["error"]["code"],-32602,wrong)
        self.assertFalse((self.root/"outlook-send").exists())

    def test_attachment(self):
        multipart=(b'From: sender@example.org\r\nTo: reader@example.org\r\n'
                   b'Content-Type: multipart/mixed; boundary=fixture\r\n\r\n'
                   b'--fixture\r\nContent-Type: text/plain\r\n\r\nBody\r\n'
                   b'--fixture\r\nContent-Type: application/octet-stream\r\n'
                   b'Content-Disposition: attachment; filename="report.bin"\r\n'
                   b'Content-Transfer-Encoding: base64\r\n\r\nAAEC/w==\r\n--fixture--\r\n')
        (self.root/"mime").write_bytes(multipart)
        result=self.rpc(("attachment",dict(messageId=encode_id(GRAPH_ID),attachmentId="part:2")))[0]
        self.assertEqual(result["result"]["data"],b64(bytes([0,1,2,255])),result)

    def test_graph_mime_size_boundary(self):
        limit=24*1024*1024
        header=b"From: sender@example.org\r\nContent-Type: text/plain\r\nContent-Transfer-Encoding: base64\r\n\r\n"
        repeats=(limit-len(header))//4
        message=header+b"eHh4"*repeats
        message+=b"\n"*(limit-len(message))
        self.assertEqual(len(message),limit)
        (self.root/"mime").write_bytes(message)
        reply=self.rpc(("read",dict(id=encode_id(GRAPH_ID),full=True)))[0]
        self.assertIn("result",reply)
        self.assertEqual(reply["result"]["sizeEstimate"],limit)
        self.assertEqual(reply["result"]["payload"]["body"]["size"],3*repeats)
        old=subprocess.run([self.imap,"parse-message"],input=message,env=self.env,
                           stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=30)
        self.assertNotEqual(old.returncode,0)
        too_large=subprocess.run([self.imap,"parse-message-m365"],input=message+b"x",env=self.env,
                                 stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=30)
        self.assertNotEqual(too_large.returncode,0)

    def test_device_login_without_native_profile(self):
        import time
        (self.mail/(PROFILE+".profile")).unlink()
        proc=subprocess.Popen([self.cli,"serve"],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE,text=True,env=self.env)
        def call(method,**params):
            call.i+=1
            proc.stdin.write(json.dumps(dict(jsonrpc="2.0",id=call.i,method="m365."+method,
                                             params=params if method=="signInPoll" else dict(accountId=ACCOUNT,**params)))+"\n")
            proc.stdin.flush()
            return json.loads(proc.stdout.readline())
        call.i=0
        try:
            begin=call("signInBegin",address=ADDRESS,clientId=CLIENT)["result"]
            self.assertEqual(begin["userCode"],"ABCD-EFGH")
            time.sleep(1.1)
            poll=call("signInPoll",requestId=begin["requestId"])
            if os.environ.get("M365_TEST_DEBUG"): print("poll",poll,flush=True)
            self.assertEqual(poll["result"]["state"],"signedIn",poll)
            page=call("list",query="role:inbox",limit=1)
            self.assertEqual(page["result"]["page"]["ids"],[encode_id(GRAPH_ID)],page)
            self.assertTrue(call("signOut",clientId=CLIENT)["result"]["signedOut"])
            grants=list(self.root.glob("credential-*"))
            self.assertEqual(len(grants),1)
            self.assertEqual(json.loads(grants[0].read_text()),{"clientId":CLIENT,"signedOut":True})
            self.assertEqual(call("verify")["error"]["message"],"auth_account_missing")
        finally:
            proc.stdin.close()
            proc.wait(timeout=10)
            proc.stdout.close();proc.stderr.close()
        self.assertEqual(proc.returncode,0)

    def test_browser_pkce_and_decline(self):
        import socket
        from urllib.parse import parse_qs, urlsplit
        (self.mail/(PROFILE+".profile")).unlink()
        proc=subprocess.Popen([self.cli,"serve"],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE,text=True,env=self.env)
        def call(method,params):
            call.i+=1
            proc.stdin.write(json.dumps(dict(jsonrpc="2.0",id=call.i,method="m365."+method,params=params))+"\n")
            proc.stdin.flush()
            return json.loads(proc.stdout.readline())
        call.i=0
        def callback(port,query,expected):
            with socket.create_connection(("127.0.0.1",port),timeout=3) as peer:
                peer.sendall(f"GET /oauth2callback?{query} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode())
                for _ in range(20):
                    answer=call("signInPoll",{"requestId":request})
                    peer.settimeout(.05)
                    try:
                        response=peer.recv(4096)
                        self.assertIn(expected,response)
                        return answer
                    except TimeoutError: pass
            self.fail("callback timed out")
        try:
            with socket.socket() as sock:
                sock.bind(("127.0.0.1",0));port=sock.getsockname()[1]
            begin=call("browserBegin",dict(accountId=ACCOUNT,address=ADDRESS,clientId=CLIENT,port=port))["result"]
            query=parse_qs(urlsplit(begin["url"]).query)
            self.assertEqual(urlsplit(begin["url"]).hostname,"login.microsoftonline.com")
            self.assertEqual(query["code_challenge_method"],["S256"])
            self.assertNotIn("client_secret",query)
            request=begin["requestId"]
            state=query["state"][0]
            rejected=callback(port,"state=wrong&code=fixture",b"400")
            self.assertEqual(rejected["result"]["state"],"pending")
            accepted=callback(port,"state="+state+"&code=fixture",b"200")
            self.assertEqual(accepted["result"]["state"],"signedIn",accepted)
            self.assertEqual(call("signInPoll",{"requestId":request})["result"]["state"],"signedIn")
            self.assertEqual(query["code_challenge"],[(self.root/"pkce").read_text()])
            begin=call("browserBegin",dict(accountId=ACCOUNT,address=ADDRESS,clientId=CLIENT,port=port))["result"]
            request=begin["requestId"]
            state=parse_qs(urlsplit(begin["url"]).query)["state"][0]
            declined=callback(port,"state="+state+"&error=access_denied",b"200")
            self.assertEqual(declined["result"]["state"],"declined",declined)
        finally:
            proc.stdin.close();proc.wait(timeout=10);proc.stdout.close();proc.stderr.close()
        self.assertEqual(proc.returncode,0)

    def test_invalid_and_signout(self):
        invalid=self.rpc(("list",dict(query="role:inbox",limit=5,pageToken="forged")),
                         ("messages",dict(ids=["1:INBOX"],full=False)),
                         ("send",dict(raw="not base64url!")),
                         ("browserBegin",dict(address=ADDRESS,clientId=CLIENT,port=80)))
        self.assertEqual([x["error"]["code"] for x in invalid],[-32602]*4)
        self.assertFalse((self.root/"http-calls").exists())
        result=self.rpc(("signOut",dict(clientId=CLIENT)))[0]
        self.assertTrue(result["result"]["signedOut"],result)
        self.assertEqual((self.root/"keyring-calls").read_text().splitlines(),["clear"])

if __name__=="__main__":
    unittest.main()
