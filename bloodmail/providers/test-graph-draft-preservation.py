#!/usr/bin/env python3
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent


class GraphDraftPreservation(unittest.TestCase):
    def test_reply_to_and_attachments_survive_edit_and_send(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            curl = root / "curl"
            curl.write_text((ROOT / "fake-curl.py").read_text())
            curl.chmod(0o755)
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"],
                       BLOODMAIL_GRAPH_TOKEN="synthetic-token", HOME=tmp)
            for key in list(env):
                if key.startswith("BLOODMAIL_") and key != "BLOODMAIL_GRAPH_TOKEN":
                    del env[key]

            def cli(*args, data):
                return subprocess.run([str(ROOT / "bloodmail-provider"), "graph", *args],
                                      input=json.dumps(data), text=True, capture_output=True, env=env, timeout=30)

            attachment = root / "report.bin"
            attachment.write_bytes(b"report\x00\xff")
            compose = {"recipient": "a@example.org", "replyTo": "reply@example.org",
                       "subject": "Report", "body": "First", "attachments": [str(attachment)]}
            created = cli("draft", data=compose)
            self.assertEqual(created.returncode, 0, created.stderr)
            stamp = json.loads(created.stdout)["id"]
            state_path = root / "graph-draft.json"
            state = json.loads(state_path.read_text())
            self.assertEqual(state["replyTo"], [{"emailAddress": {"address": "reply@example.org"}}])
            compose.update(body="Edited", draftId=stamp, replyTo="other@example.org")
            edited = cli("draft", data=compose)
            self.assertEqual(edited.returncode, 0, edited.stderr)
            stamp = json.loads(edited.stdout)["id"]
            compose.pop("draftId")
            sent = cli("draft-send", stamp, data=compose)
            self.assertEqual(sent.returncode, 0, sent.stderr)
            state = json.loads((root / "graph-sent.json").read_text())
            self.assertEqual(state["replyTo"], [{"emailAddress": {"address": "other@example.org"}}])
            self.assertEqual(len(state["attachments"]), 1)

    def test_invalid_reply_to_never_creates_a_draft(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            curl = root / "curl"
            curl.write_text((ROOT / "fake-curl.py").read_text())
            curl.chmod(0o755)
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"],
                       BLOODMAIL_GRAPH_TOKEN="synthetic-token", HOME=tmp)
            result = subprocess.run([str(ROOT / "bloodmail-provider"), "graph", "draft"],
                                    input=json.dumps({"replyTo": "bad\r\nBcc: victim@example.org"}),
                                    text=True, capture_output=True, env=env, timeout=30)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((root / "graph-draft.json").exists())

    def test_send_refuses_when_graph_drops_reply_to(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            curl = root / "curl"
            curl.write_text((ROOT / "fake-curl.py").read_text())
            curl.chmod(0o755)
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"],
                       BLOODMAIL_GRAPH_TOKEN="synthetic-token", HOME=tmp)

            def cli(*args, data):
                return subprocess.run([str(ROOT / "bloodmail-provider"), "graph", *args],
                                      input=json.dumps(data), text=True, capture_output=True, env=env, timeout=30)

            compose = {"recipient": "a@example.org", "replyTo": "reply@example.org", "body": "First"}
            created = cli("draft", data=compose)
            self.assertEqual(created.returncode, 0, created.stderr)
            stamp = json.loads(created.stdout)["id"]
            curl.write_text(curl.read_text().replace("state.update(json.loads(body))",
                                                     'state.update(json.loads(body))\n        state["replyTo"] = []'))
            sent = cli("draft-send", stamp, data=compose)
            self.assertNotEqual(sent.returncode, 0)
            self.assertFalse((root / "graph-sent.json").exists())


if __name__ == "__main__":
    unittest.main()
