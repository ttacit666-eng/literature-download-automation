"""Local-first literature intake. Only sync --apply archives files."""
from __future__ import annotations

import argparse
import contextlib
import csv
import hashlib
import json
import logging
import os
from pathlib import Path
import random
import re
import sys
import tempfile
import time
import unicodedata as ud
from urllib.parse import unquote, urlsplit

FIELDS = ("id", "site", "title", "doi", "url", "author", "year", "sourcetitle", "parent_key")
INDEX = ("number", "id", "filename", "title", "author", "year", "doi", "sourcetitle",
         "source", "parent_key", "pages", "sha256")
ALIASES = dict(zip(("编号", "站点", "原题名", "DOI", "链接", "第一作者", "年份", "出处", "父键"), FIELDS))
ALIASES.update({"题名": "title", "作者": "author", "URL": "url"})
MAX_BYTES = 100 * 1024 * 1024
DOI_RE = re.compile(r"10\.\d{4,9}/[^\s\x00-\x1f]+", re.I)
logging.getLogger("pypdf").setLevel(logging.ERROR)


def doi(value):
    s = re.sub(r"^(?:doi:\s*|https?://(?:dx\.)?doi\.org/)", "", value.strip(), flags=re.I)
    s = unquote(s).strip().lower()
    if s and (not DOI_RE.fullmatch(s) or len(s) > 256):
        raise ValueError("DOI 格式错误")
    return s


def compact(s):
    return "".join(c for c in ud.normalize("NFKC", s).casefold() if c.isalnum())


def safe(s):
    text = re.sub(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]", " ", str(s)).strip()
    return "'" + text if text.startswith(("=", "+", "-", "@")) else text


def leaf(s):
    return re.sub(r"\s+", " ", re.sub(r'[<>:"/\\|?*\x00-\x1f®]', " ", safe(s))).strip(" .")


def filename(row):
    who, year, title = leaf(row["author"])[:40].strip(), row["year"], leaf(row["title"])
    if not who or not re.fullmatch(r"(?:1[0-9]|20|21)\d\d", year):
        raise ValueError("缺少第一作者或四位年份，请补全队列")
    if not title:
        raise ValueError("缺少题名")
    title = title[:120].rstrip(" .")
    while len(f"{who}_{year}_{title}.pdf".encode()) > 240:
        title = title[:-1].rstrip(" .")
    return f"{who}_{year}_{title}.pdf"


def atomic(path, fn, *, enc="utf-8-sig"):
    with tempfile.NamedTemporaryFile(mode="w", encoding=enc, dir=path.parent,
                                     newline="", delete=False) as fp:
        tmp = Path(fp.name)
        try:
            fn(fp)
            fp.flush()
            os.fsync(fp.fileno())
        except BaseException:
            fp.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def table(path, fields, rows):
    def write(fp):
        writer = csv.DictWriter(fp, fieldnames=fields, quoting=csv.QUOTE_ALL)
        writer.writeheader()
        writer.writerows({k: safe(r.get(k, "")) for k in fields} for r in rows)
    atomic(path, write)


def filehash(path):
    with path.open("rb") as f:
        digest = hashlib.sha256()
        for block in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(block)
        return digest.hexdigest()


def inspect_pdf(path):
    from pypdf import PdfReader
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise ValueError("文件不可用、为链接或超过 100 MiB")
    with path.open("rb") as fp:
        if fp.read(5) != b"%PDF-":
            raise ValueError("缺少 PDF 文件头")
        try:
            reader = PdfReader(fp, strict=False)
            pages = len(reader.pages)
            text = reader.pages[0].extract_text() if pages > 2 else ""
        except Exception:
            raise ValueError("PDF 加密、损坏或无法提取文字") from None
    if pages <= 2:
        raise ValueError("页数不足 3 页，请人工核对短文或摘要")
    if not compact(text):
        raise ValueError("首页无可提取文字，请人工核对扫描件")
    return pages, text, filehash(path)


