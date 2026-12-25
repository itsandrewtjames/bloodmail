"""Private JMAP RPC adapter. Network requests use the native HTTPS transport."""
import base64
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import quote, urlsplit, urljoin

PUBLIC_ADDRESS = ""
ROOT = Path(os.environ.get("BLOODMAIL_ROOT", "/"))
CORE = "urn:ietf:params:jmap:core"
MAIL = "urn:ietf:params:jmap:mail"
SUB = "urn:ietf:params:jmap:submission"
ROLES = ("inbox", "archive", "sent", "drafts", "junk", "trash")
LIMIT = 32 * 1024 * 1024
BOX_PROPERTIES = ["id", "name", "parentId", "role", "sortOrder", "totalEmails", "unreadEmails", "unreadThreads"]
LIST_PROPERTIES = ["id", "blobId", "threadId", "mailboxIds", "keywords", "size", "receivedAt",
                   "from", "to", "cc", "subject", "preview", "messageId", "inReplyTo", "references",
                   "header:List-Unsubscribe:asRaw", "header:List-Unsubscribe-Post:asRaw", "header:Date:asRaw"]


class Failure(Exception):
    pass


def fail(code="invalid_params"):
    raise Failure(code)


def clean(s, size=8192):
    return isinstance(s, str) and len(s.encode()) <= size and not any(ord(c) < 32 or ord(c) == 127 for c in s)


def url(s):
    if not clean(s) or not s or "\\" in s or any(c.isspace() for c in s):
        fail("jmap_invalid_url")
    try:
        u = urlsplit(s)
        if u.scheme != "https" or not u.hostname or u.username is not None or u.password is not None or u.fragment:
            fail("jmap_invalid_url")
        port = u.port or 443
    except ValueError:
        fail("jmap_invalid_url")
    return (u.hostname.lower(), port)


def origin_set(doc, root):
    result = {url(root)}
    for key in ("apiUrl", "downloadUrl", "uploadUrl", "eventSourceUrl"):
        if doc.get(key):
            endpoint = doc[key]
            if not isinstance(endpoint, str):
                fail("jmap_invalid_session")
            result.add(url(endpoint))
    return result


def credential(c):
    if not isinstance(c, dict):
        fail("jmap_invalid_credential")
    scheme, user, secret = (c.get(k) for k in ("scheme", "username", "secret"))
    if not clean(user, 65536) or not clean(secret, 65536):
        fail("jmap_invalid_credential")
    if scheme == "none" and not user and not secret:
        return c
    if scheme == "basic" and secret and ":" not in user:
        return c
    if scheme == "bearer" and secret:
        return c
    fail("jmap_invalid_credential")


def native_request(verb, endpoint, cred, data=b""):
    url(endpoint)
    credential(cred)
    if len(data) > LIMIT:
        fail("jmap_request_too_large")
    request = {"verb": verb, "url": endpoint, "credential": cred,
               "body": base64.b64encode(data).decode() if data else ""}
    try:
        run = subprocess.run([ROOT / "providers/bloodmail-provider", "jmap", "rpc-transport"],
                             input=json.dumps(request, separators=(",", ":")).encode(),
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=35)
        if run.returncode or len(run.stdout) > LIMIT * 4 // 3 + 65536:
            fail("jmap_network_failed")
        reply = json.loads(run.stdout)
        reply["bytes"] = base64.b64decode(reply.pop("body"), validate=True)
        return reply
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError):
        fail("jmap_network_failed")


def document(verb, endpoint, cred, data=b""):
    reply = native_request(verb, endpoint, cred, data)
    if reply["status"] == 401:
        fail("jmap_unauthorized")
    if not 200 <= reply["status"] < 300:
        fail("jmap_network_failed")
    try:
        result = json.loads(reply["bytes"])
    except (ValueError, UnicodeError):
        fail("jmap_invalid_response")
    if not isinstance(result, dict):
        fail("jmap_invalid_response")
    return result


def verify_doc(doc, root):
    if not isinstance(doc, dict):
        fail("jmap_invalid_session")
    caps = doc.get("capabilities", {})
    account = doc.get("primaryAccounts", {}).get(MAIL)
    if not isinstance(caps.get(CORE), dict) or not isinstance(caps.get(MAIL), dict) or not clean(account) or not account:
        fail("jmap_no_mailbox")
    cap = doc.get("accounts", {}).get(account, {}).get("accountCapabilities", {}).get(MAIL)
    if not isinstance(cap, dict):
        fail("jmap_no_mailbox")
    if "receivedAt" not in cap.get("emailQuerySortOptions", []):
        fail("jmap_unsupported_sort")
    url(doc.get("apiUrl", ""))
    origin_set(doc, root)
    return account


def call_api(doc, account, cred, root, calls, submission=False, known=None):
    endpoint = doc["apiUrl"]
    if url(endpoint) not in origin_set(doc, root):
        fail("jmap_destination_refused")
    using = [CORE, MAIL] + ([SUB] if submission else [])
    response = document("call", endpoint, cred,
                        json.dumps({"using": using, "methodCalls": calls}, separators=(",", ":")).encode())
    rows = response.get("methodResponses")
    if not isinstance(rows, list) or len(rows) > 4096:
        fail("jmap_invalid_response")
    result = {}
    for row in rows:
        if not isinstance(row, list) or len(row) != 3 or not isinstance(row[1], dict):
            fail("jmap_invalid_response")
        method, args, tag = row
        if method == "error":
            key = tag + ":implicit" if tag in result else tag
            if key in result:
                fail("jmap_invalid_response")
            result[key] = (method, args)
            continue
        if args.get("accountId", account) != account:
            fail("jmap_invalid_response")
        if tag in result:
            if tag + ":implicit" in result:
                fail("jmap_invalid_response")
            result[tag + ":implicit"] = (method, args)
        else:
            result[tag] = (method, args)
        kind = method.split("/", 1)[0]
        state = args.get("newState", args.get("state"))
        if known is not None and kind in ("Email", "Mailbox", "Thread", "Identity", "EmailSubmission") and clean(state, 4096):
            known[kind] = state
    return result


def argument(reply, tag, method):
    row = reply.get(tag)
    if not row or row[0] != method:
        fail("jmap_method_failed")
    return row[1]


