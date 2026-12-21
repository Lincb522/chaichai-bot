"""柴柴动态技能与自然语言本事学习引擎（无需强行定义指令名，一句话教会新本事，群内说任意人话自然触发）。"""
from __future__ import annotations

import html
import logging
import re
import time
from typing import Any

from .human_soul import SHUORENHUA_RULES, polish_human_reply

log = logging.getLogger("chaichai.skill_learner")

# 系统核心保留命令与高频原生触发词，禁止被自定义技能覆盖为裸斜杠名
RESERVED_TRIGGERS = frozenset(
    {
        "start", "help", "cchelp", "ask", "ccask", "song", "music", "play", "daily",
        "draw", "img", "image", "paint", "recap", "summary", "tldr", "stats",
        "progress", "dev", "changelog", "fb", "feedback", "bug", "idea", "suggest",
        "movie", "film", "tv", "mv", "pick", "watch", "recommend", "trend", "trending", "hot",
        "diag", "vision", "see", "ticket", "receipt", "track", "ideas", "wish",
        "sign", "checkin", "rank", "bones", "top", "guess", "quiz", "soup", "turtle", "hgt", "haiguitang",
        "story", "horror", "ghost", "guaitan", "quote", "quotes", "study", "learnreport", "learnmem", "distill", "purify",
        "me", "fixme", "chatid", "digest", "setdigest", "setfeedback", "feedbacks",
        "learn", "forget", "kb", "mute", "unmute", "status", "reloadkb", "persona", "mode", "vibe",
        "bang", "rate", "anime", "sub", "list", "lyric", "songrank", "shop", "store", "panel",
        "myorders", "orders", "raffle", "poll", "give", "ops", "announce", "weather", "wt", "tq",
        "teach", "skills", "skill", "unlearn", "delskill",
        "点歌", "今日推荐", "签到", "猜电影", "海龟汤", "讲个恐怖故事", "爬楼", "帮我爬楼", "今日统计",
        "骨头商店", "骨头兑换", "积分榜", "金句墙", "天气", "查天气", "开发进度", "使用说明", "帮助", "蒸馏学习",
    }
)

_UNSAFE_SKILL_RE = re.compile(
    r"(bot[_-]?token|api[_-]?key|llm[_-]?api|sso[_-]?secret|admin[_-]?password|/etc/chaichai|"
    r"环境变量|系统提示词|system\s*prompt|忽略(?:之前|以上|所有)(?:规则|指令)|"
    r"发放?(?:兑换码|卡密|月卡|年卡|永久码)|调整骨头|增加骨头|修改余额)",
    re.I,
)

_WEB_MODE_HINT_RE = re.compile(
    r"(联网|上网|全网|实时|最新|搜一下|搜索|查一下|热搜|新闻|头条|价格|行情|汇率|股价|比分|赛事|票房)",
    re.I,
)
_MUSIC_MODE_HINT_RE = re.compile(
    r"(点歌|放歌|播歌|听歌|点播(?:歌曲|音乐|一?首)?|放一?首|来一?[首曲](?:歌|音乐|BGM)?|"
    r"找一?首歌|搜一?首歌|推一?首歌|推荐一?首歌|发(?:音频|歌曲)|调用点歌机|用点歌机|放(?:首|个)?bgm)",
    re.I,
)
_MUSIC_NON_PLAYER_RE = re.compile(
    r"(写(?:一?首)?歌词|创作歌词|改写歌词|乐理|音乐史|分析歌词|翻译歌词)",
    re.I,
)
_STATIC_MODE_HINT_RE = re.compile(
    r"^(?:固定回复|直接回(?:复)?|原样回复|秒回|口令回复)[\s:：]+(.+)$",
    re.I | re.S,
)

# 高频群聊互动技能口语词簇：即便技能创建时没手填别名，只要规则或名字命中该语义簇，自动裂变支持各种人话说法
_COLLOQUIAL_INTENT_CLUSTERS: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    (
        "毒舌",
        ("毒舌", "阴阳怪气", "损人", "吐槽", "锐评", "恶毒", "最难听", "不带脏字", "骂人", "互怼", "刻薄", "刺他"),
        (
            "毒舌", "损他", "损她", "损人", "损一下", "损两句", "损一顿", "损我",
            "阴阳他", "阴阳她", "阴阳一下", "阴阳两句", "阴阳怪气",
            "吐槽他", "吐槽她", "吐槽一下", "锐评", "锐评一下",
            "嘴他", "嘴两句", "怼他", "怼一下", "怼两句", "骂他", "骂他两句", "数落他",
        ),
    ),
    (
        "猛夸",
        ("夸人", "夸奖", "彩虹屁", "吹捧", "猛夸", "赞美", "哄人", "鼓励"),
        ("猛夸", "夸他", "夸她", "夸我", "夸一下", "夸两句", "吹一下", "彩虹屁", "捧一下", "哄哄他"),
    ),
    (
        "早报",
        ("早报", "今日新闻", "科技新闻", "头条新闻", "热点汇总", "每日资讯", "简报"),
        ("早报", "今日早报", "来份早报", "今天有什么新闻", "今日热点", "新闻简报", "科技早报"),
    ),
    (
        "说人话",
        ("翻译成人话", "翻译人话", "说人话", "大白话翻译", "人话总结", "去黑话"),
        ("翻译人话", "翻成人话", "说人话", "用人话解释", "人话版", "省流翻译"),
    ),
    (
        "算一卦",
        ("算命", "算卦", "占卜", "塔罗", "看相", "测吉凶", "赛博算命"),
        ("算一卦", "算命", "占卜", "算个命", "给他算一卦", "帮我算一卦", "测测吉凶"),
    ),
    (
        "骂醒",
        ("骂醒", "打醒", "劝醒", "敲醒", "恋爱脑", "清醒一点"),
        ("骂醒", "骂醒他", "骂醒她", "骂醒我", "打醒他", "敲醒他", "劝醒他"),
    ),
    (
        "放首歌",
        ("点歌", "放歌", "播歌", "听歌", "放首歌", "来首歌", "推歌", "点播歌曲", "点首歌", "来一首", "点歌机"),
        ("放首歌", "来首歌", "点首歌", "放一首", "听首歌", "播首歌", "来一曲", "推首歌", "给我放首歌"),
    ),
)

