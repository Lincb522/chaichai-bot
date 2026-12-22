"""柴柴多语言自动识别、同语自然回复与主人私聊翻译/回复建议助手（纯标准库，零私有依赖）。

能力：
1. 高精度多语言识别（英/日/韩/俄/乌/法/德/西/葡/意/阿/泰/越/土等），严格避免把中文技术讨论（如「Emby 开 HDR 报错 401」）误判为外语。
2. 为 LLM 构造地道同语回复铁律（保留当前人设性格与情感温度，绝不机翻腔）。
3. 后台异步生成发给主人的「外语翻译 + 柴柴已回内容中文对照 + 2–3 条同语言可直接复制的回复建议及中文解释」私聊卡片。
"""
from __future__ import annotations

from dataclasses import dataclass
import html
import re
from typing import Any


@dataclass(frozen=True)
class LanguageDetection:
    code: str            # zh | en | ja | ko | ru | uk | fr | de | es | pt | it | ar | th | vi | tr
    name_zh: str         # 中文语言名，如 英语 / 日语
    native_name: str     # 原生语言名，如 English / 日本語
    is_foreign: bool     # 是否非中文外语
    confidence: float    # 0.0 ~ 1.0


_LANG_META: dict[str, tuple[str, str]] = {
    "zh": ("中文", "中文"),
    "en": ("英语", "English"),
    "ja": ("日语", "日本語"),
    "ko": ("韩语", "한국어"),
    "ru": ("俄语", "Русский"),
    "uk": ("乌克兰语", "Українська"),
    "fr": ("法语", "Français"),
    "de": ("德语", "Deutsch"),
    "es": ("西班牙语", "Español"),
    "pt": ("葡萄牙语", "Português"),
    "it": ("意大利语", "Italiano"),
    "ar": ("阿拉伯语", "العربية"),
    "th": ("泰语", "ภาษาไทย"),
    "vi": ("越南语", "Tiếng Việt"),
    "tr": ("土耳其语", "Türkçe"),
}

