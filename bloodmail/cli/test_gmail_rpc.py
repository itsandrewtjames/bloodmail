"""Real native provider behind the RPC server, synthetic keyring and HTTP only."""
import base64
import json
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "gmail/tests"))
import test_provider


class GmailRPC(unittest.TestCase):
    def setUp(self):
        fixture = test_provider.ProviderTest()
        fixture.setUp()
        (fixture.bin / "chmod").symlink_to("/usr/bin/chmod")
        self.addCleanup(fixture.doCleanups)
        self.root = fixture.root
        self.env = fixture.env
        self.env.update(PATH=str(fixture.bin), HOME=str(self.root), BLOODMAIL_ROOT=str(ROOT),
                        BLOODMAIL_DIR=str(self.root), MOCK_SEARCH_PAGE="1")
        fixture.connect()
        self.log = Path(self.env["MOCK_LOG"])

    def rpc(self, *requests):
        data = "".join(json.dumps(dict(id=i, jsonrpc="2.0", method="gmail."+name,
                                        params=dict(accountId="me@example.com", **p)))+"\n"
                       for i, (name, p) in enumerate(requests))
        result = subprocess.run([ROOT / "cli/bloodmail-cli", "serve"], env=self.env,
                                text=True, capture_output=True, input=data, timeout=30, check=True)
        return [json.loads(line) for line in result.stdout.splitlines()]

    def test_read(self):
        replies = self.rpc(("profile", {}), ("list", dict(query="a & b", pageSize=2)),
                           ("list", dict(pageToken="page+2")), ("sendAs", {}),
                           ("threadDrafts", dict(threadId="thread1")))
        profile, first, second, senders, drafts = [r["result"] for r in replies]
        self.assertEqual(profile["email"], "me@example.com")
        self.assertEqual(first, dict(ids=["m1"],threadIds=[""],nextPageToken="page+2",estimate=4))
        self.assertEqual(second["ids"], ["m2"])
        self.assertIn("pageToken=page%2B2", self.log.read_text())
        self.assertTrue(senders[0]["isPrimary"])
        self.assertFalse(any("pending" in a["email"] for a in senders))
        self.assertIn("drafts", drafts)
        message = self.rpc(("read", dict(id="m1", full=True)))[0]["result"]
        self.assertEqual(message["id"], "m1")
        self.assertIn("payload", message)

    def test_queue(self):
        replies = self.rpc(("trash", dict(id="m1")), ("batchModify",
                           dict(ids=["m1","m2"],addLabelIds=["STARRED"],removeLabelIds=["UNREAD"])))
        self.assertEqual(len(replies), 4, replies)
        for index in (0,2):
            ticket = replies[index]["result"]["ticket"]
            event = replies[index+1]
            self.assertEqual(event["method"], "gmail.settled")
            self.assertEqual(event["params"]["ticket"],ticket)
            self.assertTrue(event["params"]["ok"],event)
        self.assertNotEqual(replies[0]["result"],replies[2]["result"])
        req = json.loads(self.log.read_text().splitlines()[-1])
        self.assertTrue(req["url"].endswith("/messages/batchModify"))
        self.assertEqual(json.loads(req["body"])["ids"],["m1","m2"])

    def requests_since(self, offset):
        return [json.loads(line) for line in self.log.read_text().splitlines()[offset:]]

    def request_count(self):
        return len(self.log.read_text().splitlines())

    def test_labels_create_rename_counts_delete(self):
        Path(self.env["MOCK_LABELS"]).write_text(json.dumps([
            {"id": "INBOX", "name": "INBOX", "type": "system", "messagesUnread": 3,
             "messagesTotal": 20, "threadsUnread": 2},
            {"id": "Label_1", "name": "Work", "type": "user"},
        ]))
        start = self.request_count()
        labels = self.rpc(("labels", {}))[0]["result"]
        self.assertEqual(labels[0], {"id": "INBOX", "name": "Inbox", "rawName": "INBOX",
            "system": True, "unread": 3, "total": 20, "threadsUnread": 2})
        created = self.rpc(("createLabel", {"name": "Work/世界"}))[0]["result"]
        label_id = created["id"]
        counts = self.rpc(("labelCounts", {"id": label_id}))[0]["result"]
        self.assertEqual(counts, {"id": label_id, "unread": 2, "total": 5, "threadsUnread": 0})
        renamed = self.rpc(("renameLabel", {"id": label_id, "name": "Work/新しい"}))[0]["result"]
        self.assertEqual(renamed["name"], "Work/新しい")
        self.assertEqual(self.rpc(("deleteLabel", {"id": label_id}))[0]["result"], {})
        remaining = self.rpc(("labels", {}))[0]["result"]
        self.assertNotIn(label_id, [label["id"] for label in remaining])
        calls = self.requests_since(start)
        self.assertEqual([(c["method"], c["url"].split("/users/me/")[1]) for c in calls], [
            ("GET", "labels"), ("POST", "labels"), ("GET", "labels/" + label_id),
            ("PATCH", "labels/" + label_id), ("DELETE", "labels/" + label_id), ("GET", "labels")])
        self.assertEqual(json.loads(calls[1]["body"]), {
            "name": "Work/世界", "labelListVisibility": "labelShow", "messageListVisibility": "show"})
        self.assertEqual(json.loads(calls[3]["body"]), {"name": "Work/新しい"})

    def test_attachment_and_invalidate(self):
        start = self.request_count()
        replies = self.rpc(("attachment", {"messageId": "m1", "attachmentId": "part.one~2"}),
                           ("invalidate", {}), ("profile", {}))
        self.assertEqual(replies[0]["result"], {"data": "AP8BAg", "size": 4})
        self.assertEqual(replies[1]["result"], {"invalidated": True})
        self.assertEqual(replies[2]["result"]["email"], "me@example.com")
        calls = self.requests_since(start)
        self.assertTrue(any(c["url"].endswith("/messages/m1/attachments/part.one~2") for c in calls))
        self.assertEqual(sum(c["url"].endswith("/profile") for c in calls), 1)

    def test_modify_and_untrash_settle(self):
        start = self.request_count()
        replies = self.rpc(("modify", {"id": "m1", "addLabelIds": ["STARRED"], "removeLabelIds": ["UNREAD"]}),
                           ("untrash", {"id": "m2"}))
        self.assertEqual(len(replies), 4, replies)
        for index, method in ((0, "gmail.modify"), (2, "gmail.untrash")):
            ticket = replies[index]["result"]["ticket"]
            event = replies[index + 1]
            self.assertEqual(event["method"], "gmail.settled")
            self.assertEqual(event["params"]["method"], method)
            self.assertEqual(event["params"]["ticket"], ticket)
            self.assertTrue(event["params"]["ok"], event)
        calls = self.requests_since(start)
        self.assertEqual([(c["method"], c["url"].split("/users/me/")[1]) for c in calls],
                         [("POST", "messages/m1/modify"), ("POST", "messages/m2/untrash")])
        self.assertEqual(json.loads(calls[0]["body"]), {"addLabelIds": ["STARRED"], "removeLabelIds": ["UNREAD"]})

    def test_save_and_update_draft_resolves_message_to_draft(self):
        raw = lambda text: base64.urlsafe_b64encode(
            ("From: me@example.com\r\nTo: ada@example.test\r\nSubject: Review\r\n\r\n" + text).encode()
        ).decode().rstrip("=")
        start = self.request_count()
        saved = self.rpc(("saveDraft", {"raw": raw("First"), "threadId": "thread1"}))[0]["result"]
        message_id = saved["message"]["id"]
        updated = self.rpc(("updateDraft", {"id": message_id, "raw": raw("Second"),
                                             "threadId": "thread1"}))[0]["result"]
        self.assertEqual(updated["id"], saved["id"])
        self.assertNotEqual(updated["message"]["id"], message_id)
        calls = self.requests_since(start)
        self.assertEqual([(c["method"], c["url"].split("/users/me/")[1]) for c in calls],
                         [("POST", "drafts"), ("GET", "drafts?maxResults=100"), ("PUT", "drafts/" + saved["id"])])
        self.assertEqual(json.loads(calls[0]["body"])["message"], {"raw": raw("First"), "threadId": "thread1"})
        self.assertEqual(json.loads(calls[2]["body"])["message"], {"raw": raw("Second"), "threadId": "thread1"})

        deleted = self.rpc(("deleteDraft", {"id": updated["message"]["id"]}))
        self.assertIn("result", deleted[0], deleted)
        last = self.requests_since(start)[-1]
        self.assertEqual(last["method"], "DELETE")
        self.assertTrue(last["url"].endswith("/drafts/" + saved["id"]))

        repeated = self.rpc(("deleteDraft", {"id": updated["message"]["id"]}))
        self.assertIn("result", repeated[0], repeated)
        self.assertEqual(self.requests_since(start)[-1]["method"], "GET")

    def test_opaque_message_ids_stay_in_one_url_segment(self):
        start = self.request_count()
        ids = ["opaque:id", "../profile", "part/one?x#y%2F"]
        changes = dict(addLabelIds=["STARRED"], removeLabelIds=[])
        replies = self.rpc(*[("trash", dict(id=key)) for key in ids],
                           ("batchModify", dict(ids=ids, **changes)))
        self.assertEqual(len(replies), 8, replies)
        self.assertTrue(all(event["params"]["ok"] for event in replies[1::2]))
        requests = self.requests_since(start)
        self.assertEqual([req["url"].split("/users/me/")[1] for req in requests], [
            "messages/opaque%3Aid/trash", "messages/..%2Fprofile/trash",
            "messages/part%2Fone%3Fx%23y%252F/trash", "messages/batchModify"])
        self.assertEqual(json.loads(requests[-1]["body"])["ids"], ids)

    def test_invalid(self):
        before = self.log.read_text()
        replies = self.rpc(("trash",dict(id="..")),("batchModify",dict(ids=[])),
                           ("deleteDraft",dict(id="a",extra=True)),("send",dict(raw="!")),
                           ("read",dict(id="x",full=1)),("list",dict(pageSize=101)),
                           ("modify",dict(id="m1")),("attachment",dict(messageId="m1",attachmentId="..")),
                           ("send",dict(raw="aGk+")))
        self.assertEqual([r["error"]["code"] for r in replies], [-32602]*9)
        self.assertEqual(before,self.log.read_text())


if __name__ == "__main__":
    unittest.main()