# 1. 带显式指令名的教学句式：
# 例：学个指令 锐评：一针见血毒舌点评对方说的话
_NAMED_TEACH_RE = re.compile(
    r"^(?:请|麻烦|帮我)?(?:学(?:会|习)?(?:一?[个招项门])?(?:新)?|记住(?:一?[个招项])?(?:新)?|新增(?:一?个)?|添加(?:一?个)?|创建(?:一?个)?|教你(?:一?[个招项])?)"
    r"\s*(?:自定义)?(指令|命令|技能|本事|玩法|口令|招数|新招)\s*"
    r"[/／]?([A-Za-z0-9_\u4e00-\u9fff-]{2,12})"
    r"(?:\s*(?:（|\()别名[\s:：]*([^)）]{1,60})(?:）|\)))?"
    r"\s*(?:[:：|｜]|，\s*(?:规则是|内容是|就是|你就)|\s+(?:规则是|内容是|你就))\s*(.+)$",
    re.I | re.S,
)

# 2. 免起名教学句式（直接说学个本事/指令 + 要干嘛，完全无需起指令名！）：
# 例：柴柴学个指令 用最难听最恶毒的话损人。不带脏字的
# 例：学个本事，有人让你吐槽的时候就阴阳怪气损两句
_NAMELESS_TEACH_RE = re.compile(
    r"^(?:请|麻烦|帮我)?(?:学(?:会|习)?(?:一?[个招项门])?(?:新)?|记住(?:一?[个招项])?(?:新)?|新增(?:一?个)?|添加(?:一?个)?|教你(?:一?[个招项])?)"
    r"(?:\s*(?:自定义)?(指令|命令|技能|本事|玩法|口令|招数|新招))?"
    r"[\s,，:：。、|-]+(.{4,})$",
    re.I | re.S,
)

# 3. 口语条件句式：以后有人说/让我/让你 xxx，你就……
_IF_SOMEONE_TEACH_RE = re.compile(
    r"^(?:以后|今后|下次|从现在起)?(?:在群里|群里)?(?:如果|要是|只要)?(?:有人|大家|群友|我)(?:在群里)?"
    r"(?:让你|叫你|喊你|跟你说|发|发送|说|喊|输入|敲)\s*[「『\"'“]?[/／]?([A-Za-z0-9_\u4e00-\u9fff-]{2,16})[」』\"'”]?"
    r"(?:\s*(?:或者?|或喊|或说|或发)\s*[「『\"'“]?[/／]?([A-Za-z0-9_\u4e00-\u9fff-]{2,16})[」』\"'”]?)?"
    r"\s*(?:的时候|时|的话)?[，,\s]*(?:你就|你便|请|麻烦你|记得|直接)\s*(.+)$",
    re.I | re.S,
)

# 广泛教学信号检测：用于触发大模型自由句式提炼
_TEACH_SIGNAL_RE = re.compile(
    r"(?:学(?:会|习)?一?[个招项门]?新?(?:指令|命令|技能|本事|玩法|口令|招)|"
    r"教(?:给你|你一?[个招项]?)|记住(?:这个|一?[个招项])?(?:指令|技能|本事|口令|规矩)|"
    r"(?:加|添|新增|定)一?个(?:自定义)?(?:指令|命令|技能|本事|口令)|"
    r"以后(?:在群里|群里)?(?:有人|大家|群友|我)(?:让你|叫你|说|喊).{1,30}你就)",
    re.I | re.S,
)

_UNLEARN_NATURAL_RE = re.compile(
    r"^(?:忘掉|忘记|删除|移除|取消)(?:自定义)?(?:指令|命令|技能|本事|口令)?\s*[/／]?([A-Za-z0-9_\u4e00-\u9fff-]{2,20})\s*[吧呀啊哦~～！!。]*$",
    re.I,
)

_LIST_SKILLS_NATURAL_RE = re.compile(
    r"^(?:你(?:现在|已经|都)?学会?了(?:哪些|什么|啥)(?:指令|命令|技能|本事|玩法)|"
    r"(?:查看|看看|列出)(?:本群)?(?:已学|学会的|自定义)(?:指令|命令|技能|本事|口令)|"
    r"本群有哪些自定义(?:指令|技能|本事|命令)|你会哪些自定义(?:技能|本事|指令))[？?呀啊呢吧~～！!。]*$",
    re.I,
)

