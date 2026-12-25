import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("carddav", str(Path(__file__).with_name("carddav")))
spec = importlib.util.spec_from_loader(loader.name, loader)
carddav = importlib.util.module_from_spec(spec)
loader.exec_module(carddav)


def multistatus(props, href="/"):
    return (f'<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:carddav">'
            f'<d:response><d:href>{href}</d:href><d:propstat><d:prop>{props}</d:prop>'
            f'<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response></d:multistatus>').encode()


class CarddavTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {"BLOODMAIL_DIR": str(self.base)})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.profile = {"host": "mail.example.org", "user": "me@example.org", "port": "993",
                        "fromAddress": "me@example.org", "credentialId": "a" * 32, "disabled": False}
        self.write_profile()

    def write_profile(self):
        path = self.base / "imap.profile"
        path.write_text(json.dumps(self.profile))
        path.chmod(0o600)

    def test_consent_and_server_change(self):
        fetch = mock.Mock(return_value={
            "enabled": True, "books": [{"name": "Team", "contacts": 1}],
            "contacts": [{"name": "Ada", "email": "ada@example.org"}], "fetchedAt": 123, "error": ""})
        self.assertFalse(carddav.operate("read")["enabled"])
        self.assertFalse(carddav.operate("refresh", "mail.example.org", "me@example.org", fetch)["enabled"])
        self.assertFalse(carddav.operate("find", "elsewhere.example.org", "me@example.org", fetch)["enabled"])
        fetch.assert_not_called()
        result = carddav.operate("find", "mail.example.org", "me@example.org", fetch)
        self.assertTrue(result["enabled"])
        self.assertEqual(carddav.operate("read")["contacts"][0]["email"], "ada@example.org")
        self.profile["host"] = "new.example.org"
        self.write_profile()
        result = carddav.operate("read")
        self.assertFalse(result["enabled"])
        self.assertEqual(result["error"], "contacts_server_changed")
        self.assertEqual(result["contacts"], [])
        self.assertFalse(carddav.operate("refresh", "new.example.org", "me@example.org", fetch)["enabled"])
        self.assertEqual(fetch.call_count, 1)
        self.assertFalse(carddav.operate("read")["enabled"])

    def test_forget_during_fetch_never_restores_snapshot(self):
        began, release = threading.Event(), threading.Event()
        results = []

        def fetch(*_):
            began.set()
            if not release.wait(5):
                raise RuntimeError("test timed out")
            return {"enabled": True, "books": [], "contacts": [{"email": "ada@example.org"}],
                    "fetchedAt": 123, "error": ""}

        worker = threading.Thread(target=lambda: results.append(
            carddav.operate("find", "mail.example.org", "me@example.org", fetch)))
        worker.start()
        self.assertTrue(began.wait(5))
        carddav.operate("forget")
        release.set()
        worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertFalse(results[0]["enabled"])
        self.assertFalse(carddav.operate("read")["enabled"])
        self.assertEqual(carddav.operate("read")["contacts"], [])

    def test_queued_jobs_cannot_reenable_or_refresh_after_forget(self):
        first, second = "imap:" + "a" * 16, "imap:" + "b" * 16
        for account in (first, second):
            path = self.base / (account + ".profile")
            path.write_text(json.dumps(self.profile))
            path.chmod(0o600)
        host, user = "mail.example.org", "me@example.org"
        fetch = mock.Mock(return_value={"enabled": True, "books": [], "contacts": [
            {"email": "ada@example.org"}], "fetchedAt": 123, "error": ""})
        old = carddav.prepare("find", first, host, user)["nonce"]
        other = carddav.prepare("find", second, host, user)["nonce"]
        carddav.operate("forget", account=first)
        self.assertFalse(carddav.operate("find", host, user, fetch, first, old)["enabled"])
        fetch.assert_not_called()
        self.assertTrue(carddav.operate("find", host, user, fetch, second, other)["enabled"])
        refresh = carddav.prepare("refresh", second, host, user)["nonce"]
        carddav.operate("forget", account=second)
        self.assertFalse(carddav.operate("refresh", host, user, fetch, second, refresh)["enabled"])
        self.assertEqual(fetch.call_count, 1)
        newer = carddav.prepare("find", first, host, user)["nonce"]
        carddav.cancel(first, old)
        self.assertFalse(carddav.operate("find", host, user, fetch, first, old)["enabled"])
        self.assertTrue(carddav.operate("find", host, user, fetch, first, newer)["enabled"])
        self.assertFalse(carddav.operate("read", account=second)["enabled"])

    def test_credential_change_and_failed_refresh(self):
        good = {"enabled": True, "books": [], "contacts": [{"name": "Ada", "email": "ada@example.org"}],
                "fetchedAt": 123, "error": ""}
        carddav.operate("find", "mail.example.org", "me@example.org", lambda *_: good)
        failed = carddav.operate("refresh", "mail.example.org", "me@example.org",
                                 lambda *_: carddav.empty("contacts_timeout"))
        self.assertTrue(failed["enabled"])
        self.assertEqual(failed["contacts"][0]["email"], "ada@example.org")
        self.assertEqual(failed["error"], "contacts_timeout")
        self.profile["credentialId"] = "b" * 32
        self.write_profile()
        self.assertFalse(carddav.operate("read")["enabled"])
        self.assertEqual(carddav.operate("read")["contacts"], [])

    def test_named_profiles_isolate_consent_cache_refresh_and_forget(self):
        first, second = "imap:" + "a" * 16, "imap:" + "b" * 16
        for account in (first, second):
            path = self.base / (account + ".profile")
            path.write_text(json.dumps(self.profile))
            path.chmod(0o600)
        self.assertNotEqual(carddav.profile(first)[2], carddav.profile(second)[2])
        self.assertFalse(carddav.operate("read", account=first)["enabled"])
        self.assertFalse(carddav.operate("refresh", "mail.example.org", "me@example.org", account=second)["enabled"])
        def fetch(host, user, binding, account):
            self.assertEqual((host, user, binding), (*carddav.profile(account)[:2], carddav.profile(account)[2]))
            return {"enabled": True, "books": [], "contacts": [{"name": account, "email":
                    "first@example.org" if account == first else "second@example.org"}],
                    "fetchedAt": 123, "error": ""}
        for account in (first, second):
            result = carddav.operate("find", "mail.example.org", "me@example.org", fetch, account)
            self.assertTrue(result["enabled"])
        self.assertEqual(carddav.operate("read", account=first)["contacts"][0]["email"], "first@example.org")
        self.assertEqual(carddav.operate("read", account=second)["contacts"][0]["email"], "second@example.org")
        self.assertFalse(carddav.operate("read")["enabled"])
        carddav.operate("forget", account=first)
        self.assertFalse(carddav.operate("read", account=first)["enabled"])
        self.assertEqual(carddav.operate("refresh", "mail.example.org", "me@example.org", fetch, second)
                         ["contacts"][0]["email"], "second@example.org")
        with self.assertRaises(carddav.Failure):
            carddav.operate("read", account="imap:../../escape")
        with mock.patch.object(carddav.subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, json.dumps(carddav.empty()).encode())
            carddav.fetch_with_keyring("mail.example.org", "me@example.org", carddav.profile(second)[2], second)
            self.assertEqual(run.call_args.args[0][1:3], ["run", second])

    def test_forget_one_profile_during_fetch_preserves_other_profile(self):
        first, second = "imap:" + "a" * 16, "imap:" + "b" * 16
        for account in (first, second):
            path = self.base / (account + ".profile")
            path.write_text(json.dumps(self.profile))
            path.chmod(0o600)
        began, release = threading.Event(), threading.Event()
        def fetch(*_):
            return {"enabled": True, "books": [], "contacts": [{"email": "ada@example.org"}],
                    "fetchedAt": 123, "error": ""}
        carddav.operate("find", "mail.example.org", "me@example.org", fetch, second)
        def slow(*args):
            began.set()
            if not release.wait(5):
                raise RuntimeError("test timed out")
            return fetch(*args)
        results = []
        thread = threading.Thread(target=lambda: results.append(
            carddav.operate("find", "mail.example.org", "me@example.org", slow, first)))
        thread.start()
        self.assertTrue(began.wait(5))
        carddav.operate("forget", account=first)
        release.set()
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertFalse(results[0]["enabled"])
        self.assertFalse(carddav.operate("read", account=first)["enabled"])
        self.assertTrue(carddav.operate("read", account=second)["enabled"])

    def test_unsupported_hosts_and_cross_origin_hrefs(self):
        for host in ("localhost", "x.localhost", "127.0.0.1", "0x7f000001", "::1", "user@host"):
            self.assertFalse(carddav.named_host(host))
        self.profile["fromAddress"] = "me@icloud.com"
        self.write_profile()
        self.assertIsNone(carddav.profile())
        for url in ("https://evil.example/steal", "http://mail.example.org/a",
                    "https://mail.example.org:8443/a", "https://user@mail.example.org/a",
                    "//evil.example/a", "/bad\\path"):
            with self.assertRaises(carddav.Failure):
                carddav.resolve("https://mail.example.org/", url, "https://mail.example.org/")

    def test_vcard_folded_multiple_addresses_and_dedup(self):
        data = ("BEGIN:VCARD\r\nFN:Ada\\, Countess\r\nitem1.EMAIL;TYPE=work:mailto:ada@exam\r\n"
                " ple.org\r\nEMAIL:ada@home.org\r\nEND:VCARD\r\n"
                "BEGIN:VCARD\r\nN:Hopper;Grace;;;\r\nEMAIL:grace@example.org\r\nEND:VCARD")
        self.assertEqual(list(carddav.vcard(data)), [
            {"name": "Ada, Countess", "email": "ada@example.org"},
            {"name": "Ada, Countess", "email": "ada@home.org"},
            {"name": "Grace Hopper", "email": "grace@example.org"}])

    @unittest.skipUnless(shutil.which("openssl"), "openssl is needed for synthetic TLS")
    def test_tls_discovery_and_redirect_refusal(self):
        cert, key = self.base / "cert.pem", self.base / "key.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
                        "-keyout", str(key), "-out", str(cert)], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        calls = []
        redirect = [False]

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_PROPFIND(self):
                calls.append((self.command, self.path, self.headers.get("Authorization"), self.headers.get("Depth")))
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                if redirect[0]:
                    self.send_response(302)
                    self.send_header("Location", "https://other.example/steal")
                    self.end_headers()
                    return
                if self.path == "/.well-known/carddav":
                    body = multistatus("<d:current-user-principal><d:href>/principal</d:href></d:current-user-principal>")
                elif self.path == "/principal":
                    body = multistatus("<c:addressbook-home-set><d:href>/home</d:href></c:addressbook-home-set>")
                elif self.path == "/home":
                    body = multistatus("<d:displayname>Team</d:displayname><d:resourcetype><c:addressbook/>"
                                       "</d:resourcetype>", "/home/team")
                else:
                    self.send_error(404)
                    return
                self.send_response(207)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_REPORT(self):
                calls.append((self.command, self.path, self.headers.get("Authorization"), self.headers.get("Depth")))
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                body = multistatus("<c:address-data>BEGIN:VCARD\nFN:Ada\nEMAIL:ada@example.org\n"
                                   "END:VCARD</c:address-data>")
                self.send_response(207)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            origin = f"https://localhost:{server.server_port}/"
            trust = ssl.create_default_context(cafile=str(cert))
            result = carddav.fetch(carddav.Transport(origin, "test", "dummy", trust))
            self.assertEqual(result["books"], [{"name": "Team", "contacts": 1}])
            self.assertEqual(result["contacts"], [{"name": "Ada", "email": "ada@example.org"}])
            self.assertEqual([c[0] for c in calls], ["PROPFIND", "PROPFIND", "PROPFIND", "REPORT"])
            self.assertTrue(all(c[2] == "Basic dGVzdDpkdW1teQ==" for c in calls))
            self.assertEqual([c[3] for c in calls], ["0", "0", "1", "1"])
            redirect[0] = True
            with self.assertRaises(carddav.Failure) as exc:
                carddav.fetch(carddav.Transport(origin, "test", "dummy", trust))
            self.assertEqual(exc.exception.code, "contacts_origin_refused")
            self.assertEqual(len(calls), 5)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(5)


if __name__ == "__main__":
    unittest.main()
