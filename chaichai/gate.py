"""克制触发门控（防刷屏核心）：区分必答、@主人延时暖场、明确求助与静默忽略。"""
from __future__ import annotations

from dataclasses import dataclass
import re
import threading
import time

from .cn_regions import _GENERIC_FULL_NAMES, find_cn_region_in_text, resolve_cn_region
from .config import Config
from .human_soul import extract_vibe_intent, mentions_bot_anywhere
from .image_gen import DRAW_CMD_RE
from .skill_learner import extract_natural_teach_intent, extract_unlearn_intent, is_list_skills_intent

SONG_CMD_RE = re.compile(
    r"^(?:/cc(?:song|music|play)(?:@[a-zA-Z0-9_]+)?\s+|/?(?:点歌|来首歌|放首歌|听歌|播首歌|点一首歌)(?:[!！])?[\s:：]+)(.+)$",
    re.I | re.S,
)
_SONG_COMPACT_RE = re.compile(
    r"^/?(?:点歌|来首歌|放首歌|播首歌|点一首歌)([!！])?([^\s:：].*)$",
    re.I,
)
_SONG_COMPACT_STOP_RE = re.compile(
    r"^(?:吗|呢|啊|呀|吧|了|的|怎么|如何|为啥|为什么|功能|插件|失败|报错|不行|没反应|没用|不了|不能|可以|支持|好用|好不好|有没有|在哪|哪里|软件|音源|接口|冷却|规则|设置|记录|列表|历史|上限|超时|太慢|卡顿|一直|问题|bug|办法|直接听)",
    re.I,
)
SONG_INSTANT_RE = re.compile(r"^/?(?:点歌|来首歌)[!！][\s:：]*", re.I)


def extract_song_query(text: str) -> tuple[str, bool] | None:
    return None
DAILY_CMD_RE = re.compile(r"^(?!x)x$")
ASK_CMD_RE = re.compile(r"^/ccask(?:@[a-zA-Z0-9_]+)?\s+(.+)$", re.I | re.S)
STATS_NATURAL_RE = re.compile(
    r"^/?(?:今日统计|今天统计|群聊统计|群统计|今日数据|今天数据|今日龙王|龙王榜|水群榜|今日水群榜|群聊排行|今日排行)$",
    re.I,
)
PROGRESS_NATURAL_RE = re.compile(r"^(?!x)x$")
MOVIE_SEARCH_NATURAL_RE = re.compile(r"^(?!x)x$")
MOVIE_PICK_NATURAL_RE = re.compile(r"^(?!x)x$")
TRENDING_NATURAL_RE = re.compile(r"^(?!x)x$")
CHECKIN_NATURAL_RE = re.compile(r"^/?(?:签到|每日签到|今日运势|观影运势|柴柴签到|抽签)$", re.I)
RANK_NATURAL_RE = re.compile(r"^/?(?:积分榜|骨头榜|签到榜|柴柴榜|群积分榜)$", re.I)
GUESS_NATURAL_RE = re.compile(r"^(?!x)x$")
TURTLE_SOUP_NATURAL_RE = re.compile(
    r"^/?(?:(?:来|开|玩|喝|整|搞|出)?(?:一?[碗局道个])?)?"
    r"(?:(清汤|日常|经典|搞笑|悬疑|本格|推理|侦探|温情|治愈|感人|微恐|红汤|恐怖|脑洞|科幻|变格|影迷|电影|入门|简单|烧脑|中等|硬核|困难)\s*(?:的)?\s*)?"
    r"海龟汤"
    r"(?:[\s:：]+([^\n?？]{1,28})|(题库|分类|总览|提示|进度|揭晓|放弃|[#＃]\d+))?$",
    re.I,
)
_TURTLE_SOUP_NON_PLAY_RE = re.compile(
    r"^(?:是什么|是啥|怎么玩|好玩吗|好玩不|啥意思|有什么|有几道|规则|教程|百科|解释|来源|出处)",
    re.I,
)


def extract_natural_turtle_soup_arg(text: str) -> str | None:
    """识别自然语言海龟汤开局/查题库请求，返回规范化参数（空串表示随机开局），不匹配返回 None。"""
    clean = " ".join(str(text or "").strip().split())
    if not clean or len(clean) > 36 or "?" in clean or "？" in clean:
        return None
    m = TURTLE_SOUP_NATURAL_RE.match(clean)
    if not m:
        return None
    pre_mod = str(m.group(1) or "").strip()
    tail = str(m.group(2) or m.group(3) or "").strip()
    if tail and _TURTLE_SOUP_NON_PLAY_RE.match(tail):
        return None
    if not pre_mod and not tail:
        return ""
    if pre_mod and tail:
        return f"{pre_mod} {tail}".strip()
    return pre_mod or tail


_SOUP_SETTLE_NATURAL_RES = (
    # 例：给希腊奶结算海龟汤 / 帮 @yywyaooGL 补发海龟汤奖励 20 / 给他结算一下海龟汤骨头
    re.compile(
        r"^(?:请|快|麻烦)?(?:给|帮|替)\s*([^\s,，。!?！？]{1,32}?)\s*"
        r"(?:结算|补发|发放|发|补)(?:一下|下)?(?:这局|刚刚|刚才|上一局|本局)?(?:的)?海龟汤(?:游戏)?(?:破案)?(?:奖励|骨头)?"
        r"(?:[\s:：,，+＋]*(\d{1,3})\s*(?:根|个)?(?:骨头|分)?)?$",
        re.I,
    ),
    # 例：结算海龟汤 希腊奶 20 / 补发海龟汤奖励 @yywyaooGL / 结算海龟汤奖励
    re.compile(
        r"^(?:结算|补发|发)(?:一下|下)?(?:这局|刚刚|刚才|上一局|本局)?(?:的)?海龟汤(?:游戏)?(?:破案)?(?:奖励|骨头)?"
        r"(?:[\s:：]+(.+))?$",
        re.I,
    ),
    # 例：海龟汤算希腊奶赢 / 海龟汤算他破案 / 海龟汤奖励发给希腊奶 20
    re.compile(
        r"^海龟汤(?:这局|本局)?(?:(?:算|判)\s*([^\s,，。!?！？]{1,32}?)\s*(?:赢|胜|破案|通过|过关)|"
        r"(?:奖励|骨头)?(?:结算|补发|发)给\s*([^\s,，。!?！？]{1,32}?))"
        r"(?:[\s:：,，+＋]*(\d{1,3})\s*(?:根|个)?(?:骨头|分)?)?$",
        re.I,
    ),
)


def extract_natural_turtle_soup_settle(
    text: str,
    *,
    bot_aliases: tuple[str, ...] = ("柴柴", "chaichai", "柴犬"),
) -> str | None:
    """识别主人/管理员自然语言结算或补发海龟汤奖励意图，返回规范化参数串（如 '希腊奶 20' 或 ''），不匹配返回 None。"""
    clean = " ".join(str(text or "").strip().split())
    if not clean or len(clean) > 80 or "?" in clean or "？" in clean:
        return None
    stripped, _ = _strip_leading_bot_call(clean, bot_aliases)
    s = (stripped or clean).strip("。!！~～ ")
    if "海龟汤" not in s:
        return None
    pronouns = {"他", "她", "ta", "TA", "人家", "对方", "这位", "楼上", "上面"}

    m1 = _SOUP_SETTLE_NATURAL_RES[0].match(s)
    if m1:
        who = str(m1.group(1) or "").strip()
        bones = str(m1.group(2) or "").strip()
        if who in pronouns:
            who = ""
        return " ".join(p for p in (who, bones) if p)

    m2 = _SOUP_SETTLE_NATURAL_RES[1].match(s)
    if m2:
        rest = str(m2.group(1) or "").strip()
        rest = re.sub(r"^(?:给|帮)\s*", "", rest).strip()
        return rest

    m3 = _SOUP_SETTLE_NATURAL_RES[2].match(s)
    if m3:
        who = str(m3.group(1) or m3.group(2) or "").strip()
        bones = str(m3.group(3) or "").strip()
        if who in pronouns:
            who = ""
        return " ".join(p for p in (who, bones) if p)

    return None