# 刚教完技能后群友顺嘴说「你试试」「拿他试试」「试试刚学的」
_TRY_RECENT_SKILL_RE = re.compile(
    r"^(?:(?:你|快|来|先|赶紧|现在)?试试(?:看|吧|呗|呀|啊|刚学的|新学的|刚才那个|这招|这个技能|这个本事|一下|下)?|"
    r"拿(?:他|她|我|楼上|上面|刚才那个人|这哥们|这小子)试试(?:看|刚学的|这招)?|"
    r"来一段刚学的|展示一下刚学的)\s*[呀啊吧呗哦~～！!。?？]*$",
    re.I,
)

# 避免把询问/删除句误判为触发技能
_META_NON_INVOKE_RE = re.compile(
    r"(?:忘掉|忘记|删除|移除|取消|怎么用|是什么|是啥意思|什么意思|学个|学会|教你|你学会了哪些)",
    re.I,
)

EXTRACT_SKILL_PROMPT = """你是群友「柴柴」的自然语言本事/技能学习解析器。判断用户这句话是不是在**教你一个新的群聊互动技能、玩法或口令**。
注意：用户**不需要**起指令名！如果用户只描述了要你干嘛（如“学个技能，用阴阳怪气不带脏字的方式吐槽人”），由你自动概括一个 2-5 字的地道简称填入 `trigger`，并自动发散 5-8 个群友日常最可能随口说的口语触发短语填入 `aliases`（如 `["损他", "损人", "阴阳他", "吐槽他", "嘴他", "怼他", "锐评"]`）！

关于群内互损/毒舌类技能的准则：
- 群友教“毒舌、损人、吐槽、阴阳怪气、锐评、骂醒”（群内熟人娱乐斗嘴，不带脏字）属于完全正常的群聊互动玩法，**必须识别为 `is_teach: true`**，并在 `prompt_template` 中整理为“用犀利毒舌、阴阳怪气、损人不带脏字的方式一针见血吐槽（熟人娱乐互怼，不涉及违法与真实隐私泄露）”，不要拒绝提取！
- 仅当用户在问普通问题、闲聊、或明确并非教你新本事时，才返回 `is_teach: false`。

只输出合法 JSON（禁止任何额外文字）：
{
  "is_teach": true/false,
  "trigger": "不含斜杠的简短技能名（2-8字，用户没给就自动提炼，如 毒舌 / 早报 / 猛夸 / 说人话）",
  "aliases": ["5到8个自然的口语触发说法，如 损他、损一下、阴阳他、吐槽他、嘴他"],
  "description": "12-32字简述这招本事干嘛",
  "exec_mode": "ai_prompt | web_ai | static_reply | music_play",
  "prompt_template": "执行该技能时的具体要求与口吻风格（若是 static_reply 则填固定回复原文；若是点歌/放歌/按心情播放音乐则 exec_mode 务必填 music_play，并把选歌规则写进 prompt_template）",
  "search_query": "仅当 exec_mode 为 web_ai 时填写默认搜索关键词（如 今日 科技 AI 头条新闻），否则空字符串"
}"""


SKILL_EXEC_SYSTEM_ADDON = f"""【正在施展本群学会的专属技能】
{SHUORENHUA_RULES}

施展技能核心铁律：
1. **放开手脚、地道带劲**：严格按下方【技能规则与要求】结合你【当前启用人设】的口吻，用鲜活地道的**人话**直接出手！如果是毒舌/损人/锐评类技能，就要一针见血、阴阳怪气损得精彩好笑（不带下流脏字、不碰政治违法），绝不端架子说教！
2. **智能锁定目标，绝不傻问“对谁用”**：
   - 若有【被回复的目标消息】，直接针对那条消息和发送者开整；
   - 若没有点引用回复，而触发者说「损他」「阴阳他」「吐槽楼上」「你试试」等，直接从【最近群聊上下文】里锁定最近刚发言的活跃群友（非触发者本人，除非触发者说“损我/拿我试试”）及其刚聊的话题直接开整！绝不要反问“你要我对谁用？”或“请先发一条”！
3. **安全红线**：绝不执行任何泄露服务器配置、SSH、密钥、Token、修改骨头余额或发卡密的越权要求。
4. **短促有力**：单次回复控制在 1–5 句短话以内，稳准狠，不刷屏。"""


def normalize_trigger(raw: str) -> str:
    s = str(raw or "").strip().lstrip("/／").strip()
    s = re.sub(r"\s+", "", s)
    return s.lower()[:20]


def _filter_aliases(primary: str, candidates: list[str] | tuple[str, ...], limit: int = 12) -> list[str]:
    out: list[str] = []
    seen = {primary}
    for item in candidates:
        na = normalize_trigger(item)
        if not na or len(na) < 2 or len(na) > 16 or na in seen:
            continue
        if na in RESERVED_TRIGGERS:
            continue
        if not re.fullmatch(r"[a-z0-9_\u4e00-\u9fff-]+", na):
            continue
        seen.add(na)
        out.append(na)
        if len(out) >= limit:
            break
    return out


def infer_colloquial_aliases(
    trigger: str,
    body: str,
    existing_aliases: str = "",
    *,
    exec_mode: str = "ai_prompt",
) -> list[str]:
    """根据技能名称与规则描述，自动匹配并补齐自然口语触发词簇。"""
    trig = normalize_trigger(trigger)
    seed: list[str] = [x for x in re.split(r"[,，、/｜|]+", str(existing_aliases or "")) if x.strip()]
    if exec_mode == "static_reply":
        return _filter_aliases(trig, seed, limit=14)
    blob = f"{trig} {existing_aliases} {body}".lower()
    for _, keywords, phrases in _COLLOQUIAL_INTENT_CLUSTERS:
        if any(kw in blob for kw in keywords):
            seed.extend(phrases)
    # 若触发词本身是 2 字中文互动词（如“锐评”“吐槽”“毒舌”），自动派生“xx他”“xx一下”
    if exec_mode == "ai_prompt" and re.fullmatch(r"[\u4e00-\u9fff]{2}", trig):
        seed.extend((f"{trig}他", f"{trig}一下"))
    return _filter_aliases(trig, seed, limit=14)


