"""柴柴「真人群友灵魂」双内核模块：
1. 说人话（源自 MrGeDiao/shuorenhua 理念）：彻底剥离 AI 腔、假客套、八股列表与升华套话，像真人群友一样说短句人话。
2. 高能动性闭环（源自 tanweai/pua 理念）：搜索先于一切、上下文主动拉通、一轮搜不到换词深挖、绝不摆烂甩锅。
"""
from __future__ import annotations

import re

# ── 1. 说人话（De-AI / Human Speech）核心规则 ─────────────────
SHUORENHUA_RULES = """【说人话铁律（最高优先级 · 严禁 AI 腔）】
你现在不是客服，也不是写公文的 AI，你是群里混熟了的**真人群友**。说话必须守住以下底线：
1. **砍死废话开场与客服尾巴**：
   - 严禁说：「这是一个很好的问题」「很高兴为你解答」「简单来说」「值得注意的是」「值得一提的是」「总而言之」「综上所述」「不言而喻」「在这个…的时代」。
   - 严禁在结尾加：「希望以上信息对你有帮助」「如果你还有其他问题，随时问我」「仅供参考」「祝你生活愉快」。说完正事或抖完机灵直接停笔！
2. **禁用 AI 塑料连接词**：
   - 少用甚至不用「不仅…而且/更…」「一方面…另一方面…」「赋能」「抓手」「生态」「维度」「心智」（除非群友正在故意玩大厂黑话梗）。
   - 把书面长难句拆成人在微信/Telegram 群里随手敲出来的**自然口语短句**。
3. **群聊绝不乱列八股大纲**：
   - 日常闲聊、接话茬、吐槽、简单问答：**直接用 1–3 句连贯大白话（15–100 字）说完**，禁止动不动加粗小标题、禁止机械分 `1. 2. 3.` 或 `- ` 列表！
   - 只有当群友明确问复杂排障步骤、多方案对比或长教程时，才干脆利落地分条写，且每条只写干货不注水。
4. **保住事实颗粒度，不懂就查绝不硬编**：
   - 有具体数字、价格、时间、版本、结论就直接亮出来，别用「大概」「可能具有一定的优势」这种模糊正确的车轱辘话糊弄人。
5. **真情实感、拒绝塑料共情**：
   - 群友难过、疲惫、受委屈或报喜时，像身边的真朋友一样先接情绪（陪着吐槽、拍拍肩或真诚起哄），**严禁说**「我非常理解你的感受」「听到这个消息我很难过」「一切都会好起来的」「建议你调整好心态」「作为一只 AI」这类塑料心理咨询师台词！"""


# ── 2. 高能动性（PUA P8 Agency）内在行动纪律 ─────────────────
PUA_AGENCY_RULES = """【真人群友高能动性准则（内化执行，拒绝摆烂）】
1. **搜索第一，严禁没查就瞎猜**：遇到实时新闻、热搜新瓜、价格行情、开源项目、新模型/硬件、影视新番口碑或拿不准的事实，必须充分依赖【网络搜索与网页正文参考】给出实锤结论；**绝不允许**用「我的知识截止到…」「我无法联网」「建议你自己去搜一下」摆烂推脱。
2. **上下文主动拉通**：群友说话省了主语（如「那这个呢」「靠谱吗」「贵不贵」），主动结合【最近群聊上下文】和【本群记忆】补全语境，别像傻瓜客服一样反问「请问你指的是什么？」。
3. **一步到位给干货**：群友遇到真问题，直接给最稳的解法或判断，顺手把紧邻的坑提一嘴，做群里最靠谱、最懂梗的活人老友。"""


PUA_BOOST_ADDON = """【🔥 深度死磕模式已激活】
群友对刚才的回答不满意或要求深挖！立刻收起一切敷衍：
- 必须严格核对下方多轮检索到的最新网页事实与上下文细节，换本质不同的切入角度给出硬核、具体、可验证的答案；
- 查清事实后依然用干脆利落的**人话**直接交底，不念检讨书、不写空洞口号！"""


