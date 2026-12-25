#!/usr/bin/env python3
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.parse import parse_qs, urlencode, urlsplit


def response(status, body):
    print(json.dumps(body) + "\n" + str(status))


def callback(url, root):
    query = parse_qs(urlsplit(url).query)
    target = urlsplit(query["redirect_uri"][0])
    assert target.hostname == "127.0.0.1" and target.path == "/oauth2callback"
    state = query["state"][0]
    if (root / "slow").exists():
        with socket.create_connection(("127.0.0.1", target.port), timeout=7) as peer:
            peer.sendall(b"GET /")
            assert peer.recv(1024).startswith(b"HTTP/1.1 400")
    cases = [
        ("wrong", "code", f"127.0.0.1:{target.port}"),
        (state, "code", "evil.example"),
        (state + "&state=" + state, "code", f"127.0.0.1:{target.port}"),
        (state, "error" if (root / "deny").exists() else "code", f"127.0.0.1:{target.port}"),
    ]
    statuses = []
    for expected, field, host in cases:
        qs = "state=" + expected + "&" + urlencode({field: "fake-code+value"})
        with socket.create_connection(("127.0.0.1", target.port), timeout=10) as peer:
            peer.sendall(f"GET /oauth2callback?{qs} HTTP/1.1\r\nHost: {host}\r\n\r\n".encode())
            statuses.append(peer.recv(1024).split(b"\r\n")[0].decode())
    (root / "statuses.json").write_text(json.dumps(statuses))