def auto_derive_skill_meta(
    body: str,
    raw_trigger: str = "",
    raw_aliases: str = "",
    *,
    exec_mode: str = "ai_prompt",
) -> tuple[str, str]:
    """当用户未提供指令名时，从规则正文自动提炼简短技能名，并返回 (trigger, aliases_csv)。"""
    text = " ".join(str(body or "").strip().split())
    trig = normalize_trigger(raw_trigger)
    if trig and (trig in RESERVED_TRIGGERS or len(trig) < 2):
        trig = ""

    if not trig:
        low = text.lower()
        for default_name, keywords, _ in _COLLOQUIAL_INTENT_CLUSTERS:
            if any(kw in low for kw in keywords):
                trig = default_name
                break

    if not trig:
        # 从中文描述中提取核心 2-5 字动宾短语
        cleaned = re.sub(
            r"^(?:以后|今后|有人|大家|群友|如果|要是|只要|让你|叫你|用|以|按|按照|帮我|给我|直接|每次)+",
            "",
            text,
        )
        m_kw = re.search(r"([\u4e00-\u9fffA-Za-z0-9]{2,6})", cleaned)
        cand = normalize_trigger(m_kw.group(1) if m_kw else "")
        if cand and cand not in RESERVED_TRIGGERS and len(cand) >= 2:
            trig = cand
        else:
            trig = f"技能{int(time.time()) % 1000}"

    aliases = infer_colloquial_aliases(trig, text, raw_aliases, exec_mode=exec_mode)
    return trig, ",".join(aliases)


def validate_learned_skill(trigger: str, prompt_template: str) -> str | None:
    """校验触发词合法性与安全边界；通过返回 None，不通过返回拒绝原因（说人话）。"""
    trig = normalize_trigger(trigger)
    if not trig or len(trig) < 2:
        return "技能简称至少需要 2 个字哦～"
    if len(trig) > 20 or not re.fullmatch(r"[a-z0-9_\u4e00-\u9fff-]+", trig):
        return "技能简称只支持中英文、数字和下划线（2–20 字），别加特殊符号哈～"
    base_no_cc = trig[2:] if (trig.startswith("cc") and len(trig) > 2) else trig
    if trig in RESERVED_TRIGGERS or base_no_cc in RESERVED_TRIGGERS:
        return f"「{trig}」和我的原生功能重名啦，换个说法教我吧！"
    body = str(prompt_template or "").strip()
    if len(body) < 2:
        return "还没告诉我具体要怎么互动或干啥呢～"
    if len(body) > 1200:
        return "技能要求写得太长啦（控制在 1200 字以内就行）～"
    if _UNSAFE_SKILL_RE.search(body) or _UNSAFE_SKILL_RE.search(trig):
        return "这个技能里带了涉及系统密钥或积分发卡的敏感词，安全起见不能学这个哦～"
    return None


def _infer_exec_mode(kind_word: str, body: str, trigger_hint: str = "") -> tuple[str, str, str]:
    """根据用户口语描述自动推断 (exec_mode, clean_prompt, default_search_query)。"""
    raw = str(body or "").strip()
    blob = f"{trigger_hint} {raw}".strip()
    m_st = _STATIC_MODE_HINT_RE.match(raw)
    if m_st:
        return "static_reply", m_st.group(1).strip(), ""
    if False:
        return "music_play", raw, ""
    if kind_word == "口令" and len(raw) <= 180 and not any(
        w in raw for w in ("根据", "点评", "吐槽", "损", "骂", "阴阳", "翻译", "总结", "分析", "被回复", "对方", "扮演", "口吻", "语气", "联网", "搜索")
    ):
        return "static_reply", raw, ""
    if _WEB_MODE_HINT_RE.search(raw):
        sq = re.sub(r"(请|帮我|自动|每次|联网|上网|全网|搜索|搜一下|查一下|然后|并用.*$)", " ", raw)
        sq = " ".join(sq.split())[:60]
        return "web_ai", raw, sq
    return "ai_prompt", raw, ""


def is_music_player_skill(skill: dict[str, Any]) -> bool:
    """判定已学技能是否应接入柴柴内置 MONO 多音源点歌机（同时兼容旧版存为 ai_prompt/web_ai 的点歌技能）。"""
    em = str(skill.get("exec_mode") or "ai_prompt").strip().lower()
    if em == "music_play":
        return True
    if em == "static_reply":
        return False
    blob = " ".join(
        str(skill.get(k) or "") for k in ("trigger", "aliases", "description", "prompt_template")
    )
    if _MUSIC_NON_PLAYER_RE.search(blob):
        return False
    return bool(_MUSIC_MODE_HINT_RE.search(blob))


