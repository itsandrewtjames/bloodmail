#!/usr/bin/env python3
"""Synthetic mailbox keyring and account-helper boundary."""
import json
import os
from pathlib import Path
import sys

args = sys.argv[1:]
if len(args) < 4 or args[0] != "run":
    sys.exit(2)
accounts = json.loads(Path(os.environ["CALDAV_ACCOUNTS"]).read_text())
account = accounts.get(args[1])
if not account or account.get("disabled"):
    sys.exit(1)
env = dict(os.environ, BLOODMAIL_IMAP_HOST=account["host"], BLOODMAIL_IMAP_USER=account["user"],
           BLOODMAIL_IMAP_PASSWORD=account["password"], BLOODMAIL_IMAP_ADDRESS=account["address"])
os.execve(args[2], args[2:], env)