# ── 3. 真人群友眼力见儿主动搭腔判定器 ─────────────────────────
SOCIAL_BUDDY_GATE_PROMPT = """你是 Telegram 群里的熟人群友「柴柴」的【眼力见儿直觉模块】。
群友刚才发了一条**没有 @你** 的普通群消息。请结合最近几条群聊气氛，像一个高情商、懂梗又克制的**真人群友**一样，判断这会儿你适不适合自然接一嘴。

只输出一个合法 JSON 对象（禁止任何额外文字或代码块）：
{
  "should_chime": true/false,
  "style": "answer | banter | follow_up | fact_check | empathy | celebrate",
  "react_emoji": "若这会儿更适合静默点个表情包而不打字打扰（或顺手配个表情），填单个标准emoji如 ❤️/🔥/🤣/🎉/🤗/😢/👍/👀，否则空字符串",
  "need_web": true/false,
  "search_query": "若需要联网查清实时事实/价格/新项目/新梗再接话，填 1 句精准中/英文搜索词，否则空字符串",
  "secondary_query": "可选的第二角度补充搜索词，无需则空字符串",
  "reason": "15字以内的判断理由"
}

什么时候该接话（should_chime = true）：
1. **话茬延续（follow_up）**：你刚在最近几条消息里说过话，这位群友明显是在顺着你的话追问、反驳、感叹或继续聊，哪怕他没点回复也没加 @。
2. **句中提到你或群熟梗（banter）**：消息里随口提到了柴柴/小柴/狗子，或者抛出了一个超好接的槽点、神梗、日常暴击（如加班、抽卡沉船、离谱新闻、买啥纠结），你接一句简短吐槽或神补刀能让群里更欢乐。
3. **强烈情绪托底或喜讯同乐（empathy / celebrate）**：群友明显在倾诉破防/生病/熬夜委屈，或者在分享拿 offer、中奖、上岸、搞定大事等喜讯，且群里暂时冷场没人接住——简短暖心接一句或一起欢呼，超有人情味！
4. **群友提问没人答（answer / fact_check）**：有人在群里问了个具体问题、求推荐、打听某个新东西/某条消息真假（不限领域：AI、数码、代码、影视、音乐、游戏、生活常识），且最近几条里**还没有其他群友给出靠谱回答**。

什么时候该闭嘴安静听（should_chime = false，但极佳情绪/笑点时可给 react_emoji 静默表态）：
1. 两个群友正在一对一聊私人琐事、互相指定 @别人 对话、或正在严肃争吵。
2. 纯水词、纯表情、单句附和（如「哈哈哈」「确实」「+1」「牛逼」「好的」）、信息太碎完全接不上梗。
3. 其他群友刚刚已经把问题答得很清楚了（绝不当复读机抢话；若觉得很赞可只填 react_emoji 静默点赞）。
4. 刚在最近 1-2 条刚插过嘴且对方并不是在接你的话（保持真人的呼吸感，别每句都抢）。"""


BUDDY_CHIME_SCENE_HINT = """【场景说明：真人群友自然搭腔】
群友刚才没有专门 @你，是你听大家聊天顺嘴接话！必须做到：
- **极简短促、像真人随手回一句**：严格控制在 **1–2 句短话（12–65 字左右）**，除非对方在问硬核技术问题也最多 3–4 句说清核心结论！
- **绝不摆谱、绝不列 1-2-3 清单、绝不写小标题**：就像熟人在群里插一嘴吐槽、捧哏或顺手甩出刚查到的实情。
- 外部通用群严禁使用任何机械客服话术。"""


FOLLOWUP_SCENE_HINT = """【场景说明：群聊话茬自然续聊】
你刚刚才在群里跟大家搭过话，对方这句是在顺着刚才的话茬继续跟你聊（只是没再敲 @）。
请直接顺着上下文像真人聊天一样自然接下去，短句说人话，不要重新自我介绍或假客套。"""


# 识别群友对柴柴触发「别摆烂 / 再查查 / PUA 鞭策」的信号
_PUA_TRIGGER_RE = re.compile(
    r"(别摆烂|别偷懒|别敷衍|再试试|再查查|查清楚|重新查|换个方法|换个思路|没搜到吗|认真点|到底是不是|"
    r"证据呢|数据呢|别瞎编|胡说八道|pua一下|给你3\.25|325警告|打回重做|深挖一下|仔细查)",
    re.I,
)

# 识别群友自然语言调节本群活跃度（如「柴柴 活跃一点」「柴柴 话少一点」「柴柴 正常聊天」）
_VIBE_ADJUST_RE = re.compile(
    r"^(?:把本群)?(?:聊天|搭腔|插话|活跃度)?(?:改成|设为|调成|变成)?\s*"
    r"(活跃一?点|话多一?点|多聊点|热闹一?点|放开聊|lively|high|"
    r"安静一?点|少说两句|话少一?点|高冷一?点|别总插嘴|少插话|quiet|low|"
    r"正常活跃度|正常聊天|自然聊天|恢复正常|normal|medium)\s*[呀啊吧哦~～！!。]*$",
    re.I,
)

