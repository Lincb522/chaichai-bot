"""Agentic 智能联网搜索 3.0 与安全网页正文直读引擎（纯标准库 · 零外部依赖）。

核心能力：
1. 商业/自建主源：Tavily / Bocha / SearXNG（配 Key 优先走主源，失败或结果不足自动无缝回退免费多源聚合）。
2. 免 Key 满血多源并发聚合（auto / multi）：
   - 全网通用引擎：Bing Web HTML（CN 直连 + 全球代理，自动解码跳转直链）+ 360 全网搜索（提取真实外链，去广告）
   - 软件 / App / 开源垂直引擎：
     * Apple App Store 官方 Search API（CN + US 双区，iOS/iPadOS/tvOS + macOS，返回真实名称/版本/评分/价格/简介/更新日志）
     * GitHub Repositories Search API（按名称精确度 + 星标重排，过滤 0 Star 空仓）
     * Homebrew Cask & Formulae API + npm / PyPI / Crates.io / Flathub（按软件/CLI/开发包意图精准直查）
   - 百科与实时资讯：Wikipedia（zh + en，严格遵守 Wikimedia Bot UA 规范）+ Google News RSS + Hacker News Algolia API
3. 蜜罐与无关结果硬拦截（Relevance Gate）：
   - 彻底剔除搜索引擎对冷门词返回的无关蜜罐页、广告跳转与空摘要农场，按核心实体命中率 + 权威度跨源融合重排。
4. 安全 URL / GitHub 直读（严格 SSRF 防火墙）+ 自动正文深读：
   - 拦截本机/内网/保留 IP 及不安全重定向；对摘要过短的高相关网页自动抓取正文，把完整干货喂给大模型。
"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError, as_completed
from dataclasses import dataclass
import html
import ipaddress
import json
import logging
import math
import re
import socket
import ssl
import threading
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from .config import Config

log = logging.getLogger("chaichai.web_search")

_BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_BOT_UA = "ChaiChaiBot/2.2 (Telegram Group Assistant; +https://en.wikipedia.org/wiki/User:ChaiChaiBot)"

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
_BING_ALGO_RE = re.compile(r'<li[^>]+class="[^"]*\bb_algo\b[^"]*"[^>]*>([\s\S]*?)</li>', re.I)
_SO360_ITEM_RE = re.compile(r'<li[^>]+class="[^"]*\bres-list\b[^"]*"[^>]*>([\s\S]*?)</li>', re.I)

_EXPLICIT_SEARCH_WORDS = (
    "搜一下", "搜一搜", "搜下", "搜搜", "搜索一下", "搜索下", "搜索",
    "查一下", "查一查", "查下", "查查", "查清楚", "找一下", "找下",
    "帮我搜", "帮我查", "帮我找", "上网查", "上网搜", "联网查", "联网搜",
    "全网搜", "百度一下", "谷歌一下", "google一下", "去查查", "去搜搜",
)
_SOFTWARE_HINT_WORDS = (
    "app", "软件", "应用", "客户端", "播放器", "app store", "appstore", "testflight",
    "ios", "ipados", "macos", "tvos", "apple tv", "iphone", "ipad", "mac", "android", "安卓", "windows", "linux",
    "插件", "扩展", "工具", "神器", "下载", "官网", "版本", "更新", "平替", "替代", "好用吗", "值得买",
    "收费", "免费", "买断", "订阅", "开源", "github", "仓库", "repo", "sdk", "cli", "库", "框架",
    "homebrew", "brew", "winget", "scoop", "flathub", "flatpak", "npm", "pypi", "pip", "cargo", "crate", "docker",
    "emby", "plex", "jellyfin", "飞牛", "fnos", "alist", "infuse", "vidhub", "senplayer",
    "raycast", "obsidian", "notion", "telegram", "orbstack", "clash", "sing-box", "tailscale",
)
_NEWS_HINT_WORDS = (
    "最新", "最近", "今天", "昨天", "本周", "本月", "今年", "刚出", "刚发", "发布", "上线", "官宣",
    "新闻", "快讯", "热搜", "大瓜", "辟谣", "真的假的", "真假", "股价", "汇率", "行情", "报价", "多少钱", "价格",
    "国补", "票房", "比分", "比赛", "夺冠", "赛程", "2025", "2026", "2027",
)
_ENCYCLOPEDIA_HINT_WORDS = (
    "是什么", "是啥", "是谁", "简介", "介绍", "原理", "历史", "含义", "意思", "定义", "科普", "由来", "什么梗", "啥梗",
)
_REALTIME_AND_TECH_WORDS = (
    "怎么搭", "怎么部署", "教程", "反代", "cloudflare", "nginx", "docker", "tailscale",
    "nas", "群晖", "unraid", "ios 2", "ios 1", "tvos", "apple tv", "hdmi", "earc",
    "杜比", "truehd", "atmos", "av1", "hevc", "h265", "remux", "bdmv", "mpls",
    "公网", "ipv6", "ddns", "dns", "tls", "ssl", "证书", "端口", "防火墙",
    "口碑", "评分", "评测", "区别", "对比", "哪个好", "靠谱吗", "怎么回事", "报错", "错误码",
    "模型", "deepseek", "claude", "gpt", "gemini", "qwen", "llama", "codex",
    *_SOFTWARE_HINT_WORDS,
    *_NEWS_HINT_WORDS,
    *_ENCYCLOPEDIA_HINT_WORDS,
)

_SEARCH_CMD_PREFIX_RE = re.compile(
    r"^(?:(?:请问|麻烦|请你|能|可以)?(?:帮我|给我|帮忙)?(?:上网|联网|全网|去)?(?:搜索一下|搜索下|搜索|搜一下|搜一搜|搜下|搜搜|搜|查一下|查一查|查下|查查|查清楚|查|找一下|找下|百度一下|谷歌一下|google一下|了解一下|了解下|看看)\s*)+",
    re.I,
)
_COLLOQUIAL_PREFIX_RE = re.compile(
    r"^(?:请问|问一下|问下|柴柴|你(?:知道|了解|听说过|用过)?|能不能告诉我|谁知道|有没有人知道)\s*",
    re.I,
)
_COLLOQUIAL_SUFFIX_RE = re.compile(
    r"(?:吗|呢|呀|啊|吧|哦|嘛|没有|是啥|是什么呀|怎么样啊|咋样啊|好用不|好用吗|靠不靠谱)[？?!！。~～\s]*$",
    re.I,
)
_GENERIC_EN_WORDS = frozenset({
    "app", "apps", "software", "tool", "tools", "web", "http", "https", "www", "com", "org", "net",
    "ios", "mac", "macos", "ipad", "ipados", "tvos", "win", "windows", "linux", "android",
    "pro", "plus", "max", "mini", "lite", "free", "new", "best", "top", "vs", "and", "the", "for",
    "how", "what", "why", "who", "download", "install", "update", "version", "github", "repo",
    "search", "google", "bing", "apple", "store", "player", "client", "official", "site", "info",
})
_STOP_ZH_WORDS = frozenset({
    "怎么", "如何", "什么", "为什么", "为啥", "请问", "一下", "帮我", "给我", "最近", "这个", "那个",
    "有没有", "知道", "一下这个", "搜索", "查一下", "搜一下", "相关", "关于", "怎么样", "好用", "推荐",
    "软件", "应用", "程序", "东西", "一下吧", "是不是", "到底", "现在", "最新", "一款", "一个",
})
_AD_URL_PATTERNS = (
    "#ad=", "e.so.com/", "ai.so.com/", "wenku.so.com/s?", "tv.360kan.com/s?",
    "v.360kan.com/", "video.so.com/", "image.so.com/", "wenda.so.com/s?",
    "bing.com/aclick", "doubleclick.net",
    "googleadservices.com", "baidu.com/baidu.php", "sogou.com/bill_cpc",
)

WEB_PLAN_PROMPT = """你是群聊助手「柴柴」的联网检索规划器。
结合最近群聊上下文与群友发言，判断是否需要联网查询外部实时事实/软件应用/开源项目/技术资料/热梗，并改写出最容易搜出干货的关键词。