_HORROR_STORY_NOUN_PAT = (
    r"(?:细思极恐|规则怪谈|都市传说|三句话微恐|三句微恐|睡前微恐|"
    r"恐怖悬疑|悬疑恐怖|惊悚悬疑|悬疑惊悚|灵异悬疑|怪谈悬疑|"
    r"恐怖|悬疑|微恐|惊悚|灵异|怪谈|鬼|奇案|诡异)"
)
_HORROR_STORY_LEAD_VERB_RE = re.compile(
    r"^(?:请|麻烦|快|赶紧|顺便|再|也)?(?:给我|帮我|给大家|给群友|替我|能不能|可不可以|可以|我想听|想听|要听)?\s*"
    r"(?:(?:去)?(?:全网)?(?:搜集|搜|搜索|找|查)(?:一下|下|个|一个)?(?:全网)?(?:的)?\s*)?"
    r"(?:讲|说|来|听|编|整|搞|写|分享|发|放|出|搜|找)(?:一下|下|个|一个|一则|一篇|一段)?\s*",
    re.I,
)
_HORROR_STORY_BLOCK_RE = re.compile(
    r"(?:海龟汤|恐怖片|恐怖电影|悬疑电影|悬疑片|惊悚片|电影推荐|电视剧|动漫|番剧|小说推荐|书单|"
    r"是什么|是啥|什么意思|啥意思|好看吗|吓人吗|怕不怕|为什么|为啥|怎么写|怎么拍|哪里看|在哪看)",
    re.I,
)
_HORROR_STORY_DIRECT_GENRE_RE = re.compile(
    r"^(?:(?:再|也|快|请|帮我|给我)?(?:讲|说|来|听|编|整|搞|写|分享|发|出|搜|找)(?:一下|下|个|一个|一则|一篇|一段)?)?"
    r"(?:(?:全网|搜集全网|全网搜集|联网|现搜)\s*(?:的)?\s*)?"
    r"(?:(?:关于)?([^\s,，。!?！？]{1,12}?)(?:的)\s*)?"
    r"(细思极恐|规则怪谈|都市传说|三句话微恐|三句微恐|鬼故事|恐怖故事|恐怖小故事|悬疑故事|悬疑小故事|"
    r"恐怖悬疑故事|恐怖悬疑小故事|悬疑恐怖故事|悬疑恐怖小故事|微恐故事|微恐小故事|惊悚故事|惊悚小故事|"
    r"灵异故事|灵异小故事|怪谈故事|怪谈小故事|恐怖怪谈|悬疑奇案|悬疑短篇|恐怖短篇)"
    r"(?:[\s,，:：]+(.+))?$",
    re.I,
)
_HORROR_STORY_VERB_CORE_RE = re.compile(
    r"(?:讲|说|来|听|编|整|搞|写|分享|发|搜集|搜|找).{0,22}?"
    r"(?:鬼故事|细思极恐|规则怪谈|都市传说|三句话微恐|三句微恐|恐怖悬疑|悬疑恐怖|"
    r"(?:恐怖|悬疑|微恐|惊悚|灵异|怪谈|奇案|诡异).{0,6}?(?:小?故事|短篇|怪谈|传说|奇案))",
    re.I,
)


def extract_natural_horror_story_arg(
    text: str,
    *,
    bot_aliases: tuple[str, ...] = ("柴柴", "chaichai", "柴犬"),
) -> str | None:
    """识别自然语言恐怖悬疑小故事请求，返回规范化参数（含分类/主题/全网标志），不匹配返回 None。"""
    raw = " ".join(str(text or "").strip().split())
    if not raw or len(raw) > 72 or "\n" in raw or raw.startswith("/"):
        return None
    if "?" in raw or "？" in raw:
        return None
    if _HORROR_STORY_BLOCK_RE.search(raw):
        return None

    stripped, _ = _strip_leading_bot_call(raw, bot_aliases)
    s = (stripped or raw).strip("。!！~～ ")
    if not s or _HORROR_STORY_BLOCK_RE.search(s):
        return None

    # 1. 明确命中常见短语（含直接发「细思极恐」「规则怪谈」「讲恐怖悬疑小故事 搜集全网」「讲个医院的恐怖故事」等）
    m = _HORROR_STORY_DIRECT_GENRE_RE.match(s)
    if m:
        pre_topic = str(m.group(1) or "").strip()
        genre_phrase = str(m.group(2) or "").strip()
        tail = str(m.group(3) or "").strip()
        # 避免纯名词单发「恐怖故事」被当成感叹，要求带触发动词或属明确流派/含后缀修饰
        has_verb = bool(re.match(r"^(?:再|也|快|请|帮我|给我|全网|搜集|联网|现搜|讲|说|来|听|编|整|搞|写|分享|发|出|搜|找)", s, re.I))
        if not has_verb and genre_phrase not in {"细思极恐", "规则怪谈", "都市传说", "三句话微恐", "三句微恐", "鬼故事", "恐怖故事", "恐怖小故事", "悬疑小故事", "恐怖悬疑小故事"} and not pre_topic and not tail:
            return None
        parts: list[str] = []
        if any(w in s for w in ("全网", "搜集", "现搜", "联网")):
            parts.append("全网")
        if any(w in genre_phrase for w in ("细思极恐",)):
            parts.append("细思极恐")
        elif any(w in genre_phrase for w in ("规则怪谈", "怪谈")):
            parts.append("规则怪谈")
        elif any(w in genre_phrase for w in ("都市传说", "灵异")):
            parts.append("都市传说")
        elif any(w in genre_phrase for w in ("三句话", "三句", "微恐")):
            parts.append("三句话")
        elif "悬疑" in genre_phrase and "恐怖" not in genre_phrase:
            parts.append("悬疑")
        if pre_topic and pre_topic not in {"一个", "一则", "一篇", "一点", "真的", "超吓人", "最吓人", "吓人", "吓死人", "全网", "网上"}:
            parts.append(pre_topic)
        if tail:
            tail_clean = re.sub(r"^(?:全网|搜集全网|全网搜集|搜集|现搜|联网)[\s,，]*", "", tail).strip()
            if tail_clean and tail_clean not in {"吧", "呀", "啊", "哦", "呗"}:
                parts.append(tail_clean)
        return " ".join(parts).strip()

    # 2. 宽松动词+故事组合（如「搜集全网给我讲一个关于电梯的恐怖悬疑小故事」）
    if _HORROR_STORY_VERB_CORE_RE.search(s):
        parts2: list[str] = []
        if any(w in s for w in ("全网", "搜集", "现搜", "联网")):
            parts2.append("全网")
        if "细思极恐" in s:
            parts2.append("细思极恐")
        elif "规则怪谈" in s:
            parts2.append("规则怪谈")
        elif "都市传说" in s:
            parts2.append("都市传说")
        elif "三句话" in s or "三句微恐" in s or "微恐" in s:
            parts2.append("三句话")
        elif "悬疑" in s and "恐怖" not in s:
            parts2.append("悬疑")
        m_about = re.search(r"(?:关于|有关)([^\s,，。]{1,12}?)(?:的)", s)
        if m_about:
            parts2.append(m_about.group(1).strip())
        return " ".join(parts2).strip()

    return None