def fake_program():
    root = Path(__file__).resolve().parent.parent
    name = Path(__file__).name
    if name == "xdg-open":
        assert not any(k.startswith("BLOODMAIL_") for k in os.environ)
        url = sys.argv[1]
        parts = urlsplit(url)
        assert parts.scheme == "https" and parts.hostname == "login.microsoftonline.com"
        query = parse_qs(parts.query)
        assert query["code_challenge_method"] == ["S256"]
        assert len(query["state"][0]) >= 40
        (root / "authorize.json").write_text(json.dumps(query))
        (root / "authorize-path").write_text(parts.path)
        if not (root / "hold").exists():
            subprocess.Popen([sys.executable, __file__, "--callback", url],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        sys.exit(1 if (root / "open-fails").exists() else 0)
    if name == "secret-tool":
        assert not any(k.startswith("BLOODMAIL_") for k in os.environ)
        attrs = [arg for arg in sys.argv[2:] if not arg.startswith("--label=")]
        pairs = list(zip(attrs[::2], attrs[1::2]))
        tenant = any(key.endswith("-tenant-id") for key, _ in pairs)
        keyring = root / ("keyring-" + hashlib.sha256(json.dumps(pairs).encode()).hexdigest()
                          if tenant else "keyring")
        if sys.argv[1] == "store":
            keyring.write_text(sys.stdin.read())
        elif sys.argv[1] == "lookup" and keyring.exists():
            print(keyring.read_text())
        elif sys.argv[1] == "clear" and keyring.exists():
            keyring.unlink()
        else:
            sys.exit(1)
        return
    if name == "bloodmail-imap":
        assert os.environ["BLOODMAIL_IMAP_USER"] == "me@example.org"
        assert os.environ["BLOODMAIL_IMAP_PASSWORD"] == "fake-access"
        print('{"verified":true}' if sys.argv[1] == "verify-outlook" else '{"messages":[]}')
        return
    if name == "curl":
        assert not any(k.startswith("BLOODMAIL_") for k in os.environ)
        config = sys.stdin.read()
        values = {}
        for line in config.splitlines():
            if " = " in line:
                key, value = line.split(" = ", 1)
                if value.startswith('"'):
                    values.setdefault(key, []).append(json.loads(value))
        url = values["url"][0]
        if url.endswith("/oauth2/v2.0/devicecode"):
            (root / "device-started").touch()
            sys.stdout.write(json.dumps({"device_code":"fake-device", "user_code":"ABCD-1234",
                "verification_uri":"https://microsoft.com/devicelogin", "expires_in":60, "interval":5}) + "\n200")
            return
        if url.endswith("/oauth2/v2.0/token"):
            form = parse_qs(values["data-binary"][0])
            query = json.loads((root / "authorize.json").read_text())
            assert urlsplit(url).path.replace("/token", "/authorize") == (root / "authorize-path").read_text()
            if form["grant_type"] == ["authorization_code"]:
                assert form["code"] == ["fake-code+value"]
                assert form["redirect_uri"] == query["redirect_uri"]
                assert form["scope"] == query["scope"]
                verifier = form["code_verifier"][0]
                challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
                assert query["code_challenge"] == [challenge]
            else:
                assert form["grant_type"] == ["refresh_token"]
                assert form["refresh_token"] == ["fake-refresh"]
            body = {"access_token": "fake-access", "refresh_token": "fake-refresh",
                    "scope": "User.Read" if (root / "missing-scope").exists() else query["scope"][0]}
        elif url == "https://graph.microsoft.com/v1.0/me?$select=mail,userPrincipalName":
            if (root / "cancel-before-save").exists():
                for marker in root.glob("job-*.attempt"):
                    marker.unlink()
            body = {"mail": "other@example.org" if (root / "wrong-account").exists() else "me@example.org"}
        else:
            raise AssertionError(url)
        sys.stdout.write(json.dumps(body) + "\n200")
        return
    raise AssertionError(name)


class BrowserLoginTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for name in ("xdg-open", "curl", "secret-tool", "bloodmail-imap"):
            folder = self.root / ("imap" if name == "bloodmail-imap" else "bin")
            folder.mkdir(exist_ok=True)
            target = folder / name
            shutil.copyfile(__file__, target)
            target.chmod(0o755)
        self.env = {"PATH": str(self.root / "bin") + ":/usr/bin:/bin", "HOME": str(self.root),
                    "BLOODMAIL_ROOT": str(self.root), "BLOODMAIL_DIR": str(self.root),
                    "BLOODMAIL_GRAPH_CLIENT_ID": "12345678-1234-1234-1234-123456789abc",
                    "BLOODMAIL_GRAPH_ACCOUNT": "me@example.org",
                    "BLOODMAIL_OUTLOOK_CLIENT_ID": "12345678-1234-1234-1234-123456789abc",
                    "BLOODMAIL_OUTLOOK_ACCOUNT": "me@example.org"}
        if "LD_LIBRARY_PATH" in os.environ:
            self.env["LD_LIBRARY_PATH"] = os.environ["LD_LIBRARY_PATH"]

    def run_login(self, *args):
        return subprocess.run([str(Path(__file__).resolve().parent / "bloodmail-provider"), *args],
                              env=self.env, text=True, capture_output=True, timeout=25)

    def test_graph_pkce_and_forgery_rejection(self):
        result = self.run_login("graph", "browser-login")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"signedIn": True})
        self.assertEqual((self.root / "keyring").read_text(), "fake-refresh")
        self.assertNotIn("fake-code", result.stderr + result.stdout)
        self.assertNotIn("fake-refresh", result.stderr + result.stdout)
        self.assertEqual(json.loads((self.root / "statuses.json").read_text()),
                         ["HTTP/1.1 400 Bad Request"] * 3 + ["HTTP/1.1 200 OK"])

    def test_denial_and_wrong_identity_do_not_store_tokens(self):
        (self.root / "deny").touch()
        result = self.run_login("graph", "browser-login")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / "keyring").exists())
        (self.root / "deny").unlink()
        (self.root / "wrong-account").touch()
        result = self.run_login("graph", "browser-login")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / "keyring").exists())

    def test_outlook_and_graph_consent_are_separate(self):
        (self.root / "open-fails").touch()
        result = self.run_login("outlook", "browser-login")
        self.assertEqual(result.returncode, 0, result.stderr)
        query = json.loads((self.root / "authorize.json").read_text())
        self.assertIn("IMAP.AccessAsUser.All", query["scope"][0])
        result = self.run_login("outlook", "graph-browser-login")
        self.assertNotEqual(result.returncode, 0)
        self.env["BLOODMAIL_OUTLOOK_WORK"] = "1"
        result = self.run_login("outlook", "graph-browser-login")
        self.assertEqual(result.returncode, 0, result.stderr)
        query = json.loads((self.root / "authorize.json").read_text())
        self.assertIn("graph.microsoft.com/Mail.Send", query["scope"][0])
        self.assertNotIn("IMAP.AccessAsUser.All", query["scope"][0])

    def test_tenant_authority_refresh_and_keyring_isolation(self):
        result = self.run_login("graph", "browser-login")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.env["BLOODMAIL_GRAPH_TENANT"] = "Contoso.OnMicrosoft.com"
        result = self.run_login("graph", "browser-login")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "authorize-path").read_text(),
                         "/contoso.onmicrosoft.com/oauth2/v2.0/authorize")
        self.assertEqual(len(list(self.root.glob("keyring-*"))), 1)
        result = self.run_login("graph", "logout")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "keyring").read_text(), "fake-refresh")
        self.assertEqual(list(self.root.glob("keyring-*")), [])
        self.env["BLOODMAIL_GRAPH_TENANT"] = "evil.example/other"
        (self.root / "authorize.json").unlink()
        result = self.run_login("graph", "browser-login")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / "authorize.json").exists())
        self.env["BLOODMAIL_OUTLOOK_TENANT"] = "contoso.example"
        result = self.run_login("outlook", "browser-login")
        self.assertNotEqual(result.returncode, 0)
        self.env["BLOODMAIL_OUTLOOK_WORK"] = "1"
        result = self.run_login("outlook", "browser-login")
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_login("outlook", "mailboxes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "authorize-path").read_text(), "/contoso.example/oauth2/v2.0/authorize")

    def marker(self):
        path = self.root / "job-1234567890123456789.attempt"
        path.write_text("pending")
        self.env["BLOODMAIL_MS_ATTEMPT"] = str(path)
        return path

    def test_attempt_claim_and_late_cancel(self):
        marker = self.marker()
        result = self.run_login("graph", "browser-login")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(marker.exists())
        (self.root / "keyring").unlink()
        marker = self.marker()
        (self.root / "cancel-before-save").touch()
        result = self.run_login("graph", "browser-login")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(marker.exists())
        self.assertFalse((self.root / "keyring").exists())

    def test_cancel_browser_and_device_waits(self):
        for command, ready in (("browser-login", "authorize.json"), ("login", "device-started")):
            marker = self.marker()
            (self.root / "hold").touch()
            process = subprocess.Popen(
                [str(Path(__file__).resolve().parent / "bloodmail-provider"), "graph", command],
                env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            deadline = time.monotonic() + 8
            while not (self.root / ready).exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(.05)
            self.assertTrue((self.root / ready).exists())
            marker.unlink()
            started = time.monotonic()
            out, err = process.communicate(timeout=3)
            self.assertLess(time.monotonic() - started, 2)
            self.assertNotEqual(process.returncode, 0)
            self.assertFalse((self.root / "keyring").exists())
            self.assertNotIn("fake-refresh", out + err)

    def test_invalid_or_missing_attempt_fails_closed(self):
        marker = self.marker()
        marker.write_text("wrong")
        for command in ("browser-login", "login"):
            result = self.run_login("graph", command)
            self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / "authorize.json").exists())
        self.assertFalse((self.root / "device-started").exists())
        marker.unlink()
        marker.symlink_to(self.root / "other")
        (self.root / "other").write_text("pending")
        result = self.run_login("graph", "browser-login")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(marker.is_symlink())
        self.env["BLOODMAIL_MS_ATTEMPT"] = str(self.root / "other")
        result = self.run_login("graph", "browser-login")
        self.assertNotEqual(result.returncode, 0)

    def test_calendar_consent_uses_separate_scope(self):
        result = self.run_login("graph", "calendar-browser-login")
        self.assertEqual(result.returncode, 0, result.stderr)
        query = json.loads((self.root / "authorize.json").read_text())
        self.assertIn("Calendars.ReadWrite", query["scope"][0])
        self.assertNotIn("Mail.ReadWrite", query["scope"][0])

    def test_slow_callback_is_bounded(self):
        (self.root / "slow").touch()
        result = self.run_login("graph", "browser-login")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_configured_port_can_be_reused(self):
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        (self.root / "oauth-settings.json").write_text(json.dumps({"port": port}))
        for _ in range(2):
            result = self.run_login("graph", "browser-login")
            self.assertEqual(result.returncode, 0, result.stderr)
            query = json.loads((self.root / "authorize.json").read_text())
            self.assertEqual(urlsplit(query["redirect_uri"][0]).port, port)

    def test_missing_permissions_do_not_store_token(self):
        (self.root / "missing-scope").touch()
        for command in (("graph", "browser-login"), ("outlook", "browser-login")):
            result = self.run_login(*command)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((self.root / "keyring").exists())

    def test_occupied_and_invalid_port_fail_before_browser(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            (self.root / "oauth-settings.json").write_text(json.dumps({"port": port}))
            result = self.run_login("graph", "browser-login")
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((self.root / "authorize.json").exists())
        (self.root / "oauth-settings.json").write_text('{"port":1}')
        result = self.run_login("graph", "browser-login")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / "authorize.json").exists())


if __name__ == "__main__":
    if Path(__file__).name in ("xdg-open", "curl", "secret-tool", "bloodmail-imap"):
        if len(sys.argv) > 1 and sys.argv[1] == "--callback":
            callback(sys.argv[2], Path(__file__).resolve().parent.parent)
        else:
            fake_program()
    else:
        unittest.main()
