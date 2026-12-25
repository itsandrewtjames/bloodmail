"""Local-only OAuth loopback callbacks. The HTTP and secret backends are fakes."""
import base64
import hashlib
import json
import os
from pathlib import Path
import select
import socket
import subprocess
import unittest
from urllib.parse import urlsplit, parse_qs, urlencode
import test_contract as fixtures

CURL = r'''#!/usr/bin/python3
import os,sys,json
from pathlib import Path
assert not any("synthetic" in a for a in sys.argv)
cfg=dict()
for line in sys.stdin:
    k,sep,v=line.partition(' = ')
    if sep:
        cfg[k]=json.loads(v)
url=cfg['url']
assert url in ['https://oauth2.googleapis.com/token','https://gmail.googleapis.com/gmail/v1/users/me/profile',
               'https://login.microsoftonline.com/consumers/oauth2/v2.0/token',
               'https://login.microsoftonline.com/consumers/oauth2/v2.0/devicecode']
with (Path(os.environ['HOME'])/'calls').open('a') as f:
    f.write(json.dumps(cfg)+'\n')
if url.endswith('/profile'):
    assert cfg["header"]=="Authorization: Bearer synthetic-access"
    result=dict(emailAddress="me@example.org")
else:
    assert cfg["request"]=="POST"
    scope=' '.join('https://www.googleapis.com/auth/'+k for k in
                   ['gmail.modify','gmail.send','calendar.events','calendar.calendarlist.readonly'])
    result=dict(access_token="synthetic-access",refresh_token="synthetic-refresh",scope=scope)
print(json.dumps(result))
sys.stdout.write("200")
'''

class OAuth(unittest.TestCase):
    request = fixtures.BackendContract.request
    def setUp(self):
        fixtures.BackendContract.setUp(self)
        fixtures.BackendContract.fake_keyring(self)
        (self.home/"curl").write_text(CURL)
        (self.home/"curl").chmod(0o700)
        self.calls=self.home/"calls"
        self.proc=subprocess.Popen([fixtures.ROOT/"cli/bloodmail-cli","serve"],env=self.env,
                    stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,bufsize=0)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0))
            self.port=sock.getsockname()[1]
        self.begin=dict(clientId="demo",clientSecret="synthetic-secret",loginHint="me@example.org",
                        port=self.port,scopes=["openid","email"])
    def tearDown(self):
        self.proc.stdin.close()
        self.proc.wait(timeout=6)
        self.proc.stdout.close()
        self.proc.stderr.close()
        self.assertEqual(self.proc.returncode,0)
    def rpc(self,method,**params):
        frame=dict(id=1,jsonrpc="2.0",method="auth."+method,params=params)
        self.proc.stdin.write((json.dumps(frame)+"\n").encode())
        self.assertTrue(select.select([self.proc.stdout],[],[],6)[0])
        answer=json.loads(self.proc.stdout.readline())
        return answer.get("result",answer.get("error"))
    def callback(self,query,host=None):
        with socket.create_connection(("127.0.0.1",self.port),timeout=4) as s:
            host=host or f"127.0.0.1:{self.port}"
            s.sendall(f"GET /oauth2callback?{query} HTTP/1.1\r\nHost: {host}\r\n\r\n".encode())
            return s.recv(2048)
    def test_form(self):
        response = self.rpc("form", provider="gmail", endpoint="token", body="grant_type=refresh_token&refresh_token=synthetic")
        self.assertEqual(response["status"], 200)
        self.assertEqual(json.loads(response["body"])["access_token"], "synthetic-access")

    def test_flow(self):
        flow=self.rpc("begin",**self.begin)
        self.assertNotIn("synthetic-secret",flow["url"])
        params=parse_qs(urlsplit(flow["url"]).query)
        state=params["state"][0]
        self.assertEqual(self.rpc("poll",id=flow["id"]),{"pending":True})
        query=urlencode(dict(state=state,code="synthetic-code"))
        for bad,host in [(query,"example.org"),(query+"&state="+state,None),("state=wrong&code=abc",None)]:
            self.assertIn(b"400 Bad Request",self.callback(bad,host))
        self.assertFalse(self.calls.exists())
        self.assertIn(b"200 OK",self.callback(query))
        result=self.rpc("poll",id=flow["id"])
        self.assertEqual(result["profile"]["emailAddress"],"me@example.org")
        self.assertNotIn("refresh_token",json.loads(result["body"]))
        sent=parse_qs(json.loads(self.calls.read_text().splitlines()[0])["data-raw"])
        digest=hashlib.sha256(sent["code_verifier"][0].encode()).digest()
        self.assertEqual(base64.urlsafe_b64encode(digest).decode().rstrip("="),params["code_challenge"][0])
        self.assertEqual(self.rpc("poll",id=flow["id"])["message"],"auth_flow_missing")
    def test_cancel_and_invalid(self):
        flow=self.rpc("begin",**self.begin)
        self.assertEqual(self.rpc("begin",**self.begin)["message"],"auth_port_unavailable")
        self.assertTrue(self.rpc("cancel",id=flow["id"])["cancelled"])
        with socket.socket() as s:
            s.bind(("127.0.0.1",self.port))
        for extra in (dict(tenant="../test"),dict(url="https://example.org"),dict(tenant="bad@host")):
            self.assertEqual(self.rpc("form",provider="outlook",endpoint="token",body="x",**extra)["code"],-32602)
        self.assertFalse(self.calls.exists())
    def test_outlook(self):
        account="outlook:me@example.org"
        start=self.request("accounts.read",{})["result"]
        reg=dict(version=1,accounts=[dict(provider="outlook",email="me@example.org",clientId="demo")])
        self.request("accounts.save",dict(revision=start["revision"],registry=reg))
        key=dict(accountId=account,clientId="demo")
        self.assertTrue(self.rpc("store",**key,token="synthetic-refresh")["saved"])
        self.assertEqual(self.rpc("token",accountId=account,provider="outlook")["access_token"],"synthetic-access")
        self.assertTrue(self.rpc("invalidate",accountId=account)["invalidated"])
        self.assertTrue(self.rpc("clear",**key)["cleared"])
        self.assertEqual(self.rpc("token",accountId=account,provider="outlook")["message"],"auth_secret_missing")

if __name__=="__main__":
    unittest.main()
