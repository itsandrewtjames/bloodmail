"""Read bounded label counts using the account's existing scoped transport."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
LIMIT = 24
ACCOUNT = re.compile(r"(?:imap|outlook|jmap)(?::[a-f0-9]{16,32})?\Z")
GMAIL = re.compile(r"gmail:[A-Za-z0-9._+%-]+@[A-Za-z0-9.-]+\Z")
TOKEN = re.compile(r"[0-9]{19}\Z")


def valid(account, label):
    if not isinstance(account, str) or not isinstance(label, str):
        return False
    if not label or len(label.encode()) > 4096 or any(ord(c) < 32 or ord(c) == 127 for c in label):
        return False
    if GMAIL.fullmatch(account):
        return len(account) <= 260 and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,255}", label) is not None
    if not ACCOUNT.fullmatch(account):
        return False
    return not account.startswith("jmap") or re.fullmatch(r"[A-Za-z0-9_-]{1,255}", label) is not None


def count(row):
    account, label = row["account"], row["id"]
    if not valid(account, label):
        return None
    if account.startswith("gmail:"):
        command = [str(ROOT / "run-linux"), "gmail", "--account", account[6:], "label-counts", label]
        payload = None
    else:
        is_jmap = account.startswith("jmap")
        program = "jmap_rpc_worker.py" if is_jmap else "imap_rpc_worker.py"
        method = "jmap.labelCounts" if is_jmap else "imap.count"
        if account.startswith("outlook"):
            # The RPC adapter routes Outlook through its Microsoft profile.
            command = ["/usr/bin/python3", "-I", str(ROOT / "cli" / program), method, account]
        else:
            command = [str(ROOT / "account-helper"), "run", account, "/usr/bin/python3",
                       str(ROOT / "cli" / program), method, account]
        payload = json.dumps({"accountId": account, "id" if is_jmap else "labelId": label})
    try:
        result = subprocess.run(command, input=payload, text=True, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=20, check=False)
        if result.returncode or len(result.stdout) > 65536:
            return None
        value = json.loads(result.stdout)
        if not isinstance(value, dict):
            return None
        if payload is not None:
            if value.get("ok") is not True:
                return None
            value = value["result"]
            if not isinstance(value, dict):
                return None
            if account.startswith("jmap"):
                value = value["data"]
        if not isinstance(value, dict) or value.get("id") != label:
            return None
        unread = value.get("unread")
        if type(unread) is not int or not 0 <= unread <= 2**53 - 1:
            return None
        return {"account": account, "id": label, "unread": unread}
    except (OSError, ValueError, TypeError, KeyError, subprocess.TimeoutExpired):
        return None


def collect(rows, active=None):
    if not isinstance(rows, list) or len(rows) > LIMIT:
        return []
    unique = set()
    safe = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        account, label = row.get("account"), row.get("id")
        if valid(account, label) and (account, label) not in unique:
            unique.add((account, label))
            safe.append({"account": account, "id": label})
    def read(row):
        if active is not None and (row["account"], row["id"]) not in active():
            return None
        return count(row)

    with ThreadPoolExecutor(max_workers=3) as pool:
        return [value for value in pool.map(read, safe) if value is not None]


def active_labels(directory):
    # Recheck each queued read so an unwatch stops work already waiting in the
    # pool. A request already on the wire is allowed to finish.
    try:
        fd = os.open(directory / "label-monitor-settings.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            st = os.fstat(stream.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077 or st.st_size > 1048576:
                return set()
            rows = json.load(stream).get("labels", [])
        if not isinstance(rows, list) or len(rows) > 128:
            return set()
        return {(row["account"], row["id"]) for row in rows
                if isinstance(row, dict) and valid(row.get("account"), row.get("id"))}
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return set()


def main():
    # The launcher detaches before this process starts. Close its pipes promptly.
    with open(os.devnull, "r+b", buffering=0) as null:
        for fd in (0, 1, 2):
            os.dup2(null.fileno(), fd)
    if len(sys.argv) != 2 or not TOKEN.fullmatch(sys.argv[1]):
        return 2
    directory = Path(os.environ.get("BLOODMAIL_DIR", "/"))
    try:
        info = directory.lstat()
        if not directory.is_absolute() or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            return 2
        base = directory / ("label-monitor-" + sys.argv[1])
        request = Path(str(base) + ".request")
        fd = os.open(request, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            st = os.fstat(stream.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077 or st.st_size > 1048576:
                return 2
            rows = json.load(stream)
        result = collect(rows, lambda: active_labels(directory))
        temp = Path(str(base) + ".tmp")
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump(result, stream, separators=(",", ":"))
        os.replace(temp, Path(str(base) + ".result"))
        request.unlink()
        return 0
    except (OSError, ValueError, TypeError):
        return 1


if __name__ == "__main__":
    sys.exit(main())
