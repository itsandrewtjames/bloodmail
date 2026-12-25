#!/usr/bin/env python3
"""Offline JMAP identity tests. Set BLOODMAIL_PROVIDER to a staged provider binary."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

PROVIDER = os.environ.get("BLOODMAIL_PROVIDER")

FAKE_CURL = r'''#!/usr/bin/python3
import json, os, pathlib, sys
root = pathlib.Path(__file__).parent
config = {}
for line in sys.stdin.read().splitlines():
    if " = " in line:
        key, value = line.split(" = ", 1)
        if value.startswith('"'):
            config[key] = json.loads(value)
url = config["url"]
if url == "https://jmap.invalid/session":
    capability = "urn:ietf:params:jmap:submission"
    response = {"username":"owner@example.org","apiUrl":"https://jmap.invalid/api",
        "capabilities":{capability:{}},
        "accounts":{"acct":{"isReadOnly":False,"accountCapabilities":{capability:{}}}},
        "primaryAccounts":{"urn:ietf:params:jmap:mail":"acct",capability:"acct"}}
    method, args = "session", {}
elif url == "https://jmap.invalid/api":
    method, args, tag = json.loads(config["data-binary"])["methodCalls"][0]
    if args.get("accountId") != "acct":
        sys.exit(1)
    if method == "Mailbox/get":
        response = {"list":[{"id":"dr","name":"Drafts","role":"drafts"},
                            {"id":"se","name":"Sent","role":"sent"}]}
    elif method == "Identity/get":
        rows = [{"id":"primary","email":"owner@example.org","name":"Owner"},
                {"id":"alias","email":"alias@example.org","name":"Alias",
                 "replyTo":[{"email":"reply@example.org"}]}]
        if (root / "duplicate").exists():
            rows.append({"id":"duplicate","email":"ALIAS@example.org"})
        if (root / "duplicate-id").exists():
            rows[1]["id"] = "primary"
        response = {"list":rows}
    elif method == "Email/set":
        response = {"created":{"c":{"id":"draft1"}}}
    elif method == "Email/get":
        response = {"state":"state1","list":[{"id":"draft1","blobId":"blob1","mailboxIds":{"dr":True},
                             "keywords":{"$draft":True}}],"notFound":[]}
    elif method == "EmailSubmission/set":
        response = {"created":{"s":{"id":"submission1"}}}
    else:
        sys.exit(1)
    response = {"methodResponses":[[method,response,tag]]}
else:
    sys.exit(1)
with (root / "calls.jsonl").open("a") as log:
    log.write(json.dumps([method,args]) + "\n")
sys.stdout.write(json.dumps(response) + "\n200")
'''


@unittest.skipUnless(PROVIDER, "Set BLOODMAIL_PROVIDER to a staged provider binary")
class JmapIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        curl = self.root / "curl"
        curl.write_text(FAKE_CURL)
        curl.chmod(0o755)
        self.env = {
            "PATH": str(self.root), "HOME": str(self.root), "MOCK_DIR": str(self.root),
            "BLOODMAIL_JMAP_URL": "https://jmap.invalid/session",
            "BLOODMAIL_JMAP_TOKEN": "synthetic-token", "BLOODMAIL_JMAP_IDENTITY": "primary",
        }
        if "LD_LIBRARY_PATH" in os.environ:
            self.env["LD_LIBRARY_PATH"] = os.environ["LD_LIBRARY_PATH"]

    def tearDown(self):
        self.temp.cleanup()

    def run_provider(self, action, payload=None, **env):
        return subprocess.run([PROVIDER, "jmap", action], input=json.dumps(payload or {}),
                              capture_output=True, text=True, env={**self.env, **env}, timeout=20)

    def calls(self):
        path = self.root / "calls.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_list_scoped_identities_and_reply_to(self):
        result = self.run_provider("send-as")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [
            {"email":"owner@example.org","displayName":"Owner","replyToAddress":"","isPrimary":True},
            {"email":"alias@example.org","displayName":"Alias","replyToAddress":"reply@example.org","isPrimary":False},
        ])
        self.assertEqual(self.calls()[-1], ["Identity/get", {"accountId":"acct"}])

    def test_send_and_draft_use_explicit_alias_and_reply_to(self):
        for action in ("send", "draft"):
            with self.subTest(action=action):
                path = self.root / "calls.jsonl"
                path.unlink(missing_ok=True)
                result = self.run_provider(action, {"recipient":"to@example.org","subject":"Hello",
                    "body":"Body","fromAddress":"ALIAS@example.org","replyTo":"reply@example.org, other@example.org"})
                self.assertEqual(result.returncode, 0, result.stderr)
                calls = self.calls()
                created = next(args["create"]["c"] for method, args in calls if method == "Email/set")
                self.assertEqual(created["from"][0]["email"], "alias@example.org")
                self.assertEqual([a["email"] for a in created["replyTo"]], ["reply@example.org","other@example.org"])
                submissions = [args for method, args in calls if method == "EmailSubmission/set"]
                if action == "send":
                    self.assertEqual(submissions[0]["create"]["s"]["identityId"], "alias")
                else:
                    self.assertEqual(submissions, [])

    def test_unknown_alias_never_falls_back(self):
        for action in ("send", "draft"):
            with self.subTest(action=action):
                result = self.run_provider(action, {"recipient":"to@example.org", "fromAddress":"missing@example.org"})
                self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any(method in ("Email/set","EmailSubmission/set") for method, _ in self.calls()))

    def test_duplicate_identity_is_rejected(self):
        for mode in ("duplicate", "duplicate-id"):
            with self.subTest(mode=mode):
                marker = self.root / mode
                marker.touch()
                self.assertNotEqual(self.run_provider("send-as").returncode, 0)
                result = self.run_provider("send", {"recipient":"to@example.org","fromAddress":"alias@example.org"})
                self.assertNotEqual(result.returncode, 0)
                marker.unlink()
        self.assertFalse(any(method == "Email/set" for method, _ in self.calls()))

    def test_invalid_input_and_wrong_account_cannot_write(self):
        for fields in ({"fromAddress":"alias@example.org\r\nBcc: bad@example.org"},
                       {"replyTo":"reply@example.org\r\nBcc: bad@example.org"},
                       {"replyTo":"reply@example.org,"}):
            result = self.run_provider("send", {"recipient":"to@example.org", **fields})
            self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.calls(), [])
        result = self.run_provider("draft", {"recipient":"to@example.org","fromAddress":"alias@example.org"},
                                   BLOODMAIL_JMAP_ACCOUNT="other")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual([method for method, _ in self.calls()], ["session"])

    def test_forwarded_reply_rejects_matching_or_nonprimary_identities_before_write(self):
        reply = {"recipient":"host@example.org", "fromAddress":"owner@example.org",
                 "calendar":{"method":"REPLY","text":"BEGIN:VCALENDAR\r\nMETHOD:REPLY\r\nEND:VCALENDAR\r\n"},
                 "rsvpForwarded":True, "rsvpOrganizer":"host@example.org", "rsvpAttendees":["other@example.org"]}
        for changes in ({"rsvpAttendees":["alias@example.org"]},
                        {"rsvpAttendees":["owner@example.org"]},
                        {"rsvpAttendees":["other@example.org","OTHER@example.org"]},
                        {"recipient":"alias@example.org","rsvpOrganizer":"alias@example.org"},
                        {"fromAddress":"alias@example.org"}):
            with self.subTest(changes=changes):
                result = self.run_provider("send", {**reply, **changes})
                self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any(method in ("Email/set", "Email/import", "EmailSubmission/set")
                             for method, _ in self.calls()))

    def test_default_requires_a_matching_configured_identity(self):
        result = self.run_provider("draft", {"recipient":"to@example.org"})
        self.assertEqual(result.returncode, 0, result.stderr)
        created = next(args["create"]["c"] for method, args in self.calls() if method == "Email/set")
        self.assertEqual(created["from"][0]["email"], "owner@example.org")
        for configured in ("", "missing"):
            result = self.run_provider("draft", {"recipient":"to@example.org"}, BLOODMAIL_JMAP_IDENTITY=configured)
            self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
