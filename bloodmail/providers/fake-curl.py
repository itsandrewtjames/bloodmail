#!/usr/bin/python3
import base64, email, email.policy, email.utils, json, os, sys
from pathlib import Path
from urllib.parse import parse_qs
root = Path(__file__).resolve().parent
config = sys.stdin.read()
values = {}
for line in config.splitlines():
    if " = " in line:
        key, value = line.split(" = ", 1)
        if value.startswith('"'):
            values.setdefault(key, []).append(json.loads(value))
url = values["url"][0]
method = values["request"][0]
headers = values.get("header", [])
body = values.get("data-binary", [""])[0]
with open(os.environ["TEST_UNUSED"] if "TEST_UNUSED" in os.environ else os.path.join(os.path.dirname(__file__), "calls.jsonl"), "a") as f:
    f.write(json.dumps({"url":url,"method":method,"headers":headers,"body":body,
                        "leaked":any(k.startswith("BLOODMAIL_") for k in os.environ)})+"\n")
if url.endswith("/oauth2/v2.0/devicecode"):
    scopes = parse_qs(body)["scope"][0]
    (root / "device-scope").write_text(scopes)
    result = {"device_code":"device-secret","user_code":"ABCD-1234",
              "verification_uri":"https://microsoft.com/devicelogin","expires_in":60,"interval":1}
elif url.endswith("/oauth2/v2.0/token"):
    form = parse_qs(body)
    if form["grant_type"][0].endswith("device_code"):
        pending = root / "pending"
        if not pending.exists():
            pending.touch()
            sys.stdout.write('{"error":"authorization_pending"}\n400')
            sys.exit()
        scopes = (root / "device-scope").read_text()
        result = {"access_token":"access-login","refresh_token":"refresh-login","scope":scopes}
        if (root / "missing-graph-scope").exists() and "graph.microsoft.com/Mail.Send" in scopes:
            result["scope"] = "User.Read"
    else:
        if form["refresh_token"][0] not in ("refresh-login", "refresh-rotated"):
            sys.exit(1)
        result = {"access_token":"access-rotated","refresh_token":"refresh-rotated","scope":form["scope"][0]}
elif "/me?$select=mail,userPrincipalName" in url:
    result = {"mail":"wrong@example.org" if (root / "wrong-account").exists() else "me@example.org",
              "userPrincipalName":"wrong@example.org" if (root / "wrong-account").exists() else "me@example.org"}
elif "/me/mailFolders/" in url and "?$select=id" in url:
    folder = url.split("/mailFolders/")[1].split("?")[0]
    result = {"id":{"archive":"ar","inbox":"in","sentitems":"se","drafts":"dr",
                    "deleteditems":"tr","junkemail":"junk"}[folder]}
elif url.endswith("/me/messages/m1/$value"):
    if "output" not in values:
        sys.exit(1)
    Path(values["output"][0]).write_bytes(b"Content-Type: text/calendar\r\n\r\n" + (root / "calendar.ics").read_bytes())
    sys.stdout.write("\n200")
    sys.exit()
elif url.endswith("/me/messages") and method == "POST":
    if "Content-Type: text/plain" in headers:
        raw = base64.b64decode(body)
        message = email.message_from_bytes(raw, policy=email.policy.default)
        def addresses(header):
            return [{"emailAddress":{"address":address}} for _, address in email.utils.getaddresses(
                message.get_all(header, []))]
        part = message.get_body(preferencelist=("html", "plain"))
        attachments = []
        for item in message.iter_attachments():
            data = item.get_payload(decode=True)
            attachments.append({"@odata.type":"#microsoft.graph.fileAttachment", "name":item.get_filename(),
                                "contentType":item.get_content_type(), "isInline":False, "size":len(data),
                                "contentBytes":base64.b64encode(data).decode()})
        state = {"subject":str(message["Subject"] or ""), "body":{"contentType":
                 "HTML" if part.get_content_type() == "text/html" else "Text", "content":part.get_content()},
                 "toRecipients":addresses("To"), "ccRecipients":addresses("Cc"), "bccRecipients":addresses("Bcc"),
                 "replyTo":addresses("Reply-To"), "attachments":attachments}
        second = (root / "graph-draft.json").exists()
        suffix = "-2" if second else ""
        (root / ("graph-draft-raw" + suffix + ".eml")).write_bytes(raw)
        state.update({"id":"draft2" if second else "draft1", "isDraft":True, "changeKey":"v1", "@odata.etag":'W/"v1"'})
        (root / ("graph-draft" + suffix + ".json")).write_text(json.dumps(state))
        if second and (root / "change-old-draft").exists():
            old_path = root / "graph-draft.json"
            old = json.loads(old_path.read_text())
            old.update({"changeKey":"v9", "@odata.etag":'W/"v9"'})
            old_path.write_text(json.dumps(old))
        sys.stdout.write(json.dumps(state) + "\n201")
        sys.exit()
    state = json.loads(body)
    state.update({"id":"draft1", "isDraft":True, "changeKey":"v1", "@odata.etag":'W/"v1"'})
    (root / "graph-draft.json").write_text(json.dumps(state))
    result = state
