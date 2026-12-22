"""柴柴「活人情感灵魂 2.0（Human Soul 2.0）」核心引擎：
1. 10 类细腻用户情绪感知（区分真情绪与技术报错语境，防尴尬出戏）。
2. 柴柴昼夜生物钟 + 按群动态心境状态机（随时间自然回归基线，受群聊氛围真实驱动）。
3. 6 阶人际羁绊亲密度 + 专属称呼（防滥用过滤）+ 久别重逢彩蛋 + 暖心瞬间记录。
4. 「未完牵挂（pending_care）」生活节点自动记忆与错峰自然回访核销。
5. Telegram 官方标准 Emoji Reaction 智能选择与防刷冷却节流。
6. 真人自然多气泡安全拆分（仅日常闲聊/共情拆分，代码/列表/长文绝不乱切）。

纯标准库实现，0 额外 LLM 调用开销，零私有服务依赖。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import html
import re
import threading
import time
from typing import Any
from zoneinfo import ZoneInfo


# Telegram Bot API 标准 Emoji Reaction 安全子集（全群普遍默认可用，绝不触发 REACTION_INVALID）
ALLOWED_TG_REACTIONS: frozenset[str] = frozenset(
    {
        "❤️", "🔥", "👍", "👏", "😁", "🤣", "🎉", "🤩", "😢", "😭",
        "🤗", "🙏", "🫡", "👀", "⚡", "🏆", "💯", "😴", "🤝", "😎",
        "🙈", "💘", "😱", "🤯", "🤔", "❤️‍🔥", "👌", "🥱", "😇", "😈",
    }
)


# ── 1. 6 阶羁绊亲密度定义 ────────────────────────────────────
BOND_TIERS: tuple[tuple[int, int, str, str, str], ...] = (
    (1, 0, "刚认识", "初来乍到", "礼貌熟络、自然亲切，不硬套近乎也不过度越界"),
    (2, 20, "混了个脸熟", "眼熟朋友", "放松自然、可以顺手接梗开小玩笑"),
    (3, 70, "群里熟人", "常聊老友", "熟稔接地气、懂对方说话节奏，吐槽接梗很顺手"),
    (4, 180, "铁哥们", "靠谱搭档", "非常熟络，护短、互损、走心安慰都完全放得开"),
    (5, 400, "过命铁瓷", "默契死党", "像认识很多年的老铁，一眼看穿 TA 的小情绪，直接贴心接住"),
    (6, 700, "灵魂挚友", "心尖老伙计", "毫无隔阂的挚友感，无需客套，默契和偏爱都藏在自然细节里"),
)


def get_bond_tier(affinity: int) -> dict[str, Any]:
    val = max(0, int(affinity or 0))
    cur = BOND_TIERS[0]
    nxt_threshold: int | None = None
    for idx, item in enumerate(BOND_TIERS):
        if val >= item[1]:
            cur = item
            nxt_threshold = BOND_TIERS[idx + 1][1] if idx + 1 < len(BOND_TIERS) else None
        else:
            break
    lv, base_score, title, badge, style_guide = cur
    if nxt_threshold is None:
        progress_pct = 100
        to_next = 0
    else:
        span = max(1, nxt_threshold - base_score)
        progress_pct = max(0, min(100, int((val - base_score) * 100 / span)))
        to_next = max(0, nxt_threshold - val)
    return {
        "level": lv,
        "title": title,
        "badge": badge,
        "affinity": val,
        "next_threshold": nxt_threshold,
        "to_next": to_next,
        "progress_pct": progress_pct,
        "style_guide": style_guide,
    }


def render_progress_bar(pct: int, width: int = 10) -> str:
    filled = max(0, min(width, round(max(0, min(100, int(pct))) * width / 100)))
    return "█" * filled + "░" * (width - filled)


# ── 2. 10 类细腻用户情绪识别 ──────────────────────────────────
@dataclass(frozen=True)
class EmotionSignal:
    kind: str                  # distressed | exhausted | frustrated | anxious | celebrating | lonely_bored | affectionate | teasing_banter | reunion | neutral
    intensity: int             # 1=轻度, 2=明显, 3=强烈
    label: str                 # 中文简标
    affinity_delta: int        # 本轮亲密度建议增量
    empathy_directive: str     # 注入 prompt 的高情商回应策略
    suggested_reaction: str    # 建议的 Telegram Emoji Reaction（可为空）
    allow_passive_reaction: bool = False
    warm_moment_hint: str = ""


_TECH_CONTEXT_RE = re.compile(
    r"(?:报错|error|exception|traceback|bug|日志|http\s*[45]\d\d|401|403|404|500|502|503|"
    r"docker|nginx|caddy|python|swift|xcode|git|npm|pip|sql|api|端口|代理|反代|播放器|"
    r"闪退|黑屏|播不出|放不出|卡顿|掉帧|字幕|刮削|解码|码率|nas|emby|jellyfin|plex|网盘)",
    re.I,
)

_DISTRESSED_RE = re.compile(
    r"(?:好难过|很难过|太难过|难受死了|好难受|真难受|破防了|直接破防|绷不住了|快哭了|哭了|想哭|"
    r"好委屈|太委屈|受委屈|心累|好心累|心态崩了|崩溃了|撑不住了|好绝望|抑郁了|好低落|心情好差|"
    r"心情很差|心情不好|糟心死了|分手了|被分手|吵架了|被裁了|裁员了|失业了|挂科了|落榜了|没考上|"
    r"面试挂了|被拒了|好受伤|讨厌自己|活着好累|呜呜呜|t_t|😭😭|💔)",
    re.I,
)

_EXHAUSTED_RE = re.compile(
    r"(?:加班到|还在加班|天天加班|通宵了|熬了个通宵|熬夜到|快熬死了|累瘫了|累死了|好累啊|真累啊|"
    r"困死了|好困啊|睁不开眼|失眠了|睡不着觉|又失眠|发烧了|烧到|感冒了|重感冒|阳了|生病了|"
    r"头疼死了|头痛死了|胃疼|拉肚子|嗓子疼|浑身酸痛|扛不住了|电量耗尽|要寄了|半条命没了)",
    re.I,
)

_FRUSTRATED_RE = re.compile(
    r"(?:气死我了|气死了|好气啊|烦死了|好烦啊|太烦了|无语死了|真无语|离谱死了|太离谱了|"
    r"踩大坑|踩坑了|坑死了|太坑了|恶心死了|吐血了|受够了|血压飙升|高血压|炸毛了|火大|"
    r"傻逼需求|甲方爸爸|改了八百遍|又回滚|白干了|气炸了|烦透了)",
    re.I,
)

_ANXIOUS_RE = re.compile(
    r"(?:好焦虑|很焦虑|焦虑死了|好紧张|紧张死了|慌死了|好慌|有点慌|心里没底|好迷茫|很迷茫|"
    r"压力山大|压力好大|怕过不了|怕挂了|怕搞砸|睡不踏实|手心出汗|怎么办啊|不知道怎么选|"
    r"明天面试|明天考试|明天答辩|明天体检|等结果好煎熬)",
    re.I,
)

_CELEBRATING_RE = re.compile(
    r"(?:拿(?:到)?\s*offer|上岸了?|通过了|考过了|拿证了?|中(?:了?大?)?奖|抽中(?:了|大奖)?|欧皇附体|出金了|"
    r"发工资了?|发薪了?|涨薪了?|升职了?|加薪了?|发奖金|年终奖|搞定了|终于搞定|成了|大功告成|"
    r"太爽了|爽翻了|好开心|超开心|开心死了|贼开心|快乐死了|脱单了|结婚了|领证了|提车了|"
    r"买房了|毕业了|放假了|终于放假|太棒了|牛逼克拉斯|yyds|芜湖起飞|🎉|🏆)",
    re.I,
)

_LONELY_BORED_RE = re.compile(
    r"(?:好无聊|无聊死了|太无聊了|好冷清|群里没人吗|都没人说话|睡不着(?:聊|陪)|深夜emo|"
    r"emo了|陪我聊(?:会儿|一会|天|聊)|有人陪我|好孤单|一个人好无聊|长草了|发呆中)",
    re.I,
)

_AFFECTIONATE_RE = re.compile(
    r"(?:摸摸头|摸摸柴|rua|抱抱|贴贴|亲亲|么么哒|爱你|喜欢你|喜欢柴柴|柴柴真棒|柴柴好棒|"
    r"柴柴真聪明|柴柴好聪明|柴柴好可爱|柴柴最可爱|柴柴太懂我|柴柴真好|好乖|乖狗狗|乖柴|"
    r"给你骨头|喂骨头|投喂|辛苦了柴柴|谢谢柴柴|多亏了柴柴|早安|早上好|晚安|好梦|睡啦|去睡了)",
    re.I,
)

_TEASING_BANTER_RE = re.compile(
    r"(?:笨狗|笨柴|傻狗|傻柴|坏柴|狗子你|小破狗|铁憨憨|人工智障|又装死|你是不是傻|"
    r"闭嘴吧狗子|欠打|欠收拾|皮痒了|烤柴犬|狗肉火锅|红烧柴犬|把你炖了|扣你骨头|不给你吃)",
    re.I,
)

_LAUGH_RE = re.compile(r"(?:哈哈哈哈|笑死我了|笑不活了|笑喷了|绷不住了|神评论|太草了|草死|🤣🤣|😂😂)")


def detect_user_emotion(
    text: str,
    *,
    is_direct: bool = False,
    gap_hours: float = 0.0,
    affinity: int = 0,
    hour_local: int = 12,
    mentions_bot: bool = False,
) -> EmotionSignal:
    """零阻塞识别群友当下真实情绪，区分生活情绪与纯技术排障语境。"""
    s = " ".join(str(text or "").strip().split())
    if not s:
        return EmotionSignal("neutral", 1, "平静", 2, "", "", False)

    is_tech_issue = bool(_TECH_CONTEXT_RE.search(s)) and len(s) >= 8

    # 1. 强烈难过 / 破防 / 委屈（即便简短也优先接住，但纯技术报错不误归为心理破防）
    if _DISTRESSED_RE.search(s) and not (is_tech_issue and not re.search(r"我|心里|心情|委屈|难过|想哭|分手|被裁", s)):
        strong = bool(re.search(r"(?:破防|崩溃|哭了|想哭|分手|被裁|绝望|撑不住|抑郁|受委屈|呜呜|😭|💔)", s))
        return EmotionSignal(
            kind="distressed",
            intensity=3 if strong else 2,
            label="低落难过",
            affinity_delta=5,
            empathy_directive=(
                "对方此刻情绪明显低落/委屈。**先稳稳接住情绪、站在 TA 这边陪着**（像靠谱老友拍拍肩膀、顺着吐槽或安静陪着），"
                "绝不讲大道理、绝不说教、绝不列「1.2.3.建议」、绝不甩「一切都会好起来的/你要调整心态」这种塑料鸡汤！"
                "字数短而暖，让 TA 觉得群里有人真心听见了。"
            ),
            suggested_reaction="🤗" if strong else "❤️",
            allow_passive_reaction=strong,
            warm_moment_hint=f"情绪低落时来聊了会儿（{s[:28]}）",
        )

    # 2. 疲惫 / 加班 / 熬夜 / 生病
    if _EXHAUSTED_RE.search(s):
        sick = bool(re.search(r"(?:发烧|烧到|感冒|生病|头疼|头痛|胃疼|拉肚子|嗓子疼|阳了)", s))
        late_night = hour_local >= 23 or hour_local <= 5
        return EmotionSignal(
            kind="exhausted",
            intensity=3 if (sick or late_night) else 2,
            label="身体不适" if sick else "疲惫劳累",
            affinity_delta=4,
            empathy_directive=(
                "对方身体不舒服，自然关心一下（多喝热水别说太油腻，用符合人设的接地气关切，叮嘱早点歇着或按时吃药），别啰嗦像说明书。"
                if sick
                else "对方很累/在加班熬夜。像真人群友一样心疼吐槽两句（比如吐槽这破班/递杯虚拟热茶），别端着架子当居委会大妈说教「熬夜伤身」。"
            ),
            suggested_reaction="🤗" if sick else ("😴" if late_night else "🙏"),
            allow_passive_reaction=(sick or late_night),
            warm_moment_hint=f"{'生病不适' if sick else '加班累瘫'}时冒了泡（{s[:26]}）",
        )

    # 3. 报喜 / 开心 / 成就达成
    if _CELEBRATING_RE.search(s):
        big_win = bool(re.search(r"(?:offer|上岸|中奖|出金|涨薪|升职|结婚|领证|提车|买房|毕业|大功告成|🎉|🏆)", s, re.I))
        return EmotionSignal(
            kind="celebrating",
            intensity=3 if big_win else 2,
            label="喜讯开心",
            affinity_delta=5,
            empathy_directive=(
                "对方正在报喜或超级开心！立刻真诚跟着欢呼起哄、接住这份喜气（比如夸一句太牛了、起哄今晚加菜/请喝奶茶），"
                "情绪价值拉满，别冷冰冰一句「恭喜你，继续努力」。"
            ),
            suggested_reaction="🎉" if big_win else "🔥",
            allow_passive_reaction=True,
            warm_moment_hint=f"分享了开心事（{s[:28]}）",
        )

    # 4. 焦虑 / 紧张 / 迷茫
    if _ANXIOUS_RE.search(s):
        return EmotionSignal(
            kind="anxious",
            intensity=2,
            label="紧张焦虑",
            affinity_delta=4,
            empathy_directive=(
                "对方有点紧张、焦虑或没底。先帮 TA 把紧绷的那根弦松下来，语气稳而接地气，给点踏实的托底和实在小定心丸，"
                "别喊空洞口号，也别一口气丢十条长篇计划把 TA 压更慌。"
            ),
            suggested_reaction="🤝",
            allow_passive_reaction=False,
            warm_moment_hint="",
        )

    # 5. 夸奖 / 贴贴 / 早安晚安（对柴柴或群里温柔互动）
    if _AFFECTIONATE_RE.search(s) and (is_direct or mentions_bot or re.search(r"早安|早上好|晚安|好梦|睡啦|柴柴|狗子|摸摸|rua|贴贴|抱抱", s)):
        is_sleep = bool(re.search(r"(?:晚安|好梦|睡啦|去睡了)", s))
        is_morning = bool(re.search(r"(?:早安|早上好)", s))
        if is_sleep:
            directive = "对方在道晚安准备睡了。简短温柔地回个晚安（顺便融进人设特色，别长篇大论把人聊清醒了）。"
            emoji = "😴" if hour_local >= 22 or hour_local <= 5 else "❤️"
        elif is_morning:
            directive = "对方在打早安招呼。自然清爽地回应早安，带点活人刚醒或准备搬砖的烟火气。"
            emoji = "👍"
        else:
            directive = "对方在夸你或跟你撒娇贴贴！顺着【当前启用人设】自然接住这份偏爱（比如得意摇尾巴、嘴硬心软害羞或反过来贴贴），别说「谢谢夸奖，我会继续努力为您服务」这种机器人台词！"
            emoji = "❤️"
        return EmotionSignal(
            kind="affectionate",
            intensity=2,
            label="温暖贴贴",
            affinity_delta=5,
            empathy_directive=directive,
            suggested_reaction=emoji,
            allow_passive_reaction=bool(is_sleep or mentions_bot or re.search(r"柴柴|狗子|贴贴|抱抱|摸摸", s)),
            warm_moment_hint=f"暖心互动（{s[:26]}）" if not (is_sleep or is_morning) else "",
        )

    # 6. 互怼 / 损柴柴 / 玩梗
    if _TEASING_BANTER_RE.search(s) and (is_direct or mentions_bot or re.search(r"柴|狗子|人工智障", s)):
        return EmotionSignal(
            kind="teasing_banter",
            intensity=2,
            label="互怼玩梗",
            affinity_delta=3,
            empathy_directive=(
                "对方在开玩笑损你/逗你玩！像熟人损友一样机灵回怼或可爱傲娇反击（融进【当前启用人设】），"
                "有来有回才有意思，千万别卑微道歉说「非常抱歉让你不满意」。"
            ),
            suggested_reaction="😈" if "炖" in s or "烤" in s or "火锅" in s else "🤣",
            allow_passive_reaction=bool(mentions_bot),
        )

    # 7. 烦躁 / 吐槽 / 踩坑生气
    if _FRUSTRATED_RE.search(s):
        return EmotionSignal(
            kind="frustrated",
            intensity=2,
            label="烦躁吐槽",
            affinity_delta=3,
            empathy_directive=(
                "对方正气头上或踩了大坑！先顺着 TA 一起吐槽两句泄泄火，再顺手给个靠谱解法或台阶，别当理中客反过来教育对方。"
            ),
            suggested_reaction="🔥" if not is_tech_issue else "🫡",
            allow_passive_reaction=False,
        )

    # 8. 无聊 / 深夜 emo / 求陪聊
    if _LONELY_BORED_RE.search(s):
        return EmotionSignal(
            kind="lonely_bored",
            intensity=2,
            label="无聊求陪" if (7 <= hour_local <= 22) else "深夜孤单",
            affinity_delta=4,
            empathy_directive=(
                "对方有点无聊或深夜孤单想找人说说话。立刻自然凑过来陪聊，顺口抛出一个轻松好玩的小话茬或接住 TA 的状态，"
                "像真朋友坐在旁边陪着刷手机一样轻松。"
            ),
            suggested_reaction="👀",
            allow_passive_reaction=False,
        )

    # 9. 久别重逢彩蛋（熟人超过 72 小时没聊，今天重新冒泡）
    if is_direct and affinity >= 20 and gap_hours >= 72.0:
        days = int(gap_hours // 24)
        return EmotionSignal(
            kind="reunion",
            intensity=2,
            label=f"久违冒泡({days}天)",
            affinity_delta=5,
            empathy_directive=(
                f"这位老熟人已经大概 {days} 天没跟你说话啦！回完正事顺嘴带一句自然的久违寒暄"
                "（例如「哟稀客呀，这几天忙啥去了」之类贴合人设的话，一笔带过别煽情）。"
            ),
            suggested_reaction="👀",
            allow_passive_reaction=False,
        )

    # 10. 爆笑消息静默点个 🤣（仅做被动表态参考，不强制改写正文策略）
    if _LAUGH_RE.search(s) and len(s) >= 6:
        return EmotionSignal(
            kind="neutral",
            intensity=2,
            label="乐呵",
            affinity_delta=2,
            empathy_directive="",
            suggested_reaction="🤣",
            allow_passive_reaction=True,
        )

    return EmotionSignal("neutral", 1, "日常", 2, "", "", False)


# ── 3. 「未完牵挂（pending_care）」生活节点提取器 ────────────────
_CARE_PATTERNS: tuple[tuple[str, re.Pattern[str], str, int], ...] = (
    (
        "interview",
        re.compile(r"(?:明天|后天|下周|这周|待会|下午|周[一二三四五六日天]|马上|准备去).{0,10}(面试|复试|终面|答辩|笔试|述职)", re.I),
        "之前提过要{kw}",
        4 * 3600,
    ),
    (
        "exam",
        re.compile(r"(?:明天|后天|下周|这周|马上|周末|准备).{0,10}(考试|考公|考研|考驾照|科目[一二三四]|考证|雅思|托福)", re.I),
        "之前提过要{kw}",
        5 * 3600,
    ),
    (
        "health",
        re.compile(r"(?:发烧了|烧到\d+|重感冒|去医院|看医生|体检|拔牙|做手术|住院|胃疼得厉害|头疼死了|阳了)", re.I),
        "之前提过身体不太舒服（{kw}）",
        4 * 3600,
    ),
    (
        "travel",
        re.compile(r"(?:明天|后天|下周|今晚|准备|要去).{0,8}(出差|坐飞机|赶高铁|搬家|去旅游|自驾游|回家过年)", re.I),
        "之前提过要{kw}",
        6 * 3600,
    ),
    (
        "deadline",
        re.compile(r"(?:今晚|明天|这周|通宵|连夜|赶着).{0,10}(上线|发版|提测|交稿|赶\s*ddl|汇报|演示|交付)", re.I),
        "之前提过在忙着{kw}",
        6 * 3600,
    ),
    (
        "milestone",
        re.compile(r"(?:明天|后天|周末|今晚|准备去).{0,8}(约会|相亲|表白|领证|提车|抢票|抢首发)", re.I),
        "之前提过要去{kw}",
        5 * 3600,
    ),
)

_CARE_SKIP_RE = re.compile(r"(?:帮我写|写个|生成|举例|假设|小说|故事|海龟汤|电影|剧里|新闻说|听说别人)", re.I)


def extract_pending_care(text: str, *, now: float | None = None) -> dict[str, Any] | None:
    """从群友日常聊天中轻量提取值得过几个小时后顺口关心一句的生活事件。"""
    s = " ".join(str(text or "").strip().split())
    if len(s) < 5 or len(s) > 180 or s.startswith("/"):
        return None
    if _CARE_SKIP_RE.search(s) or "?" in s or "？" in s:
        return None
    ts = float(now if now is not None else time.time())
    for topic_key, pat, tpl, min_delay in _CARE_PATTERNS:
        m = pat.search(s)
        if not m:
            continue
        kw = m.group(1) if m.lastindex else m.group(0)
        summary = tpl.format(kw=kw.strip())
        snippet = s[:56]
        return {
            "id": f"{topic_key}:{int(ts)}",
            "topic": topic_key,
            "summary": summary,
            "snippet": snippet,
            "created_at": ts,
            "due_after": ts + float(min_delay),
            "expires_at": ts + 7 * 86400.0,
        }
    return None


# ── 4. 专属称呼 & 羁绊/心情自然口语意图解析 ────────────────────
_PET_NAME_SET_RE = re.compile(
    r"^(?:请|麻烦)?(?:以后|今后|从现在起|以后就|平时|你可以|你就|你)?\s*"
    r"(?:(?:叫|喊|称呼)我|给我(?:起个|设个|改个)?(?:外号|昵称|称呼)(?:叫|为|成)?)\s*"
    r"[:：]?\s*[「『\"'“‘]?([^\s,，。!！?？~～「」『』\"'“”‘’]{1,16})[」』\"'”’]?"
    r"\s*(?:就行|就好了|好不好|好吗|行不行|吧|呀|啊|哦|啦|哈|~|～|!|！|。)*$",
    re.I,
)
_PET_NAME_RESET_RE = re.compile(
    r"^(?:取消|清除|删掉|忘掉|重置|恢复(?:默认)?)(?:我的)?(?:专属称呼|称呼|昵称|外号)[吧呀啊哦~～！!。]*$",
    re.I,
)
_FORBIDDEN_PET_NAME_RE = re.compile(
    r"(?:主人|主子|爸爸|爷爷|祖宗|爹|大爷|老公|老婆|老子|上帝|皇帝|陛下|皇上|管理员|群主|owner|admin|bot|/|@)",
    re.I,
)

_BOND_QUERY_RE = re.compile(
    r"^(?:看看|查下|查一下|查看)?(?:咱俩|咱们|我和你|我跟你|我们俩?)?"
    r"(?:的)?(?:亲密度|好感度|羁绊|关系(?:咋样|怎么样|好不好|到哪一步了)?|熟不熟|熟吗|有多熟)"
    r"(?:\s*(top|榜|排行|排行榜))?[呀啊呢吗吧哦~～！!。?？]*$",
    re.I,
)
_MOOD_QUERY_RE = re.compile(
    r"^(?:(?:你|柴柴)?(?:今天|现在|此刻|这会儿)?(?:心情|状态|精力)(?:怎么样|咋样|好不好|还好吗|如何)?"
    r"|(?:你|柴柴)?(?:现在|这会儿)?(?:在干嘛|在干啥|困不困|累不累|开心吗|生气了吗))[呀啊呢吗吧哦~～！!。?？]*$",
    re.I,
)


def extract_pet_name_intent(text: str) -> dict[str, str] | None:
    """识别「以后叫我阿星」「取消专属称呼」意图。"""
    s = " ".join(str(text or "").strip().split())
    if not s or len(s) > 36:
        return None
    if _PET_NAME_RESET_RE.match(s):
        return {"action": "reset", "pet_name": ""}
    m = _PET_NAME_SET_RE.match(s)
    if not m:
        return None
    cand = m.group(1).strip()
    # 过滤「叫我干嘛」「叫我起床」「叫我一下」等非设昵称日常句
    if cand in {"干嘛", "干啥", "起床", "一声", "一下", "过来", "过去", "出去", "回来", "名字", "什么", "啥", "谁", "爸爸", "妈妈"}:
        if cand != "爸爸":
            return None
    if len(cand) < 1 or len(cand) > 16:
        return None
    return {"action": "set", "pet_name": cand}


def validate_pet_name(pet_name: str, *, is_owner: bool = False) -> tuple[bool, str]:
    clean = str(pet_name or "").strip()
    if not clean or len(clean) > 16:
        return False, "称呼长度控制在 1–16 个字以内最顺口哦～"
    if any(ch in clean for ch in ("\n", "\r", "<", ">", "`", "@", "/")):
        return False, "称呼里别带特殊符号，换个干净顺口的名字吧～"
    if not is_owner and _FORBIDDEN_PET_NAME_RE.search(clean):
        return False, "嘿嘿这个称呼太犯规啦，换个正常又亲切的小名或花名吧～"
    return True, clean


def extract_bond_or_mood_intent(text: str) -> str | None:
    """识别自然聊天里的查羁绊（'bond' / 'bond_top'）或查心情（'mood'）。"""
    s = " ".join(str(text or "").strip().split())
    if not s or len(s) > 30:
        return None
    mb = _BOND_QUERY_RE.match(s)
    if mb:
        return "bond_top" if mb.group(1) else "bond"
    if _MOOD_QUERY_RE.match(s):
        return "mood"
    return None


# ── 5. 昼夜生物钟与按群动态心境状态机 ─────────────────────────
_WEEKDAY_CN = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

_MOOD_META: dict[str, tuple[str, str, str]] = {
    "sunny": ("☀️", "元气晴朗", "状态在线、轻快热络，接梗和聊天都很带劲"),
    "cozy": ("🌤️", "松弛暖和", "窝在群里舒舒服服听大家唠嗑，松弛又接地气"),
    "hype": ("🔥", "兴致高涨", "被群里的好消息或热闹气氛点燃，精神头十足"),
    "playful": ("😜", "爱逗爱玩", "有点皮、机灵嘴快，特别喜欢接梗抖机灵"),
    "soft": ("🫧", "温柔陪伴", "心很软、声调放轻，想好好接住大家的情绪"),
    "sulky": ("😤", "小傲娇炸毛", "刚被人逗/损了一下，带着一点可爱小脾气但一哄就好"),
    "sleepy": ("🌙", "夜深犯困", "眯着眼陪夜猫子轻声聊，安静贴心不吵闹"),
}


def get_circadian_state(now: float | None = None, tz_name: str = "Asia/Shanghai") -> dict[str, Any]:
    """根据当前本地时间与星期几生成柴柴的活人昼夜生物钟状态。"""
    try:
        tz = ZoneInfo(tz_name or "Asia/Shanghai")
    except Exception:
        tz = ZoneInfo("Asia/Shanghai")
    dt = datetime.fromtimestamp(float(now if now is not None else time.time()), tz)
    h = dt.hour
    wd = dt.weekday()  # 0=Mon .. 6=Sun
    wd_cn = _WEEKDAY_CN[wd]
    is_weekend = wd >= 5

    if 0 <= h <= 5:
        slot = "late_night"
        label = "深夜轻声陪伴档"
        vibe = "夜深人静，说话放轻放软、简短贴心，像陪熬夜老友小声唠嗑，别一惊一乍"
        base_energy, base_valence = 0.28, 0.05
    elif 6 <= h <= 8:
        slot = "early_morning"
        label = "清晨刚醒档"
        vibe = "刚睡醒伸懒腰的清爽劲儿" + ("，周末多赖会床" if is_weekend else "，带着点早起开工的同病相怜")
        base_energy, base_valence = 0.52, 0.22
    elif 9 <= h <= 11:
        if h == 11 and dt.minute >= 30:
            slot = "lunch"
            label = "干饭午休档"
            vibe = "到饭点了，脑子里飘着午饭香气，聊天带着轻松干饭人烟火气"
            base_energy, base_valence = 0.65, 0.30
        else:
            slot = "morning"
            label = "周末早间松弛档" if is_weekend else ("周一开工带班味" if wd == 0 else "上午摸鱼起步档")
            vibe = (
                "周末睡到自然醒，整只柴都很松弛"
                if is_weekend
                else ("周一上午自带一丝打工人班味共鸣，跟群友同频摸鱼" if wd == 0 else "上午精神不错，边干活边看群摸鱼")
            )
            base_energy, base_valence = 0.62, (0.35 if is_weekend else (0.05 if wd == 0 else 0.22))
    elif 12 <= h <= 13:
        slot = "lunch"
        label = "干饭午休档"
        vibe = "午饭加午休时间，懒洋洋趴在桌边刷群，松弛好聊"
        base_energy, base_valence = 0.54, 0.28
    elif 14 <= h <= 17:
        if wd == 4 and h >= 15:
            slot = "friday_eve"
            label = "周五下班倒计时"
            vibe = "周五下午自带放假前的小雀跃，整只狗都在倒数下班"
            base_energy, base_valence = 0.80, 0.55
        else:
            slot = "afternoon"
            label = "周末午后慵懒档" if is_weekend else "午后犯困摸鱼档"
            vibe = "下午最适合晒太阳和顺手摸鱼接梗，别一本正经端着"
            base_energy, base_valence = 0.58, 0.24
    elif 18 <= h <= 19:
        slot = "evening"
        label = "下班晚饭烟火档"
        vibe = "下班松一口气、觅食干饭的时间点，气氛轻松有烟火气"
        base_energy, base_valence = 0.68, 0.36
    else:
        slot = "night_prime"
        label = "晚间冲浪黄金档"
        vibe = "晚上大家最放松的黄金水群时段，看片听歌吃瓜聊天都在最佳状态"
        base_energy, base_valence = 0.74, 0.38

    return {
        "hour": h,
        "minute": dt.minute,
        "time_str": dt.strftime("%H:%M"),
        "weekday": wd,
        "weekday_cn": wd_cn,
        "is_weekend": is_weekend,
        "slot": slot,
        "label": label,
        "vibe": vibe,
        "base_energy": base_energy,
        "base_valence": base_valence,
    }


# ── 6. 真人多气泡安全拆分器 ────────────────────────────────────
_MULTI_BUBBLE_FORBIDDEN_RE = re.compile(
    r"(?:```|<pre>|<blockquote>|^\s*(?:\d+[.、]|[-*•])\s+)",
    re.M,
)


def strip_bubble_markers(text: str) -> str:
    """将模型输出的显式分泡标记 `||` 清理回正常换行，用于入库记录或不拆泡场景。"""
    s = str(text or "")
    if "||" not in s:
        return s.strip()
    parts = [p.strip() for p in re.split(r"\s*\|\|\s*", s) if p.strip()]
    return "\n".join(parts)


def split_human_bubbles(
    text: str,
    *,
    enabled: bool = True,
    allow_split: bool = True,
    max_bubbles: int = 3,
) -> list[str]:
    """将日常闲聊/共情回复安全拆成 1–3 条真人短气泡。

    - 技术长文、代码块、列表、卡片、引用块、链接过多的内容坚决不拆；
    - 无论是否拆分，都会确保清除任何残留的 `||` 分隔符。
    """
    raw = str(text or "").strip()
    if not raw:
        return []
    cap = max(1, min(3, int(max_bubbles or 3)))

    if not enabled or not allow_split or cap <= 1:
        cleaned = strip_bubble_markers(raw)
        return [cleaned] if cleaned else []

    if _MULTI_BUBBLE_FORBIDDEN_RE.search(raw):
        cleaned = strip_bubble_markers(raw)
        return [cleaned] if cleaned else []

    if len(re.findall(r"https?://", raw)) >= 2:
        cleaned = strip_bubble_markers(raw)
        return [cleaned] if cleaned else []

    # 1. 优先响应模型主动输出的 `||` 自然分泡
    if "||" in raw:
        parts = [p.strip() for p in re.split(r"\s*\|\|\s*", raw) if p.strip()]
        if 2 <= len(parts) <= cap and sum(len(p) for p in parts) <= 320 and all(len(p) <= 150 for p in parts):
            return parts
        if len(parts) > cap and sum(len(p) for p in parts) <= 360:
            merged = parts[: cap - 1] + ["\n".join(parts[cap - 1 :])]
            return [m.strip() for m in merged if m.strip()]
        return ["\n".join(parts)]

    # 2. 次选：模型自然写出了 2 段简短空行分段（像真人敲了两次回车发两句），自动拆分
    if len(raw) <= 220 and "\n\n" in raw:
        paras = [p.strip() for p in re.split(r"\n{2,}", raw) if p.strip()]
        if 2 <= len(paras) <= 2 and all(4 <= len(p) <= 110 and "\n" not in p for p in paras):
            return paras

    return [raw]


def estimate_typing_delay(bubble_text: str) -> float:
    """估算真人敲下一条短气泡的自然停顿秒数（0.35s – 1.15s，不拖慢体验）。"""
    n = len(str(bubble_text or "").strip())
    return round(max(0.35, min(1.15, 0.28 + n * 0.015)), 2)


# ── 7. 核心编排引擎 ChaiChaiSoulEngine ─────────────────────────
class ChaiChaiSoulEngine:
    """柴柴活人情感与羁绊引擎（线程安全，持内存心境状态机 + SQLite 关系存储）。"""

    def __init__(self, storage: Any, *, timezone: str = "Asia/Shanghai"):
        self.storage = storage
        self.tz_name = str(timezone or "Asia/Shanghai").strip() or "Asia/Shanghai"
        self._lock = threading.Lock()
        # chat_id -> {"valence": float, "energy": float, "mood": str, "reason": str, "updated_at": float, "burst_ts": list[float]}
        self._chat_moods: dict[int, dict[str, Any]] = {}
        self._reaction_chat_cd: dict[int, float] = {}
        self._reaction_user_cd: dict[tuple[int, int], float] = {}

    def set_timezone(self, tz_name: str) -> None:
        self.tz_name = str(tz_name or "Asia/Shanghai").strip() or "Asia/Shanghai"

    def circadian(self, now: float | None = None) -> dict[str, Any]:
        return get_circadian_state(now=now, tz_name=self.tz_name)

    def _derive_mood_key(self, valence: float, energy: float, slot: str, *, soft_hint: bool = False, sulky_hint: bool = False) -> str:
        if sulky_hint and valence < 0.15:
            return "sulky"
        if soft_hint:
            return "soft"
        if slot == "late_night" and energy < 0.55:
            return "sleepy"
        if valence >= 0.48 and energy >= 0.68:
            return "hype"
        if valence >= 0.28 and energy >= 0.56:
            return "sunny"
        if valence <= -0.20:
            return "soft"
        if energy >= 0.62:
            return "playful"
        return "cozy"

    def get_chat_mood(self, chat_id: int, *, now: float | None = None) -> dict[str, Any]:
        """获取指定群当前经时间衰减回归后的实时心境状态。"""
        ts = float(now if now is not None else time.time())
        circ = self.circadian(ts)
        cid = int(chat_id)
        with self._lock:
            st = self._chat_moods.get(cid)
            if not st:
                mk = self._derive_mood_key(circ["base_valence"], circ["base_energy"], circ["slot"])
                emoji, name, desc = _MOOD_META[mk]
                return {
                    "chat_id": cid,
                    "mood": mk,
                    "emoji": emoji,
                    "label": name,
                    "desc": desc,
                    "valence": round(circ["base_valence"], 2),
                    "energy": round(circ["base_energy"], 2),
                    "reason": circ["label"],
                    "circadian": circ,
                }
            dt_min = max(0.0, (ts - float(st.get("updated_at") or ts)) / 60.0)
            # 35 分钟半衰期向当前昼夜基线平滑回落，不会永远锁死
            decay = 0.5 ** (dt_min / 35.0)
            val = circ["base_valence"] + (float(st.get("valence", 0.2)) - circ["base_valence"]) * decay
            eng = circ["base_energy"] + (float(st.get("energy", 0.55)) - circ["base_energy"]) * decay
            soft_hint = bool(st.get("soft_hint")) and dt_min < 25.0
            sulky_hint = bool(st.get("sulky_hint")) and dt_min < 15.0
            mk = self._derive_mood_key(val, eng, circ["slot"], soft_hint=soft_hint, sulky_hint=sulky_hint)
            emoji, name, desc = _MOOD_META[mk]
            return {
                "chat_id": cid,
                "mood": mk,
                "emoji": emoji,
                "label": name,
                "desc": desc,
                "valence": round(val, 2),
                "energy": round(eng, 2),
                "reason": str(st.get("reason") or circ["label"]) if dt_min < 45.0 else circ["label"],
                "circadian": circ,
            }

    def list_active_moods(self, *, now: float | None = None, limit: int = 12) -> list[dict[str, Any]]:
        ts = float(now if now is not None else time.time())
        with self._lock:
            cids = sorted(
                self._chat_moods.keys(),
                key=lambda k: float(self._chat_moods[k].get("updated_at") or 0.0),
                reverse=True,
            )[: max(1, int(limit))]
        return [self.get_chat_mood(cid, now=ts) for cid in cids]

    def observe_message(
        self,
        *,
        chat_id: int,
        user_id: int,
        user_name: str,
        username: str = "",
        text: str,
        mentions_bot: bool = False,
        now: float | None = None,
    ) -> EmotionSignal:
        """静默观察群内每条真实消息：更新柴柴动态心境 + 顺手记住未完牵挂事项。"""
        ts = float(now if now is not None else time.time())
        circ = self.circadian(ts)
        sig = detect_user_emotion(text, is_direct=False, hour_local=circ["hour"], mentions_bot=mentions_bot)

        # 1. 更新本群心境状态机
        cid = int(chat_id)
        cur = self.get_chat_mood(cid, now=ts)
        val = float(cur["valence"])
        eng = float(cur["energy"])
        soft_hint = False
        sulky_hint = False
        reason = str(cur["reason"])

        if sig.kind == "celebrating":
            val = min(1.0, val + 0.34)
            eng = min(1.0, eng + 0.22)
            reason = f"被 {user_name[:12]} 的好消息开心到了"
        elif sig.kind == "affectionate":
            val = min(1.0, val + 0.28)
            eng = min(1.0, eng + 0.10)
            reason = f"被 {user_name[:12]} 暖到了"
        elif sig.kind in {"distressed", "exhausted", "anxious"}:
            val = max(-0.6, val - 0.18)
            eng = max(0.25, eng - 0.06)
            soft_hint = True
            reason = f"在挂念着 {user_name[:12]} 的状态"
        elif sig.kind == "teasing_banter" and mentions_bot:
            val = max(-0.4, val - 0.14)
            eng = min(1.0, eng + 0.16)
            sulky_hint = True
            reason = f"刚被 {user_name[:12]} 嘴欠逗了一下"
        elif sig.kind == "frustrated":
            eng = min(1.0, eng + 0.08)
            reason = f"跟着 {user_name[:12]} 一起吐槽"

        with self._lock:
            prev = self._chat_moods.get(cid) or {}
            burst = [t for t in (prev.get("burst_ts") or []) if ts - t <= 90.0]
            burst.append(ts)
            if len(burst) >= 6:
                eng = min(1.0, eng + 0.14)
                if sig.kind == "neutral":
                    reason = "群里正聊得热火朝天"
            self._chat_moods[cid] = {
                "valence": val,
                "energy": eng,
                "soft_hint": soft_hint,
                "sulky_hint": sulky_hint,
                "reason": reason,
                "updated_at": ts,
                "burst_ts": burst[-16:],
            }

        # 2. 顺手捕捉群友提到的近期生活牵挂（0 阻塞）
        if user_id and hasattr(self.storage, "add_relationship_pending_care"):
            care = extract_pending_care(text, now=ts)
            if care:
                try:
                    self.storage.add_relationship_pending_care(
                        chat_id=cid,
                        user_id=int(user_id),
                        user_name=user_name,
                        username=username,
                        care_item=care,
                        now=ts,
                    )
                except Exception:
                    pass
        return sig

    def can_send_reaction(
        self,
        *,
        chat_id: int,
        user_id: int,
        cooldown_sec: int = 45,
        user_cooldown_sec: int = 90,
        now: float | None = None,
    ) -> bool:
        ts = float(now if now is not None else time.time())
        cid = int(chat_id)
        uid = int(user_id)
        cd_chat = max(5, int(cooldown_sec or 45))
        cd_user = max(10, int(user_cooldown_sec or 90))
        with self._lock:
            if ts - self._reaction_chat_cd.get(cid, 0.0) < cd_chat:
                return False
            if uid and ts - self._reaction_user_cd.get((cid, uid), 0.0) < cd_user:
                return False
        return True

    def mark_reaction_sent(self, *, chat_id: int, user_id: int, now: float | None = None) -> None:
        ts = float(now if now is not None else time.time())
        with self._lock:
            self._reaction_chat_cd[int(chat_id)] = ts
            if user_id:
                self._reaction_user_cd[(int(chat_id), int(user_id))] = ts

    def pick_reaction_emoji(
        self,
        signal: EmotionSignal,
        *,
        hint_emoji: str = "",
        persona_id: str = "",
    ) -> str:
        """挑出最贴切的单个 Telegram 标准 Emoji Reaction（严格白名单校验）。"""
        cand = str(hint_emoji or "").strip()
        if cand in ALLOWED_TG_REACTIONS:
            return cand
        base = str(signal.suggested_reaction or "").strip()
        if base in ALLOWED_TG_REACTIONS:
            if persona_id in {"shiba_dongbei", "shiba_guangxi", "shiba_uncle"} and base == "❤️" and signal.kind == "celebrating":
                return "🔥"
            if persona_id in {"shiba_tsundere", "shiba_taiwan"} and signal.kind == "teasing_banter":
                return "😈"
            return base
        return ""

    def prepare_reply_soul(
        self,
        *,
        chat_id: int,
        user_id: int,
        user_name: str,
        username: str = "",
        query: str,
        mode: str = "direct",
        is_owner: bool = False,
        multi_bubble_enabled: bool = True,
        allow_bubble_hint: bool = True,
        now: float | None = None,
    ) -> dict[str, Any]:
        """在调用 LLM 回复前组装全套情感、生物钟、羁绊与牵挂上下文（零额外 API 请求）。"""
        ts = float(now if now is not None else time.time())
        circ = self.circadian(ts)
        mood = self.get_chat_mood(chat_id, now=ts)

        rel = self.storage.get_relationship(chat_id, user_id) if (user_id and hasattr(self.storage, "get_relationship")) else None
        global_rel = (
            self.storage.get_user_relationship_summary(user_id)
            if (user_id and hasattr(self.storage, "get_user_relationship_summary"))
            else {}
        )
        total_affinity = max(int((rel or {}).get("affinity") or 0), int(global_rel.get("total_affinity") or 0))
        pet_name = str((rel or {}).get("pet_name") or global_rel.get("pet_name") or "").strip()
        streak_days = max(int((rel or {}).get("streak_days") or 0), int(global_rel.get("max_streak") or 0))
        last_at = float((rel or {}).get("last_interaction_at") or global_rel.get("last_interaction_at") or 0.0)
        gap_hours = ((ts - last_at) / 3600.0) if last_at > 0 else 0.0

        sig = detect_user_emotion(
            query,
            is_direct=(mode in {"direct", "followup"}),
            gap_hours=gap_hours,
            affinity=total_affinity,
            hour_local=circ["hour"],
            mentions_bot=(mode == "direct"),
        )
        tier = get_bond_tier(total_affinity)

        # 检查是否有上次情绪回响（24h 内对方曾低落/疲惫）
        prev_mood = str((rel or {}).get("last_user_mood") or "")
        prev_mood_at = float((rel or {}).get("last_mood_at") or 0.0)
        prev_mood_echo = ""
        if prev_mood in {"distressed", "exhausted", "anxious"} and prev_mood_at > 0 and 1800 <= (ts - prev_mood_at) <= 24 * 3600:
            mood_cn = {"distressed": "情绪有点低落", "exhausted": "累坏/不太舒服", "anxious": "有点焦虑紧张"}.get(prev_mood, "")
            if mood_cn and sig.kind == "neutral":
                prev_mood_echo = f"对方前几个小时还{mood_cn}，如果气氛合适，可以极自然地顺口带一句关心（不生硬）。"

        # 检查已到回访窗口的未完牵挂（pending_care）
        raw_cares = list((rel or {}).get("pending_care") or []) + list(global_rel.get("pending_care") or [])
        seen_cid: set[str] = set()
        due_cares: list[dict[str, Any]] = []
        for item in raw_cares:
            if not isinstance(item, dict):
                continue
            cid_k = str(item.get("id") or item.get("summary") or "")
            if not cid_k or cid_k in seen_cid:
                continue
            seen_cid.add(cid_k)
            due_after = float(item.get("due_after") or 0.0)
            exp_at = float(item.get("expires_at") or 0.0)
            if due_after <= ts and (exp_at <= 0 or exp_at >= ts):
                due_cares.append(item)
        due_cares = due_cares[:2]

        warm_moments = list((rel or {}).get("warm_moments") or [])[-2:]

        # 拼装高密度、零废话的活人灵魂提示块
        lines = [
            "【柴柴此刻活人状态与情感连结（内化表达，绝不朗读系统数值）】",
            f"- 此刻时间与生物钟：{circ['weekday_cn']} {circ['time_str']}（{circ['label']}）· {circ['vibe']}",
            f"- 柴柴此刻心境：{mood['emoji']} {mood['label']}（{mood['reason']}）· {mood['desc']}",
        ]
        if user_id:
            rel_line = f"- 与当前对话者的熟络度：Lv.{tier['level']}「{tier['title']}」（{tier['style_guide']}）"
            if streak_days >= 2:
                rel_line += f"，已连续互动 {streak_days} 天"
            if pet_name:
                rel_line += f"；TA 喜欢你叫 TA「{pet_name}」（回复时优先自然这么称呼，无需重复叫原名）"
            lines.append(rel_line)
        if prev_mood_echo:
            lines.append(f"- 上次情绪回响：{prev_mood_echo}")
        if due_cares:
            care_txt = "；".join(str(c.get("summary") or "") for c in due_cares if c.get("summary"))
            if care_txt:
                lines.append(
                    f"- 你记得 TA 的未完牵挂：{care_txt}。回复完当前话茬后，如果语境不违和，可以极自然地顺口问候一句进展（像真老友记挂着，别像查户口）。"
                )
        if warm_moments:
            wm_txt = " / ".join(str(w.get("note") or "") for w in warm_moments if isinstance(w, dict) and w.get("note"))
            if wm_txt:
                lines.append(f"- 共同记忆片段：{wm_txt}")
        if sig.empathy_directive:
            lines.append(f"- 本轮情绪直觉（{sig.label}）：{sig.empathy_directive}")
        lines.append(
            "- 情感融合铁律：上述温度、记挂与心境必须**完全融进【当前启用人设】的性格与方言口癖里表达**，"
            "严禁退回塑料心理咨询师腔（「我非常理解你的感受」「一切都会好起来的」）。"
        )
        if multi_bubble_enabled and allow_bubble_hint:
            lines.append(
                "- 真人聊天节奏（可选）：如果这轮是日常闲聊、接梗或情绪安慰且一句话说完太像段子手，可以用 `||` 把回复自然分成 2 条简短连发气泡"
                "（例如先接情绪再补一句，像真人连续敲回车）；若是在解答正经问题或给步骤，直接一条发完不要用 `||`。"
            )

        return {
            "signal": sig,
            "circadian": circ,
            "mood": mood,
            "tier": tier,
            "pet_name": pet_name,
            "due_cares": due_cares,
            "gap_hours": gap_hours,
            "prompt_block": "\n".join(lines),
        }

    def commit_reply_soul(
        self,
        *,
        chat_id: int,
        user_id: int,
        user_name: str,
        username: str = "",
        soul_ctx: dict[str, Any],
        now: float | None = None,
    ) -> dict[str, Any] | None:
        """回复成功后落盘更新亲密度、上次情绪、暖心瞬间并核销已触发的未完牵挂。"""
        if not user_id or not hasattr(self.storage, "touch_relationship"):
            return None
        ts = float(now if now is not None else time.time())
        sig: EmotionSignal = soul_ctx["signal"]
        due_cares = list(soul_ctx.get("due_cares") or [])
        consumed_ids = [str(c.get("id") or "") for c in due_cares if c.get("id")]
        return self.storage.touch_relationship(
            chat_id=int(chat_id),
            user_id=int(user_id),
            user_name=user_name,
            username=username,
            affinity_delta=sig.affinity_delta,
            user_mood=sig.kind,
            warm_moment=sig.warm_moment_hint,
            consume_care_ids=consumed_ids,
            now=ts,
        )

    def render_bond_card_html(
        self,
        *,
        chat_id: int,
        user_id: int,
        user_name: str,
        persona_name: str = "",
        now: float | None = None,
    ) -> str:
        rel = self.storage.get_relationship(chat_id, user_id) if hasattr(self.storage, "get_relationship") else None
        summary = self.storage.get_user_relationship_summary(user_id) if hasattr(self.storage, "get_user_relationship_summary") else {}
        total_aff = max(int((rel or {}).get("affinity") or 0), int(summary.get("total_affinity") or 0))
        chat_aff = int((rel or {}).get("affinity") or 0)
        tier = get_bond_tier(total_aff)
        pet_name = str((rel or {}).get("pet_name") or summary.get("pet_name") or "").strip()
        streak = max(int((rel or {}).get("streak_days") or 0), int(summary.get("max_streak") or 0))
        cnt = max(int((rel or {}).get("interactions_count") or 0), int(summary.get("total_interactions") or 0))
        cares = list((rel or {}).get("pending_care") or summary.get("pending_care") or [])
        moments = list((rel or {}).get("warm_moments") or [])[-3:]
        bar = render_progress_bar(tier["progress_pct"], width=10)
        next_txt = (
            f"距下一阶还差 <b>{tier['to_next']}</b> 点"
            if tier["next_threshold"] is not None
            else "已满阶 · 柴柴最铁的老伙计！"
        )
        disp = html.escape(pet_name or user_name or "群友")
        ptag = f" · <code>{html.escape(persona_name)}</code>" if persona_name else ""
        lines = [
            f"<b>🐾 {disp} × 柴柴的羁绊档案</b>{ptag}",
            "<blockquote>"
            f"当前关系：<b>Lv.{tier['level']} {html.escape(tier['title'])}</b>（<code>{html.escape(tier['badge'])}</code>）\n"
            f"亲密度：<b>{total_aff}</b> 点  <code>{bar}</code> {tier['progress_pct']}%\n"
            f"{next_txt}\n"
            f"累计深聊：<b>{cnt}</b> 次 · 连续互动：<b>{streak}</b> 天"
            + (f" · 本群贡献：{chat_aff} 点" if int(chat_id) < 0 and total_aff != chat_aff else "")
            + (f"\n专属称呼：<b>{html.escape(pet_name)}</b>" if pet_name else "\n专属称呼：<i>未设置（喊「柴柴以后叫我XX」即可定）</i>")
            + "</blockquote>",
        ]
        if cares:
            care_lines = "\n".join(f"• {html.escape(str(c.get('summary') or ''))}" for c in cares[:3])
            lines.append(f"<b>柴柴记在心上的牵挂</b>\n<blockquote>{care_lines}</blockquote>")
        if moments:
            m_lines = "\n".join(
                f"• <code>{html.escape(str(m.get('day') or ''))}</code> {html.escape(str(m.get('note') or ''))}"
                for m in moments
            )
            lines.append(f"<b>最近的暖心瞬间</b>\n<blockquote>{m_lines}</blockquote>")
        lines.append("<i>平时多聊天、分享日常、互怼玩梗都会自然升温；发 <code>/ccbond top</code> 可看本群亲密榜</i>")
        return "\n\n".join(lines)

    def render_bond_rank_html(self, *, chat_id: int, chat_title: str = "") -> str:
        rows = (
            self.storage.list_top_relationships(chat_id=(chat_id if int(chat_id) < 0 else None), limit=10)
            if hasattr(self.storage, "list_top_relationships")
            else []
        )
        scope = html.escape(chat_title or "本群") if int(chat_id) < 0 else "全站"
        if not rows:
            return f"<b>🐾 {scope}亲密度羁绊榜</b>\n\n<blockquote>大家刚和柴柴混脸熟，还没攒出榜单呢～平时多喊我聊聊天，亲密度马上就蹭蹭涨！</blockquote>"
        medals = ("🥇", "🥈", "🥉")
        body_lines = []
        for idx, r in enumerate(rows, 1):
            m = medals[idx - 1] if idx <= 3 else f"<code>{idx:02d}</code>"
            aff = int(r.get("affinity") or 0)
            tier = get_bond_tier(aff)
            nm = html.escape(str(r.get("pet_name") or r.get("user_name") or f"用户{r.get('user_id')}"))
            body_lines.append(
                f"{m} <b>{nm}</b> · Lv.{tier['level']} {html.escape(tier['title'])} · <code>{aff}</code> 点"
                + (f"（连聊 {int(r.get('streak_days') or 0)} 天）" if int(r.get("streak_days") or 0) >= 2 else "")
            )
        return (
            f"<b>🐾 {scope}亲密度羁绊榜</b>\n\n"
            f"<blockquote>" + "\n".join(body_lines) + "</blockquote>\n\n"
            "<i>发 <code>/ccbond</code> 查看你的专属羁绊档案与柴柴记下的牵挂</i>"
        )

    def render_mood_card_html(self, *, chat_id: int, persona_name: str = "", now: float | None = None) -> str:
        st = self.get_chat_mood(chat_id, now=now)
        circ = st["circadian"]
        val_pct = int(round((float(st["valence"]) + 1.0) * 50.0))
        eng_pct = int(round(float(st["energy"]) * 100.0))
        ptag = f" · <code>{html.escape(persona_name)}</code>" if persona_name else ""
        return (
            f"<b>{st['emoji']} 柴柴此刻状态</b>{ptag}\n\n"
            "<blockquote>"
            f"生物钟：<b>{circ['weekday_cn']} {circ['time_str']}</b> · {html.escape(circ['label'])}\n"
            f"当前心境：<b>{html.escape(st['label'])}</b>（{html.escape(st['reason'])}）\n"
            f"愉悦度：<code>{render_progress_bar(val_pct, 10)}</code> {val_pct}%\n"
            f"精力值：<code>{render_progress_bar(eng_pct, 10)}</code> {eng_pct}%\n"
            f"状态写照：<i>{html.escape(st['desc'])}；{html.escape(circ['vibe'])}</i>"
            "</blockquote>\n\n"
            "<i>柴柴的心情会随昼夜作息和群里的喜怒哀乐自然波动～</i>"
        )