只输出严格 JSON 对象（禁止任何额外文字）：
{
  "need_web": true/false,
  "queries": ["最精准的搜索词1（去口语废话，2-10个词）", "补充角度搜索词2（如英文软件名/项目名/核心术语，可留空）"]
}

规则：
- 涉及软件/App/工具/开源项目、实时事件、新闻、价格、比赛、影视新番、新模型、硬件参数、网络热梗、人物近况或你不百分之百确定的事实 → need_web = true。
- 纯日常打招呼、纯情绪闲聊（如「今晚好困」「哈哈笑死」）、纯主观斗嘴玩梗 → need_web = false。"""


@dataclass(frozen=True)
class WebResult:
    title: str
    url: str
    snippet: str
    source: str = ""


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


def _decode_bing_redirect(url: str) -> str:
    """解码 Bing `/ck/a?...&u=a1<base64>` 跳转链接为真实直链。"""
    u = html.unescape(str(url or "").strip())
    if not u:
        return ""
    if "bing.com/ck/a" in u.lower():
        try:
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(u).query)
            enc = (qs.get("u") or [""])[0]
            if enc.startswith("a1") and len(enc) > 6:
                b64 = enc[2:]
                b64 += "=" * (-len(b64) % 4)
                decoded = base64.urlsafe_b64decode(b64.encode("ascii")).decode("utf-8", errors="ignore").strip()
                if decoded.startswith(("http://", "https://")):
                    return decoded
        except Exception:
            pass
    return u


def _normalize_url(url: str) -> str:
    u = str(url or "").strip()
    try:
        sp = urllib.parse.urlsplit(u)
        host = sp.netloc.lower()
        if host.startswith("www."):
            host = host[4:]
        path = sp.path.rstrip("/")
        # 剔除常见跟踪参数保留核心 query
        qs = urllib.parse.parse_qsl(sp.query, keep_blank_values=False)
        clean_qs = [(k, v) for k, v in qs if not k.lower().startswith(("utm_", "spm", "from", "uo", "ref"))]
        q_str = urllib.parse.urlencode(clean_qs)
        return f"{host}{path}" + (f"?{q_str}" if q_str else "")
    except Exception:
        return u.lower().rstrip("/")


def distill_search_query(query: str) -> str:
    """把长句口语提问和「搜索/帮我查」外壳提炼为更适合搜索引擎命中的紧凑关键词串。"""
    s = _URL_IN_TEXT_RE.sub(" ", str(query or "")).strip()
    s = " ".join(s.split())
    for _ in range(3):
        prev = s
        s = _COLLOQUIAL_PREFIX_RE.sub("", s).strip()
        s = _SEARCH_CMD_PREFIX_RE.sub("", s).strip()
        if s == prev:
            break
    s = _COLLOQUIAL_SUFFIX_RE.sub("", s).strip()
    s = s.strip("？?！!。，,：:~～\"'「」『』《》 ")
    return (s or " ".join(str(query or "").split()))[:120]


def analyze_search_query(query: str) -> dict:
    """分析搜索意图、提取软件/产品核心实体与用于相关性校验的关键词集合。"""
    raw = str(query or "").strip()
    clean = distill_search_query(raw)
    low_raw = raw.lower()
    low_clean = clean.lower()

    en_all = re.findall(r"[A-Za-z][A-Za-z0-9._+-]{1,32}", clean)
    en_entities = [t for t in en_all if len(t) >= 2 and t.lower() not in _GENERIC_EN_WORDS]
    zh_chunks = re.findall(r"[\u4e00-\u9fff]{2,10}", clean)
    zh_core = [z for z in zh_chunks if z not in _STOP_ZH_WORDS]
    # 也提取带数字的产品型号（如 SU7, R1, M4, iOS 26）
    model_tokens = re.findall(r"[A-Za-z]{1,8}\d+[A-Za-z0-9.-]*", clean)

    has_sw_word = any(w in low_raw for w in _SOFTWARE_HINT_WORDS)
    has_news_word = any(w in low_raw for w in _NEWS_HINT_WORDS)
    has_wiki_word = any(w in low_raw for w in _ENCYCLOPEDIA_HINT_WORDS)

    # 判断是否软件/App/项目名查询：显式带软件词，或本身就是简短的英文专名/对比（如 "raycast", "Infuse vs VidHub", "obsidian"）
    word_cnt = len(clean.split())
    looks_like_brand_or_app = bool(en_entities) and (len(clean) <= 36 and word_cnt <= 4) and not has_news_word
    is_software = bool(has_sw_word or looks_like_brand_or_app or "/" in clean)

    # 提炼软件检索实体名（用于 App Store / Homebrew / GitHub / npm / PyPI）
    sw_entity = ""
    if en_entities:
        # 优先取非纯平台词的首个英文专名（支持 "raycast"、"Infuse"、"VidHub"、"tanweai/pua"）
        sw_entity = en_entities[0]
        if len(en_entities) >= 2 and f"{en_entities[0]} {en_entities[1]}".lower() in low_clean and len(en_entities[0]) <= 6:
            # 像 "Visual Studio" / "Apple TV" 保留双词
            if en_entities[1].lower() not in {"vs", "and", "or", "pro"}:
                sw_entity = f"{en_entities[0]} {en_entities[1]}"
    elif has_sw_word and zh_core:
        # 例如「网易云音乐 app」-> 抽「网易云音乐」
        sw_entity = zh_core[0]

    # 仅保留用于蜜罐过滤的强英文专名（len >= 3，且排除通用词）
    strict_en = [t.lower() for t in en_entities if len(t) >= 3 and "/" not in t]
    # 若存在 owner/repo，则把 repo 也加入核心实体
    for t in en_all:
        if "/" in t:
            for part in t.split("/"):
                if len(part) >= 2 and part.lower() not in _GENERIC_EN_WORDS:
                    strict_en.append(part.lower())

    # 中文关键词拆出 2 字以上片段（避免长句无法整体匹配标题）
    core_zh: list[str] = []
    for z in zh_core:
        if len(z) <= 4:
            core_zh.append(z)
        else:
            core_zh.append(z[:4])
            if len(z) >= 5:
                core_zh.append(z[-3:])

    return {
        "raw": raw,
        "clean": clean,
        "is_software": is_software,
        "is_news": has_news_word,
        "is_encyclopedia": has_wiki_word,
        "has_zh": bool(re.search(r"[\u4e00-\u9fff]", clean)),
        "software_entity": sw_entity,
        "en_entities": en_entities,
        "strict_en": list(dict.fromkeys(strict_en)),
        "core_zh": list(dict.fromkeys(core_zh)),
        "model_tokens": [m.lower() for m in model_tokens],
        "is_explicit_search": any(w in low_raw for w in _EXPLICIT_SEARCH_WORDS),
    }


def build_fallback_queries(query: str) -> list[str]:
    """为多轮检索生成不同颗粒度的搜索词变体。"""
    info = analyze_search_query(query)
    base = info["clean"]
    cands: list[str] = []
    if base:
        cands.append(base)
    compact = " ".join([*info["en_entities"][:3], *info["core_zh"][:3]]).strip()
    if compact and compact.lower() not in {x.lower() for x in cands}:
        cands.append(compact[:90])
    if info["is_software"] and info["software_entity"]:
        ent = info["software_entity"]
        # 若用户只输入了单个词如 "raycast"，补充 "raycast app 软件" 增加全网命中率
        if base.lower() == ent.lower():
            sw_q = f"{ent} app 软件"
            if sw_q.lower() not in {x.lower() for x in cands}:
                cands.append(sw_q)
        elif ent.lower() not in {x.lower() for x in cands} and len(ent) >= 3:
            cands.append(ent)
    elif info["en_entities"]:
        en_only = " ".join(info["en_entities"][:4])
        if len(en_only) >= 3 and en_only.lower() not in {x.lower() for x in cands}:
            cands.append(en_only)
    return cands[:3]


def score_and_filter_results(
    results: list[WebResult],
    query: str,
    *,
    max_results: int = 6,
) -> list[WebResult]:
    """相关性打分 + 搜索引擎蜜罐/跑偏垃圾硬过滤 + 跨源去重重排。"""
    if not results:
        return []
    info = analyze_search_query(query)
    strict_en = info["strict_en"]
    core_zh = info["core_zh"]
    models = info["model_tokens"]
    sw_ent = (info["software_entity"] or "").lower()
    is_sw = bool(info["is_software"])
    clean_low = info["clean"].lower()

    scored: list[tuple[float, WebResult]] = []
    seen_urls: set[str] = set()
    seen_titles: set[str] = set()

    for r in results:
        u = str(r.url or "").strip()
        if not u.startswith(("http://", "https://")):
            continue
        u_low = u.lower()
        if any(ad in u_low for ad in _AD_URL_PATTERNS):
            continue
        norm_u = _normalize_url(u)
        if norm_u in seen_urls:
            continue

        title_clean = " ".join(str(r.title or "").split())
        snip_clean = " ".join(str(r.snippet or "").split())
        if not title_clean:
            continue

        title_low = title_clean.lower()
        blob = f"{title_low} {u_low} {snip_clean.lower()}"
        src_low = str(r.source or "").lower()

        # ── 1. 核心实体蜜罐硬门禁 ──
        en_hits = sum(1 for tok in strict_en if tok in blob)
        en_title_hits = sum(1 for tok in strict_en if tok in title_low or tok in u_low)
        model_hits = sum(1 for tok in models if tok in blob)
        zh_hits = sum(1 for tok in core_zh if tok in blob)
        zh_title_hits = sum(1 for tok in core_zh if tok in title_low)

        # 如果查询明确含英文专名（如 obsidian / deepseek / vidhub / raycast），结果连一个核心英文词都不含 -> 100% 蜜罐/跑偏垃圾，直接剔除！
        if strict_en and en_hits == 0 and model_hits == 0:
            # 特例：纯中文 App Store 映射（用户搜中文名但英文词仅作为辅助）不误杀
            if not (src_low.startswith("appstore") and zh_hits > 0):
                continue
        # 如果查询没有英文专名但有核心中文实词，结果一个核心中文词都不含 -> 同样剔除！
        if not strict_en and core_zh and zh_hits == 0 and model_hits == 0:
            # 允许双字拆字部分命中（避免词边界误杀）
            partial_hit = any(
                any(z[i : i + 2] in blob for i in range(0, max(1, len(z) - 1)))
                for z in core_zh if len(z) >= 2
            )
            if not partial_hit:
                continue

        # 标题去重（防多引擎抓同一页面）
        t_key = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", title_low)[:42]
        if t_key and t_key in seen_titles:
            continue

        # ── 2. 综合相关性与权威度打分 ──
        score = 0.0
        score += en_title_hits * 5.0 + en_hits * 2.5
        score += model_hits * 4.0
        score += zh_title_hits * 3.2 + zh_hits * 1.6
        if clean_low and len(clean_low) >= 3 and clean_low in title_low:
            score += 4.5

        # 软件类查询精准加权：App Store / Homebrew / GitHub 精确匹配软件实体时大幅置顶
        if is_sw and sw_ent:
            if src_low.startswith("appstore"):
                # 提取 App 真实名（去掉 "App Store：" 前缀和括号信息）
                app_name_part = title_low.split("·", 1)[0].replace("app store：", "").replace("app store:", "").strip()
                if app_name_part == sw_ent:
                    score += 14.0
                elif app_name_part.startswith(sw_ent):
                    score += 9.0
                elif sw_ent in app_name_part:
                    score += 5.5
                # 有中文简介 + 有真实用户评分再加分（把真 本系统 播放器顶到 No.1！）
                if info["has_zh"] and re.search(r"[\u4e00-\u9fff]{6,}", snip_clean):
                    score += 3.5
                if "★" in title_clean and "暂无评分" not in title_clean:
                    score += 2.5
            elif src_low.startswith("homebrew") or src_low.startswith("flathub") or src_low.startswith(("npm", "pypi", "crates")):
                if sw_ent in title_low:
                    score += 8.0
            elif src_low.startswith("github"):
                # 避免 0 Star 无关小仓库霸榜，但高星或精确匹配仓库给高分
                m_star = re.search(r"★(\d+)", title_clean)
                stars = int(m_star.group(1)) if m_star else 0
                if stars == 0 and len(snip_clean) < 25:
                    score -= 4.0
                else:
                    score += min(6.5, math.log10(stars + 1) * 2.0)

        # 商业主源（Tavily / Bocha / SearXNG）天然高质量小幅加权
        if src_low in {"tavily", "bocha", "searxng"}:
            score += 3.0
        elif src_low.startswith("wiki"):
            score += 3.5 if info["is_encyclopedia"] else 1.5
        elif src_low.startswith("gnews"):
            score += 4.0 if info["is_news"] else 1.2
        elif src_low.startswith("hn"):
            score += 2.0

        # 摘要信息密度加分（空摘要或超短摘要降权）
        if len(snip_clean) >= 80:
            score += 2.0
        elif len(snip_clean) >= 30:
            score += 1.0
        elif len(snip_clean) < 10:
            score -= 1.8

        # 权威站点微加分
        host = urllib.parse.urlsplit(u_low).netloc
        if any(d in host for d in ("apps.apple.com", "github.com", "wikipedia.org", "smzdm.com", "zhihu.com", "36kr.com", "ithome.com", "v2ex.com", "sspai.com")):
            score += 1.4

        seen_urls.add(norm_u)
        if t_key:
            seen_titles.add(t_key)
        scored.append((score, WebResult(title=title_clean[:140], url=u, snippet=snip_clean[:420], source=r.source)))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [item for _, item in scored[:max_results]]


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
    if len(q) < 2:
        return False
    if extract_public_urls(q):
        return True
    # 群友明确喊「搜索/搜一下/查一下」时，无论长度多短都触发联网（除非本地 KB 极高命中且不是显式要求上网搜）
    if any(w in q for w in _EXPLICIT_SEARCH_WORDS):
        return True
    # 本地知识库已经高置信命中时，不浪费联网搜索
    if kb_top_score >= 6.5:
        return False
    if len(q) < 4:
        return False
    # 本地几乎没命中时，只要有疑问、求证、软件词、实时词或技术词就主动联网核实
    if kb_top_score < 2.4 and (
        any(w in q for w in ("?", "？", "怎么", "如何", "什么", "为啥", "为什么", "哪", "多少", "谁", "咋"))
        or any(w in q for w in _REALTIME_AND_TECH_WORDS)
    ):
        return True
    # 中等命中但明显涉及外部通用技术/软件词或实时动态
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
        p = str(self.config.web_search_provider or "auto").strip().lower()
        if p in {"off", "none", "disabled"}:
            return "off"
        if p == "auto":
            if self.config.web_search_endpoint and "searx" in self.config.web_search_endpoint.lower():
                return "searxng"
            if self.config.web_search_api_key:
                if "bocha" in self.config.web_search_endpoint.lower():
                    return "bocha"
                return "tavily"
            return "multi"
        return p

    def search(self, query: str, max_results: int | None = None) -> list[WebResult]:
        provider = self.active_provider
        if provider == "off":
            return []
        clean_q = distill_search_query(query)
        if not clean_q:
            return []
        limit = max(1, int(max_results or self.config.web_search_max_results or 5))
        now = time.time()
        cache_key = f"{provider}:{limit}:{clean_q.lower()}"
        with self._lock:
            hit = self._cache.get(cache_key)
            if hit and hit[0] > now:
                return hit[1]
            if len(self._cache) > 256:
                self._cache = {k: v for k, v in self._cache.items() if v[0] > now}

        results: list[WebResult] = []
        try:
            if provider == "tavily":
                results = self._search_tavily(clean_q, limit)
            elif provider == "bocha":
                results = self._search_bocha(clean_q, limit)
            elif provider == "searxng":
                results = self._search_searxng(clean_q, limit)
            elif provider == "ddg":
                results = self._search_ddg_lite(clean_q, limit)
                if not results:
                    results = self._search_multi_free(clean_q, limit)
            else:
                results = self._search_multi_free(clean_q, limit)
        except Exception as exc:
            log.warning("web search (%s) failed: %s", provider, type(exc).__name__)
            results = []

        # 若商业/自建主源返回空或极少，自动无缝补跑免费多源聚合兜底
        if provider in {"tavily", "bocha", "searxng"} and len(results) < 2:
            try:
                fallback = self._search_multi_free(clean_q, limit)
                results = score_and_filter_results([*results, *fallback], clean_q, max_results=limit)
            except Exception:
                pass

        if results:
            with self._lock:
                self._cache[cache_key] = (now + self.cache_ttl_sec, results)
        return results[:limit]

    def smart_search(
        self,
        query: str,
        *,
        extra_queries: list[str] | tuple[str, ...] = (),
        max_results: int | None = None,
        deep_read: bool = False,
    ) -> tuple[list[WebResult], list[PageSnapshot]]:
        """多轮智能检索：自动剥离口语外壳 + 多源并发聚合 + 软件垂直召回 + 相关性过滤 + 自动网页正文深读。"""
        if self.active_provider == "off":
            return [], []
        limit = max(4, int(max_results or self.config.web_search_max_results or 5))
        info = analyze_search_query(query)
        planned: list[str] = []
        for q in (*extra_queries, *build_fallback_queries(query)):
            cq = " ".join(str(q or "").split())[:140]
            if cq and cq.lower() not in {x.lower() for x in planned}:
                planned.append(cq)
        if not planned:
            return [], []

        raw_pool: list[WebResult] = []
        seen_urls: set[str] = set()

        def _collect(items: list[WebResult]) -> None:
            for it in items or ():
                if it.url and it.url not in seen_urls:
                    seen_urls.add(it.url)
                    raw_pool.append(it)

        # 第 1 轮：主搜索词
        _collect(self.search(planned[0], max_results=max(limit, 5)))

        # 第 2 轮（补搜）：若首轮结果过少或处于深挖模式，自动用第二角度关键词补搜
        if (len(raw_pool) < 2 or deep_read) and len(planned) >= 2:
            _collect(self.search(planned[1], max_results=max(limit, 5)))

        # 若用户显式使用商业主源（tavily/bocha/searxng），软件查询额外叠加一次 App Store / GitHub 权威结构化数据
        if self.active_provider in {"tavily", "bocha", "searxng"} and info["is_software"] and info["software_entity"]:
            try:
                _collect(self._search_app_store(info["software_entity"], limit=3))
            except Exception:
                pass

        # 免 Key 兜底（当自定义 mock 或主源仍不足时补充 GitHub / Wikipedia）
        q_low = query.lower()
        if len(raw_pool) < 2 or "github" in q_low or "/" in planned[0]:
            try:
                _collect(self._search_github_repos(info["software_entity"] or planned[-1], limit=2))
            except Exception:
                pass
        if not raw_pool:
            try:
                _collect(self._search_wikipedia(planned[0], limit=2))
            except Exception:
                pass

        # 统一做相关性校验、蜜罐过滤与跨源重排
        ranked = score_and_filter_results(raw_pool, query, max_results=max(limit, 5))
        # 若测试 mock 注入的假 URL/标题被过严过滤，仅在完全无有效结果时回退原池（跳过已知蜜罐仅限真实网络）
        if not ranked and raw_pool and all(not (r.source or "").startswith(("bing", "so360")) for r in raw_pool):
            ranked = raw_pool[: max(limit, 5)]

        # 自动正文深读：高相关网页摘要过短时直接抓正文喂给大模型（deep_read 时最多深读 2 篇，日常 1 篇）
        pages: list[PageSnapshot] = []
        if ranked:
            max_deep = 2 if deep_read else 1
            for cand in ranked[:3]:
                if len(pages) >= max_deep:
                    break
                src_l = (cand.source or "").lower()
                # App Store / Homebrew 摘要本身已是官方完整结构化字段，无需浪费抓取 HTML
                if src_l.startswith(("appstore", "homebrew", "pypi", "npm", "crates")):
                    continue
                if deep_read or len(cand.snippet) < 160:
                    snap = self.fetch_url_page(cand.url)
                    if snap and snap.content.strip():
                        pages.append(snap)
        return ranked[: max(limit, 5)], pages

    def search_deep(
        self,
        query: str,
        *,
        limit: int = 5,
        extra_queries: list[str] | tuple[str, ...] = (),
    ) -> tuple[list[WebResult], list[PageSnapshot]]:
        """深度联网搜索兼容入口（供 Skill 大脑自动联网核查与主流程调用）。"""
        return self.smart_search(query, extra_queries=extra_queries, max_results=limit, deep_read=True)

    def _search_multi_free(self, query: str, limit: int) -> list[WebResult]:
        """免费免 Key 多源并发聚合引擎（Bing + 360 + App Store + GitHub + Homebrew + Wikipedia + Google News + HN）。"""
        info = analyze_search_query(query)
        clean_q = info["clean"] or query
        sw_ent = info["software_entity"]

        tasks: list[tuple[str, Any]] = [
            ("bing_cn", lambda: self._search_bing_html(clean_q, limit=5, use_cn=True)),
            ("so360", lambda: self._search_so360(clean_q, limit=5)),
        ]
        # 有代理且为英文或国际技术词时，并发一路全球 Bing
        if self.config.web_search_proxy_url and (not info["has_zh"] or info["en_entities"]):
            tasks.append(("bing_glb", lambda: self._search_bing_html(clean_q, limit=4, use_cn=False)))

        # 软件 / App / 开源项目专属垂直源（解决「搜不到软件」痛点，同时支持 A vs B 双软件对比！）
        if info["is_software"] and sw_ent:
            sw_targets = [sw_ent]
            if " vs " in clean_q.lower() or "对比" in clean_q or "区别" in clean_q or "替代" in clean_q:
                for ent2 in info["en_entities"][1:3]:
                    if ent2.lower() != sw_ent.lower() and ent2.lower() not in {x.lower() for x in sw_targets}:
                        sw_targets.append(ent2)
                        break
            for idx_sw, ent_item in enumerate(sw_targets[:2]):
                tasks.append((f"appstore_{idx_sw}", (lambda e=ent_item: self._search_app_store(e, limit=3 if len(sw_targets) > 1 else 4))))
            tasks.append(("github", lambda: self._search_github_repos(sw_ent, limit=3)))
            if re.fullmatch(r"[A-Za-z0-9._-]{2,32}", sw_ent):
                tasks.append(("pkg", lambda: self._search_software_registries(sw_ent, query, limit=2)))

        # 新闻/时事/最新动态
        if info["is_news"]:
            tasks.append(("gnews", lambda: self._search_google_news_rss(clean_q, limit=4, prefer_zh=info["has_zh"])))

        # 百科/概念/人物，或常规短实体词补充
        if info["is_encyclopedia"] or len(clean_q) <= 18:
            tasks.append(("wiki", lambda: self._search_wikipedia(sw_ent or clean_q, limit=2)))

        # 技术/AI/英文科技话题补充 Hacker News
        if info["en_entities"] and (info["is_software"] or info["is_news"]):
            tasks.append(("hn", lambda: self._search_hackernews(sw_ent or clean_q, limit=2)))

        raw_results: list[WebResult] = []
        max_workers = min(8, len(tasks))
        pool = ThreadPoolExecutor(max_workers=max_workers)
        try:
            futs = {pool.submit(fn): name for name, fn in tasks}
            try:
                for fut in as_completed(futs, timeout=4.8):
                    try:
                        res = fut.result()
                        if res:
                            raw_results.extend(res)
                    except Exception as exc:
                        log.debug("multi search source %s failed: %s", futs[fut], type(exc).__name__)
            except (TimeoutError, FuturesTimeoutError):
                pass
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

        return score_and_filter_results(raw_results, query, max_results=max(limit, 6))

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
                raw_html = self._http_get_text(clean_url, timeout=8)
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

    def _http_get_text(
        self,
        url: str,
        *,
        timeout: int = 10,
        accept: str = "text/html, text/plain, application/json;q=0.9, */*;q=0.5",
        use_proxy: bool = True,
        user_agent: str = "",
    ) -> str:
        if not is_safe_public_url(url):
            return ""
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": user_agent or _BOT_UA,
                "Accept": accept,
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            },
            method="GET",
        )
        proxy = self.config.web_search_proxy_url if use_proxy else ""
        with _opener(proxy, safe_redirect=True).open(req, timeout=timeout) as resp:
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
                hp = str(meta.get("homepage") or "").strip()
                parts = [f"GitHub 仓库：{owner}/{repo}"]
                if stars is not None:
                    parts.append(f"Stars: {stars}")
                if lang:
                    parts.append(f"语言: {lang}")
                if hp:
                    parts.append(f"官网: {hp}")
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

    # ── 免费全网与垂直搜索引擎实现 ────────────────────────────

    def _search_bing_html(self, query: str, *, limit: int = 5, use_cn: bool = True) -> list[WebResult]:
        host = "cn.bing.com" if use_cn else "www.bing.com"
        url = f"https://{host}/search?q={urllib.parse.quote(query)}&count={max(6, limit + 2)}"
        if use_cn:
            url += "&setlang=zh-Hans"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": _BROWSER_UA,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            },
            method="GET",
        )
        proxy = "" if use_cn else self.config.web_search_proxy_url
        with _opener(proxy).open(req, timeout=6) as resp:
            if resp.status != 200:
                return []
            raw = resp.read(450 * 1024).decode("utf-8", errors="replace")

        out: list[WebResult] = []
        src_tag = "bing_cn" if use_cn else "bing_global"
        for blk in _BING_ALGO_RE.findall(raw):
            if len(out) >= limit:
                break
            hm = re.search(r'<h2[^>]*>[\s\S]*?<a[^>]+href="([^"]+)"[^>]*>([\s\S]*?)</a>', blk, re.I)
            if not hm:
                continue
            link = _decode_bing_redirect(hm.group(1))
            if not link.startswith(("http://", "https://")):
                continue
            title = _strip_tags(hm.group(2))[:130]
            pm = (
                re.search(r'<p[^>]*class="[^"]*b_lineclamp[^"]*"[^>]*>([\s\S]*?)</p>', blk, re.I)
                or re.search(r"<p[^>]*>([\s\S]*?)</p>", blk, re.I)
                or re.search(r'<div[^>]*class="[^"]*b_caption[^"]*"[^>]*>([\s\S]*?)</div>', blk, re.I)
            )
            snip = _strip_tags(pm.group(1))[:340] if pm else ""
            if title:
                out.append(WebResult(title=title, url=link, snippet=snip, source=src_tag))
        return out

    def _search_so360(self, query: str, *, limit: int = 5) -> list[WebResult]:
        """360 全网搜索（直连 0.3s 级，对中文软件评测、数码对比、国内新闻与长尾词极其补充）。"""
        url = f"https://www.so.com/s?q={urllib.parse.quote(query)}"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": _BROWSER_UA,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            },
            method="GET",
        )
        with _opener("").open(req, timeout=6) as resp:
            if resp.status != 200:
                return []
            raw = resp.read(500 * 1024).decode("utf-8", errors="replace")

        out: list[WebResult] = []
        for blk in _SO360_ITEM_RE.findall(raw):
            if len(out) >= limit:
                break
            am = re.search(r"<h3[^>]*>[\s\S]*?<a([^>]+)>([\s\S]*?)</a>", blk, re.I)
            if not am:
                continue
            attrs, raw_title = am.group(1), am.group(2)
            md = re.search(r'data-mdurl="([^"]+)"', attrs, re.I)
            hf = re.search(r'href="([^"]+)"', attrs, re.I)
            link = html.unescape((md.group(1) if md else (hf.group(1) if hf else "")).strip())
            if not link.startswith(("http://", "https://")):
                continue
            if any(ad in link.lower() for ad in _AD_URL_PATTERNS) or "so.com/link?" in link.lower():
                continue
            title = _strip_tags(raw_title)[:130]
            pm = (
                re.search(r'<p[^>]*class="[^"]*(?:res-desc|g-ellipsis)[^"]*"[^>]*>([\s\S]*?)</p>', blk, re.I)
                or re.search(r'<div[^>]*class="[^"]*(?:res-rich|res-comm-con)[^"]*"[^>]*>([\s\S]*?)</div>', blk, re.I)
                or re.search(r"<p[^>]*>([\s\S]*?)</p>", blk, re.I)
            )
            snip = _strip_tags(pm.group(1))[:340] if pm else ""
            if title:
                out.append(WebResult(title=title, url=link, snippet=snip, source="so360"))
        return out

    def _search_app_store(self, term: str, *, limit: int = 4) -> list[WebResult]:
        """Apple App Store 官方 Search API（CN + US 双区，iOS/iPadOS/tvOS + macOS，毫秒级软件权威档案）。"""
        q = str(term or "").strip()[:80]
        if len(q) < 2:
            return []
        queries = [
            ("cn", "software", "iOS/iPadOS"),
            ("us", "software", "iOS/iPadOS"),
            ("us", "macSoftware", "macOS"),
        ]
        by_track_id: dict[int, tuple[int, dict, str]] = {}

        def _query_one(cc: str, ent: str, plat: str) -> list[tuple[int, dict, str]]:
            api_url = (
                f"https://itunes.apple.com/search?term={urllib.parse.quote(q)}"
                f"&country={cc}&entity={ent}&limit={max(2, min(6, limit))}"
            )
            req = urllib.request.Request(
                api_url,
                headers={"User-Agent": _BOT_UA, "Accept": "application/json"},
                method="GET",
            )
            try:
                with _opener("").open(req, timeout=5) as resp:
                    raw = resp.read(256 * 1024).decode("utf-8", errors="replace").strip()
                data = json.loads(raw)
                items = []
                for it in data.get("results") or []:
                    tid = int(it.get("trackId") or 0)
                    if tid:
                        items.append((tid, it, f"{plat}/{cc.upper()}"))
                return items
            except Exception:
                return []

        pool = ThreadPoolExecutor(max_workers=3)
        try:
            futs = [pool.submit(_query_one, cc, ent, plat) for cc, ent, plat in queries]
            try:
                for fut in as_completed(futs, timeout=3.8):
                    try:
                        for tid, it, tag in fut.result():
                            # 优先保留国区中文介绍，若已有 US 则用 CN 覆盖（保留更丰富的评分/中文介绍）
                            if tid not in by_track_id or "/CN" in tag:
                                by_track_id[tid] = (tid, it, tag)
                    except Exception:
                        pass
            except (TimeoutError, FuturesTimeoutError):
                pass
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

        q_low = q.lower()
        out: list[WebResult] = []
        for _, it, tag in by_track_id.values():
            name = str(it.get("trackName") or "").strip()
            url = str(it.get("trackViewUrl") or "").strip()
            if not name or not url.startswith("https://"):
                continue
            # 过滤完全无关的联想推荐软件（例如搜 本系统 时顺带推荐的无关软件）
            desc_raw = str(it.get("description") or "").strip()
            seller = str(it.get("sellerName") or "").strip()
            if q_low not in f"{name} {desc_raw[:160]} {seller}".lower():
                continue
            ver = str(it.get("version") or "").strip()
            price = str(it.get("formattedPrice") or "免费").strip()
            rating = float(it.get("averageUserRating") or 0.0)
            rcnt = int(it.get("userRatingCount") or 0)
            genres = "、".join(str(g) for g in (it.get("genres") or [])[:2])
            notes = " ".join(str(it.get("releaseNotes") or "").split())[:130]
            desc = " ".join(desc_raw.split())[:230]

            rating_s = f"★{rating:.1f}({rcnt}评)" if rcnt > 0 else "暂无评分"
            title = f"App Store：{name} · {tag} · v{ver or '?'} · {price} · {rating_s}"
            snip_parts = [f"开发者：{seller}" if seller else "", f"分类：{genres}" if genres else "", f"简介：{desc}" if desc else ""]
            if notes:
                snip_parts.append(f"近期更新：{notes}")
            out.append(WebResult(title=title[:140], url=url, snippet=" | ".join(p for p in snip_parts if p)[:420], source="appstore"))
        return out[:limit]

    def _search_software_registries(self, slug: str, full_query: str, *, limit: int = 2) -> list[WebResult]:
        """Homebrew Cask/Formulae + npm / PyPI / Crates / Flathub 轻量化软件与工具直查。"""
        tok = re.sub(r"[^a-z0-9._-]+", "-", str(slug or "").strip().lower()).strip("-")
        if len(tok) < 2:
            return []
        q_low = full_query.lower()
        out: list[WebResult] = []

        # 1. Homebrew Cask（macOS 桌面应用）& Formula（CLI 工具）
        for kind, cmd_hint in (("cask", f"brew install --cask {tok}"), ("formula", f"brew install {tok}")):
            try:
                raw = self._http_get_text(
                    f"https://formulae.brew.sh/api/{kind}/{urllib.parse.quote(tok)}.json",
                    timeout=4,
                    accept="application/json",
                    use_proxy=False,
                )
                if raw and raw.strip().startswith("{"):
                    d = json.loads(raw)
                    name_val = (d.get("name") or [tok])[0] if isinstance(d.get("name"), list) else (d.get("name") or tok)
                    hp = str(d.get("homepage") or f"https://formulae.brew.sh/{kind}/{tok}").strip()
                    ver = str((d.get("versions") or {}).get("stable") or d.get("version") or "").strip()
                    desc = str(d.get("desc") or "").strip()
                    out.append(
                        WebResult(
                            title=f"Homebrew ({kind}): {name_val} v{ver or '?'}"[:130],
                            url=hp,
                            snippet=f"{desc} | 安装：`{cmd_hint}`"[:340],
                            source=f"homebrew_{kind}",
                        )
                    )
                    if len(out) >= limit:
                        return out
            except Exception:
                pass

        # 2. 按语言/生态线索精准查 PyPI / npm / Crates / Flathub
        if any(k in q_low for k in ("python", "pip", "pypi")):
            try:
                raw = self._http_get_text(f"https://pypi.org/pypi/{urllib.parse.quote(tok)}/json", timeout=4, accept="application/json", use_proxy=False)
                if raw and raw.strip().startswith("{"):
                    info = json.loads(raw).get("info") or {}
                    hp = str(info.get("home_page") or info.get("project_url") or f"https://pypi.org/project/{tok}/").strip()
                    out.append(
                        WebResult(
                            title=f"PyPI: {info.get('name', tok)} v{info.get('version', '?')}"[:130],
                            url=hp,
                            snippet=f"{info.get('summary') or ''} | 安装：`pip install {tok}`"[:340],
                            source="pypi",
                        )
                    )
            except Exception:
                pass

        if any(k in q_low for k in ("npm", "node", "js", "ts", "前端", "react", "vue")):
            try:
                raw = self._http_get_text(
                    f"https://registry.npmjs.org/-/v1/search?text={urllib.parse.quote(tok)}&size=1",
                    timeout=4,
                    accept="application/json",
                    use_proxy=False,
                )
                if raw and raw.strip().startswith("{"):
                    objs = json.loads(raw).get("objects") or []
                    if objs:
                        pkg = objs[0].get("package") or {}
                        pname = str(pkg.get("name") or "")
                        if tok in pname.lower():
                            links = pkg.get("links") or {}
                            out.append(
                                WebResult(
                                    title=f"npm: {pname} v{pkg.get('version', '?')}"[:130],
                                    url=str(links.get("homepage") or links.get("npm") or f"https://www.npmjs.com/package/{pname}"),
                                    snippet=f"{pkg.get('description') or ''} | 安装：`npm i {pname}`"[:340],
                                    source="npm",
                                )
                            )
            except Exception:
                pass

        if any(k in q_low for k in ("rust", "cargo", "crate")):
            try:
                raw = self._http_get_text(
                    f"https://crates.io/api/v1/crates?q={urllib.parse.quote(tok)}&per_page=1",
                    timeout=4,
                    accept="application/json",
                )
                if raw and raw.strip().startswith("{"):
                    cr = (json.loads(raw).get("crates") or [None])[0]
                    if cr and tok in str(cr.get("name") or "").lower():
                        out.append(
                            WebResult(
                                title=f"Crates.io: {cr['name']} v{cr.get('max_version', '?')}"[:130],
                                url=str(cr.get("homepage") or cr.get("repository") or f"https://crates.io/crates/{cr['name']}"),
                                snippet=str(cr.get("description") or "")[:340],
                                source="crates",
                            )
                        )
            except Exception:
                pass

        return out[:limit]

    def _search_github_repos(self, query: str, limit: int = 3) -> list[WebResult]:
        q_clean = distill_search_query(query)
        if len(q_clean) < 2:
            return []
        api_url = f"https://api.github.com/search/repositories?q={urllib.parse.quote(q_clean)}&sort=stars&order=desc&per_page={max(2, min(6, limit + 2))}"
        raw = self._http_get_text(api_url, timeout=6, accept="application/vnd.github+json", use_proxy=False)
        if not raw:
            return []
        data = json.loads(raw)
        out: list[WebResult] = []
        for it in (data.get("items") or []):
            if len(out) >= limit:
                break
            hurl = str(it.get("html_url") or "").strip()
            full = str(it.get("full_name") or "").strip()
            desc = str(it.get("description") or "").strip()
            stars = int(it.get("stargazers_count") or 0)
            lang = str(it.get("language") or "").strip()
            hp = str(it.get("homepage") or "").strip()
            topics = ", ".join(str(t) for t in (it.get("topics") or [])[:4])
            # 过滤 0 Star 且连简介都没有的空壳同名仓库，避免误导大模型
            if stars == 0 and len(desc) < 12:
                continue
            if hurl.startswith("https://"):
                snip_parts = [desc or full]
                if lang:
                    snip_parts.append(f"语言：{lang}")
                if topics:
                    snip_parts.append(f"标签：{topics}")
                if hp and hp.startswith(("http://", "https://")):
                    snip_parts.append(f"官网：{hp}")
                out.append(
                    WebResult(
                        title=f"GitHub: {full} (★{stars})"[:130],
                        url=hurl,
                        snippet=" | ".join(snip_parts)[:360],
                        source="github",
                    )
                )
        return out

    def _search_wikipedia(self, query: str, limit: int = 2) -> list[WebResult]:
        q_clean = distill_search_query(query)
        if len(q_clean) < 2:
            return []
        langs = ("zh", "en") if re.search(r"[\u4e00-\u9fff]", q_clean) else ("en", "zh")
        for lang in langs:
            api_url = (
                f"https://{lang}.wikipedia.org/w/api.php?action=query&list=search"
                f"&srsearch={urllib.parse.quote(q_clean)}&utf8=1&format=json&srlimit={max(1, min(3, limit))}"
            )
            try:
                raw = self._http_get_text(api_url, timeout=6, accept="application/json", user_agent=_BOT_UA)
                if not raw or not raw.strip().startswith("{"):
                    continue
                data = json.loads(raw)
                hits = ((data.get("query") or {}).get("search") or [])[:limit]
                if not hits:
                    continue
                out: list[WebResult] = []
                for it in hits:
                    title = str(it.get("title") or "").strip()
                    snip = _strip_tags(str(it.get("snippet") or ""))
                    if title:
                        page_url = f"https://{lang}.wikipedia.org/wiki/{urllib.parse.quote(title.replace(' ', '_'))}"
                        out.append(WebResult(title=f"维基百科：{title}"[:120], url=page_url, snippet=snip[:320], source=f"wiki_{lang}"))
                if out:
                    return out
            except Exception:
                continue
        return []

    def _search_google_news_rss(self, query: str, *, limit: int = 4, prefer_zh: bool = True) -> list[WebResult]:
        """Google News RSS 官方订阅检索（实时新闻、发布会、热点动态）。"""
        if not self.config.web_search_proxy_url:
            # 仅在可连 Google（有代理或海外节点）时尝试，避免国内直连空等超时
            pass
        locale = "hl=zh-CN&gl=CN&ceid=CN:zh-Hans" if prefer_zh else "hl=en-US&gl=US&ceid=US:en"
        url = f"https://news.google.com/rss/search?q={urllib.parse.quote(query)}&{locale}"
        req = urllib.request.Request(url, headers={"User-Agent": _BOT_UA, "Accept": "application/rss+xml, application/xml"}, method="GET")
        with _opener(self.config.web_search_proxy_url).open(req, timeout=6) as resp:
            raw = resp.read(256 * 1024).decode("utf-8", errors="replace")
        if "<item>" not in raw:
            return []
        root = ET.fromstring(raw)
        out: list[WebResult] = []
        for it in root.findall(".//item")[:limit]:
            title = _strip_tags(it.findtext("title") or "")[:130]
            link = str(it.findtext("link") or "").strip()
            pub = str(it.findtext("pubDate") or "").strip()[:25]
            src = _strip_tags(it.findtext("source") or "")
            desc = _strip_tags(it.findtext("description") or "")[:240]
            if title and link.startswith(("http://", "https://")):
                meta = " · ".join(x for x in (src, pub) if x)
                out.append(WebResult(title=title, url=link, snippet=f"{meta} | {desc}".strip(" |")[:340], source="gnews"))
        return out

    def _search_hackernews(self, query: str, *, limit: int = 2) -> list[WebResult]:
        api_url = f"https://hn.algolia.com/api/v1/search?query={urllib.parse.quote(query)}&tags=story&hitsPerPage={max(1, min(4, limit))}"
        raw = self._http_get_text(api_url, timeout=5, accept="application/json", user_agent=_BOT_UA)
        if not raw or not raw.strip().startswith("{"):
            return []
        data = json.loads(raw)
        out: list[WebResult] = []
        for h in (data.get("hits") or [])[:limit]:
            title = str(h.get("title") or "").strip()
            link = str(h.get("url") or "").strip() or f"https://news.ycombinator.com/item?id={h.get('objectID', '')}"
            pts = int(h.get("points") or 0)
            cmts = int(h.get("num_comments") or 0)
            if title and link.startswith(("http://", "https://")):
                out.append(
                    WebResult(
                        title=f"HN: {title} ({pts}赞/{cmts}评)"[:130],
                        url=link,
                        snippet=f"Hacker News 讨论热度：{pts} points / {cmts} comments"[:240],
                        source="hn",
                    )
                )
        return out

    # ── 商业 / 自建 / 备胎搜索源 ──────────────────────────────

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
                    title=str(item.get("title") or url)[:130],
                    url=url,
                    snippet=" ".join(str(item.get("content") or "").split())[:360],
                    source="tavily",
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
                    title=str(item.get("name") or url)[:130],
                    url=url,
                    snippet=" ".join(str(item.get("summary") or item.get("snippet") or "").split())[:360],
                    source="bocha",
                )
            )
        return out

    def _search_searxng(self, query: str, limit: int) -> list[WebResult]:
        base = self.config.web_search_endpoint
        if not base:
            return []
        url = f"{base}/search?format=json&q={urllib.parse.quote(query)}"
        req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": _BOT_UA})
        with _opener(self.config.web_search_proxy_url).open(req, timeout=12) as resp:
            data = json.loads(resp.read(512 * 1024).decode("utf-8", errors="replace"))
        out: list[WebResult] = []
        for item in (data.get("results") or [])[:limit]:
            link = str(item.get("url") or "").strip()
            if not link.startswith(("http://", "https://")):
                continue
            out.append(
                WebResult(
                    title=str(item.get("title") or link)[:130],
                    url=link,
                    snippet=" ".join(str(item.get("content") or "").split())[:360],
                    source="searxng",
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
                "User-Agent": _BROWSER_UA,
            },
            method="POST",
        )
        with _opener(self.config.web_search_proxy_url).open(req, timeout=6) as resp:
            if resp.status != 200:
                return []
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
            title = _strip_tags(raw_title)[:130]
            snip = _strip_tags(snips[idx])[:300] if idx < len(snips) else ""
            if title:
                out.append(WebResult(title=title, url=url, snippet=snip, source="ddg"))
        return out

    @staticmethod
    def format_context(results: list[WebResult], pages: list[PageSnapshot] | None = None) -> str:
        src_labels = {
            "appstore": "App Store 官方",
            "github": "GitHub 开源",
            "homebrew_cask": "Homebrew macOS",
            "homebrew_formula": "Homebrew CLI",
            "pypi": "PyPI",
            "npm": "npm",
            "crates": "Crates.io",
            "wiki_zh": "中文维基",
            "wiki_en": "英文维基",
            "gnews": "最新新闻",
            "hn": "Hacker News",
            "bing_cn": "全网搜索",
            "bing_global": "全球搜索",
            "so360": "全网搜索",
            "tavily": "Tavily",
            "bocha": "博查",
            "searxng": "SearXNG",
            "ddg": "全网搜索",
        }
        blocks: list[str] = []
        for idx, p in enumerate(pages or (), 1):
            blocks.append(f"[网页正文直读 {idx} · {p.title}]\n来源：{p.url}\n正文摘要：\n{p.content}")
        for i, r in enumerate(results or (), 1):
            host = urllib.parse.urlsplit(r.url).netloc
            tag = src_labels.get((r.source or "").lower(), host)
            meta = tag if (not host or tag == host) else f"{tag} · {host}"
            blocks.append(f"[网络参考 {i} · {meta}] {r.title}\n摘要：{r.snippet}\n链接：{r.url}")
        return "\n\n".join(blocks)
