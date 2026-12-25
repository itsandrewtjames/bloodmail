#!/usr/bin/env python3
"""Private synthetic keyring for tests."""
import json
import os
from pathlib import Path
import sys

file = Path(os.environ["CALDAV_KEYRING"])
data = json.loads(file.read_text()) if file.exists() else {}
action, key = sys.argv[1], sys.argv[-1]
if action == "lookup":
    if key not in data:
        sys.exit(1)
    print(data[key])
elif action == "store":
    data[key] = sys.stdin.read()
    file.write_text(json.dumps(data))
elif action == "clear":
    if os.environ.get("CALDAV_FAIL_CLEAR"):
        sys.exit(1)
    if key not in data:
        sys.exit(1)
    del data[key]
    file.write_text(json.dumps(data))
else:
    sys.exit(2)