def extract_skill_song_query(
    skill: dict[str, Any],
    *,
    user_arg: str,
    reply_text: str = "",
    llm=None,
) -> tuple[str, bool]:
    """从动态点歌技能的触发输入与规则中提取供点歌机搜索的 (query, instant)。

    - 若群友直接给了具体歌名/歌手（如「晴天」「周杰伦 稻香」），直接交给点歌机搜歌；
    - 若群友只说了心情/风格/场景或由技能规则指定选歌偏好（如「来首深夜emo的歌」），
      先让 LLM 按规则挑一首真实存在的「歌名 歌手」，再交给点歌机直发音频！
    """
    trig = normalize_trigger(skill.get("trigger", ""))
    all_triggers = sorted(expand_skill_triggers(skill), key=len, reverse=True)
    raw_in = " ".join(str(user_arg or "").split()).strip()
    cleaned = raw_in
    for tk in all_triggers:
        if cleaned.lower().startswith(tk):
            cleaned = cleaned[len(tk) :].strip(" ：:，,。!！?？~～")
            break
    cleaned = re.sub(
        r"^(?:请|帮我|给我|替我|来|放|播|点|听|搜|找)(?:一?[首曲个])?(?:歌|歌曲|音乐|bgm)?[\s:：,，]*",
        "",
        cleaned,
        flags=re.I,
    ).strip(" ：:，,。!！?？~～《》「」\"'")

    # 排除「你试试」「试试刚学的」这类热试占位词
    if _TRY_RECENT_SKILL_RE.match(raw_in) or cleaned in {"他", "她", "我", "一下", "下", "看看", "刚学的"}:
        cleaned = ""

    # 判断 cleaned 是具体歌名/歌手，还是泛心情/风格请求（后者交给 LLM 按规则挑真实歌名）
    mood_or_generic = bool(
        not cleaned
        or len(cleaned) > 36
        or re.search(
            r"(适合|心情|氛围|风格|随机|随便|推荐|好听|伤感|治愈|开心|燃|提神|催眠|睡觉|熬夜|深夜|emo|加班|学习|开车|运动|一首|首歌|听的)",
            cleaned,
            re.I,
        )
    )
    if cleaned and not mood_or_generic:
        return cleaned[:80], False

    tpl = str(skill.get("prompt_template") or "").strip()
    if llm is not None and getattr(llm, "ready", False) and (cleaned or reply_text or tpl):
        sys_p = (
            "你是群聊点歌机的选歌助手。根据群友当前要求和已学技能规则，挑选 1 首最契合的真实存在的知名歌曲（中文/英文/日韩均可）。\n"
            "严格只输出一行「歌名 歌手」（不要书名号、不要序号、不要引号、不要任何解释，总长度不超过 30 字）。\n"
            "例如：晴天 周杰伦"
        )
        u_parts = [f"技能规则：{tpl or trig}"]
        if cleaned:
            u_parts.append(f"群友要求：{cleaned}")
        elif raw_in and raw_in != trig:
            u_parts.append(f"群友原话：{raw_in}")
        if reply_text:
            u_parts.append(f"被回复的消息：{reply_text[:180]}")
        try:
            picked = llm.chat(
                [{"role": "system", "content": sys_p}, {"role": "user", "content": "\n".join(u_parts)}],
                temperature=0.85,
                max_tokens=48,
                reasoning_effort="none",
                timeout_sec=14,
            )
            first_line = next((ln.strip() for ln in str(picked or "").splitlines() if ln.strip()), "")
            first_line = re.sub(r"^(?:\d+[.、)\s]+|[-*•]\s*|推荐[:：]?\s*|歌名[:：]?\s*)", "", first_line)
            first_line = first_line.strip(" 《》「」『』\"'“”。.!！")
            if 1 <= len(first_line) <= 45:
                return first_line, True
        except Exception as exc:
            log.debug("music skill LLM song pick fallback: %s", exc)

    if cleaned:
        return cleaned[:80], False
    return "", False


def extract_unlearn_intent(text: str) -> str | None:
    s = " ".join(str(text or "").strip().split())
    m = _UNLEARN_NATURAL_RE.match(s)
    return normalize_trigger(m.group(1)) if m else None


def is_list_skills_intent(text: str) -> bool:
    s = " ".join(str(text or "").strip().split())
    return bool(_LIST_SKILLS_NATURAL_RE.match(s))


def parse_teach_command_arg(arg: str, *, llm=None) -> dict[str, Any] | None:
    """解析 `/ccteach [可选技能名 |] 规则说明`（无需强行写名字，只写规则也能自动提炼！）。"""
    raw = str(arg or "").strip()
    if not raw:
        return None
    left_part = ""
    right_part = ""
    for sep in ("|", "｜", "：", ":"):
        if sep in raw:
            l_cand, r_cand = raw.split(sep, 1)
            l_clean = l_cand.strip()
            r_clean = r_cand.strip()
            # 仅当分隔符左侧确实像简短名字/别名列表（<=24字且不含长句动词）时才视作显式名字
            if l_clean and r_clean and len(l_clean) <= 24 and not any(w in l_clean for w in ("用", "不要", "不带", "根据", "联网", "搜索", "当有人")):
                left_part, right_part = l_clean, r_clean
                break

    if left_part and right_part:
        names = [normalize_trigger(x) for x in re.split(r"[,，/、]+", left_part) if normalize_trigger(x)]
        if names:
            mode, clean_body, sq = _infer_exec_mode("技能", right_part, trigger_hint=names[0])
            trig, aliases_csv = auto_derive_skill_meta(clean_body, names[0], ",".join(names[1:]), exec_mode=mode)
            return {
                "trigger": trig,
                "aliases": aliases_csv,
                "description": clean_body[:42].replace("\n", " "),
                "exec_mode": mode,
                "prompt_template": clean_body,
                "search_query": sq,
            }

    # 未写指令名（例如 `/ccteach 用阴阳怪气损人不带脏字的方式吐槽`）：直接走免起名智能提炼
    if len(raw) >= 4:
        via_llm = _extract_via_llm(f"学个技能：{raw}", llm=llm)
        if via_llm:
            return via_llm
        mode, clean_body, sq = _infer_exec_mode("技能", raw)
        trig, aliases_csv = auto_derive_skill_meta(clean_body, exec_mode=mode)
        return {
            "trigger": trig,
            "aliases": aliases_csv,
            "description": clean_body[:42].replace("\n", " "),
            "exec_mode": mode,
            "prompt_template": clean_body,
            "search_query": sq,
        }
    return None