QUOTE_SAVE_NATURAL_RE = re.compile(r"^/?(?:收藏金句|记金句|钉上墙|入墙)$", re.I)
QUOTE_SHOW_NATURAL_RE = re.compile(r"^/?(?:金句墙|来句金句|随机金句|群友金句)$", re.I)
IDEAS_NATURAL_RE = re.compile(r"^(?!x)x$")
TICKET_NATURAL_RE = re.compile(r"^(?!x)x$")
PLATFORM_RANK_NATURAL_RE = re.compile(r"^(?!x)x$")
RATING_NATURAL_RE = re.compile(r"^(?!x)x$")
SUBTITLE_NATURAL_RE = re.compile(r"^(?!x)x$")
ANIME_NATURAL_RE = re.compile(r"^(?!x)x$")
DISCOVER_NATURAL_RE = re.compile(r"^(?!x)x$")
LYRIC_NATURAL_RE = re.compile(r"^(?!x)x$")
SONG_RANK_NATURAL_RE = re.compile(r"^(?!x)x$")
SHOP_NATURAL_RE = re.compile(r"^/?(?:骨头商店|骨头小卖部|骨头兑换|兑换奖品|积分商城|小卖部)$", re.I)
MY_ORDERS_NATURAL_RE = re.compile(r"^/?(?:我的兑换|我的奖品|兑换记录|我的订单)$", re.I)
_WEATHER_LEAD_NOISE_RE = re.compile(
    r"^(?:请问|麻烦|劳驾|请|帮我|给我|替我|能不能|可不可以|可以|我想|想要|想|要|快|顺便|再|也|帮|给|"
    r"查一下|查下|查查|查询|查一查|看一下|看下|看看|看一看|问一下|问下|问问|搜一下|搜下|告诉我|说一下|说下)[\s,，:：]*",
    re.I,
)
_WEATHER_TRAIL_NOISE_RE = re.compile(r"[\s?？!！。.~～]*(?:啊|呀|呢|吧|嘛|啦|哦|哈|哇|呐|诶|欸)?[\s?？!！。.~～]*$")
_WEATHER_TIME_TOKENS = (
    "今天", "今日", "明天", "明日", "后天", "大后天", "现在", "当前", "目前", "此刻", "实时",
    "今晚", "明早", "这几天", "未来几天", "未来五天", "未来5天", "未来三天", "未来3天", "未来", "这周", "下周", "周末", "近期",
)
_WEATHER_TIME_RE = re.compile(
    r"(?:大后天|未来\s*[357三五七几]\s*天|未来几天|这几天|今天|今日|明天|明日|后天|现在|当前|目前|此刻|实时|今晚|明早|未来|这周|下周|周末|近期)"
)
_WEATHER_FORECAST_HINT_RE = re.compile(r"(?:明天|明日|后天|大后天|未来|几天|七天|7天|一周|五天|5天|三天|3天|这周|下周|周末|预报)", re.I)
_WEATHER_HOURLY_HINT_RE = re.compile(
    r"(?:逐小时|每小时|几小时|几点(?:会)?(?:下雨|停雨|有雨|下雪)|什么时候(?:下雨|停雨)|下午(?:会|有)?(?:下雨|雨)|今晚几点)",
    re.I,
)
_WEATHER_LIFE_HINT_RE = re.compile(
    r"(?:空气质量|aqi|pm2\.?5|pm10|紫外线|防晒|穿什么衣|穿啥衣|穿衣指数|适合洗车|洗车指数|适合晾晒|晾晒指数|晒被子|生活指数|日出|日落|月相|气压|能见度)",
    re.I,
)
_WEATHER_INTENT_RE = re.compile(
    r"(?:天气|气温|温度|多少度|几度|下雨|停雨|有雨|降雨|下雪|有雪|降雪|带伞|冷不冷|热不热|冷吗|热吗|"
    r"空气质量|天气预报|预报|逐小时|每小时|紫外线|能见度|气压|日出|日落|月相|"
    r"穿什么衣|穿啥衣|穿衣指数|适合洗车|洗车指数|适合晾晒|晾晒指数|晒被子|防晒指数|生活指数|"
    r"aqi|pm2\.?5|pm10|weather|forecast)",
    re.I,
)
_WEATHER_EXCLAIM_RE = re.compile(
    r"(?:天气(?:真|太|好|挺|蛮|超级|非常|好生|实在|越来越|有点|怪|不错|差|糟|舒服|凉快|暖和|给力|绝了|疯了)|"
    r"(?:真|太|好|挺|蛮|有点)(?:冷|热|暖和|凉快|闷热|潮湿)啊?$|"
    r"(?:这|那|最近|外面)天气(?:也)?(?:真|太|好|挺|怪|差|不错)|聊天气|好天气|坏天气)",
    re.I,
)
_WEATHER_PREFIX_RE = re.compile(
    r"^/?(?:查天气|看天气|天气查询|天气预报|查下天气|查一下天气|看下天气|天气|weather|forecast)[\s:：]*([^\s?？!！,，。]{1,28})(.*)$",
    re.I,
)
_WEATHER_SUFFIX_RE = re.compile(
    r"^(?:" + _WEATHER_TIME_RE.pattern + r"\s*)?"
    r"([^\s?？!！,，。]{1,22}?)(?:\s*的)?\s*"
    r"(?:" + _WEATHER_TIME_RE.pattern + r"\s*)?(?:的)?\s*"
    r"(?:是?\s*(?:什么|啥|啥样|哪种|怎么样的?)?\s*天气(?:怎么样|咋样|如何|好不好|预报|情况|实况|呢)?|"
    r"(?:什么|啥)?气温(?:多少|怎么样|如何|高不高|低不低)?|"
    r"(?:什么|啥)?温度(?:多少|怎么样|如何)?|"
    r"(?:现在|目前|当前)?(?:多少度|几度)|"
    r"(?:会|要|还)?(?:下雨|下雪|有雨|有雪|降雨)(?:吗|么|不|嘛)?|"
    r"(?:要|需要|用不用)带伞(?:吗|么)?|"
    r"(?:冷不冷|热不热|冷吗|热吗|冻不冻|闷不闷)|"
    r"(?:空气质量|aqi|pm2\.?5|pm10)(?:怎么样|如何|好不好|多少)?|"
    r"(?:紫外线|气压|能见度|月相|日出|日落)(?:怎么样|如何|多少|强不强|强吗|几点)?|"
    r"(?:几点(?:会)?(?:下雨|停雨|日出|日落)|逐小时(?:天气)?)|"
    r"(?:适合|适宜|可以|能)?(?:洗车|晾晒|晒被子)(?:吗|么)?|"
    r"(?:穿什么衣服?|穿啥衣服?|穿衣指数|生活指数|洗车指数|晾晒指数|防晒指数)|"
    r"预报|weather|forecast)$",
    re.I,
)
_WEATHER_BARE_RE = re.compile(
    r"^/?(?:查天气|看天气|天气查询|天气预报|"
    r"(?:" + _WEATHER_TIME_RE.pattern + r")?\s*"
    r"(?:(?:是?什么|啥)?天气(?:怎么样|咋样|如何|预报|情况)?|气温(?:多少)?|温度(?:多少)?|多少度|几度|"
    r"会?下雨吗?|有雨吗?|下雪吗?|要带伞吗?|冷不冷|热不热|空气质量|weather))$",
    re.I,
)
_WEATHER_NON_CITY = frozenset({
    "今天", "今日", "明天", "明日", "后天", "大后天", "现在", "当前", "目前", "最近", "未来", "下周", "这周", "周末",
    "外面", "这里", "这边", "那边", "本地", "当地", "家里", "公司", "怎么", "为啥", "为什么", "什么", "是什么", "啥", "这个", "那个",
    "感觉", "好冷", "好热", "不错", "真好", "太热", "太冷", "天气", "预报", "气温", "温度", "下雨", "下雪", "一下", "一下子", "一点",
})
_WEATHER_BAD_CITY_CHARS = ("真", "太", "很", "怪", "差", "糟", "这", "那", "咱", "我", "你", "他", "她", "谁", "啥", "什", "怎", "为", "聊", "说", "看", "查", "问")
_WEATHER_GEO_SUFFIX_RE = re.compile(r"(?:省|市|区|县|州|盟|旗|镇|乡|岛|屿|山|湖|湾|港)$")
_WEATHER_ASCII_CITY_RE = re.compile(r"^[a-zA-Z][a-zA-Z\s\-']{1,24}$")


def _is_plausible_weather_location(cand: str, *, strict_unlisted: bool = False) -> bool:
    """校验候选地名：全国 3,250+ 行政区划与热门海外城市直接放行，未收录词防日常口语误伤。"""
    if not cand or len(cand) < 2 or len(cand) > 20:
        return False
    if cand in _WEATHER_NON_CITY or any(w in cand for w in _WEATHER_BAD_CITY_CHARS):
        return False
    if strict_unlisted and cand in _GENERIC_FULL_NAMES:
        return False
    if resolve_cn_region(cand) is not None:
        return True
    if _WEATHER_ASCII_CITY_RE.fullmatch(cand):
        return True
    if not strict_unlisted:
        return True
    # 口语无前缀句式中，未收录进全国 3,250+ 区划的中文词仅放行明确地理后缀（如鼓浪屿/乌镇/千岛湖/莫干山），避免「平安夜/上班/出门」误触发
    return bool(_WEATHER_GEO_SUFFIX_RE.search(cand))


def _clean_weather_city_candidate(raw: str) -> str:
    c = str(raw or "").strip().strip("的在去到查问看是:：,，。?？!！")
    # 剥离附着在城市前后的时间副词、疑问修饰词与天气后缀词
    for _ in range(4):
        prev = c
        c = re.sub(r"^(?:" + _WEATHER_TIME_RE.pattern + r"|的|在|去|到|查|看|问|帮我|给我)+", "", c).strip()
        c = re.sub(
            r"(?:" + _WEATHER_TIME_RE.pattern + r"|是什么|什么|是啥|啥样|啥|哪种|天气|预报|气温|温度|下雨|有雨|下雪|带伞|冷不冷|热不热|多少度|几度|怎么样|咋样|如何|的|吗|么|是)+$",
            "",
            c,
        ).strip()
        if c == prev:
            break
    return c.strip()


def wants_weather_forecast(text: str) -> bool:
    """判断用户查天气时是否想看明天/未来几天预报。"""
    return bool(_WEATHER_FORECAST_HINT_RE.search(str(text or "")))


def detect_weather_view(text: str) -> str:
    """根据用户口语意图自动直达最匹配的气象卡片视图：hourly / life / forecast / now。"""
    s = str(text or "")
    if _WEATHER_HOURLY_HINT_RE.search(s):
        return "hourly"
    if _WEATHER_LIFE_HINT_RE.search(s):
        return "life"
    if _WEATHER_FORECAST_HINT_RE.search(s):
        return "forecast"
    return "now"


