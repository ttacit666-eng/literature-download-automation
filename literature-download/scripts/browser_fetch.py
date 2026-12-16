"""通过用户手动启动的本机专用窗口，按题名或 DOI 收取 PDF。"""

from __future__ import annotations

import http.client
import ipaddress
import json
import os
import re
import shutil
import socket
import tempfile
import unicodedata
from contextlib import contextmanager, suppress
from pathlib import Path
from urllib.parse import quote, unquote, urljoin, urlsplit


_SITES = {
    "cnki.net": ("cnki", "知网", "中国知网"),
    "hnlat.com": ("纬度", "维度", "纬度学术", "维度学术", "hnlat", "spis",
                  "纬度学术资源在线", "维度学术资源在线", "纬度学术在线", "维度学术在线"),
    "sciencedirect.com": ("sciencedirect", "elsevier", "爱思唯尔"),
}
_PDF = re.compile(
    r"^\s*(?:PDF(?:\s*(?:全文|下载|Download))?|下载\s*PDF|查看\s*PDF|"
    r"(?:View|Open|Download)\s+(?:(?:article|chapter|conference paper|full[- ]?text)\s+)?PDF)"
    r"(?:\s*[（(]\s*[\d.,]+\s*[KMGT]?B\s*[)）])?\s*$", re.I
)
_REFUSE = re.compile(r"购买|充值|支付|付费|\.caj(?:$|\?)|/checkout|/purchase|/buy\b", re.I)
_BAD_LINK = "只接受使用标准端口的公网 HTTPS 文章链接"
_LOGIN = "请在专用窗口登录"
_VERIFY = "请在专用窗口完成验证"
_MANUAL = "已打开 PDF 阅读器，请手动保存到收件目录"
_BLOCK = "站点提示权限或购买限制，已跳过"
_GATE_JS = r"""() => {
    const shown = el => !!el.getClientRects().length &&
        getComputedStyle(el).visibility !== 'hidden';
    const dialog = [...document.querySelectorAll('[role="dialog"],.modal,.verifybox,.popup')]
        .filter(shown).map(el => el.innerText).join(' ');
    const text = (document.body?.innerText || '').slice(0, 48000);
    const focus = document.title + ' ' + dialog + ' ' + (text.length < 850 ? text : '');
    if (/余额不足|无权下载|请购买|支付金额|需付费|购买全文|付费下载|无访问权限|机构未订购|未获授权|访问被拒绝|仅提供CAJ|no access to this|access denied|buy (this |the )?(chapter|article)|purchase (access|this article|the article)|preview of subscription/i.test(text)) return 'blocked';
    if (/安全验证|安全校验|请完成验证|拖动滑块|滑动验证|请拖动|验证码|人机验证|访问异常|verify you are human|just a moment|captcha challenge/i.test(focus)
        || [...document.querySelectorAll('iframe[src*="captcha"],[id*="captcha"],[class*="captcha"]')].some(shown)) return 'verify';
    if (/登录失效|登录已过期|请重新登录|请先登[录陆]|登录后下载|请登录后|须登录|sign in to (access|download)/i.test(text)
        || /登录|sign in|log in/i.test(document.title+' '+dialog)) return 'login';
    if (/没有找到相关|未检索到|未找到相关|暂无检索结果/.test(text)) return 'empty';
    return '';
}"""


def _norm(s):
    return "".join(c for c in unicodedata.normalize("NFKC", s).casefold() if c.isalnum())


def _platform(host):
    return next((key for key in _SITES if host == key or host.endswith("." + key)), host)


def site_key(row: dict) -> str:
    """合并常用站点的别名。仅有 DOI 时使用解析入口计数。"""
    try:
        host = (urlsplit(row.get("url", "")).hostname or "").lower().rstrip(".")
    except ValueError:
        return "unknown"
    if host and host not in ("doi.org", "dx.doi.org"):
        return _platform(host.removeprefix("www."))
    site = "".join(row.get("site", "").lower().split())
    return next((k for k, names in _SITES.items()
                 if site in names or _platform(site) == k), "doi.org")


