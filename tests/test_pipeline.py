"""Independent test libraries only. No browser or real network required."""
from contextlib import contextmanager, redirect_stdout, redirect_stderr
import csv
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from reportlab.pdfgen import canvas

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "literature-download" / "scripts"))
import literature as app


def article(path, title="A synthetic paper", pages=4):
    c = canvas.Canvas(str(path))
    for n in range(pages):
        c.drawString(80, 600, title if not n else "test text")
        c.showPage()
    c.save()


class EndToEnd(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "中文目录 -0.25"
        self.run_cli("init")
        self.lib = app.Library(self.root)
        self.file = self.lib.inbox / "input.pdf"
        self.row = dict(id="P01", title="A synthetic paper", doi="10.1234/example", author="Example",
                        year="2020", site="OA", url="", sourcetitle="", parent_key="")
        app.table(self.lib.queue, app.FIELDS, [self.row])

    def run_cli(self, *args):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return app.main(["--library", str(self.root), *args])

    def entries(self):
        with self.lib.index.open(encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))

    def test_preview_apply_audit(self):
        article(self.file)
        self.assertEqual(self.run_cli("sync"), 0)
        self.assertTrue(self.file.exists())
        self.assertEqual(self.entries(), [])
        self.assertEqual(self.run_cli("sync", "--apply"), 0)
        self.assertFalse(self.file.exists())
        r, = self.entries()
        self.assertEqual(r["filename"], "Example_2020_A synthetic paper.pdf")
        self.assertEqual(self.run_cli("audit"), 0)
        self.assertEqual(self.run_cli("zotero"), 0)
        self.assertIn(r["doi"], (self.root / "zotero/zotero_import.ris").read_text("utf8"))
        (self.root / r["filename"]).write_bytes(b"bad")
        self.assertEqual(self.run_cli("audit"), 1)

    def test_ambiguous_version_not_archived(self):
        article(self.file)
        app.table(self.lib.queue, app.FIELDS, [self.row, dict(self.row, id="P02", doi="10.1234/different")])
        self.assertEqual(self.run_cli("sync", "--apply"), 1)
        self.assertEqual(self.entries(), [])
        self.assertTrue(self.file.exists())

    def test_bad_files_preserved(self):
        self.file.write_bytes(b"<html>sign in</html>")
        article(self.lib.inbox / "short.pdf", pages=2)
        article(self.lib.inbox / "unrelated.pdf", "A different paper")
        self.assertEqual(self.run_cli("sync", "--apply"), 1)
        self.assertEqual(len(list(self.lib.inbox.iterdir())), 3)
        self.assertEqual(self.entries(), [])

    def test_occupied_destination_never_clobbered(self):
        article(self.file)
        dst = self.root / app.filename(self.row)
        dst.write_bytes(b"old")
        self.assertEqual(self.run_cli("sync", "--apply"), 1)
        self.assertEqual(dst.read_bytes(), b"old")
        self.assertTrue(self.file.exists())

    def test_index_locked_copy_rolled_back(self):
        article(self.file)
        with patch.object(app, "table", side_effect=PermissionError()):
            self.assertEqual(self.run_cli("sync", "--apply"), 1)
        self.assertTrue(self.file.exists())
        self.assertFalse((self.root / app.filename(self.row)).exists())
        self.assertEqual(self.entries(), [])

    def test_oa_duplicate_and_resume(self):
        def collect(row, dest, email):
            article(dest)
            return dict(self.row, source="OpenAlex")
        doi_file = self.root / "dois.txt"
        doi_file.write_text("https://doi.org/10.1234/EXAMPLE\n10.1234/example\n", encoding="utf8")
        with patch("oa.fetch", side_effect=collect) as fetch:
            for _ in range(2):
                self.assertEqual(self.run_cli("fetch", "--mode", "oa", "--list", str(doi_file)), 0)
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(self.run_cli("sync", "--apply"), 0)
            self.assertEqual(self.run_cli("fetch", "--mode", "oa"), 0)
            self.assertEqual(fetch.call_count, 1)
        self.assertEqual(len(self.entries()), 1)

    def test_browser_limit(self):
        class Blocked:
            calls = 0

            def fetch(self, row, dest):
                self.calls += 1
                raise RuntimeError("请本人核对")

        client = Blocked()

        @contextmanager
        def open_browser(interactive):
            yield client

        rows = [dict(self.row, id=f"P{n}", title=f"Paper title {n}",
                     doi=f"10.1234/{n}", site="知网" if n % 2 else "CNKI") for n in range(12)]
        app.table(self.lib.queue, app.FIELDS, rows)
        with patch("browser_fetch.open_browser", open_browser), patch.object(app, "pause") as wait:
            self.assertEqual(self.run_cli("fetch", "--mode", "browser"), 1)
            self.assertEqual(client.calls, 10)
            self.assertEqual(wait.call_count, 9)

    def test_hash_duplicate_retains_second_input(self):
        article(self.file)
        duplicate = self.lib.inbox / "same.PDF"
        duplicate.write_bytes(self.file.read_bytes())
        self.run_cli("sync", "--apply")
        self.assertEqual(len(self.entries()), 1)
        self.assertTrue(duplicate.exists())

    def test_input_aliases(self):
        self.lib.queue.write_text("编号,原题名,DOI,第一作者,年份\nA,Example Paper,doi:10.1234/P,王,2000\n", encoding="utf8")
        self.assertEqual(app.read_queue(self.lib.queue)[0]["doi"], "10.1234/p")

    def test_target_only_cited_in_abstract(self):
        article(self.file, "Another publication\nAbstract\nA synthetic paper")
        self.assertEqual(self.run_cli("sync", "--apply"), 1)
        self.assertTrue(self.file.exists())
        self.assertFalse(self.entries())
        self.assertFalse(app.matches("A synthetic paper", "Wrong title\nAbstract\nA synthetic paper"))
        self.assertFalse(app.matches("A synthetic paper", "Extended study of a synthetic paper"))
        self.assertFalse(app.matches("A synthetic paper", "Work\n[1] A synthetic paper"))

    def test_title_wrapped_across_lines(self):
        self.assertTrue(app.matches("An article on dynamic systems",
                                    "Journal of Tests\nAn article on dynamic\nsystems\nA. Author\nAbstract"))
        self.assertTrue(app.matches("多行标题与中文空格", "第 2 卷\n多行标题与\n中文 空格\n摘 要"))

    def test_lock_is_exclusive(self):
        with self.lib.locked():
            self.assertEqual(self.run_cli("sync", "--apply"), 2)
        self.assertEqual(self.run_cli("check"), 0)

    def test_wrong_title_and_html_do_not_land(self):
        def serve(row, dest, email):
            article(dest, "Wrong title")
            return self.row
        with patch("oa.fetch", serve):
            self.assertEqual(self.run_cli("fetch", "--mode", "oa"), 1)
        self.assertFalse(list(self.lib.inbox.iterdir()))

    def test_csv_formula_is_text(self):
        self.assertTrue(app.safe("  =2+3").startswith("'"))
        self.assertTrue(app.safe("\t@read").startswith("'"))


if __name__ == "__main__":
    unittest.main()
