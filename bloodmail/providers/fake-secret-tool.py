#!/usr/bin/python3
import os
import pathlib
import sys

root = pathlib.Path(__file__).resolve().parent
store = root / ("outlook-graph-keyring-token" if "outlook-graph-account" in sys.argv else
                "outlook-keyring-token" if "outlook-account" in sys.argv else "keyring-token")
for provider in ("graph", "outlook", "outlook-graph"):
    attribute = provider + "-profile"
    if attribute in sys.argv:
        for suffix in ("-client", "-account"):
            if provider + suffix in sys.argv or attribute + suffix not in sys.argv:
                sys.exit(8)
        profile = sys.argv[sys.argv.index(attribute) + 1]
        store = root / ("named-keyring-" + (provider + "-" if provider == "outlook-graph" else "") + profile.replace(":", "-"))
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