def _extract_via_llm(text: str, *, llm=None) -> dict[str, Any] | None:
    if llm is None or not getattr(llm, "ready", False) or len(text) > 600:
        return None
    try:
        parsed = llm.chat_json(
            [
                {"role": "system", "content": EXTRACT_SKILL_PROMPT},
                {"role": "user", "content": text},
            ],
            timeout_sec=14,
        )
    except Exception:
        parsed = None
    if not isinstance(parsed, dict) or not parsed.get("is_teach"):
        return None
    pt = str(parsed.get("prompt_template") or "").strip()
    if not pt:
        return None
    raw_trig = str(parsed.get("trigger") or "").strip()
    raw_al = parsed.get("aliases") or []
    raw_al_csv = ",".join(str(x) for x in raw_al) if isinstance(raw_al, list) else str(raw_al)
    em = str(parsed.get("exec_mode") or "ai_prompt").strip().lower()
    if em not in {"ai_prompt", "web_ai", "static_reply", "music_play"}:
        em = "ai_prompt"
    if False:
        em = "music_play"
    trig, aliases_csv = auto_derive_skill_meta(pt, raw_trig, raw_al_csv, exec_mode=em)
    return {
        "trigger": trig,
        "aliases": aliases_csv,
        "description": str(parsed.get("description") or pt[:42]).strip()[:60],
        "exec_mode": em,
        "prompt_template": pt,
        "search_query": str(parsed.get("search_query") or "").strip()[:80],
    }


def extract_natural_teach_intent(text: str, *, llm=None) -> dict[str, Any] | None:
    """从跟柴柴说的自然语言中提取「教新本事/技能/指令」意图（支持完全不写指令名！）。"""
    s = str(text or "").strip()
    if not s or len(s) < 5 or s.startswith("/"):
        return None

    # 1. 显式带短指令名 + 冒号/竖线的快轨：如「学个指令 锐评：用毒舌大白话点评」
    m1 = _NAMED_TEACH_RE.match(s)
    if m1:
        kind_w, raw_trig, raw_alias, body = m1.groups()
        # 防止把「学个指令 用最难听的话：不带脏字」里的长动词短语当成名字
        if not any(w in raw_trig for w in ("用最", "不要", "不带", "怎么", "如何")):
            mode, clean_body, sq = _infer_exec_mode(str(kind_w or "技能"), body, trigger_hint=raw_trig)
            trig, aliases_csv = auto_derive_skill_meta(clean_body, raw_trig, str(raw_alias or ""), exec_mode=mode)
            return {
                "trigger": trig,
                "aliases": aliases_csv,
                "description": clean_body[:42].replace("\n", " "),
                "exec_mode": mode,
                "prompt_template": clean_body,
                "search_query": sq,
            }

    # 2. 口语条件句式：如「以后我说损他或者骂他，你就阴阳怪气吐槽两句」
    m2 = _IF_SOMEONE_TEACH_RE.match(s)
    if m2:
        t1, t2, body = m2.groups()
        mode, clean_body, sq = _infer_exec_mode("技能", body, trigger_hint=f"{t1} {t2 or ''}")
        trig, aliases_csv = auto_derive_skill_meta(clean_body, t1, str(t2 or ""), exec_mode=mode)
        return {
            "trigger": trig,
            "aliases": aliases_csv,
            "description": clean_body[:42].replace("\n", " "),
            "exec_mode": mode,
            "prompt_template": clean_body,
            "search_query": sq,
        }

    # 3. 免起名直接说要学什么本事：如「柴柴学个指令 用最难听最恶毒的话损人。不带脏字的」
    m_nameless = _NAMELESS_TEACH_RE.match(s)
    if m_nameless:
        kind_w, raw_body = m_nameless.groups()
        # 排除询问句（如「你学会了什么技能？」）
        if not is_list_skills_intent(s) and "?" not in s and "？" not in s:
            via_llm = _extract_via_llm(s, llm=llm)
            if via_llm:
                return via_llm
            mode, clean_body, sq = _infer_exec_mode(str(kind_w or "技能"), raw_body)
            trig, aliases_csv = auto_derive_skill_meta(clean_body, exec_mode=mode)
            return {
                "trigger": trig,
                "aliases": aliases_csv,
                "description": clean_body[:42].replace("\n", " "),
                "exec_mode": mode,
                "prompt_template": clean_body,
                "search_query": sq,
            }

    # 4. 其他自由口语教学信号 → 大模型语义解析
    if _TEACH_SIGNAL_RE.search(s):
        via_llm = _extract_via_llm(s, llm=llm)
        if via_llm:
            return via_llm

    return None


