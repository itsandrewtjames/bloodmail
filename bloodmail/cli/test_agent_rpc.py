import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest


HERE = Path(__file__).resolve().parent


class AgentRpcTest(unittest.TestCase):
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
        self.root = Path(self.temp.name)
        self.data = self.root / "data"
        self.data.mkdir(mode=0o700)
        worker = self.root / "app" / "assistant" / "worker"
        worker.parent.mkdir(parents=True)
        worker.write_text("""#!/usr/bin/python3
import json, pathlib, sys, time
stem = pathlib.Path(sys.argv[1])
request = json.loads(pathlib.Path(str(stem) + ".request").read_text())
assert request["consent"] is True
for _ in range(100):
    if pathlib.Path(str(stem) + ".cancel").exists():
        pathlib.Path(str(stem) + ".cancelled").touch()
        break
    if request["question"] != "wait":
        result = {"answer": "Synthetic answer"}
        if request["question"] == "draft":
            result["draft"] = {"subject": "Synthetic subject", "body": "Synthetic draft"}
        pathlib.Path(str(stem) + ".ready").write_text(json.dumps(result))
        break
    time.sleep(0.02)
""")
        worker.chmod(0o700)
        self.env = {"HOME": str(self.root), "XDG_CACHE_HOME": str(self.root / "cache"),
                    "XDG_DATA_HOME": str(self.root / "xdg"), "BLOODMAIL_DIR": str(self.data),
                    "BLOODMAIL_ROOT": str(self.root / "app"), "PATH": "",
                    "LD_LIBRARY_PATH": os.environ.get("LD_LIBRARY_PATH", "")}
        self.proc = subprocess.Popen([self.binary, "serve"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True, env=self.env)
        self.addCleanup(self.stop)
        self.seq = 0

    def stop(self):
        if self.proc.poll() is None:
            self.proc.stdin.close()
            self.proc.wait(timeout=10)
        self.proc.stdout.close()
        self.proc.stderr.close()

    def rpc(self, method, params, error=None):
        self.seq += 1
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.seq,
                                          "method": method, "params": params}) + "\n")
        self.proc.stdin.flush()
        response = json.loads(self.proc.stdout.readline())
        if error:
            self.assertEqual(response["error"]["message"], error, response)
            return
        self.assertNotIn("error", response, response)
        return response["result"]

    def test_upstream_validation_cases_before_worker_or_storage(self):
        parent = "1" * 32
        cases = [
            ({"provider": "../../bin/sh", "payload": {"messageId": "synthetic", "prompt": "Question"}}, "agent_invalid_provider"),
            ({"provider": "opencode", "model": "--auto", "payload": {"prompt": "Question"}}, "agent_invalid_model"),
            ({"provider": "codex", "payload": {"parent": parent, "prompt": "Follow-up"}}, "agent_continuation_override"),
            ({"payload": {"parent": parent, "prompt": "Revise", "draftUpdate": {"accountId": "a", "draftKey": "d", "draft": {"body": "partial"}}}}, "agent_invalid_draft"),
            ({"payload": {"parent": parent, "prompt": "Follow-up", "accountId": "other"}}, "agent_continuation_override"),
            ({"payload": {"parent": parent, "prompt": "Follow-up", "mailUpdate": {"accountId": "a", "messageId": "m", "message": "text", "to": "other"}}}, "agent_invalid_context"),
            ({"payload": {"messageId": "m", "accountId": "a", "prompt": "Draft", "envelope": {"accountId": "other"}}}, "agent_context_owner_mismatch"),
        ]
        for params, code in cases:
            self.rpc("agent.jobStart", params, code)
        self.assertFalse((self.data / "agent-rpc").exists())
        self.assertEqual(self.rpc("agent.providerStatus", {"provider": "codex"}),
                         {"available": True, "provider": "codex"})

    def test_projection_retains_account_bound_state_and_attention(self):
        a = {"id": "a", "accountId": "one", "messageId": "m", "kind": "message", "state": "done",
             "provider": "opencode", "model": "fixture/model#variant", "created": 1,
             "displayVersion": 2, "stopUnconfirmed": False}
        b = {**a, "id": "b", "accountId": "two", "state": "running"}
        result = self.rpc("agent.jobsProjection", {"jobs": [a, b], "accountId": "one", "seenIds": []})
        self.assertEqual(result["byMessage"]["m"]["model"], "fixture/model#variant")
        self.assertEqual(result["byMessage"]["m"]["displayVersion"], 2)
        self.assertFalse(result["byMessage"]["m"]["stopUnconfirmed"])
        self.assertEqual(result["activeIds"], ["b"])
        self.assertEqual(result["attentionIds"], ["a"])
        self.assertEqual(set(result["byAccount"]), {"one", "two"})
        self.rpc("agent.jobsProjection", {"jobs": [{**a, "unexpected": "field"}]}, "agent_invalid_jobs")

    def wait_state(self, id, state):
        for _ in range(150):
            job = self.rpc("agent.jobShow", {"id": id})["job"]
            if job["state"] == state:
                return job
            time.sleep(0.02)
        self.fail(f"job did not reach {state}: {job}")

    def test_background_worker_followup_history_and_forget(self):
        payload = {"accountId": "one", "messageId": "m", "subject": "Subject",
                   "message": "Synthetic mail", "prompt": "draft"}
        first = self.rpc("agent.jobStart", {"provider": "codex", "model": "test/model", "payload": payload})
        done = self.wait_state(first["id"], "done")
        self.assertTrue(done["canContinue"])
        show = self.rpc("agent.jobShow", {"id": first["id"]})
        self.assertEqual(show["transcript"][0]["text"], "draft")
        self.assertEqual(show["proposals"][0]["body"], "Synthetic draft")
        follow = self.rpc("agent.jobStart", {"payload": {"parent": first["id"], "prompt": "Follow-up"}})
        self.wait_state(follow["id"], "done")
        show = self.rpc("agent.jobShow", {"id": follow["id"]})
        self.assertEqual([r["role"] for r in show["transcript"]], ["user", "assistant", "user", "assistant"])
        jobs = self.rpc("agent.jobsList", {"paged": True, "offset": 0, "watchIds": []})
        self.assertEqual([r["id"] for r in jobs["jobs"]], [follow["id"]])
        self.assertFalse(jobs["hasMore"])
        self.rpc("agent.jobForget", {"id": follow["id"]})
        self.rpc("agent.jobShow", {"id": first["id"]}, "agent_job_missing")

    def test_cancellation_and_context_cancellation_fail_closed(self):
        job = self.rpc("agent.jobStart", {"provider": "claude", "payload": {"prompt": "wait"}})
        self.rpc("agent.jobForget", {"id": job["id"]}, "agent_job_active")
        self.rpc("agent.jobCancel", {"id": job["id"]})
        self.wait_state(job["id"], "cancelled")
        self.rpc("agent.jobForget", {"id": job["id"]})
        key = {"accountId": "one", "requestId": "request-1"}
        self.assertFalse(self.rpc("agent.contextCancel", key)["cancelled"])
        self.rpc("agent.context", {**key, "ids": ["m"], "summaries": [{"id": "m"}],
                                  "prompt": "Question", "folder": "inbox"}, "agent_context_cancelled")

    def test_context_reads_only_the_selected_registered_account(self):
        profile = self.data / "imap.profile"
        profile.write_text(json.dumps({"user": "owner@example.test", "fromAddress": "owner@example.test"}))
        profile.chmod(0o600)
        worker = self.root / "app" / "cli" / "remote-worker"
        worker.parent.mkdir(parents=True)
        worker.write_text("""#!/usr/bin/python3
import json, os, pathlib, sys
root = pathlib.Path(os.environ["BLOODMAIL_DIR"])
request = json.loads((root / ("cli-read-" + sys.argv[1] + ".request")).read_text())
assert request["account"] == "imap"
assert request["id"] == "1.2:INBOX"
with (root / "reads").open("a") as out:
    out.write(request["id"] + "\\n")
print(json.dumps({"id": request["id"], "sender": "Jane <jane@example.test>",
                  "subject": "Invoice", "body": "Synthetic body", "folder": "Inbox"}))
""")
        worker.chmod(0o700)
        params = {"accountId": "imap:owner@example.test", "requestId": "request-2",
                  "ids": ["1.2:INBOX"], "summaries": [{"id": "1.2:INBOX"}],
                  "prompt": " Summarize ", "folder": "inbox"}
        result = self.rpc("agent.context", params)["payload"]
        self.assertEqual(result["accountId"], params["accountId"])
        self.assertEqual(result["prompt"], "Summarize")
        self.assertIn("Synthetic body", result["message"])
        self.assertEqual((self.data / "reads").read_text(), "1.2:INBOX\n")
        self.rpc("agent.context", {**params, "accountId": "imap:other@example.test"}, "agent_context_account_missing")
        self.rpc("agent.context", {**params, "ids": ["bad"], "summaries": [{"id": "bad"}]}, "agent_context_invalid")
        self.assertEqual((self.data / "reads").read_text(), "1.2:INBOX\n")


if __name__ == "__main__":
    unittest.main()
