"""Resolve exact DOIs and fetch public PDF files without browser credentials."""

from __future__ import annotations

import functools
import html
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import ssl
import time
from urllib.parse import quote, unquote, urlencode, urljoin, urlsplit


PDF_LIMIT = 100 * 1024 * 1024
META_LIMIT = 4 * 1024 * 1024
MAX_REDIRECTS = 5
MAX_CANDIDATES = 3
INTERVAL = 5
# Only these exact host names may use a local TUN's synthetic DNS answers.
_TUN_HOSTS = {
    "api.crossref.org", "api.openalex.org", "api.unpaywall.org",
    "ntrs.nasa.gov", "arxiv.org", "zenodo.org", "pmc.ncbi.nlm.nih.gov",
    "journals.plos.org",
}
_FAKE_IP = ipaddress.ip_network("198.18.0.0/15")
_SECRET = re.compile(
    r"(?i)(?:^|[?&;])(?:access[_-]?token|token|api[_-]?key|key|auth|sig|signature|"
    r"session(?:id)?|password|cookie|x-amz-[^=&]+|x-goog-[^=&]+)="
)


class _Error(RuntimeError):
    """Only fixed diagnostics go into the queue's public-facing logs."""


def _doi(value):
    key = re.sub(r"^(?:doi:\s*|https?://(?:dx\.)?doi\.org/)", "",
                 str(value or "").strip(), flags=re.I).lower()
    if not re.fullmatch(r"10\.\d{4,9}/[^\s?#\\]{1,500}", key):
        raise _Error("DOI 格式有误")
    return key


def _target(url):
    if not isinstance(url, str) or len(url) > 4096 or re.search(r"[\x00-\x20\\\x7f]", url):
        raise _Error("下载地址格式有误")
    p = urlsplit(url)
    host = (p.hostname or "").rstrip(".").encode("idna").decode("ascii").lower()
    if (p.scheme != "https" or p.username is not None or p.port not in (None, 443)
            or "." not in host or not re.fullmatch(r"[a-z0-9.-]+", host)
            or host.endswith((".localhost", ".local", ".internal", ".lan", ".home", ".arpa"))
            or host.split(".")[-1].isdigit()):
        raise _Error("只接受公网 HTTPS 地址，禁止账号信息、内网或非标准端口")
    if _SECRET.search(unquote(p.query)):
        raise _Error("请提供不带认证参数的公开地址")
    if re.search(r"(?i)\.caj$|/(?:login|captcha|purchase|checkout|paywall)(?:[/.]|$)", unquote(p.path)):
        raise _Error("该地址指向验证、付费入口或 CAJ，已跳过")
    path = quote(p.path or "/", safe="/!$&'()*+,;=:@%~-._")
    if p.query:
        path += "?" + quote(p.query, safe="/?!$&'()*+,;=:@%~-._")
    return host, path


