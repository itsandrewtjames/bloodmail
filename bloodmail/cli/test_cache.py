"""Disposable cache tests. The fixture has no provider implementations."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import unittest

STUB = r'''
namespace mailcli
struct RpcSession {serving:bool=false}
fn ar_begin(mut session:RpcSession,value:std.json.Value) -> Option<RpcReply> {.None}
fn ar_collect(mut session:RpcSession,eof:bool) -> bool {true}
fn rpc_idle(mut session:RpcSession) -> bool {true}
fn rpc_cleanup(session:RpcSession) {}
fn rpc_drain(mut session:RpcSession) -> bool {true}
fn rpc_dispatch(mut session:RpcSession,method:str,params:str) -> RpcResult needs {std.sys.Fs,std.sys.Env,std.sys.Clock,std.sys.Random} {
    if method.starts_with("cache.") {return rpc_cache(method,params)}
    RpcResult {error:"unknown_method"}
}
pub fn main() -> u8 {
    provide {std.sys.Host,OAuthSocket} {
        let args=std.os.args()
        if args.len()>0 && args[0]=="serve" {return rpc_serve(mut RpcSession {})}
        rpc_call(mut RpcSession {},if args.len()>0 {args[0]} else {""},true)
    }
}
'''


class CacheTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build = tempfile.TemporaryDirectory(prefix="bloodmail-cache-build-")
        cls.addClassCleanup(cls.build.cleanup)
        root = Path(cls.build.name)
        for source in Path(__file__).parent.glob("rpc*.blood"):
            shutil.copy2(source, root / source.name)
        shutil.copy2(Path(__file__).with_name("direction.blood"), root / "direction.blood")
        for name in ("package.blood","auth_socket.blood"):
            shutil.copy2(Path(__file__).with_name(name), root / name)
        (root / "stub.blood").write_text(STUB)
        subprocess.run(["blood", "build", "mailcli.main", "-o", "fixture"], cwd=root,
                       check=True, capture_output=True)
        cls.binary = root / "fixture"

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="bloodmail-cache-test-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / "bloodmail-rpc-v1"
        self.env = {"XDG_CACHE_HOME":str(self.base), "HOME":str(self.base), "PATH":"",
                    "LD_LIBRARY_PATH":os.environ.get("LD_LIBRARY_PATH", "")}

    def call(self, method, params, error=None):
        r = subprocess.run([self.binary, method], input=json.dumps(params).encode(),
                           env=self.env, capture_output=True, timeout=20)
        data = json.loads(r.stdout)
        if error is not None:
            self.assertEqual(r.returncode, 1, (data, r.stderr))
            self.assertEqual(data["error"]["code"], error)
        else:
            self.assertEqual(r.returncode, 0, (data, r.stderr))
            self.assertTrue(data["ok"])
        return data.get("result")

    def test_body_resource_scoping_and_clear(self):
        one = {"accountId":"gmail:One@example.test", "id":"msg/../../id"}
        two = {"accountId":"gmail:two@example.test", "id":one["id"]}
        self.assertIsNone(self.call("cache.bodyRead", one))
        self.assertEqual(self.call("cache.bodyTouch", one), {"touched":False})
        body = {"text":"שלום", "html":"<b>hello</b>", "attachments":[{"name":"a"}], "images":"bad"}
        self.assertEqual(self.call("cache.bodyPut", {**one,"body":body}), {"stored":True})
        self.call("cache.bodyPut", {**two,"body":{"text":"other"}})
        got = self.call("cache.bodyRead", {**one, "accountId":"GMAIL:one@EXAMPLE.test"})
        self.assertEqual(got, {"text":"שלום","bodyDirection":"rtl","source":"","html":"<b>hello</b>",
                               "attachments":[{"name":"a"}],"images":[],"invite":None,"unsubscribe":None})
        self.assertEqual(self.call("cache.bodyTouch", one), {"touched":True})
        resource = {"id":one["id"], "payload":{"headers":[],"body":{"data":"SGVsbG8"}}}
        self.call("cache.resourcePut", {**one,"resource":resource})
        self.assertEqual(self.call("cache.resourceRead", one), resource)
        self.call("cache.resourcePut", {**one,"resource":{"id":"wrong","payload":{"headers":[]}}},
                  "cache_resource_invalid")
        self.assertEqual(self.call("cache.bodyClear", one), {"cleared":True})
        self.assertIsNone(self.call("cache.bodyRead", one))
        self.assertIsNone(self.call("cache.resourceRead", one))
        self.assertEqual(self.call("cache.bodyRead", two)["text"], "other")
        self.assertEqual(stat.S_IMODE(self.root.stat().st_mode), 0o700)
        for f in self.root.iterdir():
            self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)

    def test_invalid_input_and_imap_identity(self):
        for value in ("", "x\n", " " * 3):
            self.call("cache.bodyRead", {"accountId":value,"id":"id"}, "cache_invalid_input")
        self.call("cache.bodyPut", {"accountId":"a","id":"id","body":None}, "cache_body_invalid")
        self.call("cache.bodyRead", {"accountId":"imap:a","id":"123"}, "cache_invalid_input")
        self.call("cache.bodyPut", {"accountId":"imap:a","id":"42.1:INBOX","body":{"text":"ok"}})
        self.assertEqual(self.call("cache.bodyRead", {"accountId":"imap:a","id":"42.1:INBOX"})["text"], "ok")
        self.assertIsNone(self.call("cache.bodyRead", {"accountId":"imap:a","id":"43.1:INBOX"}))

    def test_stores_normalize_bound_and_isolate(self):
        p = {"accountId":"a"}
        empty = {"version":2,"account":"","profile":None,"labels":[],"queries":{},"session":None}
        self.assertEqual(self.call("cache.storeRead", p), empty)
        store = {"version":2,"account":"a","profile":{"email":"a"},"labels":[{"id":"INBOX"}],
                 "session":{"url":"https://example.test"}, "queries":{}}
        for i in range(15):
            store["queries"][str(i)] = {"at":i,"estimate":150,"nextPageToken":"next",
                "summaries":[{"id":str(n),"subject":"שלום"} for n in range(105)]}
        self.call("cache.storePut", {**p,"store":store})
        got = self.call("cache.storeRead", p)
        self.assertEqual(len(got["queries"]), 12)
        self.assertNotIn("0", got["queries"])
        page = got["queries"]["14"]
        self.assertEqual(len(page["summaries"]), 100)
        self.assertEqual(page["summaries"][0]["subjectDirection"], "rtl")
        self.assertEqual(page["nextPageToken"], "")
        self.assertEqual(self.call("cache.storeRead", {"accountId":"b"}), empty)
        self.assertEqual(self.call("cache.calendarRead", {"name":"calendar"}), {"version":3,"ranges":{}})
        calendar = {"version":3,"ranges":{"scope":{"at":1,"events":[{"id":"event","resource":"ics"}]}}}
        self.call("cache.calendarPut", {"name":"calendar","store":calendar})
        self.assertEqual(self.call("cache.calendarRead", {"name":"calendar"}), calendar)
        self.call("cache.calendarPut", {"name":"../../outside","store":{}}, "cache_invalid_input")

    def test_disposable_budget_and_eviction(self):
        self.call("cache.bodyRead", {"accountId":"one","id":"initial"})
        account = hashlib.sha256(b"one").hexdigest()
        for i in range(1000):
            key = hashlib.sha256(str(i).encode()).hexdigest()
            p = self.root / f"body-{account}-{key}.json"
            p.write_text("{}")
            os.utime(p, (1, 1))
        sparse = self.root / ("resource-" + hashlib.sha256(b"other").hexdigest() + "-" +
                              hashlib.sha256(b"old").hexdigest() + ".json")
        with sparse.open("wb") as f:
            f.truncate(268435457)
        os.utime(sparse, (1, 1))
        self.call("cache.bodyPut", {"accountId":"one","id":"new","body":{"text":"kept"}})
        self.assertLessEqual(len(list(self.root.glob(f"body-{account}-*.json"))), 1000)
        self.assertFalse(sparse.exists())
        self.assertEqual(self.call("cache.bodyRead", {"accountId":"one","id":"new"})["text"], "kept")

    def test_symlink_refusal_and_lock_contention(self):
        outside = self.base / "outside"
        outside.mkdir()
        sentinel = outside / "sentinel"
        sentinel.write_text("untouched")
        self.root.symlink_to(outside, target_is_directory=True)
        self.call("cache.bodyRead", {"accountId":"a","id":"m"}, "cache_unavailable")
        self.assertEqual(list(outside.iterdir()), [sentinel])
        self.root.unlink()
        self.call("cache.bodyPut", {"accountId":"a","id":"m","body":{"text":"hello"}})
        body = next(self.root.glob("body-*.json"))
        body.unlink()
        body.symlink_to(sentinel)
        for method in ("cache.bodyRead","cache.bodyPut","cache.bodyTouch","cache.bodyClear"):
            self.call(method, {"accountId":"a","id":"m","body":{"text":"overwrite"}}, "cache_unsafe_path")
        self.assertEqual(sentinel.read_text(), "untouched")
        body.unlink()
        with (self.root / "cache.lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.call("cache.storeRead", {"accountId":"a"}, "cache_unavailable")


if __name__ == "__main__":
    unittest.main()
