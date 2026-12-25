"""Private IMAP RPC adapter. Credentials stay in stdin and child environments."""
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import fcntl
import datetime
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import secrets
import stat
import subprocess
import sys
import time

LIMIT = 32 * 1024 * 1024
ROOT = Path(os.environ.get("BLOODMAIL_ROOT", "/"))
PROFILE = ""
ENV = {}
METHOD = ""
ROLES = {"inbox": "INBOX", "sent": "SENT", "drafts": "DRAFT", "archive": "ARCHIVE",
         "trash": "TRASH", "junk": "SPAM"}


class Failure(Exception):
    pass


def fail(code="invalid_params"):
    raise Failure(code)


def clean(s, limit=4096):
    return isinstance(s, str) and len(s.encode()) <= limit and not any(ord(c) < 32 or ord(c) == 127 for c in s)


def number(s):
    return isinstance(s, int) and not isinstance(s, bool) and 0 < s <= 65535


def host(s):
    return isinstance(s, str) and 0 < len(s) <= 253 and re.fullmatch(r"[A-Za-z0-9.:-]+", s)


def b64(data):
    return base64.b64encode(data).decode()


def url64(data):
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def decode(s, url=False, limit=LIMIT):
    if not isinstance(s, str) or len(s) > limit * 4 // 3 + 8:
        fail()
    try:
        data = base64.b64decode(s + ("=" * (-len(s) % 4) if url else ""),
                                altchars=b"-_" if url else None, validate=True)
    except (ValueError, TypeError):
        fail("invalid_message_encoding")
    if len(data) > limit or (url and url64(data) != s):
        fail("invalid_params")
    return data


def configure(p):
    global ENV
    keep = ("PATH", "HOME", "LD_LIBRARY_PATH", "SSL_CERT_FILE", "SSL_CERT_DIR",
            "BLOODMAIL_ROOT", "BLOODMAIL_DIR", "XDG_DATA_HOME", "XDG_CACHE_HOME")
    ENV = {k: os.environ[k] for k in keep if k in os.environ}
    if PROFILE:
        return
    cfg, cred = p.get("settings"), p.get("credential")
    if not isinstance(cfg, dict) or not isinstance(cred, str) or not clean(cred, 8192):
        fail()
    user = cfg.get("username")
    if not clean(user, 1024) or not user:
        fail()
    if p.get("oauth") is True:
        secret = cred
        ENV["BLOODMAIL_MAIL_AUTH"] = "xoauth2"
    else:
        if not cred.startswith(user + ":"):
            fail()
        secret = cred[len(user) + 1:]
    if not secret:
        fail()
    for kind, prefix, default in (("imap", "IMAP", 993), ("smtp", "SMTP", 587)):
        h, port = cfg.get(kind + "Host"), cfg.get(kind + "Port", default)
        if h is None:
            continue
        if not host(h) or not number(port):
            fail()
        ENV.update({f"BLOODMAIL_{prefix}_HOST": h, f"BLOODMAIL_{prefix}_PORT": str(port),
                    f"BLOODMAIL_{prefix}_USER": user, f"BLOODMAIL_{prefix}_PASSWORD": secret})
    ENV["BLOODMAIL_SMTP_FROM"] = user


def native(op, payload=None, provider=False):
    if PROFILE and PROFILE.startswith("outlook"):
        args = [str(ROOT / "run-linux"), PROFILE, op]
    elif PROFILE:
        args = [str(ROOT / "account-helper"), "run", PROFILE, str(ROOT / "imap/bloodmail-imap"), op]
    else:
        args = [str(ROOT / "imap/bloodmail-imap"), op]
    data = json.dumps(payload, separators=(",", ":")).encode() if payload is not None else b""
    writable = op == "rpc-wire" and payload and (payload.get("flags") or any(
        c.upper().startswith(("UID STORE ", "UID COPY ", "UID MOVE ", "UID EXPUNGE ", "CREATE ", "RENAME ", "DELETE "))
        for c in payload.get("commands", [])))
    unknown = "imap_append_unconfirmed" if payload and payload.get("flags") else "imap_mutation_unconfirmed"
    try:
        result = subprocess.run(args, input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                env=ENV, timeout=160, check=False)
    except subprocess.TimeoutExpired:
        if writable:
            fail(unknown)
        fail("smtp_delivery_unknown" if op == "rpc-smtp" else "imap_unavailable")
    except OSError:
        fail("smtp_connection_failed" if op == "rpc-smtp" else "imap_unavailable")
    if len(result.stdout) > 48 * 1024 * 1024:
        if writable:
            fail(unknown)
        fail("message_too_large")
    try:
        obj = json.loads(result.stdout)
    except (ValueError, UnicodeError):
        if writable:
            fail(unknown)
        fail("smtp_delivery_unknown" if op == "rpc-smtp" else "imap_unavailable")
    if not isinstance(obj, dict):
        if writable:
            fail(unknown)
        fail("imap_invalid_response")
    if "error" in obj:
        fail(obj["error"])
    if result.returncode:
        if writable:
            fail(unknown)
        fail("smtp_delivery_unknown" if op == "rpc-smtp" else "imap_unavailable")
    return obj


def wire(folder="", validity=0, commands=(), writable=False, body=b"", flags=""):
    p = {"folder": folder, "validity": validity, "writable": writable, "commands": list(commands),
         "body": b64(body) if body else "", "flags": flags}
    result = native("rpc-wire", p)
    return decode(result.get("data", "")), result.get("validity", 0), result.get("completion", "")


def quote(s):
    if not clean(s) or not s:
        fail()
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def identity(s):
    if not clean(s):
        fail()
    match = re.fullmatch(r"([0-9]+)(?:\.([0-9]+))?:(.+)", s)
    if not match:
        fail()
    a, b, folder = match.groups()
    if b is None and 0 < int(a) <= 0xffffffff:
        fail("imap_message_expired")
    if not b or not 0 < int(a) <= 0xffffffff or not 0 < int(b) <= 0xffffffff:
        fail()
    return folder, int(a), int(b)


