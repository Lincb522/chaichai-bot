"""跨群群友监视与动态档案引擎：
支持主人/管理后台按 user_id 或 @username 跨柴柴所在的全部群聊追踪目标群友的发言、关键词、
指定时段、改名/换用户名异动、进退群异动与潜水归来冒泡；每条规则可独立配置为
「暗中私聊报信（stealth_dm）」「群内公开整活（group_roast）」或「双模式（both）」。
"""
from __future__ import annotations

from datetime import datetime
import html
import logging
import random
import re
import time
from typing import Any
from zoneinfo import ZoneInfo

from .recap_engine import tg_message_link
from .human_soul import polish_human_reply

log = logging.getLogger("chaichai.watch")

WATCH_MODE_LABELS = {
    "stealth_dm": "暗中私聊报信",
    "group_roast": "群内公开整活",
    "both": "暗中报信 + 群内整活",
}

EVENT_TYPE_LABELS = {
    "message": "群内发言",
    "keyword": "命中关键词",
    "comeback": "潜水冒泡",
    "rename": "改名/换号",
    "join": "加入群聊",
    "leave": "离开群聊",
}

_WATCH_LIST_RE = re.compile(
    r"^(?:看看|查下|查一下|列出|展示)?(?:你|柴柴)?(?:现在|当前|目前)?(?:在)?(?:盯着|监视|盯梢|关注)(?:着)?(?:谁|哪些人|什么人)"
    r"|^(?:监视|盯梢)(?:名单|列表|目标|规则)(?:有哪些|看看)?$",
    re.I,
)

_WATCH_ADD_PREFIX_RE = re.compile(
    r"^(?:请|帮我|给我|替我)?(?:(公开|群内|群里|暗中|悄悄|偷偷|私聊|仅本群|只在本群|只盯本群)\s*)*"
    r"(?:盯着点|盯紧点|盯住|盯着|盯一下|盯下|盯上|监视一下|监视下|监视|盯梢一下|盯梢|视奸一下|视奸)\s*(.*)$",
    re.I,
)

_WATCH_BA_ADD_RE = re.compile(
    r"^(?:请|帮我|给我|替我)?(?:(公开|群内|群里|暗中|悄悄|偷偷|私聊|仅本群|只在本群|只盯本群)\s*)*"
    r"把\s*(.+?)\s*(?:给我)?(?:监视起来|监视一下|监视下|监视上|监视|盯起来|盯紧点|盯紧|盯住|盯着点|盯着|盯上|盯梢起来|盯梢)(.*)$",
    re.I,
)

_WATCH_REMOVE_RE = re.compile(
    r"^(?:请|帮我)?(?:取消|停止|关闭|删除|删掉|移除|解除|别再|不要再|不用再|别|不再)"
    r"(?:盯着点|盯住|盯着|盯|监视|盯梢|视奸)\s*(.*?)(?:了|吧|呀|啦|哦)?$",
    re.I,
)

_DOSSIER_PATTERNS = (
    re.compile(
        r"^(?:帮我|给我|快)?(?:查水表|查一下水表|查下水表|开盒一下|查查档案|查档案)\s*(.*)$",
        re.I,
    ),
    re.compile(
        r"^(?:帮我|给我)?(?:看看|查一下|查下|查查|搜一下|搜下|扒一下|扒拉一下)\s*(.+?)\s*"
        r"(?:最近|近期|平时|刚才|今天|在别的群|在其他群|在其他地方|在别的地儿|在外面|全群)(?:的)?"
        r"(?:在干嘛|干嘛呢|在聊啥|聊啥呢|说了啥|说过啥|发言|动态|消息|记录|行踪|情况|表现|活跃度).*$",
        re.I,
    ),
    re.compile(
        r"^(?:帮我|给我)?(?:查一下|查下|查查|看看)\s*(.+?)\s*(?:的)?(?:水表|行踪|动态|发言记录|跨群发言|其他群发言|别的群发言|改名记录|曾用名)$",
        re.I,
    ),
)

_HOURS_RANGE_RE = re.compile(r"(\d{1,2})(?::(\d{2}))?\s*[-~～到至]\s*(\d{1,2})(?::(\d{2}))?")
_KW_PARAM_RE = re.compile(r"(?:关键词|关键字|敏感词|触发词|kw|keywords?)\s*[:：=]\s*([^\s;；]+)", re.I)
_HOURS_PARAM_RE = re.compile(r"(?:时段|时间段|时间|hours?)\s*[:：=]\s*([0-9:：\-~～到至]+)", re.I)
_CD_PARAM_RE = re.compile(r"(?:冷却|间隔|cd|cooldown)\s*[:：=]\s*(\d+)\s*(?:s|秒|m|分)?", re.I)

_FALLBACK_ROASTS_GENERAL = (
    "哟，{name} 终于舍得冒头了，刚还以为你潜进马里亚纳海沟了呢。",
    "叮——雷达响了，{name} 又来群里刷存在感啦。",
    "抓到一个活的 {name}！大家快围观，今天这句含金量看着挺高啊。",
    "我就说眼皮怎么直跳，原来是 {name} 出来发言了。",
)

_FALLBACK_ROASTS_LATE_NIGHT = (
    "抓包！都这点了 {name} 还不睡，明天黑眼圈又要挂到下巴了吧。",
    "凌晨巡逻雷达滴滴作响——{name}，你这修仙进度条都快拉满了吧。",
    "半夜抓到一个不睡觉的 {name}，手机放下来乖乖睡觉去！",
)

_FALLBACK_ROASTS_COMEBACK = (
    "失踪人口回归！{name} 都潜水 {hours} 小时了终于冒泡，大家快放鞭炮。",
    "哇塞，{name} 隔了 {hours} 小时终于诈尸了，我还以为你换号跑路了呢。",
)


def parse_active_hours(spec: str) -> tuple[int, int] | None:
    """解析 '00:00-06:00' 或 '23-6' 为 (start_minute, end_minute)；无效则返回 None。"""
    raw = str(spec or "").strip().replace("：", ":")
    if not raw:
        return None
    m = _HOURS_RANGE_RE.search(raw)
    if not m:
        return None
    sh, sm = int(m.group(1)), int(m.group(2) or 0)
    eh, em = int(m.group(3)), int(m.group(4) or 0)
    if not (0 <= sh <= 24 and 0 <= eh <= 24 and 0 <= sm < 60 and 0 <= em < 60):
        return None
    start_m = (sh % 24) * 60 + sm
    end_m = 24 * 60 if (eh == 24 and em == 0) else (eh % 24) * 60 + em
    return start_m, end_m


def is_within_active_hours(ts: float, spec: str, tz: ZoneInfo) -> bool:
    """判断时间戳 ts 是否落在监控时段内（支持跨午夜如 23:00-06:00）；未设置时段则全天生效。"""
    parsed = parse_active_hours(spec)
    if not parsed:
        return True
    start_m, end_m = parsed
    dt = datetime.fromtimestamp(ts, tz)
    cur_m = dt.hour * 60 + dt.minute
    if start_m == end_m:
        return True
    if start_m < end_m:
        return start_m <= cur_m < end_m
    # 跨午夜区间，例如 23:00-06:00
    return cur_m >= start_m or cur_m < end_m


def split_watch_keywords(raw: str) -> list[str]:
    if not raw:
        return []
    parts = re.split(r"[,，;；|\n]+", str(raw))
    out: list[str] = []
    for p in parts:
        s = p.strip()
        if s and s not in out:
            out.append(s)
    return out


