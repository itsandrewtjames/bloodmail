#!/usr/bin/env python3
import json
import pathlib
import subprocess
import unittest

APP = pathlib.Path(__file__).resolve().parent.parent / "bloodmail"


class MailtoTests(unittest.TestCase):
    def parse(self, uri):
        return subprocess.run([str(APP), "--parse-mailto", uri], capture_output=True, text=True, timeout=10)

    def test_addresses_subject_and_multiline_utf8_body(self):
        result = self.parse("MAILTO:alice@example.org,bob%2Btag@example.org?"
                            "to=c@example.org&cc=d@example.org&bcc=e@example.org&"
                            "subject=Snow%20%E9%9B%AA%20%2B%20plus&body=Hello%0D%0Aworld%0A")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            "recipient": "alice@example.org, bob+tag@example.org, c@example.org",
            "cc": "d@example.org", "bcc": "e@example.org", "subject": "Snow 雪 + plus",
            "body": "Hello\r\nworld\n",
        })

    def test_empty_draft_and_unknown_headers(self):
        result = self.parse("mailto:?subject=Draft&attach=%2Fetc%2Fpasswd&body=%24%28echo%20no%29")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            "recipient": "", "cc": "", "bcc": "", "subject": "Draft", "body": "$(echo no)",
        })

    def test_rejects_header_injection_and_malformed_links(self):
        for uri in [
            "mailto:a@example.org?subject=Hi%0ABcc%3Aevil@example.org",
            "mailto:a@example.org?cc=b@example.org%0D%0ABcc%3Aevil@example.org",
            "mailto:a@example.org%00", "mailto:a@example.org?body=%FF",
            "mailto:a@example.org?subject=%G0", "mailto:a@example.org?subject=a&subject=b",
            "mailto://evil@example.org", "mailto:a@example.org#fragment",
            "mailto:?body=" + "a" * 8192, "mailto:?%00=1",
            "https://example.org", "mailto:a@example.org?body=%01",
        ]:
            with self.subTest(uri=uri):
                result = self.parse(uri)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
