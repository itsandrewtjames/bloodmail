"""Isolated JSON-RPC transport tests. No provider, cache, or credential access."""
import json
import os
from pathlib import Path
import select
import shutil
import subprocess
import tempfile
import unittest


STUB = r'''
namespace mailcli
struct RpcSession {serving:bool=false,  calls:u64=0 }
fn rpc_receipt_error(method:str,value:std.json.Value) -> str {""}
fn ps_finish_cli_send(result:RpcResult) -> RpcResult {result.clone()}
fn ar_begin(mut session:RpcSession,value:std.json.Value) -> Option<RpcReply> {.None}
fn ar_collect(mut session:RpcSession,eof:bool) -> bool {true}
fn rpc_idle(mut session:RpcSession) -> bool {true}
fn rpc_cleanup(session:RpcSession) {}
fn rpc_drain(mut session:RpcSession) -> bool {true}
fn rpc_dispatch(mut session:RpcSession,method:str,params:str) -> RpcResult {
    if method=="echo" {return RpcResult {result:params.clone()}}
    if method=="increment" {
        session.calls+=1
        return RpcResult {result:"${session.calls}"}
    }
    if method=="big" {return RpcResult {result:std.json.encode(std.text.repeat("😀",270000))}}
    if method=="tooBig" {return RpcResult {result:std.text.repeat("x",67108865)}}
    if method=="badResult" {return RpcResult {result:"not json"}}
    if method=="denied" {return RpcResult {error:"permission_denied"}}
    RpcResult {error:"unknown_method"}
}
pub fn main() -> u8 {
    provide {std.sys.Host,OAuthSocket} {
        let args=std.os.args()
        if args.len()>0 && args[0]=="serve" {return rpc_serve(mut RpcSession {})}
        rpc_call(mut RpcSession {},if args.len()>0 {args[0]} else {"echo"},true)
    }
}
'''


class RpcTransportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="bloodmail-rpc-test-")
        cls.addClassCleanup(cls.temp.cleanup)
        root = Path(cls.temp.name)
        shutil.copy2(Path(__file__).with_name("rpc.blood"), root / "rpc.blood")
        for name in ("package.blood","auth_socket.blood"):
            shutil.copy2(Path(__file__).with_name(name), root / name)
        (root / "stub.blood").write_text(STUB)
        subprocess.run(["blood", "build", "mailcli.main", "-o", "rpc-fixture"], cwd=root,
                       check=True, capture_output=True)
        cls.binary = root / "rpc-fixture"
        cls.env = {"PATH": "", "HOME": str(root),
                   "LD_LIBRARY_PATH": os.environ.get("LD_LIBRARY_PATH", "")}

    def serve(self, data):
        return subprocess.run([self.binary, "serve"], input=data, capture_output=True,
                              env=self.env, timeout=30)

    def call(self, method, data=b""):
        return subprocess.run([self.binary, method], input=data, capture_output=True,
                              env=self.env, timeout=30)

    def test_interactive_session_and_barrier(self):
        p = subprocess.Popen([self.binary, "serve"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, env=self.env)
        self.addCleanup(lambda: p.poll() is None and p.kill())
        def send(value):
            p.stdin.write(json.dumps(value, ensure_ascii=False).encode() + b"\n")
            p.stdin.flush()
        def recv():
            self.assertTrue(select.select([p.stdout], [], [], 10)[0], "response did not arrive before EOF")
            return json.loads(p.stdout.readline())
        send({"jsonrpc":"2.0", "method":"increment"})
        send({"jsonrpc":"2.0", "id":1, "method":"increment"})
        self.assertEqual(recv(), {"jsonrpc":"2.0", "id":1, "result":2})
        send([{"jsonrpc":"2.0", "id":None, "method":"system.quit"},
              {"jsonrpc":"2.0", "id":"last", "method":"increment"}])
        self.assertEqual(recv(), [{"jsonrpc":"2.0", "id":None, "result":{"quitReady":True}},
                                  {"jsonrpc":"2.0", "id":"last", "result":3}])
        self.assertEqual(p.wait(timeout=10), 0)
        p.stdin.close()
        p.stdout.close()
        p.stderr.close()

    def test_requests_batches_errors_and_unicode(self):
        frames = [
            b'{bad}\n', b'[]\n', b'[1,2]\n',
            b'{"jsonrpc":"1.0","id":3,"method":"echo"}\n',
            b'{"jsonrpc":"2.0","id":false,"method":"echo"}\n',
            b'{"jsonrpc":"2.0","id":1,"method":"echo","extra":1}\n',
            b'{"jsonrpc":"2.0","id":1,"method":"echo","method":"echo"}\n',
            b'{"jsonrpc":"2.0","id":2,"method":"missing"}\n',
            b'{"jsonrpc":"2.0","id":3,"method":"echo","params":null}\n',
            b'{"jsonrpc":"2.0","id":4,"method":"denied"}\n',
            b'{"jsonrpc":"2.0","id":5,"method":"badResult"}\n',
            b'{"jsonrpc":"2.0","id":6,"method":"echo","params":{"x":"\\ud800"}}\n',
            b'{"jsonrpc":"2.0","id":7,"method":"echo","params":{"x":"\\ud83d\\ude00"}}\n',
            b'{"jsonrpc":"2.0","method":"missing"}\n',
            b'{"jsonrpc":"2.0","id":8,"method":"system.quit","params":{"x":1}}\n',
            b'{"jsonrpc":"2.0","id":9,"method":"echo","params":[1,2]}\n',
        ]
        result = self.serve(b"".join(frames))
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = [json.loads(line) for line in result.stdout.splitlines()]
        codes = [rows[0]["error"]["code"], rows[1]["error"]["code"],
                 rows[2][0]["error"]["code"]] + [r["error"]["code"] for r in rows[3:11]]
        self.assertEqual(codes, [-32700,-32600,-32600,-32600,-32600,-32600,-32600,
                                 -32601,-32602,-32000,-32603])
        self.assertEqual(rows[11]["error"]["code"], -32700)
        self.assertEqual(rows[12]["result"], {"x":"😀"})
        self.assertEqual(rows[13]["error"]["code"], -32602)
        self.assertEqual(rows[14]["result"], [1,2])

    def test_frame_bounds_and_truncation(self):
        truncated = self.serve(b'{"jsonrpc":"2.0"}')
        self.assertEqual(json.loads(truncated.stdout)["error"], {"code":-32700,"message":"Truncated frame"})
        oversized = self.serve(b" " * 1048576 + b"\n")
        self.assertEqual(json.loads(oversized.stdout)["error"], {"code":-32001,"message":"Frame too large"})
        self.assertEqual(self.serve(b"").stdout, b"")
        too_many = self.serve(json.dumps([{}] * 129).encode() + b"\n")
        self.assertEqual(json.loads(too_many.stdout)["error"]["code"], -32600)

    def test_chunked_response_preserves_unicode_and_size(self):
        result = self.serve(b'{"jsonrpc":"2.0","id":"big","method":"big"}\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        chunks = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(c["method"] == "transport.chunk" for c in chunks))
        parts = [c["params"] for c in chunks]
        self.assertEqual([p["index"] for p in parts], list(range(len(parts))))
        self.assertTrue(all(p["total"] == len(parts) and p["transfer"] == "1" for p in parts))
        body = "".join(p["data"] for p in parts)
        self.assertEqual(parts[0]["size"], len(body.encode("utf-16-le")) // 2)
        self.assertEqual(json.loads(body), {"jsonrpc":"2.0","id":"big","result":"😀" * 270000})

    def test_oversized_response_refused(self):
        result = self.serve(b'{"jsonrpc":"2.0","id":4,"method":"tooBig"}\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["error"]["code"], -32001)
        self.assertEqual(json.loads(result.stdout)["id"], 4)

    def test_call_envelope_and_input_limits(self):
        self.assertEqual(json.loads(self.call("echo").stdout), {"ok":True,"result":{}})
        self.assertEqual(json.loads(self.call("echo", b'{"value":"yes"}').stdout),
                         {"ok":True,"result":{"value":"yes"}})
        for data, code in ((b"{", "invalid_json"), (b"null", "invalid_params"),
                           (b" " * 1048577, "input_too_large")):
            with self.subTest(code=code):
                result = self.call("echo", data)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(json.loads(result.stdout)["error"]["code"], code)
        result = self.call("missing")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout)["error"]["code"], "unknown_method")


if __name__ == "__main__":
    unittest.main()
