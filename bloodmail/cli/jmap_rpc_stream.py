"""Private, account-scoped JMAP event streams with local Unix socket control."""
import base64
import hashlib
import http.client
import json
import os
import queue
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

from jmap_rpc_worker import Failure, clean, credential, fail, read_state, url


def name(stream_id, suffix=""):
    if not clean(stream_id, 256) or not stream_id:
        fail()
    base = os.environ.get("BLOODMAIL_DIR", "")
    if not base or not os.path.isabs(base):
        fail("jmap_network_failed")
    digest = hashlib.sha256((str(os.getuid()) + "\0" + base + "\0" + ("slot:" if suffix else "stream:") + stream_id + "\0" + suffix).encode()).hexdigest()
    return "\0bloodmail-jmap-" + digest


def peer(sock):
    _, uid, _ = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    return uid == os.getuid()


def read_line(sock, size=131072):
    data = bytearray()
    while len(data) < size:
        part = sock.recv(min(4096, size - len(data)))
        if not part:
            break
        data.extend(part)
        if b"\n" in part:
            break
    if not data.endswith(b"\n") or len(data) >= size:
        fail("jmap_network_failed")
    return json.loads(data)


def control(method, stream_id):
    address = name(stream_id)
    try:
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(23)
            sock.connect(address)
            if not peer(sock):
                fail("jmap_destination_refused")
            sock.sendall(json.dumps({"op": method}).encode() + b"\n")
            result = read_line(sock)
            if "error" in result:
                fail(result["error"])
            return result
    except (OSError, ValueError):
        if method == "jmap.stream.close":
            return {"closed": True}
        fail("jmap_stream_missing")


def open_stream(stream_id, endpoint, cred, account="", state_path=""):
    name(stream_id)
    url(endpoint)
    credential(cred)
    try:
        control("jmap.stream.close", stream_id)
    except Failure:
        pass
    for _ in range(50):
        try:
            with socket.socket(socket.AF_UNIX) as probe:
                probe.connect(name(stream_id))
        except OSError:
            break
        time.sleep(.02)
    config = {"id": stream_id, "url": endpoint, "credential": cred, "account": account, "state": state_path}
    env = {k: os.environ[k] for k in ("PATH", "HOME", "LD_LIBRARY_PATH", "SSL_CERT_FILE", "SSL_CERT_DIR", "BLOODMAIL_DIR")
           if k in os.environ}
    try:
        proc = subprocess.Popen([sys.executable, "-B", __file__, "serve"], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                env=env, start_new_session=True, close_fds=True)
        proc.stdin.write(json.dumps(config).encode())
        proc.stdin.close()
        ready = proc.stdout.readline(1024)
        proc.stdout.close()
        if ready == b"limit\n":
            proc.wait(timeout=2)
            fail("jmap_stream_limit")
        if ready != b"ready\n":
            proc.wait(timeout=2)
            fail("jmap_network_failed")
    except (OSError, subprocess.TimeoutExpired):
        fail("jmap_network_failed")
    return {"opened": True}


def change(block, account, state_path, known_states=None):
    if not account:
        return {"kind": "event", "block": block}
    event, data = "", []
    for line in block.splitlines():
        if line.startswith("event:"):
            event = line[6:].lstrip(" ")
        elif line.startswith("data:"):
            data.append(line[5:].lstrip(" "))
    if event != "state":
        return None
    try:
        changes = json.loads("\n".join(data)).get("changed", {}).get(account, {})
        known = read_state(state_path).get("known", {}) if state_path else (known_states or {})
        def changed(kind):
            value = changes.get(kind)
            return isinstance(value, str) and bool(value.strip()) and known.get(kind) != value.strip()
        mail, boxes = changed("Email"), changed("Mailbox")
        if known_states is not None:
            for kind in ("Email", "Mailbox"):
                value = changes.get(kind)
                if isinstance(value, str) and value.strip() and clean(value, 4096):
                    known_states[kind] = value.strip()
        if mail or boxes:
            return {"kind": "change", "plan": {"mail": mail, "mailboxes": boxes}}
    except (ValueError, AttributeError, TypeError, Failure):
        pass
    return None