elif "/me/messages/draft1" in url or "/me/messages/draft2" in url:
    suffix = "-2" if "/me/messages/draft2" in url else ""
    path = root / ("graph-draft" + suffix + ".json")
    state = json.loads(path.read_text())
    if url.endswith("/$value"):
        raw = root / ("graph-draft-raw" + suffix + ".eml")
        if raw.exists():
            sys.stdout.buffer.write(raw.read_bytes() + b"\n200")
            sys.exit()
        kind = state.get("body", {}).get("contentType", "text").lower()
        sys.stdout.write("Content-Type: text/" + ("plain" if kind == "text" else "html") + "\r\n\r\nBody\n200")
        sys.exit()
    if "/attachments" in url:
        if method == "POST":
            state.setdefault("attachments", []).append(json.loads(body))
            state["changeKey"] = "v" + str(int(state["changeKey"][1:]) + 1)
            state["@odata.etag"] = 'W/"' + state["changeKey"] + '"'
            path.write_text(json.dumps(state))
            result = {"id":"a" + str(len(state["attachments"]))}
        else:
            result = {"value":[dict(a, id="a" + str(i), isInline=a.get("isInline", False)) for i, a in enumerate(state.get("attachments", []))]}
    elif method == "DELETE":
        if 'If-Match: ' + state["@odata.etag"] not in headers:
            sys.stdout.write("{}\n412")
        else:
            path.unlink()
            sys.stdout.write("\n204")
        sys.exit()
    elif method == "PATCH":
        if 'If-Match: ' + state["@odata.etag"] not in headers or (root / "draft-conflict").exists():
            sys.stdout.write("{}\n412")
            sys.exit()
        state.update(json.loads(body))
        state["changeKey"] = "v" + str(int(state["changeKey"][1:]) + 1)
        state["@odata.etag"] = 'W/"' + state["changeKey"] + '"'
        path.write_text(json.dumps(state))
        result = state
    elif url.endswith("/send") and method == "POST":
        if 'If-Match: ' + state["@odata.etag"] not in headers or (root / "draft-send-fail").exists():
            sys.stdout.write("{}\n500")
        else:
            (root / "graph-sent.json").write_text(json.dumps(state))
            sys.stdout.write("\n202")
        sys.exit()
    else:
        result = state
elif "/me/messages/m1/attachments" in url:
    if "/$value" in url:
        if "output" not in values:
            sys.exit(1)
        if url.endswith("/attachments/a1/$value"):
            data = b"\x00\xffbinary\n"
        elif url.endswith("/attachments/cal/$value"):
            data = (root / "calendar.ics").read_bytes()
        elif url.endswith("/attachments/inline1/$value"):
            data = b"PNG!"
        else:
            sys.exit(1)
        Path(values["output"][0]).write_bytes(data)
        sys.stdout.write("\n200")
        sys.exit()
    result = {"value":[
        {"@odata.type":"#microsoft.graph.fileAttachment","id":"a1","name":"report.bin",
         "contentType":"application/octet-stream","size":9},
        {"@odata.type":"#microsoft.graph.fileAttachment","id":"cal","name":"meeting.ics",
         "contentType":"text/calendar","size":len((root / "calendar.ics").read_bytes()) if (root / "calendar.ics").exists() else 0},
        {"@odata.type":"#microsoft.graph.itemAttachment","id":"item","name":"item",
         "contentType":"message/rfc822","size":10},
    ]}
    if (root / "inline-cid").exists():
        result["value"].append({"@odata.type":"#microsoft.graph.fileAttachment", "id":"inline1",
            "name":"logo.png", "contentType":"image/png", "size":4, "isInline":True, "contentId":"Logo@example"})
    if (root / "evil-parts").exists():
        result["@odata.nextLink"] = "https://evil.example/steal"