def folders():
    data = native("mailboxes").get("mailboxes")
    if not isinstance(data, list) or len(data) > 10000:
        fail("imap_invalid_response")
    return data


def resolve(name, boxes):
    if not clean(name):
        fail()
    if name.upper() == "INBOX":
        return "INBOX"
    role = {"\\Sent": "sent", "\\Drafts": "drafts", "\\Trash": "trash", "\\Junk": "junk",
            "\\Archive": "archive", "\\All": "all"}.get(name)
    matches = [b["id"] for b in boxes if (b.get("role") == role if role else b.get("id") == name)]
    if len(matches) != 1:
        fail("imap_command_failed")
    return matches[0]


def quote_folder_name(s):
    if not clean(s) or not s.strip():
        fail()
    result, pending = [], []
    def flush():
        if pending:
            encoded = base64.b64encode("".join(pending).encode("utf-16be")).decode().rstrip("=").replace("/", ",")
            result.append("&" + encoded + "-")
            pending.clear()
    for c in s:
        if ord(c) < 128:
            flush()
            result.append("&-" if c == "&" else c)
        else:
            pending.append(c)
    flush()
    return quote("".join(result))


def fetch_records(raw):
    # Skip literal contents by their announced byte length before looking for
    # another response. Message bodies may contain arbitrary protocol text.
    records, pos = [], 0
    start = re.compile(rb"(?im)^\* [0-9]+ FETCH \(")
    while match := start.search(raw, pos):
        line_end = raw.find(b"\r\n", match.end())
        if line_end < 0:
            fail("imap_invalid_response")
        header = raw[match.start():line_end]
        literal = re.search(rb"\{([0-9]+)\+?\}$", header)
        body = None
        if literal:
            n = int(literal.group(1))
            end = line_end + 2 + n
            if n > LIMIT or end > len(raw):
                fail("imap_invalid_response")
            body = raw[line_end + 2:end]
            suffix = raw.find(b"\r\n", end)
            if suffix < 0:
                fail("imap_invalid_response")
            meta = header + raw[end:suffix]
            pos = suffix + 2
        else:
            meta = header
            pos = line_end + 2
        uid = re.search(rb"(?i)(?:^|[ (])UID ([0-9]+)(?:[ )]|$)", meta)
        if not uid or not 0 < int(uid.group(1)) <= 0xffffffff:
            continue
        flags = re.search(rb"(?i)FLAGS \(([^)]*)\)", meta)
        date = re.search(rb'(?i)INTERNALDATE "([^"]+)"', meta)
        size = re.search(rb"(?i)RFC822.SIZE ([0-9]+)", meta)
        ms = 0
        if date:
            try:
                ms = int(datetime.datetime.strptime(date.group(1).decode().strip(), "%d-%b-%Y %H:%M:%S %z").timestamp() * 1000)
            except (ValueError, OverflowError):
                pass
        records.append((int(uid.group(1)), flags.group(1).lower().split() if flags else [],
                        ms, int(size.group(1)) if size else 0, body))
    return records


def mailbox_query(query):
    if not clean(query, 32768):
        fail()
    if query.startswith("folder:"):
        tail = query[7:]
        if tail.startswith('"'):
            # shlex retains IMAP quoted-pair semantics for the folder.
            match = re.match(r'"(?:\\.|[^"\\])*"', tail)
            if not match:
                fail()
            folder = shlex.split(match.group(0))[0]
            criteria = tail[match.end():].strip()
        else:
            parts = tail.split(None, 1)
            folder, criteria = (parts + ["", ""])[:2]
        return folder or "INBOX", criteria or "ALL"
    return "INBOX", query.strip() or "ALL"


def search_uids(raw, limit=250000):
    out = set()
    for line in raw.splitlines():
        if re.match(rb"(?i)^\* SEARCH(?: |$)", line):
            for n in line.split()[2:]:
                if not n.isdigit() or not 0 < int(n) <= 0xffffffff:
                    fail("imap_invalid_response")
                out.add(int(n))
    if len(out) > limit:
        fail("message_too_large")
    return out


def search_binding(p, criteria):
    cfg = p.get("settings") or {}
    if not isinstance(cfg, dict):
        fail()
    profile = ""
    if PROFILE:
        path = Path(os.environ.get("BLOODMAIL_DIR", "/")) / (PROFILE + ".profile")
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
            with os.fdopen(fd, "rb") as f:
                st = os.fstat(f.fileno())
                if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_nlink != 1 or st.st_mode & 0o077 or st.st_size > 16384:
                    fail("auth_account_missing")
                metadata = json.load(f)
            if not isinstance(metadata, dict):
                fail("auth_account_missing")
            profile = [PROFILE, *(metadata.get(k) for k in ("host", "port", "user", "identity", "url"))]
        except (OSError, ValueError, TypeError):
            fail("auth_account_missing")
    owner = [p.get("accountId"), profile, str(cfg.get("imapHost", "")).lower(),
             cfg.get("imapPort", 993), cfg.get("username"), p.get("oauth") is True]
    return hashlib.sha256(json.dumps(["imap-account-search-v1", owner, criteria],
                                    separators=(",", ":"), ensure_ascii=True).encode()).digest()


def token_valid(token):
    return isinstance(token, str) and re.fullmatch(r"[A-Za-z0-9_-]{32}", token) is not None


def search_lock_name(token):
    return ".lock-%02x" % hashlib.sha256(token.encode()).digest()[0]


