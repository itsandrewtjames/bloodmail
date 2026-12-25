import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


HERE = Path(__file__).resolve().parent


def row(id, date=1):
    return {"id": id, "dateMs": date, "subject": "Invoice " + id, "from": {"display": "Jane Doe"},
            "labelIds": ["INBOX", "UNREAD"], "unread": True, "starred": False, "inInbox": True}


def view():
    rows = [row("a"), row("b"), row("c")]
    return {"messages": rows, "previewMessages": rows, "memberSummaries": {}, "selectedId": "a",
            "selectedMessage": {**rows[0], "body": "private detail"}, "selectedThread": None, "inboxUnread": 3}


class QueryRpcTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.build.cleanup)
        root = Path(cls.build.name)
        for source in HERE.glob("*.blood"):
            if source.is_file():
                shutil.copy2(source, root / source.name)
        subprocess.run(["blood", "build", "mailcli.main", "-o", "bloodmail-cli"], cwd=root,
                       check=True, capture_output=True)
        cls.binary = root / "bloodmail-cli"

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.env = {"HOME": str(root), "XDG_CACHE_HOME": str(root / "cache"),
                    "XDG_DATA_HOME": str(root / "data"), "BLOODMAIL_DIR": str(root / "mail"),
                    "BLOODMAIL_GMAIL_DIR": str(root / "gmail"), "PATH": "",
                    "LD_LIBRARY_PATH": os.environ.get("LD_LIBRARY_PATH", "")}
        self.start()
        self.addCleanup(self.stop)
        self.seq = 0

    def start(self):
        self.proc = subprocess.Popen([self.binary, "serve"], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=self.env)

    def stop(self):
        if self.proc.poll() is None:
            self.proc.stdin.close()
            self.proc.wait(timeout=10)
        self.proc.stdout.close()
        self.proc.stderr.close()

    def rpc(self, method, params, error=None):
        self.seq += 1
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.seq, "method": method,
                                          "params": params}) + "\n")
        self.proc.stdin.flush()
        response = json.loads(self.proc.stdout.readline())
        if error:
            self.assertEqual(response["error"]["message"], error, response)
            return
        self.assertNotIn("error", response, response)
        return response["result"]

    def test_snapshot_and_clear_metadata(self):
        account = "gmail:one@example.test"
        args = {"accountId": account, "generation": self.rpc("cache.queryRestore", {"accountId": account})["generation"]}
        labels = [{"id": "work", "name": "Work"}]
        profile = {"email": "one@example.test"}
        self.rpc("cache.queryLabels", dict(args, labels=labels))
        self.rpc("cache.queryProfile", dict(args, profile=profile))
        store = self.rpc("cache.querySnapshot", args)["store"]
        self.assertEqual(store["labels"], labels)
        self.assertEqual(store["profile"], profile)
        self.assertEqual(self.rpc("cache.queryClear", args)["store"]["account"], "")
        self.assertNotEqual(self.rpc("cache.queryRestore", {"accountId": account})["store"]["labels"], labels)

    def test_cache_lifecycle_isolated_persistence_and_generation(self):
        account = "gmail:one@example.test"
        generation = self.rpc("cache.queryRestore", {"accountId": account})["generation"]
        def call(method, **params):
            return self.rpc(method, {"accountId": account, "generation": generation, **params})
        call("cache.queryBind", email="one@example.test")
        call("cache.queryPut", query=" in:inbox ", limit=25,
             page={"summaries": [row("a", 10), row("b", 20)], "estimate": 2, "nextPageToken": "next"})
        result = call("cache.queryGet", query="in:inbox", limit=25, search="jane invoice")
        self.assertEqual(result["key"], "in:inbox|25")
        self.assertEqual([r["id"] for r in result["local"]], ["b", "a"])
        self.assertEqual(result["entry"]["nextPageToken"], "next")
        self.assertFalse(result["stale"])
        call("cache.queryFlush")
        self.stop()
        self.start()
        restored = self.rpc("cache.queryRestore", {"accountId": account})
        generation = restored["generation"]
        self.assertEqual(restored["store"]["account"], "one@example.test")
        self.assertEqual(len(call("cache.queryGet", query="in:inbox")["summaries"]), 2)
        other = self.rpc("cache.queryRestore", {"accountId": "gmail:two@example.test"})
        self.assertEqual(other["store"]["account"], "")
        self.rpc("cache.queryGet", {"accountId": "gmail:two@example.test", "generation": 0}, "cache_stale_generation")
        new = self.rpc("cache.queryRestore", {"accountId": account})["generation"]
        self.assertNotEqual(new, generation)
        self.rpc("cache.queryClear", {"accountId": account, "generation": generation}, "cache_stale_generation")
        generation = new
        call("cache.queryInvalidate", ids=["a"])
        self.assertIsNone(call("cache.queryGet", query="in:inbox")["entry"])

    def test_cache_search_scope_session_and_binding(self):
        base = {"accountId": "imap:one@example.test"}
        base["generation"] = self.rpc("cache.queryRestore", base)["generation"]
        self.rpc("cache.queryPut", {**base, "query": 'folder:"Junk Email"', "page": {"summaries": [row("junk")]}})
        self.rpc("cache.queryPut", {**base, "query": 'folder:"INBOX"', "page": {"summaries": [row("in")]}})
        result = self.rpc("cache.queryGet", {**base, "search": "jane"})
        self.assertEqual([r["id"] for r in result["local"]], ["in"])
        self.rpc("cache.querySession", {**base, "url": "u", "state": "s", "session": {"cursor": 4}})
        self.assertIsNone(self.rpc("cache.querySessionGet", {**base, "url": "other"}))
        self.assertEqual(self.rpc("cache.querySessionGet", {**base, "url": "u"})["session"], {"cursor": 4})
        self.rpc("cache.queryBind", {**base, "email": "a@example.test"})
        self.rpc("cache.queryBind", {**base, "email": "b@example.test"})
        self.assertIsNone(self.rpc("cache.queryGet", {**base, "query": 'folder:"INBOX"'})["entry"])

    def test_model_operations_and_unified_identity_watermark(self):
        calls = [{"operation": "actionScope", "args": ["archive"]},
                 {"operation": "actionCapability", "args": ["label:Work"]},
                 {"operation": "applyLabelChange", "args": [row("a"), "markRead", "", None]},
                 {"operation": "survivesAction", "args": ["inbox", "archive", "", True, "", row("a")]},
                 {"operation": "mergeSearchResults", "args": [[row("a", 1)], [row("b", 2)]]},
                 {"operation": "filterRows", "args": [[{"name": "Work account"}, {"name": "Other"}], "wk"]}]
        result = self.rpc("model.apply", {"operation": "batch", "calls": calls})
        self.assertEqual(result[:2], ["conversation", "move"])
        self.assertFalse(result[2]["unread"])
        self.assertFalse(result[3])
        self.assertEqual([r["id"] for r in result[4]], ["b", "a"])
        self.assertEqual(result[5][0]["sourceIndex"], 0)
        unified = self.rpc("model.unified", {"sources": [
            {"id": "one", "hasMore": True, "messages": [row("x", 30), row("y", 20)]},
            {"id": "two", "messages": [row("x", 25), row("z", 10)]}],
            "abilities": [{"archive": True, "mailboxes": [{"key": "inbox"}, {"key": "trash"}]},
                          {"archive": False, "mailboxes": [{"key": "inbox"}]}],
            "states": [{"loaded": True}], "summaries": [{"unread": 2}, {"unread": 3}]})
        self.assertEqual([r["id"] for r in unified["messages"]], ["one\x1fx", "two\x1fx", "one\x1fy"])
        self.assertEqual(unified["capabilities"]["archive"], False)
        self.assertEqual(unified["mailboxes"], [{"key": "inbox"}])
        self.assertEqual(unified["totalUnread"], 5)
        self.rpc("model.apply", {"operation": "unknown"}, "model_operation_unsupported")

    def test_intents_ordered_partial_failure_coalesce_and_reset(self):
        base = {"accountId": "one", "query": "inbox|25", "generation": 1}
        def begin(action, ids, current):
            return self.rpc("model.intent", {**base, "operation": "begin", "action": action,
                            "ids": ids, "view": current, "mailboxKey": "inbox",
                            "hasLabels": True, "capabilities": {"archive": True, "star": True}})
        def settle(token, failed):
            return self.rpc("model.intent", {**base, "operation": "settle", "token": token, "failedIds": failed})
        first = begin("archive", ["a", "b"], view())
        second = begin("star", ["c"], first["view"])
        self.assertEqual([r["id"] for r in second["view"]["messages"]], ["c"])
        settle(second["token"], [])
        restored = settle(first["token"], ["a"])
        self.assertEqual([r["id"] for r in restored["view"]["messages"]], ["a", "c"])
        self.assertTrue(restored["view"]["messages"][1]["starred"])
        self.assertEqual(restored["view"]["selectedId"], "")
        first = begin("star", ["a"], view())
        second = begin("star", ["a"], first["view"])
        merged = self.rpc("model.intent", {**base, "operation": "coalesce",
                          "token": second["token"], "intoToken": first["token"]})
        self.assertEqual(merged["token"], first["token"])
        self.assertFalse(settle(first["token"], ["a"])["view"]["messages"][0]["starred"])
        self.assertEqual(self.rpc("model.intent", {"operation": "reset", "accountId": "one"})["generation"], 2)
        self.rpc("model.intent", {**base, "operation": "begin", "action": "star", "ids": ["a"],
                 "view": view(), "capabilities": {"star": True}}, "intent_stale")

    def test_refusal_and_unsupported_actions_do_not_change_ledger(self):
        base = {"accountId": "one", "query": "inbox", "generation": 0}
        refused = self.rpc("model.intent", {**base, "operation": "begin", "action": "archive",
                            "ids": ["a"], "view": view(), "capabilities": {}})
        self.assertEqual(refused, {"refused": True, "capability": "archive"})
        self.rpc("model.intent", {**base, "operation": "begin", "action": "bogus",
                                  "ids": ["a"], "view": view()}, "intent_invalid")
        self.rpc("model.intent", {**base, "operation": "settle", "token": 1}, "intent_unknown")


if __name__ == "__main__":
    unittest.main()