def matches(title, page):
    token = compact(title)
    if len(token) < 6:
        return False
    # Whole heading lines only. An article may cite the requested paper on page 1.
    headings = []
    stop = re.compile(
        r"^(?:abstract\b|summary\b|key\s*words?\b|[摘]\s*要|关\s*键\s*词|"
        r"(?:\d+\.?\s*|i\.\s*)?(?:introduction\b|引\s*言)|references\b|参考文献|"
        r"citation\s*[:：]|how to cite\b|引用格式|推荐引用|\[\d+\])", re.I
    )
    for raw in page[:2200].splitlines():
        line = ud.normalize("NFKC", raw).strip()
        if not line:
            continue
        if stop.match(line) or len(headings) >= 24:
            break
        part = compact(line)
        if part:
            headings.append(part)
    for i in range(len(headings)):
        candidate = ""
        for part in headings[i:]:
            candidate += part
            if candidate == token:
                return True
            if not token.startswith(candidate):
                break
    return False


def read_queue(path):
    if path.suffix.lower() == ".txt":
        raw = (s.strip() for s in path.read_text(encoding="utf-8-sig").splitlines())
        records = [{"id": f"D{n:04d}", "doi": s} for n, s in
                   enumerate((s for s in raw if s and not s.startswith("#")), 1)]
    else:
        with path.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            cols = [ALIASES.get(k.strip(), k.strip().lower()) for k in (reader.fieldnames or [])]
            if (not cols or set(cols) - set(FIELDS) or len(set(cols)) != len(cols)
                    or not {"doi", "title"}.intersection(cols)):
                raise ValueError("队列表头不合法，请使用 examples/queue.csv 的字段")
            reader.fieldnames = cols
            records = list(reader)
    taken, result = set(), []
    for number, raw in enumerate(records, 1):
        if None in raw:
            raise ValueError(f"第 {number} 条多出字段，请用双引号包住含逗号的题名")
        r = {key: (raw.get(key) or "").strip() for key in FIELDS}
        r["id"] = r["id"] or f"D{number:04d}"
        if not re.fullmatch(r"[\w][\w.-]{0,63}", r["id"]) or r["id"].casefold() in taken:
            raise ValueError(f"第 {number} 条编号重复或格式错误")
        taken.add(r["id"].casefold())
        r["doi"] = doi(r["doi"])
        if not (r["doi"] or r["title"]):
            raise ValueError(f"第 {number} 条至少需要 DOI 或题名")
        if r["url"]:
            u = urlsplit(r["url"])
            if u.scheme != "https" or not u.hostname or u.username or u.password:
                raise ValueError(f"第 {number} 条需要无身份信息的 HTTPS 地址")
        if r["parent_key"] and not re.fullmatch(r"[A-Z0-9]{8}", r["parent_key"]):
            raise ValueError(f"第 {number} 条 Zotero 父键格式错误")
        result.append(r)
    return result


def same(a, b):
    return bool((a.get("doi") and a["doi"] == b.get("doi"))
                or (compact(a["title"]) and compact(a["title"]) == compact(b["title"])
                    and (not a.get("doi") or not b.get("doi"))))


def enrich(row, meta):
    out = row.copy()
    if row.get("title") and meta.get("title") and compact(row["title"]) != compact(meta["title"]):
        raise ValueError("题名与 DOI 元数据不一致，请核对版本")
    for k in ("title", "author", "year", "sourcetitle", "doi", "source"):
        if meta.get(k) and not out.get(k):
            out[k] = str(meta[k]).strip()
    out["doi"] = doi(out["doi"])
    return out