@contextmanager
def search_cache(token, create=False):
    # All access is relative to a private directory descriptor. A per-token
    # lock serializes continuations, and no credential or message body is stored.
    base = os.environ.get("BLOODMAIL_DIR", "")
    if not os.path.isabs(base) or not token_valid(token):
        fail("imap_search_expired")
    base_fd = directory = lock = None
    try:
        os.makedirs(base, mode=0o700, exist_ok=True)
        base_fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        st = os.fstat(base_fd)
        if st.st_uid != os.getuid() or st.st_mode & 0o022:
            fail("imap_search_expired")
        try:
            os.mkdir("imap-search-v1", 0o700, dir_fd=base_fd)
        except FileExistsError:
            pass
        directory = os.open("imap-search-v1", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW |
                            os.O_CLOEXEC, dir_fd=base_fd)
        st = os.fstat(directory)
        if st.st_uid != os.getuid() or st.st_mode & 0o077:
            fail("imap_search_expired")
        lock = os.open(search_lock_name(token), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
                       0o600, dir_fd=directory)
        st = os.fstat(lock)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_nlink != 1 or st.st_mode & 0o077:
            fail("imap_search_expired")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            fail("imap_search_expired")
        yield directory
    except OSError:
        fail("imap_search_expired")
    finally:
        for fd in (lock, directory, base_fd):
            if fd is not None:
                os.close(fd)


def read_search_cache(directory, token):
    try:
        fd = os.open(token + ".json", os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_nlink != 1 or
                st.st_mode & 0o077 or st.st_size > 64 * 1024 * 1024 or time.time() - st.st_mtime > 300):
            return None
        try:
            return json.load(f)
        except (ValueError, UnicodeError):
            return None


def write_search_cache(directory, token, state):
    data = json.dumps(state, separators=(",", ":"), ensure_ascii=True).encode()
    if len(data) > 64 * 1024 * 1024:
        fail("message_too_large")
    temp = "." + secrets.token_hex(16)
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(temp, token + ".json", src_dir_fd=directory, dst_dir_fd=directory)
    finally:
        try:
            os.unlink(temp, dir_fd=directory)
        except FileNotFoundError:
            pass


def prune_search_cache(directory, keep):
    now = time.time()
    entries = []
    for name in os.listdir(directory):
        if not re.fullmatch(r"[A-Za-z0-9_-]{32}\.json", name):
            continue
        try:
            st = os.stat(name, dir_fd=directory, follow_symlinks=False)
            if stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid():
                entries.append((st.st_mtime, name))
        except FileNotFoundError:
            pass
    entries.sort()
    remaining = len(entries)
    for modified, name in entries:
        if name == keep + ".json" or (now - modified <= 300 and remaining <= 16):
            continue
        token = name[:-5]
        try:
            lock = os.open(search_lock_name(token), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=directory)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                os.unlink(name, dir_fd=directory)
            finally:
                os.close(lock)
        except (FileNotFoundError, BlockingIOError):
            continue
        remaining -= 1


def search_cursor(token, binding):
    try:
        cursor = json.loads(decode(token, url=True, limit=32768))
        if (not isinstance(cursor, dict) or set(cursor) != {"version", "binding", "after", "snapshot"} or
                cursor["version"] != 1 or not token_valid(cursor["snapshot"])):
            fail()
        after = cursor["after"]
        if (not isinstance(after, dict) or set(after) != {"date", "folder", "uid", "validity"} or
                type(after["date"]) is not int or not clean(after["folder"]) or not after["folder"] or
                type(after["uid"]) is not int or not 0 < after["uid"] <= 0xffffffff or
                type(after["validity"]) is not int or not 0 < after["validity"] <= 0xffffffff):
            fail()
        if cursor["binding"] != list(binding):
            fail("imap_search_expired")
        return cursor
    except (ValueError, TypeError, KeyError):
        fail()


def search_order(row):
    date, folder, uid, _validity, *_ = row
    return -date, folder, -uid


def search_command(criteria):
    criteria = criteria.replace(r"\n", " ").replace(r"\r", " ").replace(r"\t", " ")
    if not clean(criteria, 32768):
        fail()
    return "UID SEARCH " + ("CHARSET UTF-8 " if not criteria.isascii() else "") + criteria


def identity_fields(raw, kind):
    if not kind:
        return {}
    result = {}
    pattern = (rb"(?i)\bEMAILID \(([^ ()]+)\)" if kind == "EMAILID" else
               rb"(?i)\bX-GM-MSGID ([0-9]+)")
    for line in raw.splitlines():
        uid = re.search(rb"(?i)(?:^|[ (])UID ([0-9]+)(?:[ )]|$)", line)
        identity = re.search(pattern, line)
        if uid and identity:
            result[int(uid.group(1))] = identity.group(1).decode("ascii", "strict")
    return result


def search_step(task):
    folder, criteria, kind = task
    name = folder["name"]
    if "uids" not in folder:
        _, validity, _ = wire(name)
        raw, _, _ = wire(name, validity, ["UID SEARCH ALL"])
        inventory = sorted(search_uids(raw, 1_000_000))
        folder.update(validity=validity, uids=inventory, offset=0)
    offset, uids = folder["offset"], folder["uids"]
    window = uids[offset:offset + 4096]
    if window:
        first, last = window[0], window[-1]
        excluded = folder["excluded"]
        search = search_command(f"UID {first}:{last} " + ("" if excluded else "UNDELETED ") + criteria)
        field = (" RFC822.SIZE BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)]" if kind == "CANDIDATE"
                 else " " + kind if kind else "")
        raw, _, _ = wire(name, folder["validity"], [search])
        matches = search_uids(raw) & set(window)
        for batch in uid_batches(sorted(matches)):
            raw, _, _ = wire(name, folder["validity"], [f"UID FETCH {batch} (UID INTERNALDATE{field})"])
            identities = identity_fields(raw, kind) if kind != "CANDIDATE" else {}
            for uid, _, date, size, header in fetch_records(raw):
                if uid not in matches:
                    continue
                row = [date, name, uid, folder["validity"], identities.get(uid)]
                if kind == "CANDIDATE":
                    if header is None:
                        fail("imap_invalid_response")
                    candidate = hashlib.sha256(size.to_bytes(8, "big") + header).hexdigest()
                    row.extend((candidate, size))
                folder["rows"].append(row)
        folder["offset"] += len(window)
    if folder["offset"] == len(uids):
        del folder["uids"]
        folder["done"] = True
    return folder