elif "/me/messages/m1" in url:
    state_path = root / "graph-state.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else {
        "id":"m1","isRead":False,"parentFolderId":"in","flag":{"flagStatus":"notFlagged"}}
    if method == "PATCH":
        state.update(json.loads(body))
        state_path.write_text(json.dumps(state))
    elif method == "POST" and "/move" in url:
        state["parentFolderId"] = json.loads(body)["destinationId"]
        state_path.write_text(json.dumps(state))
    result = state
elif "/me/messages?$search=" in url:
    rows = [
        {"id":"hit1","conversationId":"t1","subject":"Invoice","body":{"contentType":"text","content":"First"},
         "parentFolderId":"in","isRead":True},
        {"id":"hit2","conversationId":"t2","subject":"Second","body":{"contentType":"text","content":"Second"},
         "parentFolderId":"child","isRead":False},
        {"id":"trash","conversationId":"t3","subject":"Excluded","parentFolderId":"tr"},
        {"id":"junk","conversationId":"t4","subject":"Excluded","parentFolderId":"junk"},
    ]
    if "$skiptoken=next" in url:
        result = {"value":rows[1:]}
    else:
        result = {"value":rows[:1], "@odata.nextLink":url + "&$skiptoken=next"}
        if (root / "evil-search").exists():
            result["@odata.nextLink"] = "https://evil.example/v1.0/me/messages?steal=1"
elif url.endswith("/mailFolders?$top=100"):
    result = {"value":[{"id":"in","displayName":"Boîte de réception" if (root / "localized").exists() else "Inbox","childFolderCount":1}]}
elif url.endswith("/in/childFolders?$top=100"):
    result = {"value":[{"id":"child","displayName":"Projects","childFolderCount":0}]}
elif "/in/messages?" in url:
    result = {"value":[{"id":"m1","conversationId":"t1","subject":"Hello",
        "from":{"emailAddress":{"name":"Ada","address":"ada@example.org"}},
        "body":{"contentType":"text","content":"Hi 雪"},"receivedDateTime":"2026-01-01T12:00:00Z",
        "isRead":False,"flag":{"flagStatus":"flagged"},
        **({"hasAttachments":True} if (root / "attachment-flag").exists() else {})}]}
    if os.path.exists(os.path.join(os.path.dirname(__file__), "evil")):
        result["@odata.nextLink"] = "https://evil.example/steal"
    if (root / "html-body").exists():
        result["value"][0]["body"] = {"contentType":"html", "content":"<p>Hello &amp; 雪</p><script>bad()</script>"}
    if (root / "unsubscribe").exists():
        result["value"][0]["internetMessageHeaders"] = [
            {"name":"List-Unsubscribe", "value":"<https://news.example.org/leave>"},
            {"name":"List-Unsubscribe", "value":"<mailto:leave@example.org>"},
            {"name":"List-Unsubscribe-Post", "value":"List-Unsubscribe=One-Click"}]
    if (root / "reply-metadata").exists():
        result["value"][0].update({
            "replyTo":[{"emailAddress":{"address":"reply@example.org"}},{"emailAddress":{"address":"team@example.org"}}],
            "toRecipients":[{"emailAddress":{"address":"to@example.org"}}],
            "ccRecipients":[{"emailAddress":{"address":"cc@example.org"}}],
            "internetMessageId":"<current@example.org>",
            "internetMessageHeaders":[{"name":"In-Reply-To","value":"<parent@example.org>"},
                {"name":"References","value":"<first@example.org>\r\n <parent@example.org>"}]})
elif "/child/messages?" in url:
    result = {"value":[]}
    if (root / "folder-mode").exists():
        result = {"value":[{"id":"project1","conversationId":"project-thread","subject":"Project",
                            "body":{"contentType":"text","content":"Project body"},"isRead":True}]}
        if (root / "folder-pages").exists():
            if "$skiptoken=next" in url:
                result["value"][0]["id"] = "project2"
            else:
                result["@odata.nextLink"] = url + "&$skiptoken=next"
    if (root / "sync-draft").exists():
        result["value"] = [json.loads((root / "graph-draft.json").read_text())]
elif url.endswith("/me/sendMail") and method == "POST":
    if os.path.exists(os.path.join(os.path.dirname(__file__), "reject")):
        sys.stdout.write("{}\n500")
    else:
        sys.stdout.write("\n202")
    sys.exit()
else:
    sys.stdout.write("{}\n404")
    sys.exit()
sys.stdout.write(json.dumps(result)+"\n200")