_STUDY_SELF_BLOCK_RE = re.compile(
    r"(?:我|他|她|孩子|娃|儿子|女儿|同学).{0,6}(?:学|学习)|学(?:车|英语|日语|钢琴|画画|编程|代码|游泳|做饭|开车|python|swift|java|rust)",
    re.I,
)
_STUDY_TIME_YESTERDAY_RE = re.compile(r"昨天|昨日|前一天")
_STUDY_TIME_WEEK_RE = re.compile(r"最近|近几天|这周|本周|一周|七天|7天|这段时间|总共|一共|全部|累计")
_STUDY_INTENT_RE = re.compile(
    r"(?:"
    r"(?:今天|今日|昨天|昨日|最近|这周|本周|今天都|今天有)?(?:学得|学的|学习得|学习)(?:怎么样|咋样|如何|好不好|进展|进度|情况|成果|汇报|报告|总结|咋地)"
    r"|(?:今天|今日|昨天|昨日|最近|这周|本周)?(?:都|有|都学|又)?(?:学了|学到了|学到|学习了|学会了|记住|记了)(?:些|点|一点|多少)?(?:啥|什么|些什么|哪些|多少|什么东西|啥东西|新东西|新知识|什么新东西|啥新东西|东西|知识)"
    r"|(?:今天|今日|昨天|昨日|最近|这周|本周)(?:都)?(?:学了|学到了|学到|学会了)(?:啥|什么)?(?:了|呀|啊|呢|嘛)?$"
    r"|(?:汇报|报告|说说|讲讲|看看|查查|查一下|查下|查|看|检查|验收|展示)(?:一下|下)?(?:你|柴柴)?(?:今天|今日|昨天|昨日|最近|这周|本周)?的?(?:学习|学得|学的|学到)(?:情况|进度|成果|汇报|报告|记录|怎么样|啥|什么)?"
    r"|(?:今天|今日|昨天|昨日|最近|这周|本周)?(?:学习情况|学习汇报|学习报告|学习进度|学习成果|学习总结)"
    r"|(?:今天|今日|最近)(?:有|有没有)(?:认真)?(?:在)?(?:学习|学东西|学到|学会)"
    r")",
    re.I,
)
_LEARN_TRIGGER_RE = re.compile(
    r"^(?:请|快|快点|赶紧|帮我|给我|去|现在|立刻|马上|顺便)?(?:"
    r"(?:去|快去|开始|立刻|马上|现在|赶紧)?(?:学习|学|补学|现学|默默学习|消化)(?:一下|下|一轮|一波|一次|吧)?"
    r"(?:刚才|刚刚|大家|群友|群里|本群|聊天|聊的|新消息|近期|最近|这会儿|今天)?(?:大家|群友|群里|本群)?(?:聊的|聊了啥|的话|聊天|消息|内容|记录|梗|性格|画像)?"
    r")$",
    re.I,
)
_LEARN_TRIGGER_STRICT_WORDS = (
    "学习一下", "学习下", "学习一轮", "现学", "补学", "默默学习", "去学习", "快去学习", "开始学习", "立刻学习", "马上学习",
    "学一下刚才", "学一下大家", "学一下群", "学一下聊天", "学一下本群", "学一轮", "消化一下",
)

_QUOTE_INLINE_LEARN_RE = re.compile(
    r"^(?:请|帮我|给我|快)?(?:学一下|学个|学一句|学会|记住|记一下|记一句|收录|收藏|存一下|存个|记个)?(?:这句)?(?:群友)?金句\s*[:：\-—\s]\s*(.+)$",
    re.I,
)
_QUOTE_REPLY_LEARN_RE = re.compile(
    r"^(?:请|帮我|给我|快)?(?:"
    r"(?:学一下|学学|学|记住|记一下|记下来|收录|收藏|钉上墙|上墙|存一下|存下来)(?:这句|这条|这个|上面这句)?(?:神发言|金句|话)?"
    r"|(?:把)?(?:这句|这条)(?:当|收进|加入|记为|算作)?(?:神发言|金句)(?:吧|呀|啊|哦)?"
    r"|(?:这句|这条)(?:是|绝对是|必须算)?(?:神发言|金句)(?:学一下|记住|收了)?"
    r"|学金句|记金句|收金句|收录金句|收藏金句"
    r")(?:\s*[:：\-—]?\s*(.*))?$",
    re.I,
)
_QUOTE_SHOW_RE = re.compile(
    r"(?:"
    r"(?:今天|最近|你|都)?(?:学了|学到|收了|收录了|攒了|记住|记了)(?:啥|什么|哪些|多少)?(?:群友)?金句"
    r"|(?:来|抽|背|念|说|发|看|看看|展示|汇报)(?:一下|下)?(?:一句|条|个|看)?(?:群友)?金句"
    r"|(?:群友)?金句(?:墙|库|列表|集合|合集|有哪些|学了啥)"
    r")",
    re.I,
)


def _clean_study_or_quote_text(text: str, bot_aliases: tuple[str, ...] = ("柴柴", "chaichai", "柴犬")) -> str:
    s = " ".join(str(text or "").strip().split())
    s = re.sub(r"^@[a-zA-Z0-9_]+[\s,，:：]*", "", s).strip()
    if bot_aliases:
        alias_pat = "|".join(re.escape(a) for a in sorted(bot_aliases, key=len, reverse=True) if a)
        if alias_pat:
            s = re.sub(rf"^(?:{alias_pat})[\s,，:：~～啊呀哈]*", "", s, flags=re.I).strip()
    s = re.sub(r"^(?:喂|嘿|嗨|请问|问一下|问下|我想问|我问你|你)\s*[,，]?\s*", "", s).strip()
    return s.strip("？?！!。.~～ ")


def extract_learning_status_scope(
    text: str,
    *,
    bot_aliases: tuple[str, ...] = ("柴柴", "chaichai", "柴犬"),
) -> str | None:
    """识别自然口语询问学习情况，返回 'today' / 'yesterday' / 'week'，否则 None。"""
    raw = " ".join(str(text or "").strip().split())
    if not raw or len(raw) > 64 or raw.startswith("/"):
        return None
    if _STUDY_SELF_BLOCK_RE.search(raw):
        return None
    # 若明显是在专问金句，交由金句意图处理（或由学习汇报里自带金句）
    if "金句" in raw and not any(k in raw for k in ("学习情况", "学习汇报", "学的怎么样", "学得怎么样", "学得如何")):
        return None
    s = _clean_study_or_quote_text(raw, bot_aliases=bot_aliases)
    if not s or not _STUDY_INTENT_RE.search(s):
        return None
    if _STUDY_TIME_YESTERDAY_RE.search(s):
        return "yesterday"
    if _STUDY_TIME_WEEK_RE.search(s):
        return "week"
    return "today"


def extract_quote_learn_intent(
    text: str,
    *,
    has_reply: bool = False,
    bot_aliases: tuple[str, ...] = ("柴柴", "chaichai", "柴犬"),
) -> tuple[str, str] | None:
    """识别金句学习与回顾意图：返回 ('learn_reply', note) / ('learn_inline', content) / ('show', '')。"""
    raw = " ".join(str(text or "").strip().split())
    if not raw or len(raw) > 260 or raw.startswith("/"):
        return None
    s = _clean_study_or_quote_text(raw, bot_aliases=bot_aliases)
    if not s:
        return None

    # 1. 回复某条群消息教柴柴学这句金句
    if has_reply:
        m_rep = _QUOTE_REPLY_LEARN_RE.match(s)
        if m_rep:
            if (
                "金句" in s
                or "神发言" in s
                or "上墙" in s
                or re.match(r"^(?:请|帮我|给我|快)?(?:学一下|学学|学|记住|记一下|记下来|收录|收藏)(?:这句|这条|这个|上面这句)?(?:话)?$", s)
            ):
                extra = str(m_rep.group(1) or "").strip()
                # 排除「学一下这个方法/技巧」等非金句知识学习
                if not any(bad in s for bad in ("方法", "教程", "设置", "配置", "知识库", "faq")):
                    return ("learn_reply", extra[:80])

    # 2. 不回复消息，直接发「学个金句：xxx」
    m_in = _QUOTE_INLINE_LEARN_RE.match(s)
    if m_in:
        body = str(m_in.group(1) or "").strip("「」\"' ")
        if len(body) >= 4 and not _QUOTE_SHOW_RE.search(s):
            return ("learn_inline", body[:220])

    # 3. 问柴柴学了什么金句 / 来一句金句
    if "金句" in s and _QUOTE_SHOW_RE.search(s):
        want_list = any(w in s for w in ("列表", "全部", "哪些", "学了啥", "学了什么", "合集", "墙"))
        return ("show", "list" if want_list else "")

    return None


def extract_learn_trigger_intent(
    text: str,
    *,
    has_reply: bool = False,
    bot_aliases: tuple[str, ...] = ("柴柴", "chaichai", "柴犬"),
) -> bool:
    """识别普通群友或主人要求柴柴现场触发一轮群聊学习的自然口语（如「柴柴去学习一下」「柴柴现学一轮」「学一下刚才聊的」）。"""
    raw = " ".join(str(text or "").strip().split())
    if not raw or len(raw) > 40 or raw.startswith("/") or "?" in raw or "？" in raw:
        return False
    if _STUDY_SELF_BLOCK_RE.search(raw):
        return False
    if any(w in raw for w in ("金句", "神发言", "方法", "教程", "设置", "配置", "知识库", "faq", "海龟汤")):
        return False
    s = _clean_study_or_quote_text(raw, bot_aliases=bot_aliases)
    if not s or len(s) > 24:
        return False
    # 若正在回复具体群消息且只是说「学一下/记一下」，交给金句收录处理
    if has_reply and re.fullmatch(r"(?:请|帮我|给我|快)?(?:学一下|学学|学|记住|记一下|记下来|收录|收藏)(?:这句|这条|这个)?(?:话)?", s):
        return False
    if s in {"学习", "去学习", "学习一下", "学习下", "快学习", "开始学习", "现学一轮", "补学", "补学一轮", "补学一下"}:
        return True
    if any(k in s for k in _LEARN_TRIGGER_STRICT_WORDS) and _LEARN_TRIGGER_RE.match(s):
        return True
    return False


