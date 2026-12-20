"""柴柴海龟汤推理游戏引擎：AI 主持人裁判 + 离线兜底裁判 + 零误触群聊拦截 + 防刷骨头风控。"""
from __future__ import annotations

from dataclasses import dataclass
import html
import json
import logging
import re
import secrets
import threading
import time
from typing import Any

from .llm import LLMError
from .turtle_soup_bank import (
    CATEGORY_META,
    TOTAL_SOUP_COUNT,
    TurtleSoupEntry,
    get_bank_stats,
    get_soup,
    parse_soup_arg,
    pick_random_soup,
)

log = logging.getLogger("chaichai.soup")

SOUP_MAX_DURATION_SEC = 1200  # 单局最长 20 分钟自动释放
SOUP_MAX_TURNS = 45           # 单局最多 45 轮提问

# 显式局内提问/推理前缀（在群聊中即使不回复汤卡也能精准命中且零误触普通闲聊）
_SOUP_EXPLICIT_PREFIX_RE = re.compile(
    r"^(?:问|提问|猜|猜测|答|回答|汤底|真相|答案|推理|还原|解谜|破案)\s*[:：\-—\s]\s*(.+)$",
    re.I | re.S,
)
_SOUP_ATTEMPT_SOLVE_RE = re.compile(
    r"(?:汤底|真相|答案|还原|破案|推理如下|我猜真相|真相是|原来是|所以才|整个过程|完整答案)",
    re.I,
)
_SOUP_SHORT_QUESTION_RE = re.compile(
    r"(?:吗|么|嘛|呢|是不是|有没有|对不对|行不行|能不能|会不会|难道|还是|？|\?)\s*$",
    re.I,
)
_SOUP_IN_GAME_HINT_RE = re.compile(r"^(?:提示|要提示|给提示|来个提示|hint)$", re.I)
_SOUP_IN_GAME_PROG_RE = re.compile(r"^(?:进度|看进度|破案进度|状态|汤面|重看|重看题目|看题目|status)$", re.I)
_SOUP_IN_GAME_REVEAL_RE = re.compile(r"^(?:揭晓|揭晓汤底|看汤底|看答案|放弃|认输|公布答案|giveup|reveal)$", re.I)
_SOUP_SETTLE_CMD_RE = re.compile(r"^(?:结算|补发|发奖|判赢|算赢|settle|award|win)(?:[\s:：]+(.*))?$", re.I)

_STOP_CHARS = set("的是了吗么呢呀啊吧哦嘛哈啦个一在不有和与或也就都把被让给向从到对为着过这那你我他她它们谁什么哪怎么为啥为什么怎么回事其实原来因为所以如果虽然但是然后并且还是是不是有没有对不对可以能够应该可能一定非常特别十分比较大概好像似乎感觉觉得猜想请问一下")

_SOUP_BOT_CARD_MARKERS = (
    "海龟汤推理",
    "海龟汤提示",
    "海龟汤推理面板",
    "本局海龟汤已揭晓汤底",
    "成功喝干这碗海龟汤",
    "柴柴十万海龟汤题库总览",
    "汤底真相：",
    "这碗海龟汤已经结束",
)
_SOUP_JUDGE_CARD_RE = re.compile(r"^[✅❌⚪️🔥🎉]\s*(?:是|否|无关|很接近|还原汤底).*#\d{6}", re.S)


def is_turtle_soup_bot_text(text: str) -> bool:
    """识别一条消息正文是否属于柴柴发出的海龟汤卡片/裁判回复（用于隔离普通聊天与拦截旧局回复）。"""
    s = str(text or "").strip()
    if not s:
        return False
    if any(mk in s for mk in _SOUP_BOT_CARD_MARKERS):
        return True
    if _SOUP_JUDGE_CARD_RE.search(s):
        return True
    if "线索 " in s and "轮" in s and re.search(r"#\d{6}", s):
        return True
    return False


_VERDICT_BADGE: dict[str, tuple[str, str]] = {
    "yes": ("✅", "是"),
    "no": ("❌", "否"),
    "irrelevant": ("⚪️", "无关"),
    "partial": ("🔥", "很接近 / 部分正确"),
    "solved": ("🎉", "还原汤底！"),
}

_JUDGE_SYSTEM_PROMPT = """你是海龟汤推理游戏的主持人（柴柴）。玩家只能看到【汤面】，看不到【汤底】和【核心要素】。
你必须严格依据【汤底】与【核心要素】对玩家的本轮发言做出公正、准确、克制的裁决，并输出**严格 JSON**（严禁 Markdown 代码块、严禁额外文字）：

{
  "verdict": "yes | no | irrelevant | partial | solved",
  "matched_facts": [0, 1],
  "comment": "15~48字以内的简短主持回应，符合当前人设语气，绝不剧透未猜出的汤底"
}

铁律（必须 100% 遵守）：
1. verdict 只能取以下五个值之一：
   - "yes"：玩家提问或猜测符合汤底事实（或是非题答案为“是”）。
   - "no"：玩家提问或猜测与汤底事实相反（或是非题答案为“否”）。
   - "irrelevant"：玩家问的细节在汤底中未提及、或与核心诡计因果无关。
   - "partial"：玩家的问题或推论一部分对、一部分错，或已经逼近关键反转但还差最后一步。
   - "solved"：玩家**明确且完整地还原了核心反转与关键因果**（而非只问了一个局部是非题！）。
2. **防提前放水铁律**：如果玩家只是问了单个是非问题（例如“是盲人吗？”“跟职业有关吗？”），就算问对了核心线索，也只能判 "yes"，绝不能直接判 "solved"！必须等玩家把**主要原因和真相**串起来说出才判 "solved"。
3. matched_facts 填入本轮玩家刚刚说中或问中的【核心要素编号】（从 0 开始的整数数组，没命中则填 []）。
4. **防剧透铁律**：当 verdict 不是 "solved" 时，comment **绝对禁止**说出玩家还没猜到的汤底关键词、职业、反转机制或答案！只能简短点评“方向对了 / 思路歪了 / 差临门一脚”等。
5. 严格遵守身份称呼边界：群聊中面对普通群友绝不称呼对方为「主人」「主子」。
6. **严禁串台与出戏铁律**：你现在只是纯独立的海龟汤推理游戏主持人，与任何 App/播放器/客服工作完全无关！严禁跳出主持人身份提及群管、客服排查或知识库等无关词汇，也绝不顺着玩家脑补胡编【汤底】中不存在的剧情！"""


@dataclass
class SoupJudgeResult:
    verdict: str               # yes | no | irrelevant | partial | solved
    comment: str
    matched_facts: list[int]
    used_llm: bool = False


def _extract_cjk_ngrams(text: str) -> set[str]:
    clean = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]+", " ", str(text or "").lower()).strip()
    grams: set[str] = set()
    for part in clean.split():
        if part.isascii():
            if len(part) >= 2:
                grams.add(part)
            continue
        filtered = "".join(ch for ch in part if ch not in _STOP_CHARS)
        if len(filtered) >= 2:
            for i in range(len(filtered) - 1):
                grams.add(filtered[i : i + 2])
            for i in range(len(filtered) - 2):
                grams.add(filtered[i : i + 3])
        elif len(part) >= 2:
            grams.add(part)
    return grams