def match_watch_keywords(text: str, keywords_raw: str) -> list[str]:
    """返回命中的关键词列表；若未配置关键词则返回空列表。"""
    kws = split_watch_keywords(keywords_raw)
    if not kws:
        return []
    low = str(text or "").lower()
    return [kw for kw in kws if kw.lower() in low]


def _extract_entity_mentions(
    entities: list[dict] | None,
    *,
    bot_id: int | None = None,
    bot_username: str = "",
) -> list[dict]:
    """从 Telegram message entities 中提取所有被艾特的真人群友（含无 @username 的 text_mention 精准 user_id）。"""
    out: list[dict] = []
    seen_uids: set[int] = set()
    bot_u = str(bot_username or "").strip().lstrip("@").lower()
    for ent in entities or []:
        if not isinstance(ent, dict):
            continue
        if ent.get("type") == "text_mention":
            u = ent.get("user") or {}
            uid = int(u.get("id") or 0)
            if uid <= 0 or u.get("is_bot") or (bot_id and uid == int(bot_id)) or uid in seen_uids:
                continue
            un = str(u.get("username") or "").strip().lstrip("@").lower()
            if bot_u and un == bot_u:
                continue
            disp = " ".join(filter(None, [u.get("first_name"), u.get("last_name")])).strip() or un
            seen_uids.add(uid)
            out.append({"user_id": uid, "username": un, "user_name": disp, "query": ""})
    return out


def _extract_target_and_options(
    body: str,
    *,
    full_text: str = "",
    entities: list[dict] | None = None,
    bot_id: int | None = None,
    bot_username: str = "",
) -> dict:
    """从自然语言或命令参数里提取单个或多个目标（@username/text_mention/user_id/昵称）与模式/关键词/时段/范围/整活提示词。"""
    raw = str(body or "").strip()
    combined = f"{full_text} {raw}".strip()
    work = raw
    bot_u = str(bot_username or "").strip().lstrip("@").lower()

    # 提取结构化可选参数
    keywords = ""
    mkw = _KW_PARAM_RE.search(work)
    if mkw:
        keywords = mkw.group(1).strip()
        work = (work[: mkw.start()] + " " + work[mkw.end() :]).strip()

    active_hours = ""
    mhr = _HOURS_PARAM_RE.search(work)
    if mhr:
        active_hours = mhr.group(1).strip().replace("：", ":")
        work = (work[: mhr.start()] + " " + work[mhr.end() :]).strip()
    elif re.search(r"熬夜|凌晨|半夜|深夜", combined):
        active_hours = "00:00-06:00"
    elif re.search(r"上班摸鱼|工作时间", combined):
        active_hours = "09:00-18:00"

    cooldown_sec: int | None = None
    mcd = _CD_PARAM_RE.search(work)
    if mcd:
        cooldown_sec = int(mcd.group(1))
        work = (work[: mcd.start()] + " " + work[mcd.end() :]).strip()

    # 范围判定：默认全群监视（scope_here=False），明确说“仅本群/只盯本群”才限单群
    scope_here = bool(re.search(r"仅本群|只在本群|只盯本群|仅限本群|只看这个群|只盯这个群", combined))
    work = re.sub(r"仅本群|只在本群|只盯本群|仅限本群|只看这个群|只盯这个群", " ", work).strip()

    # 模式判定
    want_roast = bool(re.search(r"公开|群内整活|群里整活|群内|群里抓包|抓包|吐槽|调侃|损他|损她|怼他|怼她|提醒他睡觉|整活", combined))
    want_dm = bool(re.search(r"暗中|悄悄|偷偷|私聊|报信|告诉我|通知我|汇报", combined))
    if want_roast and want_dm:
        mode = "both"
    elif want_roast:
        mode = "group_roast"
    else:
        mode = "stealth_dm"

    # 批量目标提取：支持同时 @多个人 / text_mention 多人 / 写多个数字 ID / 大白话「监视老王和小明」「监视张三、监视李四」
    targets: list[dict] = []
    seen_keys: set[tuple[int, str, str]] = set()

    def _add_target(uid: int = 0, uname: str = "", tname: str = "", query: str = "") -> None:
        u_clean = str(uname or "").strip().lstrip("@").lower()
        q_clean = str(query or "").strip()
        if bot_u and u_clean == bot_u:
            return
        if uid <= 0 and not u_clean and not q_clean:
            return
        key = (int(uid or 0), u_clean, q_clean.lower())
        if key in seen_keys:
            return
        seen_keys.add(key)
        targets.append({"user_id": int(uid or 0), "username": u_clean, "user_name": str(tname or "").strip(), "query": q_clean})

    # 1) Telegram text_mention 实体（无 @username 的群友也能精准拿 user_id）
    entity_names: list[str] = []
    for em in _extract_entity_mentions(entities, bot_id=bot_id, bot_username=bot_u):
        _add_target(uid=em["user_id"], uname=em["username"], tname=em["user_name"])
        if em["user_name"]:
            entity_names.append(em["user_name"])

    # 2) 正文中所有 @username
    for m_at in re.finditer(r"@([A-Za-z0-9_]{3,64})", work):
        uh = m_at.group(1).lower()
        if bot_u and uh == bot_u:
            continue
        _add_target(uname=uh)
    work_no_at = re.sub(r"@[A-Za-z0-9_]{3,64}", " ", work)

    # 3) 正文中所有 5~15 位数字 user_id
    for m_id in re.finditer(r"(?<!\d)(\d{5,15})(?!\d)", work_no_at):
        _add_target(uid=int(m_id.group(1)))
    work_rest = re.sub(r"(?<!\d)\d{5,15}(?!\d)", " ", work_no_at)

    # 从剩余文本中去除已经通过 text_mention 识别到的名字，避免重复再拆成昵称
    for en in sorted(entity_names, key=len, reverse=True):
        work_rest = work_rest.replace(en, " ")

    # 4) 拆分大白话里的多人昵称与附加说明（如「老王和小明，只要熬夜就抓包」「老王、监视阿强」）
    roast_prompt = ""
    # 先按条件/说明引导词拆分出后半句要求
    cond_split = re.split(r"(?:[,，:：;；\n]+|\s+(?=只要|如果|一说话|一发言|一冒泡|他在|她在|公开|暗中|悄悄|私聊|抓包|吐槽|调侃|损|怼))", work_rest, maxsplit=1)
    head = cond_split[0].strip()
    tail = cond_split[1].strip() if len(cond_split) > 1 else ""

    # 若前半句里仍有昵称（且非纯连接词/代词），按「和/跟/以及/还有/、/监视/盯」拆出每个目标昵称
    stop_tokens = {
        "", "他", "她", "ta", "这人", "这个人", "这家伙", "楼上", "他们", "她们",
        "一下", "下", "点", "吧", "呀", "啊", "哦", "呢", "的",
        "公开", "暗中", "悄悄", "偷偷", "私聊", "整活", "群内", "群里", "双模式",
        "both", "stealth_dm", "group_roast", "和", "跟", "与", "以及", "还有", "顺便", "再",
    }
    if head:
        head_clean = re.sub(r"(?:在别的群|在其他群|在其他地方|在群里|只要|如果|一说话|一发言|一冒泡).*$", "", head).strip()
        if not tail and head_clean != head:
            tail = head[len(head_clean) :].strip()
        # 把重复动作词替换为分隔符，支持「监视老王监视小明」「老王和阿强」「张三、李四」
        split_src = re.sub(
            r"(?:、|/|，|,|和|跟|与|以及|还有|顺便再?|并且|而且|再?(?:盯着点|盯住|盯着|盯一下|盯下|监视一下|监视下|监视|盯梢一下|盯梢|视奸))",
            "|",
            head_clean,
        )
        for seg in split_src.split("|"):
            for piece in seg.strip().split():
                tok = piece.strip(" ,，:：;；。!！?？~～「」『』\"'“”")
                if not tok or tok.lower() in stop_tokens:
                    continue
                # 排除显然是规则/动作短语而非人名的片段
                if len(tok) > 20 or re.search(r"^(?:只要|如果|帮我|给我|告诉|通知|汇报|抓包|吐槽|调侃)", tok):
                    if not tail:
                        tail = tok
                    continue
                _add_target(query=tok)

    roast_prompt = tail
    clean_rp = re.sub(
        r"^(?:公开|暗中|悄悄|偷偷|私聊|群内|整活|both|stealth_dm|group_roast|和|跟|还有)\s*",
        "",
        roast_prompt,
        flags=re.I,
    ).strip(" ,，:：")
    if clean_rp in {"", "他", "她", "一下", "吧", "呀"}:
        clean_rp = ""
    if mode == "stealth_dm":
        note = clean_rp[:200]
        clean_rp = ""
    else:
        note = clean_rp[:200]

    first = targets[0] if targets else {"user_id": 0, "username": "", "user_name": "", "query": ""}
    return {
        "targets": targets,
        "target_user_id": first["user_id"],
        "target_username": first["username"],
        "target_query": first["query"],
        "mode": mode,
        "scope_here": scope_here,
        "keywords": keywords,
        "active_hours": active_hours,
        "cooldown_sec": cooldown_sec,
        "roast_prompt": clean_rp[:400],
        "note": note,
    }


