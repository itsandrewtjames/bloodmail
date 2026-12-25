import base64
import json
import os
from pathlib import Path
import unittest
import test_contract as fixtures

class PublicRPC(unittest.TestCase):
    request=fixtures.BackendContract.request
    def setUp(self):
        fixtures.BackendContract.setUp(self)
        self.env.update(PATH=str(self.home),XDG_CACHE_HOME=str(self.home/"cache"),
                        BLOODMAIL_ROOT=str(fixtures.ROOT))
        for name,script in {"getent":"print('8.8.8.8 STREAM')","curl":r"""
import json,sys
from pathlib import Path
assert "news.example.org:443:8.8.8.8" in sys.argv
assert "--noproxy" in sys.argv and "--max-redirs" in sys.argv
values = dict(line.split(" = ", 1) for line in sys.stdin.read().splitlines() if " = " in line)
if "request" in values:
    assert 'List-Unsubscribe=One-Click' in values["data"]
    print("204",end="")
else:
    import base64
    Path(json.loads(values["output"])).write_bytes(base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aLa0AAAAASUVORK5CYII="))
    print("200\nimage/png",end="")
"""}.items():
            path=self.home/name
            path.write_text("#!/usr/bin/python3\n"+script)
            path.chmod(0o700)
    def test_public(self):
        url=dict(url="https://news.example.org/leave")
        self.assertEqual(self.request("public.unsubscribe",url)["result"],dict(status=204))
        image=self.request("public.image",url)["result"]["data"]
        self.assertTrue(image.startswith("data:image/png;base64,"))
        self.assertFalse(list(self.home.rglob("preview-*")))
        self.assertIn("error",self.request("public.image",dict(url="https://127.0.0.1/private")))
        self.assertIn("error",self.request("public.unsubscribe",dict(url="file:///tmp/a")))
    def test_contacts(self):
        # Contacts uses an env python shebang. Only allow the test interpreter.
        (self.home/"python3").symlink_to("/usr/bin/python3")
        folder=self.home/".config/bloodmail"
        folder.mkdir(parents=True)
        (folder/"contacts.json").write_text(json.dumps({"contacts":[dict(email="j@example.org",name="Jane")]}))
        cache=self.home/"cache/bloodmail-rpc-v1"
        cache.mkdir(parents=True,mode=0o700)
        hidden=[dict(email="hidden@example.org")]
        row=dict(replyTo=dict(email="d@example.org",display="David"),to=hidden*6,bcc=hidden)
        (cache/"store-test.json").write_text(json.dumps(dict(queries=dict(inbox=dict(summaries=[row])))))
        self.assertEqual(self.request("contacts.suggest",{})["result"],
                         [dict(email="d@example.org",name="David"),dict(email="j@example.org",name="Jane")])
        self.assertFalse((self.mail/"local-contacts.json").exists())

if __name__=="__main__":
    unittest.main()
