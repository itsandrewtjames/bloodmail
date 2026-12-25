#!/usr/bin/env python3
"""Local test double for curl. Never opens a network connection."""
import html
import json
import os
from pathlib import Path
import sys

config, headers = {}, []
for line in sys.stdin.read().splitlines():
    if " = " not in line:
        continue
    key, raw = line.split(" = ", 1)
    if not raw.startswith('"'):
        continue
    val = json.loads(raw)
    if key == "header":
        headers.append(val)
    else:
        config[key] = val
file = Path(os.environ["CALDAV_FIXTURE"])
state = json.loads(file.read_text())
url, method = config["url"], config["request"]
with open(os.environ["CALDAV_LOG"], "a") as log:
    log.write(json.dumps({"url": url, "method": method, "headers": headers}) + "\n")
collection = next((u for u in state["sources"] if url.startswith(u)), None)
source = state["sources"].get(collection)
status, body, location = 404, "", ""
discovery = state.get("discovery", {}).get(url)
if discovery is not None and method == "PROPFIND":
    expected = state["discoveryCredential"]
    if config.get("user") == expected:
        status, body, location = discovery.get("status", 207), discovery.get("body", ""), discovery.get("location", "")
    else:
        status = 401
elif source is not None:
    if config.get("user") != source["user"] + ":" + source["password"]:
        status = 401
    elif method == "PROPFIND" and url == collection:
        privilege = "<d:write/>" if source["writable"] else "<d:read/>"
        body = ('<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
                '<d:response><d:href>' + html.escape(collection) + '</d:href><d:propstat><d:prop>'
                '<d:resourcetype><d:collection/><c:calendar/></d:resourcetype>'
                '<d:current-user-privilege-set><d:privilege>' + privilege +
                '</d:privilege></d:current-user-privilege-set>'
                '<c:supported-calendar-component-set><c:comp name="VEVENT"/>'
                '</c:supported-calendar-component-set></d:prop></d:propstat></d:response></d:multistatus>')
        status = 207
    elif method == "REPORT" and url == collection:
        blocks = []
        for href, event in source["events"].items():
            blocks.append('<d:response><d:href>' + html.escape(href) + '</d:href><d:propstat><d:prop>'
                          '<d:getetag>' + html.escape(event["etag"]) + '</d:getetag>'
                          '<c:calendar-data>' + html.escape(event["body"]) +
                          '</c:calendar-data></d:prop></d:propstat></d:response>')
        if os.environ.get("CALDAV_BAD_HREF"):
            blocks.append('<d:response><d:href>https://other.example.test/dav/stolen.ics</d:href></d:response>')
        body = ('<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
                + "".join(blocks) + '</d:multistatus>')
        status = 207
    elif method in ("GET", "PUT", "DELETE"):
        events = source["events"]
        event = events.get(url)
        match = next((h[len("If-Match: "):] for h in headers if h.startswith("If-Match: ")), None)
        if match is not None and (event is None or event["etag"] != match):
            status = 412
        elif method == "GET" and event:
            status, body = 200, event["body"]
        elif not source["writable"]:
            status = 403
        elif method == "PUT":
            if event and "If-None-Match: *" in headers:
                status = 412
            else:
                state["revision"] += 1
                events[url] = {"etag": '"r%d"' % state["revision"], "body": config["data-binary"]}
                status = 204 if event else 201
        elif method == "DELETE" and event:
            del events[url]
            status = 204
file.write_text(json.dumps(state))
sys.stdout.write(body + "\n%03d\n%s\n" % (status, location))
