"""Exercise in-flight cancellation without any network access."""
import json
import select
import subprocess
import time
import unittest
import test_contract as fixture

class AsyncReads(unittest.TestCase):
    def setUp(self):
        fixture.BackendContract.setUp(self)
        fixture.BackendContract.register(self)
        cli=self.home/"cli"
        cli.mkdir()
        (cli/"imap_rpc_worker.py").write_text("""
import sys,json,time,os
from pathlib import Path
p=json.load(sys.stdin)
root=Path(os.environ["HOME"])
(root/p["requestToken"]).touch()
if p["requestToken"]=="slow":
    time.sleep(2)
    (root/"should-not-finish").touch()
print(json.dumps(dict(ok=True,result={"token":p["requestToken"]})))
""")
        self.proc=subprocess.Popen([fixture.ROOT/"cli/bloodmail-cli","serve"],env=self.env,bufsize=0,
                                   stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    def tearDown(self):
        self.proc.stdin.close()
        self.proc.wait(timeout=6)
        self.proc.stdout.close()
        self.proc.stderr.close()
        self.assertEqual(self.proc.returncode,0)
    def send(self,i,method,token,account="imap:sender@example.org"):
        req=dict(id=i,jsonrpc="2.0",method="imap."+method,params=dict(accountId=account,requestToken=token))
        self.proc.stdin.write((json.dumps(req)+"\n").encode())
    def read(self):
        self.assertTrue(select.select([self.proc.stdout],[],[],5)[0])
        return json.loads(self.proc.stdout.readline())
    def test_cancel(self):
        self.send(1,"check","slow")
        for _ in range(100):
            if (self.home/"slow").exists():
                break
            time.sleep(.01)
        self.assertTrue((self.home/"slow").exists())
        self.send(2,"check","fast")
        reply=self.read()
        self.assertEqual(reply["id"],2,reply)
        self.assertEqual(reply["result"]["token"],"fast")
        self.send(3,"cancel","slow")
        self.assertTrue(self.read()["result"]["cancelled"])
        self.assertEqual(self.read()["error"]["message"],"request_cancelled")
        self.send(4,"check","slow")
        self.assertEqual(self.read()["error"]["message"],"request_cancelled")
        time.sleep(2.1)
        self.assertFalse((self.home/"should-not-finish").exists())
        self.assertFalse(list(self.home.rglob("read-*.active")))
    def test_jmap_duplicate_and_cancel(self):
        (self.home/"cli/jmap_rpc_worker.py").write_text("""
import time,os
from pathlib import Path
(Path(os.environ['HOME'])/'jmap-started').touch()
time.sleep(10)
""")
        def request(i,method):
            frame=dict(id=i,jsonrpc="2.0",method="jmap."+method,params=dict(requestId="job"))
            self.proc.stdin.write((json.dumps(frame)+"\n").encode())
        request(1,"verify")
        for _ in range(200):
            if (self.home/"jmap-started").exists():
                break
            time.sleep(.01)
        self.assertTrue((self.home/"jmap-started").exists())
        request(2,"verify")
        self.assertEqual(self.read()["error"]["message"],"jmap_request_limit")
        request(3,"cancel")
        self.assertTrue(self.read()["result"]["cancelled"])
        reply=self.read()
        self.assertEqual(reply["id"],1)
        self.assertEqual(reply["error"]["message"],"jmap_cancelled")

    def test_m365_only_cancels_active_reads(self):
        frame=dict(id=1,jsonrpc="2.0",method="m365.cancel",
                   params=dict(accountId="m365:sender@example.org",requestToken="missing"))
        self.proc.stdin.write((json.dumps(frame)+"\n").encode())
        self.assertFalse(self.read()["result"]["cancelled"])

    def test_precancel_is_account_scoped(self):
        self.send(1,"cancel","other","imap:other@example.org")
        self.assertTrue(self.read()["result"]["cancelled"])
        self.send(2,"check","other")
        self.assertEqual(self.read()["result"]["token"],"other")
        self.send(3,"check","other","imap:other@example.org")
        self.assertEqual(self.read()["error"]["message"],"request_cancelled")

if __name__=="__main__":
    unittest.main()