def receive_events(config, events, stop):
    endpoint = config["url"]
    url(endpoint)
    cred = credential(config["credential"])
    if cred["scheme"] == "basic":
        auth = "Basic " + base64.b64encode((cred["username"] + ":" + cred["secret"]).encode()).decode()
    else:
        auth = "Bearer " + cred["secret"]
    u = urlsplit(endpoint)
    failures = 0
    def put(event):
        while not stop.is_set():
            try:
                events.put(event, timeout=.2)
                return
            except queue.Full:
                pass
    while not stop.is_set():
        conn = None
        try:
            conn = http.client.HTTPSConnection(u.hostname, u.port or 443, timeout=40, context=ssl.create_default_context())
            target = (u.path or "/") + ("?" + u.query if u.query else "")
            conn.request("GET", target, headers={"Authorization": auth, "Accept": "text/event-stream"})
            response = conn.getresponse()
            if response.status == 401:
                put({"kind": "rejected"})
                return
            if response.status != 200 or response.getheader("Content-Type", "").split(";")[0].strip().lower() != "text/event-stream":
                raise ValueError()
            put({"kind": "connected"})
            block = bytearray()
            while not stop.is_set():
                line = response.readline(65537)
                if not line or len(block) + len(line) > 65536:
                    break
                if line in (b"\n", b"\r\n"):
                    if block:
                        event = change(block.decode("utf-8"), config.get("account", ""), config.get("state", ""),
                                       config.get("known"))
                        if event:
                            put(event)
                        block.clear()
                else:
                    block.extend(line.replace(b"\r\n", b"\n"))
        except (OSError, ValueError, http.client.HTTPException, UnicodeError):
            pass
        finally:
            if conn:
                conn.close()
        if stop.wait(min(1 << min(failures, 8), 300)):
            break
        failures += 1


def serve():
    config = json.loads(sys.stdin.buffer.read(131073))
    address = name(config["id"])
    listener = socket.socket(socket.AF_UNIX)
    slot = None
    try:
        listener.bind(address)
        for index in range(16):
            candidate = socket.socket(socket.AF_UNIX)
            try:
                candidate.bind(name("slot", str(index)))
                slot = candidate
                break
            except OSError:
                candidate.close()
        if slot is None:
            print("limit", flush=True)
            return
        listener.listen(8)
    except OSError:
        print("limit", flush=True)
        return
    stop = threading.Event()
    events = queue.Queue(maxsize=8)
    polling = threading.Lock()
    threading.Thread(target=receive_events, args=(config, events, stop), daemon=True).start()
    print("ready", flush=True)
    listener.settimeout(.05)

    def handle(conn):
        with conn:
            try:
                conn.settimeout(23)
                if not peer(conn):
                    return
                req = read_line(conn)
                if req.get("op") == "jmap.stream.close":
                    answer = {"closed": True}
                    stop.set()
                elif req.get("op") == "jmap.stream.poll":
                    if not polling.acquire(blocking=False):
                        answer = {"error": "jmap_stream_poll_pending"}
                    else:
                        try:
                            try:
                                first = events.get(timeout=20)
                            except queue.Empty:
                                first = None
                            batch = [] if first is None else [first]
                            while len(batch) < 8:
                                try:
                                    batch.append(events.get_nowait())
                                except queue.Empty:
                                    break
                            answer = {"events": batch, "closed": False}
                        finally:
                            polling.release()
                else:
                    return
                conn.sendall(json.dumps(answer).encode() + b"\n")
            except (OSError, ValueError, Failure):
                pass

    while not stop.is_set():
        try:
            conn, _ = listener.accept()
            threading.Thread(target=handle, args=(conn,), daemon=True).start()
        except socket.timeout:
            pass
    time.sleep(.1)
    listener.close()
    if slot:
        slot.close()


if __name__ == "__main__" and sys.argv[1:] == ["serve"]:
    serve()
