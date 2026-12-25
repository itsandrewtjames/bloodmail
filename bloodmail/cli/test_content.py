"""Native content preparation against synthetic MIME resources only."""
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

STUB = r'''
namespace mailcli
struct RpcSession {}
fn rpc_dispatch(mut session:RpcSession,method:str,params:str) -> RpcResult needs {std.sys.Fs,std.sys.Env,std.sys.Clock,std.sys.Random} {
    rpc_content(method,params)
}
pub fn main() -> u8 {
    provide {std.sys.Host} {
        let args=std.os.args()
        rpc_call(mut RpcSession {},if args.len()>0 {args[0]} else {""},true)
    }
}
'''


def b64(value):
    if isinstance(value, str):
        value = value.encode()
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


def part(mime, body="", headers=(), **extra):
    return {"mimeType":mime, "headers":[{"name":k,"value":v} for k,v in headers],
            "body":{"data":b64(body)}, **extra}


class ContentTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="bloodmail-content-")
        cls.addClassCleanup(cls.temp.cleanup)
        root = Path(cls.temp.name)
        here = Path(__file__).parent
        for name in ("rpc.blood", "rpc_cache.blood", "direction.blood"):
            shutil.copy2(here / name, root / name)
        for p in here.glob("message_content*.blood"):
            shutil.copy2(p, root / p.name)
        chronology = (here / "chronology.blood").read_text().split("fn chronological_message_stamp")[0]
        (root / "chronology.blood").write_text(chronology)
        (root / "lower.blood").write_text('namespace mailcli\nfn lower(s:str) -> str {std.text.ascii_lower_str(s.clone())}\n')
        (root / "package.blood").write_text(
            'Package {name:"content_fixture", version:"0.1.0", entry:"mailcli.main", toolchain:"0.0.19"}\n'
        )
        (root / "stub.blood").write_text(STUB)
        subprocess.run(["blood","build","mailcli.main","-o","fixture"], cwd=root, check=True)
        cls.binary = root / "fixture"
        cls.env = {"PATH":"", "HOME":str(root), "TZ":"UTC",
                   "LD_LIBRARY_PATH":os.environ.get("LD_LIBRARY_PATH","")}

    def call(self, method, params, error=None):
        p = subprocess.run([self.binary, "message." + method], input=json.dumps(params).encode(),
                           env=self.env, capture_output=True, timeout=20)
        data = json.loads(p.stdout)
        if error:
            self.assertEqual(p.returncode, 1, (data,p.stderr))
            self.assertEqual(data["error"]["code"], error)
            return
        self.assertEqual(p.returncode, 0, (data,p.stderr))
        return data["result"]

    def test_summary_headers_dates_and_flags(self):
        msg = {"id":"id","threadId":"thread","internalDate":"1789207200000",
               "snippet":"<b>hello</b> &amp; world\u200b",
               "labelIds":["INBOX","UNREAD","STARRED","IMPORTANT"],
               "sizeEstimate":42,"thread":{"memberIds":[" a ",None,"",12],"flagged":True},
               "payload":part("text/plain","Hello\r\nWorld",[
                   ("Subject","=?UTF-8?B?5L2g5aW9?="),
                   ("From","Example <sender@example.org>"),
                   ("To",'"Doe, Jane" <jane@example.org>, a@example.org'),
                   ("Reply-To","reply@example.org"),("Message-ID","<id@example.org>")])}
        summary = self.call("summarize", {"message":msg,"now":1789207260000})
        self.assertEqual(summary["subject"], "你好")
        self.assertEqual(summary["subjectDirection"], "ltr")
        self.assertEqual(summary["snippet"], "hello & world")
        self.assertEqual((summary["date"],summary["time"],summary["fullTime"]),
                         ("2026-09-12T10:00:00.000Z","1m","Sep 12, 2026 10:00"))
        self.assertEqual(summary["from"], {"name":"Example","email":"sender@example.org","display":"Example"})
        self.assertEqual([x["email"] for x in summary["to"]], ["jane@example.org","a@example.org"])
        self.assertEqual(summary["to"][0]["name"], "Doe, Jane")
        self.assertEqual(summary["thread"], {"id":"thread","count":2,"unread":False,
                                             "flagged":True,"memberIds":["a","12"]})
        self.assertTrue(all(summary[k] for k in ("inInbox","unread","starred","important")))
        self.assertFalse(summary["inSpam"])
        self.assertEqual(self.call("summaries", {"messages":[msg],"now":1789207260000})["summaries"], [summary])

    def test_multipart_plain_html_and_inline_files(self):
        plain = part("text/plain","Hello\r\nWorld")
        html = part("text/html","<p>hello</p><img src=\"cid:logo%40example\">")
        inline = part("image/png",b"png",[("Content-Disposition","inline"),("Content-ID","<logo@example>")],
                      filename="logo.png")
        inline["body"]["attachmentId"] = "inline"
        file = part("application/octet-stream",b"abc",[("Content-Disposition","attachment")],
                    filename="=?UTF-8?Q?caf=C3=A9.bin?=")
        file["body"].update(attachmentId="file",size=3)
        msg = {"payload":{"mimeType":"multipart/mixed","parts":[plain,html,inline,file]}}
        result = self.call("prepare", {"message":msg,"now":0})
        self.assertEqual(result["body"], {"text":"Hello\nWorld","source":"plain","bodyDirection":"ltr"})
        self.assertEqual(result["html"], "<p>hello</p><img src=\"cid:logo%40example\">")
        self.assertEqual(result["attachments"], [{"filename":"café.bin","mimeType":"application/octet-stream",
                                                  "size":3,"attachmentId":"file"}])

    def test_html_legacy_charsets_and_markup_fallback(self):
        html = "<style>body{}</style><p>Hello &amp; world</p><img alt='x'><p>Next&#33;</p>"
        msg = {"payload":part("text/html",html)}
        result = self.call("prepare", {"message":msg,"now":0})
        self.assertEqual(result["body"]["source"], "html")
        self.assertEqual(result["body"]["text"], "Hello & world\n[image 1]Next!")
        legacy = part("text/plain",b"caf\xe9",[("Content-Type","text/plain; charset=iso-8859-1")])
        self.assertEqual(self.call("prepare",{"message":{"payload":legacy},"now":0})["body"]["text"], "café")
        msg = {"payload":{"parts":[part("text/plain","<html><body>markup</body></html>"),
                                    part("text/html","<p>Actual</p>")]}}
        self.assertEqual(self.call("prepare",{"message":msg,"now":0})["body"]["source"], "html")
        msg["payload"]["parts"][0] = part("text/plain","<literal> prose </literal>")
        self.assertEqual(self.call("prepare",{"message":msg,"now":0})["body"]["source"], "plain")

    def test_dates_limits_and_invalid(self):
        msg = {"payload":{"headers":[{"name":"Date","value":"Sat, 12 Sep 2026 09:00:00 +0200"}]}}
        got = self.call("summarize", {"message":msg,"now":1789207260000})
        self.assertEqual(got["date"], "2026-09-12T07:00:00.000Z")
        self.assertEqual(got["subject"], "(no subject)")
        self.assertIsNone(self.call("summarize", {"message":{},"now":0})["date"])
        self.call("summarize", {"message":None}, "invalid_params")
        self.call("prepare", {"message":{},"now":"wrong"}, "invalid_params")
        self.call("summaries", {"messages":[{}]*501}, "invalid_params")
        deep = part("text/plain","hidden")
        for _ in range(14):
            deep = {"parts":[deep]}
        self.assertEqual(self.call("prepare",{"message":{"payload":deep},"now":0})["body"]["text"], "")
        too_many = {"payload":{"parts":[{}]*4096}}
        self.call("prepare", {"message":too_many,"now":0}, "too_many_mime_parts")


if __name__ == "__main__":
    unittest.main()