class Library:
    def __init__(self, path):
        self.root = Path(path).expanduser().resolve()
        if self.root.is_relative_to(Path(__file__).resolve().parents[1]):
            raise ValueError("请将资料库放在技能目录以外")
        self.inbox = self.root / "_待入库"
        self.state = self.root / ".literature"
        self.index = self.root / "library.csv"
        self.queue = self.root / "queue.csv"
        self.log = self.root / "results.csv"
        self.receipt = self.state / "intake.json"
        for p in (self.inbox, self.state, self.index, self.queue, self.receipt, self.log):
            if p.is_symlink():
                raise ValueError("资料库控制路径不可使用符号链接")
        self.inbox.mkdir(parents=True, exist_ok=True)
        self.state.mkdir(exist_ok=True)

    @contextlib.contextmanager
    def locked(self):
        lock = self.state / "running.lock"
        try:
            lock.mkdir()
        except FileExistsError:
            raise RuntimeError("资料库正被使用。若上次意外中止，请先确认没有在运行的任务") from None
        try:
            yield
        finally:
            lock.rmdir()

    def load(self):
        if not self.index.exists():
            table(self.index, INDEX, [])
        with self.index.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            if reader.fieldnames != list(INDEX):
                raise ValueError("现有 library.csv 表头不同，未改动，请使用独立目录")
            self.entries = list(reader)
        seen = set()
        for n, r in enumerate(self.entries, 1):
            if r["number"] != str(n) or not r["filename"] or Path(r["filename"]).name != r["filename"]:
                raise ValueError("已有清单的序号或文件名异常，未改动")
            r["doi"] = doi(r["doi"])
            if r["doi"] and r["doi"] in seen:
                raise ValueError("清单中存在重复 DOI，请先检查")
            seen.add(r["doi"])
        self.pending = (json.loads(self.receipt.read_text(encoding="utf-8"))
                        if self.receipt.exists() else {})
        if not isinstance(self.pending, dict):
            raise ValueError("收件记录损坏")

    def save_receipts(self):
        atomic(self.receipt, lambda f: json.dump(self.pending, f, ensure_ascii=False, indent=2),
               enc="utf-8")

    def report(self, row, status, message, name="", number=""):
        record = {"id": row["id"], "status": status, "reason": message,
                  "filename": name, "number": number}
        header = not self.log.exists() or self.log.stat().st_size == 0
        with self.log.open("a", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f, quoting=csv.QUOTE_ALL)
            if header:
                w.writerow(record)
            w.writerow([safe(x) for x in record.values()])
        print(" | ".join(safe(x) for x in record.values()).rstrip(" |"), flush=True)

    def received(self, row):
        for e in self.pending.values():
            if (same(e, row) and Path(e["filename"]).name == e["filename"]
                    and (self.inbox / e["filename"]).is_file()
                    and filehash(self.inbox / e["filename"]) == e["sha256"]):
                return True
        return False

    def stage(self, row, path, source):
        pages, title, digest = inspect_pdf(path)
        if not matches(row["title"], title):
            raise ValueError("首页未匹配题名，请人工核对版本或扫描件")
        if any(r["sha256"] == digest or same(row, r) for r in self.entries):
            raise ValueError("已有相同论文或相同文件")
        name = digest[:20] + ".pdf"
        dest = self.inbox / name
        if dest.exists() or dest.is_symlink():
            raise ValueError("收件目录已有同名文件，请先运行 sync")
        # Never persist an input URL or a browser session identifier.
        receipt = {k: row.get(k, "") for k in FIELDS if k != "url"}
        receipt.update(source=source, sha256=digest, filename=name, pages=str(pages))
        self.pending[digest] = receipt
        self.save_receipts()
        exclusive_copy(path, dest, digest)
        return name


def exclusive_copy(src, dst, expected):
    created = False
    try:
        with src.open("rb") as f, dst.open("xb") as g:
            created = True
            while chunk := f.read(1024 * 1024):
                g.write(chunk)
            g.flush()
            os.fsync(g.fileno())
        if filehash(dst) != expected:
            raise RuntimeError("写入后校验值不同，已保留原件")
    except BaseException:
        if created:
            dst.unlink(missing_ok=True)
        raise


def pause():
    time.sleep(random.uniform(8, 15))


def brief(error):
    message = str(error)
    if isinstance(error, (ValueError, RuntimeError)) and len(message) < 160 and not re.search(
            r"(?i)https?://|cookie=|token=|authorization:|password=", message):
        return message
    return "处理失败，请核对文件、网络或权限（" + type(error).__name__ + "）"