def extract_watch_list_intent(text: str) -> bool:
    clean = " ".join(str(text or "").strip().split()).rstrip("？?！!。~～")
    if not clean or len(clean) > 36:
        return False
    return bool(_WATCH_LIST_RE.search(clean))


def extract_watch_add_intent(
    text: str,
    *,
    has_reply: bool = False,
    entities: list[dict] | None = None,
    bot_id: int | None = None,
    bot_username: str = "",
) -> dict | None:
    clean = " ".join(str(text or "").strip().split())
    if not clean or len(clean) > 220:
        return None
    m = _WATCH_ADD_PREFIX_RE.match(clean)
    if m:
        body = (m.group(2) or "").strip()
    else:
        mb = _WATCH_BA_ADD_RE.match(clean)
        if not mb:
            return None
        body = f"{(mb.group(2) or '').strip()} {(mb.group(3) or '').strip()}".strip()
    if not body and not has_reply and not entities:
        return None
    parsed = _extract_target_and_options(
        body,
        full_text=clean,
        entities=entities,
        bot_id=bot_id,
        bot_username=bot_username,
    )
    if not parsed["targets"] and not has_reply:
        return None
    return parsed


def extract_watch_remove_intent(text: str, *, has_reply: bool = False) -> str | None:
    clean = " ".join(str(text or "").strip().split()).rstrip("。！!~～")
    if not clean or len(clean) > 80:
        return None
    m = _WATCH_REMOVE_RE.match(clean)
    if not m:
        return None
    target = (m.group(1) or "").strip()
    if target in {"", "他", "她", "TA", "ta", "这个人", "这人", "楼上"}:
        return "" if has_reply else None
    return target


def extract_dossier_intent(text: str, *, has_reply: bool = False) -> str | None:
    """识别「查水表 / 看看某人最近在别的群说了啥」自然口语意图；返回目标关键词（空串代表回复对象）。"""
    clean = " ".join(str(text or "").strip().split()).rstrip("？?！!。~～")
    if not clean or len(clean) > 100:
        return None
    for pat in _DOSSIER_PATTERNS:
        m = pat.match(clean)
        if m:
            target = (m.group(1) or "").strip()
            target = re.sub(r"^(?:一下|下)\s*", "", target).strip()
            target = re.sub(r"\s*(?:最近|近期|平时|刚才|今天|这几天|这段时间|目前)$", "", target).strip()
            if target in {"", "他", "她", "TA", "ta", "这人", "这个人", "这家伙", "楼上"}:
                return "" if has_reply else None
            return target
    return None


def _fmt_ts(ts: float, tz: ZoneInfo) -> str:
    if not ts or ts <= 0:
        return "未知"
    return datetime.fromtimestamp(ts, tz).strftime("%m-%d %H:%M:%S")


def _fmt_target_label(name: str, username: str, user_id: int) -> str:
    parts: list[str] = []
    if name:
        parts.append(f"<b>{html.escape(name)}</b>")
    if username:
        parts.append(f"<code>@{html.escape(username.lstrip('@'))}</code>")
    if user_id:
        parts.append(f"<code>{int(user_id)}</code>")
    return " · ".join(parts) if parts else "未知群友"


def format_watch_dm_alert_html(
    *,
    watch: dict,
    event_type: str,
    target_name: str,
    target_username: str,
    target_user_id: int,
    chat_id: int,
    chat_title: str,
    message_id: int = 0,
    text: str = "",
    reply_to_user: str = "",
    reply_to_text: str = "",
    extra_note: str = "",
    ts: float | None = None,
    tz: ZoneInfo | None = None,
) -> str:
    eff_tz = tz or ZoneInfo("Asia/Shanghai")
    ev_label = EVENT_TYPE_LABELS.get(event_type, event_type)
    icon_map = {
        "message": "👁️",
        "keyword": "🎯",
        "comeback": "🫧",
        "rename": "🎭",
        "join": "➕",
        "leave": "🚪",
    }
    icon = icon_map.get(event_type, "👁️")
    scope_txt = "全群跨群监视" if int(watch.get("scope_chat_id") or 0) == 0 else "单群监视"
    lines = [
        f"{icon} <b>群友监视报信 · {html.escape(ev_label)}</b>",
        f"• 目标：{_fmt_target_label(target_name, target_username, target_user_id)}",
        f"• 所在群：<b>{html.escape(chat_title or str(chat_id))}</b>（<code>{chat_id}</code> · {scope_txt}）",
        f"• 时间：<code>{_fmt_ts(ts or time.time(), eff_tz)}</code>",
    ]
    if extra_note:
        lines.append(f"• 详情：{html.escape(extra_note)}")
    if reply_to_user:
        r_snip = f"「{html.escape(reply_to_text[:60])}」" if reply_to_text else ""
        lines.append(f"• 回复对象：<b>{html.escape(reply_to_user)}</b> {r_snip}")
    if text:
        excerpt = text.strip()
        if len(excerpt) > 420:
            excerpt = excerpt[:419] + "…"
        lines.append(f"\n<blockquote>{html.escape(excerpt)}</blockquote>")
    link = tg_message_link(chat_id, message_id) if (chat_id < 0 and message_id > 0) else ""
    if link:
        lines.append(f'\n<a href="{link}">直达该群原消息 ↗</a>')
    if watch.get("note"):
        lines.append(f"<i>备注：{html.escape(str(watch['note'])[:120])}</i>")
    return "\n".join(lines)