_STRIP_NOISE_RE = re.compile(
    r"(?:```.*?```|`[^`\n]+`|https?://\S+|@[A-Za-z0-9_]{2,}|/[a-zA-Z0-9_]+(?:@[a-zA-Z0-9_]+)?)",
    re.S,
)
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_JA_KANA_RE = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff]")
_KO_HANGUL_RE = re.compile(r"[\uac00-\ud7af\u1100-\u11ff\u3130-\u318f]")
_CYRILLIC_RE = re.compile(r"[\u0400-\u04ff]")
_UK_CHARS_RE = re.compile(r"[іїєґІЇЄҐ]")
_ARABIC_RE = re.compile(r"[\u0600-\u06ff]")
_THAI_RE = re.compile(r"[\u0e00-\u0e7f]")
_VI_DIACRITICS_RE = re.compile(r"[ăâđêôơưĂÂĐÊÔƠƯàáảãạằắẳẵặầấẩẫậèéẻẽẹềếểễệìíỉĩịòóỏõọồốổỗộờớởỡợùúủũụừứửữựỳýỷỹỵ]")
_LATIN_WORD_RE = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿĀ-žḀ-ỿ]+(?:'[A-Za-z]+)?")

# 中文群里常单独冒出来的非外语短词/技术词（绝不误判成老外发英文）
_LATIN_TECH_OR_SLANG_IGNORE = frozenset(
    {
        "ok", "okay", "yes", "no", "hi", "hey", "yo", "lol", "lmao", "omg", "wtf", "nb", "yyds",
        "thx", "ty", "gg", "emo", "bug", "pro", "vip", "ios", "tvos", "macos", "ipad", "iphone",
        "emby", "plex", "jellyfin", "hdr", "sdr", "dolby", "atmos", "webdav", "smb", "nas", "docker",
        "nginx", "caddy", "http", "https", "api", "llm", "gpt", "claude", "gemini", "deepseek",
        "test", "demo", "beta", "alpha", "tf", "testflight", "trakt", "tmdb", "imdb", "mpv",
        "flac", "mp3", "aac", "mkv", "mp4", "iso", "remux", "4k", "8k", "1080p", "720p", "wifi",
        "vpn", "proxy", "cf", "cdn", "dns", "ssh", "git", "github", "python", "swift", "js", "ts",
        "chaichai", "bot", "admin", "owner", "ping", "pong", "nice", "cool", "good", "wow", "hh",
    }
)

# 明确单语打招呼/感谢短句（即便只有 1 个词也可认出外语）
_SINGLE_FOREIGN_WORDS: dict[str, str] = {
    "hello": "en",
    "bonjour": "fr",
    "bonsoir": "fr",
    "merci": "fr",
    "salut": "fr",
    "hallo": "de",
    "danke": "de",
    "guten": "de",
    "hola": "es",
    "gracias": "es",
    "buenas": "es",
    "obrigado": "pt",
    "obrigada": "pt",
    "ciao": "it",
    "grazie": "it",
    "merhaba": "tr",
    "teşekkürler": "tr",
}

_LATIN_STOPWORDS: dict[str, frozenset[str]] = {
    "fr": frozenset({"bonjour", "merci", "salut", "vous", "nous", "avec", "pour", "dans", "est", "sont", "pas", "une", "les", "des", "que", "qui", "quoi", "comment", "pourquoi", "suis", "fait", "très", "bien", "mais", "c'est", "j'ai", "je"}),
    "de": frozenset({"hallo", "danke", "bitte", "und", "oder", "nicht", "ich", "du", "wir", "ihr", "sie", "ist", "sind", "war", "habe", "haben", "kann", "wie", "was", "warum", "ein", "eine", "der", "die", "das", "mit", "für", "auf", "auch", "sehr", "gut"}),
    "es": frozenset({"hola", "gracias", "por", "favor", "que", "qué", "como", "cómo", "donde", "dónde", "cuando", "para", "con", "sin", "pero", "porque", "esto", "esta", "está", "son", "muy", "bien", "buenas", "buenos", "tengo", "puedo", "ayuda", "hola", "los", "las", "una", "uno"}),
    "pt": frozenset({"olá", "ola", "obrigado", "obrigada", "você", "voce", "não", "nao", "sim", "como", "para", "com", "uma", "umas", "uns", "isso", "está", "esta", "muito", "bom", "boa", "ajuda", "tenho", "posso", "por", "que", "também", "tambem"}),
    "it": frozenset({"ciao", "grazie", "prego", "come", "dove", "quando", "perché", "perche", "questo", "questa", "sono", "siamo", "molto", "bene", "aiuto", "posso", "non", "che", "con", "per", "una", "gli", "delle"}),
    "tr": frozenset({"merhaba", "selam", "teşekkür", "teşekkürler", "nasıl", "nasılsın", "nedir", "neden", "evet", "hayır", "lütfen", "için", "bir", "bu", "ve", "ile", "çok", "güzel", "yardım", "istiyorum"}),
    "vi": frozenset({"xin", "chào", "cảm", "ơn", "không", "được", "của", "cho", "với", "này", "như", "thế", "nào", "tôi", "bạn", "mình", "giúp", "rất", "nhiều"}),
}


def detect_message_language(text: str, *, bot_aliases: tuple[str, ...] = ()) -> LanguageDetection:
    """精准识别消息主语言；中文夹杂英文技术词返回 zh，绝不误触发外语模式。"""
    src = str(text or "").strip()
    if not src:
        return LanguageDetection("zh", "中文", "中文", False, 1.0)

    # 剥离 URL、代码块、@提及、命令与机器人唤醒词
    cleaned = _STRIP_NOISE_RE.sub(" ", src)
    for alias in bot_aliases:
        a = str(alias or "").strip()
        if a:
            cleaned = re.sub(re.escape(a), " ", cleaned, flags=re.I)
    cleaned = " ".join(cleaned.split()).strip()
    if not cleaned:
        return LanguageDetection("zh", "中文", "中文", False, 1.0)

    cjk_n = len(_CJK_RE.findall(cleaned))
    kana_n = len(_JA_KANA_RE.findall(cleaned))
    hangul_n = len(_KO_HANGUL_RE.findall(cleaned))
    cyr_n = len(_CYRILLIC_RE.findall(cleaned))
    arab_n = len(_ARABIC_RE.findall(cleaned))
    thai_n = len(_THAI_RE.findall(cleaned))
    latin_words = _LATIN_WORD_RE.findall(cleaned)
    latin_chars = sum(len(w) for w in latin_words)
    total_alpha = cjk_n + kana_n + hangul_n + cyr_n + arab_n + thai_n + latin_chars
    if total_alpha <= 0:
        return LanguageDetection("zh", "中文", "中文", False, 1.0)

    # 1. 日语（含平/片假名，即便同时有大量汉字也能与中文精准区分）
    if kana_n >= 2 or (kana_n >= 1 and cjk_n + kana_n >= 3 and kana_n / max(1, cjk_n + kana_n) >= 0.12):
        if (kana_n + cjk_n) / total_alpha >= 0.35:
            return LanguageDetection("ja", *_LANG_META["ja"], True, 0.96)

    # 2. 韩语（谚文）
    if hangul_n >= 2 and hangul_n / total_alpha >= 0.35:
        return LanguageDetection("ko", *_LANG_META["ko"], True, 0.97)

    # 3. 西里尔语系（俄语 / 乌克兰语）
    if cyr_n >= 3 and cyr_n / total_alpha >= 0.45:
        code = "uk" if _UK_CHARS_RE.search(cleaned) else "ru"
        return LanguageDetection(code, *_LANG_META[code], True, 0.95)

    # 4. 阿拉伯语 / 泰语
    if arab_n >= 3 and arab_n / total_alpha >= 0.45:
        return LanguageDetection("ar", *_LANG_META["ar"], True, 0.95)
    if thai_n >= 3 and thai_n / total_alpha >= 0.45:
        return LanguageDetection("th", *_LANG_META["th"], True, 0.95)

    # 5. 中文优先防误判：
    # 只要含 >=2 个汉字（且上面已排除日文假名），除非同时包含较长外语完整句（>=6 个拉丁词且汉字极少），一律判为中文
    if cjk_n >= 3 and (cjk_n / total_alpha >= 0.15 or len(latin_words) < 6):
        return LanguageDetection("zh", *_LANG_META["zh"], False, 0.95)
    if cjk_n >= 2 and len(latin_words) < 6:
        return LanguageDetection("zh", *_LANG_META["zh"], False, 0.92)
    if cjk_n >= 1 and latin_chars < 10:
        return LanguageDetection("zh", *_LANG_META["zh"], False, 0.90)

    # 6. 拉丁语系（英/法/德/西/葡/意/越/土）
    if latin_chars >= 4 and latin_chars / total_alpha >= 0.70:
        low_words = [w.lower() for w in latin_words]
        non_tech = [w for w in low_words if w not in _LATIN_TECH_OR_SLANG_IGNORE and len(w) >= 2]

        # 越南语特有变音字母
        vi_marks = len(_VI_DIACRITICS_RE.findall(cleaned))
        if vi_marks >= 2 and len(low_words) >= 2:
            return LanguageDetection("vi", *_LANG_META["vi"], True, 0.93)

        # 单个非中文打招呼词（如 Bonjour / Gracias / Hallo）
        if len(low_words) == 1:
            sw = _SINGLE_FOREIGN_WORDS.get(low_words[0])
            if sw:
                return LanguageDetection(sw, *_LANG_META[sw], True, 0.85)
            return LanguageDetection("zh", *_LANG_META["zh"], False, 0.70)

        # 过滤纯技术短词组合（如 "Emby HDR 4K" / "Docker Nginx"）
        if len(non_tech) == 0:
            return LanguageDetection("zh", *_LANG_META["zh"], False, 0.85)
        if len(low_words) <= 2 and len(non_tech) <= 1 and low_words[0] not in _SINGLE_FOREIGN_WORDS:
            return LanguageDetection("zh", *_LANG_META["zh"], False, 0.80)

        # 用特征字符 + 功能停用词打分细分子语种
        scores: dict[str, float] = {k: 0.0 for k in _LATIN_STOPWORDS}
        w_set = set(low_words)
        for lang_code, stops in _LATIN_STOPWORDS.items():
            scores[lang_code] += 2.0 * len(w_set & stops)
        if re.search(r"[¿¡ñÑ]", cleaned):
            scores["es"] += 4.0
        if re.search(r"[ßäöüÄÖÜ]", cleaned):
            scores["de"] += 3.5
        if re.search(r"[çœæéèêëàùîïô]", cleaned, re.I):
            scores["fr"] += 1.8
        if re.search(r"[ãõçêôáéíóú]", cleaned, re.I):
            scores["pt"] += 1.4
        if re.search(r"[ğşışİçöü]", cleaned):
            scores["tr"] += 2.5

        best_code, best_score = max(scores.items(), key=lambda kv: kv[1])
        if best_score >= 3.0:
            return LanguageDetection(best_code, *_LANG_META[best_code], True, 0.90)
        return LanguageDetection("en", *_LANG_META["en"], True, 0.88)

    return LanguageDetection("zh", *_LANG_META["zh"], False, 0.80)


def build_multilingual_reply_directive(lang: LanguageDetection, *, persona_name: str = "") -> str:
    """构造注入给 LLM 的多语言同语回复铁律。"""
    if not lang.is_foreign:
        return ""
    pname = f"「{persona_name}」" if persona_name else "当前人设"
    return (
        f"【多语言同语回复铁律（最高优先级）】\n"
        f"- 对方正在使用 **{lang.name_zh}（{lang.native_name}）** 与你交流！\n"
        f"- 你必须**全程使用地道、自然的 {lang.name_zh}（{lang.native_name}）** 直接回复对方，绝不要切回中文，也不要附带中文翻译。\n"
        f"- 把 {pname} 的性格底色（活泼/毒舌/温柔/傲娇/热心等）和真人群友的松弛口语感，自然地融入 {lang.native_name} 表达里，不要写生硬机翻或官方客服腔；代码、版本号、专有名词保留原样。"
    )


OWNER_TRANSLATION_ADVISOR_PROMPT = """你是主人身边的跨语言沟通私人助理。
刚刚有一位使用外语的群友/用户在 Telegram 发了消息。请你给主人整理一份极度实用、拿来就能直接回复的中文简报，**只输出一个合法 JSON 对象**（禁止 Markdown 代码块标记或多余文字）：

{
  "translation_zh": "准确、地道、结合上下文的中文翻译（口语自然，保留原语气）",
  "intent_summary": "一句话点破对方想干嘛/当下情绪（不超过 28 字）",
  "bot_reply_zh": "若输入中附带了柴柴已回复的外语内容，翻成简洁中文方便主人核对；若无则留空字符串",
  "suggestions": [
    {
      "tone": "简短风格标签，如 友好直接版 / 热情详细版 / 轻松接地气版",
      "reply_text": "用对方同语言写出的地道自然回复原文（主人可直接复制发出去，绝不要带引号或中文）",
      "explanation_zh": "中文解释：直译意思 + 语气拿捏 + 适合什么场景发（20-55字）"
    }
  ]
}

要求：
1. `suggestions` 必须给出 **2 到 3 条**风格有区分度的回复建议，且 `reply_text` 必须严格使用**与对方相同的目标语言**，地道自然像真人母语者，绝不写机械翻译腔。
2. 如果对方在问具体问题或反馈情况，至少 1 条建议给出积极跟进/询问细节的实用回应；如果对方是在打招呼、夸赞或闲聊，则给自然热络的寒暄建议。
3. 绝不捏造不存在的承诺、价格或内部隐私信息。"""


def generate_owner_translation_advice(
    llm: Any,
    *,
    lang: LanguageDetection,
    original_text: str,
    bot_reply_text: str = "",
    recent_context: str = "",
    sender_name: str = "",
) -> dict[str, Any]:
    """调用 LLM 生成外语翻译与 2–3 条同语言回复建议及中文解释。"""
    parts = [
        f"目标外语：{lang.name_zh}（{lang.native_name} / code={lang.code}）",
        f"发言人：{sender_name or '群友'}",
        f"对方原消息：\n{str(original_text or '').strip()[:1200]}",
    ]
    if bot_reply_text:
        parts.append(f"柴柴已用 {lang.native_name} 自动回复给对方的内容：\n{str(bot_reply_text).strip()[:900]}")
    if recent_context:
        parts.append(f"最近聊天背景（仅供参考）：\n{str(recent_context).strip()[:700]}")

    parsed: dict[str, Any] = {}
    if getattr(llm, "ready", False):
        try:
            res = llm.chat_json(
                [
                    {"role": "system", "content": OWNER_TRANSLATION_ADVISOR_PROMPT},
                    {"role": "user", "content": "\n\n".join(parts)},
                ],
                timeout_sec=18,
            )
            if isinstance(res, dict):
                parsed = res
        except Exception:
            parsed = {}

    translation_zh = str(parsed.get("translation_zh") or "").strip()
    intent_summary = str(parsed.get("intent_summary") or "").strip()
    bot_reply_zh = str(parsed.get("bot_reply_zh") or "").strip()
    raw_sugs = parsed.get("suggestions") if isinstance(parsed.get("suggestions"), list) else []
    suggestions: list[dict[str, str]] = []
    for item in raw_sugs[:3]:
        if not isinstance(item, dict):
            continue
        rt = str(item.get("reply_text") or "").strip()
        ex = str(item.get("explanation_zh") or "").strip()
        tn = str(item.get("tone") or "推荐回复").strip()[:16]
        if rt:
            suggestions.append({"tone": tn, "reply_text": rt, "explanation_zh": ex})
    return {
        "translation_zh": translation_zh,
        "intent_summary": intent_summary,
        "bot_reply_zh": bot_reply_zh,
        "suggestions": suggestions,
    }


def render_owner_translation_dm_html(
    *,
    lang: LanguageDetection,
    chat_title: str,
    sender_name: str,
    sender_username: str = "",
    original_text: str,
    bot_reply_text: str = "",
    advice: dict[str, Any],
    msg_link: str = "",
    is_private_source: bool = False,
) -> str:
    """渲染发给主人的高颜值 Telegram HTML 翻译与一键复制回复建议卡片。"""
    who = html.escape(sender_name or "群友")
    if sender_username:
        who += f" (@{html.escape(sender_username.lstrip('@'))})"
    src_where = "私聊消息" if is_private_source else html.escape(chat_title or "群聊")
    link_part = f' · <a href="{html.escape(msg_link, quote=True)}">直达原消息 ↗</a>' if msg_link else ""

    blocks = [
        f"🌐 <b>外语消息翻译 &amp; 回复建议</b>  <code>{html.escape(lang.name_zh)} · {html.escape(lang.native_name)}</code>\n"
        f"<i>来自：{src_where} · {who}{link_part}</i>"
    ]
    blocks.append(f"<b>对方原文</b>\n<blockquote>{html.escape(str(original_text or '').strip()[:800])}</blockquote>")

    tr_zh = str(advice.get("translation_zh") or "").strip()
    intent = str(advice.get("intent_summary") or "").strip()
    if tr_zh or intent:
        tr_body = html.escape(tr_zh or "（暂未生成译文）")
        if intent:
            tr_body += f"\n<i>意图：{html.escape(intent)}</i>"
        blocks.append(f"<b>中文翻译</b>\n<blockquote>{tr_body}</blockquote>")

    if bot_reply_text:
        br_zh = str(advice.get("bot_reply_zh") or "").strip()
        br_body = html.escape(str(bot_reply_text).strip()[:600])
        if br_zh:
            br_body += f"\n<i>中文对照：{html.escape(br_zh[:400])}</i>"
        blocks.append(f"<b>柴柴已用{html.escape(lang.name_zh)}回复</b>\n<blockquote>{br_body}</blockquote>")
    else:
        blocks.append("<i>注：柴柴暂未在群里插话，方便你直接亲自回应～</i>")

    sugs = list(advice.get("suggestions") or [])
    if sugs:
        sug_lines = []
        for idx, s in enumerate(sugs[:3], 1):
            tone = html.escape(str(s.get("tone") or f"建议 {idx}"))
            r_txt = html.escape(str(s.get("reply_text") or ""))
            exp = html.escape(str(s.get("explanation_zh") or ""))
            entry = f"<b>{idx}. {tone}</b>\n<code>{r_txt}</code>"
            if exp:
                entry += f"\n<i>解释：{exp}</i>"
            sug_lines.append(entry)
        blocks.append(
            f"<b>给你的回复建议（轻点代码段即可复制 {html.escape(lang.native_name)} 原文）</b>\n"
            "<blockquote>" + "\n\n".join(sug_lines) + "</blockquote>"
        )
    return "\n\n".join(blocks)