def transfer(lib, rows, args):
    seen = []
    errors, last, run, attempted = 0, "", 0, False
    with contextlib.ExitStack() as stack:
        client = None
        for r in rows:
            if any(same(e, r) for e in seen + lib.entries) or lib.received(r):
                lib.report(r, "跳过", "重复、已收件或已登记")
                continue
            seen.append(r)
            try:
                if args.mode == "browser":
                    from browser_fetch import open_browser, site_key
                    site = site_key(r)
                    if site == last and run >= 10:
                        lib.report(r, "暂缓", "同站本轮已连续尝试 10 篇，请另批续取")
                        errors += 1
                        continue
                    if not client:
                        client = stack.enter_context(open_browser(interactive=args.interactive))
                else:
                    import oa
                    site = "公开来源"
                if attempted:
                    pause()
                attempted = True
                run = run + 1 if last == site else 1
                last = site
                with tempfile.TemporaryDirectory(dir=lib.state) as tmp:
                    pdf = Path(tmp) / "received.pdf"
                    if args.mode == "browser":
                        if not r["title"]:
                            import oa
                            r = enrich(r, oa.lookup(r["doi"]))
                        source = client.fetch(r.copy(), pdf)
                    else:
                        meta = oa.fetch(r.copy(), pdf, email=os.getenv("UNPAYWALL_EMAIL", ""))
                        r = enrich(r, meta)
                        source = meta.get("source") or "OA"
                    if re.search(r"(?i)https?://|\?|token|cookie", source):
                        source = "OA" if args.mode == "oa" else "专用浏览器"
                    name = lib.stage(r, pdf, source)
                    lib.report(r, "已收件", source, name)
            except (RuntimeError, ValueError, OSError, ImportError) as error:
                lib.report(r, "待处理", brief(error))
                errors += 1
                if args.mode == "browser" and client is None:
                    break
    return int(bool(errors))


def sync(lib, queue, apply):
    errors = 0
    simulation = list(lib.entries)
    files = sorted((f for f in lib.inbox.iterdir() if f.suffix.lower() == ".pdf"),
                   key=lambda p: p.name.casefold())
    if not files:
        print("收件目录没有 PDF")
    for f in files:
        row = {"id": f.name}
        try:
            pages, page, key = inspect_pdf(f)
            if any(r["sha256"] == key for r in simulation):
                lib.report(row, "跳过", "内容已登记或与同批文件重复，原件留在收件目录")
                continue
            old = lib.pending.get(key)
            if old:
                row = old.copy()
                candidates = [q for q in queue if same(q, old)]
                if len(candidates) == 1:
                    row = enrich(candidates[0], old)
                    row["parent_key"] = row["parent_key"] or old.get("parent_key", "")
                row["source"] = old["source"]
            else:
                candidates = [q for q in queue if matches(q["title"], page)]
                if len(candidates) != 1:
                    raise ValueError("首页题名未唯一匹配，请核对队列及原件")
                row = dict(candidates[0], source="人工收件")
            if not matches(row["title"], page):
                raise ValueError("首页题名不匹配")
            if any(same(row, e) for e in simulation):
                lib.report(row, "跳过", "同一 DOI 或题名已登记，原件留在收件目录")
                continue
            name = filename(row)
            target = lib.root / name
            if target.exists() or target.is_symlink() or any(
                    name.casefold() == e["filename"].casefold() for e in simulation):
                raise ValueError("目标文件名已占用，请核查版本")
            number = str(len(simulation) + 1)
            entry = {k: str(row.get(k, "")) for k in INDEX}
            entry.update(number=number, filename=name, pages=str(pages), sha256=key)
            if apply:
                exclusive_copy(f, target, key)
                try:
                    table(lib.index, INDEX, simulation + [entry])
                except Exception:
                    target.unlink(missing_ok=True)
                    raise
                simulation.append(entry)
                if filehash(f) == key:
                    f.unlink()
                lib.pending.pop(key, None)
                lib.save_receipts()
                lib.report(row, "已入库", entry["source"], name, number)
            else:
                simulation.append(entry)
                print(f"{row['id']} | 预览 | {f.name} → {name} | {number}")
        except (ValueError, RuntimeError, OSError, ImportError) as exc:
            lib.report(row, "待核", brief(exc), f.name)
            errors += 1
    return int(bool(errors))


