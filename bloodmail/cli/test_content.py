"""Native content preparation against synthetic MIME resources only."""
import base64
from email import policy
from email.parser import BytesParser
import json
import os
import shutil
from pathlib import Path
import subprocess
import tempfile
import unittest

CLI = Path(__file__).resolve().with_name("bloodmail-cli")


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
        cls.env = {"PATH":"", "HOME":str(root), "TZ":"UTC",
                   "XDG_CACHE_HOME":str(root / "cache"), "XDG_DOWNLOAD_DIR":str(root / "downloads"),
                   "XDG_RUNTIME_DIR":str(root / "runtime"),
                   "LD_LIBRARY_PATH":os.environ.get("LD_LIBRARY_PATH","")}
        (root / "runtime").mkdir(mode=0o700)
        for name in ("mail","gmail","cli"):
            (root/name).mkdir(mode=0o700)
        for address in ("fixture@example.org","contract@example.org"):
            profile=root/"gmail"/f"account-{address}.json"
            profile.write_text(json.dumps({"email":address}))
            profile.chmod(0o600)
        shutil.copy2(CLI.with_name("remote-worker"),root/"cli"/"remote-worker")
        runner=root/"run-linux"
        runner.write_text("""#!/usr/bin/python3
import json,sys
assert sys.argv[1:]==["gmail","--account","fixture@example.org","get","reader-fixture"]
print(json.dumps({"id":"reader-fixture","sender":"Ada","subject":"Reader","body":"Live fixture","html":"<p>Live fixture</p><script>bad()</script>"}))
""")
        runner.chmod(0o700)
        cls.env.update(PATH="/usr/bin:/bin",BLOODMAIL_ROOT=str(root),BLOODMAIL_DIR=str(root/"mail"),
                       BLOODMAIL_GMAIL_DIR=str(root/"gmail"),XDG_DATA_HOME=str(root))
        cls.root = root

    def call(self, method, params, error=None):
        return self.call_method("message." + method, params, error)

    def call_method(self, method, params, error=None):
        p = subprocess.run([CLI, "call", method, "--json"], input=json.dumps(params).encode(),
                           env=self.env, capture_output=True, timeout=20)
        data = json.loads(p.stdout)
        if error:
            self.assertEqual(p.returncode, 1, (data,p.stderr))
            self.assertEqual(data["error"]["code"], error)
            return
        self.assertEqual(p.returncode, 0, (data,p.stderr))
        return data["result"]

    def test_upstream_contract_cases_44_45_47_48_93_94_95(self):
        # Synthetic cases copied from tests/fixtures/backend-api.json, contractCases 44, 45,
        # 47, 48, 93, 94 and 95. No account or network is accessed.
        message = {"id":"fixture", "payload":{"mimeType":"text/plain", "headers":[
            {"name":"Subject","value":"API fixture"}, {"name":"From","value":"Sender <sender@example.org>"}],
            "body":{"data":"SGVsbG8g5ZCI5oiQ"}}, "labelIds":["INBOX","UNREAD"], "internalDate":"1700000000000"}
        p = {"message":message,"now":1700000000000}
        prepared = self.call("prepare",p)
        self.assertEqual((prepared["body"]["text"],prepared["summary"]["subject"],prepared["summary"]["id"]),
                         ("Hello 合成","API fixture","fixture"))
        self.assertIsInstance(prepared["attachments"],list)
        summary = self.call("summarize",p)
        self.assertEqual((summary["subject"],summary["id"],summary["unread"]),("API fixture","fixture",True))
        self.assertIsInstance(summary["from"],dict)
        self.assertIsInstance(summary["time"],str)
        rendered = self.call("render",{"html":"<p>API fixture</p>","options":{"allowRemoteImages":False,"withReader":True}})
        self.assertIsInstance(rendered["document"],dict)
        self.assertIsInstance(rendered["reader"]["document"],dict)
        self.assertIsInstance(rendered["html"],str)
        self.assertIsNone(self.call("prepareCached",{"accountId":"contract@example.org","id":"absent"}))
        png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8_x8AAwMCAO-aLa0AAAAASUVORK5CYII"
        expected = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aLa0AAAAASUVORK5CYII="
        self.assertEqual(self.call_method("attachment.image",{"data":png})["data"],expected)
        self.call_method("attachment.image",{"data":"bm90IGEgcGljdHVyZQ"},"public_image_refused")
        self.call_method("attachment.image",{"accountId":"imap:synthetic@example.invalid","id":"1.1:INBOX",
                                             "attachmentId":"part:2"},"attachment_image_unavailable")

    def test_render_sanitizes_and_never_fetches_remote_images(self):
        result = self.call("render", {"html":'<script>alert(1)</script><p onclick="evil()">Hello &amp; hi</p>'
                                      '<img src="https://images.example.org/p.png" onerror="evil()">'
                                      '<img src="javascript:evil()">',
                                      "options":{"withReader":True,"withPlainText":True}})
        self.assertNotIn("script",result["html"])
        self.assertNotIn("onclick",result["html"])
        self.assertNotIn("onerror",result["html"])
        self.assertNotIn("javascript:",result["html"])
        self.assertEqual(result["remoteImageSources"],["https://images.example.org/p.png"])
        self.assertEqual(result["images"],0)
        self.assertIsInstance(result["plainText"],dict)

    def test_cached_projection_and_attachment_desktop_operations(self):
        png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aLa0AAAAASUVORK5CYII=")
        fixture = self.root / "fixture.png"
        fixture.write_bytes(png)
        read = self.call_method("attachment.read",{"path":str(fixture)})
        self.assertEqual(base64.b64decode(read["data"]),png)
        self.assertEqual(read["mimeType"],"image/png")
        self.call_method("attachment.read",{"path":"relative.png"},"attachment_path_invalid")
        link = self.root / "link.png"
        link.symlink_to(fixture)
        self.call_method("attachment.read",{"path":str(link)},"attachment_not_regular")
        saved = self.call_method("attachment.store",{"filename":"../saved.png","data":read["data"]})
        self.assertEqual(Path(saved["path"]).parent, self.root / "downloads")
        self.assertEqual(Path(saved["path"]).read_bytes(),png)
        self.call_method("attachment.store",{"filename":"bad.html","data":b64("<script>bad</script>"),"open":True},
                         "attachment_open_refused")
        self.call_method("attachment.forget",{"path":str(fixture)},"attachment_not_owned")
        resource = {"id":"cached", "payload":{"mimeType":"text/plain", "headers":[],
                                              "body":{"data":b64("cached body")}}}
        self.call_method("cache.resourcePut",{"accountId":"fixture@example.org","id":"cached","resource":resource})
        projected = self.call("prepareCached",{"accountId":"fixture@example.org","id":"cached","now":0})
        self.assertEqual(projected["nativeContent"]["body"]["text"],"cached body")
        self.assertNotIn("data",projected["payload"]["body"])

    def test_reader_session_scopes_keys_cancellation_and_html(self):
        resource = {"id":"reader-fixture", "payload":{"mimeType":"text/html", "headers":[
            {"name":"Subject","value":"Reader fixture"}],
            "body":{"data":b64('<p>Cached <a href="https://example.org">link</a></p><script>bad()</script>')}}}
        self.call_method("cache.resourcePut",{"accountId":"fixture@example.org","id":"reader-fixture","resource":resource})
        def request(method, **params):
            return {"jsonrpc":"2.0","id":1,"method":method,"params":params}
        common = {"accountId":"fixture@example.org","id":"reader-fixture","now":0,"options":{}}
        frames = [
            request("reader.open",**common,requestId="one",cacheOnly=True),
            request("reader.cancel",accountId="fixture@example.org",requestId="cancelled"),
            request("reader.open",**common,requestId="cancelled",cacheOnly=False),
            request("reader.render",**{**common,"accountId":"contract@example.org"},readerKey="1"),
            request("reader.render",**common,readerKey="1"),
            request("reader.open",**common,requestId="live",cacheOnly=False),
            request("reader.open",**{**common,"accountId":"unknown@example.org"},requestId="unknown",cacheOnly=True),
            request("reader.open",**{**common,"id":"absent"},requestId="absent",cacheOnly=True),
        ]
        p = subprocess.run([CLI,"serve"],input=b"".join(json.dumps(f).encode()+b"\n" for f in frames),
                           env=self.env,capture_output=True,timeout=30)
        self.assertEqual(p.returncode,0,p.stderr)
        rows = [json.loads(line) for line in p.stdout.splitlines()]
        opened = rows[0]["result"]
        self.assertTrue(opened["hasHtml"])
        self.assertEqual(opened["readerKey"],"1")
        self.assertIn("nativeRender",opened)
        self.assertNotIn("html",opened["nativeContent"])
        self.assertNotIn("script",json.dumps(opened["nativeRender"]))
        self.assertEqual(rows[1]["result"],{"cancelled":True})
        self.assertEqual(rows[2]["error"]["message"],"reader_cancelled")
        self.assertEqual(rows[3]["error"]["message"],"reader_source_expired")
        self.assertEqual(rows[4]["result"]["readerKey"],"1")
        self.assertIn("Live fixture",json.dumps(rows[5]["result"]["nativeRender"]))
        self.assertNotIn("bad()",json.dumps(rows[5]["result"]["nativeRender"]))
        self.assertEqual(rows[6]["error"]["message"],"reader_account_unknown")
        self.assertIsNone(rows[7]["result"])

    def test_compose_mime_headers_attachments_and_calendar(self):
        fields = {"from":"sender@example.org", "fromName":"José", "to":"Jane <jane@example.org>",
                  "cc":"a@example.org", "bcc":"hidden@example.org", "replyTo":"reply@example.org",
                  "subject":"Résumé\r\nX-Injected: no", "body":"Hello\nworld", "boundary":"test-boundary",
                  "messageId":"<fixture@example.org>", "date":"Tue, 14 Nov 2023 22:13:20 +0000",
                  "inReplyTo":"<old@example.org>", "threadId":"thread", "draftId":"draft",
                  "attachments":[{"filename":"café.txt","mimeType":"text/plain","data":b64("file contents")},
                                 {"filename":"a|b.txt","mimeType":"text/plain","data":b64("second")} ]}
        result = self.call("compose", {"fields":fields})
        self.assertEqual((result["threadId"],result["draftId"]),("thread","draft"))
        raw = base64.urlsafe_b64decode(result["raw"]+"="*(-len(result["raw"])%4))
        message = BytesParser(policy=policy.default).parsebytes(raw)
        self.assertEqual(str(message["From"]),"José <sender@example.org>")
        self.assertEqual(str(message["Reply-To"]),"reply@example.org")
        self.assertNotIn("X-Injected",message.keys())
        self.assertEqual(str(message["Message-ID"]),"<fixture@example.org>")
        self.assertEqual([x.get_filename() for x in message.iter_attachments()],["café.txt","a|b.txt"])
        self.assertEqual([x.get_payload(decode=True) for x in message.iter_attachments()],[b"file contents",b"second"])
        self.call("compose", {"fields":{"to":"x@example.org\u0000"}},"invalid_message_header")
        self.call("compose", {"fields":{"attachments":[{"data":"!bad!"}]}},"invalid_attachment_encoding")
        cal = self.call("compose", {"fields":{**fields,"attachments":[],"calendar":{"method":"REPLY","text":"BEGIN:VCALENDAR"}}})
        raw = base64.urlsafe_b64decode(cal["raw"]+"="*(-len(cal["raw"])%4))
        msg = BytesParser(policy=policy.default).parsebytes(raw)
        self.assertEqual([p.get_content_type() for p in msg.iter_parts()],["text/plain","text/calendar"])
        self.assertEqual(msg.get_payload()[1].get_param("method"),"REPLY")

    def test_signature_import_inline_and_signed_compose(self):
        png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aLa0AAAAASUVORK5CYII="
        image = self.call("signatureImport", {"kind":"image","data":png})
        self.assertEqual(image["images"],1)
        self.assertIn("data:image/png;base64,"+png,image["html"])
        refused = self.call("signatureImport", {"kind":"image","data":b64("not an image")})
        self.assertIn("not a PNG",refused["problem"])
        html = '<p onclick="bad()">Jane</p><script>bad()</script><img src="https://example.org/track">'
        imported = self.call("signatureImport", {"kind":"html","data":html})
        self.assertIn("Jane",imported["plain"])
        self.assertNotIn("onclick",imported["html"])
        self.assertNotIn("script",imported["html"])
        self.assertNotIn("https://",imported["html"])
        inline = self.call("signatureInline", {"html":image["html"],"prefix":"logo"})
        self.assertEqual(inline["parts"][0]["cid"],"logo1@bloodmail")
        self.assertIn('src="cid:logo1@bloodmail"',inline["html"])
        composed = self.call("compose", {"fields":{"to":"a@example.org","body":"Hi\n\nJane", "signature":"Jane",
                                                   "signatureHtml":image["html"],"boundary":"test", "messageId":"<x@example.org>"}})
        raw = base64.urlsafe_b64decode(composed["raw"]+"="*(-len(composed["raw"])%4))
        msg = BytesParser(policy=policy.default).parsebytes(raw)
        self.assertEqual(msg.get_content_type(),"multipart/related")
        self.assertIn("<sig1@bloodmail>",[p.get("Content-ID") for p in msg.walk()])
        self.assertIsNotNone(msg["Date"].datetime)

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
