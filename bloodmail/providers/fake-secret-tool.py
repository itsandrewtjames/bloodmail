#!/usr/bin/python3
import os
import pathlib
import sys

root = pathlib.Path(__file__).resolve().parent
store = root / ("outlook-keyring-token" if "outlook-account" in sys.argv else "keyring-token")
action = sys.argv[1]
if any(key.startswith("BLOODMAIL_") for key in os.environ):
    sys.exit(9)
if action == "store":
    store.write_text(sys.stdin.read())
elif action == "lookup" and store.exists():
    print(store.read_text())
elif action == "clear" and store.exists():
    store.unlink()
else:
    sys.exit(1)