def prepare_content(state):
    folders_ = state["folders"]
    excluded = {r[5] for f in folders_ if f["excluded"] for r in f["rows"]}
    candidates = {r[5] for f in folders_ if f["role"] == "all" for r in f["rows"]} & excluded
    for f in folders_:
        f["pending"] = [i for i, r in enumerate(f["rows"])
                        if (f["role"] == "all" or f["excluded"]) and r[5] in candidates and r[6] <= 8 * 1024 * 1024]
        f["offset"] = 0
        f["done"] = not f["pending"]
    state["content"] = True


def content_step(folder):
    pending, offset, rows = folder["pending"], folder["offset"], folder["rows"]
    batch, size = [], 0
    for i in pending[offset:offset + 64]:
        if batch and size + rows[i][6] > 8 * 1024 * 1024:
            break
        batch.append(i)
        size += rows[i][6]
    if batch:
        by_uid = {rows[i][2]: i for i in batch}
        uids = ",".join(map(str, by_uid))
        raw, _, _ = wire(folder["name"], folder["validity"], [f"UID FETCH {uids} (UID BODY.PEEK[])"])
        for uid, _, _, _, body in fetch_records(raw):
            if uid in by_uid and body is not None:
                rows[by_uid[uid]][4] = hashlib.sha256(body).hexdigest()
    folder["offset"] += len(batch)
    folder["done"] = folder["offset"] == len(pending)
    return folder


def finish_search(state):
    folders_ = state["folders"]
    excluded = {row[4] for f in folders_ if f["excluded"] for row in f["rows"] if row[4] is not None}
    # Choose the same representative regardless of LIST order. Without a
    # server-issued identity, distinct folder/UID pairs remain distinct.
    candidates = []
    for f in folders_:
        if f["excluded"]:
            continue
        rank = 0 if f["name"].upper() == "INBOX" else 3 if f["role"] == "all" else 1 if f["role"] else 2
        for row in f["rows"]:
            if f["role"] == "all" and row[4] is not None and row[4] in excluded:
                continue
            candidates.append((rank, f["name"], row[2], row))
    candidates.sort(key=lambda x: x[:3])
    seen, rows = {}, []
    for _, _, _, row in candidates:
        identity_ = row[4]
        if identity_ is not None and identity_ in seen and seen[identity_] != row[1]:
            continue
        if identity_ is not None:
            seen[identity_] = row[1]
        rows.append(row[:4])
    rows.sort(key=search_order)
    if len(rows) > 250000:
        fail("message_too_large")
    state["rows"] = rows
    del state["folders"]


def verify_search_rows(rows):
    groups = {}
    for date, folder, uid, validity in rows:
        groups.setdefault((folder, validity), []).append(uid)
    def verify(item):
        (folder, validity), uids = item
        try:
            raw, _, _ = wire(folder, validity, ["UID FETCH " + ",".join(map(str, uids)) + " (UID)"])
        except Failure as error:
            if str(error) == "imap_message_expired":
                fail("imap_search_expired")
            raise
        return folder, validity, {u for u, *_ in fetch_records(raw)}
    with ThreadPoolExecutor(max_workers=4) as pool:
        found = {(folder, validity): uids for folder, validity, uids in pool.map(verify, groups.items())}
    return [row for row in rows if row[2] in found[(row[1], row[3])]]


def search_page(state, cursor, limit):
    rows = state["rows"]
    if cursor:
        after = cursor["after"]
        boundary = search_order([after["date"], after["folder"], after["uid"], after["validity"]])
        available = [row for row in rows if search_order(row) > boundary]
    else:
        available = rows
    paging = state.setdefault("paging", {"offset": 0, "selected": [], "limit": limit})
    if paging["limit"] != limit:
        fail("imap_search_expired")
    offset, selected = paging["offset"], paging["selected"]
    batch, groups = [], set()
    for row in available[offset:offset + limit - len(selected)]:
        key = (row[1], row[3])
        if key not in groups and len(groups) == 4:
            break
        groups.add(key)
        batch.append(row)
    selected.extend(verify_search_rows(batch))
    paging["offset"] += len(batch)
    if len(selected) < limit and paging["offset"] < len(available):
        return None
    next_token = ""
    if paging["offset"] < len(available) and selected:
        date, folder, uid, validity = selected[-1]
        next_token = url64(json.dumps({"version": 1, "binding": state["binding_bytes"],
            "after": {"date": date, "folder": folder, "uid": uid, "validity": validity},
            "snapshot": state["snapshot"]}, separators=(",", ":")).encode())
    del state["paging"]
    return {"ids": [f"{v}.{u}:{f}" for _, f, u, v in selected], "threadIds": [],
            "estimate": len(rows), "nextPageToken": next_token}