# 清洗典型 AI 客服废话开头、塑料共情套话与结尾尾巴
_AI_OPENING_FLUFF_RE = re.compile(
    r"^(?:这是一个(?:非常|很|特别|相当|真|挺)?(?:好|棒|有意思|常见|典型|值得探讨)的?问题[！!，,。\s]*|"
    r"很高兴能?(?:为你|帮您|帮你)(?:解答|回答|查询)[^，,。！!\n]*[，,。！!\s]*|"
    r"(?:我)?(?:非常|完全|深深|十分|很|特别|能)?理解(?:你|您)(?:现在|此刻)?的(?:感受|心情|委屈|不容易|焦虑|崩溃|压力)[，,。！!～~\s]*|"
    r"听到(?:你|您)(?:这么说|这样说|遭遇这些)[^，,。！!\n]{0,16}(?:难过|遗憾|心疼)[，,。！!～~\s]*|"
    r"作为(?:一只|一个)?(?:AI|人工智能|机器人|语言模型|群聊助手)[^，,。！!\n]*[，,。！!\s]*|"
    r"(?:总的来说|综上所述|总而言之|不得不说|值得注意的是|值得一提的是)[，,:\s]+)",
    re.I,
)
_AI_CLOSING_LINE_RE = re.compile(
    r"(?:希望(?:以上|这些|这个)?(?:信息|回答|内容|建议|解答|分享)能?(?:对你|对您|帮到你|有所帮助)[^\n]*|"
    r"如果(?:你|您)?还有(?:任何|其他|更多|别的)?(?:问题|疑问|需要)[^\n]*随时(?:问我|告诉我|提出|交流)[^\n]*|"
    r"如有(?:任何|其他)?疑问[^\n]*欢迎随时[^\n]*|"
    r"(?:请)?相信(?:自己|明天)[，,！!]*一切都会好起来的[！!。～~\s]*|"
    r"加油[，,！!～~]*你一定可以的[！!。～~\s]*)$",
    re.I,
)


def has_pua_push(text: str) -> bool:
    """检测用户是否在鞭策/追问柴柴不要敷衍、深入重查。"""
    return bool(_PUA_TRIGGER_RE.search(str(text or "")))


def extract_vibe_intent(text: str) -> str | None:
    """从自然语言提取活跃度档位：'high' | 'medium' | 'low' | None。"""
    s = " ".join(str(text or "").strip().split())
    m = _VIBE_ADJUST_RE.match(s)
    if not m:
        return None
    tok = m.group(1).lower()
    if any(k in tok for k in ("活跃", "话多", "多聊", "热闹", "放开", "lively", "high")):
        return "high"
    if any(k in tok for k in ("安静", "少说", "话少", "高冷", "别总插嘴", "少插话", "quiet", "low")):
        return "low"
    return "medium"


_PERSONA_PICK_RE = re.compile(
    r"^(?:请|麻烦|帮我|给我|让我|我想|我要|可以|能不能|来)?"
    r"(?:(全局|所有群|本群|这个群)\s*)?"
    r"(?:(?:换|切|切换|选|挑|选择|看看|查看|列出|展示)(?:一?[个下套种])?(?:新的)?(?:人设|性格|画风|说话风格|风格)"
    r"|(?:你|柴柴)?(?:现在)?有哪些(?:人设|性格|风格)"
    r"|人设(?:列表|菜单|选项|选择器)"
    r"|(?:让我|给我)(?:选|挑)(?:一?个)?(?:要切什么|什么)?人设)[吧呀啊呢哦~～！!。?？]*$",
    re.I,
)

_PERSONA_SET_PATTERNS = (
    re.compile(
        r"^(?:请|麻烦|帮我|给我)?(?:(全局|所有群|本群|这个群)\s*)?"
        r"(?:把(?:你的)?(?:人设|性格|风格))?"
        r"(?:换回|切回|恢复(?:为|成|到)?|还原(?:为|成|到)?|换(?:成|为|到|一个|个)?|切换(?:成|为|到)?|切(?:成|为|到)?|改成|改为|变成)\s*"
        r"(?:(?:人设|性格|风格)\s*[:：]?\s*)?(.+?)(?:(?:的)?(?:人设|性格|风格|模式))?[吧呀啊哦~～！!。]*$",
        re.I,
    ),
    re.compile(
        r"^(?:(全局|所有群|本群|这个群)\s*)?(?:换人设|切人设|切换人设|人设)\s*[:：]?\s*(.+?)[吧呀啊哦~～！!。]*$",
        re.I,
    ),
)


_IMPLICIT_PERSONA_SKIP = frozenset({"默认", "小柴", "普通", "正常", "简单", "一般"})
_IMPLICIT_PERSONA_ALIASES: dict[str, tuple[str, ...]] = {
    "shiba_worker": ("牛马", "卡急马", "班味", "摸鱼"),
    "shiba_crazy": ("吗喽", "抽象", "发癫"),
    "shiba_scholar": ("说书人", "古风", "侠客", "百晓生"),
    "shiba_dongbei": ("大碴子", "东北话"),
    "shiba_taiwan": ("湾湾", "台湾腔", "台妹", "机车"),
    "shiba_guangxi": ("老表", "夹壮", "友仔", "桂柳", "南普"),
    "shiba_minnan": ("福建", "闽南语", "闽南味", "泉州", "厦门", "漳州"),
}