def format_watch_list_html(watches: list[dict], chat_title_map: dict[int, str], tz: ZoneInfo) -> str:
    if not watches:
        return (
            "<b>👁️ 当前还没有配置群友监视目标</b>\n\n"
            "快速添加方式（仅主人可用，默认<b>跨全群暗中私聊报信</b>）：\n"
            "• 私聊或群内回复某人发 <code>/ccwatch</code> 或 <code>/ccwatch @用户名</code>\n"
            "• 公开整活模式：<code>/ccwatch @用户名 公开 熬夜抓包</code>\n"
            "• 口语：<code>柴柴 帮我盯着 @用户名</code> / <code>柴柴 看看 @用户名 最近在别的群说了啥</code>"
        )
    lines = [f"<b>👁️ 柴柴群友监视名单（共 {len(watches)} 条）</b>\n"]
    for w in watches[:30]:
        st = "🟢" if w.get("enabled") else "⏸️"
        mode_s = WATCH_MODE_LABELS.get(str(w.get("mode") or "stealth_dm"), "暗中私聊报信")
        scid = int(w.get("scope_chat_id") or 0)
        scope_s = "跨全群（柴柴所在任意群）" if scid == 0 else f"仅限 {html.escape(chat_title_map.get(scid) or str(scid))}"
        who = _fmt_target_label(str(w.get("target_name") or ""), str(w.get("target_username") or ""), int(w.get("target_user_id") or 0))
        flags: list[str] = []
        if w.get("watch_messages"):
            flags.append(f"关键词:{html.escape(w['keywords'][:30])}" if w.get("keywords") else "全部发言")
        if w.get("active_hours"):
            flags.append(f"时段:{html.escape(w['active_hours'])}")
        if w.get("watch_rename"):
            flags.append("改名")
        if w.get("watch_membership"):
            flags.append("进退群")
        if int(w.get("watch_comeback_hours") or 0) > 0:
            flags.append(f"潜水>{w['watch_comeback_hours']}h")
        last_s = _fmt_ts(float(w.get("last_hit_at") or 0), tz) if w.get("last_hit_at") else "尚未命中"
        lines.append(
            f"{st} <b>#{w['id']}</b> {who}\n"
            f"   模式：<code>{mode_s}</code> · 范围：{scope_s}\n"
            f"   监听：{' / '.join(flags) or '无'} · 冷却 {int(w.get('cooldown_sec') or 0)}s · 命中 {int(w.get('hit_count') or 0)} 次（最近：{last_s}）"
        )
    lines.append("\n<i>发送 <code>/ccunwatch #编号或@用户名</code> 可取消监视；发送 <code>/ccspy @用户名</code> 可查该群友跨全群发言档案。</i>")
    return "\n".join(lines)


def format_member_dossier_html(dossier: dict, tz: ZoneInfo, *, max_msgs: int = 12) -> str:
    ident = dossier["identity"]
    who = _fmt_target_label(ident["user_name"], ident["username"], ident["user_id"])
    chats = dossier.get("chats") or []
    lines = [
        "<b>🕵️ 跨全群动态档案（查水表报告）</b>",
        f"• 群友：{who}",
        f"• 累计发言：<b>{dossier['total_messages']}</b> 条（近 30 天 {dossier['recent_30d_messages']} 条 · 活跃 {dossier['active_days_30d']} 天 · 出没 <b>{len(chats)}</b> 个群）",
        f"• 最近现身：<code>{_fmt_ts(ident['last_seen_at'], tz)}</code>"
        + (f" 于 <b>{html.escape(ident['last_chat_title'])}</b>" if ident.get("last_chat_title") else ""),
    ]
    if dossier.get("peak_hours"):
        ln_tag = f"（凌晨 0–6 点占比 {int(dossier['late_night_ratio'] * 100)}%）" if dossier.get("late_night_ratio", 0) >= 0.15 else ""
        lines.append(f"• 活跃高峰：{'、'.join(dossier['peak_hours'])}{ln_tag}")

    # 出没群分布（包含其他群！）
    if chats:
        lines.append("\n<b>出没群组分布（柴柴所在全部群）：</b>")
        for c in chats[:8]:
            lines.append(
                f"• <b>{html.escape(str(c['chat_title']))}</b> — {int(c['msg_count'])} 条（最近 {_fmt_ts(float(c['last_at'] or 0), tz)}）"
            )

    # 历史改名记录
    hist = dossier.get("identity_history") or []
    if hist:
        lines.append("\n<b>历史改名 / 换号记录：</b>")
        for h in hist[:5]:
            old_s = f"{h['old_user_name'] or '-'}" + (f" (@{h['old_username']})" if h.get("old_username") else "")
            new_s = f"{h['new_user_name'] or '-'}" + (f" (@{h['new_username']})" if h.get("new_username") else "")
            lines.append(f"• <code>{_fmt_ts(float(h['created_at'] or 0), tz)}</code> {html.escape(old_s)} → {html.escape(new_s)}")

    # 常互动对象
    contacts = dossier.get("top_contacts") or []
    if contacts:
        c_str = "、".join(f"{html.escape(x['name'])}({x['count']})" for x in contacts[:5])
        lines.append(f"\n<b>常回复互动：</b>{c_str}")

    # 柴柴印象摘录
    profs = dossier.get("profiles") or []
    if profs:
        p0 = profs[0]
        bits = [p0.get("personality"), p0.get("speaking_style"), p0.get("expertise")]
        summary_p = "；".join(str(b).strip() for b in bits if str(b or "").strip())
        if summary_p:
            lines.append(f"<b>柴柴印象：</b>{html.escape(summary_p[:160])}")

    # 监视状态
    watches = dossier.get("watches") or []
    active_w = [w for w in watches if w.get("enabled")]
    if active_w:
        modes = "、".join(WATCH_MODE_LABELS.get(w["mode"], w["mode"]) for w in active_w)
        lines.append(f"<b>监视状态：</b>🟢 已启用 {len(active_w)} 条（{modes}）")
    else:
        lines.append(f"<b>监视状态：</b>未监视（发 <code>/ccwatch {ident['user_id']}</code> 可一键跨全群盯梢）")

    # 跨全群近期发言流水
    recent = dossier.get("recent_messages") or []
    if recent:
        lines.append(f"\n<b>跨全群近期发言（最新 {min(max_msgs, len(recent))} 条）：</b>")
        for m in recent[:max_msgs]:
            t_s = _fmt_ts(float(m["created_at"] or 0), tz)
            ct = html.escape(str(m.get("chat_title") or m.get("chat_id"))[:22])
            body = " ".join(str(m.get("text") or "").split())
            if len(body) > 90:
                body = body[:89] + "…"
            rep = f" ↩️{html.escape(str(m['reply_to_user'])[:16])}" if m.get("reply_to_user") else ""
            lnk = tg_message_link(int(m["chat_id"]), int(m["message_id"]))
            jump = f' <a href="{lnk}">↗</a>' if lnk else ""
            lines.append(f"• <code>{t_s}</code> [{ct}]{rep}：{html.escape(body)}{jump}")
    else:
        lines.append("\n<i>暂无发言记录（柴柴只能记录自己所在群内的消息）。</i>")
    return "\n".join(lines)


