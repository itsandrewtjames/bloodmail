"""Convert a parked MIME message to HEY's structured send interface.

Only the provider can submit. Files are private copies of the queued bytes and
are kept alive until the provider exits. No caller-supplied paths are opened.
"""
import base64
from email import policy
from email.parser import BytesParser
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

MAX_RAW = 16 * 1024 * 1024
MAX_REQUEST = 24 * 1024 * 1024
MAX_FILES = 32
ROOT = Path(__file__).resolve().parents[1]
EMAIL = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\Z")
TOPIC = re.compile(r"(?:[0-9]{1,32}:)?([0-9]{1,32})\Z")


def clean(value, limit):
    return (isinstance(value, str) and len(value.encode()) <= limit
            and not any(ord(c) < 32 or ord(c) == 127 for c in value))


def addresses(mail, key):
    headers = mail.get_all(key, [])
    if len(headers) > 1:
        raise ValueError()
    if not headers:
        return []
    header = headers[0]
    if header.defects or not hasattr(header, "addresses"):
        raise ValueError()
    result = [item.addr_spec for item in header.addresses]
    if not result or any(not clean(a, 254) or not EMAIL.fullmatch(a) for a in result):
        raise ValueError()
    return result


def prepare(request, directory):
    if not isinstance(request, dict) or set(request) - {"account", "raw", "threadId"}:
        raise ValueError()
    account, raw, thread = (request.get(key, "") for key in ("account", "raw", "threadId"))
    if not clean(account, 254) or not EMAIL.fullmatch(account) or not isinstance(raw, str):
        raise ValueError()
    if not raw or len(raw) > (MAX_RAW * 4 // 3 + 4) or not re.fullmatch(r"[A-Za-z0-9_-]+", raw):
        raise ValueError()
    data = base64.b64decode(raw + "=" * (-len(raw) % 4), altchars=b"-_", validate=True)
    if len(data) > MAX_RAW or base64.urlsafe_b64encode(data).decode().rstrip("=") != raw:
        raise ValueError()
    if not isinstance(thread, str) or (thread and not TOPIC.fullmatch(thread)):
        raise ValueError()
    mail = BytesParser(policy=policy.default).parsebytes(data)
    if addresses(mail, "From") != [account] and [a.lower() for a in addresses(mail, "From")] != [account.lower()]:
        raise ValueError()
    if mail.get_all("Reply-To", []):
        raise ValueError()  # HEY cannot represent a custom Reply-To.
    subject = mail.get("Subject", "")
    if len(mail.get_all("Subject", [])) > 1 or not clean(str(subject), 8192):
        raise ValueError()
    recipients = {key.lower(): addresses(mail, key) for key in ("To", "Cc", "Bcc")}
    body = None
    files = []
    total = 0
    count = 0

    def visit(part, depth):
        nonlocal body, total, count
        count += 1
        if depth > 16 or count > 4096 or part.defects:
            raise ValueError()
        disposition = part.get_content_disposition()
        if len(part.get_all("Content-Disposition", [])) > 1 or len(part.get_all("Content-Type", [])) > 1:
            raise ValueError()
        if disposition == "attachment":
            if part.is_multipart() or len(files) >= MAX_FILES:
                raise ValueError()
            name = part.get_filename() or "attachment"
            if (not clean(name, 240) or name in (".", "..") or "/" in name or "\\" in name):
                raise ValueError()
            contents = part.get_payload(decode=True)
            if not isinstance(contents, bytes) or part.defects:
                raise ValueError()
            total += len(contents)
            if total > 20 * 1024 * 1024:
                raise ValueError()
            folder = Path(directory) / str(len(files))
            folder.mkdir(mode=0o700)
            path = folder / name
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(contents)
            files.append(str(path))
        elif part.is_multipart():
            if part.get_content_maintype() != "multipart":
                raise ValueError()
            for child in part.iter_parts():
                visit(child, depth + 1)
        elif disposition is None and part.get_content_type() == "text/plain" and body is None:
            body = part.get_content()
            if not isinstance(body, str) or "\0" in body or part.defects:
                raise ValueError()
        else:
            # HEY cannot preserve HTML, inline parts or additional body parts.
            raise ValueError()

    visit(mail, 0)
    if body is None or (not thread and not any(recipients.values())):
        raise ValueError()
    fields = {"body": body, "attachments": files}
    if thread:
        fields["threadId"] = TOPIC.fullmatch(thread).group(1)
    else:
        fields.update({key: ", ".join(value) for key, value in recipients.items()})
        fields["subject"] = str(subject)
    encoded = json.dumps(fields, ensure_ascii=False).encode()
    if len(encoded) > 4194304:  # Native HEY bridge input limit.
        raise ValueError()
    return encoded


def run():
    # All preflight errors happen before a submission can start.
    started = False
    confirmed = False
    try:
        raw = sys.stdin.buffer.read(MAX_REQUEST + 1)
        if len(raw) > MAX_REQUEST:
            raise ValueError()
        request = json.loads(raw)
        with tempfile.TemporaryDirectory(prefix="bloodmail-hey-", dir="/tmp") as directory:
            payload = prepare(request, directory)
            env = {key: os.environ[key] for key in (
                "PATH", "HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR",
                "DBUS_SESSION_BUS_ADDRESS", "LD_LIBRARY_PATH") if key in os.environ}
            env["BLOODMAIL_HEY_ACCOUNT"] = request["account"]
            try:
                started = True
                result = subprocess.run([str(ROOT / "providers/bloodmail-provider"), "hey", "send"],
                                        input=payload, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                        env=env, timeout=100, check=False)
                if result.returncode == 0 and len(result.stdout) <= 65536:
                    answer = json.loads(result.stdout)
                    if isinstance(answer, dict) and answer.get("accepted") is True:
                        confirmed = True
                        return "sent"
            except (OSError, ValueError, subprocess.TimeoutExpired):
                pass
            return "unknown"
    except (ValueError, TypeError, UnicodeError, OSError, RecursionError):
        return "sent" if confirmed else "unknown" if started else "refused"


if __name__ == "__main__":
    print(json.dumps({"status": run()}))