def account_search(p, query, limit):
    criteria = query[7:].strip() or "ALL"
    binding = search_binding(p, criteria)
    page_token, continuation = p.get("pageToken") or "", p.get("continuation") or ""
    cursor = search_cursor(page_token, binding) if page_token else None
    if continuation and not token_valid(continuation):
        fail("imap_search_expired")
    token = continuation or (cursor["snapshot"] if cursor else secrets.token_urlsafe(24))
    with search_cache(token, create=not continuation) as directory:
        state = read_search_cache(directory, token)
        if state and (state.get("binding") != binding.hex() or
                      (continuation and (state.get("request") != p.get("requestToken") or
                                         state.get("page") != page_token or not state.get("active")))):
            fail("imap_search_expired")
        if continuation and not state:
            fail("imap_search_expired")
        # Reauthenticate on each request before using any cached metadata.
        boxes = folders()
        if not state:
            if continuation:
                fail("imap_search_expired")
            caps, _, _ = wire(commands=["CAPABILITY"])
            caps = set(caps.upper().split())
            aggregate = any(b.get("role") == "all" for b in boxes)
            kind = ("EMAILID" if b"OBJECTID" in caps else "X-GM-MSGID" if b"X-GM-EXT-1" in caps
                    else "CANDIDATE" if aggregate else "")
            plan = []
            for box in boxes:
                name, role = box["id"], box.get("role", "")
                excluded = role in ("trash", "junk") or name.lower() in (
                    "trash", "deleted items", "deleted messages", "junk", "junk email", "spam")
                if role == "flagged" or (excluded and not aggregate):
                    continue
                if aggregate and not kind and role != "all" and not excluded:
                    continue
                plan.append({"name": name, "role": role, "excluded": excluded, "rows": [], "done": False})
            if len(plan) > 2048 or sum(len(f["name"]) for f in plan) > 1048576:
                fail("message_too_large")
            state = {"binding": binding.hex(), "binding_bytes": list(binding), "snapshot": token,
                     "request": p.get("requestToken"), "page": page_token, "kind": kind,
                     "folders": plan, "active": True}
        elif not continuation:
            if "folders" in state or state.get("active"):
                fail("imap_search_expired")
            state["request"], state["page"] = p.get("requestToken"), page_token
            state["active"] = True
        if "folders" in state:
            pending = [i for i, f in enumerate(state["folders"]) if not f["done"]][:4]
            with ThreadPoolExecutor(max_workers=4) as pool:
                if state.get("content"):
                    results = list(pool.map(content_step, (state["folders"][i] for i in pending)))
                else:
                    results = list(pool.map(search_step, ((state["folders"][i], criteria, state["kind"]) for i in pending)))
            for i, result in zip(pending, results):
                state["folders"][i] = result
            if sum(len(f.get("uids", [])) + len(f["rows"]) for f in state["folders"]) > 1_250_000:
                fail("message_too_large")
            if all(f["done"] for f in state["folders"]) and state["kind"] == "CANDIDATE" and not state.get("content"):
                prepare_content(state)
            if not all(f["done"] for f in state["folders"]):
                write_search_cache(directory, token, state)
                prune_search_cache(directory, token)
                return {"page": {"ids": [], "threadIds": [], "estimate": 0, "nextPageToken": ""},
                        "continuation": token}
            finish_search(state)
        if cursor:
            after = cursor["after"]
            if not any(b["id"] == after["folder"] for b in boxes):
                fail("imap_search_expired")
            try:
                wire(after["folder"], after["validity"])
            except Failure as error:
                if str(error) == "imap_message_expired":
                    fail("imap_search_expired")
                raise
        page = search_page(state, cursor, limit)
        state["active"] = page is None
        write_search_cache(directory, token, state)
        prune_search_cache(directory, token)
        if page is None:
            return {"page": {"ids": [], "threadIds": [], "estimate": 0, "nextPageToken": ""},
                    "continuation": token}
        return {"page": page}


def uid_batches(uids):
    ranges, first, last, count = [], None, None, 0
    for uid in uids:
        if first is not None and uid == last + 1:
            last = uid
            continue
        if first is not None:
            part = str(first) if first == last else f"{first}:{last}"
            if ranges and count + len(part) + 1 > 3000:
                yield ",".join(ranges)
                ranges, count = [], 0
            ranges.append(part)
            count += len(part) + 1
        first = last = uid
    if first is not None:
        part = str(first) if first == last else f"{first}:{last}"
        if ranges and count + len(part) + 1 > 3000:
            yield ",".join(ranges)
            ranges = []
        ranges.append(part)
    if ranges:
        yield ",".join(ranges)


def list_page(p):
    query = p.get("query", "")
    if not isinstance(query, str) or not clean(query, 32768):
        fail()
    limit = p.get("limit", 25)
    if not isinstance(limit, int) or isinstance(limit, bool):
        fail()
    limit = min(100, max(1, limit))
    if query.startswith("search:"):
        return account_search(p, query, limit)
    folder, criteria = mailbox_query(query)
    names = [resolve(folder, folders())] if folder.upper() != "INBOX" else ["INBOX"]
    hits = []
    for folder in names:
        _, validity, _ = wire(folder)
        raw, _, _ = wire(folder, validity, [search_command(criteria)])
        ids = search_uids(raw)
        ordered = sorted(ids)
        for start in range(0, len(ordered), 4096):
            window = ordered[start:start + 4096]
            in_window = set(window)
            for batch in uid_batches(window):
                dates, _, _ = wire(folder, validity, [f"UID FETCH {batch} (UID INTERNALDATE)"])
                hits.extend((date, folder, uid, validity) for uid, _, date, _, _ in fetch_records(dates)
                            if uid in in_window)
    hits = sorted(set(hits), key=search_order)
    token = p.get("pageToken") or ""
    offset = 0
    if token:
        try:
            generation, offset = map(int, token.split("."))
        except ValueError:
            fail()
        if not hits or generation != hits[0][3]:
            fail("imap_search_expired")
        if not 0 <= offset <= 10_000_000:
            fail()
    page = hits[offset:offset + limit]
    next_token = f"{page[-1][3]}.{offset + len(page)}" if page and offset + len(page) < len(hits) else ""
    return {"page": {"ids": [f"{v}.{u}:{f}" for _, f, u, v in page], "threadIds": [],
                     "estimate": len(hits), "nextPageToken": next_token}}


def mime_payload(raw):
    if len(raw) > 16 * 1024 * 1024:
        fail("message_too_large")
    try:
        reply = subprocess.run([str(ROOT / "imap/bloodmail-imap"), "parse-message"], input=raw,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=ENV, timeout=30)
        result = json.loads(reply.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError, UnicodeError):
        fail("invalid_message")
    if reply.returncode or not isinstance(result, dict) or "mimeType" not in result:
        fail("invalid_message")
    return result