_DISTILL_TRIGGER_RE = re.compile(
    r"^(?:请|快|麻烦|帮我|给我|现在|立刻|马上)?(?:"
    r"(?:去|开始|执行)?(?:完全|深度|全局|彻底)?蒸馏(?:学习|提纯|整理|压缩|归并|一下|下|一轮)?"
    r"(?:本群|群聊|刚才|大家)?(?:的)?(?:记忆|知识|画像|内容|聊天)?"
    r"|(?:把)?(?:本群|群里|刚才)?(?:的)?(?:记忆|学习内容|知识|画像)(?:完全|深度|彻底)?(?:蒸馏|提纯|归并)(?:一下|下|一轮)?"
    r")$",
    re.I,
)


def extract_distill_intent(
    text: str,
    *,
    bot_aliases: tuple[str, ...] = ("柴柴", "chaichai", "柴犬"),
) -> bool:
    """识别自然口语触发本群「完全蒸馏学习 / 深度记忆提纯」意图。"""
    raw = " ".join(str(text or "").strip().split())
    if not raw or len(raw) > 48 or raw.startswith("/") or "?" in raw or "？" in raw:
        return False
    s = _clean_study_or_quote_text(raw, bot_aliases=bot_aliases)
    if not s or len(s) > 32:
        return False
    if "蒸馏" not in s and "提纯" not in s:
        return False
    return bool(_DISTILL_TRIGGER_RE.match(s))


_PROFILE_EDIT_SELF_RE = re.compile(
    r"^(?:请|帮我|给我|快)?(?:改一下|改改|修改|纠正一下|纠正|更正|澄清一下|澄清|更新一下|更新)(?:一下)?(?:我|我的|自己)?(?:的)?(?:画像|印象|评价|人设|花名|外号|标签)\s*[:：\-—，,\s]*(.*)$",
    re.I,
)
_PROFILE_EDIT_OTHER_RE = re.compile(
    r"^(?:请|帮我|给我|快)?(?:改一下|改改|修改|纠正一下|纠正|更正|更新一下|更新)(?:一下)?(?:对)?([^\s，,。！？:：]{1,18}?)(?:的)?(?:画像|印象|评价|花名|外号|标签)\s*[:：\-—，,\s]*(.*)$",
    re.I,
)
_PROFILE_DENY_SELF_RE = re.compile(
    r"^(?:我(?:可|也|才|并)?不是|别叫我|不要叫我|把我(?:的)?(?:花名|外号|标签)?(?:里|中)?(?:的)?.*(?:删掉|删除|去掉|移除)|(?:删掉|删除|去掉|移除)我(?:的)?(?:花名|外号|标签))",
    re.I,
)
_PROFILE_MISUNDERSTAND_RE = re.compile(
    r"(?:(?:你|柴柴)?(?:好像|是不是|似乎|有点|可能)?对\s*([^\s，,。！？:：]{1,18}?)\s*(?:有误解|误解了|理解错了|学错了|学歪了|记错了|的评价不对|的印象不对|画像不对))"
    r"|(?:(?:你|柴柴)?(?:为啥|为什么|怎么|凭啥|凭什么)(?:觉得|认为|说|把|给)\s*([^\s，,。！？:：]{1,14}?)\s*(?:是|叫|爱|有|很|太).+)"
    r"|(?:(?:看看|查查|说说|讲讲)?(?:你|柴柴)?(?:眼里|心中|对)\s*([^\s，,。！？:：]{1,16}?)\s*的?(?:画像|印象|评价|了解|看法))",
    re.I,
)
_PROFILE_SELF_VIEW_RE = re.compile(
    r"^(?:(?:看看|查查|说说|告诉我)?(?:你|柴柴)?(?:对我|眼里的我|觉得我|对我的)(?:画像|印象|评价|了解|看法|是什么样的|怎么样|咋样|学了啥|记了啥)|我的画像|查我的画像)$",
    re.I,
)


def extract_profile_feedback_intent(
    text: str,
    *,
    reply_is_study_or_profile: bool = False,
    bot_aliases: tuple[str, ...] = ("柴柴", "chaichai", "柴犬"),
) -> dict | None:
    """识别群友/主人对学习画像的查看、质疑依据或修改纠偏意图。

    返回 dict:
      - action: 'inspect'（查看/质疑为什么这样学） | 'correct'（带明确纠偏/否认内容）
      - target_name: '' 表示说话者本人，非空表示提及的其他群友昵称/花名
      - correction_text: 具体纠偏内容（action=='correct' 时非空）
    """
    raw = " ".join(str(text or "").strip().split())
    if not raw or len(raw) > 220 or raw.startswith("/"):
        return None
    s = _clean_study_or_quote_text(raw, bot_aliases=bot_aliases)
    if not s:
        return None

    # 1. 显式修改自己画像
    m_es = _PROFILE_EDIT_SELF_RE.match(s)
    if m_es:
        corr = str(m_es.group(1) or "").strip()
        return {"action": "correct" if corr else "inspect", "target_name": "", "correction_text": corr}

    # 2. 显式修改他人画像（如「改一下希腊奶的画像：不是波桑」）
    m_eo = _PROFILE_EDIT_OTHER_RE.match(s)
    if m_eo:
        tgt = str(m_eo.group(1) or "").strip()
        if tgt in {"我", "我的", "自己"}:
            tgt = ""
        corr = str(m_eo.group(2) or "").strip()
        return {"action": "correct" if corr else "inspect", "target_name": tgt, "correction_text": corr}

    # 3. 本人直接否认错花名/标签（如「我可不是波桑」「我不是泰国王子，我是温和潜水党」「把我花名里的泰国王子删掉」）
    if _PROFILE_DENY_SELF_RE.search(s):
        return {"action": "correct", "target_name": "", "correction_text": s}

    # 4. 明确提出「对XX有误解 / 为什么觉得XX是... / 看看对XX的画像」
    m_mis = _PROFILE_MISUNDERSTAND_RE.search(s)
    if m_mis:
        raw_tgt = next((g for g in m_mis.groups() if g), "").strip()
        tgt = "" if raw_tgt in {"我", "我的", "自己", "咱", "咱们"} else raw_tgt
        # 检查后半句是否直接附带了澄清/修改信息
        has_corr = bool(
            re.search(r"(?:不是|也不是|可不是|其实是|实际上是|改成|改为|去掉|删掉|移除|应该叫|只是|纠正)", s)
            and len(s) >= 8
        )
        return {
            "action": "correct" if has_corr else "inspect",
            "target_name": tgt,
            "correction_text": s if has_corr else "",
        }

    # 5. 查看自己画像
    if _PROFILE_SELF_VIEW_RE.match(s):
        return {"action": "inspect", "target_name": "", "correction_text": ""}

    # 6. 回复柴柴的「学习汇报 / 画像」卡片直接澄清（如回复汇报发「也不是泰国王子」「不对，我其实很温柔」）
    if reply_is_study_or_profile and re.search(r"不是|也不是|不对|误解|错了|删掉|去掉|改一下|纠正|我其实", s):
        return {"action": "correct", "target_name": "", "correction_text": s}

    return None