_FAKE_RANGE = ipaddress.ip_network("198.18.0.0/15")


def _trusted_fake(host, ip):
    # 只对明确启用本机 TUN 合成地址的受信站点生效，默认仍拒绝所有非公网目标。
    return (os.environ.get("LITERATURE_FAKE_IP") == "1" and ip in _FAKE_RANGE
            and (_platform(host) in _SITES or host in ("doi.org", "dx.doi.org")))


def _check_url(url):
    """拒绝非标准端口、带用户信息的链接、字面 IP 和解析到非公网的站点。"""
    if not isinstance(url, str) or re.search(r'[\s\\\x00-\x1f\x7f]', url):
        raise RuntimeError(_BAD_LINK)
    try:
        p = urlsplit(url)
        host = (p.hostname or "").rstrip(".").encode("idna").decode()
        if (p.scheme != "https" or p.port not in (None, 443) or p.username is not None
                or not re.fullmatch(r"(?:[\w-]+\.)+[a-z][a-z0-9-]*", host, re.ASCII)
                or host.endswith((".localhost", ".local", ".internal", ".home.arpa"))):
            raise ValueError
        addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        if not addresses:
            raise ValueError
        for addr in addresses:
            ip = ipaddress.ip_address(addr[4][0])
            ip = getattr(ip, "ipv4_mapped", None) or ip
            if _trusted_fake(host, ip):
                continue
            if not ip.is_global or ip.is_multicast or ip.is_reserved:
                raise ValueError
        return host
    except (ValueError, UnicodeError, OSError):
        raise RuntimeError(_BAD_LINK) from None


def _endpoint():
    # 启动参数固定为回环地址。对返回的 WebSocket 地址再次限域，不跟随 HTTP 跳转。
    conn = http.client.HTTPConnection("127.0.0.1", 9333, timeout=4)
    try:
        conn.request("GET", "/json/version")
        r = conn.getresponse()
        if r.status != 200:
            raise ValueError
        data = json.loads(r.read(16384))
        ws = data["webSocketDebuggerUrl"]
        if (not re.fullmatch(r"ws://(?:127\.0\.0\.1|localhost|\[::1\]):9333/devtools/browser/[\da-fA-F-]+", ws)
                or not re.match(r"^(Chrome|Edg)/", data["Browser"])):
            raise ValueError
        return "ws://127.0.0.1:9333" + urlsplit(ws).path
    finally:
        conn.close()


def _entry(row):
    title, doi, url = (row.get(k, "").strip() for k in ("title", "doi", "url"))
    site = site_key(row)
    if not (title or doi):
        raise RuntimeError("请提供题名或 DOI")
    if url:
        return url, ""
    if title:
        if site == "cnki.net":
            return "https://kns.cnki.net/kns8s/defaultresult/index?kw=" + quote(title, safe=""), site
        if site == "hnlat.com":
            return "https://spis.hnlat.com/", site
        if site == "sciencedirect.com" and not doi:
            return "https://www.sciencedirect.com/search?qs=" + quote(title, safe=""), site
    if not re.fullmatch(r"10\.\d{4,9}/\S+", doi):
        raise RuntimeError("请提供文章详情页或完整 DOI")
    return "https://doi.org/" + quote(doi, safe="/._-()"), ""


def _matches(page, row):
    title = _norm(row.get("title", ""))
    doi = row.get("doi", "").strip().casefold()
    if doi:
        path = unquote(urlsplit(page.url).path).casefold().rstrip("/")
        if path.endswith("/" + doi):
            return True
        meta = page.locator('meta[name="citation_doi" i]').first
        if meta.count():
            value = (meta.get_attribute("content") or "").strip().casefold()
            return value.removeprefix("https://doi.org/") == doi
    if not title:
        return False
    headings = page.locator("h1:visible,h2:visible,.title:visible").all_inner_texts()
    meta = page.locator('meta[name="citation_title" i]').first
    if meta.count():
        headings.append(meta.get_attribute("content") or "")
    headings.extend(re.split(r"\s+(?:[-|–—]|::)\s+", page.title(), maxsplit=1)[:1])
    return any(title == _norm(t) for t in headings)


