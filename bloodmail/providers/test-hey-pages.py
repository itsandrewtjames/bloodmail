#!/usr/bin/env python3
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent
FAKE = r'''#!/usr/bin/python3
import json
import sys
from pathlib import Path
root = Path(__file__).resolve().parent
args = sys.argv[1:]
with (root / "calls").open("a") as out:
    out.write(json.dumps(args) + "\n")
if args == ["accounts", "list", "--json"]:
    data = [{"id":"all","email":""}, {"id":1, "email":"other@example.org" if (root / "other").exists() else "owner@example.org"}]
elif args[0] == "search":
    assert args[1:3] == ["invoice 雪", "--json"]
    page = int(args[4]) if len(args) > 3 and args[3] == "--page" else 1
    ids = {1:[(12,34),(13,35),(14,36)],2:[(15,37)],3:[]}
    if (root / "repeat").exists() and page == 2:
        page = 1
    if (root / "changed").exists() and page == 1:
        ids[1].reverse()
    data = [{"id":i,"topic_id":topic,"subject":"Invoice " + str(i),"messages":[
        {"creator":{"name":"Ada","email_address":"ada@example.org"},"created_at":"2026-01-01"}]}
        for i,topic in ids[page]]
elif args[0] == "threads":
    data = [{"body":"Body " + args[1]}]
else:
    sys.exit(2)
print(json.dumps({"ok":True,"data":data}))
'''


class HeyPageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        fake = self.root / "hey"
        fake.write_text(FAKE)
        fake.chmod(0o755)
        self.env = {"PATH": str(self.root) + ":/usr/bin:/bin", "HOME": str(self.root),
                    "XDG_CONFIG_HOME": str(self.root), "XDG_DATA_HOME": str(self.root)}

    def calls(self):
        path = self.root / "calls"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def page(self, **changes):
        req = {"query":"invoice 雪", "pageToken":"", "pageSize":2}
        req.update(changes)
        return subprocess.run([str(ROOT / "bloodmail-provider"), "hey", "search-page"],
                              input=json.dumps(req), text=True, capture_output=True, env=self.env, timeout=30)

    def success(self, **changes):
        result = self.page(**changes)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_official_pages_hydrate_only_visible_threads(self):
        first = self.success()
        self.assertEqual([m["id"] for m in first["messages"]], ["12:34", "13:35"])
        self.assertEqual([c for c in self.calls() if c[0] == "threads"],
                         [["threads","34","--json"], ["threads","35","--json"]])
        second = self.success(pageToken=first["nextPageToken"])
        self.assertEqual([m["id"] for m in second["messages"]], ["14:36"])
        third = self.success(pageToken=second["nextPageToken"])
        self.assertEqual([m["id"] for m in third["messages"]], ["15:37"])
        last = self.success(pageToken=third["nextPageToken"])
        self.assertEqual(last["messages"], [])
        self.assertEqual(last["nextPageToken"], "")
        self.assertEqual(last["estimate"], 4)
        self.assertIn(["search","invoice 雪","--json","--page","2"], self.calls())
        self.assertIn(["search","invoice 雪","--json","--page","3"], self.calls())

    def test_cursor_rejects_other_query_size_and_account(self):
        token = self.success()["nextPageToken"]
        for changed in ({"query":"other","pageToken":token}, {"pageSize":3,"pageToken":token},
                        {"pageToken":"bad token"}):
            self.assertNotEqual(self.page(**changed).returncode, 0)
        (self.root / "other").touch()
        self.assertNotEqual(self.page(pageToken=token).returncode, 0)

    def test_changed_or_repeated_server_pages_fail_without_rehydration(self):
        first = self.success()
        (self.root / "changed").touch()
        self.assertNotEqual(self.page(pageToken=first["nextPageToken"]).returncode, 0)
        (self.root / "changed").unlink()
        second = self.success(pageToken=first["nextPageToken"])
        (self.root / "repeat").touch()
        self.assertNotEqual(self.page(pageToken=second["nextPageToken"]).returncode, 0)

    def test_flag_and_bound_profile_mismatch_are_refused(self):
        self.assertNotEqual(self.page(query="--help").returncode, 0)
        self.assertFalse(any(c[0] == "search" for c in self.calls()))
        self.env["BLOODMAIL_HEY_ACCOUNT"] = "other@example.org"
        self.assertNotEqual(self.page().returncode, 0)
        self.assertFalse(any(c[0] == "search" for c in self.calls()))


if __name__ == "__main__":
    unittest.main()