class ChaiChaiMemberWatchMixin:
    """挂载到 ChaiChaiBot 的跨群群友监视 Mixin。"""

    def _resolve_watch_owner_targets(self, watch: dict) -> list[int]:
        raw = str(watch.get("notify_owner_ids") or "").strip()
        out: list[int] = []
        if raw:
            for seg in re.split(r"[,，;\s]+", raw):
                s = seg.strip()
                if s.isdigit():
                    uid = int(s)
                    if uid not in out:
                        out.append(uid)
        if not out:
            for oid in self.config.owner_tg_ids:
                if int(oid) not in out:
                    out.append(int(oid))
        return out

    def _send_watch_dm(self, watch: dict, body_html: str) -> bool:
        targets = self._resolve_watch_owner_targets(watch)
        if not targets:
            return False
        any_ok = False
        for oid in targets:
            try:
                self.api.send_message(oid, body_html, disable_preview=True)
                any_ok = True
            except Exception as exc:
                log.debug("watch DM notify failed for owner %s: %s", oid, exc)
        return any_ok

    def _generate_watch_roast(
        self,
        *,
        watch: dict,
        event_type: str,
        target_name: str,
        chat_id: int,
        chat_title: str,
        text: str,
        comeback_hours: float = 0.0,
        ts: float,
    ) -> str:
        """为公开整活模式生成一句真人群友口吻的抓包/调侃短句。"""
        disp = target_name or f"@{watch.get('target_username') or '这位群友'}"
        hour = datetime.fromtimestamp(ts, self.tz).hour
        custom_prompt = str(watch.get("roast_prompt") or "").strip()

        if self.llm.ready:
            persona = self._effective_persona(chat_id)
            ev_desc = {
                "comeback": f"TA 已经跨群潜水 {comeback_hours:.1f} 小时后突然冒泡",
                "keyword": f"TA 的发言命中了设定关键词（{watch.get('keywords', '')}）",
                "rename": "TA 刚偷偷改了群昵称或用户名",
                "join": "TA 刚加入本群",
            }.get(event_type, "TA 刚在群里发了言")
            sys_p = (
                f"你是群里的柴犬群友「{self.config.bot_name}」（人设：{persona.get('name', '活泼小柴')}）。\n"
                "现在你要对一位老熟人进行自然风趣的群内抓包/调侃，要求：\n"
                "1. 绝不透露「监视」「盯梢」「系统提醒」「规则触发」等任何后台字眼，装成正好撞见顺嘴接茬；\n"
                "2. 1～2 句大白话短句（不超过 75 字），有人味、俏皮、不带脏字和人身攻击；\n"
                "3. 禁止 AI 套话、禁止分点列表。"
            )
            user_p = (
                f"所在群：{chat_title or chat_id}\n"
                f"当前时间：{hour:02d}点\n"
                f"群友：{disp}\n"
                f"触发情况：{ev_desc}\n"
                f"对方刚说的话：{text[:240] or '（刚冒泡）'}\n"
                + (f"主人指定的整活风格/要求：{custom_prompt}\n" if custom_prompt else "")
                + "直接输出你要在群里说的一两句人话："
            )
            try:
                raw = self.llm.chat(
                    [{"role": "system", "content": sys_p}, {"role": "user", "content": user_p}],
                    temperature=0.82,
                    max_tokens=160,
                    reasoning_effort="none",
                    timeout_sec=18,
                )
                cleaned = polish_human_reply(raw)
                if cleaned:
                    return cleaned[:240]
            except Exception as exc:
                log.debug("watch roast LLM fallback: %s", exc)

        if event_type == "comeback" and comeback_hours >= 1:
            tpl = random.choice(_FALLBACK_ROASTS_COMEBACK)
            return tpl.format(name=disp, hours=int(round(comeback_hours)))
        if 0 <= hour < 6:
            return random.choice(_FALLBACK_ROASTS_LATE_NIGHT).format(name=disp)
        return random.choice(_FALLBACK_ROASTS_GENERAL).format(name=disp)

    def _observe_member_message(
        self,
        *,
        chat_id: int,
        chat_type: str,
        chat_title: str,
        message_id: int,
        thread_id: int | None,
        user_id: int,
        user_name: str,
        username: str,
        is_bot: bool,
        is_owner: bool,
        text: str,
        reply_to_user: str = "",
        reply_to_text: str = "",
        created_at: float,
        cs: dict,
        rt: dict,
    ) -> None:
        """静默观察全群任意消息：更新身份与改名流水，并触发匹配的跨群/单群监视规则。"""
        if is_bot or chat_type == "private" or int(chat_id) >= 0 or int(user_id or 0) <= 0:
            return

        # 1. 始终维护全群成员身份与曾用名历史（供查水表与改名告警）
        id_info = self.storage.observe_member_identity(
            user_id=user_id,
            user_name=user_name,
            username=username,
            chat_id=chat_id,
            chat_title=chat_title,
            seen_at=created_at,
        )

        if not rt.get("member_watch_enabled", True):
            return

        watches = self.storage.find_matching_watches(user_id=user_id, username=username, chat_id=chat_id)
        if not watches:
            return

        prev_seen = float(id_info.get("prev_seen_at") or 0.0)
        away_hours = ((created_at - prev_seen) / 3600.0) if (prev_seen > 0 and created_at > prev_seen) else 0.0

        for w in watches:
            wid = int(w["id"])
            mode = str(w.get("mode") or "stealth_dm")
            cd_sec = max(0, int(w.get("cooldown_sec") if w.get("cooldown_sec") is not None else 60))

            # A. 改名 / 换用户名异动（高优先级，不受普通发言冷却阻塞）
            if id_info.get("changed") and w.get("watch_rename", True):
                old_s = f"{id_info['old_user_name'] or '-'}" + (f" (@{id_info['old_username']})" if id_info.get("old_username") else "")
                new_s = f"{id_info['new_user_name'] or '-'}" + (f" (@{id_info['new_username']})" if id_info.get("new_username") else "")
                change_note = f"身份变更：{old_s} → {new_s}"
                dm_ok = False
                if mode in {"stealth_dm", "both"} or True:
                    # 改名异动即便规则是 group_roast 也悄悄私聊通知主人（不在群里暴露追踪改名）
                    alert_html = format_watch_dm_alert_html(
                        watch=w,
                        event_type="rename",
                        target_name=user_name,
                        target_username=username,
                        target_user_id=user_id,
                        chat_id=chat_id,
                        chat_title=chat_title,
                        message_id=message_id,
                        text=text,
                        extra_note=change_note,
                        ts=created_at,
                        tz=self.tz,
                    )
                    dm_ok = self._send_watch_dm(w, alert_html)
                self.storage.record_watch_event(
                    watch_id=wid,
                    event_type="rename",
                    target_user_id=user_id,
                    target_name=user_name,
                    target_username=username,
                    chat_id=chat_id,
                    chat_title=chat_title,
                    message_id=message_id,
                    summary=change_note,
                    raw_text=text,
                    action_taken="dm" if dm_ok else "logged",
                    created_at=created_at,
                )
                self.storage.touch_member_watch_hit(wid, now=created_at, dm_sent=dm_ok)

            # B. 发言 / 关键词 / 潜水归来检测
            comeback_th = int(w.get("watch_comeback_hours") or 0)
            is_comeback = bool(comeback_th > 0 and prev_seen > 0 and away_hours >= float(comeback_th))
            watch_msgs_on = bool(w.get("watch_messages", True))
            if not watch_msgs_on and not is_comeback:
                continue

            # 时段过滤（潜水归来豁免时段过滤，普通/关键词发言遵循 active_hours）
            if not is_comeback and w.get("active_hours"):
                if not is_within_active_hours(created_at, str(w["active_hours"]), self.tz):
                    continue

            kw_hits: list[str] = []
            if watch_msgs_on and str(w.get("keywords") or "").strip():
                kw_hits = match_watch_keywords(text, str(w["keywords"]))
                if not kw_hits and not is_comeback:
                    continue

            if is_comeback:
                ev_type = "comeback"
                extra = f"跨群沉寂 {away_hours:.1f} 小时后重新冒泡" + (f"（同时命中词：{', '.join(kw_hits)}）" if kw_hits else "")
            elif kw_hits:
                ev_type = "keyword"
                extra = f"命中关键词：{', '.join(kw_hits)}"
            else:
                ev_type = "message"
                extra = f"活跃时段匹配 ({w['active_hours']})" if w.get("active_hours") else ""

            actions: list[str] = []
            dm_ok = False
            roast_ok = False

            # B1. 暗中私聊报信（stealth_dm / both）
            if mode in {"stealth_dm", "both"}:
                last_dm = float(w.get("last_dm_at") or 0.0)
                if is_comeback or (created_at - last_dm >= float(cd_sec)):
                    alert_html = format_watch_dm_alert_html(
                        watch=w,
                        event_type=ev_type,
                        target_name=user_name,
                        target_username=username,
                        target_user_id=user_id,
                        chat_id=chat_id,
                        chat_title=chat_title,
                        message_id=message_id,
                        text=text,
                        reply_to_user=reply_to_user,
                        reply_to_text=reply_to_text,
                        extra_note=extra,
                        ts=created_at,
                        tz=self.tz,
                    )
                    dm_ok = self._send_watch_dm(w, alert_html)
                    if dm_ok:
                        actions.append("dm")

            # B2. 群内公开整活（group_roast / both）— 群静音时静默跳过，且遵循冷却不刷屏
            if mode in {"group_roast", "both"} and not cs.get("muted"):
                last_roast = float(w.get("last_roast_at") or 0.0)
                roast_cd = max(cd_sec, 30) if cd_sec > 0 else 0
                if is_comeback or (created_at - last_roast >= float(roast_cd)):
                    roast_txt = self._generate_watch_roast(
                        watch=w,
                        event_type=ev_type,
                        target_name=user_name,
                        chat_id=chat_id,
                        chat_title=chat_title,
                        text=text,
                        comeback_hours=away_hours,
                        ts=created_at,
                    )
                    if roast_txt:
                        try:
                            self.api.send_message(
                                chat_id,
                                html.escape(roast_txt),
                                reply_to_message_id=(message_id or None),
                                thread_id=thread_id,
                                disable_preview=True,
                            )
                            roast_ok = True
                            actions.append("group_roast")
                        except Exception as exc:
                            log.debug("watch group_roast send failed in %s: %s", chat_id, exc)

            if actions or is_comeback or kw_hits:
                self.storage.record_watch_event(
                    watch_id=wid,
                    event_type=ev_type,
                    target_user_id=user_id,
                    target_name=user_name,
                    target_username=username,
                    chat_id=chat_id,
                    chat_title=chat_title,
                    message_id=message_id,
                    summary=extra or f"在 {chat_title or chat_id} 发言",
                    raw_text=text,
                    action_taken="+".join(actions) if actions else "logged",
                    created_at=created_at,
                )
                self.storage.touch_member_watch_hit(wid, now=created_at, dm_sent=dm_ok, roast_sent=roast_ok)

    def _observe_member_membership(
        self,
        *,
        chat_id: int,
        chat_title: str,
        member: dict,
        event_type: str,
        rt: dict,
        created_at: float | None = None,
    ) -> None:
        """监听全群成员进群/退群异动（来自 new_chat_members / left_chat_member / chat_member 更新）。"""
        if not isinstance(member, dict) or int(chat_id) >= 0:
            return
        if member.get("is_bot"):
            return
        uid = int(member.get("id") or 0)
        if uid <= 0:
            return
        uname = str(member.get("username") or "").strip().lstrip("@")
        disp = " ".join(filter(None, [member.get("first_name"), member.get("last_name")])).strip() or uname or f"用户{uid}"
        ts = float(created_at if created_at is not None else time.time())

        self.storage.observe_member_identity(
            user_id=uid,
            user_name=disp,
            username=uname,
            chat_id=chat_id,
            chat_title=chat_title,
            seen_at=ts,
        )
        if not rt.get("member_watch_enabled", True):
            return
        watches = self.storage.find_matching_watches(user_id=uid, username=uname, chat_id=chat_id)
        for w in watches:
            if not w.get("watch_membership", True):
                continue
            wid = int(w["id"])
            action_label = "加入群聊" if event_type == "join" else "离开/被移出群聊"
            alert_html = format_watch_dm_alert_html(
                watch=w,
                event_type=event_type,
                target_name=disp,
                target_username=uname,
                target_user_id=uid,
                chat_id=chat_id,
                chat_title=chat_title,
                extra_note=f"成员变动：{action_label}",
                ts=ts,
                tz=self.tz,
            )
            dm_ok = self._send_watch_dm(w, alert_html)
            self.storage.record_watch_event(
                watch_id=wid,
                event_type=event_type,
                target_user_id=uid,
                target_name=disp,
                target_username=uname,
                chat_id=chat_id,
                chat_title=chat_title,
                summary=action_label,
                action_taken="dm" if dm_ok else "logged",
                created_at=ts,
            )
            self.storage.touch_member_watch_hit(wid, now=ts, dm_sent=dm_ok)

    def _reply_watch_privately(
        self,
        *,
        chat_id: int,
        chat_type: str,
        message_id: int,
        thread_id: int | None,
        owner_id: int,
        body_html: str,
        allow_in_group: bool = False,
    ) -> None:
        """暗中监视相关回执默认强制私聊发送给主人，防止在群里暴露正在监视谁。"""
        if chat_type == "private" or allow_in_group:
            self._send_long_html(chat_id, body_html, reply_to_message_id=(message_id or None), thread_id=thread_id, disable_preview=True)
            return
        dm_target = owner_id if int(owner_id or 0) > 0 else (int(self.config.owner_tg_ids[0]) if self.config.owner_tg_ids else 0)
        if dm_target > 0:
            try:
                self._send_long_html(dm_target, body_html, disable_preview=True)
                # 若能删掉主人在群里发的暗中监视指令，顺手清理不留痕迹
                if message_id > 0:
                    try:
                        self.api.delete_message(chat_id, message_id)
                    except Exception:
                        pass
                return
            except Exception as exc:
                log.debug("private watch reply failed for owner %s: %s", dm_target, exc)
        self.api.send_message(
            chat_id,
            "汪～为了不在群里泄密，监视详情请直接私聊我查看（先点我头像发一句 /start 打通私聊通道即可）。",
            reply_to_message_id=(message_id or None),
            thread_id=thread_id,
        )

    def _handle_watch_add(
        self,
        *,
        chat_id: int,
        chat_type: str,
        chat_title: str,
        message_id: int,
        thread_id: int | None,
        owner_id: int,
        parsed: dict,
        reply_to: dict | None = None,
        is_true_owner: bool = True,
    ) -> None:
        raw_targets = list(parsed.get("targets") or [])
        if not raw_targets:
            # 兜底兼容单目标字段或回复消息
            if parsed.get("target_user_id") or parsed.get("target_username") or parsed.get("target_query"):
                raw_targets = [{
                    "user_id": int(parsed.get("target_user_id") or 0),
                    "username": str(parsed.get("target_username") or ""),
                    "user_name": "",
                    "query": str(parsed.get("target_query") or ""),
                }]
            elif isinstance(reply_to, dict) and reply_to:
                rf = reply_to.get("from") or {}
                if rf and not rf.get("is_bot"):
                    uid_r = int(rf.get("id") or 0)
                    un_r = str(rf.get("username") or "").strip().lstrip("@").lower()
                    nm_r = " ".join(filter(None, [rf.get("first_name"), rf.get("last_name")])).strip() or un_r
                    if uid_r > 0 or un_r:
                        raw_targets = [{"user_id": uid_r, "username": un_r, "user_name": nm_r, "query": ""}]

        scope_cid = chat_id if (parsed.get("scope_here") and chat_type != "private" and chat_id < 0) else 0
        mode = str(parsed.get("mode") or "stealth_dm")
        default_cd = 180 if mode == "group_roast" else 60
        saved_list: list[dict] = []
        not_found: list[str] = []

        for tgt in raw_targets[:10]:
            uid = int(tgt.get("user_id") or 0)
            uname = str(tgt.get("username") or "").strip().lstrip("@").lower()
            tname = str(tgt.get("user_name") or "").strip()
            q = str(tgt.get("query") or "").strip()
            if uid <= 0:
                lookup_q = uname or q
                if lookup_q:
                    resolved = self.storage.resolve_member_target(lookup_q)
                    if resolved:
                        uid = int(resolved.get("user_id") or 0)
                        uname = uname or str(resolved.get("username") or "").strip().lstrip("@").lower()
                        tname = tname or str(resolved.get("user_name") or "").strip()
            if uid <= 0 and not uname:
                if q:
                    not_found.append(q)
                continue
            spec = {
                "target_user_id": uid,
                "target_username": uname,
                "target_name": tname,
                "scope_chat_id": scope_cid,
                "mode": mode,
                "watch_messages": True,
                "watch_rename": True,
                "watch_membership": True,
                "watch_comeback_hours": 24,
                "keywords": str(parsed.get("keywords") or ""),
                "active_hours": str(parsed.get("active_hours") or ""),
                "roast_prompt": str(parsed.get("roast_prompt") or ""),
                "cooldown_sec": int(parsed["cooldown_sec"]) if parsed.get("cooldown_sec") is not None else default_cd,
                "notify_owner_ids": ("" if is_true_owner else str(int(owner_id or 0))),
                "note": str(parsed.get("note") or ""),
                "enabled": True,
                "created_by": owner_id,
            }
            saved_list.append(self.storage.upsert_member_watch(spec))

        if not saved_list:
            miss_txt = f"（未找到：{html.escape('、'.join(not_found))}）" if not_found else ""
            self._reply_watch_privately(
                chat_id=chat_id,
                chat_type=chat_type,
                message_id=message_id,
                thread_id=thread_id,
                owner_id=owner_id,
                body_html=(
                    f"没在历史记录里找到这位群友哦{miss_txt}～\n"
                    "请直接<b>艾特 TA</b>（例如 <code>柴柴 帮我监视 @张三 @李四</code>）、<b>回复 TA 的消息</b>，或提供数字 <code>user_id</code>。"
                ),
            )
            return

        scope_s = "跨全群（柴柴所在的全部群聊）" if scope_cid == 0 else f"仅限本群（{html.escape(chat_title or str(chat_id))}）"
        mode_s = WATCH_MODE_LABELS.get(mode, mode)
        if len(saved_list) == 1:
            saved = saved_list[0]
            who = _fmt_target_label(saved["target_name"], saved["target_username"], saved["target_user_id"])
            details = [
                f"<b>👁️ 已开启群友监视 #{saved['id']}</b>",
                f"• 目标：{who}",
                f"• 范围：{scope_s}",
                f"• 模式：<code>{mode_s}</code>",
                f"• 触发：{'关键词(' + html.escape(saved['keywords']) + ')' if saved['keywords'] else '任意发言'} + 改名/换号 + 进退群 + 潜水>24h冒泡",
            ]
            if saved.get("active_hours"):
                details.append(f"• 时段：<code>{html.escape(saved['active_hours'])}</code>")
            if saved.get("roast_prompt"):
                details.append(f"• 整活风格：{html.escape(saved['roast_prompt'])}")
            details.append(f"• 冷却：<code>{saved['cooldown_sec']}</code> 秒")
            if saved["target_user_id"] == 0:
                details.append("<i>（当前仅按 @用户名预挂，TA 下次在任意群一说话就会自动锁死数字 ID，改名也跑不掉～）</i>")
        else:
            details = [
                f"<b>👁️ 已批量开启 {len(saved_list)} 位群友监视</b>",
                f"• 范围：{scope_s}",
                f"• 模式：<code>{mode_s}</code> · 冷却 <code>{saved_list[0]['cooldown_sec']}</code> 秒",
                "",
            ]
            for sv in saved_list:
                who = _fmt_target_label(sv["target_name"], sv["target_username"], sv["target_user_id"])
                details.append(f"• <b>#{sv['id']}</b> {who}")
        if not_found:
            details.append(f"\n<i>⚠️ 以下昵称暂未在记录中匹配到，可直接 @对方 再喊我一次：{html.escape('、'.join(not_found))}</i>")

        self._reply_watch_privately(
            chat_id=chat_id,
            chat_type=chat_type,
            message_id=message_id,
            thread_id=thread_id,
            owner_id=owner_id,
            body_html="\n".join(details),
            allow_in_group=(mode == "group_roast"),
        )

    def _handle_watch_remove(
        self,
        *,
        chat_id: int,
        chat_type: str,
        message_id: int,
        thread_id: int | None,
        owner_id: int,
        target_arg: str,
        reply_to: dict | None = None,
        entities: list[dict] | None = None,
        is_true_owner: bool = True,
    ) -> None:
        removed_items: list[dict] = []
        cb_filter = None if is_true_owner else int(owner_id or 0)
        # 1) 优先处理被 text_mention 艾特的对象
        for em in _extract_entity_mentions(entities, bot_id=getattr(self, "bot_id", None), bot_username=getattr(self, "bot_username", "")):
            r = self.storage.delete_member_watch(target_user_id=em["user_id"], target_username=em["username"], created_by=cb_filter)
            if r:
                removed_items.append(r)

        # 2) 按多目标拆分删除（支持「别盯 @张三 和 @李四 了」）
        q = str(target_arg or "").strip()
        if q:
            pieces = [
                p.strip()
                for p in re.split(r"(?:[,，、/]|和|跟|以及|还有|\s+)", q)
                if p.strip()
            ]
            for p in pieces[:10]:
                r = self.storage.delete_member_watch(query=p, created_by=cb_filter)
                if r and all(x["id"] != r["id"] for x in removed_items):
                    removed_items.append(r)
        elif not removed_items and isinstance(reply_to, dict) and reply_to:
            rf = reply_to.get("from") or {}
            uid = int(rf.get("id") or 0)
            uname = str(rf.get("username") or "").strip().lstrip("@").lower()
            r = self.storage.delete_member_watch(target_user_id=uid, target_username=uname, created_by=cb_filter)
            if r:
                removed_items.append(r)

        if not removed_items:
            self._reply_watch_privately(
                chat_id=chat_id,
                chat_type=chat_type,
                message_id=message_id,
                thread_id=thread_id,
                owner_id=owner_id,
                body_html="没找到匹配的监视规则，发 <code>/ccwatch</code> 查看当前监视名单编号～",
            )
            return
        lines = [
            f"🗑️ 已取消对 {_fmt_target_label(rm['target_name'], rm['target_username'], rm['target_user_id'])} 的监视规则 <code>#{rm['id']}</code>。"
            for rm in removed_items
        ]
        self._reply_watch_privately(
            chat_id=chat_id,
            chat_type=chat_type,
            message_id=message_id,
            thread_id=thread_id,
            owner_id=owner_id,
            body_html="\n".join(lines),
        )

    def _handle_watch_list(
        self,
        *,
        chat_id: int,
        chat_type: str,
        message_id: int,
        thread_id: int | None,
        owner_id: int,
        is_true_owner: bool = True,
    ) -> None:
        watches = self.storage.list_member_watches(enabled_only=False)
        if not is_true_owner:
            watches = [w for w in watches if int(w.get("created_by") or 0) == int(owner_id or 0)]
        ct_map = {int(g["chat_id"]): str(g.get("title") or "") for g in self.storage.list_chat_settings()}
        body = format_watch_list_html(watches, ct_map, self.tz)
        self._reply_watch_privately(
            chat_id=chat_id,
            chat_type=chat_type,
            message_id=message_id,
            thread_id=thread_id,
            owner_id=owner_id,
            body_html=body,
        )

    def _handle_member_dossier(
        self,
        *,
        chat_id: int,
        chat_type: str,
        message_id: int,
        thread_id: int | None,
        owner_id: int,
        query: str,
        reply_to: dict | None = None,
        entities: list[dict] | None = None,
    ) -> None:
        uid = 0
        uname = ""
        q = str(query or "").strip()
        ent_mentions = _extract_entity_mentions(entities, bot_id=getattr(self, "bot_id", None), bot_username=getattr(self, "bot_username", ""))
        if ent_mentions:
            uid = int(ent_mentions[0]["user_id"] or 0)
            uname = str(ent_mentions[0]["username"] or "")
        elif not q and isinstance(reply_to, dict) and reply_to:
            rf = reply_to.get("from") or {}
            if rf and not rf.get("is_bot"):
                uid = int(rf.get("id") or 0)
                uname = str(rf.get("username") or "").strip().lstrip("@").lower()
        dossier = self.storage.get_member_dossier(user_id=uid, username=uname, query=q, recent_limit=15)
        if not dossier:
            self._reply_watch_privately(
                chat_id=chat_id,
                chat_type=chat_type,
                message_id=message_id,
                thread_id=thread_id,
                owner_id=owner_id,
                body_html=(
                    f"暂时没在柴柴所在群的记录里找到「{html.escape(q or '该目标')}」的发言档案。\n"
                    "可尝试回复 TA 的消息发 <code>/ccspy</code>，或提供精确的 <code>@用户名</code> / 数字 <code>user_id</code>。"
                ),
            )
            return
        body = format_member_dossier_html(dossier, self.tz, max_msgs=12)
        self._reply_watch_privately(
            chat_id=chat_id,
            chat_type=chat_type,
            message_id=message_id,
            thread_id=thread_id,
            owner_id=owner_id,
            body_html=body,
        )

    def _try_handle_watch_command(
        self,
        *,
        cmd: str,
        arg: str,
        chat_id: int,
        chat_type: str,
        chat_title: str,
        message_id: int,
        thread_id: int | None,
        user_id: int,
        is_owner: bool,
        reply_to: dict | None,
        entities: list[dict] | None = None,
        username: str = "",
    ) -> bool:
        if cmd not in {"watch", "unwatch", "spy", "track", "stalk", "whois"}:
            return False
        can_watch = bool(is_owner or (hasattr(self, "_has_perm") and self._has_perm(user_id=user_id, username=username, chat_id=chat_id, perm="watch")))
        if not can_watch:
            if chat_type == "private":
                self.api.send_message(chat_id, "群友监视与跨群查档案功能仅限柴柴主人或已授权成员使用哦～", reply_to_message_id=(message_id or None))
            return True

        clean_arg = str(arg or "").strip()
        if cmd == "watch":
            if (not clean_arg and not (isinstance(reply_to, dict) and reply_to) and not entities) or clean_arg.lower() in {"list", "ls", "列表", "名单"}:
                self._handle_watch_list(
                    chat_id=chat_id, chat_type=chat_type, message_id=message_id, thread_id=thread_id, owner_id=user_id, is_true_owner=is_owner
                )
                return True
            parsed = _extract_target_and_options(
                clean_arg,
                full_text=clean_arg,
                entities=entities,
                bot_id=getattr(self, "bot_id", None),
                bot_username=getattr(self, "bot_username", ""),
            )
            self._handle_watch_add(
                chat_id=chat_id,
                chat_type=chat_type,
                chat_title=chat_title,
                message_id=message_id,
                thread_id=thread_id,
                owner_id=user_id,
                parsed=parsed,
                reply_to=reply_to,
                is_true_owner=is_owner,
            )
            return True

        if cmd == "unwatch":
            self._handle_watch_remove(
                chat_id=chat_id,
                chat_type=chat_type,
                message_id=message_id,
                thread_id=thread_id,
                owner_id=user_id,
                target_arg=clean_arg,
                reply_to=reply_to,
                entities=entities,
                is_true_owner=is_owner,
            )
            return True

        # spy / track / stalk / whois -> 跨全群查水表档案
        self._handle_member_dossier(
            chat_id=chat_id,
            chat_type=chat_type,
            message_id=message_id,
            thread_id=thread_id,
            owner_id=user_id,
            query=clean_arg,
            reply_to=reply_to,
            entities=entities,
        )
        return True

    def _try_handle_watch_natural(
        self,
        *,
        text: str,
        chat_id: int,
        chat_type: str,
        chat_title: str,
        message_id: int,
        thread_id: int | None,
        user_id: int,
        is_owner: bool,
        reply_to: dict | None,
        entities: list[dict] | None = None,
        username: str = "",
    ) -> bool:
        """主人或被授予 watch 权限的群友自然口语监视指令处理（未授权绝不响应）。"""
        can_watch = bool(is_owner or (hasattr(self, "_has_perm") and self._has_perm(user_id=user_id, username=username, chat_id=chat_id, perm="watch")))
        if not can_watch:
            return False
        has_reply = bool(isinstance(reply_to, dict) and reply_to)
        if extract_watch_list_intent(text):
            self._handle_watch_list(
                chat_id=chat_id, chat_type=chat_type, message_id=message_id, thread_id=thread_id, owner_id=user_id, is_true_owner=is_owner
            )
            return True
        rem_target = extract_watch_remove_intent(text, has_reply=has_reply)
        if rem_target is not None:
            self._handle_watch_remove(
                chat_id=chat_id,
                chat_type=chat_type,
                message_id=message_id,
                thread_id=thread_id,
                owner_id=user_id,
                target_arg=rem_target,
                reply_to=reply_to,
                entities=entities,
                is_true_owner=is_owner,
            )
            return True
        add_spec = extract_watch_add_intent(
            text,
            has_reply=has_reply,
            entities=entities,
            bot_id=getattr(self, "bot_id", None),
            bot_username=getattr(self, "bot_username", ""),
        )
        if add_spec is not None:
            self._handle_watch_add(
                chat_id=chat_id,
                chat_type=chat_type,
                chat_title=chat_title,
                message_id=message_id,
                thread_id=thread_id,
                owner_id=user_id,
                parsed=add_spec,
                reply_to=reply_to,
                is_true_owner=is_owner,
            )
            return True
        dossier_q = extract_dossier_intent(text, has_reply=has_reply)
        if dossier_q is not None:
            self._handle_member_dossier(
                chat_id=chat_id,
                chat_type=chat_type,
                message_id=message_id,
                thread_id=thread_id,
                owner_id=user_id,
                query=dossier_q,
                reply_to=reply_to,
                entities=entities,
            )
            return True
        return False
