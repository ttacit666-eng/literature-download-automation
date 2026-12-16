"""将已归档的 PDF 对照 Zotero 的个人库，离线生成待导入的 RIS。"""

from __future__ import annotations

import csv
import json
import re
import unicodedata
from collections import defaultdict
from contextlib import contextmanager
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from tempfile import TemporaryDirectory


def _line(value):
    """保留正文，去掉会开启新 RIS 字段或新行的控制字符。"""
    return " ".join(re.sub(r"[\x00-\x1f]", " ", str(value or "")).split())


def _csv_cell(value):
    text = _line(value)
    return "'" + text if text.startswith(("=", "+", "-", "@")) else text


def _doi(value):
    text = _line(value).casefold()
    return re.sub(r"^(?:doi:\s*|https?://(?:dx\.)?doi\.org/)", "", text)


def _title(value):
    return unicodedata.normalize("NFKC", _line(value)).casefold()


@contextmanager
def _top_items(query, server_id=None):
    """只读本机个人库，不用代理，不跟随重定向。"""
    headers = {"Zotero-API-Version": "3"}
    if server_id:
        headers["Zotero-Server-ID"] = server_id
    client = HTTPConnection("127.0.0.1", 23119, timeout=15)
    try:
        client.request("GET", "/api/users/0/items/top?" + query, headers=headers)
        response = client.getresponse()
        try:
            if response.status == 403:
                raise RuntimeError(
                    "Zotero 本地 API 拒绝读取（HTTP 403）。请在“设置 → 高级”允许本机其他应用与 Zotero 通信。"
                )
            if response.status == 412:
                raise RuntimeError("Zotero 实例已切换，请重新对照。")
            if response.status != 200:
                raise RuntimeError(f"Zotero 本地读取失败（HTTP {response.status}）。")
            if response.getheader("Zotero-API-Version") != "3":
                raise RuntimeError("未检测到 Zotero 本地 API v3，请检查桌面端版本或端口占用。")
            yield response
        finally:
            response.close()
    except (OSError, HTTPException):
        raise RuntimeError("无法读取本机 Zotero。请启动桌面端，等待资料库加载完成后重试。") from None
    finally:
        client.close()


def check_zotero():
    """只检查响应头，顶层记录数包含独立附件和独立笔记。"""
    with _top_items("format=keys&limit=1") as response:
        version = response.getheader("X-Zotero-Version") or ""
        if len(version) > 48 or not re.fullmatch(r"[0-9]+\.[0-9]+[.0-9a-zA-Z+-]*", version):
            version = "未返回"
        total = response.getheader("Total-Results") or ""
        if not re.fullmatch(r"[0-9]{1,16}", total):
            total = "未返回"
        return {"Zotero": version, "本地 API": "v3 可用", "个人库顶层记录": total}


def _read_library():
    """按页读取题录，Zotero 10 起用实例标识防止拼接不同库的结果。"""
    offset, limit = 0, 100
    parents, seen = {}, set()
    version = server_id = total = None
    while True:
        try:
            query = f"format=json&limit={limit}&start={offset}"
            with _top_items(query, server_id) as response:
                current = response.getheader("Last-Modified-Version")
                instance = response.getheader("Zotero-Server-ID")
                if instance is not None and not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", instance):
                    raise ValueError
                count = response.getheader("Total-Results")
                if offset and (instance, current, count) != (server_id, version, total):
                    raise RuntimeError("读取期间 Zotero 库发生变化，请重新对照。")
                server_id, version, total = instance, current, count
                page = json.loads(response.read())
            if not isinstance(page, list):
                raise ValueError
            for item in page:
                data = item["data"]
                key = item.get("key") or data["key"]
                if not re.fullmatch(r"[A-Z0-9]{8}", key) or key in seen:
                    raise ValueError
                seen.add(key)
                if data.get("parentItem") or data["itemType"] in {"attachment", "note", "annotation"}:
                    continue
                parents[key] = (_doi(data.get("DOI")), _title(data.get("title")))
            offset += len(page)
            if total is not None:
                if offset == int(total):
                    return parents
                if not page or offset > int(total):
                    raise ValueError
            elif len(page) < limit:
                return parents
        except (KeyError, AttributeError, TypeError, ValueError):
            raise RuntimeError(
                "未能完整读取 Zotero。请检查桌面端和本地 API 后重试，本次未导出。"
            ) from None