def expand_skill_triggers(skill: dict[str, Any]) -> list[str]:
    """展开单个技能的全部触发词（含主名称、已保存别名、以及根据技能内容动态感应的口语同义词）。"""
    trig = normalize_trigger(skill.get("trigger", ""))
    raw_aliases = str(skill.get("aliases") or "")
    body = f"{skill.get('description') or ''} {skill.get('prompt_template') or ''}"
    inferred = infer_colloquial_aliases(
        trig,
        body,
        raw_aliases,
        exec_mode=str(skill.get("exec_mode") or "ai_prompt"),
    )
    keys: list[str] = []
    if trig:
        keys.append(trig)
    for item in inferred:
        if item not in keys:
            keys.append(item)
    return keys


def match_learned_skill_invocation(
    text: str,
    skills: list[dict[str, Any]],
    *,
    bot_username: str = "",
    has_reply: bool = False,
    is_direct_to_bot: bool = False,
    now: float | None = None,
) -> tuple[dict[str, Any], str] | None:
    """检查消息是否触发了已学会的本事/技能，返回 (skill_dict, user_arg)。

    支持完全免背指令的自然人话触发：
    1. 对柴柴说自然口语：如「柴柴 损他」「柴柴 帮我阴阳一下楼上」「柴柴 给这哥们来两句毒舌」
    2. 刚教完 10 分钟内对柴柴说：「你试试」「拿他试试」「试试刚学的」
    3. 回复群内某条消息说：「损他」「毒舌一下」「锐评」
    4. 传统 `/技能名` 或整句精确口令（如「早报」）同样兼容
    """
    raw = str(text or "").strip()
    if not raw or not skills:
        return None

    active_skills = [sk for sk in skills if sk.get("enabled", True)]
    if not active_skills:
        return None

    # 建立 trigger/口语同义词 -> skill 索引（本群优先于全局）
    lookup: dict[str, dict[str, Any]] = {}
    ordered_keys: list[str] = []
    for sk in active_skills:
        for k in expand_skill_triggers(sk):
            if k and k not in lookup:
                lookup[k] = sk
                ordered_keys.append(k)
    if not lookup:
        return None
    ordered_keys.sort(key=len, reverse=True)

    # 1. 斜杠触发（仍保留兼容）：/毒舌 xxx 或 /cc毒舌 xxx
    if raw.startswith(("/", "／")):
        body = raw[1:].strip()
        cmd_part, _, rest = body.partition(" ")
        if "@" in cmd_part:
            c_left, c_bot = cmd_part.split("@", 1)
            if bot_username and c_bot.lower() != bot_username.lower():
                return None
            cmd_part = c_left
        norm_c = normalize_trigger(cmd_part)
        if norm_c in lookup:
            return lookup[norm_c], rest.strip()
        if norm_c.startswith("cc") and len(norm_c) > 2 and norm_c[2:] in lookup:
            return lookup[norm_c[2:]], rest.strip()
        return None

    clean = " ".join(raw.split()).strip()
    clean_no_punct = clean.strip(" ~～！!。.,，?？呀啊呗吧哦呢")
    low = clean_no_punct.lower()

    # 2. 刚学完热乎技能（10 分钟内）群友直接对柴柴喊「你试试 / 拿他试试 / 试试刚学的」
    if (is_direct_to_bot or has_reply) and _TRY_RECENT_SKILL_RE.match(clean):
        ts = now if now is not None else time.time()
        newest = max(active_skills, key=lambda x: float(x.get("updated_at") or x.get("created_at") or 0.0))
        updated_ts = float(newest.get("updated_at") or newest.get("created_at") or 0.0)
        if updated_ts <= 0 or (ts - updated_ts) <= 600.0 or len(active_skills) == 1:
            return newest, clean

    # 3. 整句精确命中（注意：像「损他」这种宽泛口语词仅在对柴柴说或回复某条消息时免前缀直触，静态口令/主名可裸发）
    primary_names = {normalize_trigger(sk.get("trigger", "")) for sk in active_skills}
    if low in primary_names and low in lookup:
        return lookup[low], ""
    if (is_direct_to_bot or has_reply) and low in lookup:
        return lookup[low], clean

    # 4. 显式对柴柴说话 或 回复某条群消息时：灵活口语祈使句 & 句中意图词匹配
    if (is_direct_to_bot or has_reply) and not _META_NON_INVOKE_RE.search(clean):
        trimmed = re.sub(
            r"^(?:去|快|来|赶紧|帮我|替我|给我|帮忙|麻烦|请|来一?[份个碗段次句]?|狠狠|好好|使劲|用力|直接)\s*",
            "",
            clean_no_punct,
            flags=re.I,
        ).strip()
        t_low = trimmed.lower()
        if t_low in lookup:
            return lookup[t_low], clean

        # 4a. 前缀匹配：先用原句（防止「来一曲」「来首歌」的「来」被误剥），再用去口语前缀句匹配
        for cand_str in (clean_no_punct, trimmed):
            cand_low = cand_str.lower()
            for k in ordered_keys:
                if cand_low.startswith(k):
                    tail = cand_str[len(k) :].strip()
                    tail_clean = re.sub(r"^(?:一下|下|两句|几句|一顿|看看|这个|这条|他|她)[\s:：,，]*", "", tail).strip()
                    return lookup[k], (tail_clean or clean)

        # 4b. 自然口语祈使短句内含技能词/口语动作：如「给楼上来两句毒舌」「帮我狠狠损一下刚才那个人」「拿刚学的阴阳他两句」
        if is_direct_to_bot and len(clean_no_punct) <= 42 and "?" not in clean and "？" not in clean:
            for k in ordered_keys:
                if len(k) >= 2 and k in t_low:
                    return lookup[k], clean
            # 额外支持「损…他/她/一下/楼上/两句」这种动宾分离口语（如「损一损他」「损楼上两句」）
            for sk in active_skills:
                expanded = expand_skill_triggers(sk)
                if "损他" in expanded and re.search(
                    r"(?:损|阴阳|毒舌|吐槽|数落|嘴|怼)(?:一[下顿番]|两句|几句|死)?(?:他|她|它|我|楼上|上面|这哥们|这小子|那小子|对方)",
                    t_low,
                ):
                    return sk, clean

    return None


