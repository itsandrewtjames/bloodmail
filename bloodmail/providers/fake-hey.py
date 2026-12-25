#!/usr/bin/python3
import json
import os
import pathlib
import sys

root = pathlib.Path(__file__).resolve().parent
args = sys.argv[1:]
body = sys.stdin.read() if "--help" not in args and (args[0] in ("compose", "reply") or args[:2] == ["draft", "edit"]) else ""
with (root / "hey-calls.jsonl").open("a") as log:
    log.write(json.dumps({"args": args, "body": body,
                          "leaked": any(k.startswith("BLOODMAIL_") for k in os.environ)}) + "\n")
if "--help" in args:
    flags = []
    if not (root / "hey-no-draft").exists():
        flags.append("--draft")
    if not (root / "hey-no-attach").exists():
        flags.append("--attach <PATH>")
    if args[:2] == ["draft", "edit"] and not (root / "hey-no-stdin").exists():
        flags.append("Read body from stdin")
    print(" ".join(flags))
    sys.exit()
if args[:2] == ["accounts", "list"]:
    email = "other@example.org" if (root / "hey-other-account").exists() else "owner@example.org"
    data = [{"id":"all", "email":""}, {"id":1, "email":email}]
elif args[0] == "box":
    postings = []
    if args[1] == "imbox" and "--page" not in args:
        data = {"postings": [{"id":12, "app_url":"https://app.hey.com/topics/34",
                              "creator":{"name":"Ada","email_address":"ada@example.org"},
                              "name":"Hello","created_at":"2026-01-01"}], "next_page":2}
    else:
        data = {"postings":postings, "next_page":None}
elif args[0] == "labels":
    data = [{"id": 71, "name": "Projects"}, {"id": 72, "name": "Inbox"}]
elif args[0] == "label":
    data = {"postings": [{"id": 12, "app_url": "https://app.hey.com/topics/34",
                          "creator": {"name": "Ada", "email_address": "ada@example.org"},
                          "name": "Hello", "seen": True}], "next_page": None}
elif args[:2] == ["draft", "list"]:
    data = [{"id": 81, "subject": "Draft subject"}]
    print(json.dumps({"ok": True, "data": data, "meta": {"next_page": None}}))
    sys.exit()
elif args[:3] == ["draft", "show", "81"]:
    data = {"id": 81, "subject": "Draft subject", "body": "Draft body",
            "to": ["to@example.org"], "cc": ["cc@example.org"], "bcc": ["bcc@example.org"],
            "updated_at": "2026-01-03"}
elif args[:3] == ["search", "--in", "trash"]:
    data = [] if "--page" in args else [{"id": 13, "topic_id": 35, "subject": "Second",
        "messages": [{"creator": {"name": "Bea", "email_address": "bea@example.org"}, "created_at": "2026-01-02"}]}]
elif args[0] == "search":
    if "--page" not in args:
        data = [{"id":12,"topic_id":34,"subject":"Invoice","messages":[
            {"creator":{"name":"Old","email_address":"old@example.org"},"created_at":"old"},
            {"creator":{"name":"Ada","email_address":"ada@example.org"},"created_at":"2026-01-01"}]}]
    elif args[args.index("--page") + 1] == "2":
        data = [{"id":13,"topic_id":35,"subject":"Second","messages":[
            {"creator":{"name":"Bea","email_address":"bea@example.org"},"created_at":"2026-01-02"}]}]
    else:
        data = []
    if (root / "hey-repeat").exists():
        data = [{"id":12,"topic_id":34,"subject":"Invoice","messages":[
            {"creator":{"name":"Ada","email_address":"ada@example.org"},"created_at":"2026-01-01"}]}]
elif args[:2] == ["threads", "35"]:
    data = [{"body":"Second body"}]
elif args[:2] == ["threads", "34"]:
    data = [{"body":"First"}, {"body":"Second"}]
    if (root / "hey-attachment").exists():
        data[1]["attachments"] = [{"filename":"report.pdf"}]
elif args[:2] == ["draft", "edit"]:
    data = {"id": int(args[2])}
elif args[0] in ("compose", "reply"):
    data = {"id": 82} if "--draft" in args else {}
elif args[0] in ("seen", "unseen", "trash", "spam", "move"):
    data = {}
else:
    print(json.dumps({"ok":False}))
    sys.exit()
print(json.dumps({"ok":not (root / "hey-reject").exists(), "data":data}))
