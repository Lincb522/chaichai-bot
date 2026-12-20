"""Agentic 智能联网搜索与安全网页正文直读引擎（纯标准库 · 零外部依赖）。

核心能力：
1. 主搜索源：Tavily / Bocha / SearXNG / DuckDuckGo Lite（带 TTL 缓存）。
2. PUA 多轮补搜与免 Key 辅助源：首轮无结果或深度模式下自动变词重搜，并支持 GitHub API / Wikipedia API 知识兜底。
3. 安全 URL / GitHub 直读（内置严格 SSRF 防火墙，拦截一切本机/内网/保留 IP 及不安全重定向）：群友丢链接可直接读正文与 README。
"""
from __future__ import annotations

from dataclasses import dataclass
import html
import ipaddress
import json
import logging
import re
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .config import Config

log = logging.getLogger("chaichai.web_search")

_TAG_RE = re.compile(r"<[^>]+>")
_URL_IN_TEXT_RE = re.compile(r"https?://[^\s<>\"'）)】\]，,。；;]+", re.I)
_STRIP_BLOCKS_RE = re.compile(
    r"<(script|style|noscript|svg|iframe|nav|footer|aside)\b[^>]*>[\s\S]*?</\1>",
    re.I,
)
_BLOCK_BREAK_RE = re.compile(r"</?(?:p|div|br|li|tr|h[1-6]|blockquote|section|article|pre)\b[^>]*>", re.I)
_TITLE_TAG_RE = re.compile(r"<title[^>]*>([\s\S]*?)</title>", re.I)
_META_DESC_RE = re.compile(
    r'<meta[^>]+(?:name|property)=["\'](?:description|og:description)["\'][^>]+content=["\']([^"\']+)["\']',
    re.I,
)
_GITHUB_BLOB_RE = re.compile(r"^https?://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/blob/([^/]+)/(.+)$", re.I)
_GITHUB_REPO_RE = re.compile(r"^https?://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)(?:/tree/([^/?#]+))?/?$", re.I)

_DDG_LINK_RE = re.compile(
    r'<a[^>]+class="[^"]*result-link[^"]*"[^>]+href="([^"]+)"[^>]*>(.*?)</a>',
    re.S | re.I,
)
_DDG_SNIP_RE = re.compile(
    r'<td[^>]+class="[^"]*result-snippet[^"]*"[^>]*>(.*?)</td>',
    re.S | re.I,
)

_EXPLICIT_SEARCH_WORDS = (
    "搜一下", "搜一搜", "查一下", "查一查", "帮我搜", "帮我查", "上网查", "联网查", "联网搜",
    "全网搜", "搜索一下", "百度一下", "谷歌一下", "google一下", "去查查", "查清楚",
)
_REALTIME_AND_TECH_WORDS = (
    "怎么搭", "怎么部署", "教程", "反代", "cloudflare", "nginx", "docker", "tailscale",
    "nas", "群晖", "unraid", "ios 2", "ios 1", "tvos", "apple tv", "hdmi", "earc",
    "杜比", "truehd", "atmos", "av1", "hevc", "h265", "remux", "bdmv", "mpls",
    "公网", "ipv6", "ddns", "dns", "tls", "ssl", "证书", "端口", "防火墙",
    "最新", "最近", "今天", "昨天", "今年", "2025", "2026", "刚出", "刚发", "发布",
    "新闻", "热搜", "大瓜", "什么梗", "啥梗", "是谁", "哪家", "多少钱", "价格", "国补",
    "汇率", "股价", "行情", "票房", "评分", "口碑", "比分", "比赛", "夺冠", "赛程",
    "github", "开源", "仓库", "模型", "deepseek", "claude", "gpt", "gemini", "qwen",
    "是什么", "区别", "对比", "哪个好", "靠谱吗", "真的假的", "真假", "官网", "怎么回事", "报错", "错误码",
)
_COLLOQUIAL_PREFIX_RE = re.compile(
    r"^(?:请问|问一下|问下|帮我(?:看看|查查|搜搜|查一下|搜一下)?|麻烦(?:查下|搜下)?|柴柴|你(?:知道|了解|听说过)?|能不能告诉我|谁知道)\s*",
    re.I,
)
_COLLOQUIAL_SUFFIX_RE = re.compile(r"(?:吗|呢|呀|啊|吧|哦|嘛|不|没有|是啥|是什么呀|怎么样啊|咋样啊)[？?!！。~～\s]*$", re.I)