def _keyword_hit(text_low: str, kw: str) -> bool:
    k = str(kw or "").strip().lower()
    if not k:
        return False
    if k in text_low:
        return True
    if len(k) >= 4:
        # 对较长短语允许 2 字核心子片命中（至少 2 片或 50% 覆盖）
        sub = _extract_cjk_ngrams(k)
        if len(sub) >= 2:
            hits = sum(1 for g in sub if g in text_low)
            return hits >= max(2, len(sub) // 2)
    return False


def judge_turtle_soup_offline(
    entry: TurtleSoupEntry,
    question: str,
    confirmed_facts: set[int] | None = None,
) -> SoupJudgeResult:
    """零依赖离线兜底裁判：当 LLM 未配置或超时时仍可精准玩转全部 100,167 道海龟汤。"""
    q = " ".join(str(question or "").strip().split())
    q_low = q.lower()
    confirmed = set(confirmed_facts or set())
    q_grams = _extract_cjk_ngrams(q)

    # 1. 检测本轮命中的核心破案要素
    matched_now: list[int] = []
    for idx, fact in enumerate(entry.key_facts):
        f_grams = _extract_cjk_ngrams(fact)
        if not f_grams:
            continue
        overlap = len(q_grams & f_grams)
        ratio = overlap / max(1, min(len(f_grams), 6))
        if overlap >= 2 or ratio >= 0.45:
            matched_now.append(idx)

    # 2. 正向关键词与反向干扰词打分
    yes_hits = [kw for kw in entry.yes_keywords if _keyword_hit(q_low, kw)]
    no_hits = [kw for kw in entry.no_keywords if _keyword_hit(q_low, kw)]

    # 同时计算与完整汤底的重叠度
    truth_grams = _extract_cjk_ngrams(entry.truth)
    truth_overlap = len(q_grams & truth_grams)

    # 3. 区分「普通是非问句」与「尝试完整还原真相」
    ends_with_qmark = q.endswith(("?", "？"))
    explicit_solve = bool(_SOUP_ATTEMPT_SOLVE_RE.search(q))
    is_short_q = (len(q) <= 28 and bool(_SOUP_SHORT_QUESTION_RE.search(q)) and not explicit_solve) or (ends_with_qmark and not explicit_solve)
    trying_to_solve = explicit_solve or (len(q) >= 20 and not is_short_q)

    all_confirmed = confirmed | set(matched_now)
    total_facts = max(1, len(entry.key_facts))
    fact_ratio = len(all_confirmed) / total_facts

    # 4. 破案成功判定（严防单字误判，确保玩家确实说出了关键真相）
    if trying_to_solve and not no_hits:
        strong_truth = truth_overlap >= 6 and len(yes_hits) >= 2
        strong_facts = len(matched_now) >= 2 or (fact_ratio >= 0.66 and (len(yes_hits) >= 2 or truth_overlap >= 4))
        direct_core = len(yes_hits) >= 3 and len(q) >= 14
        if strong_truth or strong_facts or direct_core:
            all_idxs = list(range(len(entry.key_facts)))
            return SoupJudgeResult(
                verdict="solved",
                comment="太强了！关键逻辑和真相几乎完全吻合，这碗汤被你喝干啦！",
                matched_facts=all_idxs,
                used_llm=False,
            )

    # 5. 非破案裁决
    if yes_hits and no_hits:
        return SoupJudgeResult(
            verdict="partial",
            comment="一半踩在点子上、一半跑偏啦，试着把两个猜想拆开单独问～",
            matched_facts=matched_now,
            used_llm=False,
        )
    if no_hits and not matched_now:
        return SoupJudgeResult(
            verdict="no",
            comment="不是这个方向哦，先把这个干扰念头划掉，换个角度想想～",
            matched_facts=[],
            used_llm=False,
        )
    if len(matched_now) >= 2 or (len(yes_hits) >= 2 and not is_short_q) or (truth_overlap >= 5 and not is_short_q):
        return SoupJudgeResult(
            verdict="partial",
            comment="哇，离真相就差临门一脚了！再把前因后果完整串起来说说看～",
            matched_facts=matched_now,
            used_llm=False,
        )
    if yes_hits or matched_now or truth_overlap >= 3:
        return SoupJudgeResult(
            verdict="yes",
            comment="方向踩对啦！顺着这个线索继续往下挖～",
            matched_facts=matched_now,
            used_llm=False,
        )
    return SoupJudgeResult(
        verdict="irrelevant",
        comment="这条和汤底的核心反转没太大关系，不妨盯紧汤面里最反常的细节问问～",
        matched_facts=[],
        used_llm=False,
    )


def _parse_judge_json(raw: str, max_facts: int) -> SoupJudgeResult | None:
    txt = str(raw or "").strip()
    if not txt:
        return None
    # 剥离可能出现的 ```json ... ``` 包裹
    m_fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", txt, re.S | re.I)
    if m_fence:
        txt = m_fence.group(1)
    else:
        l_idx = txt.find("{")
        r_idx = txt.rfind("}")
        if l_idx != -1 and r_idx > l_idx:
            txt = txt[l_idx : r_idx + 1]
    try:
        data = json.loads(txt)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    verdict = str(data.get("verdict") or "").strip().lower()
    alias_map = {
        "是": "yes", "true": "yes", "right": "yes",
        "否": "no", "不是": "no", "false": "no", "wrong": "no",
        "无关": "irrelevant", "不重要": "irrelevant", "none": "irrelevant",
        "接近": "partial", "部分": "partial", "部分正确": "partial", "close": "partial",
        "破案": "solved", "猜中": "solved", "正确": "solved", "win": "solved",
    }
    verdict = alias_map.get(verdict, verdict)
    if verdict not in _VERDICT_BADGE:
        return None
    matched_raw = data.get("matched_facts")
    matched: list[int] = []
    if isinstance(matched_raw, list):
        for x in matched_raw:
            try:
                xi = int(x)
                if 0 <= xi < max_facts and xi not in matched:
                    matched.append(xi)
            except (TypeError, ValueError):
                continue
    comment = " ".join(str(data.get("comment") or "").split())[:90]
    if not comment:
        defaults = {
            "yes": "没错，继续顺着这条线挖下去！",
            "no": "不对哦，换个思路试试看～",
            "irrelevant": "这个和关键真相关系不大，盯着汤面里最奇怪的地方问吧～",
            "partial": "已经非常接近真相了，试着把完整原因串起来说！",
            "solved": "精彩！完全还原了这碗海龟汤的真相！",
        }
        comment = defaults[verdict]
    return SoupJudgeResult(verdict=verdict, comment=comment, matched_facts=matched, used_llm=True)


def judge_turtle_soup_with_llm(
    llm: Any,
    *,
    entry: TurtleSoupEntry,
    question: str,
    history: list[dict[str, str]],
    confirmed_facts: set[int],
    persona_tone: str = "",
    identity_block: str = "",
) -> SoupJudgeResult:
    """优先使用 LLM 主持人做精准语境裁决，不可用或失败时 0 感知无缝降级离线裁判。"""
    if not llm or not getattr(llm, "ready", False):
        return judge_turtle_soup_offline(entry, question, confirmed_facts)

    facts_lines = "\n".join(
        f"  [{i}] {f}" + ("（已确认）" if i in confirmed_facts else "")
        for i, f in enumerate(entry.key_facts)
    )
    hist_lines = ""
    if history:
        recent = history[-6:]
        hist_lines = "\n".join(
            f"- {h.get('user', '玩家')}: {h.get('q', '')} -> {h.get('verdict', '')}"
            for h in recent
        )
    sys_prompt = _JUDGE_SYSTEM_PROMPT
    if persona_tone:
        sys_prompt += f"\n\n【当前人设风格（仅用于 comment 润色，绝不影响裁决公正性）】\n{persona_tone[:320]}"
    if identity_block:
        sys_prompt += f"\n\n{identity_block}"

    user_prompt = (
        f"【汤题】《{entry.title}》（{entry.category_label} · {entry.code}）\n"
        f"【汤面】{entry.surface}\n"
        f"【完整汤底（绝对保密，未破案前严禁剧透）】{entry.truth}\n"
        f"【核心破案要素】\n{facts_lines}\n"
        + (f"【最近几轮问答】\n{hist_lines}\n" if hist_lines else "")
        + f"\n【玩家本轮发言】\n{question}\n\n请只输出 JSON。"
    )
    t0 = time.monotonic()
    try:
        gate_model = getattr(getattr(llm, "config", None), "effective_gate_model", None) or None
        raw = llm.chat(
            [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_prompt},
            ],
            model=gate_model,
            temperature=0.2,
            max_tokens=260,
            json_mode=True,
            reasoning_effort="none",
            timeout_sec=10,
            retry_on_timeout=False,
        )
        parsed = _parse_judge_json(raw, len(entry.key_facts))
        if parsed is not None:
            # 额外防放水护栏：极短纯疑问句（如「是男的吗？」）绝不误判直接破案
            q_clean = " ".join(str(question or "").split())
            if (
                parsed.verdict == "solved"
                and len(q_clean) <= 12
                and bool(_SOUP_SHORT_QUESTION_RE.search(q_clean))
                and not _SOUP_ATTEMPT_SOLVE_RE.search(q_clean)
            ):
                parsed.verdict = "yes"
                parsed.comment = "点到关键处了！再把整件事的来龙去脉完整说出来就算破案～"
            log.info("turtle soup llm judge ok (%s, %.2fs -> %s)", entry.code, time.monotonic() - t0, parsed.verdict)
            return parsed
        log.warning("turtle soup llm judge invalid json (%s, %.2fs), fallback offline", entry.code, time.monotonic() - t0)
    except (LLMError, Exception) as exc:
        log.warning("turtle soup llm judge fallback offline (%s, %.2fs): %s", entry.code, time.monotonic() - t0, exc)
    return judge_turtle_soup_offline(entry, question, confirmed_facts)


# ════════════════════════════════════════════════════════════════════
# Telegram HTML 卡片渲染
# ════════════════════════════════════════════════════════════════════

def _progress_bar(done: int, total: int, width: int = 8) -> str:
    t = max(1, int(total))
    d = max(0, min(t, int(done)))
    filled = round((d / t) * width)
    return "▓" * filled + "░" * (width - filled)


def format_soup_start_html(entry: TurtleSoupEntry, *, is_private: bool = False) -> str:
    source_tag = "大师原汤" if entry.is_handcrafted else "十万汤库"
    play_guide = (
        "直接发消息向我提是非题（或发 <code>汤底：你的推理</code> 还原真相），我只答「是 / 否 / 无关」！"
        if is_private
        else "<b>直接回复本条消息</b> 提是非题，或发 <code>问：xxx</code> / <code>汤底：xxx</code>，柴柴只答「是 / 否 / 无关」！"
    )
    return (
        f"{entry.category_emoji} <b>海龟汤推理</b>  <code>{entry.code}</code>  "
        f"<code>{html.escape(entry.category_label)}</code>  <code>{html.escape(entry.difficulty_label)}</code>\n\n"
        f"<blockquote><b>《{html.escape(entry.title)}》</b>\n"
        f"{html.escape(entry.surface)}</blockquote>\n\n"
        f"{play_guide}\n"
        f"<i>内置 {TOTAL_SOUP_COUNT:,} 道独立汤库（{source_tag}） · 0 提示破案 +20 骨头 · 满 45 秒可投票揭晓</i>"
    )


def build_soup_start_markup(round_id: str, hints_used: int = 0) -> dict:
    return {
        "inline_keyboard": [
            [
                {"text": f"💡 要提示 ({hints_used}/3)", "callback_data": f"soup:hint:{round_id}"},
                {"text": "📊 推理进度", "callback_data": f"soup:prog:{round_id}"},
                {"text": "🔍 揭晓汤底", "callback_data": f"soup:reveal:{round_id}"},
            ],
            [
                {"text": f"📚 十万汤库 ({TOTAL_SOUP_COUNT:,}题)", "callback_data": "soup:bank:0"},
            ],
        ]
    }


def format_soup_judge_html(
    *,
    entry: TurtleSoupEntry,
    user_name: str,
    question: str,
    result: SoupJudgeResult,
    turns: int,
    confirmed_count: int,
    newly_unlocked: int,
) -> str:
    emoji, label = _VERDICT_BADGE.get(result.verdict, ("⚪️", "无关"))
    total_facts = max(1, len(entry.key_facts))
    bar = _progress_bar(confirmed_count, total_facts)
    q_short = question if len(question) <= 46 else question[:45] + "…"
    unlock_note = f"\n✨ <i>新锁定 {newly_unlocked} 条关键线索方向！</i>" if newly_unlocked > 0 else ""
    mode_tag = "" if result.used_llm else " · 离线裁判"
    return (
        f"{emoji} <b>{label}</b>  ·  <code>{entry.code}</code>  <i>{html.escape(user_name)}</i>\n"
        f"<blockquote>「{html.escape(q_short)}」\n{html.escape(result.comment)}</blockquote>"
        f"{unlock_note}\n"
        f"<code>{bar}</code> 线索 {confirmed_count}/{total_facts}  ·  第 {turns}/{SOUP_MAX_TURNS} 轮{mode_tag}"
    )