def snippet(payload):
    if payload.get("mimeType") == "text/plain" and payload.get("body", {}).get("data") is not None:
        try:
            text = decode(payload["body"]["data"], url=True).decode("utf-8", "replace")
            return " ".join(text.split())[:200]
        except Failure:
            return ""
    for part in payload.get("parts", []):
        text = snippet(part)
        if text:
            return text
    return ""


def labels(flags, folder, boxes):
    out = []
    if b"\\seen" not in flags:
        out.append("UNREAD")
    for flag, label in ((b"\\flagged", "STARRED"), (b"\\draft", "DRAFT"), (b"\\deleted", "TRASH")):
        if flag in flags:
            out.append(label)
    if folder.upper() == "INBOX":
        out.append("INBOX")
    for box in boxes:
        role = ROLES.get(box.get("role"))
        if box.get("id") == folder and role in ("SENT", "TRASH", "DRAFT", "SPAM") and role not in out:
            out.append(role)
    return out


def messages(p, ids=None, full=None):
    ids = p.get("ids") if ids is None else ids
    full = p.get("full") is True if full is None else full
    if not isinstance(ids, list) or len(ids) > 500:
        fail()
    offset = 0
    continuation = p.get("continuation")
    if continuation:
        try:
            state = json.loads(decode(continuation, url=True, limit=65536))
            if any(state.get(k) != p.get(k) for k in ("accountId", "requestToken", "ids")):
                fail()
            offset = state["offset"]
            if type(offset) is not int or not 0 <= offset <= len(ids):
                fail()
        except (ValueError, TypeError, KeyError):
            fail()
    end = min(offset + 10, len(ids)) if p.get("progressive") is True else len(ids)
    groups = {}
    for spelling in ids[offset:end]:
        folder, generation, uid = identity(spelling)
        groups.setdefault((folder, generation), []).append((uid, spelling))
    boxes = folders() if groups else []
    found = {}
    warning = None
    section = "" if full else "HEADER.FIELDS (FROM TO CC SUBJECT DATE MESSAGE-ID REPLY-TO LIST-UNSUBSCRIBE)"
    def fetch_group(item):
        (folder, generation), rows = item
        uid_set = ",".join(str(uid) for uid in sorted({uid for uid, _ in rows}))
        raw, _, _ = wire(folder, generation,
                         [f"UID FETCH {uid_set} (UID FLAGS INTERNALDATE RFC822.SIZE BODY.PEEK[{section}])"])
        return folder, generation, rows, raw
    def safe_fetch(item):
        try:
            return fetch_group(item), None
        except Failure as error:
            return None, str(error)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(safe_fetch, groups.items()))
    for result, error in results:
        if error:
            warning = warning or error
            continue
        folder, generation, rows, raw = result
        requested = {uid for uid, _ in rows}
        for uid, flags, date, size, body in fetch_records(raw):
            if uid in requested and body is not None:
                payload = mime_payload(body)
                found[(folder, generation, uid)] = {
                    "labelIds": labels(flags, folder, boxes), "internalDate": date,
                    "sizeEstimate": size, "snippet": snippet(payload) if full else "", "payload": payload}
    ordered = []
    for spelling in ids[offset:end]:
        folder, generation, uid = identity(spelling)
        if (folder, generation, uid) in found:
            item = found.pop((folder, generation, uid))
            ordered.append({**item, "id": spelling, "threadId": spelling})
    token = None
    if end < len(ids):
        state = {k: p.get(k) for k in ("accountId", "requestToken", "ids")}
        state["offset"] = end
        token = url64(json.dumps(state, separators=(",", ":")).encode())
    if warning and not ordered:
        fail(warning)
    if warning:
        token = None
    return {"messages": ordered, "warning": warning, "continuation": token}


def attachment(p):
    result = messages(p, [p["messageId"]], True)["messages"]
    if not result:
        fail("imap_message_missing")
    def find(part):
        body = part.get("body", {})
        if body.get("attachmentId") == p.get("attachmentId") and "data" in body:
            return body["data"]
        for child in part.get("parts", []):
            found = find(child)
            if found is not None:
                return found
        return None
    data = find(result[0]["payload"])
    if data is None:
        fail("imap_attachment_missing")
    return {"data": data}


def folder_result():
    boxes = folders()
    raw, _, _ = wire(commands=["CAPABILITY"])
    capabilities = []
    for line in raw.splitlines():
        if line.upper().startswith(b"* CAPABILITY "):
            capabilities.extend(word.decode("ascii", "strict") for word in line.split()[2:])
    special = {}
    labels_out, folders_out = [], []
    flags = {"sent": "\\sent", "drafts": "\\drafts", "archive": "\\archive",
             "trash": "\\trash", "junk": "\\junk", "all": "\\all", "flagged": "\\flagged"}
    for box in boxes:
        role = box.get("role", "")
        flag = flags.get(role)
        if flag:
            special[flag] = box["id"]
        folders_out.append({"name": box["id"], "delimiter": box.get("delimiter", ""),
                            "flags": [flag] if flag else [], "selectable": True})
        labels_out.append({"id": box["id"], "name": box.get("name", box["id"]), "rawName": box["id"],
                           "delimiter": box.get("delimiter", ""), "system": bool(flag) or role == "inbox",
                           "unread": 0, "total": 0, "threadsUnread": 0})
    return {"labels": labels_out, "folders": folders_out, "special": special, "capabilities": capabilities}


def check_inbox():
    raw, _, _ = wire(commands=["STATUS INBOX (UNSEEN MESSAGES UIDNEXT UIDVALIDITY)"])
    line = next((line for line in raw.splitlines() if line.upper().startswith(b"* STATUS ")), None)
    if line is None:
        fail("imap_invalid_response")
    unread = re.search(rb"(?i)\bUNSEEN ([0-9]+)", line)
    if not unread:
        fail("imap_invalid_response")
    return {"estimate": int(unread.group(1)), "messages": [], "fingerprint": b64(line)}


