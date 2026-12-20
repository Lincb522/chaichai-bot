"""群友互动玩法包（每日运势签到、全局骨头积分榜与群友金句墙卡片渲染。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
from html import escape as html_escape
import random
from typing import Any


_BJT = timezone(timedelta(hours=8))

# 观影运势池：(签位, 宜看, 忌讳, 柴柴寄语, 推荐检索词)
_FORTUNE_POOL: list[tuple[str, str, str, str, str]] = [
    ("上上签 · 群聊欧皇", "科幻大片 / 4K 杜比视界", "二倍速快进跳过片头", "今天手气旺到发烫，随手点开一部都能挖到神作！", "科幻"),
    ("大吉 · 爆米花满格", "高分悬疑 / 烧脑反转", "睡前看一半被剧透", "耳朵竖起来啦，今天最适合配着冰饮一口气刷完高能神剧～", "悬疑"),
    ("大吉 · 无损金耳朵", "高分动画 / 治愈日常", "开着外放忘连耳机", "节奏轻快舒坦，点一首无损歌再挑部高分动画，完美！", "动画"),
    ("中吉 · 摸鱼影评人", "轻松喜剧 / 下饭剧", "纠结选片半小时不点播放", "别在片库里反复横跳啦，今天就看一部轻松下饭的快乐片！", "喜剧"),
    ("中吉 · 深夜追剧党", "高分剧情 / 文艺佳作", "凌晨三点还在喊再看一集", "静下心看一部好电影，柴柴陪你安安静静沉浸两小时～", "剧情"),
    ("小吉 · 影迷探险家", "高燃动作 / 犯罪片", "盲目切换十条线路测速", "今天适合来点肾上腺素飙升的硬核爽片提提神！", "动作"),
    ("上吉 · 跨服收藏家", "高分日剧 / 华语佳片", "忘记清理手机旧缓存", "慢悠悠的剧情最有后劲，今天有很高概率遇到年度心头好～", "日剧"),
    ("隐藏签 · 柴柴偏爱", "奇幻冒险 / 纪录片", "一个人闷头找片不问柴柴", "被橘色小柴蹭到裤脚啦！今日幸运值拉满，骨头奖励翻倍感满满～", "奇幻"),
]


def bone_title(bones: int) -> str:
    if bones >= 500:
        return "柴柴头号大老板"
    if bones >= 260:
        return "本群常驻 VIP"
    if bones >= 120:
        return "金牌铲屎官"
    if bones >= 50:
        return "资深影迷柴友"
    return "萌新影友"


def roll_daily_fortune(user_id: int, day_key: str) -> tuple[str, str, str, str, str, int]:
    """基于 user_id + day_key 稳定抽签，返回 (签位, 宜看, 忌讳, 寄语, 推片词, 基础骨头)。"""
    seed = int(hashlib.sha256(f"chaichai-sign:{day_key}:{user_id}".encode()).hexdigest()[:12], 16)
    rng = random.Random(seed)
    title, good_for, avoid, note, hint = _FORTUNE_POOL[rng.randrange(len(_FORTUNE_POOL))]
    base_bones = rng.randint(12, 28)
    if "隐藏签" in title or "上上签" in title:
        base_bones = rng.randint(25, 36)
    return title, good_for, avoid, note, hint, base_bones


def streak_bonus(streak: int) -> int:
    if streak >= 30:
        return 25
    if streak >= 14:
        return 15
    if streak >= 7:
        return 10
    if streak >= 3:
        return 5
    return 0


def format_checkin_html(
    *,
    user_name: str,
    day_key: str,
    already_signed: bool,
    fortune_title: str,
    good_for: str,
    avoid: str,
    note: str,
    earned: int,
    bonus: int,
    total_bones: int,
    streak: int,
    movie: Any = None,
) -> str:
    head = (
        f"<b>{html_escape(user_name)} 今日已经签过到啦～</b>"
        if already_signed
        else f"<b>{html_escape(user_name)} 的每日幸运签 · {html_escape(day_key)}</b>"
    )
    lines = [
        head,
        f"签位：<b>{html_escape(fortune_title)}</b>",
        f"宜看：{html_escape(good_for)}  |  忌：{html_escape(avoid)}",
        f"<blockquote>{html_escape(note)}</blockquote>",
    ]
    if not already_signed:
        bonus_s = f"（含连签加成 +{bonus}）" if bonus > 0 else ""
        lines.append(f"本次获得：<b>+{earned} 根骨头</b>{bonus_s}")
    lines.append(
        f"当前资产：<b>{total_bones} 根骨头</b> · 连续签到 <b>{streak} 天</b> · 头衔「{bone_title(total_bones)}」"
    )
    if movie:
        yr = f" ({movie.year})" if movie.year else ""
        rt = f" · TMDB {movie.rating:.1f}" if movie.rating > 0 else ""
        lines.append(
            f'\n今日契合推片：<a href="{movie.tmdb_url}"><b>{html_escape(movie.title)}</b></a>{html_escape(yr)}{rt}'
        )
    return "\n".join(lines)


def format_rank_html(chat_title: str, rows: list[dict]) -> str:
    title = html_escape(chat_title or "本群")
    if not rows:
        return f"<b>{title} · 骨头积分榜</b>\n\n还没有群友签到或参与猜电影呢，快发 <code>/ccsign</code> 抢占榜首吧汪！"
    lines = [
        f"<b>{title} · 柴柴骨头积分榜 Top {len(rows)}</b>",
        "<i>每日 /ccsign 签到、参与 /ccguess 猜电影均可赚骨头积分</i>",
        "",
    ]
    medals = ["1.", "2.", "3."]
    for idx, r in enumerate(rows, start=1):
        prefix = medals[idx - 1] if idx <= 3 else f"{idx}."
        name = html_escape(str(r.get("user_name") or f"群友{r.get('user_id')}"))
        bones = int(r.get("bones") or 0)
        streak = int(r.get("streak") or 0)
        wins = int(r.get("guess_wins") or 0)
        extras: list[str] = [f"{bones} 骨头"]
        if streak > 0:
            extras.append(f"连签 {streak} 天")
        if wins > 0:
            extras.append(f"猜中 {wins} 次")
        lines.append(f"{prefix} <b>{name}</b>  ·  {' · '.join(extras)}  [{bone_title(bones)}]")
    return "\n".join(lines)


def build_tg_msg_link(chat_id: int, message_id: int) -> str:
    if chat_id < -1000000000000 and message_id > 0:
        internal = str(chat_id)[4:]
        return f"https://t.me/c/{internal}/{message_id}"
    return ""


def _quote_source_badge(source: str) -> str:
    s = str(source or "manual").strip().lower()
    if s == "auto":
        return "柴柴静默学到"
    if s == "taught":
        return "主动教会柴柴"
    return "拍案收藏"


def format_quote_card_html(quote: dict, *, total_count: int = 0) -> str:
    author = html_escape(str(quote.get("author_name") or "神秘群友"))
    text = html_escape(str(quote.get("text") or "").strip())
    saved_by = html_escape(str(quote.get("saved_by_name") or ""))
    src = str(quote.get("source") or "manual").strip().lower()
    ctx_note = html_escape(str(quote.get("context_note") or "").strip())
    tags = html_escape(str(quote.get("tags") or "").strip())
    ts = float(quote.get("created_at") or 0)
    date_s = datetime.fromtimestamp(ts, _BJT).strftime("%Y-%m-%d") if ts > 0 else ""
    link = build_tg_msg_link(int(quote.get("chat_id") or 0), int(quote.get("message_id") or 0))
    qid = int(quote.get("id") or 0)

    lines = [
        f"<b>群友金句墙 #{qid}</b>  <code>{_quote_source_badge(src)}</code>"
        + (f"  <i>（本群共 {total_count} 条）</i>" if total_count > 0 else ""),
        f"<blockquote>「{text}」</blockquote>",
        f"— <b>{author}</b>" + (f" · {date_s}" if date_s else "") + (f'  <a href="{link}">[原话直达]</a>' if link else ""),
    ]
    if ctx_note:
        lines.append(f"💡 <i>梗点：{ctx_note}</i>" + (f"  <code>{tags}</code>" if tags else ""))
    elif tags:
        lines.append(f"🏷️ <code>{tags}</code>")
    if saved_by and src != "auto":
        verb = "教会柴柴" if src == "taught" else "拍案收藏"
        lines.append(f"<i>由 {saved_by} {verb}</i>")
    return "\n".join(lines)


def format_quote_list_html(chat_title: str, quotes: list[dict], total: int) -> str:
    title = html_escape(chat_title or "本群")
    if not quotes:
        return (
            f"<b>{title} · 群友金句墙</b>\n\n"
            "墙上还空空如也～看到神发言时，可以<b>回复那条消息</b>发 <code>/ccquote</code> 或直接喊「柴柴 学这句金句」，柴柴平时也会默默挑真正够高能的神梗记下来！"
        )
    lines = [f"<b>{title} · 已学/收藏金句（共 {total} 条）</b>", ""]
    for q in quotes:
        qid = int(q.get("id") or 0)
        author = html_escape(str(q.get("author_name") or "群友"))
        src = str(q.get("source") or "manual").strip().lower()
        src_mark = "🤖" if src == "auto" else ("🎓" if src == "taught" else "📌")
        raw = " ".join(str(q.get("text") or "").split())
        short = raw if len(raw) <= 56 else raw[:55] + "…"
        lines.append(f"• {src_mark} <code>#{qid}</code> <b>{author}</b>：「{html_escape(short)}」")
    lines.append("\n回复神发言发 <code>/ccquote</code> 或喊「柴柴 学这句金句」可主动教柴柴；发 <code>/ccquotes</code> 随机抽一条回顾。")
    return "\n".join(lines)