def execute(args):
    if args.action == "zotero" and args.check:
        from zotero_export import check_zotero
        print(" | ".join(f"{k} {v}" for k, v in check_zotero().items()))
        return 0
    lib = Library(args.library)
    with lib.locked():
        lib.load()
        if args.action == "init":
            if not lib.queue.exists():
                table(lib.queue, FIELDS, [])
            print("资料库已就绪", lib.root)
            print("待办清单", lib.queue)
            print("人工收件", lib.inbox)
            return 0
        if args.action == "zotero":
            from zotero_export import export_zotero
            dest = lib.root / "zotero"
            if dest.is_symlink():
                raise ValueError("请使用真实的输出目录")
            dest.mkdir(exist_ok=True)
            summary = export_zotero(lib.entries, lib.root, dest, match=args.match)
            print(" | ".join(f"{k} {v}" for k, v in summary.items()), "|", dest)
            return 0
        if args.action == "audit":
            problems = 0
            for r in lib.entries:
                f = lib.root / r["filename"]
                if not f.is_file() or f.is_symlink() or filehash(f) != r["sha256"]:
                    problems += 1
                    print(r["id"], "| 缺失或校验失败 |", r["filename"])
            print(f"登记 {len(lib.entries)} 份，异常 {problems} 份")
            return int(bool(problems))
        path = Path(args.list) if args.list else lib.queue
        queue = [] if args.action == "sync" and not args.list and not path.exists() else read_queue(path)
        if args.action == "sync":
            return sync(lib, queue, args.apply)
        if not queue:
            raise ValueError("队列为空，请先填入论文信息")
        if args.ids:
            missing = set(args.ids) - {r["id"] for r in queue}
            if missing:
                raise ValueError("有指定编号不在队列中")
            queue = [r for r in queue if r["id"] in args.ids]
        if args.action == "fetch":
            return transfer(lib, queue, args)
        seen = []
        for r in queue:
            status = "可处理"
            if any(same(e, r) for e in lib.entries + seen) or lib.received(r):
                status = "重复、已收件或已登记"
            elif not r["doi"] and not r["url"] and not r["site"]:
                status = "人工收件"
            elif not r["title"]:
                status = "需查询 DOI 题录"
            elif not r["author"] or not r["year"]:
                status = "入库前需补作者或年份"
            seen.append(r)
            print(r["id"], "|", status)
        return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="文献下载自动化")
    parser.add_argument("--library", help="独立资料目录，放在技能目录以外。仅 zotero --check 可省略")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("init", help="初始化目录和空表")
    for key, desc in (("check", "离线预检"), ("fetch", "按授权渠道逐篇下载"),
                      ("sync", "预览或归档收件文件")):
        cmd = sub.add_parser(key, help=desc)
        cmd.add_argument("--list", help="UTF-8 CSV 或 DOI 文本，默认读取资料库 queue.csv")
        if key != "sync":
            cmd.add_argument("--ids", nargs="+", help="只处理点名的编号")
        if key == "fetch":
            cmd.add_argument("--mode", choices=("oa", "browser"), required=True)
            cmd.add_argument("--interactive", action="store_true", help="允许在终端等待本人验证")
        if key == "sync":
            cmd.add_argument("--apply", action="store_true", help="归档并登记，成功后移除收件目录里的原件")
    sub.add_parser("audit", help="核对登记文件及 SHA-256")
    zotero = sub.add_parser("zotero", help="检查本地 API 或生成待导入题录和父键对照")
    mode = zotero.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="只读检查桌面端版本、API 和顶层记录数，不写文件")
    mode.add_argument("--match", action="store_true", help="先通过 Zotero 本机 API 只读匹配")
    args = parser.parse_args(argv)
    if not args.library and not (args.action == "zotero" and args.check):
        parser.error("请在子命令前指定 --library 资料目录")
    try:
        return execute(args)
    except (ValueError, RuntimeError, OSError, ImportError, csv.Error) as error:
        print("操作中止 |", brief(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