def role_map(boxes):
    roles = {}
    fallback = {"sent": ("sent", "sent mail", "sent items", "sent messages"),
                "trash": ("trash", "deleted", "deleted items", "deleted messages"),
                "drafts": ("draft", "drafts"), "archive": ("archive", "all mail"),
                "junk": ("junk", "junkemail", "junk email", "junk-email", "junke-mail", "junk e-mail",
                         "junk-e-mail", "spam", "bulk mail")}
    for role in ROLES:
        match = next((b for b in boxes if str(b.get("role", "")).lower() == role), None)
        if match is None:
            match = next((b for b in boxes if not b.get("parentId") and
                          str(b.get("name", "")).lower() in fallback.get(role, ())), {})
        roles[role] = match.get("id", "")
    return roles


def session(cred=None):
    root = os.environ.get("BLOODMAIL_JMAP_URL", "")
    url(root)
    if cred is None:
        token = os.environ.get("BLOODMAIL_JMAP_TOKEN", "")
        if os.environ.get("BLOODMAIL_JMAP_AUTH") == "basic":
            try:
                user, secret = base64.b64decode(token, validate=True).decode().split(":", 1)
            except (ValueError, UnicodeError):
                fail("jmap_invalid_credential")
            cred = {"scheme": "basic", "username": user, "secret": secret}
        else:
            cred = {"scheme": "bearer", "username": "", "secret": token}
    credential(cred)
    doc = document("session", root, cred)
    account = verify_doc(doc, root)
    expected = os.environ.get("BLOODMAIL_JMAP_ACCOUNT", "")
    user = os.environ.get("BLOODMAIL_JMAP_SESSION_USER", "")
    if (expected and expected != account) or (user and doc.get("username") != user):
        fail("jmap_invalid_session")
    return root, cred, doc, account


def api(ctx, calls, submission=False):
    root, cred, doc, account, known = ctx
    return call_api(doc, account, cred, root, calls, submission, known)


def snapshot(cred=None):
    root, cred, doc, account = session(cred)
    ctx = (root, cred, doc, account, {})
    boxes = argument(api(ctx, [["Mailbox/get", {"accountId": account, "ids": None, "properties": BOX_PROPERTIES}, "0"]]),
                     "0", "Mailbox/get").get("list")
    if not isinstance(boxes, list) or len(boxes) > 10000 or any(not isinstance(b, dict) or not clean(b.get("id")) or not b["id"] for b in boxes):
        fail("jmap_invalid_response")
    if len({b["id"] for b in boxes}) != len(boxes):
        fail("jmap_invalid_response")
    return ctx, boxes, role_map(boxes)


def text(p, key, default=None):
    s = p.get(key, default)
    if not clean(s, 65536):
        fail()
    return s


def ids(p):
    values = p.get("ids")
    if not isinstance(values, list) or len(values) > 4096 or any(not clean(v, 1024) or not v.strip() for v in values):
        fail()
    return list(dict.fromkeys(v.strip() for v in values))


def object_limit(ctx, key, fallback):
    n = ctx[2].get("capabilities", {}).get(CORE, {}).get(key, fallback)
    return min(4096, max(1, n)) if isinstance(n, int) and not isinstance(n, bool) else fallback


def hdr(s):
    return str(s or "").replace("\r", " ").replace("\n", " ").strip()


def addresses(values):
    out = []
    for value in values or []:
        if not isinstance(value, dict) or not hdr(value.get("email")):
            continue
        name, addr = hdr(value.get("name")), hdr(value["email"])
        if name:
            if name.isascii():
                name = '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'
            else:
                name = "=?UTF-8?B?" + base64.b64encode(name.encode()).decode() + "?="
            out.append(f"{name} <{addr}>")
        else:
            out.append(addr)
    return ", ".join(out)


def label_ids(email, roles):
    kw, boxes = email.get("keywords", {}), email.get("mailboxIds", {})
    labels = []
    if not kw.get("$seen"):
        labels.append("UNREAD")
    if kw.get("$flagged"):
        labels.append("STARRED")
    if kw.get("$draft") or roles["drafts"] and boxes.get(roles["drafts"]):
        labels.append("DRAFT")
    for role, label in (("inbox", "INBOX"), ("sent", "SENT"), ("trash", "TRASH"), ("junk", "SPAM")):
        if roles[role] and boxes.get(roles[role]):
            labels.append(label)
    return labels