def extract_natural_weather_city(
    text: str,
    *,
    loose: bool = False,
    bot_aliases: tuple[str, ...] = ("柴柴", "chaichai", "柴犬"),
) -> str | None:
    """识别自然语言查天气意图，返回城市名（'' 表示查已绑定默认城市，None 表示非天气查询）。"""
    raw = " ".join(str(text or "").strip().split())
    max_len = 90 if loose else 45
    if not raw or len(raw) > max_len or raw.startswith("/cc"):
        return None
    if not _WEATHER_INTENT_RE.search(raw):
        return None
    # 先屏蔽明显的日常天气感慨句（如「今天天气真好啊」「这天气太热了」），避免误插嘴
    if _WEATHER_EXCLAIM_RE.search(raw) and not re.search(r"(?:查天气|看天气|天气预报|什么天气|啥天气|多少度|几度|带伞|下雨吗|下雪吗|怎么样|咋样|如何|[?？])", raw):
        return None

    # 0. 先剥离前导的 @bot 用户名与机器人别名（如「柴柴今天泉州什么天气」→「今天泉州什么天气」）
    s = re.sub(r"^@[a-zA-Z0-9_]+[\s,，:：]*", "", raw).strip()
    if bot_aliases:
        alias_pat = "|".join(re.escape(a) for a in sorted(bot_aliases, key=len, reverse=True) if a)
        if alias_pat:
            s = re.sub(rf"^(?:{alias_pat})[\s,，:：~～]*", "", s, flags=re.I).strip()

    # 剥离前后口语引导与语气词
    for _ in range(4):
        nxt = _WEATHER_LEAD_NOISE_RE.sub("", s).strip()
        if nxt == s:
            break
        s = nxt
    s = _WEATHER_TRAIL_NOISE_RE.sub("", s).strip()
    if not s:
        return None

    if _WEATHER_BARE_RE.fullmatch(s):
        return ""

    # 1. 优先全量离线匹配全国 3,250+ 省/地级市/县级市/区/县及「省/市+区/县」组合与热门海外城市
    if not _WEATHER_EXCLAIM_RE.search(raw):
        hit = find_cn_region_in_text(s)
        if hit:
            return hit

    # 2. 前缀型：查天气晋江 / 查天气 光明 / 查天气 义乌 / 天气预报 鼓浪屿 / weather tokyo
    m1 = _WEATHER_PREFIX_RE.match(s)
    if m1:
        cand = _clean_weather_city_candidate(m1.group(1) + " " + (m1.group(2) or ""))
        if not cand and _WEATHER_BARE_RE.fullmatch(s):
            return ""
        if _is_plausible_weather_location(cand, strict_unlisted=False):
            return cand

    # 3. 后缀口语型：光明今天什么天气 / 白云明天冷不冷 / 鼓浪屿现在几度 / Reykjavik weather
    m2 = _WEATHER_SUFFIX_RE.fullmatch(s)
    if m2:
        cand = _clean_weather_city_candidate(m2.group(1))
        if not cand:
            return ""
        if _is_plausible_weather_location(cand, strict_unlisted=True):
            return cand

    # 4. 宽松模式（私聊或 @柴柴 的任意长句）：尝试匹配「去/在/到/查/看 + 地点」或回退查默认城市
    if loose and not _WEATHER_EXCLAIM_RE.search(raw):
        m_loc = re.search(
            r"(?:去|在|到|查|看|问)\s*([\u4e00-\u9fff]{2,8}?)(?:\s*的)?(?:今天|明天|后天|现在|未来)?(?:是?什么|啥)?(?:天气|气温|温度|下雨|下雪|冷不冷|热不热|几度|多少度)",
            s,
        )
        if m_loc:
            cand = _clean_weather_city_candidate(m_loc.group(1))
            if _is_plausible_weather_location(cand, strict_unlisted=True):
                return cand
        return ""
    return None
_FEEDBACK_NATURAL_RE = re.compile(
    r"^/?(提交反馈|反馈\s*bug|提个\s*bug|报个\s*bug|提交\s*bug|反馈问题|提个建议|提交建议|功能建议)[\s:：]+(.+)$",
    re.I | re.S,
)


def extract_natural_feedback(text: str) -> tuple[str, str] | None:
    return None
_BARE_CN_CMD_RE = re.compile(
    r"^/?(?:点歌|来首歌|放首歌|播首歌|点一首歌|切歌|下一首|画图|生图|画画|帮助|菜单|使用手册|使用说明|指令|命令|功能列表|签到|打卡|冒泡签到|查询|余额|状态|绑定|解绑|解禁|踢人|禁言|撤回)$",
    re.I,
)
_PREFIX_BOT_CMD_RE = re.compile(r"^[!！.][a-zA-Z][a-zA-Z0-9_@:-]{1,28}(?:\s|$)")
_LEADING_CALL_RE_CACHE: dict[tuple[str, ...], re.Pattern[str]] = {}


def extract_natural_recap_arg(query: str) -> str | None:
    """识别自然语言爬楼指令并返回等价范围参数（如 '' / 'today' / '6h' / '150'），过滤否定感叹句。"""
    q = " ".join(str(query or "").strip().split())
    if not q or len(q) > 40 or q.startswith("/"):
        return None
    if re.search(r"(不想|不用|懒得|别|不要|好累|真累|太累|太高|没空|没时间)爬", q):
        return None
    if not re.search(
        r"(^爬楼$|^爬个楼$|^爬一下楼$|^帮爬楼$|^爬楼总结$|^爬楼速览$|帮我?爬楼|帮我?爬个楼|帮我?爬一下楼|一键爬楼|今日爬楼|"
        r"总结.{0,8}(聊|消息|群聊|讨论|记录|今天|刚才|最近|刚刚|昨天)|"
        r"整理.{0,8}(聊|消息|群聊|讨论|记录|今天|刚才|最近|昨天)|"
        r"刚才聊了啥|刚刚聊了啥|今天聊了啥|最近聊了啥|省流总结|速通一下)",
        q,
    ):
        return None
    dm = re.search(r"(\d{4}-\d{2}-\d{2})", q)
    if dm:
        return dm.group(1)
    if "昨天" in q or "昨日" in q:
        return "yesterday"
    if "今天" in q or "今日" in q:
        return "today"
    hm = re.search(r"(\d+(?:\.\d+)?)\s*(?:个?小时|h|hr)", q, re.I)
    if hm:
        return f"{hm.group(1)}h"
    nm = re.search(r"(\d{2,3})\s*条", q)
    if nm:
        return nm.group(1)
    return ""


def _strip_leading_bot_call(text: str, bot_aliases: tuple[str, ...]) -> tuple[str, bool]:
    """剥离开头的 @提及 与机器人称呼前缀，返回 (剩余正文, 是否剥离过)。"""
    s = str(text or "").strip()
    changed = False
    while True:
        nxt = re.sub(r"^@[a-zA-Z0-9_]{2,64}[\s,，:：!！~～]*", "", s).strip()
        if nxt != s:
            s = nxt
            changed = True
            continue
        break
    key = tuple(sorted({a.strip().lower() for a in bot_aliases if a and a.strip()}))
    if key:
        pat = _LEADING_CALL_RE_CACHE.get(key)
        if pat is None:
            joined = "|".join(re.escape(a) for a in sorted(key, key=len, reverse=True))
            pat = re.compile(rf"^(?:hi|hello|hey|喂|嗨|嘿|请问|麻烦|请)?\s*(?:{joined})(?:[\s,，:：!！~～]+|(?=/|帮|来|放|播|点|画|生|爬|总|整|今|群|龙|水|推)|$)", re.I)
            _LEADING_CALL_RE_CACHE[key] = pat
        nxt = pat.sub("", s).strip()
        if nxt != s:
            s = nxt
            changed = True
    return s, changed


def is_command_message(text: str, *, bot_aliases: tuple[str, ...] = ("柴柴", "chaichai", "柴犬")) -> bool:
    """判定消息是否为各类机器人指令/自然语言触发短语，供统计、热词、爬楼、日报、反馈与上下文统一过滤。"""
    s = " ".join(str(text or "").strip().split())
    if not s:
        return False
    if s.startswith("/") or _PREFIX_BOT_CMD_RE.match(s):
        return True
    stripped, called = _strip_leading_bot_call(s, bot_aliases)
    if not stripped:
        return called
    if stripped.startswith("/") or _PREFIX_BOT_CMD_RE.match(stripped):
        return True
    if extract_song_query(stripped) or DAILY_CMD_RE.match(stripped) or DRAW_CMD_RE.match(stripped) or ASK_CMD_RE.match(stripped):
        return True
    if STATS_NATURAL_RE.match(stripped) or PROGRESS_NATURAL_RE.match(stripped) or _BARE_CN_CMD_RE.match(stripped):
        return True
    if (
        MOVIE_SEARCH_NATURAL_RE.match(stripped)
        or MOVIE_PICK_NATURAL_RE.match(stripped)
        or TRENDING_NATURAL_RE.match(stripped)
        or CHECKIN_NATURAL_RE.match(stripped)
        or RANK_NATURAL_RE.match(stripped)
        or GUESS_NATURAL_RE.match(stripped)
        or extract_natural_turtle_soup_arg(stripped) is not None
        or extract_natural_turtle_soup_settle(stripped, bot_aliases=bot_aliases) is not None
        or extract_natural_horror_story_arg(stripped, bot_aliases=bot_aliases) is not None
        or QUOTE_SAVE_NATURAL_RE.match(stripped)
        or QUOTE_SHOW_NATURAL_RE.match(stripped)
        or IDEAS_NATURAL_RE.match(stripped)
        or TICKET_NATURAL_RE.match(stripped)
        or PLATFORM_RANK_NATURAL_RE.match(stripped)
        or RATING_NATURAL_RE.match(stripped)
        or SUBTITLE_NATURAL_RE.match(stripped)
        or ANIME_NATURAL_RE.match(stripped)
        or DISCOVER_NATURAL_RE.match(stripped)
        or LYRIC_NATURAL_RE.match(stripped)
        or SONG_RANK_NATURAL_RE.match(stripped)
        or SHOP_NATURAL_RE.match(stripped)
        or MY_ORDERS_NATURAL_RE.match(stripped)
        or extract_natural_weather_city(stripped) is not None
    ):
        return True
    if extract_natural_feedback(stripped) is not None:
        return True
    if extract_natural_recap_arg(stripped) is not None:
        return True
    if (
        extract_vibe_intent(stripped) is not None
        or is_list_skills_intent(stripped)
        or extract_unlearn_intent(stripped) is not None
        or extract_natural_teach_intent(stripped) is not None
        or extract_distill_intent(stripped, bot_aliases=bot_aliases)
    ):
        return True
    if called and re.fullmatch(r"[\s,，.。!！?？~～呀啊哦呢嘛哈]+", stripped):
        return True
    return False

