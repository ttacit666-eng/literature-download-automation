"""纯离线测试。所有 Zotero 应答由内存中的 HTTP 替身提供。"""

import csv
import json
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "literature-download" / "scripts"))
import literature
import zotero_export as z


def item(key="A2BC34XY", title="Example", doi="10.1234/test", kind="journalArticle"):
    return {"key": key, "data": {"DOI": doi, "title": title, "itemType": kind}}


def page(items, total=None, version="1", status=200, desktop="7.0.32", api="3", instance=None):
    response = MagicMock(status=status)
    response.read.return_value = json.dumps(items).encode("utf-8")
    headers = {"Last-Modified-Version": version, "Total-Results": total,
               "X-Zotero-Version": desktop, "Zotero-API-Version": api,
               "Zotero-Schema-Version": "999", "Zotero-Server-ID": instance}
    response.getheader.side_effect = headers.get
    return response


class ZoteroExportTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / "results"
        self.stub = patch.object(z, "HTTPConnection")
        self.client = self.stub.start()
        self.addCleanup(self.stub.stop)
        self.client.side_effect = AssertionError("离线模式不能发出 HTTP 请求")

    def online(self, *responses):
        self.client.side_effect = None
        self.client.return_value.getresponse.side_effect = responses

    def row(self, number=1, **edits):
        filename = f"中文  文献 {number}.pdf"
        (self.root / filename).write_bytes(b"%PDF-1.7")
        result = dict(number=str(number), id=f"ID{number}", author="李", title="Example",
                      doi="https://doi.org/10.1234/Test", filename=filename, year="2022")
        result.update(edits)
        return result

    def report(self):
        with (self.out / "zotero_match.csv").open(encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))

    def ris(self):
        return (self.out / "zotero_import.ris").read_text(encoding="utf-8")

    def test_check_reads_only_headers_and_skips_library_and_files(self):
        for version, count in [("7.0.32", "0"), ("8.0.2", "7"), ("10.0.10", "122")]:
            response = page([item()], count, desktop=version, instance="unprinted")
            self.online(response)
            output = StringIO()
            with redirect_stdout(output), patch.object(literature, "Library") as library:
                self.assertEqual(literature.main(["zotero", "--check"]), 0)
            self.assertEqual(output.getvalue().strip(),
                             f"Zotero {version} | 本地 API v3 可用 | 个人库顶层记录 {count}")
            library.assert_not_called()
            response.read.assert_not_called()
            response.close.assert_called_once()
            self.client.assert_called_with("127.0.0.1", 23119, timeout=15)
            self.client.return_value.request.assert_called_with(
                "GET", "/api/users/0/items/top?format=keys&limit=1", headers={"Zotero-API-Version": "3"})

    def test_check_refuses_misleading_or_missing_version_and_private_responses(self):
        self.online(page([], "bad\nheader", desktop=None))
        result = z.check_zotero()
        self.assertEqual(result["Zotero"], "未返回")
        self.assertEqual(result["个人库顶层记录"], "未返回")
        for reply, msg in [(page([], status=403), "设置"), (page([], status=302), "302"),
                           (page([], api=None), "v3"), (page([], api="4"), "v3"),
                           (ConnectionRefusedError("private"), "启动桌面端")]:
            self.online(reply)
            error = StringIO()
            with redirect_stderr(error):
                self.assertEqual(literature.main(["--library", str(self.out), "zotero", "--check"]), 2)
            self.assertIn(msg, error.getvalue())
            self.assertNotIn("private", error.getvalue())
            self.assertFalse(self.out.exists())

    def test_check_and_match_are_exclusive_and_export_still_requires_library(self):
        for argv in [["zotero", "--match", "--check"], ["zotero"], ["zotero", "--match"], ["init"]]:
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                literature.main(argv)
        self.client.assert_not_called()

    def test_offline_files_and_dedup(self):
        entries = [self.row(title="论文", sourcetitle="刊名"), self.row(2, doi="doi:10.1234/test"),
                   self.row(3, doi="", title="Other", parent_key="PT32EFNH")]
        result = z.export_zotero(entries, self.root, self.out)
        self.client.assert_not_called()
        self.assertEqual(result, {"总数": 3, "待核对": 0, "待导入": 1, "重复": 1, "已有父条目": 1})
        self.assertEqual(self.report()[2]["父键"], "PT32EFNH")
        self.assertEqual(self.ris().count("ER  -"), 1)
        self.assertIn("TI  - 论文", self.ris())
        self.assertIn("DO  - 10.1234/test", self.ris())
        self.assertIn("T2  - 刊名", self.ris())
        self.assertIn("L1  - " + str((self.root / entries[0]["filename"]).resolve()), self.ris())
        self.assertIn("中文  文献", self.ris())
        z.export_zotero([], self.root, self.out)
        self.assertEqual(self.ris(), "")

    def test_prefer_existing_parent_from_later_input(self):
        result = z.export_zotero([self.row(), self.row(2, parent_key="A2BC34XY")], self.root, self.out)
        self.assertEqual(result["待导入"], 0)
        self.assertEqual([r["状态"] for r in self.report()], ["重复", "已有父条目"])

    def test_local_api_matches_only_bibliographic_items(self):
        self.online(page([item(kind="attachment"), item("HA235678")], "3"),
                    page([item("HT555555", "同名 标题", "")], "3"))
        entries = [self.row(), self.row(2, doi="", title="同名  标题"), self.row(3, title="未知", doi="")]
        result = z.export_zotero(entries, self.root, self.out, match=True)
        self.assertEqual(result["已有父条目"], 2)
        self.assertEqual([r["父键"] for r in self.report()], ["HA235678", "HT555555", ""])
        self.assertIn("TI  - 未知", self.ris())
        self.assertEqual(self.client.call_args.args, ("127.0.0.1", 23119))
        calls = self.client.return_value.request.call_args_list
        self.assertEqual([c.args[0] for c in calls], ["GET", "GET"])
        self.assertTrue(calls[0].args[1].startswith("/api/users/0/items/top?"))
        self.assertTrue(calls[-1].args[1].endswith("start=2"))
        self.assertNotIn("Zotero-Server-ID", calls[-1].kwargs["headers"])

    def test_zotero_10_pagination_pins_instance_in_memory(self):
        settings = dict(desktop="10.0.10", instance="unit-test_1")
        self.online(page([item()], "2", **settings), page([item("ABC23456", doi="")], "2", **settings))
        results = z.export_zotero([self.row()], self.root, self.out, match=True)
        self.assertEqual(results["已有父条目"], 1)
        first, second = self.client.return_value.request.call_args_list
        self.assertNotIn("Zotero-Server-ID", first.kwargs["headers"])
        self.assertEqual(second.kwargs["headers"]["Zotero-Server-ID"], "unit-test_1")
        self.assertNotIn("unit-test_1", str(self.report()) + self.ris())

    def test_instance_or_count_change_during_pagination_aborts_match(self):
        for last in [page([], status=412), page([item("ABC23456")], "2", instance="new"),
                     page([item("ABC23456")], "2"), page([item("ABC23456")], "3", instance="old")]:
            self.online(page([item()], "2", instance="old"), last)
            with self.assertRaises(RuntimeError):
                z.export_zotero([self.row()], self.root, self.out, match=True)
            self.assertFalse(self.out.exists())

    def test_ambiguous_and_conflicting_records_need_review(self):
        self.online(page([item(), item("H234AAAA"), item("H234BBBB", "另一篇", "10.1234/other")]))
        entries = [self.row(), self.row(2, doi=""), self.row(3, parent_key="INVALID1"),
                   self.row(4, title="另一篇", doi="10.1234/not-same"),
                   self.row(5, title="另一篇", doi="10.1234/different", parent_key="H234BBBB")]
        result = z.export_zotero(entries, self.root, self.out, match=True)
        self.assertEqual(result["待核对"], len(entries))
        self.assertEqual(self.ris(), "")

    def test_stale_or_unsafe_files_and_ris_injection(self):
        entries = [self.row(filename="../a.pdf"), self.row(2, filename="A:\\private.pdf"),
                   self.row(3, filename="no-file.pdf"), self.row(4),
                   self.row(5, id="=SUM(1,2)", title="Example\nER  -\nTY  - THES")]
        (self.root / entries[3]["filename"]).write_text("<html/>", encoding="utf-8")
        result = z.export_zotero(entries, self.root, self.out)
        self.assertEqual(result["待核对"], 4)
        self.assertEqual(self.report()[-1]["编号"], "'=SUM(1,2)")
        self.assertNotIn("\nTY  - THES", self.ris())
        self.assertNotIn("private.pdf", self.ris())

    def test_partial_library_or_redirect_does_not_replace_earlier_outputs(self):
        entries = [self.row()]
        z.export_zotero(entries, self.root, self.out)
        before = self.ris()
        for replies in [[page([], status=302)], [page([], status=403)], [page([], "5")],
                        [page([item()], "2"), page([item("ABC23456")], "2", "2")]]:
            self.online(*replies)
            with self.assertRaises(RuntimeError):
                z.export_zotero(entries, self.root, self.out, match=True)
            self.assertEqual(before, self.ris())


if __name__ == "__main__":
    unittest.main()