def message(email, roles, full=False):
    headers = []
    for name, value in (("From", addresses(email.get("from"))), ("To", addresses(email.get("to"))),
                        ("Cc", addresses(email.get("cc"))), ("Subject", hdr(email.get("subject")))):
        if value:
            headers.append({"name": name, "value": value})
    for name, key in (("Message-ID", "messageId"), ("In-Reply-To", "inReplyTo"), ("References", "references")):
        value = " ".join(v if v.startswith("<") and v.endswith(">") else f"<{v}>" for v in email.get(key, []) if isinstance(v, str) and v)
        if value:
            headers.append({"name": name, "value": hdr(value)})
    for name in ("Date", "List-Unsubscribe", "List-Unsubscribe-Post"):
        value = hdr(email.get(f"header:{name}:asRaw", email.get(f"header:{name}")))
        if value:
            headers.append({"name": name, "value": value})
    values = email.get("bodyValues") or {}
    def part(node, depth=0):
        if not isinstance(node, dict) or depth > 12:
            return {}
        kind = str(node.get("type") or "application/octet-stream").lower()
        pid = node.get("partId") or ""
        children = [part(v, depth + 1) for v in node.get("subParts") or []]
        out = {"partId": pid, "mimeType": kind, "filename": node.get("name") or "",
               "headers": node.get("headers") or [], "body": {"size": node.get("size") or 0}, "parts": children}
        if node.get("cid"):
            out["cid"] = node["cid"]
        if not children and kind.startswith("text/") and pid in values:
            raw = str(values[pid].get("value") or "").encode()
            out["mimeType"] = kind + "; charset=utf-8"
            out["body"] = {"size": len(raw), "data": base64.urlsafe_b64encode(raw).decode().rstrip("=")}
        else:
            if kind.startswith("text/") and node.get("charset"):
                out["mimeType"] += "; charset=" + node["charset"]
            if node.get("blobId"):
                out["body"]["attachmentId"] = node["blobId"]
        return out
    payload = {"mimeType": "text/plain", "headers": headers, "body": {"size": 0}, "parts": []}
    if full and isinstance(email.get("bodyStructure"), dict):
        payload = part(email["bodyStructure"])
        names = {h["name"].lower() for h in headers}
        headers.extend(h for h in email.get("headers") or [] if isinstance(h, dict) and
                       isinstance(h.get("name"), str) and h["name"].lower() not in names)
        payload["headers"] = headers
    date = ""
    try:
        import datetime
        date = str(int(datetime.datetime.fromisoformat(email["receivedAt"].replace("Z", "+00:00")).timestamp() * 1000))
    except (KeyError, ValueError, TypeError, OverflowError):
        pass
    preview = str(email.get("preview") or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return {"id": email.get("id", ""), "threadId": email.get("threadId", ""), "labelIds": label_ids(email, roles),
            "internalDate": date, "sizeEstimate": email.get("size") or 0, "payload": payload, "snippet": preview}


def get_emails(ctx, wanted, full=False):
    if not wanted:
        return []
    result = []
    limit = object_limit(ctx, "maxObjectsInGet", 256)
    for offset in range(0, len(wanted), limit):
        props = LIST_PROPERTIES + (["headers", "bodyStructure", "bodyValues"] if full else [])
        args = {"accountId": ctx[3], "ids": wanted[offset:offset + limit], "properties": props}
        if full:
            args.update(bodyProperties=["partId", "blobId", "size", "name", "type", "charset", "disposition", "cid", "headers"],
                        fetchTextBodyValues=True, fetchHTMLBodyValues=True)
        rows = argument(api(ctx, [["Email/get", args, "0"]]), "0", "Email/get").get("list")
        if not isinstance(rows, list):
            fail("jmap_invalid_response")
        result.extend(rows)
    return result


def fill(template, **values):
    for key, value in values.items():
        template = template.replace("{" + key + "}", quote(str(value), safe=""))
    if "{" in template or "}" in template:
        fail("jmap_invalid_url")
    return template


def filter_query(query, roles):
    query = query.strip()
    kind, sep, value = query.partition(":")
    if not sep or kind not in ("role", "mailbox", "text"):
        kind, value = "text", query
    value = value.strip()
    if not value:
        kind, value = "role", "inbox"
    if kind == "text":
        exclude = [roles[k] for k in ("junk", "trash") if roles[k]]
        return {"operator": "AND", "conditions": [{"text": value}, {"inMailboxOtherThan": exclude}]} if exclude else {"text": value}
    words = value.split()
    if kind == "mailbox":
        return {"inMailbox": words[0]}
    role = words[0].lower()
    if not roles.get(role):
        fail("jmap_missing_mailbox")
    result = {"inMailbox": roles[role]}
    if len(words) > 1 and words[1].lower() == "unseen":
        result["notKeyword"] = "$seen"
    if len(words) > 1 and words[1].lower() == "flagged":
        result["hasKeyword"] = "$flagged"
    return result


def list_page(ctx, p, roles):
    query = text(p, "query", "")
    limit = p.get("maxResults", 25)
    if not isinstance(limit, int) or isinstance(limit, bool):
        fail()
    limit = min(1000, max(1, limit))
    token = text(p, "pageToken", "")
    pos, sep, anchor = token.partition("|")
    position = int(pos) if sep and pos.isdecimal() and len(pos) < 18 else 0
    args = {"accountId": ctx[3], "filter": filter_query(query, roles), "sort": [{"property": "receivedAt", "isAscending": False}],
            "collapseThreads": True, "limit": limit, "calculateTotal": True}
    if anchor:
        args.update(anchor=anchor, anchorOffset=1)
    else:
        args["position"] = position
    reply = api(ctx, [["Email/query", args, "0"]])
    if reply.get("0", (None, {}))[0] == "error" and reply["0"][1].get("type") == "anchorNotFound" and anchor:
        args.pop("anchor", None)
        args.pop("anchorOffset", None)
        args["position"] = position
        reply = api(ctx, [["Email/query", args, "0"]])
    page = argument(reply, "0", "Email/query")
    found = page.get("ids")
    if not isinstance(found, list) or any(not clean(v) or not v for v in found):
        fail("jmap_invalid_response")
    end = (page.get("position") or 0) + len(found)
    total = page.get("total")
    more = end < total if isinstance(total, int) else len(found) >= limit
    return {"ids": found, "threadIds": [], "nextPageToken": f"{end}|{found[-1]}" if more and found else "",
            "estimate": total if isinstance(total, int) else end + int(len(found) >= limit), "state": page.get("queryState", "")}


def verify(p):
    address, secret = text(p, "address"), text(p, "secret")
    settings = p.get("settings")
    if not isinstance(settings, dict) or not address or not secret:
        fail()
    user = text(settings, "username", "") or address
    endpoint = text(settings, "sessionUrl", "")
    typed = bool(endpoint)
    if not endpoint:
        if address.count("@") != 1:
            fail("jmap_discovery_failed")
        domain = address.rsplit("@", 1)[1]
        if not re.fullmatch(r"[A-Za-z0-9.-]+", domain):
            fail("jmap_discovery_failed")
        endpoint = f"https://{domain}/.well-known/jmap"
    elif "://" not in endpoint:
        endpoint = f"https://{endpoint}/jmap/session"
    url(endpoint)
    if urlsplit(endpoint).path in ("", "/"):
        endpoint = endpoint.rstrip("/") + "/jmap/session"
    basic = credential({"scheme": "basic", "username": user, "secret": secret})
    if not typed:
        none = {"scheme": "none", "username": "", "secret": ""}
        probe = native_request("session", endpoint, none)
        if probe["status"] in (301, 302, 303, 307, 308):
            endpoint = probe.get("redirect") or ""
            url(endpoint)
            probe = native_request("session", endpoint, none)
        try:
            body = json.loads(probe["bytes"])
        except ValueError:
            body = {}
        if not (probe["status"] == 200 and isinstance(body, dict) and isinstance(body.get("capabilities", {}).get(CORE), dict)
                or probe["status"] == 401 and (probe["bytes"].strip() == b"No Authorization header"
                    or isinstance(body, dict) and str(body.get("type", "")).startswith("urn:ietf:params:jmap:error:"))):
            fail("jmap_discovery_failed")
    schemes = ("bearer", "basic") if settings.get("authScheme") == "bearer" else ("basic", "bearer")
    for scheme in schemes:
        cred = basic if scheme == "basic" else credential({"scheme": "bearer", "username": user, "secret": secret})
        reply = native_request("session", endpoint, cred)
        if reply["status"] == 401:
            continue
        if reply["status"] != 200:
            fail("jmap_network_failed")
        try:
            doc = json.loads(reply["bytes"])
        except ValueError:
            fail("jmap_invalid_session")
        account = verify_doc(doc, endpoint)
        ctx = (endpoint, cred, doc, account, {})
        boxes = argument(api(ctx, [["Mailbox/get", {"accountId": account, "ids": None, "properties": BOX_PROPERTIES}, "0"]]),
                         "0", "Mailbox/get").get("list")
        if not isinstance(boxes, list):
            fail("jmap_invalid_response")
        return {"session": doc, "mailboxes": boxes, "sessionUrl": endpoint, "authScheme": scheme,
                "accountId": account, "canSend": can_send(doc, account), "mailboxCount": len(boxes)}
    fail("jmap_unauthorized")


def can_send(doc, account):
    return (isinstance(doc.get("capabilities", {}).get(SUB), dict)
            and isinstance(doc.get("accounts", {}).get(account, {}).get("accountCapabilities", {}).get(SUB), dict)
            and not doc.get("accounts", {}).get(account, {}).get("isReadOnly", False)
            and os.environ.get("BLOODMAIL_JMAP_CAN_SEND") != "0")


def authorize(p, cred):
    credential(cred)
    if cred["scheme"] == "none":
        fail("jmap_destination_refused")
    root = os.environ.get("BLOODMAIL_JMAP_URL", "")
    endpoint, verb = text(p, "url"), text(p, "verb")
    if verb not in ("session", "call", "download", "upload", "stream"):
        fail()
    target = url(endpoint)
    root_origin = url(root)
    if verb == "session" and endpoint == root:
        return
    doc = document("session", root, cred)
    verify_doc(doc, root)
    if target not in origin_set(doc, root):
        fail("jmap_destination_refused")


def raw_request(p):
    cred = credential(p.get("credential"))
    verb, endpoint = text(p, "verb"), text(p, "url")
    authorize(p, cred)
    body = p.get("body", "") if verb in ("call", "upload") else ""
    if not isinstance(body, str) or len(body.encode()) > LIMIT:
        fail("jmap_request_too_large")
    if verb == "call":
        try:
            json.loads(body)
        except ValueError:
            fail("jmap_invalid_request")
    reply = native_request(verb, endpoint, cred, body.encode())
    binary = reply.pop("bytes")
    try:
        payload = base64.b64encode(binary).decode() if verb == "download" else binary.decode()
    except UnicodeError:
        fail("jmap_invalid_response")
    return {"exit": 0, "status": reply["status"], "redirect": reply.get("redirect", ""), "body": payload, "stderr": ""}


def labels(boxes, roles):
    by_id = {b["id"]: b for b in boxes}
    result = []
    for box in boxes:
        parts, seen, cur = [hdr(box.get("name"))], {box["id"]}, box
        for _ in range(32):
            parent = cur.get("parentId")
            if not parent or parent in seen or parent not in by_id:
                break
            seen.add(parent)
            cur = by_id[parent]
            parts.insert(0, hdr(cur.get("name")))
        result.append((box.get("sortOrder", 0), {"id": box["id"], "name": " / ".join(parts),
                       "rawName": box["id"], "system": box["id"] in roles.values(), **counts(box)}))
    result.sort(key=lambda x: (x[0] if isinstance(x[0], int) else 0, x[1]["name"]))
    return [item for _, item in result]


def counts(box):
    return {"id": box.get("id", ""), "unread": box.get("unreadEmails", 0) or 0,
            "total": box.get("totalEmails", 0) or 0, "threadsUnread": box.get("unreadThreads", 0) or 0}


def thread_blocks(ctx, emails, roles, viewed=""):
    tids = list(dict.fromkeys(e.get("threadId") for e in emails if e.get("threadId")))
    if not tids:
        return {}
    limit = object_limit(ctx, "maxObjectsInGet", 256)
    threads = {}
    for offset in range(0, len(tids), limit):
        rows = argument(api(ctx, [["Thread/get", {"accountId": ctx[3], "ids": tids[offset:offset + limit]}, "0"]]),
                        "0", "Thread/get").get("list", [])
        threads.update({r.get("id"): r.get("emailIds", []) for r in rows if isinstance(r, dict)})
    member_ids = list(dict.fromkeys(i for members in threads.values() for i in members if isinstance(i, str)))
    if len(member_ids) > 65536:
        fail("jmap_request_too_large")
    members = {}
    for offset in range(0, len(member_ids), limit):
        chunk = member_ids[offset:offset + limit]
        args = {"accountId": ctx[3], "ids": chunk, "properties": ["id", "threadId", "mailboxIds", "keywords"]}
        for e in argument(api(ctx, [["Email/get", args, "0"]]), "0", "Email/get").get("list", []):
            members[e["id"]] = e
    result = {}
    for e in emails:
        tid = e.get("threadId", "")
        visible = []
        for i in threads.get(tid, []):
            m = members.get(i)
            if not m:
                continue
            boxes = m.get("mailboxIds", {})
            if (viewed in (roles["junk"], roles["trash"]) and viewed
                    and not boxes.get(viewed)) or (viewed not in (roles["junk"], roles["trash"])
                    and any(k and boxes.get(k) for k in (roles["junk"], roles["trash"]))):
                continue
            visible.append(m)
        result[e["id"]] = {"id": tid, "count": len(visible),
                            "unread": any(not m.get("keywords", {}).get("$seen") for m in visible),
                            "flagged": any(m.get("keywords", {}).get("$flagged") for m in visible),
                            "memberIds": [m["id"] for m in visible]}
    return result


def read_messages(ctx, wanted, roles, full=False, blocks=False):
    emails = get_emails(ctx, wanted, full)
    by_id = {e.get("id"): e for e in emails}
    threads = thread_blocks(ctx, emails, roles) if blocks else {}
    result = []
    for i in wanted:
        if i not in by_id:
            continue
        item = message(by_id[i], roles, full)
        if i in threads:
            item["thread"] = threads[i]
        result.append(item)
    return result


def applies(action, boxes, roles):
    # Planned mutations already checked membership while expanding the plan.
    if boxes is None:
        return True
    if action == "archive":
        return not roles["inbox"] or bool(boxes.get(roles["inbox"]))
    if action == "inbox":
        return not roles["inbox"] or not boxes.get(roles["inbox"])
    if action == "trash":
        return not boxes.get(roles["trash"])
    if action == "untrash":
        return not roles["trash"] or bool(boxes.get(roles["trash"]))
    if action == "spam":
        return not boxes.get(roles["junk"])
    return True


def pointer(s):
    return s.replace("~", "~0").replace("/", "~1")


def patch(added, removed, roles, boxes):
    result = {}
    for label, key, on, off in (("UNREAD", "keywords/$seen", None, True),
                                ("STARRED", "keywords/$flagged", True, None)):
        if label in added:
            result[key] = on
        if label in removed:
            result[key] = off
    move = None
    if "INBOX" in removed:
        move = ("archive", "inbox", False, "archive")
    if "INBOX" in added:
        move = ("inbox", "archive", False, "inbox")
    if "TRASH" in removed:
        move = ("inbox", "trash", False, "untrash")
    if "TRASH" in added:
        move = ("trash", "", True, "trash")
    if "SPAM" in added:
        move = ("junk", "", True, "spam")
    if move:
        to, source, replace, action = move
        if not roles[to]:
            fail("jmap_missing_mailbox")
        if applies(action, boxes, roles):
            if replace:
                result["mailboxIds"] = {roles[to]: True}
            else:
                result["mailboxIds/" + pointer(roles[to])] = True
                if roles[source] and roles[source] != roles[to]:
                    result["mailboxIds/" + pointer(roles[source])] = None
            if to == "junk":
                result.update({"keywords/$junk": True, "keywords/$notjunk": None})
    return result


def learns_junk(doc, account):
    return (isinstance(doc.get("capabilities", {}).get("urn:stalwart:jmap"), dict)
            or isinstance(doc.get("accounts", {}).get(account, {}).get("accountCapabilities", {}).get("urn:stalwart:jmap"), dict)
            or (urlsplit(doc.get("apiUrl", "")).hostname or "").endswith(".fastmail.com"))


def action_id(value):
    # Opaque IDs are never trimmed or coerced. Bidi controls can obscure a
    # reviewed target in a terminal just as control characters can.
    if (not clean(value, 8192) or not value or any(
            ord(c) in (0x061c, 0x200e, 0x200f) or 0x202a <= ord(c) <= 0x202e
            or 0x2066 <= ord(c) <= 0x2069 for c in value)):
        fail("mail_action_invalid_target")
    return value


def action_availability(ctx, roles, operation):
    if operation not in ("read", "unread", "star", "unstar", "archive", "trash", "spam"):
        fail()
    if operation == "archive" and not roles["archive"]:
        fail("mail_action_unavailable")
    if operation == "spam" and (not roles["junk"] or not learns_junk(ctx[2], ctx[3])):
        fail("mail_action_unavailable")
    if operation == "trash" and not roles["trash"]:
        fail("mail_action_destination_unavailable")


def action_emails(ctx, wanted):
    result = {}
    limit = object_limit(ctx, "maxObjectsInGet", 256)
    for offset in range(0, len(wanted), limit):
        chunk = wanted[offset:offset + limit]
        args = {"accountId": ctx[3], "ids": chunk, "properties": ["id", "threadId", "mailboxIds"]}
        rows = argument(api(ctx, [["Email/get", args, "0"]]), "0", "Email/get").get("list")
        if not isinstance(rows, list):
            fail("jmap_invalid_response")
        for row in rows:
            if not isinstance(row, dict):
                fail("mail_action_invalid_target")
            id_ = action_id(row.get("id"))
            boxes = row.get("mailboxIds")
            if (id_ not in chunk or id_ in result or not isinstance(boxes, dict)
                    or any(v is not True for v in boxes.values())):
                fail("mail_action_invalid_target")
            result[id_] = row
    if len(result) != len(wanted):
        fail("mail_action_target_unknown")
    return result


def action_plan(ctx, roles, p):
    operation, raw = p.get("operation"), p.get("ids")
    if not isinstance(raw, list) or not 1 <= len(raw) <= 1000:
        fail()
    requested = list(dict.fromkeys(action_id(i) for i in raw))
    action_availability(ctx, roles, operation)
    representatives = action_emails(ctx, requested)
    if operation == "star":
        return requested
    threads = list(dict.fromkeys(action_id(representatives[i].get("threadId")) for i in requested))
    members, seen_members, all_ids = {}, set(), []
    count = size = 0
    limit = object_limit(ctx, "maxObjectsInGet", 256)
    for offset in range(0, len(threads), limit):
        chunk = threads[offset:offset + limit]
        args = {"accountId": ctx[3], "ids": chunk}
        rows = argument(api(ctx, [["Thread/get", args, "0"]]), "0", "Thread/get").get("list")
        if not isinstance(rows, list):
            fail("jmap_invalid_response")
        for row in rows:
            if not isinstance(row, dict):
                fail("mail_action_invalid_target")
            tid = action_id(row.get("id"))
            values = row.get("emailIds")
            if tid not in chunk or tid in members or not isinstance(values, list):
                fail("mail_action_invalid_target")
            count += len(values)
            if count > 2000:
                fail("mail_action_target_limit")
            members[tid] = []
            for value in values:
                id_ = action_id(value)
                size += len(id_.encode())
                if size > 4 * 1024 * 1024:
                    fail("jmap_response_too_large")
                members[tid].append(id_)
                if id_ not in seen_members:
                    seen_members.add(id_)
                    all_ids.append(id_)
    if len(members) != len(threads):
        fail("mail_action_target_unknown")
    emails = action_emails(ctx, all_ids)
    targets, seen = [], set()
    projected_count = projected_bytes = 0
    for id_ in requested:
        representative = representatives[id_]
        boxes = representative["mailboxIds"]
        viewed = roles["junk"] if roles["junk"] and boxes.get(roles["junk"]) else (
            roles["trash"] if roles["trash"] and boxes.get(roles["trash"]) else "")
        for member in members[representative["threadId"]]:
            row = emails[member]
            if row.get("threadId") != representative["threadId"]:
                fail("mail_action_invalid_target")
            membership = row["mailboxIds"]
            if viewed:
                if not membership.get(viewed):
                    continue
            elif any(role and membership.get(role) for role in (roles["junk"], roles["trash"])):
                continue
            # The planner excludes non-Inbox members for archive and Sent
            # members for spam. Other operations include every visible member.
            applicable = (not roles["inbox"] or bool(membership.get(roles["inbox"]))) if operation == "archive" else (
                not roles["sent"] or not membership.get(roles["sent"])) if operation == "spam" else True
            if applicable:
                projected_count += 1
                projected_bytes += len(member.encode())
                if projected_count > 2000:
                    fail("mail_action_target_limit")
                if projected_bytes > 4 * 1024 * 1024:
                    fail("jmap_response_too_large")
                if member not in seen:
                    seen.add(member)
                    targets.append(member)
    if not targets:
        fail("mail_action_target_unknown")
    return targets


def action_apply(ctx, roles, p):
    operation, raw = p.get("operation"), p.get("ids")
    if not isinstance(raw, list) or not 1 <= len(raw) <= 2000:
        fail()
    targets = list(dict.fromkeys(action_id(i) for i in raw))
    action_availability(ctx, roles, operation)
    changes = {"read": ([], ["UNREAD"]), "unread": (["UNREAD"], []),
               "star": (["STARRED"], []), "unstar": ([], ["STARRED"]),
               "archive": ([], ["INBOX"]), "trash": (["TRASH"], []),
               "spam": (["SPAM"], ["INBOX"])}
    added, removed = changes[operation]
    patch_value = patch(added, removed, roles, None)
    if not patch_value:
        fail()
    succeeded = []
    limit = object_limit(ctx, "maxObjectsInSet", 128)
    for offset in range(0, len(targets), limit):
        chunk = targets[offset:offset + limit]
        try:
            reply = argument(api(ctx, [["Email/set", {"accountId": ctx[3],
                "update": {id_: patch_value for id_ in chunk}}, "0"]]), "0", "Email/set")
            updated, failed = reply.get("updated"), reply.get("notUpdated")
            updated = {} if updated is None else updated
            failed = {} if failed is None else failed
            if not isinstance(updated, dict) or not isinstance(failed, dict):
                break
            if set(updated) & set(failed) or set(updated) | set(failed) != set(chunk):
                break
            succeeded.extend(id_ for id_ in chunk if id_ in updated)
        except Failure:
            # Never retry an uncertain submission or send later chunks.
            break
    return {"succeededIds": succeeded, "failedIds": [i for i in targets if i not in succeeded]}


def modify(ctx, p, roles, method):
    wanted = ids(p) if isinstance(p.get("ids"), list) else [text(p, "id")]
    if any(not i or not clean(i) for i in wanted):
        fail()
    added, removed = p.get("addLabelIds", []), p.get("removeLabelIds", [])
    if method == "jmap.trash":
        added, removed = ["TRASH"], []
    elif method == "jmap.untrash":
        added, removed = [], ["TRASH"]
    if not isinstance(added, list) or not isinstance(removed, list) or any(not isinstance(i, str) for i in added + removed):
        fail()
    if "SPAM" in added and not learns_junk(ctx[2], ctx[3]):
        fail("jmap_spam_unavailable")
    args = {"accountId": ctx[3], "ids": wanted, "properties": ["id", "mailboxIds", "keywords"]}
    rows = argument(api(ctx, [["Email/get", args, "0"]]), "0", "Email/get").get("list", [])
    by_id = {e["id"]: e for e in rows}
    updates = {}
    for i in wanted:
        if i not in by_id:
            if len(wanted) == 1:
                fail("jmap_message_not_found")
            continue
        change = patch(added, removed, roles, by_id[i].get("mailboxIds", {}))
        if change:
            updates[i] = change
    limit = object_limit(ctx, "maxObjectsInSet", 128)
    for offset in range(0, len(updates), limit):
        batch = dict(list(updates.items())[offset:offset + limit])
        reply = argument(api(ctx, [["Email/set", {"accountId": ctx[3], "update": batch}, "0"]]), "0", "Email/set")
        if reply.get("notUpdated"):
            fail("jmap_update_failed")
    return None


def identities(ctx):
    if not can_send(ctx[2], ctx[3]):
        return []
    rows = argument(api(ctx, [["Identity/get", {"accountId": ctx[3], "ids": None}, "0"]], True),
                    "0", "Identity/get").get("list", [])
    address = PUBLIC_ADDRESS
    return [{"id": r["id"], "email": r["email"], "displayName": hdr(r.get("name")),
             "isPrimary": bool(address and r["email"].lower() == address.lower()),
             "isDefault": bool(address and r["email"].lower() == address.lower())}
            for r in rows if isinstance(r, dict) and r.get("id") and r.get("email")]


def destroy_draft(ctx, draft, roles):
    if not draft or not clean(draft) or not roles["drafts"]:
        fail("jmap_update_failed")
    args = {"accountId": ctx[3], "ids": [draft], "properties": ["id", "mailboxIds", "keywords"]}
    reply = argument(api(ctx, [["Email/get", args, "0"]]), "0", "Email/get")
    rows = reply.get("list", [])
    if len(rows) != 1 or rows[0].get("id") != draft or not rows[0].get("mailboxIds", {}).get(roles["drafts"]) or not rows[0].get("keywords", {}).get("$draft"):
        fail("jmap_update_failed")
    state = reply.get("state")
    if not isinstance(state, str) or not state:
        fail("jmap_update_failed")
    result = argument(api(ctx, [["Email/set", {"accountId": ctx[3], "ifInState": state, "destroy": [draft]}, "0"]]),
                      "0", "Email/set")
    if draft not in (result.get("destroyed") or []):
        fail("jmap_update_failed")


def compose(ctx, p, roles, send):
    raw = text(p, "raw")
    if not raw or len(raw) > 24 * 1024 * 1024 or not re.fullmatch(r"[A-Za-z0-9_-]+={0,2}", raw):
        fail("jmap_invalid_message")
    try:
        data = base64.b64decode(raw.rstrip("=") + "=" * (-len(raw.rstrip("=")) % 4), altchars=b"-_", validate=True)
    except ValueError:
        fail("jmap_invalid_message")
    if (not data or len(data) > LIMIT or base64.urlsafe_b64encode(data).decode().rstrip("=") != raw.rstrip("=")):
        fail("jmap_invalid_message")
    ceiling = ctx[2].get("capabilities", {}).get(CORE, {}).get("maxSizeUpload", 0)
    if isinstance(ceiling, int) and ceiling > 0 and len(data) > ceiling:
        fail("jmap_request_too_large")
    if not roles["drafts"] or send and not roles["sent"]:
        fail("jmap_missing_mailbox")
    identity = ""
    if send:
        if not can_send(ctx[2], ctx[3]):
            fail("jmap_send_unavailable")
        msg = BytesParser(policy=policy.default).parsebytes(data, headersonly=True)
        froms = msg.get_all("From", [])
        if len(froms) > 1:
            fail("jmap_invalid_message")
        addresses = getaddresses([str(v) for v in froms])
        if len(addresses) > 1 or addresses and not addresses[0][1]:
            fail("jmap_invalid_message")
        chosen = addresses[0][1].lower() if addresses else ""
        rows = identities(ctx)
        match = next((r for r in rows if r["email"].lower() == chosen), None) if chosen else (next((r for r in rows if r["isDefault"]), None) or (rows[0] if rows else None))
        if not match:
            fail("jmap_sender_unavailable")
        identity = match["id"]
    endpoint = fill(ctx[2].get("uploadUrl", ""), accountId=ctx[3])
    if url(endpoint) not in origin_set(ctx[2], ctx[0]):
        fail("jmap_destination_refused")
    uploaded = document("upload", endpoint, ctx[1], data)
    blob = uploaded.get("blobId")
    if not clean(blob) or not blob:
        fail("jmap_upload_failed")
    imported = argument(api(ctx, [["Email/import", {"accountId": ctx[3], "emails": {"draft": {
        "blobId": blob, "mailboxIds": {roles["drafts"]: True}, "keywords": {"$draft": True, "$seen": True}}}}, "0"]]),
                        "0", "Email/import")
    new_id = imported.get("created", {}).get("draft", {}).get("id")
    if not clean(new_id) or not new_id:
        fail("jmap_import_failed")
    old = text(p, "draftId", "")
    if not send:
        warning = ""
        if old and old != new_id:
            try:
                destroy_draft(ctx, old, roles)
            except Failure:
                warning = "The draft was saved, but its previous copy could not be removed"
        return {"saved": True, "draftId": new_id, "warning": warning}
    update = {"mailboxIds/" + pointer(roles["sent"]): True, "mailboxIds/" + pointer(roles["drafts"]): None,
              "keywords/$draft": None}
    call = [["EmailSubmission/set", {"accountId": ctx[3], "create": {"send": {"emailId": new_id, "identityId": identity}},
             "onSuccessUpdateEmail": {"#send": update}}, "0"]]
    try:
        reply = api(ctx, call, True)
        submission = argument(reply, "0", "EmailSubmission/set")
    except Failure:
        fail("jmap_submission_unconfirmed")
    created, refused = submission.get("created"), submission.get("notCreated")
    if isinstance(refused, dict) and "send" in refused and not created:
        try:
            destroy_draft(ctx, new_id, roles)
        except Failure:
            pass
        fail("jmap_submission_failed")
    submission_id = created.get("send", {}).get("id") if isinstance(created, dict) and isinstance(created.get("send"), dict) else ""
    if (not isinstance(submission_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,255}", submission_id)
            or refused):
        fail("jmap_submission_unconfirmed")
    result = {}
    implicit = reply.get("0:implicit")
    if implicit:
        method, args = implicit
        if method == "error" or method == "Email/set" and args.get("notUpdated"):
            result["warning"] = "Sent, but the Sent folder update failed"
        elif method != "Email/set":
            fail("jmap_submission_unconfirmed")
    if old and old != new_id:
        try:
            destroy_draft(ctx, old, roles)
            result["draftRemoved"] = True
        except Failure:
            result["warning"] = "Sent, but the original draft could not be removed"
    return result


def download(ctx, blob):
    if not clean(blob) or not blob or len(blob) > 4096:
        fail()
    endpoint = fill(ctx[2].get("downloadUrl", ""), accountId=ctx[3], blobId=blob,
                    name="attachment", type="application/octet-stream")
    if url(endpoint) not in origin_set(ctx[2], ctx[0]):
        fail("jmap_destination_refused")
    reply = native_request("download", endpoint, ctx[1])
    if reply["status"] == 401:
        fail("jmap_unauthorized")
    if reply["status"] != 200:
        fail("jmap_network_failed")
    raw = reply["bytes"]
    return {"data": base64.urlsafe_b64encode(raw).decode().rstrip("="), "size": len(raw)}


def repair_parts(ctx, email, payload):
    values = email.get("bodyValues") or {}
    remaining = LIMIT
    count = 0
    def walk(node, part, depth=0):
        nonlocal remaining, count
        if depth > 12 or not isinstance(node, dict) or not isinstance(part, dict):
            return
        children = part.get("subParts") or []
        if children:
            for child, target in zip(children, node.get("parts") or []):
                walk(target, child, depth + 1)
            return
        pid, blob = part.get("partId"), part.get("blobId")
        if (count >= 64 or not str(part.get("type", "")).lower().startswith("text/")
                or not pid or not (values.get(pid) or {}).get("isTruncated") or not blob):
            return
        count += 1
        try:
            result = download(ctx, blob)
            if result["size"] > remaining:
                return
            remaining -= result["size"]
            node["body"] = {"size": result["size"], "data": result["data"]}
            charset = hdr(part.get("charset")) or "utf-8"
            node["mimeType"] = str(part.get("type")) + "; charset=" + charset
        except Failure:
            pass
    walk(payload, email.get("bodyStructure"))


def read_message(ctx, p, roles, blocks):
    id_ = text(p, "id")
    if not id_:
        fail()
    full = p.get("full") is not False
    rows = get_emails(ctx, [id_], full)
    if not rows:
        fail("jmap_message_not_found")
    item = message(rows[0], roles, full)
    if id_ in blocks:
        item["thread"] = blocks[id_]
    if full:
        repair_parts(ctx, rows[0], item["payload"])
    return item


def messages(ctx, p, roles, blocks):
    wanted = ids(p)
    by_id = {e.get("id"): e for e in get_emails(ctx, wanted)}
    result = []
    for id_ in wanted:
        if id_ not in by_id:
            continue
        item = message(by_id[id_], roles)
        if p.get("withBlocks") is not False and id_ in blocks:
            item["thread"] = blocks[id_]
        result.append(item)
    return result


def state_directory():
    base = os.environ.get("BLOODMAIL_DIR", "")
    if not base or not os.path.isabs(base) or base == "/":
        fail("jmap_network_failed")
    directory = Path(base) / "jmap-rpc-state"
    try:
        directory.mkdir(mode=0o700, exist_ok=True)
        st = directory.lstat()
        import stat
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            fail("jmap_network_failed")
    except OSError:
        fail("jmap_network_failed")
    return directory


def state_path(id_):
    root = os.environ.get("BLOODMAIL_JMAP_URL", "")
    key = hashlib.sha256((id_ + "\0" + root).encode()).hexdigest()
    return state_directory() / (key + ".json")


def read_state(path):
    import stat
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            st = os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077 or st.st_size > 8 * 1024 * 1024:
                fail("jmap_network_failed")
            data = json.loads(f.read(8 * 1024 * 1024 + 1))
            if not isinstance(data, dict):
                fail("jmap_network_failed")
            return data
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        fail("jmap_network_failed")


def save_state(path, known, blocks):
    import tempfile
    if len(blocks) > 4096 or len(json.dumps(blocks)) > 4 * 1024 * 1024:
        blocks.clear()
    raw = json.dumps({"known": known, "blocks": blocks}, separators=(",", ":")).encode()
    if len(raw) > 8 * 1024 * 1024:
        fail("jmap_network_failed")
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            name = f.name
            f.write(raw)
        try:
            os.replace(name, path)
        finally:
            if os.path.exists(name):
                os.unlink(name)
    except OSError:
        fail("jmap_network_failed")


def scoped_lock(path):
    import fcntl
    import stat
    try:
        fd = os.open(str(path) + ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            os.close(fd)
            fail("jmap_network_failed")
        fcntl.flock(fd, fcntl.LOCK_EX)
        return fd
    except OSError:
        fail("jmap_network_failed")


def dispatch(method, account_id, p):
    if not isinstance(p, dict):
        fail()
    if method == "jmap.verify":
        return verify(p)
    if method == "jmap.actionPlan":
        if set(p) != {"accountId", "operation", "ids"}:
            fail()
        ctx, _, roles = snapshot()
        return {"data": {"targetIds": action_plan(ctx, roles, p)}}
    if method == "jmap.cancel":
        return {"cancelled": True}
    if method in ("jmap.stream.poll", "jmap.stream.close"):
        import jmap_rpc_stream
        return jmap_rpc_stream.control(method, text(p, "streamId"))
    if method == "jmap.request":
        return raw_request(p)
    if method == "jmap.stream.open":
        cred = credential(p.get("credential"))
        if p.get("verb") != "stream":
            fail()
        authorize(p, cred)
        import jmap_rpc_stream
        return jmap_rpc_stream.open_stream(text(p, "streamId"), text(p, "url"), cred)
    if method == "jmap.invalidate":
        path = state_path(account_id)
        lock = scoped_lock(path)
        try:
            path.unlink(missing_ok=True)
        finally:
            os.close(lock)
        return {"data": {}, "state": None}
    path = state_path(account_id)
    lock = scoped_lock(path)
    try:
        held = read_state(path)
        ctx, boxes, roles = snapshot()
        known, blocks = held.get("known", {}), held.get("blocks", {})
        if not isinstance(known, dict) or not isinstance(blocks, dict):
            fail("jmap_network_failed")
        ctx[4].update(known)
        if method == "jmap.profile":
            result = {"email": account_id.split(":", 1)[-1], "messagesTotal": 0, "threadsTotal": 0, "historyId": ""}
        elif method == "jmap.session":
            result = {}
        elif method == "jmap.list":
            result = list_page(ctx, p, roles)
            reps = get_emails(ctx, result["ids"])
            viewed = filter_query(text(p, "query", ""), roles).get("inMailbox", "")
            blocks.update(thread_blocks(ctx, reps, roles, viewed))
        elif method == "jmap.messages":
            result = messages(ctx, p, roles, blocks)
        elif method == "jmap.read":
            result = read_message(ctx, p, roles, blocks)
        elif method == "jmap.attachment":
            result = download(ctx, text(p, "attachmentId"))
        elif method == "jmap.labels":
            result = labels(boxes, roles)
        elif method == "jmap.labelCounts":
            id_ = text(p, "id")
            rows = argument(api(ctx, [["Mailbox/get", {"accountId": ctx[3], "ids": [id_], "properties": BOX_PROPERTIES}, "0"]]),
                            "0", "Mailbox/get").get("list", [])
            result = counts(rows[0] if rows else {"id": id_})
        elif method == "jmap.watch":
            import jmap_rpc_stream
            endpoint = ctx[2].get("eventSourceUrl", "")
            if not endpoint:
                fail("jmap_events_unavailable")
            endpoint = fill(endpoint, types="Email,Mailbox", closeafter="no", ping="30")
            if url(endpoint) not in origin_set(ctx[2], ctx[0]):
                fail("jmap_destination_refused")
            save_state(path, ctx[4], blocks)
            result = jmap_rpc_stream.open_stream(text(p, "streamId"), endpoint, ctx[1], ctx[3], str(path))
        elif method == "jmap.actionApply":
            if set(p) != {"accountId", "operation", "ids"}:
                fail()
            result = action_apply(ctx, roles, p)
            blocks.clear()
        elif method in ("jmap.modify", "jmap.batchModify", "jmap.trash", "jmap.untrash"):
            result = modify(ctx, p, roles, method)
            blocks.clear()
        elif method == "jmap.sendAs":
            result = identities(ctx)
        elif method in ("jmap.send", "jmap.saveDraft"):
            result = compose(ctx, p, roles, method == "jmap.send")
        else:
            fail("method_not_found")
        try:
            save_state(path, ctx[4], blocks)
        except Failure:
            if method not in ("jmap.send", "jmap.saveDraft", "jmap.modify", "jmap.batchModify", "jmap.trash", "jmap.untrash", "jmap.actionApply"):
                raise
        return {"data": result, "state": {"session": ctx[2], "mailboxes": boxes, "knownStates": ctx[4]}}
    finally:
        os.close(lock)


def main():
    global PUBLIC_ADDRESS
    method, account_id = sys.argv[1:3]
    PUBLIC_ADDRESS = account_id.partition(":")[2]
    raw = sys.stdin.buffer.read(33554433)
    if len(raw) > 33554432:
        fail("jmap_request_too_large")
    try:
        p = json.loads(raw)
    except ValueError:
        fail()
    return dispatch(method, account_id, p)


if __name__ == "__main__":
    try:
        result = {"ok": True, "result": main()}
    except Failure as e:
        result = {"ok": False, "error": str(e)}
    except Exception:
        result = {"ok": False, "error": "jmap_invalid_response"}
    sys.stdout.write(json.dumps(result, separators=(",", ":"), ensure_ascii=True))