_QUESTION_MARKERS = (
    "?", "？", "怎么", "如何", "为啥", "为什么", "请问", "求助", "问下", "问一下", "请教",
    "有没有", "能不能", "可以吗", "支持吗", "支持不", "行不行", "怎么办", "怎么解决", "怎么弄",
    "怎么设置", "在哪", "哪里", "啥意思", "是什么", "怎么回事", "是不是", "求问", "咋", "能用吗",
)
_DOMAIN_KEYWORDS: tuple[str, ...] = ()
_CHITCHAT_EXACT = {
    "哈哈", "哈哈哈", "哈哈哈哈", "好的", "好哒", "收到", "谢谢", "感谢", "牛", "牛逼", "nb",
    "666", "赞", "可以", "确实", "哈哈?", "？", "?", "嗯", "嗯嗯", "哦", "哦哦", "ok", "okay",
    "早", "早安", "晚安", "加油", "冲", "蹲", "滴滴", "顶", "+1", "草", "笑死", "离谱",
}
_SOCIAL_VIBE_SIGNALS = (
    "推荐", "求推", "有没有人", "有人知道", "谁知道", "大家", "觉得", "吐槽", "炸了", "卧槽", "居然",
    "真的假的", "真假", "多少钱", "好用", "不好用", "踩坑", "求助", "怎么办", "怎么选", "哪个好",
    "纠结", "值得买", "什么梗", "啥梗", "大瓜", "吃瓜", "崩了", "挂了", "涨价", "降价", "国补",
    "好玩", "好看", "难受", "破防", "加班", "摸鱼", "救命", "太坑", "绝了", "谁懂", "有懂的",
    "好累", "累死", "失眠", "睡不着", "委屈", "崩溃", "难过", "郁闷", "emo", "心累", "发烧", "生病",
    "面试", "上岸", "offer", "中奖", "发薪", "涨薪", "好开心", "太爽了", "终于搞定", "好无聊", "陪我聊",
    "http://", "https://",
)
_OTHER_MENTION_RE = re.compile(r"@[a-zA-Z0-9_]{3,}")


@dataclass(frozen=True)
class GateDecision:
    action: str          # "ignore" | "song" | "daily" | "draw" | "reply_direct" | "wait_owner" | "proactive_candidate" | "followup_candidate" | "buddy_chime_candidate"
    reason: str
    query: str = ""
    instant_song: bool = False


def looks_like_question(text: str) -> bool:
    s = str(text or "").strip().lower()
    if len(s) < 4 or s in _CHITCHAT_EXACT:
        return False
    return any(m in s for m in _QUESTION_MARKERS)


def has_domain_keyword(text: str) -> bool:
    s = str(text or "").lower()
    return any(k in s for k in _DOMAIN_KEYWORDS)


def mentions_bot(text: str, bot_username: str, aliases: tuple[str, ...]) -> bool:
    low = str(text or "").lower()
    if bot_username and f"@{bot_username.lower()}" in low:
        return True
    stripped = low.lstrip(" ,，:：!！~～")
    # 兼容句首常见拼音输入法手滑直呼（仅当句首紧跟空格/标点分隔，如「柴菜 毒舌」，避免普通句子误触）
    if re.match(r"^(?:喂|嗨|嘿)?\s*柴菜(?:[\s,，:：!！~～]+|$)", stripped):
        return True
    tail_stripped = re.sub(r"[\s,，.。:：?？!！~～呀啊哦呢吧嘛啦]+$", "", stripped)
    for alias in aliases:
        a = alias.lower()
        if not a:
            continue
        if stripped.startswith(a):
            return True
        if len(tail_stripped) <= 42 and tail_stripped.endswith(a):
            return True
        if re.search(rf"(?:^|[\s,，!！。])(?:叫|问|找|喊|喂|嗨|hi|hello)?{re.escape(a)}(?:[\s,，:：?？!！~～]|$)", low):
            return True
    return False


def mentions_owner(
    text: str,
    entities: list[dict] | None,
    owner_ids: tuple[int, ...],
    owner_usernames: tuple[str, ...],
    reply_to_user_id: int | None = None,
) -> bool:
    if reply_to_user_id is not None and reply_to_user_id in owner_ids:
        return True
    low = str(text or "").lower()
    for uname in owner_usernames:
        if uname and f"@{uname.lower()}" in low:
            return True
    for ent in entities or []:
        if ent.get("type") == "text_mention":
            uid = (ent.get("user") or {}).get("id")
            if uid in owner_ids:
                return True
    return False


def strip_bot_mention(text: str, bot_username: str, aliases: tuple[str, ...]) -> str:
    s = str(text or "").strip()
    if bot_username:
        s = re.sub(rf"@{re.escape(bot_username)}\b", "", s, flags=re.I).strip()
    before_head = s
    s = re.sub(r"^(?:hi|hello|喂|嗨|嘿|请问)?\s*柴菜(?:[\s,，:：!！~～]+|$)", "", s, flags=re.I).strip()
    for alias in aliases:
        s = re.sub(rf"^(?:hi|hello|喂|嗨|嘿|请问)?\s*{re.escape(alias)}[\s,，:：!！~～]*", "", s, flags=re.I).strip()
    if s == before_head:
        for alias in aliases:
            if not alias:
                continue
            cand = re.sub(
                rf"[\s,，]*{re.escape(alias)}[\s,，.。:：?？!！~～呀啊哦呢吧嘛啦]*$",
                "",
                s,
                flags=re.I,
            ).strip()
            if cand and cand != s:
                s = cand
                break
    return s or str(text or "").strip()


