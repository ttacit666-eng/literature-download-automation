"""Offline OA behavior checks. All HTTP responses and DNS answers are fabricated."""

import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "literature-download" / "scripts"))
import oa


DOI = "10.1234/synthetic"
ROW = {"doi": DOI, "title": "Example Paper", "author": "Example", "year": "2023"}
URL = "https://papers.example/sample.pdf"
PDF = b"%PDF-1.7\nfixture\n%%EOF\n"


class Reply(io.BytesIO):
    def __init__(self, body=PDF, status=200, **headers):
        super().__init__(body if isinstance(body, bytes) else json.dumps(body).encode())
        self.status = status
        self.headers = headers

    def getheader(self, name):
        return self.headers.get(name)


class TestOA(unittest.TestCase):
    def setUp(self):
        oa._record.cache_clear()
        self.addCleanup(oa._record.cache_clear)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dest = Path(temp.name) / "staged.pdf"
        request = patch.object(oa._Connection, "request")
        receive = patch.object(oa._Connection, "getresponse")
        self.request = request.start()
        self.receive = receive.start()
        self.addCleanup(request.stop)
        self.addCleanup(receive.stop)

    def test_doi_only_download_checks_source_and_extracts_fields(self):
        self.receive.side_effect = [
            Reply({"message": {
                "DOI": DOI.upper(), "title": ["A &amp; B"], "container-title": ["Test Journal"],
                "published": {"date-parts": [[2024]]}, "author": [{"family": "Doe"}],
            }}),
            Reply({"doi": "https://doi.org/" + DOI, "locations": [
                {"is_oa": False, "pdf_url": "https://papers.example/private.pdf"},
                {"is_oa": True, "pdf_url": URL},
            ]}),
            Reply(),
        ]
        result = oa.fetch({"doi": "doi: " + DOI}, self.dest)
        self.assertEqual(result, {"title": "A & B", "author": "Doe", "sourcetitle": "Test Journal",
                                  "year": "2024", "doi": DOI, "source": "OpenAlex"})
        self.assertEqual(self.dest.read_bytes(), PDF)
        self.assertEqual(self.request.call_count, 3)
        self.assertEqual(self.request.call_args.args[1], "/sample.pdf")

    def test_openalex_bibliography_fallback(self):
        self.receive.side_effect = [
            Reply(status=404),
            Reply({"doi": DOI, "publication_year": 2025, "title": "A study",
                   "authorships": [{"author": {"display_name": "Jane Doe"}}]}),
        ]
        record = oa.lookup(DOI)
        self.assertEqual(record["author"], "Jane Doe")
        self.assertEqual(record["year"], "2025")

    def test_reject_other_doi_even_with_pdf_link(self):
        self.receive.return_value = Reply({"doi": "10.1234/other",
                                           "locations": [{"is_oa": True, "pdf_url": URL}]})
        with self.assertRaises(RuntimeError):
            oa.fetch(ROW, self.dest)
        self.assertEqual(self.request.call_count, 1)
        self.assertFalse(self.dest.exists())

    @patch("oa.time.sleep")
    def test_unpaywall_fallback_skips_duplicates_and_waits(self, delay):
        self.receive.side_effect = [
            Reply({"doi": DOI, "best_oa_location": {"is_oa": True, "pdf_url": URL}}),
            Reply(b"<html>Not a paper</html>"),
            Reply({"doi": DOI, "oa_locations": [
                {"url_for_pdf": URL}, {"url_for_pdf": "https://archive.example/paper.pdf"},
            ]}),
            Reply(),
        ]
        result = oa.fetch(ROW, self.dest, email="reader@example.org")
        self.assertEqual(result["source"], "Unpaywall")
        self.assertEqual(delay.call_count, 1)
        self.assertGreaterEqual(delay.call_args.args[0], 5)
        self.assertNotIn("reader", self.request.call_args.args[1])

    def test_access_failure_stops_new_attempts_and_redacts_diagnostics(self):
        self.receive.side_effect = [Reply({"doi": DOI, "locations": [
            {"is_oa": True, "pdf_url": URL},
            {"is_oa": True, "pdf_url": URL + "?alt=1"},
        ]}), Reply(status=403)]
        with self.assertRaisesRegex(RuntimeError, "拒绝"):
            oa.fetch(ROW, self.dest)
        self.assertEqual(self.request.call_count, 2)
        self.assertFalse(self.dest.exists())

    def test_invalid_or_signed_url_is_not_contacted_or_logged(self):
        for url in ["https://127.0.0.1/paper.pdf", "https://[::1]/", "http://papers.example/",
                    "https://bad.example:9000/", "https://private.example.local/",
                    "https://private.example/login", URL + "?X-Amz-Signature=hidden",
                    "https://hidden@papers.example/", URL + ".caj"]:
            with self.subTest(url=url), self.assertRaises(RuntimeError) as ctx:
                oa.fetch({"url": url, "title": ROW["title"]}, self.dest)
            self.assertNotIn("hidden", str(ctx.exception))
        self.request.assert_not_called()

    def test_missing_crossref_title_retries_same_doi_on_openalex(self):
        self.receive.side_effect = [
            Reply({"message": {"DOI": DOI, "title": []}}),
            Reply({"doi": DOI, "title": "A study"}),
        ]
        self.assertEqual(oa.lookup(DOI)["title"], "A study")

    def test_sensitive_request_error_not_exposed(self):
        self.receive.side_effect = OSError("private query value")
        with self.assertRaises(RuntimeError) as ctx:
            oa.fetch(ROW, self.dest, email="reader@example.org")
        self.assertNotIn("private query", str(ctx.exception))
        self.assertNotIn("reader", str(ctx.exception))

    def test_no_redirect_to_local_service(self):
        self.receive.return_value = Reply(status=302, Location="https://localhost/admin")
        with self.assertRaises(RuntimeError):
            oa.fetch({"title": "Example", "url": URL}, self.dest)
        self.assertEqual(self.request.call_count, 1)

    @patch("oa.socket.getaddrinfo")
    def test_dns_and_opt_in_tun_scope(self, resolve):
        for addr in ("127.0.0.1", "10.1.1.1", "169.254.1.2", "::1", "::ffff:192.168.0.1", "fc00::1"):
            resolve.return_value = [(None, (addr, 443))]
            with self.subTest(addr=addr), self.assertRaises(RuntimeError):
                oa._resolve("arxiv.org")
        resolve.return_value = [(None, ("198.18.0.8", 443))]
        with patch.dict(os.environ, {"LITERATURE_FAKE_IP": "0"}), self.assertRaises(RuntimeError):
            oa._resolve("arxiv.org")
        with patch.dict(os.environ, {"LITERATURE_FAKE_IP": "1"}):
            self.assertEqual(oa._resolve("arxiv.org"), ["198.18.0.8"])
            with self.assertRaises(RuntimeError):
                oa._resolve("unknown.example")

    def test_truncated_oversized_and_html_responses_leave_no_file(self):
        for response in [Reply(**{"Content-Length": "31"}), Reply(b"%PDF-" + b"x"*64),
                         Reply(b"<html>"), Reply(b"%PDF-")]:
            with self.subTest(response=response), patch.object(oa, "PDF_LIMIT", 32):
                self.receive.return_value = response
                with self.assertRaises(RuntimeError):
                    oa.fetch({"title": "Paper", "url": URL}, self.dest)
                self.assertFalse(self.dest.exists())

    def test_existing_file_preserved(self):
        self.dest.write_bytes(b"original")
        with self.assertRaises(RuntimeError):
            oa.fetch({"title": "Paper", "url": URL}, self.dest)
        self.assertEqual(self.dest.read_bytes(), b"original")
        self.request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
