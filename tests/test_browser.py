"""订阅通道只使用离线替身，没有浏览器、DNS 或站点访问。"""

import json
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "literature-download" / "scripts"))
import browser_fetch as browser


def addresses(*ips):
    return [(0, 0, 0, "", (ip, 443)) for ip in ips]


class BrowserTests(unittest.TestCase):
    def setUp(self):
        dns = patch.object(browser.socket, "getaddrinfo", return_value=addresses("8.8.8.8"))
        self.dns = dns.start()
        self.addCleanup(dns.stop)
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dest = Path(folder.name) / "download.pdf"
        self.url = "https://example.org/paper"
        self.row = dict(site="测试期刊", title="A small study", url=self.url, doi="")
        self.context = MagicMock()
        self.page = self.context.new_page.return_value
        self.page.url = self.url
        self.page.is_closed.return_value = False
        self.page.title.return_value = self.row["title"]
        self.page.evaluate.return_value = ""
        self.page.goto.return_value.status = 200
        self.page.locator.return_value.all_inner_texts.return_value = []
        self.page.locator.return_value.count.return_value = 0
        self.page.locator.return_value.first.count.return_value = 0
        found = self.page.locator.return_value.filter.return_value
        found.count.return_value = 1
        self.button = found.first
        self.button.get_attribute.return_value = "/download"
        self.button.inner_text.return_value = "Download PDF"
        self.client = browser._Session(self.context, False)
        self.download = MagicMock(url="https://example.org/file", suggested_filename="paper.pdf")
        self.download.save_as.side_effect = lambda name: Path(name).write_bytes(b"%PDF-1.4\n%%EOF")
        self.events = {}
        self.page.on.side_effect = lambda event, handler: self.events.update({event: handler})
        self.button.click.side_effect = lambda **kw: self.events["download"](self.download)

    def test_site_limit_aliases_and_search(self):
        for raw, expected in [("知网", "cnki.net"), ("CNKI", "cnki.net"),
                              ("纬度学术资源在线", "hnlat.com"), ("维度", "hnlat.com"),
                              ("Science Direct", "sciencedirect.com")]:
            row = dict(site=raw, title="示例")
            self.assertEqual(browser.site_key(row), expected)
            self.assertEqual(browser._entry(row)[1], expected)
        self.assertEqual(browser.site_key({"url": "https://kns.cnki.net/a"}), "cnki.net")
        self.assertEqual(browser._entry({"doi": "10.5555/test#a"})[0], "https://doi.org/10.5555/test%23a")
        self.assertRaises(RuntimeError, browser._entry, {"title": "Journal article"})

    def test_refuse_unsafe_urls(self):
        for url in ("http://example.org", "https://127.0.0.1", "https://[::1]/", "file:///tmp",
                    "https://2130706433/", "https://user@example.org/", "https://local/",
                    "https://example.org:9333", "https://lab.local", "javascript:alert(1)"):
            self.assertRaises(RuntimeError, browser._check_url, url)
        self.dns.return_value = addresses("8.8.8.8", "10.20.30.40")
        self.assertRaises(RuntimeError, browser._check_url, self.url)
        self.dns.return_value = addresses("::ffff:127.0.0.1")
        self.assertRaises(RuntimeError, browser._check_url, self.url)

    def test_fake_ip_requires_explicit_opt_in_and_known_host(self):
        self.dns.return_value = addresses("198.18.1.123")
        url = "https://www.cnki.net/"
        with patch.dict(os.environ, {"LITERATURE_FAKE_IP": "0"}):
            self.assertRaises(RuntimeError, browser._check_url, url)
        with patch.dict(os.environ, {"LITERATURE_FAKE_IP": "1"}):
            for host in ("kns.cnki.net", "spis.hnlat.com", "www.sciencedirect.com", "doi.org"):
                self.assertEqual(browser._check_url("https://" + host), host)
            self.assertRaises(RuntimeError, browser._check_url, "https://cnki.net.example.org")
            self.dns.return_value = addresses("10.1.2.3")
            self.assertRaises(RuntimeError, browser._check_url, url)

    def test_cdp_loopback_only(self):
        with patch.object(browser.http.client, "HTTPConnection") as con:
            r = con.return_value.getresponse.return_value
            r.status = 200
            def payload(host):
                return json.dumps(dict(Browser="Chrome/130", webSocketDebuggerUrl=
                                       f"ws://{host}/devtools/browser/abcdef-5555"))
            r.read.return_value = payload("example.org:9333")
            self.assertRaises(ValueError, browser._endpoint)
            r.read.return_value = payload("localhost:9333")
            self.assertTrue(browser._endpoint().startswith("ws://127.0.0.1:9333/"))
            con.assert_called_with("127.0.0.1", 9333, timeout=4)

    def test_receive_only_once_and_no_overwrite(self):
        self.assertEqual(self.client.fetch(self.row, self.dest), "专用浏览器")
        self.assertEqual(self.dest.read_bytes(), b"%PDF-1.4\n%%EOF")
        self.assertRaises(RuntimeError, self.client.fetch, self.row, self.dest)
        self.button.click.assert_called_once()
        self.page.close.assert_called_once()
        self.context.close.assert_not_called()

    def test_wrong_title_or_doi(self):
        self.page.title.return_value = "A small study and a supplement"
        self.assertRaisesRegex(RuntimeError, "题名", self.client.fetch, self.row, self.dest)
        self.button.click.assert_not_called()
        self.page.title.return_value = self.row["title"]
        self.row["doi"] = "10.1234/test"
        meta = self.page.locator.return_value.first
        meta.count.return_value = 1
        meta.get_attribute.return_value = "10.1234/other"
        self.assertFalse(browser._matches(self.page, self.row))

    def test_skip_gates(self):
        for name in ("login", "verify", "blocked", "empty"):
            self.page.evaluate.return_value = name
            with patch("builtins.input", side_effect=AssertionError):
                self.assertRaises(RuntimeError, self.client.fetch, self.row, self.dest)
        self.button.click.assert_not_called()
        self.assertFalse(self.dest.exists())

    def test_manual_verification_once(self):
        page = self.page
        page.evaluate.return_value = "verify"
        session = browser._Session(self.context, True)
        with patch("builtins.input", return_value="") as prompt:
            self.assertRaisesRegex(RuntimeError, "验证", session.fetch, self.row, self.dest)
            prompt.assert_called_once()
        page.close.assert_not_called()
        self.button.click.assert_not_called()

    def test_no_purchase(self):
        self.button.get_attribute.return_value = "/checkout"
        self.assertRaisesRegex(RuntimeError, "购买", self.client.fetch, self.row, self.dest)
        self.button.click.assert_not_called()

    def test_invalid_download(self):
        self.download.suggested_filename = "book.CAJ"
        self.assertRaisesRegex(RuntimeError, "PDF", self.client.fetch, self.row, self.dest)
        self.download.cancel.assert_called_once()
        self.download.suggested_filename = "book.pdf"
        self.download.save_as.side_effect = lambda name: Path(name).write_bytes(b"HTML")
        self.assertRaisesRegex(RuntimeError, "文件头", self.client.fetch, self.row, self.dest)
        self.assertFalse(self.dest.exists())

    def test_reject_non_https_download(self):
        self.download.url = "http://example.org/article.pdf"
        self.assertRaisesRegex(RuntimeError, "HTTPS", self.client.fetch, self.row, self.dest)
        self.download.save_as.assert_not_called()

    def test_keep_pdf_viewer(self):
        self.page.locator.return_value.count.return_value = 1
        self.assertRaisesRegex(RuntimeError, "手动保存", self.client.fetch, self.row, self.dest)
        self.page.close.assert_not_called()

    def test_suppress_driver_errors(self):
        self.page.goto.side_effect = ValueError("https://example.org/private?x=content")
        with self.assertRaises(RuntimeError) as error:
            self.client.fetch(self.row, self.dest)
        self.assertNotIn("private", str(error.exception))
        self.context.unroute.assert_called_once()


if __name__ == "__main__":
    unittest.main()