class RestraintGate:
    """线程安全的触发门控与冷却管理器。"""

    def __init__(self, config: Config):
        self.config = config
        self._lock = threading.Lock()
        self._last_owner_msg: dict[int, float] = {}
        self._last_user_reply: dict[tuple[int, int], float] = {}
        self._last_group_proactive: dict[int, float] = {}
        self._last_song_user: dict[tuple[int, int], float] = {}
        self._song_group_window: dict[int, list[float]] = {}
        self._last_image_user: dict[tuple[int, int], float] = {}
        self._last_bot_talk: dict[int, tuple[float, int]] = {}
        self._last_social_chime: dict[int, float] = {}

    def check_image_cooldown(
        self,
        chat_id: int,
        user_id: int,
        cooldown_sec: int,
        *,
        is_owner: bool = False,
        now: float | None = None,
    ) -> str | None:
        if is_owner or cooldown_sec <= 0:
            return None
        ts = now if now is not None else time.time()
        with self._lock:
            prev = self._last_image_user.get((chat_id, user_id), 0.0)
            wait = cooldown_sec - (ts - prev)
            if wait > 0:
                return f"画笔还在冷却中呀～再等 {int(wait) + 1} 秒再画下一张吧"
            self._last_image_user[(chat_id, user_id)] = ts
            return None

    def note_owner_activity(self, chat_id: int, now: float | None = None) -> None:
        with self._lock:
            self._last_owner_msg[chat_id] = now if now is not None else time.time()

    def note_bot_reply(
        self,
        chat_id: int,
        user_id: int,
        *,
        proactive: bool = False,
        social_chime: bool = False,
        bump_user_cooldown: bool = True,
        now: float | None = None,
    ) -> None:
        ts = now if now is not None else time.time()
        with self._lock:
            if bump_user_cooldown:
                self._last_user_reply[(chat_id, user_id)] = ts
            self._last_bot_talk[chat_id] = (ts, user_id)
            if proactive:
                self._last_group_proactive[chat_id] = ts
            if social_chime:
                self._last_social_chime[chat_id] = ts


    def evaluate(
        self,
        *,
        chat_id: int,
        chat_type: str,
        user_id: int,
        text: str,
        entities: list[dict] | None,
        is_bot: bool,
        is_owner: bool,
        is_muted: bool,
        bot_id: int | None,
        bot_username: str,
        reply_to_user_id: int | None = None,
        now: float | None = None,
        chat_settings: dict | None = None,
        image_enabled: bool | None = None,
        allow_private_chat: bool = True,
        private_owner_only: bool = False,
        social_chime_enabled: bool = False,
        social_chime_cooldown_sec: int = 75,
        social_followup_window_sec: int = 95,
    ) -> GateDecision:
        ts = now if now is not None else time.time()
        clean = str(text or "").strip()
        if is_bot or not clean:
            return GateDecision("ignore", "empty_or_bot")

        cs = chat_settings or {}
        eff_muted = bool(is_muted or cs.get("muted"))
        is_private = chat_type == "private"
        qa_on = True if is_private else bool(cs.get("qa_enabled", True))
        proactive_on = self.config.enable_proactive_qa and bool(cs.get("proactive_enabled", True))
        owner_fb_on = bool(cs.get("owner_fallback_enabled", True))
        music_on = False
        global_img_on = self.config.image_enabled if image_enabled is None else bool(image_enabled)
        img_on = global_img_on and (is_private or bool(cs.get("image_enabled", True)))
        grp_cd_override = int(cs.get("proactive_cooldown_sec", -1)) if cs else -1
        eff_group_cd = grp_cd_override if grp_cd_override >= 0 else self.config.group_proactive_cooldown_sec

        # 0. 私聊权限控制（主人始终可用）
        if is_private and not is_owner:
            if not allow_private_chat or private_owner_only:
                return GateDecision("ignore", "private_restricted")

        # 1. 点歌与今日推荐指令（除非全群静音或本群关闭点歌）
        if music_on and (is_private or not eff_muted):
            song_hit = extract_song_query(clean)
            if song_hit:
                q, instant = song_hit
                return GateDecision("song", "song_command", query=q, instant_song=instant)
            if DAILY_CMD_RE.match(clean):
                return GateDecision("daily", "daily_command")

        # 1.5 AI 生图指令（开启生图且未静音）
        if img_on and (is_private or not eff_muted):
            m_draw = DRAW_CMD_RE.match(clean)
            if m_draw:
                dq = " ".join(m_draw.group(1).split())[:500]
                if dq:
                    return GateDecision("draw", "draw_command", query=dq)

        # 2. 私聊直接回复
        if is_private:
            m_ask = ASK_CMD_RE.match(clean)
            q = m_ask.group(1).strip() if m_ask else clean
            return GateDecision("reply_direct", "private_chat", query=q)

        # 3. 群静音或本群关闭问答时仅记录不回复
        if eff_muted:
            return GateDecision("ignore", "chat_muted")
        if not qa_on:
            return GateDecision("ignore", "chat_qa_disabled")

        # 4. 显式 /ask、@柴柴、回复柴柴
        m_ask = ASK_CMD_RE.match(clean)
        if m_ask:
            return GateDecision("reply_direct", "ask_command", query=m_ask.group(1).strip())

        replying_bot = bot_id is not None and reply_to_user_id == bot_id
        calling_bot = mentions_bot(clean, bot_username, self.config.bot_aliases)
        if replying_bot or calling_bot:
            q = strip_bot_mention(clean, bot_username, self.config.bot_aliases)
            # 防止普通用户恶意连发 @ 刷屏（主人不受限）
            if not is_owner:
                with self._lock:
                    prev = self._last_user_reply.get((chat_id, user_id), 0.0)
                    if ts - prev < min(6, self.config.user_cooldown_sec):
                        return GateDecision("ignore", "direct_burst_limit")
            return GateDecision("reply_direct", "reply_bot" if replying_bot else "mention_bot", query=q)

        # 4.5 活跃话茬免 @ 自然续聊（包括刚跟柴柴对话的群友或主人紧接着追问）
        social_on = bool(social_chime_enabled and cs.get("social_chime_enabled", True))
        replying_other_human = (
            reply_to_user_id is not None and (bot_id is None or reply_to_user_id != bot_id)
        )
        mentions_someone_else = bool(_OTHER_MENTION_RE.search(clean)) and not mentions_bot_anywhere(
            clean, bot_username, self.config.bot_aliases
        )
        if (
            social_on
            and not clean.startswith("/")
            and not replying_other_human
            and not mentions_someone_else
            and len(clean) >= 3
            and clean.lower() not in _CHITCHAT_EXACT
        ):
            with self._lock:
                last_talk_ts, last_talk_uid = self._last_bot_talk.get(chat_id, (0.0, 0))
                last_usr = self._last_user_reply.get((chat_id, user_id), 0.0)
            dt_talk = ts - last_talk_ts
            if last_talk_ts > 0 and 0 <= dt_talk <= max(15, int(social_followup_window_sec)):
                if user_id == last_talk_uid and (is_owner or ts - last_usr >= 2.0):
                    if is_owner:
                        self.note_owner_activity(chat_id, ts)
                    return GateDecision("followup_candidate", "active_thread_followup", query=clean)
                if not is_owner and dt_talk <= 35.0 and looks_like_question(clean):
                    return GateDecision("followup_candidate", "thread_bystander_followup", query=clean)

        # 4.8 句中随口提到柴柴（如「问了一圈也就柴柴懂这个梗」，含主人句中提及）→ 真人群友竖起耳朵接话
        if (
            social_on
            and not clean.startswith("/")
            and not replying_other_human
            and mentions_bot_anywhere(clean, bot_username, self.config.bot_aliases)
        ):
            with self._lock:
                last_usr = self._last_user_reply.get((chat_id, user_id), 0.0)
            if is_owner or ts - last_usr >= min(8, self.config.user_cooldown_sec):
                if is_owner:
                    self.note_owner_activity(chat_id, ts)
                return GateDecision("buddy_chime_candidate", "casual_mention", query=clean)

        # 5. 主人自己说话（且未喊柴柴、未在句中提柴柴、非紧接续聊）→ 记录主人活跃并保持安静
        if is_owner:
            self.note_owner_activity(chat_id, ts)
            return GateDecision("ignore", "owner_speaking")

        # 6. 其他斜杠命令（可能是别的机器人）→ 忽略
        if clean.startswith("/"):
            return GateDecision("ignore", "other_command")

        # 7. 有人 @主人 或回复主人并提问 → 延时等待主人回复，超时才暖场初答
        at_owner = mentions_owner(
            clean, entities, self.config.owner_tg_ids, self.config.owner_usernames, reply_to_user_id
        )
        if at_owner:
            if not owner_fb_on:
                return GateDecision("ignore", "chat_owner_fallback_disabled")
            if looks_like_question(clean) or (has_domain_keyword(clean) and len(clean) >= 8):
                return GateDecision("wait_owner", "mention_owner_question", query=clean)
            return GateDecision("ignore", "mention_owner_non_question")

        # 8. 未 @ 任何人：官方群优先检查领域产品答疑 proactive_candidate
        if proactive_on and len(clean) >= 6 and clean.lower() not in _CHITCHAT_EXACT:
            if looks_like_question(clean) and has_domain_keyword(clean):
                with self._lock:
                    last_owner = self._last_owner_msg.get(chat_id, 0.0)
                    last_grp = self._last_group_proactive.get(chat_id, 0.0)
                    last_usr = self._last_user_reply.get((chat_id, user_id), 0.0)
                if not (self.config.owner_active_quiet_sec > 0 and ts - last_owner < self.config.owner_active_quiet_sec):
                    if ts - last_grp >= eff_group_cd and ts - last_usr >= self.config.user_cooldown_sec:
                        return GateDecision("proactive_candidate", "domain_question", query=clean)

        # 9. 真人群友眼力见儿主动搭腔（全领域：吐槽、热梗、提问求助、新瓜链接）
        if social_on and not mentions_someone_else:
            if len(clean) < 6 or clean.lower() in _CHITCHAT_EXACT:
                return GateDecision("ignore", "too_short_or_chitchat")
            liveliness = str(cs.get("social_liveliness") or "medium").strip().lower()
            base_cd = max(15, int(social_chime_cooldown_sec))
            low_clean = clean.lower()
            is_q = looks_like_question(clean)
            has_vibe = any(sig in low_clean for sig in _SOCIAL_VIBE_SIGNALS)
            if liveliness == "high":
                eff_social_cd = max(20, int(base_cd * 0.45))
                eligible = True
            elif liveliness == "low":
                eff_social_cd = max(60, int(base_cd * 2.2))
                eligible = is_q and len(clean) >= 8 and not replying_other_human
            else:
                eff_social_cd = base_cd
                eligible = (is_q or has_vibe) and not (replying_other_human and not is_q)
            if not eligible:
                return GateDecision("ignore", "no_social_vibe")
            with self._lock:
                last_sc = self._last_social_chime.get(chat_id, 0.0)
                if ts - last_sc < eff_social_cd:
                    return GateDecision("ignore", "social_chime_cooldown")
                last_usr = self._last_user_reply.get((chat_id, user_id), 0.0)
                if ts - last_usr < min(15, self.config.user_cooldown_sec):
                    return GateDecision("ignore", "user_cooldown")
            return GateDecision("buddy_chime_candidate", "social_vibe", query=clean)

        if not proactive_on:
            return GateDecision("ignore", "proactive_disabled")
        if len(clean) < 6 or clean.lower() in _CHITCHAT_EXACT:
            return GateDecision("ignore", "too_short_or_chitchat")
        if not (looks_like_question(clean) and has_domain_keyword(clean)):
            return GateDecision("ignore", "not_domain_question")
        with self._lock:
            last_owner = self._last_owner_msg.get(chat_id, 0.0)
            if self.config.owner_active_quiet_sec > 0 and ts - last_owner < self.config.owner_active_quiet_sec:
                return GateDecision("ignore", "owner_recently_active")
            last_grp = self._last_group_proactive.get(chat_id, 0.0)
            if ts - last_grp < eff_group_cd:
                return GateDecision("ignore", "group_proactive_cooldown")
            last_usr = self._last_user_reply.get((chat_id, user_id), 0.0)
            if ts - last_usr < self.config.user_cooldown_sec:
                return GateDecision("ignore", "user_cooldown")
        return GateDecision("proactive_candidate", "domain_question", query=clean)
