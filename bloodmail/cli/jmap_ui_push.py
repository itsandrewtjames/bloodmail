"""Lease-bound JMAP event listener. Signals only, with no mail cache writes."""
import os
from pathlib import Path
import queue
import re
import stat
import sys
import threading
import time

from jmap_rpc_stream import receive_events
from jmap_rpc_worker import Failure, api, argument, clean, fail, fill, origin_set, session, url


def lease_path(raw):
    base = Path(os.environ.get("BLOODMAIL_DIR", ""))
    path = Path(raw)
    if not base.is_absolute() or path.parent != base or not re.fullmatch(r"job-[0-9]+\.idle", path.name):
        fail()
    return path


def active(path):
    try:
        st = path.lstat()
        return stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o022
    except OSError:
        return False


def signal(path):
    if not active(path):
        return
    try:
        fd = os.open(str(path) + ".signal", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(b"changed")
    except FileExistsError:
        pass


def listen(account_id, path):
    if not active(path):
        fail()
    root, cred, doc, account = session()
    endpoint = doc.get("eventSourceUrl")
    if not endpoint:
        print("unsupported", flush=True)
        return
    endpoint = fill(endpoint, types="Email,Mailbox", closeafter="no", ping="30")
    if url(endpoint) not in origin_set(doc, root):
        fail("jmap_destination_refused")
    ctx = (root, cred, doc, account, {})
    replies = api(ctx, [["Email/get", {"accountId": account, "ids": []}, "email"],
                        ["Mailbox/get", {"accountId": account, "ids": []}, "mailbox"]])
    for tag, method in (("email", "Email/get"), ("mailbox", "Mailbox/get")):
        state = argument(replies, tag, method).get("state")
        if not clean(state, 4096) or not state:
            fail("jmap_invalid_response")
    stop = threading.Event()
    events = queue.Queue(maxsize=8)
    config = {"url": endpoint, "credential": cred, "account": account, "known": ctx[4]}
    thread = threading.Thread(target=receive_events, args=(config, events, stop), daemon=True)
    thread.start()
    deadline = time.monotonic() + 3500
    last_connected = None
    try:
        while active(path) and time.monotonic() < deadline:
            try:
                event = events.get(timeout=.5)
            except queue.Empty:
                if not thread.is_alive():
                    fail("jmap_network_failed")
                continue
            kind = event.get("kind")
            if kind == "rejected":
                fail("jmap_unauthorized")
            if kind == "connected":
                now = time.monotonic()
                if last_connected is None or now - last_connected >= 60:
                    # Recheck after connecting to cover changes during connection setup.
                    signal(path)
                    last_connected = now
            elif kind == "change":
                signal(path)
    finally:
        stop.set()
    print("renew", flush=True)


if __name__ == "__main__":
    try:
        if len(sys.argv) != 3 or not re.fullmatch(r"jmap(?::[a-f0-9]{16,32})?", sys.argv[1]):
            fail()
        listen(sys.argv[1], lease_path(sys.argv[2]))
    except (Failure, OSError, ValueError, TypeError, KeyError):
        sys.exit(1)