WEB_PLAN_PROMPT = """你是群聊助手「柴柴」的联网检索规划器。
结合最近群聊上下文与群友发言，判断是否需要联网查询外部实时事实/技术资料/热梗/开源项目，并改写出最容易搜出干货的关键词。

只输出严格 JSON 对象（禁止任何额外文字）：
{
  "need_web": true/false,
  "queries": ["最精准的搜索词1（去口语废话，3-12个词）", "补充角度搜索词2（如英文名/项目名/核心术语，可留空）"]
}

规则：
- 涉及实时事件、新闻、价格、比赛、影视新番、开源项目、新模型、硬件参数、网络热梗、人物近况或你不百分之百确定的事实 → need_web = true。
- 纯日常打招呼、纯情绪闲聊（如「今晚好困」「哈哈笑死」）、纯主观斗嘴玩梗 → need_web = false。"""


@dataclass(frozen=True)
class WebResult:
    title: str
    url: str
    snippet: str


@dataclass(frozen=True)
class PageSnapshot:
    url: str
    title: str
    content: str


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """每次 HTTP 301/302/307/308 跳转均强制校验目标 URL 不得落入内网/回环 IP（防重定向 SSRF）。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        abs_url = urllib.parse.urljoin(req.full_url, newurl)
        if not is_safe_public_url(abs_url):
            raise urllib.error.URLError("blocked unsafe redirect target")
        return super().redirect_request(req, fp, code, msg, headers, abs_url)


def _opener(proxy_url: str, *, safe_redirect: bool = False) -> urllib.request.OpenerDirector:
    ctx = ssl.create_default_context()
    handlers: list = [urllib.request.HTTPSHandler(context=ctx)]
    if safe_redirect:
        handlers.append(_SafeRedirectHandler())
    if proxy_url:
        handlers.insert(0, urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}))
    else:
        handlers.insert(0, urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


def _strip_tags(raw: str) -> str:
    txt = _TAG_RE.sub(" ", raw or "")
    return " ".join(html.unescape(txt).split())


def is_safe_public_url(url: str) -> bool:
    """严格 SSRF 防护：仅允许公网标准 HTTP/HTTPS 地址，拦截一切本机回环、局域网、链路本地与保留 IP。"""
    try:
        parsed = urllib.parse.urlsplit(str(url or "").strip())
    except Exception:
        return False
    if parsed.scheme.lower() not in {"http", "https"}:
        return False
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host or host in {"localhost", "ip6-localhost", "ip6-loopback"}:
        return False
    if host.endswith((".local", ".internal", ".lan", ".home", ".arpa")):
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    if port not in (None, 80, 443):
        return False

    def _ip_is_public(ip_str: str) -> bool:
        addr = ipaddress.ip_address(ip_str)
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
            addr = addr.ipv4_mapped
        return not (
            addr.is_private
            or addr.is_loopback
            or addr.is_link_local
            or addr.is_multicast
            or addr.is_reserved
            or addr.is_unspecified
        )

    # 若本身是 IP 字面量，直接判定
    try:
        return _ip_is_public(host)
    except ValueError:
        pass

    try:
        infos = socket.getaddrinfo(host, port or (443 if parsed.scheme.lower() == "https" else 80), proto=socket.IPPROTO_TCP)
    except OSError:
        return False
    if not infos:
        return False
    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            return False
        ip_s = str(sockaddr[0]).split("%", 1)[0]
        try:
            if not _ip_is_public(ip_s):
                return False
        except ValueError:
            return False
    return True


def extract_public_urls(text: str, *, max_urls: int = 2) -> list[str]:
    """从消息文本中提取去重后的公网 URL 候选。"""
    if not text or "http" not in text.lower():
        return []
    out: list[str] = []
    for m in _URL_IN_TEXT_RE.finditer(text):
        u = m.group(0).rstrip(".,;:!?)】>\"'")
        if u and u not in out:
            out.append(u)
        if len(out) >= max_urls:
            break
    return out


def extract_readable_html(raw_html: str, *, max_chars: int = 2800) -> tuple[str, str]:
    """纯标准库从 HTML 中提取 (页面标题, 高密度可读正文)。"""
    src = str(raw_html or "")
    if not src:
        return "", ""
    tm = _TITLE_TAG_RE.search(src)
    title = _strip_tags(tm.group(1))[:140] if tm else ""
    dm = _META_DESC_RE.search(src)
    meta_desc = _strip_tags(dm.group(1))[:260] if dm else ""

    cleaned = _STRIP_BLOCKS_RE.sub(" ", src)
    cleaned = _BLOCK_BREAK_RE.sub("\n", cleaned)
    cleaned = _TAG_RE.sub(" ", cleaned)
    cleaned = html.unescape(cleaned)

    lines: list[str] = []
    seen: set[str] = set()
    for raw_ln in cleaned.splitlines():
        ln = " ".join(raw_ln.split()).strip()
        if len(ln) < 4:
            continue
        if ln in seen and len(ln) < 40:
            continue
        seen.add(ln)
        lines.append(ln)
    body = "\n".join(lines).strip()
    if meta_desc and meta_desc not in body[:400]:
        body = f"{meta_desc}\n{body}".strip()
    return title, body[:max_chars]


def distill_search_query(query: str) -> str:
    """把长句口语提问提炼为更适合搜索引擎命中的紧凑关键词串。"""
    s = _URL_IN_TEXT_RE.sub(" ", str(query or "")).strip()
    s = " ".join(s.split())
    s = _COLLOQUIAL_PREFIX_RE.sub("", s).strip()
    s = _COLLOQUIAL_SUFFIX_RE.sub("", s).strip()
    s = s.strip("？?！!。，,：:~～ ")
    return (s or " ".join(str(query or "").split()))[:120]


def build_fallback_queries(query: str) -> list[str]:
    """为 PUA 二轮补搜生成不同颗粒度的搜索词变体。"""
    base = distill_search_query(query)
    cands: list[str] = []
    if base:
        cands.append(base)
    # 提取英文实体/项目名 + 核心中文词组做极简检索词
    en_tokens = re.findall(r"[A-Za-z][A-Za-z0-9._/-]{1,30}", base)
    zh_chunks = re.findall(r"[\u4e00-\u9fff]{2,8}", base)
    stop_zh = {"怎么", "如何", "什么", "为什么", "为啥", "请问", "一下", "帮我", "最近", "这个", "那个", "有没有", "知道"}
    zh_core = [z for z in zh_chunks if z not in stop_zh][:3]
    compact = " ".join([*en_tokens[:3], *zh_core]).strip()
    if compact and compact.lower() not in {x.lower() for x in cands}:
        cands.append(compact[:90])
    if en_tokens and len(en_tokens) >= 1:
        en_only = " ".join(en_tokens[:4])
        if len(en_only) >= 3 and en_only.lower() not in {x.lower() for x in cands}:
            cands.append(en_only)
    return cands[:3]


def should_search_web(
    query: str,
    kb_top_score: float,
    *,
    forced_by_gate: bool = False,
    pua_boost: bool = False,
) -> bool:
    if forced_by_gate or pua_boost:
        return True
    q = str(query or "").lower().strip()
    if len(q) < 3:
        return False
    if extract_public_urls(q):
        return True
    if any(w in q for w in _EXPLICIT_SEARCH_WORDS):
        return True
    # 本地知识库已经高置信命中时，不浪费联网搜索
    if kb_top_score >= 6.5:
        return False
    if len(q) < 4:
        return False
    # 本地几乎没命中时，只要有疑问、求证、实时词或技术词就主动联网核实
    if kb_top_score < 2.4 and (
        any(w in q for w in ("?", "？", "怎么", "如何", "什么", "为啥", "为什么", "哪", "多少", "谁", "咋"))
        or any(w in q for w in _REALTIME_AND_TECH_WORDS)
    ):
        return True
    # 中等命中但明显涉及外部通用技术词或实时动态
    return kb_top_score < 4.5 and any(w in q for w in _REALTIME_AND_TECH_WORDS)


class WebSearcher:
    def __init__(self, config: Config, *, cache_ttl_sec: int = 900):
        self.config = config
        self.cache_ttl_sec = cache_ttl_sec
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, list[WebResult]]] = {}
        self._page_cache: dict[str, tuple[float, PageSnapshot]] = {}

    @property
    def active_provider(self) -> str:
        if not self.config.web_search_enabled:
            return "off"
        p = self.config.web_search_provider
        if p in {"off", "none", "disabled"}:
            return "off"
        if p == "auto":
            if self.config.web_search_endpoint and "searx" in self.config.web_search_endpoint.lower():
                return "searxng"
            if self.config.web_search_api_key:
                if "bocha" in self.config.web_search_endpoint.lower():
                    return "bocha"
                return "tavily"
            return "ddg"
        return p

    def search(self, query: str, max_results: int | None = None) -> list[WebResult]:
        provider = self.active_provider
        if provider == "off":
            return []
        clean_q = " ".join(str(query or "").split())[:160]
        if not clean_q:
            return []
        limit = max_results or self.config.web_search_max_results
        now = time.time()
        cache_key = f"{provider}:{limit}:{clean_q.lower()}"
        with self._lock:
            hit = self._cache.get(cache_key)
            if hit and hit[0] > now:
                return hit[1]
            if len(self._cache) > 256:
                self._cache = {k: v for k, v in self._cache.items() if v[0] > now}
        try:
            if provider == "tavily":
                results = self._search_tavily(clean_q, limit)
            elif provider == "bocha":
                results = self._search_bocha(clean_q, limit)
            elif provider == "searxng":
                results = self._search_searxng(clean_q, limit)
            else:
                results = self._search_ddg_lite(clean_q, limit)
        except Exception as exc:
            log.warning("web search (%s) failed: %s", provider, type(exc).__name__)
            results = []
        if results:
            with self._lock:
                self._cache[cache_key] = (now + self.cache_ttl_sec, results)
        return results

    def smart_search(
        self,
        query: str,
        *,
        extra_queries: list[str] | tuple[str, ...] = (),
        max_results: int | None = None,
        deep_read: bool = False,
    ) -> tuple[list[WebResult], list[PageSnapshot]]:
        """多轮智能检索：自动改写与二轮变词补搜 + GitHub/Wiki 免 Key 兜底 + 可选网页正文深读。"""
        if self.active_provider == "off":
            return [], []
        limit = max_results or self.config.web_search_max_results
        planned: list[str] = []
        for q in (*extra_queries, *build_fallback_queries(query)):
            cq = " ".join(str(q or "").split())[:140]
            if cq and cq.lower() not in {x.lower() for x in planned}:
                planned.append(cq)
        if not planned:
            return [], []

        merged: list[WebResult] = []
        seen_urls: set[str] = set()

        def _collect(items: list[WebResult]) -> None:
            for it in items:
                if it.url and it.url not in seen_urls and len(merged) < max(limit, 5):
                    seen_urls.add(it.url)
                    merged.append(it)

        # 第 1 轮：主搜索词
        _collect(self.search(planned[0], max_results=limit))

        # 第 2 轮（PUA 补搜）：若首轮结果过少或处于深挖模式，自动用第二角度关键词补搜
        if (len(merged) < 2 or deep_read) and len(planned) >= 2:
            _collect(self.search(planned[1], max_results=limit))

        # 免 Key 辅助知识源兜底：当主源受限或查询明显指向 GitHub / 百科词条时补充权威信息
        q_low = query.lower()
        if len(merged) < 2 or "github" in q_low or "/" in planned[0]:
            try:
                _collect(self._search_github_repos(planned[-1], limit=2))
            except Exception:
                pass
        if not merged:
            try:
                _collect(self._search_wikipedia(planned[0], limit=2))
            except Exception:
                pass

        pages: list[PageSnapshot] = []
        if deep_read and merged:
            top = merged[0]
            if len(top.snippet) < 220:
                snap = self.fetch_url_page(top.url)
                if snap:
                    pages.append(snap)
        return merged[: max(limit, 5)], pages

    def fetch_urls_from_text(self, text: str, *, max_urls: int = 2) -> list[PageSnapshot]:
        """自动抓取群友消息中附带的公网链接/GitHub 仓库正文（含 SSRF 防护与缓存）。"""
        if not self.config.web_search_enabled:
            return []
        urls = extract_public_urls(text, max_urls=max_urls)
        out: list[PageSnapshot] = []
        for u in urls:
            snap = self.fetch_url_page(u)
            if snap and snap.content:
                out.append(snap)
        return out

    def fetch_url_page(self, url: str) -> PageSnapshot | None:
        """安全抓取单个公网 URL 或 GitHub 仓库/文件正文。"""
        clean_url = str(url or "").strip()
        if not clean_url or not is_safe_public_url(clean_url):
            return None
        now = time.time()
        with self._lock:
            cached = self._page_cache.get(clean_url)
            if cached and cached[0] > now:
                return cached[1]
            if len(self._page_cache) > 128:
                self._page_cache = {k: v for k, v in self._page_cache.items() if v[0] > now}

        snap: PageSnapshot | None = None
        try:
            m_blob = _GITHUB_BLOB_RE.match(clean_url)
            m_repo = _GITHUB_REPO_RE.match(clean_url)
            if m_blob:
                owner, repo, ref, fpath = m_blob.groups()
                raw_u = f"https://raw.githubusercontent.com/{owner}/{repo}/{ref}/{fpath}"
                txt = self._http_get_text(raw_u, timeout=10)
                if txt:
                    snap = PageSnapshot(url=clean_url, title=f"{owner}/{repo} · {fpath}", content=txt[:3400].strip())
            elif m_repo:
                owner, repo, ref = m_repo.groups()
                snap = self._fetch_github_repo_snapshot(owner, repo, ref or "HEAD", clean_url)
            if snap is None:
                raw_html = self._http_get_text(clean_url, timeout=10)
                if raw_html:
                    if "<html" in raw_html[:600].lower() or "<body" in raw_html[:1200].lower() or "</p>" in raw_html.lower():
                        title, content = extract_readable_html(raw_html, max_chars=2800)
                    else:
                        title, content = clean_url, " ".join(raw_html.split())[:2800]
                    if content:
                        snap = PageSnapshot(url=clean_url, title=title or clean_url, content=content)
        except Exception as exc:
            log.debug("fetch_url_page skipped for %s: %s", clean_url, type(exc).__name__)
            return None

        if snap and snap.content:
            with self._lock:
                self._page_cache[clean_url] = (now + self.cache_ttl_sec, snap)
        return snap

    def _http_get_text(self, url: str, *, timeout: int = 10, accept: str = "text/html, text/plain, application/json;q=0.9, */*;q=0.5") -> str:
        if not is_safe_public_url(url):
            return ""
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; ChaiChaiBot/2.0)",
                "Accept": accept,
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            },
            method="GET",
        )
        with _opener(self.config.web_search_proxy_url, safe_redirect=True).open(req, timeout=timeout) as resp:
            ctype = str(resp.headers.get("Content-Type") or "").lower()
            if any(bin_t in ctype for bin_t in ("image/", "audio/", "video/", "application/pdf", "application/zip", "octet-stream")):
                return ""
            raw = resp.read(384 * 1024)
        return raw.decode("utf-8", errors="replace")

    def _fetch_github_repo_snapshot(self, owner: str, repo: str, ref: str, orig_url: str) -> PageSnapshot | None:
        meta_line = ""
        try:
            api_raw = self._http_get_text(
                f"https://api.github.com/repos/{owner}/{repo}",
                timeout=8,
                accept="application/vnd.github+json",
            )
            if api_raw:
                meta = json.loads(api_raw)
                desc = str(meta.get("description") or "").strip()
                stars = meta.get("stargazers_count")
                lang = str(meta.get("language") or "").strip()
                parts = [f"GitHub 仓库：{owner}/{repo}"]
                if stars is not None:
                    parts.append(f"Stars: {stars}")
                if lang:
                    parts.append(f"语言: {lang}")
                meta_line = " | ".join(parts) + (f"\n简介：{desc}" if desc else "")
        except Exception:
            pass

        readme_txt = ""
        for fname in ("README.zh-CN.md", "README_zh.md", "README.md", "readme.md"):
            try:
                cand = self._http_get_text(f"https://raw.githubusercontent.com/{owner}/{repo}/{ref}/{fname}", timeout=8)
                clean_cand = (cand or "").strip()
                if len(clean_cand) >= 12 and not clean_cand.lower().startswith("404:"):
                    readme_txt = clean_cand[:3000]
                    break
            except Exception:
                continue
        combined = "\n\n".join(x for x in (meta_line, readme_txt) if x).strip()
        if not combined:
            return None
        return PageSnapshot(url=orig_url, title=f"GitHub · {owner}/{repo}", content=combined[:3400])

    def _search_github_repos(self, query: str, limit: int = 2) -> list[WebResult]:
        q_clean = distill_search_query(query)
        if len(q_clean) < 2:
            return []
        api_url = f"https://api.github.com/search/repositories?q={urllib.parse.quote(q_clean)}&per_page={max(1, min(4, limit))}"
        raw = self._http_get_text(api_url, timeout=8, accept="application/vnd.github+json")
        if not raw:
            return []
        data = json.loads(raw)
        out: list[WebResult] = []
        for it in (data.get("items") or [])[:limit]:
            hurl = str(it.get("html_url") or "").strip()
            full = str(it.get("full_name") or "").strip()
            desc = str(it.get("description") or "").strip()
            stars = it.get("stargazers_count", 0)
            if hurl.startswith("https://"):
                out.append(
                    WebResult(
                        title=f"GitHub: {full} (★{stars})"[:120],
                        url=hurl,
                        snippet=(desc or full)[:300],
                    )
                )
        return out

    def _search_wikipedia(self, query: str, limit: int = 2) -> list[WebResult]:
        q_clean = distill_search_query(query)
        if len(q_clean) < 2:
            return []
        lang = "zh" if re.search(r"[\u4e00-\u9fff]", q_clean) else "en"
        api_url = (
            f"https://{lang}.wikipedia.org/w/api.php?action=query&list=search"
            f"&srsearch={urllib.parse.quote(q_clean)}&utf8=1&format=json&srlimit={max(1, min(3, limit))}"
        )
        raw = self._http_get_text(api_url, timeout=8, accept="application/json")
        if not raw:
            return []
        data = json.loads(raw)
        out: list[WebResult] = []
        for it in ((data.get("query") or {}).get("search") or [])[:limit]:
            title = str(it.get("title") or "").strip()
            snip = _strip_tags(str(it.get("snippet") or ""))
            if title:
                page_url = f"https://{lang}.wikipedia.org/wiki/{urllib.parse.quote(title.replace(' ', '_'))}"
                out.append(WebResult(title=f"维基百科：{title}"[:120], url=page_url, snippet=snip[:300]))
        return out

    def _search_tavily(self, query: str, limit: int) -> list[WebResult]:
        if not self.config.web_search_api_key:
            return []
        endpoint = self.config.web_search_endpoint or "https://api.tavily.com/search"
        payload = json.dumps(
            {
                "api_key": self.config.web_search_api_key,
                "query": query,
                "max_results": limit,
                "search_depth": "basic",
                "include_answer": False,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=payload,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        with _opener(self.config.web_search_proxy_url).open(req, timeout=12) as resp:
            data = json.loads(resp.read(512 * 1024).decode("utf-8", errors="replace"))
        out: list[WebResult] = []
        for item in (data.get("results") or [])[:limit]:
            url = str(item.get("url") or "").strip()
            if not url.startswith(("http://", "https://")):
                continue
            out.append(
                WebResult(
                    title=str(item.get("title") or url)[:120],
                    url=url,
                    snippet=" ".join(str(item.get("content") or "").split())[:320],
                )
            )
        return out

    def _search_bocha(self, query: str, limit: int) -> list[WebResult]:
        if not self.config.web_search_api_key:
            return []
        endpoint = self.config.web_search_endpoint or "https://api.bochaai.com/v1/web-search"
        payload = json.dumps({"query": query, "count": limit, "summary": True}).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": f"Bearer {self.config.web_search_api_key}",
            },
            method="POST",
        )
        with _opener(self.config.web_search_proxy_url).open(req, timeout=12) as resp:
            data = json.loads(resp.read(512 * 1024).decode("utf-8", errors="replace"))
        pages = ((data.get("data") or {}).get("webPages") or {}).get("value") or []
        out: list[WebResult] = []
        for item in pages[:limit]:
            url = str(item.get("url") or "").strip()
            if not url.startswith(("http://", "https://")):
                continue
            out.append(
                WebResult(
                    title=str(item.get("name") or url)[:120],
                    url=url,
                    snippet=" ".join(str(item.get("summary") or item.get("snippet") or "").split())[:320],
                )
            )
        return out

    def _search_searxng(self, query: str, limit: int) -> list[WebResult]:
        base = self.config.web_search_endpoint
        if not base:
            return []
        url = f"{base}/search?format=json&q={urllib.parse.quote(query)}"
        req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "ChaiChaiBot/2.0"})
        with _opener(self.config.web_search_proxy_url).open(req, timeout=12) as resp:
            data = json.loads(resp.read(512 * 1024).decode("utf-8", errors="replace"))
        out: list[WebResult] = []
        for item in (data.get("results") or [])[:limit]:
            link = str(item.get("url") or "").strip()
            if not link.startswith(("http://", "https://")):
                continue
            out.append(
                WebResult(
                    title=str(item.get("title") or link)[:120],
                    url=link,
                    snippet=" ".join(str(item.get("content") or "").split())[:320],
                )
            )
        return out

    def _search_ddg_lite(self, query: str, limit: int) -> list[WebResult]:
        body = urllib.parse.urlencode({"q": query}).encode("utf-8")
        req = urllib.request.Request(
            "https://lite.duckduckgo.com/lite/",
            data=body,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "User-Agent": "Mozilla/5.0 (compatible; ChaiChaiBot/2.0)",
            },
            method="POST",
        )
        with _opener(self.config.web_search_proxy_url).open(req, timeout=10) as resp:
            raw = resp.read(512 * 1024).decode("utf-8", errors="replace")
        links = _DDG_LINK_RE.findall(raw)
        snips = _DDG_SNIP_RE.findall(raw)
        out: list[WebResult] = []
        for idx, (href, raw_title) in enumerate(links):
            if len(out) >= limit:
                break
            url = html.unescape(href).strip()
            if url.startswith("//duckduckgo.com/l/?"):
                qs = urllib.parse.parse_qs(urllib.parse.urlsplit("https:" + url).query)
                url = (qs.get("uddg") or [""])[0]
            if not url.startswith(("http://", "https://")):
                continue
            title = _strip_tags(raw_title)[:120]
            snip = _strip_tags(snips[idx])[:300] if idx < len(snips) else ""
            if title:
                out.append(WebResult(title=title, url=url, snippet=snip))
        return out

    @staticmethod
    def format_context(results: list[WebResult], pages: list[PageSnapshot] | None = None) -> str:
        blocks: list[str] = []
        for idx, p in enumerate(pages or (), 1):
            blocks.append(f"[网页正文直读 {idx} · {p.title}]\n来源：{p.url}\n正文摘要：\n{p.content}")
        for i, r in enumerate(results or (), 1):
            host = urllib.parse.urlsplit(r.url).netloc
            blocks.append(f"[网络参考 {i} · {host}] {r.title}\n摘要：{r.snippet}\n链接：{r.url}")
        return "\n\n".join(blocks)