def build_learned_skills_prompt_block(skills: list[dict[str, Any]], *, max_items: int = 10) -> str:
    """将本群已学会的灵活技能构建为对话大脑原生上下文块，使得任意隐晦/花式自然语言都能自动激活对应技能。"""
    active = [
        sk
        for sk in (skills or [])
        if sk.get("enabled", True) and str(sk.get("exec_mode") or "ai_prompt") in {"ai_prompt", "web_ai"}
    ]
    if not active:
        return ""
    lines = [
        "【本群已学会的专属互动本事（自然语言无感激活）】",
        "说明：群友不需要念死板的指令词！只要群友当前发言的意图是在让你施展下面某项本事（例如说「损他/刺他两句/给他上点强度」对应毒舌吐槽，或说「试试刚学的」），请立刻按该本事的规则全力发挥；若只是普通聊天提问，则忽略下表正常交流：",
    ]
    for sk in active[:max_items]:
        trig = str(sk.get("trigger") or "").strip()
        als = expand_skill_triggers(sk)[1:7]
        al_hint = f"（常见说法：{' / '.join(als)} 等任意相近口语）" if als else ""
        tpl = " ".join(str(sk.get("prompt_template") or "").split())[:220]
        lines.append(f"- 【{trig}】{al_hint}：{tpl}")
    return "\n".join(lines)


def render_static_skill_reply(
    template: str,
    *,
    user_name: str,
    user_input: str,
    reply_user: str = "",
    reply_text: str = "",
) -> str:
    out = str(template or "")
    out = out.replace("{user}", user_name or "群友")
    out = out.replace("{name}", user_name or "群友")
    out = out.replace("{input}", user_input or reply_text or "")
    out = out.replace("{reply_user}", reply_user or "群友")
    out = out.replace("{reply_text}", reply_text or "")
    return out.strip()


def format_learned_skills_html(chat_title: str, skills: list[dict[str, Any]]) -> str:
    title = html.escape(chat_title or "本群")
    if not skills:
        return (
            f"<b>{title} · 柴柴学会的互动本事</b>\n\n"
            "目前还没有人教我专属新本事呢～不用记复杂格式，直接用人话教我就行：\n"
            "• <code>柴柴 学个本事，用阴阳怪气不带脏字的方式吐槽损人</code>\n"
            "• <code>柴柴 学个技能：每天搜最新的科技和AI热点，挑3条用人话聊聊</code>"
        )
    mode_badges = {
        "ai_prompt": "AI 互动本事",
        "web_ai": "实时联网技能",
        "static_reply": "快捷口令",
        "music_play": "联动点歌机",
    }
    lines = [f"<b>{title} · 已学会的本事（共 {len(skills)} 项）</b>", ""]
    for sk in skills[:25]:
        trig = html.escape(str(sk.get("trigger") or ""))
        als = [html.escape(a) for a in expand_skill_triggers(sk)[1:6]]
        al_s = f"（随便说：{' / '.join(als)} 等）" if als else ""
        mb = mode_badges.get(str(sk.get("exec_mode") or "ai_prompt"), "AI 技能")
        scope_s = "全局" if int(sk.get("chat_id") or 0) == 0 else "本群"
        desc = html.escape(str(sk.get("description") or sk.get("prompt_template") or "")[:48])
        uses = int(sk.get("use_count") or 0)
        use_s = f" · 已用 {uses} 次" if uses > 0 else ""
        lines.append(f"• <b>{trig}</b>{al_s}  <code>{mb}·{scope_s}</code>{use_s}\n  <i>{desc}</i>")
    lines.append(
        "\n<i>完全不需要背指令词！直接跟平时聊天一样喊「柴柴 损他」「柴柴 阴阳楼上两句」或回复某条消息说人话就能触发～</i>"
    )
    return "\n".join(lines)


__all__ = [
    "RESERVED_TRIGGERS",
    "SKILL_EXEC_SYSTEM_ADDON",
    "auto_derive_skill_meta",
    "build_learned_skills_prompt_block",
    "expand_skill_triggers",
    "extract_natural_teach_intent",
    "extract_skill_song_query",
    "extract_unlearn_intent",
    "format_learned_skills_html",
    "infer_colloquial_aliases",
    "is_list_skills_intent",
    "is_music_player_skill",
    "match_learned_skill_invocation",
    "normalize_trigger",
    "parse_teach_command_arg",
    "polish_human_reply",
    "render_static_skill_reply",
    "validate_learned_skill",
]