def raw_request(p):
    commands = p.get("commands")
    if not isinstance(commands, list) or len(commands) > 512 or any(not clean(c, 65536) for c in commands):
        fail()
    folder = p.get("folder", "")
    validity = p.get("uidValidity", 0)
    for cmd in commands:
        upper = cmd.upper()
        if upper.startswith("UID ") and (not folder or type(validity) is not int or not 0 < validity <= 0xffffffff):
            fail()
    if any(c.upper().startswith("UID ") for c in commands) and any(
            c.upper().startswith(("CREATE ", "RENAME ", "DELETE ")) for c in commands):
        fail()
    raw, _, _ = wire(folder, validity, commands, writable=True)
    return {"data": b64(raw)}


def append(p):
    body = decode(p.get("body", ""))
    if p.get("flags") not in ("seen", "draft") or not clean(p.get("folder")) or not p["folder"]:
        fail()
    raw, _, _ = wire(p["folder"], body=body, flags=p["flags"])
    return {"data": b64(raw)}


def capabilities():
    raw, _, _ = wire(commands=["CAPABILITY"])
    return set(raw.upper().split())


def change(p):
    ids = p.get("ids")
    if not isinstance(ids, list) or len(ids) > 500:
        fail()
    groups = {}
    for value in ids:
        folder, generation, uid = identity(value)
        groups.setdefault((folder, generation), []).append(uid)
    boxes = folders()
    method = METHOD
    caps = None
    if method == "imap.trash":
        dest, add, remove = resolve("\\Trash", boxes), [], []
    elif method == "imap.untrash":
        dest, add, remove = "INBOX", [], ["\\Deleted"]
    else:
        add, remove = p.get("addLabelIds"), p.get("removeLabelIds")
        if not isinstance(add, list) or not isinstance(remove, list) or any(not clean(v) for v in add + remove):
            fail()
        upper_add, upper_remove = [x.upper() for x in add], [x.upper() for x in remove]
        dest = None
        if "INBOX" in upper_remove:
            dest = add[0] if add else None
            if dest is None:
                try:
                    dest = resolve("\\Archive", boxes)
                except Failure:
                    # Gmail exposes All Mail instead of Archive. Moving from
                    # another label to All Mail would remove that label and
                    # leave Inbox unchanged, so only use it for Inbox batches.
                    caps = capabilities()
                    if b"X-GM-EXT-1" not in caps or any(f.upper() != "INBOX" for f, _ in groups):
                        raise
                    dest = resolve("\\All", boxes)
        if dest is None:
            for key, target in (("INBOX", "INBOX"), ("TRASH", "\\Trash"), ("SPAM", "\\Junk")):
                if key in upper_add:
                    dest = resolve(target, boxes)
        elif dest != "INBOX":
            dest = resolve(dest, boxes)
        add, remove = [], []
        if "UNREAD" in upper_remove:
            add.append("\\Seen")
        if "UNREAD" in upper_add and dest is None:
            remove.append("\\Seen")
        if "STARRED" in upper_remove:
            remove.append("\\Flagged")
        if "STARRED" in upper_add and dest is None:
            add.append("\\Flagged")
    caps = (capabilities() if caps is None else caps) if dest else set()
    can_move = bool(caps & {b"MOVE", b"IMAP4REV2"})
    can_expunge = bool(caps & {b"UIDPLUS", b"IMAP4REV2"})
    if dest and not can_move and not can_expunge and any(f != dest for f, _ in groups):
        fail("imap_command_failed")
    changed = False
    for (folder, generation), uids in groups.items():
        uid_set = ",".join(map(str, uids))
        commands = []
        for sign, flags in (("+", add), ("-", remove)):
            if flags:
                commands.append(f"UID STORE {uid_set} {sign}FLAGS.SILENT ({' '.join(flags)})")
        if dest and dest != folder:
            if can_move:
                commands.append(f"UID MOVE {uid_set} {quote(dest)}")
            else:
                commands.extend([f"UID COPY {uid_set} {quote(dest)}",
                                 f"UID STORE {uid_set} +FLAGS.SILENT (\\Deleted)", f"UID EXPUNGE {uid_set}"])
        if commands:
            try:
                wire(folder, generation, commands, writable=True)
            except Failure as error:
                if changed:
                    fail("imap_mutation_unconfirmed")
                raise
            changed = True
    return {}


def remove_draft(value, require_folder=None):
    folder, validity, uid = identity(value)
    if require_folder is not None and folder != require_folder:
        return False
    if not capabilities() & {b"UIDPLUS", b"IMAP4REV2"}:
        return False
    raw, _, _ = wire(folder, validity, [f"UID FETCH {uid} (UID FLAGS)"])
    records = fetch_records(raw)
    if not any(u == uid and b"\\draft" in flags for u, flags, _, _, _ in records):
        return False
    wire(folder, validity, [f"UID STORE {uid} +FLAGS.SILENT (\\Deleted)", f"UID EXPUNGE {uid}"], writable=True)
    return True


def save_draft(p):
    body = decode(p.get("raw", ""), url=True, limit=16 * 1024 * 1024)
    if not body:
        fail()
    boxes = folders()
    folder = resolve("\\Drafts", boxes)
    _, _, completion = wire(folder, body=body, flags="draft")
    warning = ""
    old = p.get("draftId")
    if old:
        match = re.search(r"(?i)\[APPENDUID ([0-9]+) ([0-9]+)\]", completion)
        try:
            old_folder, old_validity, old_uid = identity(old)
            safe = (match and int(match.group(1)) == old_validity and int(match.group(2)) > old_uid
                    and old_folder == folder and remove_draft(old, folder))
        except Failure:
            safe = False
        if not safe:
            warning = "The updated draft was saved, but the old copy could not be removed"
    return {"saved": True, "warning": warning}