def format_soup_hint_html(entry: TurtleSoupEntry, hint_level: int) -> str:
    idx = max(0, min(len(entry.hints) - 1, hint_level - 1))
    hint_txt = entry.hints[idx] if entry.hints else "紧盯汤面里最反常的细节发问！"
    reward_map = {1: 14, 2: 9, 3: 5}
    rem_reward = reward_map.get(hint_level, 5)
    return (
        f"💡 <b>海龟汤提示 {hint_level}/3</b>  <code>{entry.code}</code> 《{html.escape(entry.title)}》\n\n"
        f"<blockquote>{html.escape(hint_txt)}</blockquote>\n"
        f"<i>当前破案基础奖励调整为 +{rem_reward} 骨头，继续推理吧！</i>"
    )


def format_soup_progress_html(sess: dict[str, Any]) -> str:
    entry: TurtleSoupEntry = sess["entry"]
    confirmed: set[int] = sess.get("confirmed_facts") or set()
    turns = int(sess.get("turns") or 0)
    hints_used = int(sess.get("hints_used") or 0)
    elapsed = max(1, int(time.time() - float(sess.get("started_at") or time.time())))
    mins, secs = divmod(elapsed, 60)
    time_txt = f"{mins}分{secs:02d}秒" if mins else f"{secs}秒"
    total_facts = max(1, len(entry.key_facts))
    bar = _progress_bar(len(confirmed), total_facts)
    yes_log = [h for h in (sess.get("history") or []) if h.get("verdict") in {"yes", "partial"}][-6:]
    lines = [
        f"📊 <b>海龟汤推理面板</b>  <code>{entry.code}</code> 《{html.escape(entry.title)}》",
        f"<blockquote>{html.escape(entry.surface)}</blockquote>",
        f"进度：<code>{bar}</code> 已锁定 <b>{len(confirmed)}/{total_facts}</b> 条关键要素 · 已问 {turns}/{SOUP_MAX_TURNS} 轮 · 已用提示 {hints_used}/3 · 用时 {time_txt}",
    ]
    if yes_log:
        clue_rows = "\n".join(
            f"• {html.escape(str(h.get('q') or '')[:38])}（{'✅ 是' if h.get('verdict') == 'yes' else '🔥 很接近'}）"
            for h in yes_log
        )
        lines.append(f"<b>近期有效线索：</b>\n{clue_rows}")
    else:
        lines.append("<i>暂未问出明确正向线索，试着从人物身份、时间地点或反常细节切入～</i>")
    return "\n\n".join(lines)


def format_soup_bank_html() -> str:
    st = get_bank_stats()
    cat_lines = []
    for ckey, (cname, cemoji) in CATEGORY_META.items():
        cnt = int(st["by_category"].get(ckey, 0))
        cat_lines.append(f"{cemoji} <b>{cname}</b>：<code>{cnt:,}</code> 道  （<code>/ccsoup {cname[:2]}</code>）")
    return (
        f"📚 <b>柴柴十万海龟汤题库总览</b>\n\n"
        f"<blockquote>"
        f"总内置汤量：<b>{st['total']:,}</b> 道（全部独立唯一编号 <code>#000001</code> ~ <code>#{st['total']:06d}</code>）\n"
        f"• 精选大师手写原汤：<b>{st['handcrafted']:,}</b> 道\n"
        f"• {st['blueprints']} 套因果闭环诡计矩阵：<b>{st['procedural']:,}</b> 道\n"
        f"• 支持指定题号：<code>/ccsoup #066033</code> · 指定难度：<code>/ccsoup 硬核</code>"
        f"</blockquote>\n\n"
        + "\n".join(cat_lines)
        + "\n\n<i>点击下方按钮即可立刻开一碗对应流派的新汤 👇</i>"
    )


def build_soup_category_markup() -> dict:
    cats = list(CATEGORY_META.items())
    row1 = [{"text": f"{em} {nm[:2]}", "callback_data": f"soup:again:{ck}"} for ck, (nm, em) in cats[:3]]
    row2 = [{"text": f"{em} {nm[:2]}", "callback_data": f"soup:again:{ck}"} for ck, (nm, em) in cats[3:6]]
    row3 = [{"text": "🥣 随机来一碗", "callback_data": "soup:again:all"}]
    return {"inline_keyboard": [row1, row2, row3]}


def build_soup_end_markup() -> dict:
    return {
        "inline_keyboard": [
            [
                {"text": "🥣 再来一碗", "callback_data": "soup:again:all"},
                {"text": "🕵️ 本格悬疑", "callback_data": "soup:again:mystery"},
                {"text": "🌒 红汤微恐", "callback_data": "soup:again:spooky"},
            ],
            [
                {"text": "🕯️ 温情治愈", "callback_data": "soup:again:warm"},
                {"text": "🌀 变格脑洞", "callback_data": "soup:again:scifi"},
                {"text": "📚 十万汤库", "callback_data": "soup:bank:0"},
            ],
        ]
    }


# ════════════════════════════════════════════════════════════════════
# ChaiChaiBot Mixin：海龟汤全链路编排
# ════════════════════════════════════════════════════════════════════