class _Article:
    """跟踪本次新标签和由它直接打开的弹窗。用户原有标签不参与检索。"""

    def __init__(self, context, interactive):
        self.context, self.interactive = context, interactive
        self.pages, self.events, self.keep = [], [], set()
        self.prompted = False
        self.blocked = False

    def _watch(self, page):
        self.pages.append(page)
        page.on("popup", self._watch)
        page.on("download", self.events.append)

    def _route(self, route):
        # 专用窗口处理队列时暂时检查文档导航。浏览器自身的重定向另核最终页面。
        req = route.request
        if req.is_navigation_request():
            try:
                _check_url(req.url)
            except RuntimeError:
                self.blocked = True
                route.abort()
                return
        route.fallback()

    def _current(self):
        if self.blocked:
            raise RuntimeError(_BAD_LINK)
        for p in reversed(self.pages):
            if not p.is_closed():
                return p
        raise RuntimeError("文章标签页已关闭")

    def _gate(self, page):
        if self.blocked:
            raise RuntimeError(_BAD_LINK)
        _check_url(page.url)
        state = page.evaluate(_GATE_JS)
        if state == "blocked":
            raise RuntimeError(_BLOCK)
        if state == "empty":
            raise RuntimeError("站点没有匹配结果")
        if state not in ("verify", "login"):
            return
        self.keep.add(page)
        message = _LOGIN if state == "login" else _VERIFY
        if self.prompted or not self.interactive:
            raise RuntimeError(message + "，完成后按编号重试")
        self.prompted = True
        page.bring_to_front()
        try:
            if input(message + "，完成后按回车，输入 s 后回车跳过。").strip():
                raise RuntimeError("本篇暂缓")
        except EOFError:
            raise RuntimeError(message + "，完成后按编号重试") from None
        page.wait_for_timeout(1200)
        self._gate(page)
        self.keep.discard(page)

    def _click(self, page, item):
        self._gate(page)
        href = (item.get_attribute("href") or "").strip()
        if _REFUSE.search(unquote(href)) or _REFUSE.search(item.inner_text()):
            raise RuntimeError(_BLOCK)
        # 页面自己的脚本按钮由页面处理，绝不求值传入的脚本或 href。
        if href and not href.lower().startswith("javascript:"):
            _check_url(urljoin(page.url, href))
        item.click(timeout=8000, no_wait_after=True)
        page.wait_for_timeout(1600)

    def _search(self, page, site, title):
        if site == "hnlat.com":
            box = page.locator(
                'input[type="search"]:visible, input[placeholder*="检索"]:visible, '
                'input[placeholder*="搜索"]:visible, input[placeholder*="题名"]:visible, '
                'input[placeholder*="关键词"]:visible, input[name="keyword"]:visible'
            )
            if not box.count():
                box = page.locator('form input[type="text"]:visible')
            if box.count() != 1:
                raise RuntimeError("未定位到唯一检索框，请给出文章详情页")
            box.fill(title)
            box.press("Enter")
            page.wait_for_timeout(2200)
            page = self._current()
            self._gate(page)
        selector = "a.fz14:visible" if site == "cnki.net" else "a:visible"
        links = page.locator(selector)
        for _ in range(8):
            hits = [i for i, s in enumerate(links.all_inner_texts()) if _norm(s) == _norm(title)]
            if hits:
                break
            page.wait_for_timeout(650)
        self._gate(page)
        if len(hits) != 1:
            raise RuntimeError("没有唯一同题结果，请给出文章详情页")
        self._click(page, links.nth(hits[0]))
        return self._current()

    def _button(self, page):
        choices = page.locator('a:visible,button:visible,[role=button]:visible,.getpdf:visible')
        button = choices.filter(has_text=_PDF)
        if not button.count():
            button = page.get_by_role("link", name=_PDF).or_(page.get_by_role("button", name=_PDF))
        if not button.count() and _platform(urlsplit(page.url).hostname or "") == "hnlat.com":
            button = choices.filter(has_text=re.compile(r"^\s*(?:下载|全文下载)\s*$"))
        if not button.count():
            return None
        return button.first

    def _viewer(self, page):
        if page.locator('embed[type="application/pdf"],pdf-viewer:visible').count():
            self.keep.add(page)
            if self.interactive:
                page.bring_to_front()
            raise RuntimeError(_MANUAL)

    def _run(self, row, dest):
        url, search = _entry(row)
        _check_url(url)
        page = self.context.new_page()
        self._watch(page)
        page.set_default_timeout(8000)
        response = page.goto(url, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(2100)
        self._gate(page)
        if response and response.status >= 400 and not self.prompted:
            raise RuntimeError("站点无法访问，HTTP " + str(response.status))
        if search:
            page = self._search(page, search, row["title"].strip())
            page.wait_for_load_state("domcontentloaded", timeout=15000)
            self._gate(page)
        self._viewer(page)
        if not _matches(page, row):
            raise RuntimeError("详情页题名或 DOI 不符")
        button = self._button(page)
        if button is None:
            raise RuntimeError("未找到 PDF 下载按钮，请核对访问权限或手动保存")
        # 每条记录只点一次下载，不连续点击验证码或重复下载。
        self._click(page, button)
        for cycle in range(50):
            if self.events:
                if len(self.events) != 1:
                    raise RuntimeError("收到多个下载，请核对附件")
                _store(self.events[0], dest)
                return "专用浏览器"
            page = self._current()
            if cycle % 4 == 0 and page.url != "about:blank":
                self._gate(page)
                self._viewer(page)
            page.wait_for_timeout(500)
        raise RuntimeError("未收到下载事件，请手动核对 PDF")

    def fetch(self, row: dict, dest: Path) -> str:
        route_handler = self._route
        try:
            if dest.exists() or dest.is_symlink():
                raise RuntimeError("目标文件已存在")
            self.context.route("**/*", route_handler)
            return self._run(row, dest)
        finally:
            with suppress(Exception):
                self.context.unroute("**/*", route_handler)
            for p in reversed(self.pages):
                with suppress(Exception):
                    if not p.is_closed() and p not in self.keep:
                        p.close()


def _store(download, dest):
    try:
        _check_url(download.url)
        if re.search(r"\.(?:caj|zip|rar|exe|msi|html?)$", download.suggested_filename, re.I):
            raise RuntimeError("收到的附件不是 PDF")
    except RuntimeError:
        with suppress(Exception):
            download.cancel()
        raise
    with tempfile.TemporaryDirectory(dir=dest.parent) as folder:
        tmp = Path(folder) / "article.pdf"
        download.save_as(str(tmp))
        with tmp.open("rb") as src:
            if src.read(5) != b"%PDF-":
                raise RuntimeError("未取得有效 PDF 文件头")
            src.seek(0)
            with dest.open("xb") as out:
                shutil.copyfileobj(src, out)


class _Session:
    def __init__(self, context, interactive):
        self.context, self.interactive = context, interactive

    def fetch(self, row: dict, dest: Path) -> str:
        try:
            return _Article(self.context, self.interactive).fetch(row, Path(dest))
        except RuntimeError:
            raise
        except Exception:
            # Playwright 的异常往往含有完整链接和站点内部参数。
            raise RuntimeError("页面或下载操作失败，请核对专用窗口") from None


@contextmanager
def open_browser(interactive=False):
    """退出时断开 Playwright 连接，保留用户自己启动的浏览器进程。"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise RuntimeError("订阅下载需安装 playwright") from None
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.connect_over_cdp(_endpoint(), timeout=18000)
            if len(browser.contexts) != 1:
                raise ValueError
        except Exception:
            raise RuntimeError("请手动打开下载专用浏览器并登录，检查本机 9333 端口") from None
        yield _Session(browser.contexts[0], interactive)