def send(p):
    if METHOD == "outlook.graphSend":
        if not PROFILE.startswith("outlook:") and PROFILE != "outlook":
            fail("auth_account_missing")
        raw = p.get("raw")
        decode(raw, url=True, limit=12 * 1024 * 1024)
        try:
            return native("raw-send", {"accountId": p["accountId"], "raw": raw})
        except Failure:
            fail("smtp_delivery_unknown")
    if METHOD == "smtp.send":
        body = decode(p.get("body"), limit=LIMIT)
        sender, recipients = p.get("from"), p.get("recipients")
        if not clean(sender, 254) or not isinstance(recipients, list) or not 1 <= len(recipients) <= 1000:
            fail()
        if any(not clean(addr, 254) for addr in recipients):
            fail()
        return native("rpc-smtp", {"from": sender, "recipients": recipients, "body": b64(body)})
    raw = decode(p.get("raw"), url=True, limit=16 * 1024 * 1024)
    if not raw:
        fail()
    try:
        msg = BytesParser(policy=policy.default).parsebytes(raw, headersonly=True)
        senders = getaddresses(msg.get_all("From", []))
        recipients = [addr for _, addr in getaddresses(
            sum((msg.get_all(key, []) for key in ("To", "Cc", "Bcc")), []))]
    except (ValueError, TypeError):
        fail("invalid_message")
    if len(senders) != 1 or not senders[0][1] or not recipients:
        fail("invalid_message")
    if PROFILE.startswith("outlook") and outlook_graph_enabled():
        try:
            native("raw-send", {"accountId": p["accountId"], "raw": p["raw"]})
        except Failure:
            fail("smtp_delivery_unknown")
        return {"sent": True}
    # SMTP envelope contains Bcc recipients. Remove only Bcc header lines from
    # DATA while retaining the original MIME for the Sent copy.
    lines = raw.splitlines(keepends=True)
    data, header, omit = bytearray(), True, False
    for line in lines:
        if header:
            content = line.rstrip(b"\r\n")
            if not content:
                header, omit = False, False
            elif not line.startswith((b" ", b"\t")):
                omit = content.split(b":", 1)[0].strip().lower() == b"bcc"
        if not omit:
            data.extend(line)
    native("rpc-smtp", {"from": senders[0][1], "recipients": list(dict.fromkeys(recipients)), "body": b64(data)})
    # A successful SMTP reply is final. Filing failure never causes a resend.
    try:
        folder = resolve("\\Sent", folders())
        wire(folder, body=raw, flags="seen")
        warning = ""
    except Failure:
        warning = "Sent, but the copy for the Sent folder could not be saved"
    return {"sent": True, "warning": warning}


def outlook_graph_enabled():
    if not re.fullmatch(r"outlook(?::[a-f0-9]{16,32})?", PROFILE):
        return False
    directory = os.environ.get("BLOODMAIL_DIR")
    if not directory or not os.path.isabs(directory):
        return False
    path = Path(directory) / (PROFILE + ".profile")
    try:
        st = path.lstat()
        if not path.is_file() or path.is_symlink() or st.st_mode & 0o077 or st.st_size > 16384:
            return False
        profile = json.loads(path.read_bytes())
        return profile.get("work") is True and profile.get("graph") is True and profile.get("disabled") is not True
    except (OSError, ValueError):
        return False


def run(p):
    configure(p)
    if METHOD == "outlook.connectionCheck":
        return native("connection-probe")
    if METHOD == "imap.check":
        return check_inbox()
    if METHOD == "imap.folders":
        return folder_result()
    if METHOD in ("imap.list", "imap.listContinue"):
        return list_page(p)
    if METHOD == "imap.messages":
        return messages(p)
    if METHOD == "imap.attachment":
        return attachment(p)
    if METHOD == "imap.request":
        return raw_request(p)
    if METHOD == "imap.append":
        return append(p)
    if METHOD == "imap.count":
        label = p.get("labelId")
        if not clean(label):
            fail()
        folder = resolve(label, folders())
        raw, _, _ = wire(commands=[f"STATUS {quote(folder)} (MESSAGES UNSEEN)"])
        status = next((line for line in raw.splitlines() if line.upper().startswith(b"* STATUS ")), b"")
        total = re.search(rb"(?i)\bMESSAGES ([0-9]+)", status)
        unread = re.search(rb"(?i)\bUNSEEN ([0-9]+)", status)
        if not total or not unread:
            fail("imap_invalid_response")
        return {"id": label, "total": int(total.group(1)), "unread": int(unread.group(1)),
                "threadsUnread": int(unread.group(1))}
    if METHOD in ("imap.modify", "imap.trash", "imap.untrash"):
        return change(p)
    if METHOD == "imap.createFolder":
        wire(commands=["CREATE " + quote_folder_name(p.get("name"))], writable=True)
        return {}
    if METHOD == "imap.renameFolder":
        wire(commands=["RENAME " + quote(p.get("id")) + " " + quote_folder_name(p.get("name"))], writable=True)
        return {}
    if METHOD == "imap.deleteFolder":
        wire(commands=["DELETE " + quote(p.get("id"))], writable=True)
        return {}
    if METHOD == "imap.saveDraft":
        return save_draft(p)
    if METHOD == "imap.deleteDraft":
        if not remove_draft(p.get("id")):
            fail("imap_command_failed")
        return {}
    if METHOD in ("imap.send", "smtp.send", "outlook.graphSend"):
        return send(p)
    fail()


def main():
    global METHOD, PROFILE
    if len(sys.argv) != 3 or not ROOT.is_absolute() or ROOT == Path("/"):
        return 2
    METHOD, PROFILE = sys.argv[1:]
    if PROFILE and not re.fullmatch(r"(?:imap|outlook)(?::[a-f0-9]{16,32})?", PROFILE):
        return 2
    try:
        data = sys.stdin.buffer.read(45_000_001)
        if len(data) > 45_000_000:
            fail("message_too_large")
        p = json.loads(data)
        if not isinstance(p, dict):
            fail()
        result = {"ok": True, "result": run(p)}
    except Failure as error:
        result = {"ok": False, "error": str(error)}
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError):
        result = {"ok": False, "error": "invalid_params"}
    sys.stdout.write(json.dumps(result, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