class ChaiChaiTurtleSoupMixin:
    """挂载在 ChaiChaiBot 上的海龟汤游戏能力（依赖 self.api/storage/runtime/llm/config）。"""

    def _init_turtle_soup_state(self) -> None:
        self._soup_sessions: dict[int, dict[str, Any]] = {}
        self._soup_last_end: dict[int, float] = {}
        self._soup_reveal_user_cd: dict[tuple[int, int], float] = {}
        self._soup_user_ask_cd: dict[tuple[int, int], float] = {}
        self._soup_lock = threading.Lock()

    def _save_soup_session_kv(self, chat_id: int, sess: dict[str, Any] | None) -> None:
        key = f"soup_sess:{int(chat_id)}"
        if not sess:
            try:
                self.storage.set_kv(key, "")
            except Exception:
                pass
            return
        try:
            entry: TurtleSoupEntry = sess["entry"]
            payload = {
                "round_id": str(sess.get("round_id") or ""),
                "soup_id": int(entry.soup_id),
                "started_at": float(sess.get("started_at") or 0.0),
                "starter_id": int(sess.get("starter_id") or 0),
                "starter_name": str(sess.get("starter_name") or ""),
                "hints_used": int(sess.get("hints_used") or 0),
                "turns": int(sess.get("turns") or 0),
                "confirmed_facts": sorted(int(x) for x in (sess.get("confirmed_facts") or set())),
                "reveal_votes": sorted(int(x) for x in (sess.get("reveal_votes") or set())),
                "history": list(sess.get("history") or [])[-20:],
                "contributors": {str(k): v for k, v in (sess.get("contributors") or {}).items()},
                "track_msg_ids": sorted(int(x) for x in (sess.get("track_msg_ids") or set()))[-60:],
                "cleanup_mids": [int(x) for x in (sess.get("cleanup_mids") or [])][-60:],
                "prompt_msg_id": int(sess.get("prompt_msg_id") or 0),
            }
            self.storage.set_kv(key, json.dumps(payload, ensure_ascii=False))
        except Exception:
            pass

    def _get_soup_session_locked(self, chat_id: int, now: float | None = None) -> dict[str, Any] | None:
        """需在持有 self._soup_lock 时调用：优先读内存，缺失时自动从 SQLite KV 恢复未过期海龟汤局。"""
        ts = time.time() if now is None else now
        sess = self._soup_sessions.get(chat_id)
        if sess is None:
            try:
                raw = self.storage.get_kv(f"soup_sess:{int(chat_id)}", "")
                if raw:
                    d = json.loads(raw)
                    if isinstance(d, dict) and ts - float(d.get("started_at") or 0) < SOUP_MAX_DURATION_SEC:
                        entry = get_soup(int(d.get("soup_id") or 0))
                        if entry is not None:
                            sess = {
                                "round_id": str(d.get("round_id") or ""),
                                "entry": entry,
                                "started_at": float(d.get("started_at") or ts),
                                "starter_id": int(d.get("starter_id") or 0),
                                "starter_name": str(d.get("starter_name") or ""),
                                "hints_used": int(d.get("hints_used") or 0),
                                "turns": int(d.get("turns") or 0),
                                "confirmed_facts": set(int(x) for x in (d.get("confirmed_facts") or [])),
                                "reveal_votes": set(int(x) for x in (d.get("reveal_votes") or [])),
                                "history": list(d.get("history") or []),
                                "contributors": {int(k): v for k, v in (d.get("contributors") or {}).items() if str(k).lstrip("-").isdigit()},
                                "track_msg_ids": set(int(x) for x in (d.get("track_msg_ids") or [])),
                                "cleanup_mids": [int(x) for x in (d.get("cleanup_mids") or [])],
                                "prompt_msg_id": int(d.get("prompt_msg_id") or 0),
                            }
                            self._soup_sessions[chat_id] = sess
                    elif raw:
                        self._save_soup_session_kv(chat_id, None)
            except Exception:
                sess = None
        if sess and ts - float(sess.get("started_at") or 0) >= SOUP_MAX_DURATION_SEC:
            self._soup_sessions.pop(chat_id, None)
            self._save_soup_session_kv(chat_id, None)
            return None
        return sess

    def _load_soup_history(self, chat_id: int) -> list[int]:
        try:
            raw = json.loads(self.storage.get_kv(f"soup_hist:{int(chat_id)}", "[]") or "[]")
            if isinstance(raw, list):
                return [int(x) for x in raw if str(x).isdigit()][-2000:]
        except Exception:
            pass
        return []

    def _record_soup_history(self, chat_id: int, soup_id: int) -> None:
        ids = self._load_soup_history(chat_id)
        sid = int(soup_id)
        if sid > 0:
            ids = [x for x in ids if x != sid]
            ids.append(sid)
            self.storage.set_kv(f"soup_hist:{int(chat_id)}", json.dumps(ids[-2000:]))

    def _soup_enabled(self, *, chat_type: str, cs: dict, rt: dict) -> bool:
        return bool(
            self._feature_enabled("fun", chat_type=chat_type, cs=cs, rt=rt)
            and rt.get("turtle_soup_enabled", True)
        )

    def _soup_strip_bot_prefix(self, text: str) -> tuple[str, bool]:
        """剥离 @bot_username 或 柴柴 昵称前缀，返回 (剩余正文, 是否显式呼唤了柴柴)。"""
        s = " ".join(str(text or "").strip().split())
        if not s:
            return "", False
        called = False
        b_uname = str(getattr(self, "bot_username", "") or "").strip().lstrip("@")
        if b_uname:
            m_at = re.match(rf"^@{re.escape(b_uname)}[\s,，:：~～]*", s, re.I)
            if m_at:
                s = s[m_at.end() :].strip()
                called = True
        aliases = getattr(self.config, "bot_aliases", ("柴柴", "chaichai", "柴犬")) or ("柴柴",)
        pat = "|".join(re.escape(a) for a in sorted(aliases, key=len, reverse=True) if a)
        if pat and not called:
            m_al = re.match(rf"^(?:{pat})[\s,，:：~～啊呀哈]+", s, re.I)
            if m_al:
                s = s[m_al.end() :].strip()
                called = True
        return s, called

    def _handle_turtle_soup_command(
        self,
        *,
        chat_id: int,
        chat_type: str,
        message_id: int,
        thread_id: int | None,
        user_id: int,
        user_name: str,
        username: str = "",
        is_owner: bool = False,
        arg: str = "",
        reply_to: dict | None = None,
        raw_msg: dict | None = None,
        cs: dict | None = None,
        rt: dict | None = None,
    ) -> None:
        rt = rt if rt is not None else self.runtime.get_all()
        cs = cs if cs is not None else (self.storage.get_chat_settings(chat_id) if chat_type != "private" else {})
        clean_arg = " ".join(str(arg or "").strip().split())
        low_arg = clean_arg.lower()

        # 0. 主人/管理员手动结算或补发海龟汤奖励（不受海龟汤临时开关影响，随时可给群友补发）
        m_settle = _SOUP_SETTLE_CMD_RE.match(clean_arg)
        if m_settle:
            self._handle_turtle_soup_settle(
                chat_id=chat_id,
                chat_type=chat_type,
                message_id=message_id,
                thread_id=thread_id,
                operator_id=user_id,
                operator_name=user_name,
                is_owner=is_owner,
                arg=str(m_settle.group(1) or "").strip(),
                reply_to=reply_to,
                raw_msg=raw_msg,
                rt=rt,
            )
            return

        if not self._soup_enabled(chat_type=chat_type, cs=cs, rt=rt):
            self.api.send_message(
                chat_id,
                "本群或全局当前已关闭海龟汤推理玩法哦～",
                reply_to_message_id=(message_id or None),
                thread_id=thread_id,
            )
            return

        # 1. 子命令：题库总览
        if low_arg in {"bank", "stats", "list", "info", "题库", "分类", "数量", "总览", "帮助", "help"}:
            self.api.send_message(
                chat_id,
                format_soup_bank_html(),
                reply_to_message_id=(message_id or None),
                thread_id=thread_id,
                reply_markup=build_soup_category_markup(),
            )
            return

        # 2. 局内快捷子命令：提示 / 进度 / 揭晓
        if _SOUP_IN_GAME_HINT_RE.fullmatch(clean_arg):
            self._soup_send_hint(chat_id=chat_id, thread_id=thread_id, user_id=user_id, is_owner=is_owner, reply_mid=message_id, rt=rt)
            return
        if _SOUP_IN_GAME_PROG_RE.fullmatch(clean_arg):
            self._soup_send_progress(chat_id=chat_id, thread_id=thread_id, reply_mid=message_id)
            return
        if _SOUP_IN_GAME_REVEAL_RE.fullmatch(clean_arg):
            self._soup_try_reveal(chat_id=chat_id, thread_id=thread_id, user_id=user_id, is_owner=is_owner, reply_mid=message_id, rt=rt)
            return

        # 3. 开局冷却与当前进行中局检查
        now = time.time()
        grp_cd = max(0, int(rt["turtle_soup_group_cooldown_sec"]) if rt.get("turtle_soup_group_cooldown_sec") is not None else 45)
        with self._soup_lock:
            existing = self._get_soup_session_locked(chat_id, now)
            if existing:
                # 已有进行中局，不强制顶掉，贴心重发题目进度引导
                prog_html = format_soup_progress_html(existing)
                rid = str(existing.get("round_id") or "")
                hints_used = int(existing.get("hints_used") or 0)
                self.api.send_message(
                    chat_id,
                    "🍲 本群正在喝这碗海龟汤呢，先把它破案或揭晓再开新局吧～\n\n" + prog_html,
                    reply_to_message_id=(message_id or None),
                    thread_id=thread_id,
                    reply_markup=build_soup_start_markup(rid, hints_used),
                )
                return

            if not is_owner and chat_type != "private":
                user_cd_until = float(self._soup_reveal_user_cd.get((chat_id, int(user_id)), 0.0))
                if user_cd_until > now:
                    wait_u = max(1, int(user_cd_until - now) + 1)
                    self.api.send_message(
                        chat_id,
                        f"你刚刚放弃/揭晓过一碗海龟汤，歇 {wait_u} 秒再开新局哦～（防止刷题挑简单汤）",
                        reply_to_message_id=(message_id or None),
                        thread_id=thread_id,
                    )
                    return
                last_end = float(self._soup_last_end.get(chat_id, 0.0))
                if grp_cd > 0 and last_end > 0 and now - last_end < float(grp_cd):
                    wait_g = max(1, int(grp_cd - (now - last_end)) + 1)
                    self.api.send_message(
                        chat_id,
                        f"刚结束一局海龟汤，稍等 {wait_g} 秒再开下一碗吧～",
                        reply_to_message_id=(message_id or None),
                        thread_id=thread_id,
                    )
                    return

        # 4. 抽题（支持指定 #编号、流派分类、难度，自动避开本群近 2000 道已玩题）
        want_id, want_cat, want_diff = parse_soup_arg(clean_arg)
        if want_id is not None:
            entry = get_soup(want_id)
            if entry is None:
                self.api.send_message(
                    chat_id,
                    f"未找到编号 <code>#{want_id}</code> 的海龟汤，当前有效编号范围：<code>#000001</code> ~ <code>#{TOTAL_SOUP_COUNT:06d}</code>。",
                    reply_to_message_id=(message_id or None),
                    thread_id=thread_id,
                )
                return
        else:
            played = set(self._load_soup_history(chat_id))
            entry = pick_random_soup(
                category=want_cat,
                difficulty=want_diff,
                exclude_ids=played,
                prefer_classic_ratio=0.35,
            )

        self._record_soup_history(chat_id, entry.soup_id)
        round_id = secrets.token_hex(4)
        sess: dict[str, Any] = {
            "round_id": round_id,
            "entry": entry,
            "started_at": now,
            "starter_id": int(user_id),
            "starter_name": user_name,
            "hints_used": 0,
            "turns": 0,
            "confirmed_facts": set(),
            "reveal_votes": set(),
            "history": [],
            "contributors": {},       # {user_id: {"name": str, "username": str, "hits": int}}
            "track_msg_ids": set(),   # 追踪本局柴柴发出的消息 ID，群友回复任一条即精准触发裁判
            "cleanup_mids": [],
            "prompt_msg_id": 0,
        }
        with self._soup_lock:
            self._soup_sessions[chat_id] = sess
            for k in [k for k in self._soup_user_ask_cd if k[0] == chat_id]:
                self._soup_user_ask_cd.pop(k, None)
            self._save_soup_session_kv(chat_id, sess)

        card_html = format_soup_start_html(entry, is_private=(chat_type == "private"))
        markup = build_soup_start_markup(round_id, hints_used=0)
        sent = self.api.send_message(
            chat_id,
            card_html,
            reply_to_message_id=(message_id or None),
            thread_id=thread_id,
            reply_markup=markup,
        )
        if isinstance(sent, dict) and sent.get("message_id"):
            mid = int(sent["message_id"])
            with self._soup_lock:
                cur = self._soup_sessions.get(chat_id)
                if cur and cur.get("round_id") == round_id:
                    cur["prompt_msg_id"] = mid
                    cur["track_msg_ids"].add(mid)
                    cur["cleanup_mids"].append(mid)
                    self._save_soup_session_kv(chat_id, cur)
        self.storage.record_bot_event(chat_id, user_id, "soup_start", f"{entry.code} {entry.title[:40]}")

    def _is_reply_to_my_soup_card(self, reply_to: dict | None) -> bool:
        if not isinstance(reply_to, dict):
            return False
        r_from = reply_to.get("from") or {}
        r_uid = int(r_from.get("id") or 0)
        my_id = int(getattr(self, "bot_id", 0) or 0)
        if my_id > 0 and r_uid > 0 and r_uid != my_id:
            return False
        if not my_id and not bool(r_from.get("is_bot")):
            return False
        r_txt = str(reply_to.get("text") or reply_to.get("caption") or "")
        return is_turtle_soup_bot_text(r_txt)

    def _try_handle_turtle_soup_turn(
        self,
        *,
        chat_id: int,
        chat_type: str,
        message_id: int,
        thread_id: int | None,
        user_id: int,
        user_name: str,
        username: str,
        is_owner: bool,
        text: str,
        reply_to: dict | None,
        cs: dict,
        rt: dict,
    ) -> bool:
        """群聊零误触拦截：仅当回复本局汤卡/裁判、私聊进行中、显式前缀或 @柴柴时才进入海龟汤裁判。"""
        if not text or not text.strip():
            return False
        if not self._soup_enabled(chat_type=chat_type, cs=cs, rt=rt):
            return False

        now = time.time()
        with self._soup_lock:
            sess = self._get_soup_session_locked(chat_id, now)
            if not sess:
                # 关键隔离闸门：当前已无进行中海龟汤局，若群友仍在回复旧的汤卡/裁判消息，
                # 必须直接拦截并告知本局已结束，绝不允许跌穿进普通闲聊对话里瞎编汤底或混入产品知识库！
                if self._is_reply_to_my_soup_card(reply_to):
                    self.api.send_message(
                        chat_id,
                        "🥣 这碗海龟汤已经结束（或已超时关闭）啦～\n发送 <code>/ccsoup</code> 或点击下方按钮即可再开一碗新汤！",
                        reply_to_message_id=(message_id or None),
                        thread_id=thread_id,
                        reply_markup=build_soup_end_markup(),
                    )
                    return True
                return False
            track_ids = set(sess.get("track_msg_ids") or set())
            prompt_mid = int(sess.get("prompt_msg_id") or 0)

        clean = " ".join(text.strip().split())
        reply_mid = int((reply_to or {}).get("message_id") or 0) if isinstance(reply_to, dict) else 0
        replied_to_soup = bool(reply_mid > 0 and (reply_mid in track_ids or reply_mid == prompt_mid))

        question = ""
        m_pre = _SOUP_EXPLICIT_PREFIX_RE.match(clean)
        if m_pre:
            question = m_pre.group(1).strip()
        elif replied_to_soup:
            question, _ = self._soup_strip_bot_prefix(clean)
            if not question:
                question = clean
        elif self._is_reply_to_my_soup_card(reply_to):
            # 回复了更早一碗已结束的旧汤卡：绝不跌穿到普通聊天，提醒群友看当前正在进行的这一碗
            cur_entry: TurtleSoupEntry = sess["entry"]
            self.api.send_message(
                chat_id,
                f"🥣 你回复的是上一碗已结束的海龟汤哦～\n当前正在进行的是 <code>{cur_entry.code}</code> <b>《{html.escape(cur_entry.title)}》</b>，直接回复最新汤卡或发 <code>问：你的问题</code> 继续猜吧！",
                reply_to_message_id=(message_id or None),
                thread_id=thread_id,
            )
            return True
        elif chat_type == "private":
            # 私聊中进行海龟汤时，非命令直接进入裁判（但若明显在喊别的功能词则不拦）
            if len(clean) <= 10 and any(clean.startswith(w) for w in ("点歌", "查天气", "查片", "搜片", "签到", "骨头商店", "猜电影")):
                return False
            question, _ = self._soup_strip_bot_prefix(clean)
            if not question:
                question = clean
        else:
            stripped, called = self._soup_strip_bot_prefix(clean)
            if not called or not stripped:
                return False
            # 群聊 @柴柴 时，若明显是其他明确指令意图，放行给对应处理器
            if any(stripped.startswith(w) for w in ("点歌", "来首歌", "查天气", "天气", "查片", "搜片", "推片", "签到", "骨头商店", "猜电影", "爬楼", "总结", "帮我爬楼", "今天学", "学习情况", "学金句", "记金句", "开发进度", "热播榜", "新番", "找字幕", "搜歌词")):
                return False
            question = stripped

        if not question:
            return False

        # 局内快捷口令（回复汤卡或私聊直接说「提示 / 进度 / 揭晓」）
        if _SOUP_IN_GAME_HINT_RE.fullmatch(question):
            self._soup_send_hint(chat_id=chat_id, thread_id=thread_id, user_id=user_id, is_owner=is_owner, reply_mid=message_id, rt=rt)
            return True
        if _SOUP_IN_GAME_PROG_RE.fullmatch(question):
            self._soup_send_progress(chat_id=chat_id, thread_id=thread_id, reply_mid=message_id)
            return True
        if _SOUP_IN_GAME_REVEAL_RE.fullmatch(question):
            self._soup_try_reveal(chat_id=chat_id, thread_id=thread_id, user_id=user_id, is_owner=is_owner, reply_mid=message_id, rt=rt)
            return True

        # 单人防连发频控（2 秒）
        with self._soup_lock:
            prev_ask = float(self._soup_user_ask_cd.get((chat_id, int(user_id)), 0.0))
            if not is_owner and now - prev_ask < 2.0:
                return True
            self._soup_user_ask_cd[(chat_id, int(user_id))] = now
            cur = self._soup_sessions.get(chat_id)
            if not cur:
                return False
            entry: TurtleSoupEntry = cur["entry"]
            round_id = str(cur["round_id"])
            confirmed_copy = set(cur.get("confirmed_facts") or set())
            history_copy = list(cur.get("history") or [])

        try:
            self.api.send_chat_action(chat_id, "typing", thread_id=thread_id)
        except Exception:
            pass

        persona = self._effective_persona(chat_id)
        id_block = self._compose_identity_block(chat_id=chat_id, user_name=user_name, is_owner=is_owner)
        res = judge_turtle_soup_with_llm(
            self.llm,
            entry=entry,
            question=question,
            history=history_copy,
            confirmed_facts=confirmed_copy,
            persona_tone=str(persona.get("tone_prompt") or ""),
            identity_block=id_block,
        )
        if not is_owner and res.comment:
            safe_u = str(user_name or "小伙伴").strip()[:24] or "小伙伴"
            res.comment = re.sub(r"(?:我的)?(?:主人|主子)", safe_u, res.comment)

        # 回写会话状态（原子校验 round_id 防止并发双赢刷骨头）
        solved_now = False
        turns_exhausted = False
        elapsed = 0.0
        hints_used = 0
        turns = 0
        newly_unlocked = 0
        confirmed_total = 0
        prompt_mid_done = 0
        cleanup_mids: list[int] = []
        contributors_snapshot: dict[int, dict[str, Any]] = {}

        with self._soup_lock:
            cur = self._soup_sessions.get(chat_id)
            if not cur or cur.get("round_id") != round_id:
                return True
            cur["turns"] = int(cur.get("turns") or 0) + 1
            turns = cur["turns"]
            before_n = len(cur["confirmed_facts"])
            for fi in res.matched_facts:
                if 0 <= fi < len(entry.key_facts):
                    cur["confirmed_facts"].add(fi)
            confirmed_total = len(cur["confirmed_facts"])
            newly_unlocked = max(0, confirmed_total - before_n)
            cur["history"].append({
                "user": user_name[:24],
                "q": question[:120],
                "verdict": res.verdict,
            })
            if res.verdict in {"yes", "partial"}:
                c_map = cur.setdefault("contributors", {})
                c_rec = c_map.setdefault(int(user_id), {"name": user_name, "username": username, "hits": 0})
                c_rec["hits"] = int(c_rec.get("hits") or 0) + (2 if newly_unlocked > 0 else 1)

            if res.verdict == "solved":
                solved_now = True
                elapsed = max(0.0, time.time() - float(cur.get("started_at") or time.time()))
                hints_used = int(cur.get("hints_used") or 0)
                prompt_mid_done = int(cur.get("prompt_msg_id") or 0)
                cleanup_mids = list(cur.get("cleanup_mids") or [])
                contributors_snapshot = dict(cur.get("contributors") or {})
                self._soup_sessions.pop(chat_id, None)
                self._save_soup_session_kv(chat_id, None)
                self._soup_last_end[chat_id] = time.time()
            elif turns >= SOUP_MAX_TURNS:
                turns_exhausted = True
                elapsed = max(0.0, time.time() - float(cur.get("started_at") or time.time()))
                prompt_mid_done = int(cur.get("prompt_msg_id") or 0)
                cleanup_mids = list(cur.get("cleanup_mids") or [])
                self._soup_sessions.pop(chat_id, None)
                self._save_soup_session_kv(chat_id, None)
                self._soup_last_end[chat_id] = time.time()
            else:
                self._save_soup_session_kv(chat_id, cur)

        if solved_now:
            self._soup_finish_solved(
                chat_id=chat_id,
                chat_type=chat_type,
                message_id=message_id,
                thread_id=thread_id,
                user_id=user_id,
                user_name=user_name,
                username=username,
                entry=entry,
                elapsed=elapsed,
                turns=turns,
                hints_used=hints_used,
                comment=res.comment,
                prompt_mid=prompt_mid_done,
                cleanup_mids=cleanup_mids,
                contributors=contributors_snapshot,
                rt=rt,
            )
            return True

        # 普通裁判回复
        judge_html = format_soup_judge_html(
            entry=entry,
            user_name=user_name,
            question=question,
            result=res,
            turns=turns,
            confirmed_count=confirmed_total,
            newly_unlocked=newly_unlocked,
        )
        sent = self.api.send_message(
            chat_id,
            judge_html,
            reply_to_message_id=(message_id or None),
            thread_id=thread_id,
        )
        if isinstance(sent, dict) and sent.get("message_id"):
            smid = int(sent["message_id"])
            if turns_exhausted:
                cleanup_mids.append(smid)
            else:
                with self._soup_lock:
                    cur = self._soup_sessions.get(chat_id)
                    if cur and cur.get("round_id") == round_id:
                        cur["track_msg_ids"].add(smid)
                        cur["cleanup_mids"].append(smid)
                        self._save_soup_session_kv(chat_id, cur)

        if turns_exhausted:
            self._clear_soup_prompt_markup(chat_id, prompt_mid_done)
            sent_end = self.api.send_message(
                chat_id,
                f"⌛ <b>已达到单局最大 {SOUP_MAX_TURNS} 轮提问，自动揭晓汤底！</b>\n\n"
                f"<blockquote><b>《{html.escape(entry.title)}》 {entry.code}</b>\n"
                f"<b>汤底真相：</b>{html.escape(entry.truth)}</blockquote>\n\n"
                "<i>本局无人破案不发骨头，点下方按钮随时再来一碗新汤～</i>",
                thread_id=thread_id,
                reply_markup=build_soup_end_markup(),
            )
            self._schedule_soup_end_cleanup(chat_id, cleanup_mids, sent_end, rt=rt)
        return True

    def _soup_finish_solved(
        self,
        *,
        chat_id: int,
        chat_type: str,
        message_id: int,
        thread_id: int | None,
        user_id: int,
        user_name: str,
        username: str,
        entry: TurtleSoupEntry,
        elapsed: float,
        turns: int,
        hints_used: int,
        comment: str,
        prompt_mid: int,
        cleanup_mids: list[int],
        contributors: dict[int, dict[str, Any]],
        rt: dict,
    ) -> None:
        self._clear_soup_prompt_markup(chat_id, prompt_mid)

        can_earn, deny_note = self._bone_earn_guard(chat_id=chat_id, chat_type=chat_type, user_id=user_id, rt=rt)
        min_sec = max(0, int(rt["turtle_soup_min_solve_sec"]) if rt.get("turtle_soup_min_solve_sec") is not None else 15)
        daily_cap = int(rt["bone_daily_earn_cap"]) if rt.get("bone_daily_earn_cap") is not None else 45
        soup_lim = int(rt["turtle_soup_daily_reward_limit"]) if rt.get("turtle_soup_daily_reward_limit") is not None else 3
        too_fast = min_sec > 0 and elapsed < float(min_sec)

        # 阶梯骨头奖励：0 提示 +20、1 提示 +14、2 提示 +9、3 提示 +5
        reward_tiers = {0: 20, 1: 14, 2: 9}
        base_reward = reward_tiers.get(hints_used, 5)

        assist_lines: list[str] = []
        if too_fast:
            self.storage.record_bot_event(
                chat_id,
                user_id,
                "bone_risk",
                f"海龟汤极速秒破 ({elapsed:.1f}s < {min_sec}s) {entry.code} {user_name[:24]}",
            )
            reward_line = f"🛡️ 破案太神速啦（{elapsed:.1f} 秒 &lt; {min_sec} 秒防刷阈值），触发防脚本保护，本局纯娱乐不发骨头～"
        elif not can_earn:
            reward_line = f"🛡️ {html.escape(deny_note)}"
        else:
            stats = self.storage.add_user_bones(
                chat_id=chat_id,
                user_id=user_id,
                user_name=user_name,
                username=username,
                delta_bones=base_reward,
                delta_guess_wins=1,
                source="turtle_soup",
                reason=f"海龟汤破案：{entry.code} 《{entry.title[:30]}》",
                ref_id=f"soup:{entry.soup_id}",
                daily_earn_cap=daily_cap,
                daily_source_count_limit=soup_lim,
            )
            awarded = int(stats.get("awarded") or 0)
            today_prog = f" · 今日 {int(stats.get('today_earned') or 0)}/{daily_cap}" if daily_cap > 0 else ""
            if awarded > 0:
                hint_note = f"（已用 {hints_used} 次提示）" if hints_used > 0 else "（零提示神推理！）"
                cap_tail = f" · {html.escape(stats['capped_reason'])}" if stats.get("capped_reason") else ""
                reward_line = (
                    f"🦴 破案奖励：<b>+{awarded} 根骨头</b>{hint_note}"
                    f"（当前共 <b>{stats['bones']}</b> 根{today_prog}）{cap_tail}"
                )
            else:
                reward_line = (
                    f"🛡️ {html.escape(stats.get('capped_reason') or '今日骨头奖励已达上限')}"
                    f"（当前 {stats['bones']} 根{today_prog}）"
                )

            # 给最多 2 位有效推进线索的群友发 +3 骨头助攻奖（严格走同一防刷风控与每日上限）
            helpers = sorted(
                [(uid, info) for uid, info in contributors.items() if int(uid) != int(user_id) and int(info.get("hits") or 0) > 0],
                key=lambda kv: int(kv[1].get("hits") or 0),
                reverse=True,
            )[:2]
            for h_uid, h_info in helpers:
                h_ok, _ = self._bone_earn_guard(chat_id=chat_id, chat_type=chat_type, user_id=h_uid, rt=rt)
                if not h_ok:
                    continue
                h_st = self.storage.add_user_bones(
                    chat_id=chat_id,
                    user_id=h_uid,
                    user_name=str(h_info.get("name") or "群友"),
                    username=str(h_info.get("username") or ""),
                    delta_bones=3,
                    source="turtle_soup",
                    reason=f"海龟汤有效助攻：{entry.code}",
                    ref_id=f"soup_assist:{entry.soup_id}:{h_uid}",
                    daily_earn_cap=daily_cap,
                    daily_source_count_limit=soup_lim,
                )
                h_aw = int(h_st.get("awarded") or 0)
                if h_aw > 0:
                    assist_lines.append(f"{html.escape(str(h_info.get('name') or '群友'))} +{h_aw} 骨头")

        mins, secs = divmod(int(elapsed), 60)
        dur_txt = f"{mins}分{secs:02d}秒" if mins else f"{secs}秒"
        assist_block = ("\n🤝 有效助攻：" + " · ".join(assist_lines)) if assist_lines else ""
        msg_html = (
            f"🎉 <b>恭喜 {html.escape(user_name)} 成功喝干这碗海龟汤！</b>\n"
            f"<i>{html.escape(comment)}</i>\n\n"
            f"<blockquote><b>《{html.escape(entry.title)}》</b>  <code>{entry.code}</code>  <code>{html.escape(entry.category_label)}</code>\n"
            f"<b>汤底真相：</b>{html.escape(entry.truth)}</blockquote>\n\n"
            f"⏱ 用时 {dur_txt} · 共 {turns} 轮 · 提示 {hints_used}/3\n"
            f"{reward_line}{assist_block}"
        )
        sent_win = self.api.send_message(
            chat_id,
            msg_html,
            reply_to_message_id=(message_id or None),
            thread_id=thread_id,
            reply_markup=build_soup_end_markup(),
        )
        self._schedule_soup_end_cleanup(chat_id, cleanup_mids, sent_win, rt=rt)
        self.storage.record_bot_event(chat_id, user_id, "soup_win", f"{entry.code} {entry.title[:40]}")

    def _soup_send_hint(
        self,
        *,
        chat_id: int,
        thread_id: int | None,
        user_id: int,
        is_owner: bool,
        reply_mid: int = 0,
        cq_id: str = "",
        round_id_filter: str = "",
        rt: dict | None = None,
    ) -> None:
        now = time.time()
        with self._soup_lock:
            sess = self._get_soup_session_locked(chat_id, now)
            if not sess or (round_id_filter and sess.get("round_id") != round_id_filter):
                msg = "这一碗海龟汤已经结束啦～发 /ccsoup 可开新局"
                if cq_id:
                    self.api.answer_callback_query(cq_id, msg)
                else:
                    self.api.send_message(chat_id, msg, reply_to_message_id=(reply_mid or None), thread_id=thread_id)
                return
            entry: TurtleSoupEntry = sess["entry"]
            cur_hints = int(sess.get("hints_used") or 0)
            elapsed = max(0.0, now - float(sess.get("started_at") or 0))
            if cur_hints >= 3:
                msg = "3 条提示已经全部发完啦，把线索串起来说出真相吧！"
                if cq_id:
                    self.api.answer_callback_query(cq_id, msg, show_alert=True)
                else:
                    self.api.send_message(chat_id, msg, reply_to_message_id=(reply_mid or None), thread_id=thread_id)
                return
            need_sec = (cur_hints + 1) * 15
            if not is_owner and elapsed < float(need_sec):
                wait_s = max(1, int(need_sec - elapsed) + 1)
                msg = f"先自己推理 {wait_s} 秒再开第 {cur_hints + 1} 条提示哦（防止刚开局误点把骨头奖励降档）～"
                if cq_id:
                    self.api.answer_callback_query(cq_id, msg, show_alert=True)
                else:
                    self.api.send_message(chat_id, msg, reply_to_message_id=(reply_mid or None), thread_id=thread_id)
                return
            sess["hints_used"] = cur_hints + 1
            lvl = sess["hints_used"]
            rid = str(sess.get("round_id") or "")
            prompt_mid = int(sess.get("prompt_msg_id") or 0)
            self._save_soup_session_kv(chat_id, sess)

        if cq_id:
            self.api.answer_callback_query(cq_id, f"已发出第 {lvl}/3 条提示")
        # 顺便更新题目卡片按钮上的提示计数
        if prompt_mid > 0 and hasattr(self.api, "edit_message_reply_markup"):
            try:
                self.api.edit_message_reply_markup(chat_id, prompt_mid, reply_markup=build_soup_start_markup(rid, lvl))
            except Exception:
                pass
        sent_h = self.api.send_message(
            chat_id,
            format_soup_hint_html(entry, lvl),
            reply_to_message_id=(reply_mid or None),
            thread_id=thread_id,
        )
        if isinstance(sent_h, dict) and sent_h.get("message_id"):
            with self._soup_lock:
                cur = self._soup_sessions.get(chat_id)
                if cur and cur.get("round_id") == rid:
                    cur["track_msg_ids"].add(int(sent_h["message_id"]))
                    cur["cleanup_mids"].append(int(sent_h["message_id"]))
                    self._save_soup_session_kv(chat_id, cur)

    def _soup_send_progress(
        self,
        *,
        chat_id: int,
        thread_id: int | None,
        reply_mid: int = 0,
        cq_id: str = "",
        round_id_filter: str = "",
    ) -> None:
        with self._soup_lock:
            sess = self._get_soup_session_locked(chat_id)
            if not sess or (round_id_filter and sess.get("round_id") != round_id_filter):
                msg = "当前没有进行中的海龟汤哦，发 /ccsoup 随时来一碗～"
                if cq_id:
                    self.api.answer_callback_query(cq_id, msg)
                else:
                    self.api.send_message(chat_id, msg, reply_to_message_id=(reply_mid or None), thread_id=thread_id)
                return
            prog_html = format_soup_progress_html(sess)
            rid = str(sess.get("round_id") or "")
        if cq_id:
            self.api.answer_callback_query(cq_id, "已发送当前推理进度")
        sent_p = self.api.send_message(
            chat_id,
            prog_html,
            reply_to_message_id=(reply_mid or None),
            thread_id=thread_id,
        )
        if isinstance(sent_p, dict) and sent_p.get("message_id"):
            with self._soup_lock:
                cur = self._soup_sessions.get(chat_id)
                if cur and cur.get("round_id") == rid:
                    cur["track_msg_ids"].add(int(sent_p["message_id"]))
                    cur["cleanup_mids"].append(int(sent_p["message_id"]))

    def _soup_try_reveal(
        self,
        *,
        chat_id: int,
        thread_id: int | None,
        user_id: int,
        is_owner: bool,
        reply_mid: int = 0,
        cq_id: str = "",
        round_id_filter: str = "",
        rt: dict | None = None,
    ) -> None:
        rt = rt if rt is not None else self.runtime.get_all()
        now = time.time()
        with self._soup_lock:
            sess = self._get_soup_session_locked(chat_id, now)
            if not sess or (round_id_filter and sess.get("round_id") != round_id_filter):
                msg = "这一碗海龟汤已经结束啦～发 /ccsoup 可开新局"
                if cq_id:
                    self.api.answer_callback_query(cq_id, msg)
                else:
                    self.api.send_message(chat_id, msg, reply_to_message_id=(reply_mid or None), thread_id=thread_id)
                return
            entry: TurtleSoupEntry = sess["entry"]
            elapsed = max(0.0, now - float(sess.get("started_at") or 0))
            starter_id = int(sess.get("starter_id") or 0)
            prompt_mid = int(sess.get("prompt_msg_id") or 0)

            # 1. 开局 45 秒内锁死揭晓（仅主人豁免），彻底防止秒揭晓刷题挑软柿子
            if not is_owner and elapsed < 45.0:
                wait_r = max(1, int(45.0 - elapsed) + 1)
                msg = f"刚开碗还没推理一会儿呢，至少再等 {wait_r} 秒才能揭晓汤底（先点「💡 要提示」试试看吧～）"
                if cq_id:
                    self.api.answer_callback_query(cq_id, msg, show_alert=True)
                else:
                    self.api.send_message(chat_id, msg, reply_to_message_id=(reply_mid or None), thread_id=thread_id)
                return

            # 2. 满 45 秒后：主人 / 发起人 / 私聊 / 满 120 秒 / 满 2 人投票方可揭晓
            votes = sess.setdefault("reveal_votes", set())
            votes.add(int(user_id))
            can_reveal = bool(
                is_owner
                or int(chat_id) > 0
                or int(user_id) == starter_id
                or elapsed >= 120.0
                or len(votes) >= 2
            )
            if not can_reveal:
                msg = f"已收到你的放弃投票（{len(votes)}/2），再有 1 位群友点击揭晓或满 120 秒即公布汤底～"
                if cq_id:
                    self.api.answer_callback_query(cq_id, msg, show_alert=True)
                else:
                    self.api.send_message(chat_id, msg, reply_to_message_id=(reply_mid or None), thread_id=thread_id)
                return

            cleanup_mids = list(sess.get("cleanup_mids") or [])
            turns = int(sess.get("turns") or 0)
            self._soup_sessions.pop(chat_id, None)
            self._save_soup_session_kv(chat_id, None)
            self._soup_last_end[chat_id] = now
            grp_cd = max(45, int(rt["turtle_soup_group_cooldown_sec"]) if rt.get("turtle_soup_group_cooldown_sec") is not None else 45)
            if not is_owner and int(chat_id) < 0:
                cool_until = now + max(60.0, float(grp_cd) + 15.0)
                self._soup_reveal_user_cd[(chat_id, int(user_id))] = cool_until
                if starter_id > 0:
                    self._soup_reveal_user_cd[(chat_id, starter_id)] = cool_until

        self._clear_soup_prompt_markup(chat_id, prompt_mid)
        if cq_id:
            self.api.answer_callback_query(cq_id, "已揭晓完整汤底")
        grp_cd_disp = max(0, int(rt["turtle_soup_group_cooldown_sec"]) if rt.get("turtle_soup_group_cooldown_sec") is not None else 45)
        sent_r = self.api.send_message(
            chat_id,
            f"🔍 <b>本局海龟汤已揭晓汤底</b>  <code>{entry.code}</code>  <code>{html.escape(entry.category_label)}</code>\n\n"
            f"<blockquote><b>《{html.escape(entry.title)}》</b>\n"
            f"<b>汤底真相：</b>{html.escape(entry.truth)}</blockquote>\n\n"
            f"<i>共进行 {turns} 轮 · 无人破案不发骨头；冷却 {grp_cd_disp} 秒后可发 /ccsoup 再来一碗。</i>",
            reply_to_message_id=(reply_mid or None),
            thread_id=thread_id,
            reply_markup=build_soup_end_markup(),
        )
        self._schedule_soup_end_cleanup(chat_id, cleanup_mids, sent_r, rt=rt)
        self.storage.record_bot_event(chat_id, user_id, "soup_reveal", f"{entry.code} {entry.title[:40]}")

    def _resolve_soup_settle_target(
        self,
        *,
        chat_id: int,
        arg: str,
        reply_to: dict | None,
        raw_msg: dict | None,
    ) -> tuple[dict[str, Any] | None, int | None, str]:
        """解析手动结算目标与自定义骨头数，返回 (member_dict, custom_bones_or_None, note)。"""
        tokens = [t.strip(" ,，:：") for t in str(arg or "").split() if t.strip(" ,，:：")]
        custom_bones: int | None = None
        target_tokens: list[str] = []
        for tok in tokens:
            m_b = re.fullmatch(r"[+＋]?(\d{1,3})(?:根|个)?(?:骨头|分)?", tok)
            if m_b and custom_bones is None:
                val = int(m_b.group(1))
                if 1 <= val <= 200:
                    custom_bones = val
                    continue
            target_tokens.append(tok)
        target_query = " ".join(target_tokens).strip()
        my_id = int(getattr(self, "bot_id", 0) or 0)

        # 1. 若消息实体里包含 text_mention（直接选中的无 username 群友）
        if isinstance(raw_msg, dict):
            for ent in (raw_msg.get("entities") or raw_msg.get("caption_entities") or []):
                if isinstance(ent, dict) and ent.get("type") == "text_mention" and isinstance(ent.get("user"), dict):
                    u = ent["user"]
                    uid = int(u.get("id") or 0)
                    if uid > 0 and uid != my_id and not u.get("is_bot"):
                        first = str(u.get("first_name") or "").strip()
                        last = str(u.get("last_name") or "").strip()
                        nm = f"{first} {last}".strip() or str(u.get("username") or uid)
                        return {"user_id": uid, "user_name": nm, "username": str(u.get("username") or "")}, custom_bones, ""

        # 2. 若参数里显式指定了目标群友（@username / 昵称 / 花名 / UID）
        if target_query:
            found = self.storage.resolve_chat_member(chat_id, target_query)
            if found:
                return found, custom_bones, ""
            return None, custom_bones, f"没在本群记录里找到「{target_query}」，可以直接<b>回复该群友的消息</b>再发 <code>/ccsoup 结算</code> 哦～"

        # 3. 否则从回复消息中读取目标群友
        if isinstance(reply_to, dict) and reply_to:
            rf = reply_to.get("from") or {}
            ruid = int(rf.get("id") or 0)
            if ruid > 0 and ruid != my_id and not rf.get("is_bot") and ruid not in (777000, 1087968824, 136817688):
                first = str(rf.get("first_name") or "").strip()
                last = str(rf.get("last_name") or "").strip()
                nm = f"{first} {last}".strip() or str(rf.get("username") or ruid)
                return {"user_id": ruid, "user_name": nm, "username": str(rf.get("username") or "")}, custom_bones, ""
            return None, custom_bones, "回复的消息不是普通群友的发言哦，请回复获奖群友的消息，或直接发 <code>/ccsoup 结算 昵称 [骨头数]</code>。"

        return None, custom_bones, "请指定要结算给哪位群友：直接<b>回复他的消息</b>发 <code>/ccsoup 结算</code>，或发 <code>/ccsoup 结算 @用户名/昵称 [骨头数]</code>～"

    def _handle_turtle_soup_settle(
        self,
        *,
        chat_id: int,
        chat_type: str,
        message_id: int,
        thread_id: int | None,
        operator_id: int,
        operator_name: str,
        is_owner: bool,
        arg: str = "",
        reply_to: dict | None = None,
        raw_msg: dict | None = None,
        rt: dict | None = None,
    ) -> None:
        """主人/管理员手动结算海龟汤奖励（支持局中裁定破案直接结案，也支持局后给指定群友补发骨头与胜场）。"""
        rt = rt if rt is not None else self.runtime.get_all()
        if not is_owner:
            self.api.send_message(
                chat_id,
                "只有主人或群管理员可以手动结算/补发海龟汤奖励哦～",
                reply_to_message_id=(message_id or None),
                thread_id=thread_id,
            )
            return

        target, custom_bones, err_msg = self._resolve_soup_settle_target(
            chat_id=chat_id,
            arg=arg,
            reply_to=reply_to,
            raw_msg=raw_msg,
        )
        if not target:
            self.api.send_message(
                chat_id,
                err_msg,
                reply_to_message_id=(message_id or None),
                thread_id=thread_id,
            )
            return

        t_uid = int(target["user_id"])
        t_name = str(target.get("user_name") or f"用户 {t_uid}")[:64]
        t_uname = str(target.get("username") or "")[:64]

        # 检查当前是否正在进行一局海龟汤
        active_entry: TurtleSoupEntry | None = None
        elapsed = 0.0
        turns = 0
        hints_used = 0
        prompt_mid_done = 0
        cleanup_mids: list[int] = []
        contributors_snapshot: dict[int, dict[str, Any]] = {}

        now = time.time()
        with self._soup_lock:
            cur = self._get_soup_session_locked(chat_id, now)
            if cur:
                active_entry = cur["entry"]
                elapsed = max(0.0, now - float(cur.get("started_at") or now))
                turns = int(cur.get("turns") or 0)
                hints_used = int(cur.get("hints_used") or 0)
                prompt_mid_done = int(cur.get("prompt_msg_id") or 0)
                cleanup_mids = list(cur.get("cleanup_mids") or [])
                contributors_snapshot = dict(cur.get("contributors") or {})
                self._soup_sessions.pop(chat_id, None)
                self._save_soup_session_kv(chat_id, None)
                self._soup_last_end[chat_id] = now

        # 计算骨头奖励：主人显式指定则按指定数（1~200），否则按本局提示阶梯或默认 20 根
        if custom_bones is not None:
            reward_bones = max(1, min(200, int(custom_bones)))
        elif active_entry is not None:
            reward_bones = {0: 20, 1: 14, 2: 9}.get(hints_used, 5)
        else:
            reward_bones = 20

        # 确定关联汤题（进行中局优先，否则读取本群最近一碗海龟汤）
        ref_entry = active_entry
        if ref_entry is None:
            hist = self._load_soup_history(chat_id)
            if hist:
                ref_entry = get_soup(hist[-1])

        ref_code = ref_entry.code if ref_entry else "手动结算"
        ref_title = f"《{ref_entry.title}》" if ref_entry else "海龟汤推理"
        reason = (
            f"海龟汤破案结算（主人裁定）：{ref_code} {ref_title[:28]}"
            if active_entry is not None
            else f"海龟汤奖励补发结算（主人裁定）：{ref_code} {ref_title[:28]}"
        )
        # 主人手动裁定直接入账（source="turtle_soup_manual" 不受自动防刷上限卡死，仍完整记入骨头账本可查）
        stats = self.storage.add_user_bones(
            chat_id=chat_id,
            user_id=t_uid,
            user_name=t_name,
            username=t_uname,
            delta_bones=reward_bones,
            delta_guess_wins=1,
            source="turtle_soup_manual",
            reason=reason,
            ref_id=f"soup_manual:{ref_entry.soup_id if ref_entry else int(now)}:{t_uid}",
            daily_earn_cap=0,
            daily_source_count_limit=None,
        )
        awarded = int(stats.get("awarded") or reward_bones)
        uname_tag = f"（<code>@{html.escape(t_uname)}</code>）" if t_uname else ""

        if active_entry is not None:
            self._clear_soup_prompt_markup(chat_id, prompt_mid_done)
            # 顺便给本局有效助攻群友发 +3 助攻奖（走常规防刷上限）
            assist_lines: list[str] = []
            daily_cap = int(rt["bone_daily_earn_cap"]) if rt.get("bone_daily_earn_cap") is not None else 45
            soup_lim = int(rt["turtle_soup_daily_reward_limit"]) if rt.get("turtle_soup_daily_reward_limit") is not None else 3
            helpers = sorted(
                [(uid, info) for uid, info in contributors_snapshot.items() if int(uid) != t_uid and int(info.get("hits") or 0) > 0],
                key=lambda kv: int(kv[1].get("hits") or 0),
                reverse=True,
            )[:2]
            for h_uid, h_info in helpers:
                h_ok, _ = self._bone_earn_guard(chat_id=chat_id, chat_type=chat_type, user_id=h_uid, rt=rt)
                if not h_ok:
                    continue
                h_st = self.storage.add_user_bones(
                    chat_id=chat_id,
                    user_id=h_uid,
                    user_name=str(h_info.get("name") or "群友"),
                    username=str(h_info.get("username") or ""),
                    delta_bones=3,
                    source="turtle_soup",
                    reason=f"海龟汤有效助攻：{active_entry.code}",
                    ref_id=f"soup_assist:{active_entry.soup_id}:{h_uid}",
                    daily_earn_cap=daily_cap,
                    daily_source_count_limit=soup_lim,
                )
                h_aw = int(h_st.get("awarded") or 0)
                if h_aw > 0:
                    assist_lines.append(f"{html.escape(str(h_info.get('name') or '群友'))} +{h_aw} 骨头")
            mins, secs = divmod(int(elapsed), 60)
            dur_txt = f"{mins}分{secs:02d}秒" if mins else f"{secs}秒"
            assist_block = ("\n🤝 有效助攻：" + " · ".join(assist_lines)) if assist_lines else ""
            card_html = (
                f"🎉 <b>主人裁定破案成功！恭喜 {html.escape(t_name)}{uname_tag} 喝干这碗海龟汤！</b>\n\n"
                f"<blockquote><b>《{html.escape(active_entry.title)}》</b>  <code>{active_entry.code}</code>  <code>{html.escape(active_entry.category_label)}</code>\n"
                f"<b>汤底真相：</b>{html.escape(active_entry.truth)}</blockquote>\n\n"
                f"⏱ 用时 {dur_txt} · 共 {turns} 轮 · 提示 {hints_used}/3\n"
                f"🦴 结算奖励：<b>+{awarded} 根骨头</b>（当前共 <b>{stats['bones']}</b> 根 · 累计胜场 {stats['guess_wins']} 次）{assist_block}"
            )
            sent_end = self.api.send_message(
                chat_id,
                card_html,
                reply_to_message_id=(message_id or None),
                thread_id=thread_id,
                reply_markup=build_soup_end_markup(),
            )
            self._schedule_soup_end_cleanup(chat_id, cleanup_mids, sent_end, rt=rt)
        else:
            ref_line = f"关联汤题：<code>{html.escape(ref_code)}</code> {html.escape(ref_title)}\n" if ref_entry else ""
            card_html = (
                f"🎉 <b>海龟汤奖励已补发结算！</b>\n\n"
                f"<blockquote>🏆 获奖群友：<b>{html.escape(t_name)}</b>{uname_tag}\n"
                f"{ref_line}"
                f"🦴 发放骨头：<b>+{awarded} 根骨头</b>（当前共 <b>{stats['bones']}</b> 根 · 累计胜场 {stats['guess_wins']} 次）\n"
                f"<i>已由主人（{html.escape(operator_name)}）裁定补发并记入骨头账本～</i></blockquote>"
            )
            self.api.send_message(
                chat_id,
                card_html,
                reply_to_message_id=(message_id or None),
                thread_id=thread_id,
                reply_markup=build_soup_end_markup(),
            )
        self.storage.record_bot_event(chat_id, t_uid, "soup_settle", f"+{awarded} {ref_code} {t_name[:24]} by {operator_id}")

    def _clear_soup_prompt_markup(self, chat_id: int, prompt_mid: int) -> None:
        if prompt_mid > 0 and hasattr(self.api, "edit_message_reply_markup"):
            try:
                self.api.edit_message_reply_markup(chat_id, prompt_mid, reply_markup={"inline_keyboard": []})
            except Exception:
                pass

    def _schedule_soup_end_cleanup(self, chat_id: int, cleanup_mids: list[int], sent_end: Any, *, rt: dict) -> None:
        if int(chat_id) >= 0:
            return
        raw_d = rt.get("group_activity_auto_delete_sec", 25)
        d_sec = int(raw_d) if raw_d is not None else 25
        if d_sec <= 0:
            return
        mids = list(cleanup_mids)
        if isinstance(sent_end, dict) and sent_end.get("message_id"):
            mids.append(int(sent_end["message_id"]))
        # 给足至少 60 秒让群友细细看完汤底反转
        self._schedule_auto_delete(chat_id, mids, delay_sec=max(60, d_sec), rt=rt)

    def _try_handle_turtle_soup_callback(
        self,
        *,
        data: str,
        cq_id: str,
        chat_id: int,
        msg_id: int,
        thread_id: int | None,
        user_id: int,
        user_name: str,
        username: str,
        is_owner: bool,
        msg: dict,
    ) -> bool:
        if not data.startswith("soup:"):
            return False
        parts = data.split(":")
        act = parts[1] if len(parts) > 1 else ""
        arg = parts[2] if len(parts) > 2 else ""

        chat_obj = msg.get("chat") or {}
        chat_type = str(chat_obj.get("type") or ("private" if chat_id >= 0 else "supergroup"))
        rt = self.runtime.get_all()
        cs = self.storage.get_chat_settings(chat_id) if chat_type != "private" else {}

        if not self._soup_enabled(chat_type=chat_type, cs=cs, rt=rt):
            self.api.answer_callback_query(cq_id, "海龟汤玩法当前已关闭哦～", show_alert=True)
            return True

        if act == "bank":
            self.api.answer_callback_query(cq_id, f"已内置 {TOTAL_SOUP_COUNT:,} 道海龟汤")
            self.api.send_message(
                chat_id,
                format_soup_bank_html(),
                thread_id=thread_id,
                reply_markup=build_soup_category_markup(),
            )
            return True
        if act == "hint":
            self._soup_send_hint(
                chat_id=chat_id,
                thread_id=thread_id,
                user_id=user_id,
                is_owner=is_owner,
                cq_id=cq_id,
                round_id_filter=arg,
                rt=rt,
            )
            return True
        if act == "prog":
            self._soup_send_progress(
                chat_id=chat_id,
                thread_id=thread_id,
                cq_id=cq_id,
                round_id_filter=arg,
            )
            return True
        if act == "reveal":
            self._soup_try_reveal(
                chat_id=chat_id,
                thread_id=thread_id,
                user_id=user_id,
                is_owner=is_owner,
                cq_id=cq_id,
                round_id_filter=arg,
                rt=rt,
            )
            return True
        if act == "again":
            self.api.answer_callback_query(cq_id, "正在端上一碗热腾腾的新海龟汤…")
            cat_arg = "" if arg in {"", "all", "0"} else arg
            self._handle_turtle_soup_command(
                chat_id=chat_id,
                chat_type=chat_type,
                message_id=0,
                thread_id=thread_id,
                user_id=user_id,
                user_name=user_name,
                username=username,
                is_owner=is_owner,
                arg=cat_arg,
                cs=cs,
                rt=rt,
            )
            return True

        self.api.answer_callback_query(cq_id, "按钮已失效")
        return True