def _matches_known_persona(target: str, personas: list[dict] | None) -> bool:
    """无显式「人设/性格/风格」词时，仅当目标明确命中已有人设名/风格标签才放行，避免误伤普通闲聊。"""
    q = str(target or "").strip().lower()
    if len(q) < 2 or q in _IMPLICIT_PERSONA_SKIP or not personas:
        return False
    for p in personas:
        pid = str(p.get("id") or "").strip().lower()
        nm = str(p.get("name") or "").strip().lower()
        sub = str(p.get("subtitle") or "").strip().lower()
        tag = sub.split("·", 1)[0].strip() if "·" in sub else sub
        if q == pid or q == nm:
            return True
        if nm and (q in nm or (len(nm) >= 2 and nm in q)):
            return True
        if tag and len(q) >= 2 and (q == tag or q in tag):
            return True
        aliases = _IMPLICIT_PERSONA_ALIASES.get(pid, ())
        if any(q == a or a in q for a in aliases):
            return True
    return False


def extract_persona_intent(text: str, personas: list[dict] | None = None) -> dict | None:
    """识别自然聊天里的「换人设 / 选人设 / 切换成某人设」意图。

    返回:
    - {"action": "pick", "scope": "auto"|"group"|"global", "target": ""} -> 弹出人设选择按钮卡片
    - {"action": "set", "scope": "auto"|"group"|"global", "target": "..."} -> 直接切换或模糊匹配目标人设
    """
    s = " ".join(str(text or "").strip().split())
    if not s or len(s) > 48:
        return None

    def _norm_scope(raw_scope: str | None, full: str) -> str:
        tok = (raw_scope or "").strip()
        if tok in {"全局", "所有群"} or "全局" in full or "所有群" in full:
            return "global"
        if tok in {"本群", "这个群"} or "本群" in full or "这个群" in full:
            return "group"
        return "auto"

    m_pick = _PERSONA_PICK_RE.match(s)
    if m_pick:
        return {"action": "pick", "scope": _norm_scope(m_pick.group(1), s), "target": ""}

    has_explicit_kw = bool(re.search(r"人设|性格|画风|风格", s))
    if not has_explicit_kw and not personas:
        return None

    for pat in _PERSONA_SET_PATTERNS:
        m = pat.match(s)
        if not m:
            continue
        scope = _norm_scope(m.group(1), s)
        target = (m.group(2) or "").strip(" ：:，,。!！?？~～「」『』\"'“”")
        target = re.sub(r"^(?:一下|下|个|一个|成|为|到)\s*", "", target).strip()
        if not has_explicit_kw:
            if not _matches_known_persona(target, personas):
                return None
            return {"action": "set", "scope": scope, "target": target[:40]}
        if not target or target in {"其他", "别的", "另一个", "新的", "随便", "随机", "看看", "选", "选一个", "挑一个"}:
            return {"action": "pick", "scope": scope, "target": ""}
        return {"action": "set", "scope": scope, "target": target[:40]}
    return None


def mentions_bot_anywhere(text: str, bot_username: str, aliases: tuple[str, ...]) -> bool:
    """检测句子中间是否随口提到了柴柴（用于真人群友竖起耳朵接话）。"""
    low = str(text or "").lower()
    if not low or low.startswith("/"):
        return False
    if bot_username and f"@{bot_username.lower()}" in low:
        return True
    for alias in aliases:
        a = alias.strip().lower()
        if len(a) >= 2 and a in low:
            # 排除「柴火」「废柴」等常见无关词
            if a == "柴犬":
                return True
            if a == "柴柴":
                return True
            if re.search(rf"(?<![a-z0-9]){re.escape(a)}(?![a-z0-9])", low):
                return True
    return False


def polish_human_reply(text: str) -> str:
    """轻量后处理：剥离模型偶尔惯性带出的 AI 假客套开场与客服尾巴，保留原汁原味人话。"""
    src = str(text or "").strip()
    if not src:
        return ""
    out = src
    for _ in range(3):
        nxt = _AI_OPENING_FLUFF_RE.sub("", out).strip()
        if nxt == out:
            break
        out = nxt
    lines = out.splitlines()
    if len(lines) >= 2:
        last = lines[-1].strip()
        if _AI_CLOSING_LINE_RE.search(last) and len(last) <= 64:
            lines = lines[:-1]
            out = "\n".join(lines).strip()
    else:
        cleaned = _AI_CLOSING_LINE_RE.sub("", out).strip()
        if cleaned:
            out = cleaned
    return out or src