def _resolve(row, parents, by_doi, by_title):
    key = _line(row.get("parent_key")).upper()
    doi = _doi(row.get("doi"))
    title = _title(row.get("title"))
    if doi and not re.fullmatch(r"10\.\d{4,9}/\S+", doi):
        return "待核对", "", "DOI 格式待核"
    if key:
        if not re.fullmatch(r"[A-Z0-9]{8}", key):
            return "待核对", "", "父键格式待核"
        if parents is None:
            return "已有父条目", key, "沿用清单父键，未联网核实"
        if key not in parents:
            return "待核对", "", "原父键未在个人库中找到"
        other_doi, other_title = parents[key]
        if doi and other_doi:
            same = doi == other_doi
        else:
            same = bool(title and title == other_title)
        if not same or (doi and by_doi.get(doi) and key not in by_doi[doi]):
            return "待核对", "", "原父键与题录不符"
        return "已有父条目", key, "已核原父键"

    hits = by_doi.get(doi, [])
    if hits:
        if len(hits) == 1:
            return "已有父条目", hits[0], "唯一 DOI"
        return "待核对", "", "多个父条目具有相同 DOI"
    if not title:
        return "待核对", "", "缺少题名"
    hits = by_title.get(title, [])
    if len(hits) > 1:
        return "待核对", "", "同名父条目不唯一"
    if hits:
        if doi and parents[hits[0]][0]:
            return "待核对", "", "同题名的 DOI 不同"
        return "已有父条目", hits[0], "唯一完整题名"
    return "待导入", "", "仅对照清单" if parents is None else "个人库未找到匹配"


def _pdf(root, name):
    if not name or re.search(r'[\\/:<>"|?*\x00-\x1f]', name):
        return None
    file = root / name
    try:
        if file.suffix.lower() != ".pdf" or file.is_symlink() or not file.is_file():
            return None
        if file.resolve(strict=True).parent != root:
            return None
        with file.open("rb") as stream:
            return file if stream.read(5) == b"%PDF-" else None
    except (OSError, RuntimeError):
        return None


def _ris(entry, pdf):
    # 清单通常只包含第一作者。文献类型不明时用 GEN，留待用户导入后核对。
    kind = _line(entry.get("ris_type")).upper()
    if kind not in {"JOUR", "CPAPER", "THES", "RPRT", "BOOK", "CHAP"}:
        kind = "GEN"
    fields = [
        ("TY", kind), ("TI", entry.get("title")), ("AU", entry.get("author")),
        ("PY", entry.get("year")), ("DO", _doi(entry.get("doi"))),
        ("T2", entry.get("sourcetitle")),
    ]
    lines = [f"{tag}  - {_line(value)}" for tag, value in fields if _line(value)]
    # 路径中可能有连续空格，保留原始文件名。
    lines.extend([f"L1  - {pdf}", "ER  -", ""])
    return "\n".join(lines) + "\n"


def export_zotero(entries: list[dict], library: Path, out_dir: Path, match: bool = False) -> dict:
    """生成对照表和新条目 RIS；已有父键、重复、歧义或缺件的行不导入。"""
    try:
        root = Path(library).resolve(strict=True)
        if not root.is_dir() or re.search(r"[\x00-\x1f]", str(root)):
            raise ValueError
    except (OSError, RuntimeError, ValueError):
        raise RuntimeError("请检查 PDF 归档目录。") from None

    parents = _read_library() if match else None
    by_doi, by_title = defaultdict(list), defaultdict(list)
    for key, (doi, title) in (parents or {}).items():
        if doi:
            by_doi[doi].append(key)
        if title:
            by_title[title].append(key)

    outcomes, export = [], []
    stats = dict.fromkeys(["已有父条目", "待导入", "待核对", "重复"], 0)
    seen_dois, seen_titles, seen_files = set(), set(), set()
    # 对同批含原键的记录优先匹配，防止先遇到无键的重复行而再次导入。
    for index, entry in sorted(enumerate(entries), key=lambda x: not x[1].get("parent_key")):
        title, doi = _title(entry.get("title")), _doi(entry.get("doi"))
        filename = str(entry.get("filename") or "")
        pdf = _pdf(root, filename)
        state, key, reason = _resolve(entry, parents, by_doi, by_title)
        if not pdf:
            state, reason = "待核对", "请检查 PDF 文件名、路径和文件头"
        elif state != "待核对":
            if pdf in seen_files or (doi and doi in seen_dois):
                state, reason = "重复", "本批已处理相同文件或 DOI"
            elif title and title in seen_titles and state == "待导入":
                state, reason = "待核对", "本批题名重复，需核实版本"
            else:
                seen_dois.add(doi)
                seen_titles.add(title)
                seen_files.add(pdf)
        if state == "待导入":
            export.append(_ris(entry, pdf))
        stats[state] += 1
        outcomes.append((index, [entry.get("number"), entry.get("id"), entry.get("title"),
                                 doi, filename, key, state, reason]))

    folder = Path(out_dir)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=folder) as tmp:
            report, ris = Path(tmp) / "zotero_match.csv", Path(tmp) / "zotero_import.ris"
            with report.open("w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(["清单序号", "编号", "题名", "DOI", "文件名", "父键", "状态", "依据"])
                for _, row in sorted(outcomes):
                    writer.writerow([_csv_cell(v) for v in row])
            ris.write_text("".join(export), encoding="utf-8")
            report.replace(folder / report.name)
            ris.replace(folder / ris.name)
    except OSError:
        raise RuntimeError("无法写出 Zotero 对照文件。请检查写入权限并关闭占用文件的程序。") from None
    return {"总数": len(entries), **stats}