def _resolve(host):
    addresses = []
    for *_, sockaddr in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM):
        ip = ipaddress.ip_address(sockaddr[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        tun = (os.getenv("LITERATURE_FAKE_IP") == "1"
               and host in _TUN_HOSTS and ip in _FAKE_IP)
        if not tun and (not ip.is_global or ip.is_multicast or ip.is_reserved):
            raise _Error("域名解析到非公网地址，已停止")
        addresses.append(str(ip))
    if not addresses:
        raise _Error("域名未解析")
    return list(dict.fromkeys(addresses))


class _Connection(http.client.HTTPSConnection):
    def connect(self):
        # Pin the TCP connection to an already checked address. Keep the original
        # hostname for Host, SNI and certificate verification.
        for address in _resolve(self.host):
            try:
                raw = socket.create_connection((address, self.port), timeout=self.timeout)
            except OSError:
                continue
            try:
                self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
            except Exception:
                raw.close()
                raise
            return
        raise _Error("连接失败，检查公网访问或机构网络")


def _get(url, dest=None):
    """Read small JSON responses in memory, stream PDFs to an exclusive new file."""
    limit = META_LIMIT if dest is None else PDF_LIMIT
    accept = "application/json" if dest is None else "application/pdf"
    for _ in range(MAX_REDIRECTS + 1):
        host, path = _target(url)
        conn = _Connection(host, timeout=18, context=ssl.create_default_context())
        try:
            conn.request("GET", path, headers={"User-Agent": "literature-download/1.0",
                                             "Accept": accept, "Accept-Encoding": "identity"})
            with conn.getresponse() as response:
                status = response.status
                if status in (301, 302, 303, 307, 308):
                    target = response.getheader("Location")
                    if not target:
                        raise _Error("重定向未给出目标")
                    url = urljoin(url, target)
                    continue
                if status in (401, 402, 403):
                    raise _Error("服务拒绝访问或需要授权，已跳过")
                if status == 429:
                    raise _Error("站点限流，请稍后重试")
                if status != 200:
                    raise _Error(f"公开资源请求返回 HTTP {status}")
                size = response.getheader("Content-Length")
                if size and int(size) > limit:
                    raise _Error("文件超过大小上限")
                if dest is None:
                    data = response.read(limit + 1)
                    if len(data) > limit:
                        raise _Error("题录响应超过大小上限")
                    return json.loads(data)
                _save_pdf(response, dest, int(size) if size else None)
                return
        finally:
            conn.close()
    raise _Error("重定向次数超限")


def _save_pdf(response, dest, expected):
    head = response.read(5)
    if head != b"%PDF-":
        raise _Error("返回内容不是 PDF，可能需要浏览器验证")
    total = len(head)
    deadline = time.monotonic() + 150
    try:
        out = dest.open("xb")
    except FileExistsError:
        raise _Error("目标文件已存在，未覆盖") from None
    try:
        with out:
            out.write(head)
            while chunk := response.read(65536):
                total += len(chunk)
                if total > PDF_LIMIT:
                    raise _Error("PDF 超过大小上限")
                if time.monotonic() > deadline:
                    raise _Error("PDF 下载超时")
                out.write(chunk)
            if total <= len(head) or (expected is not None and total != expected):
                raise _Error("PDF 下载不完整")
    except BaseException:
        dest.unlink(missing_ok=True)
        raise


def _text(value):
    return html.unescape(re.sub("<[^>]+>", "", str(value or ""))).strip()


def _first(seq):
    return (seq or [None])[0]


@functools.lru_cache(maxsize=128)
def _record(doi, provider, email=""):
    encoded = quote(doi, safe="/")
    if provider == "Crossref":
        data = _get("https://api.crossref.org/works/" + encoded)["message"]
    elif provider == "OpenAlex":
        data = _get("https://api.openalex.org/works/https://doi.org/" + encoded)
    else:
        data = _get("https://api.unpaywall.org/v2/" + encoded + "?" + urlencode({"email": email}))
    if _doi(data.get("DOI") or data.get("doi")) != doi:
        raise _Error("返回题录与请求的 DOI 不符")
    return data


def _metadata(doi):
    try:
        data = _record(doi, "Crossref")
        title = _text(_first(data.get("title")))
        if not title:
            raise _Error("Crossref 缺少题名")
        person = _first(data.get("author")) or {}
        date = data.get("published-print") or data.get("published") or data.get("issued") or {}
        return dict(doi=doi, title=title,
                    author=_text(person.get("family") or person.get("name")),
                    year=_text(_first(_first(date.get("date-parts")))),
                    sourcetitle=_text(_first(data.get("container-title"))))
    except (_Error, OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError):
        data = _record(doi, "OpenAlex")
        person = (_first(data.get("authorships")) or {}).get("author") or {}
        venue = (data.get("primary_location") or {}).get("source") or {}
        return dict(doi=doi, title=_text(data.get("title")), author=_text(person.get("display_name")),
                    year=_text(data.get("publication_year")), sourcetitle=_text(venue.get("display_name")))


def lookup(doi: str) -> dict:
    """Look up one exact DOI. OpenAlex may provide a full name in place of a surname."""
    try:
        meta = _metadata(_doi(doi))
        if not meta["title"]:
            raise _Error("未取得对应题名，请核对 DOI")
        return meta
    except _Error as exc:
        raise RuntimeError(str(exc)) from None
    except Exception:
        raise RuntimeError("公开题录查询失败，请检查 DOI 与网络") from None


def _locations(doi, email):
    providers = ["OpenAlex"]
    if email:
        providers.append("Unpaywall")
    failed = 0
    for provider in providers:
        try:
            data = _record(doi, provider, email if provider == "Unpaywall" else "")
            entries = [data.get("best_oa_location"), *(data.get("locations") or data.get("oa_locations") or [])]
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                if provider == "OpenAlex" and entry.get("is_oa") is not True:
                    continue
                link = entry.get("pdf_url") or entry.get("url_for_pdf")
                if isinstance(link, str) and link.startswith("https://"):
                    yield link, provider
        except (_Error, OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError):
            failed += 1
    if failed == len(providers):
        raise _Error("开放获取地址查询失败，请检查网络或提供公开 PDF 直链")


def fetch(row: dict, dest: Path, email: str = "") -> dict:
    """Save a single public PDF to a fresh path. Caller checks title and page count."""
    try:
        dest = Path(dest)
        if dest.exists():
            raise _Error("目标文件已存在，未覆盖")
        doi = _doi(row["doi"]) if row.get("doi") else ""
        direct = (row.get("url") or "").strip()
        meta = {k: str(row.get(k) or "").strip() for k in ("title", "author", "year", "sourcetitle")}
        meta["doi"] = doi
        if direct:
            _target(direct)
        if doi and not all(meta[k] for k in ("title", "author", "year")):
            try:
                record = lookup(doi)
            except RuntimeError:
                if not meta["title"]:
                    raise _Error("未取得对应题名，请核对 DOI 或手动填写题名") from None
            else:
                for key, value in record.items():
                    meta[key] = meta[key] or value
        if not meta["title"] or not (doi or direct):
            raise _Error("请提供 DOI 或同时给出题名与公开 PDF 直链")
        candidates = [(direct, "官网公开 PDF")] if direct else _locations(doi, email)
        seen = set()
        reason = "未查到公开 PDF 直链，可转专用浏览器或人工补取"
        for url, channel in candidates:
            if len(seen) >= MAX_CANDIDATES:
                break
            if url in seen:
                continue
            if seen:
                time.sleep(INTERVAL)
            seen.add(url)
            try:
                _get(url, dest)
                return dict(meta, source=channel)
            except _Error as exc:
                reason = str(exc)
                if "限流" in reason or "拒绝" in reason or "已存在" in reason:
                    break
            except (ValueError, OSError, http.client.HTTPException):
                reason = "PDF 请求失败，请检查网络与文件目录"
        raise _Error(reason)
    except _Error as exc:
        raise RuntimeError(str(exc)) from None
    except Exception:
        raise RuntimeError("公开文献处理失败，请检查输入及网络") from None
