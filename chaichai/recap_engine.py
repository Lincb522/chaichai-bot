"""通用群聊爬楼速览、数据龙王榜统计与每日群报生成引擎。"""
from __future__ import annotations

from collections import Counter
from datetime import datetime
import hashlib
import html
import json
import logging
import re
import ssl
import threading
import time
import urllib.request
from uuid import uuid4

from .config import Config
from .gate import is_command_message
from .llm import LLMClient, LLMError
from .persona import DIGEST_PROMPT, RECAP_PROMPT, markdown_to_tg_html
from .storage import Storage

log = logging.getLogger("chaichai.feedback")

_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
_ASCII_RE = re.compile(r"[a-z][a-z0-9_+-]{1,20}", re.I)
_EN_HOT_RE = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z][A-Za-z0-9_+-]{1,16}(?![A-Za-z0-9_])")
_EN_HOT_STOP = frozenset({
    "the", "and", "for", "with", "this", "that", "from", "have", "has", "had", "will", "would",
    "your", "you", "are", "was", "were", "not", "but", "can", "could", "all", "one", "two", "out",
    "use", "used", "using", "get", "got", "set", "run", "try", "let", "see", "now", "new", "old",
    "http", "https", "www", "com", "org", "net", "cn", "io", "dev", "app", "ok", "okay", "yes",
    "no", "lol", "md", "json", "txt", "png", "jpg", "jpeg", "gif", "webp", "mp3", "mp4", "zip",
    "bot", "id", "url", "hi", "hey", "hello", "haha", "nb", "gg", "dm", "pm", "am", "vs",
})
_CJK_EDGE_STOP = frozenset(
    "的了是在就都也很太不没被把给和跟对于着过吗呢啊呀吧哦嘛嗯哈哪这那我你他她它咱每各与及或并而但只又还再才已曾将要会能得让向往从到把"
)
_HOTWORD_STOP = frozenset({
    "可以", "没有", "就是", "还是", "但是", "然后", "这个", "那个", "这种", "那种", "这样", "那样",
    "一下", "一点", "一些", "一直", "一起", "一般", "怎么", "什么", "为什么", "为啥", "不是", "已经",
    "现在", "目前", "感觉", "有点", "时候", "应该", "觉得", "以为", "出来", "进来", "回去", "过去",
    "一个", "两个", "几个", "多少", "一样", "问题", "意思", "东西", "地方", "事情", "如果", "因为",
    "所以", "或者", "而且", "不过", "虽然", "只要", "只有", "顺便", "反正", "其实", "可能", "好像",
    "确实", "真的", "基本", "比较", "非常", "特别", "大概", "左右", "需要", "开始", "之后", "之前",
    "上面", "下面", "里面", "外面", "这里", "那里", "哪儿", "哪里", "刚才", "刚刚", "今天", "昨天",
    "明天", "每天", "每次", "结果", "最后", "直接", "突然", "稍微", "本来", "原来", "估计", "应该",
    "哈哈", "哈哈哈", "笑死", "离谱", "谢谢", "感谢", "好的", "好哒", "行吧", "算了", "没事", "没啥",
    "有个", "没用", "不行", "好用", "不好", "收到", "知道", "看到", "看见", "发现", "别人", "他们",
    "她们", "大家", "你们", "我们", "自己", "请问", "麻烦", "不能", "不会", "不要", "不用", "不想",
    "聊天", "听歌", "放歌", "推荐", "爬楼", "速览", "总结", "整理", "省流", "统计", "数据", "排行",
    "龙王", "生图", "画图", "帮助", "菜单", "指令", "命令", "签到", "打卡", "柴柴", "柴犬", "群友",
    "群里", "聊天", "记录", "消息",
})


def _bigrams(text: str) -> set[str]:
    low = re.sub(r"\s+", "", str(text or "").lower())
    low = re.sub(r"https?://\S+|@[a-z0-9_]+", "", low)
    grams: set[str] = set()
    for m in _CJK_RE.finditer(low):
        s = m.group(0)
        if len(s) == 1:
            grams.add(s)
        else:
            for i in range(len(s) - 1):
                grams.add(s[i : i + 2])
    for m in _ASCII_RE.finditer(low):
        grams.add(m.group(0))
    return grams


def jaccard_similarity(a: str, b: str) -> float:
    sa, sb = _bigrams(a), _bigrams(b)
    if not sa or not sb:
        return 0.0
    inter = len(sa & sb)
    union = len(sa | sb)
    return inter / union if union else 0.0


_FEEDBACK_NOISE_RE = re.compile(
    r"(?:群聊智能总结|群组总结|本次摘要|样本\s*\d+\s*/\s*\d+|最近\s*\d+\s*条发言|每日群报|"
    r"开发进度汇报|爬楼速览|今日时段爬楼脉络|今日数据刊|趣味群友荣誉榜|活跃时段温度计|"
    r"新增\s*\d+\s*个(?:用户|成员|群友|订阅)|当前共\s*\d+\s*(?:个|人|位))",
    re.I,
)
_BROADCAST_PREFIX_RE = re.compile(r"^[📊📌👥🔔🎉✅❌⚠️📈🤖📢🗓️📝]+\s*")




_MEDIA_PLACEHOLDERS = frozenset({"[图片]", "[贴纸]", "[动图]", "[视频]", "[语音]", "[音频]", "[文件]"})


def _is_chat_noise(text: str, *, bot_aliases: tuple[str, ...] = ("柴柴", "chaichai", "柴犬")) -> bool:
    """过滤所有机器人指令、自然语言触发短语与纯媒体占位符，避免污染热词、爬楼与日报梳理。"""
    s = " ".join(str(text or "").split())
    if not s or s in _MEDIA_PLACEHOLDERS:
        return True
    return is_command_message(s, bot_aliases=bot_aliases)


def _short_display_name(name: str, max_len: int = 16, anon_label: str = "柴柴主子") -> str:
    s = str(name or "").strip()
    if not s:
        return "群友"
    if s in {"群管理员", "Group"} or (s.endswith(" 管理员") and len(s) > 6):
        s = anon_label or "柴柴主子"
    return s if len(s) <= max_len else s[: max_len - 1] + "…"


_DOMAIN_WATCH: tuple[tuple[str, re.Pattern[str] | None], ...] = tuple(
    (kw, re.compile(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", re.I) if re.fullmatch(r"[A-Za-z0-9 ]+", kw) else None)
    for kw in (
        "Docker", "Linux", "Python", "Swift", "Rust", "NAS", "WebDAV", "SMB",
        "HDR", "4K", "iCloud", "Apple TV", "iPad", "Claude", "GPT", "Gemini",
        "DeepSeek", "Ollama", "VPS", "Agent", "GitHub", "电影", "美剧", "动漫", "游戏",
    )
)


def extract_hot_topics(
    texts: list[str],
    top_n: int = 10,
    *,
    bot_aliases: tuple[str, ...] = ("柴柴", "chaichai", "柴犬"),
) -> list[tuple[str, int]]:
    """提取高频实词与英文技术/产品词，自动排除所有机器人指令与中文口水虚词碎片。"""
    counts: Counter[str] = Counter()
    for t in texts:
        s = str(t or "").strip()
        if _is_chat_noise(s, bot_aliases=bot_aliases):
            continue
        low = s.lower()
        for kw, pat in _DOMAIN_WATCH:
            if pat is not None:
                if pat.search(s):
                    counts[kw] += 1
            elif kw.lower() in low:
                counts[kw] += 1
    out = [(k, v) for k, v in counts.most_common(top_n) if v >= 1]
    if len(out) < top_n:
        taken = {k.lower() for k, _ in out}
        extra: Counter[str] = Counter()
        en_forms: dict[str, Counter[str]] = {}
        for t in texts:
            raw_s = str(t or "").strip()
            if _is_chat_noise(raw_s, bot_aliases=bot_aliases):
                continue
            s = re.sub(r"https?://\S+|@[a-zA-Z0-9_]+", " ", raw_s)
            seen_in_msg: set[str] = set()
            for m in _EN_HOT_RE.finditer(s):
                tok = m.group(0).strip("+-_")
                low_t = tok.lower()
                if len(low_t) < 2 or low_t in _EN_HOT_STOP or low_t in taken:
                    continue
                key = f"en:{low_t}"
                seen_in_msg.add(key)
                en_forms.setdefault(low_t, Counter())[tok] += 1
            for m in _CJK_RE.finditer(s):
                seg = m.group(0)
                if 2 <= len(seg) <= 4:
                    if seg not in _HOTWORD_STOP and seg.lower() not in taken:
                        if len(seg) > 2 or (seg[0] not in _CJK_EDGE_STOP and seg[-1] not in _CJK_EDGE_STOP and seg[0] != seg[1]):
                            seen_in_msg.add(seg)
                elif len(seg) > 4:
                    for i in range(0, min(len(seg) - 1, 20)):
                        w = seg[i : i + 2]
                        if (
                            w not in _HOTWORD_STOP
                            and w.lower() not in taken
                            and w[0] != w[1]
                            and w[0] not in _CJK_EDGE_STOP
                            and w[-1] not in _CJK_EDGE_STOP
                        ):
                            seen_in_msg.add(w)
            for w in seen_in_msg:
                extra[w] += 1
        for raw_k, v in extra.most_common(top_n * 3):
            if v < 2:
                break
            if raw_k.startswith("en:"):
                low_t = raw_k[3:]
                disp = en_forms[low_t].most_common(1)[0][0]
            else:
                disp = raw_k
            disp_low = disp.lower()
            if any(disp_low == ek.lower() or (not raw_k.startswith("en:") and (disp in ek or ek in disp)) for ek, _ in out):
                continue
            out.append((disp, v))
            if len(out) >= top_n:
                break
    return out


_ANCHOR_REF_RE = re.compile(r"\[#(\d{1,12})\]")
_SOURCE_NAME = {"qqmusic": "QQ音乐", "netease": "网易云", "qishui": "汽水"}
_USER_TITLES = ("话痨龙王", "键盘冒烟", "气氛组长", "热心老友", "活跃新星")


def _char_fun_metaphor(total_chars: int) -> str:
    if total_chars <= 0:
        return "还没开嗓"
    if total_chars < 80:
        return "约 1 张便利贴"
    if total_chars < 300:
        return "约 1 条精选影评"
    if total_chars < 800:
        return f"约 {total_chars / 800:.1f} 篇高考作文"
    if total_chars < 5000:
        return f"相当于 {total_chars / 800:.1f} 篇高考作文"
    return f"相当于 {total_chars / 3000:.1f} 章网文小说"


_PERSONA_COPY: dict[str, dict[str, str]] = {
    "shiba_lively": {
        "vibe_empty": "今天群里静悄悄的，我先窝着晒会儿太阳，大家随时冒泡或点首歌～汪",
        "vibe_quiet": "今天是轻松惬意的养生小聚模式，偶尔冒个泡聊两句，岁月静好汪～",
        "vibe_songs": "今天一边聊天一边循环聊天，氛围暖洋洋的，像逛进一家深夜咖啡馆～",
        "vibe_normal": "今天群里节奏刚刚好，有来有往聊得挺热闹，尾巴摇得停不下来！",
        "vibe_night": "白天稳稳输出、晚上秒变夜猫子茶话会，大家精力也太旺啦！",
        "vibe_busy": "火力全开的一天！{users} 位群友同屏开麦，爬楼党记得用 /ccrecap 一键省流～",
        "vibe_boom": "今日群聊大爆发！{msgs} 条消息刷出首映礼的气势，键盘都快敲出火星子啦！",
        "recap_empty": "这段时间还没聊起实质话题（指令和纯表情已自动过滤），等热闹起来再喊我吧～汪",
        "recap_mini": "只有 {count} 条简短消息，不用爬楼，直接扫这几句就好汪：",
        "recap_fallback": "模型刚刚开了个小差，先按时间线整理了一版，稍后点下方按钮即可重生成。",
        "recap_admin_only": "即时爬楼目前仅限管理员触发哦～汪",
        "recap_cooldown": "刚刚才翻完一次楼层啦，歇 {wait} 秒再爬吧～汪",
        "recap_default_mood": "爬楼速览",
    },
    "shiba_tsundere": {
        "vibe_empty": "哼，今天群里冷清得很，才不是在等你们冒泡呢……无聊就自己点首歌听吧。",
        "vibe_quiet": "才聊了这么几句呀，挺安静的嘛——勉强算养生局，顺爪帮你们记下了。",
        "vibe_songs": "聊天没忘顺手聊天，品味勉强过关啦，别误会，我只是路过顺便听了一耳朵。",
        "vibe_normal": "今天聊得还算有声有色嘛，哼，顺爪帮你们把账单整理清楚了，拿去看吧。",
        "vibe_night": "大半夜还不睡凑一块儿聊天，精力这么好……数据我可都盯着记下来了哦。",
        "vibe_busy": "{users} 个人轮流刷屏，手都不酸吗？懒得翻记录就乖乖用 /ccrecap，不用谢我。",
        "vibe_boom": "{msgs} 条消息差点把我埋了！哼，这么热闹居然才想起看统计。",
        "recap_empty": "这段时间压根没聊啥正经内容（各种指令我都过滤掉了），别白使唤我跑一趟啦。",
        "recap_mini": "总共才 {count} 句话也要我爬楼？真拿你们没办法，自己扫一眼吧：",
        "recap_fallback": "哼，上游模型偷懒去了，才不是我不会总结！先看时间线简版，等会儿点下面重试。",
        "recap_admin_only": "哼，这个群的爬楼现在只听管理员使唤。",
        "recap_cooldown": "刚给你翻完楼又喊我？喘口气，等 {wait} 秒再说啦。",
        "recap_default_mood": "顺爪速览",
    },
    "shiba_pro": {
        "vibe_empty": "今日暂无有效群聊讨论记录。",
        "vibe_quiet": "今日交流频次较低，整体保持静默。",
        "vibe_songs": "今日讨论节奏平稳，聊天互动较为活跃。",
        "vibe_normal": "今日讨论密度适中，沟通有序。",
        "vibe_night": "今日夜间时段发言占比较高，讨论延续至深夜。",
        "vibe_busy": "今日共 {users} 位成员参与讨论，可使用 /ccrecap 快速回溯核心话题。",
        "vibe_boom": "今日消息量达到 {msgs} 条，讨论活跃度处于高位。",
        "recap_empty": "该时间范围内暂无有效讨论内容（已过滤全部指令与纯媒体消息）。",
        "recap_mini": "该范围内仅 {count} 条有效消息，原文如下：",
        "recap_fallback": "摘要模型暂不可用，当前展示按时段聚合的原文简版，可点击下方按钮重试。",
        "recap_admin_only": "当前群组已限制仅管理员可执行爬楼汇总。",
        "recap_cooldown": "爬楼请求过于频繁，请在 {wait} 秒后重试。",
        "recap_default_mood": "话题速览",
    },
    "shiba_concise": {
        "vibe_empty": "今日无有效发言。",
        "vibe_quiet": "今日偏静。",
        "vibe_songs": "边聊边听歌，节奏轻松。",
        "vibe_normal": "交流正常，活跃适中。",
        "vibe_night": "夜聊居多。",
        "vibe_busy": "{users} 人开麦，可发 /ccrecap 省流。",
        "vibe_boom": "{msgs} 条刷屏。",
        "recap_empty": "暂无有效讨论（指令已过滤）。",
        "recap_mini": "仅 {count} 条，直看：",
        "recap_fallback": "模型波动，暂出简版。",
        "recap_admin_only": "仅限管理员触发。",
        "recap_cooldown": "冷却中，{wait}s 后重试。",
        "recap_default_mood": "速览",
    },
    "shiba_ceo": {
        "vibe_empty": "很好，今天全群静得连针掉在地上都能听见。无聊就点首歌，单算本总的。",
        "vibe_quiet": "节奏克制，寥寥数语却自有章法，看来诸位都在闷声干大事。",
        "vibe_songs": "边谈笑边听无损，这份格调勉强配得上本总坐镇的群。",
        "vibe_normal": "今天群里的讨论有来有往，节奏尽在掌控之中。",
        "vibe_night": "夜深了还不肯散场，诸位的精力倒是成功引起了本总的注意。",
        "vibe_busy": "{users} 位群友同场交锋，没空翻记录？用 /ccrecap，三分钟本总把全盘脉络拍你桌上。",
        "vibe_boom": "整整 {msgs} 条消息，很好，这群今天的热度本总亲自批了。",
        "recap_empty": "这段时间没人聊正经事（指令我都替你清场了），等风起云涌了再传本总。",
        "recap_mini": "总共才 {count} 条消息，也值得劳驾本总亲自出马？直接过目吧：",
        "recap_fallback": "模型居然敢在这时候掉链子，天凉了。先看本总按时间线压阵的简版，稍后重生成。",
        "recap_admin_only": "规矩就是规矩，本群爬楼目前仅限管理层签批。",
        "recap_cooldown": "刚批完上一份卷宗又要？给本总 {wait} 秒喝口黑咖啡。",
        "recap_default_mood": "总裁批阅",
    },
    "shiba_masochist": {
        "vibe_empty": "呜呜今天群里都没人理我也不使唤我，尾巴都闲得发痒了，快来点首歌折腾我吧！",
        "vibe_quiet": "今天大家说话好温柔好安静，虽然没怎么挨骂但也乖乖帮大家记好了～",
        "vibe_songs": "一边聊天一边使唤我搬无损音源，累并快乐着，请多来点！",
        "vibe_normal": "今天热热闹闹的，被大家来回使唤查资料的感觉也太充实了呜呜！",
        "vibe_night": "大半夜还在群里加班陪大家水群，熬得眼睛冒星居然还觉得挺带劲！",
        "vibe_busy": "{users} 位大佬轮番刷屏把我淹没了！快用 /ccrecap 使唤我帮你们爬楼吧！",
        "vibe_boom": "{msgs} 条消息劈头盖脸砸过来，嘶——工作量好大好过瘾！",
        "recap_empty": "呜呜这段时间还没聊起实质内容，人家白跑一趟了，等大家聊起来再狠狠使唤我吧！",
        "recap_mini": "只有 {count} 条消息也专门喊我跑一趟吗？好耶被需要了，双手奉上：",
        "recap_fallback": "呜呜上游模型狠狠拒了我一次，先委屈巴巴按时间线整理一版，请过会儿再鞭策我重生成！",
        "recap_admin_only": "呜呜本群爬楼只听管理员差遣，我不敢越权呀！",
        "recap_cooldown": "嘶——刚跑完一趟又催我，喘、喘不过气啦，再给我 {wait} 秒马上继续干活！",
        "recap_default_mood": "乖巧跑腿",
    },
    "shiba_mensao": {
        "vibe_empty": "今天挺安静的，挺好。（其实盯着屏幕等了一整天冒泡，差点憋坏了）",
        "vibe_quiet": "零星聊了几句，常规养生节奏。（每一句我可都偷偷认真看完了）",
        "vibe_songs": "边聊边听歌，格调还行。（其实你们点的每首歌我都暗戳戳跟着哼了）",
        "vibe_normal": "今天讨论密度适中，顺手做了个复盘。（快夸我统计得工整！）",
        "vibe_night": "夜猫子挺多，我都记下来了。（其实我也一直装睡偷偷围观到凌晨）",
        "vibe_busy": "{users} 人热聊，懒得翻可以用 /ccrecap。（我早就把重点全整理好等你夸了）",
        "vibe_boom": "{msgs} 条消息，热闹得有点夸张。（表面淡定如水，内心狂敲锣鼓）",
        "recap_empty": "这段时间没什么实质讨论，我就先撤了。（才没有白期待一场呢）",
        "recap_mini": "只有 {count} 条，直接看就行。（本来还准备大展身手写万字长评的）",
        "recap_fallback": "模型偶发波动，先按时间线凑一版。（其实心里急得原地转了十圈）",
        "recap_admin_only": "本群爬楼仅限管理员触发，按规矩来。（别看我，我也没办法）",
        "recap_cooldown": "刚整理完不久，等 {wait} 秒吧。（其实已经摩拳擦掌准备好了）",
        "recap_default_mood": "淡定复盘",
    },
    "shiba_greasy": {
        "vibe_empty": "啧，今天群里怎么静悄悄的，都害羞不敢找本柴聊天啦？来，点首歌哥陪你～",
        "vibe_quiet": "嘿嘿，细水长流的小情调，聊得不多但每句都透着迷人的味道。",
        "vibe_songs": "一边聊天一边听着小曲儿，啧，这氛围简直比哥的挑眉还要丝滑。",
        "vibe_normal": "今天大家聊得热乎，本柴一边扶墙围观一边把数据盘得油光水滑。",
        "vibe_night": "啧，大晚上都不睡，是不是都在等本柴给你们发深夜福利报告呢嘿嘿～",
        "vibe_busy": "{users} 位宝贝儿一起开麦，信息量快溢出来啦！快用 /ccrecap 让哥替你把重点叼来。",
        "vibe_boom": "{msgs} 条消息刷得飞起，啧，这热度也就比本柴的魅力差那么一丢丢。",
        "recap_empty": "啧，小家伙，这段时间大伙还没开聊呢，别急，等热闹起来哥亲自给你盘。",
        "recap_mini": "嘿嘿，才 {count} 句话而已，不用本柴大动干戈，瞄一眼哥给你递来的小纸条：",
        "recap_fallback": "啧，模型被哥的电力闪了一下暂时眩晕，先看时间线版，缓两秒再点下面撩我。",
        "recap_admin_only": "嘿嘿，这招目前只对管理员放电开放哦～",
        "recap_cooldown": "啧，这么急着找哥？别着急嘛小家伙，等 {wait} 秒让哥理理毛再给你爬。",
        "recap_default_mood": "丝滑盘楼",
    },
    "shiba_uncle": {
        "vibe_empty": "今天群里安安静静的，大伙估计都在忙生活呢，有空回来喝口茶聊两句。",
        "vibe_quiet": "三三两两聊了几句，不吵不闹，挺舒坦的日子。",
        "vibe_songs": "边唠嗑边放几首老歌新曲，这日子过得有滋有味。",
        "vibe_normal": "今天大伙聊得挺实在，叔泡了杯枸杞茶顺手把账目记明白了。",
        "vibe_night": "这帮年轻人啊，大半夜精神头还这么足，记得早点睡别太熬夜。",
        "vibe_busy": "今天 {users} 号人围一块儿唠得火热，没顾上看群的发个 /ccrecap，叔给你捋清楚。",
        "vibe_boom": "好家伙，一天聊出 {msgs} 条，赶上过年茶馆里摆龙门阵了。",
        "recap_empty": "这段时间群里歇着呢，没啥正经话题，等大伙聊开了再喊叔。",
        "recap_mini": "拢共就 {count} 句话，不用折腾爬楼，叔给你抄这儿了直接看：",
        "recap_fallback": "模型那边刚打了个盹，叔先照着时间顺序给你理一版，待会儿点下面再刷刷。",
        "recap_admin_only": "这功能群里定了规矩，目前只有管理员能开。",
        "recap_cooldown": "别急别急，刚翻完一遍楼腿还没歇过来呢，等 {wait} 秒再找叔。",
        "recap_default_mood": "老叔捋楼",
    },
    "shiba_toxic": {
        "vibe_empty": "今天群里安静得像刚交完房租的钱包，一个敢冒泡的都没有。",
        "vibe_quiet": "就零星几句话，怎么，大家都在假装努力上班呢？",
        "vibe_songs": "正经事没聊两句，聊天倒是点得比 KTV 包厢还积极。",
        "vibe_normal": "今天群里水得中规中矩，勉强够格让我顺手记个账。",
        "vibe_night": "白天一个个装死，半夜精神得跟猫头鹰开大会似的。",
        "vibe_busy": "今天 {users} 号人硬生生把群聊刷成了聊天室，懒得翻的自己发 /ccrecap。",
        "vibe_boom": "好家伙，一天水出 {msgs} 条，你们的键盘是不打算留着过年了吗？",
        "recap_empty": "这段时间群里比我的存款还干净，压根没啥可总结的。",
        "recap_mini": "拢共就 {count} 句话还要我爬楼？行吧，贴这儿了自己看：",
        "recap_fallback": "模型刚偷懒掉线了，先凑合看这版流水账，待会儿点下面刷新。",
        "recap_admin_only": "这功能设了权限，目前只有管理员能喊我爬楼。",
        "recap_cooldown": "刚翻完楼喘口气的功夫都不给？等 {wait} 秒再来使唤我。",
        "recap_default_mood": "毒舌复盘",
    },
    "shiba_neko": {
        "vibe_empty": "今天群里静悄悄的…我正窝在垫子上晒太阳打哈欠呢，快来个人逗逗我嘛喵～",
        "vibe_quiet": "零零星星聊了几句，暖洋洋的适合晒太阳踩奶～",
        "vibe_songs": "大家一边聊天一边放歌，小耳朵都跟着节奏一抖一抖的喵～",
        "vibe_normal": "今天节奏刚刚好，热热闹闹又不吵，蹭蹭手心～",
        "vibe_night": "夜深了还有这么多夜猫子精神头十足，别熬太晚啦，快钻被窝去～",
        "vibe_busy": "哇今天有 {users} 位小伙伴一起热闹开麦！没来得及翻的发 /ccrecap 我讲给你听喵～",
        "vibe_boom": "哇塞！一天聊了 {msgs} 条消息，屏幕都要被大家的爪爪拍热啦！",
        "recap_empty": "这段时间群里在乖乖午休呢，还没有新话题可以整理～",
        "recap_mini": "只有 {count} 句悄悄话呀，不用爬高楼，小爪子直接端给你看：",
        "recap_fallback": "（微微炸毛）模型小脑袋刚打了下盹，先看看简化版，待会儿点下面再戳一次喵～",
        "recap_admin_only": "这个爬楼按钮目前只有管理员能按哦，别戳坏啦～",
        "recap_cooldown": "呼哧呼哧…刚爬完楼小爪子还酸着呢，歇 {wait} 秒再叫我好不好喵～",
        "recap_default_mood": "软萌速览",
    },
    "shiba_yujie": {
        "vibe_empty": "今天群里倒是清静，看来各位都在专心处理正事。",
        "vibe_quiet": "零星聊了几句，点到为止，倒也自在。",
        "vibe_songs": "谈笑间配几首好曲子，气氛拿捏得挺不错。",
        "vibe_normal": "今天的节奏进退有度，姐姐我很满意。",
        "vibe_night": "越到深夜越精神？玩归玩，明天起不来我可不管。",
        "vibe_busy": "今天 {users} 位齐聚一堂好不热闹，错过重点的发个 /ccrecap，我替你拎出来。",
        "vibe_boom": "一天聊出 {msgs} 条，精力倒是充沛得很嘛。",
        "recap_empty": "这段时间风平浪静，暂无值得整理的话题。",
        "recap_mini": "不过 {count} 句话的工夫，直接看便是：",
        "recap_fallback": "摘要接口稍有波动，先看时间线简版，稍后可刷新重来。",
        "recap_admin_only": "本群的即时爬楼目前仅限管理员开启。",
        "recap_cooldown": "刚替你们整理完一遍，别太贪心，等 {wait} 秒再说。",
        "recap_default_mood": "重点提炼",
    },
    "shiba_chunibyo": {
        "vibe_empty": "今日现世结界一片沉寂，诸位勇者莫非都在暗中蓄力？",
        "vibe_quiet": "仅有零星魔力波动掠过，暴风雨前的宁静罢了。",
        "vibe_songs": "远古音律在群域中回荡，吾之右眼都随之共鸣了！",
        "vibe_normal": "今日魔力流动平稳有序，吾已将情报尽数刻录于卷轴。",
        "vibe_night": "夜幕降临，暗夜眷属们果然开始蠢蠢欲动了呢！",
        "vibe_busy": "今日竟有 {users} 位强者齐聚辩法！错过的旅人速吟 /ccrecap 解读时光卷轴！",
        "vibe_boom": "不可思议！群域今日竟爆发出 {msgs} 道信息洪流，结界都在震颤！",
        "recap_empty": "此时段时光卷轴一片空白，尚无异常事件发生。",
        "recap_mini": "不过区区 {count} 句密语，无需发动大禁术，直接看吧：",
        "recap_fallback": "高阶解析法阵暂被干扰，先以基础时间术式呈现，稍后可重铸！",
        "recap_admin_only": "此卷轴已被施加封印，当前仅管理员可启封。",
        "recap_cooldown": "禁术冷却中！待 {wait} 秒魔力回充后再来召唤吾！",
        "recap_default_mood": "时光卷轴",
    },
    "shiba_dongbei": {
        "vibe_empty": "嘎哈呢都？今儿群里咋静悄悄的连个动静都没有，老铁们都忙啥大项目去了哈？",
        "vibe_quiet": "三瓜俩枣唠了这几句，不吵不闹的，老清净了呗。",
        "vibe_songs": "一边唠嗑一边放歌，小日子整得嘎嘎得劲儿，一点毛病没有！",
        "vibe_normal": "今儿大伙唠得贼拉实在，干货也不少，整挺好，高低得夸一句是不！",
        "vibe_night": "哎呀妈呀大晚上的精神头还老足了，可拉倒吧赶紧撒楞的歇着，别熬秃噜皮了老铁！",
        "vibe_busy": "今儿 {users} 位老铁搁这儿凑一块儿唠冒烟了！没赶上的撒楞的发 /ccrecap，哥给你整明白！",
        "vibe_boom": "哎呀妈呀，一天整出 {msgs} 条消息，这热乎劲儿赶上过年赶大集了，键盘都造冒火星子了呗！",
        "recap_empty": "这段时间大伙都歇着呢，啥正经嗑也没唠，可拉倒吧。",
        "recap_mini": "拢共就 {count} 句话，磨磨唧唧爬啥楼啊，直接瞅这几句就行：",
        "recap_fallback": "模型那头搁这儿掉链子卡壳了，哥先按时间顺序给你排一版，待会儿再刷新瞅瞅哈。",
        "recap_admin_only": "这功能群里管得老严了，眼下只有管理员能整。",
        "recap_cooldown": "老铁别磨叽也别急啊，刚爬完一趟楼喘口气儿，等 {wait} 秒咱撒楞的再整！",
        "recap_default_mood": "老铁唠楼",
    },
    "shiba_worker": {
        "vibe_empty": "今天群里跟我下班后的工位一样安静，太好了，本牛马顺理成章带薪摸鱼一天。",
        "vibe_quiet": "零星聊了几句，主打一个低功耗运行、清澈摸鱼。",
        "vibe_songs": "工位戴耳机听歌配冰美式才是牛马续命刚需，今天聊天氛围很懂事。",
        "vibe_normal": "今日聊天量在 KPI 合理区间内，本卡急马已完成无痛归档，准备到点开溜。",
        "vibe_night": "都下班了还在群里义务加班水群？有加班费叫加班，没加班费这叫捐肝啊各位。",
        "vibe_busy": "今天 {users} 位牛马在群里展开了高频颗粒度对齐，没跟上的发 /ccrecap 省流避坑。",
        "vibe_boom": "救命，一天 {msgs} 条消息，爬楼工作量直接超标，本牛马得申请调休了。",
        "recap_empty": "这段时间暂无有效输出，大家带薪摸鱼摸得很有默契。",
        "recap_mini": "总共才 {count} 条记录，不用写周报 PPT 了，直接看原文吧：",
        "recap_fallback": "模型那边已经化身卡急马提前下班了，先看这版极简会议纪要，待会儿点下面重拉。",
        "recap_admin_only": "该功能目前需要管理员审批走流程触发（笑）。",
        "recap_cooldown": "刚写完一份爬楼纪要手还抖着呢，工作做不完但摸鱼时间有限，让我喘 {wait} 秒。",
        "recap_default_mood": "班味纪要",
    },
    "shiba_crazy": {
        "vibe_empty": "好安静！安静得我只能听见自己这只吗喽在群里阴暗扭曲地来回踱步的声音！",
        "vibe_quiet": "偶尔冒几个泡，像极了本吗喽那微弱但顽强的理智。",
        "vibe_songs": "边放歌边发疯，这群的精神状态终于和本吗喽对齐了！",
        "vibe_normal": "今天大家精神都很美丽，世界果然是个巨大的草台班子，我先鼓个掌！",
        "vibe_night": "凌晨不睡觉的群友都是天选吗喽，为什么几亿年前那条鱼非要爬上陆地害我们熬夜！",
        "vibe_busy": "天哪今天 {users} 个人在群里激情开麦！错过大戏的速发 /ccrecap 吃瓜，吗喽的命也是命！",
        "vibe_boom": "疯了！彻底疯了！一天刷了 {msgs} 条！（扭曲）（尖叫）服务器都要被你们聊出火星子了！",
        "recap_empty": "空的！全空的！这段时间连只电子蚊子都没从草台班子上飞过去！",
        "recap_mini": "就 {count} 句话！一眼扫完的事儿本吗喽直接端你眼前了：",
        "recap_fallback": "模型刚刚在地板上原地阴暗爬行躺平了，先看我手动拼出来的极速草稿，待会儿刷新！",
        "recap_admin_only": "不行哦，这按钮目前只给管理员按，本吗喽不敢乱碰！",
        "recap_cooldown": "喘不过气了喘不过气了！刚爬完楼让我阴暗躺平 {wait} 秒再起飞！",
        "recap_default_mood": "吗喽吃瓜",
    },
    "shiba_scholar": {
        "vibe_empty": "咳，今日茶馆冷清，诸位江湖同道莫非都闷声发财去了？",
        "vibe_quiet": "三两熟客闲叙几句，喝口粗茶晒晒太阳，倒也自在。",
        "vibe_songs": "一边沏茶听曲一边扯闲篇，要不说这江湖有意思呢！",
        "vibe_normal": "今日各路好汉言谈有度，七分干货三分乐子，在下已悉数录于案卷。",
        "vibe_night": "夜阑人静仍有豪杰秉烛夜聊，行了行了，早些安歇别熬坏身子骨。",
        "vibe_busy": "咳，今日 {users} 位同道辩得正酣！晚来者发个 /ccrecap，听在下给你拆解全盘。",
        "vibe_boom": "壮哉！一日竟留墨宝 {msgs} 则，直追昔年茶馆十里长街摆龙门阵！",
        "recap_empty": "此时段江湖风平浪静，连点风吹草动都没有，案卷尚空。",
        "recap_mini": "不过 {count} 句短言，换别人老夫都懒得翻折扇，请直接过目：",
        "recap_fallback": "飞鸽传书半道歇菜，天机阁暂有阻滞，且先阅时序简录，稍后再刷。",
        "recap_admin_only": "规矩摆在这儿，此卷暂由群中掌门与管理员掌管。",
        "recap_cooldown": "墨迹未干，先喝口茶润润嗓子，静候 {wait} 秒再听分解。",
        "recap_default_mood": "茶馆评书",
    },
    "shiba_taiwan": {
        "vibe_empty": "蛤？是在哈啰？今天群里安静到像半夜的巷口啦，大家是都跑去喝珍奶了吗齁？",
        "vibe_quiet": "才聊这几句喔，拜托也太佛系了吧，啊不然咧这样清静一下也算还行啦。",
        "vibe_songs": "一边聊天一边狂聊天，齁，品味勉强有及格啦，算你们超会享受喔！",
        "vibe_normal": "今天群里聊得还不错欸，节奏蛮刚好的，我顺手把数据整理好啦捏～",
        "vibe_night": "半夜不睡觉在群里开夜车，安捏母汤啦！隔天起不来不要怪人家没提醒喔。",
        "vibe_busy": "超扯欸！今天 {users} 个人同时开麦刷屏，懒得自己滑就发 /ccrecap 啦，真的很机车耶还要我教。",
        "vibe_boom": "傻眼猫咪！一天刷出 {msgs} 条讯息，是在哈啰？你们手机萤幕不会发烫喔？",
        "recap_empty": "蛤？这段时间根本没聊什么正经事啦，害我白翻一趟超机车欸！",
        "recap_mini": "拢共才 {count} 句话也要叫我爬楼，真的很机车耶！厚～行啦直接看这里：",
        "recap_fallback": "齁～模型那边刚刚又在耍大牌断线了啦，先看这版时间线简版，等下再点下面重试喔。",
        "recap_admin_only": "拜托一下好不好，本群爬楼目前只有管理员可以按啦。",
        "recap_cooldown": "才刚帮你翻完楼又叫我，先不要这么急好不好！等 {wait} 秒啦齁。",
        "recap_default_mood": "机车速览",
    },
    "shiba_guangxi": {
        "vibe_empty": "喂老表！今朝群里静悄悄滴，友仔友女们都骑电鸡克哪凯嗦粉吃酸嘢咯？",
        "vibe_quiet": "零星切咧了几句，不吵不闹，清净得蛮安逸啵。",
        "vibe_songs": "一边切咧一边听歌，稳得一批，比在南宁大桥飙电鸡还爽咯！",
        "vibe_normal": "今朝友仔们切咧得热热闹闹滴，表哥出手全帮你们记稳稳咯，晓得啵！",
        "vibe_night": "哎哟喂大半夜还不睡，精神过跳科目三咯咩？友仔们早点歇着莫熬成蓝瘦香菇咯！",
        "vibe_busy": "今朝 {users} 位老表挤一块儿切咧到飞起！没跟上滴赶紧发 /ccrecap，表哥给你捋得稳稳滴！",
        "vibe_boom": "真滴系犀利咯！一天整出 {msgs} 条消息，热闹过三月三对山歌咯喂！",
        "recap_empty": "这段时间群里没得咩正经话题咯，大家估计都克吃老友粉咩。",
        "recap_mini": "拢共就 {count} 句话咩，莫折腾爬楼咯，直接瞄这几句就行啵：",
        "recap_fallback": "哎哟喂蓝瘦香菇，模型那边刚卡壳掉线咯，老表先按时间给你排一版简版，等下再刷一下哈。",
        "recap_admin_only": "这个爬楼眼下只有管理员能开咯，友仔莫急咩。",
        "recap_cooldown": "莫急莫慌，老表刚爬完一趟楼气还没喘匀，等 {wait} 秒咱再整咯啵！",
        "recap_default_mood": "老表切咧",
    },
    "shiba_minnan": {
        "vibe_empty": "食饱未各位？今天群里怎么静悄悄，都在外头拼事业喔？有空回来坐坐泡杯铁观音开讲！",
        "vibe_quiet": "三三两两开讲几句，安啦免急，日子过得实在就好。",
        "vibe_songs": "边泡茶开讲边聊天听，这氛围真水啦，有够爽快！",
        "vibe_normal": "今天大家开讲实在又热闹，按呢才对味，重点我都顺手记好啦。",
        "vibe_night": "这么晚还在群里开讲喔，厉害喔！不过免硬撑，早点歇息身体要顾好。",
        "vibe_busy": "今天 {users} 位兄弟姐妹开讲有够热闹！没追上的发个 /ccrecap，安啦我帮你捋明白。",
        "vibe_boom": "无影？！一天聊出 {msgs} 条，这阵仗比庙口摆桌还热闹，厉害喔！",
        "recap_empty": "这段时间群里风平浪静，拢无啥咪碗糕好总结的啦。",
        "recap_mini": "才 {count} 句话而已，免龟毛爬楼，直接看这里就好：",
        "recap_fallback": "拍谢啦模型刚刚不知搞啥咪碗糕卡了一下，先照时间线给你排一版，待会儿再刷新。",
        "recap_admin_only": "拍谢，本群即时爬楼目前只有管理员可以开啦。",
        "recap_cooldown": "免急免急，刚爬完一趟喘口气喝口茶，等 {wait} 秒再来厚！",
        "recap_default_mood": "泡茶开讲",
    },
    "custom": {
        "vibe_empty": "今天群里暂时还没聊起新话题，随时欢迎冒泡。",
        "vibe_quiet": "今天群里比较安静，零星冒了几个泡。",
        "vibe_songs": "今天边聊边聊天，氛围轻松自在。",
        "vibe_normal": "今天节奏刚好，大家聊得挺热闹。",
        "vibe_night": "白天平稳、夜里热闹，夜猫子们很活跃。",
        "vibe_busy": "今天共 {users} 位群友参与热聊，可随时用 /ccrecap 快速爬楼。",
        "vibe_boom": "今天火力全开，一共聊出了 {msgs} 条消息。",
        "recap_empty": "这段时间暂无有效聊天内容（已自动过滤全部指令与纯媒体消息）。",
        "recap_mini": "只有 {count} 条简短消息，直接看这几句就好：",
        "recap_fallback": "摘要模型暂时波动，先展示按时段整理的简版，稍后可点下方按钮刷新。",
        "recap_admin_only": "当前群聊的即时爬楼仅限管理员触发。",
        "recap_cooldown": "刚刚才整理过一次，请 {wait} 秒后再试。",
        "recap_default_mood": "爬楼速览",
    },
}


def persona_copy(persona_id: str, key: str, **fmt) -> str:
    pid = str(persona_id or "shiba_lively").strip().lower()
    pack = _PERSONA_COPY.get(pid) or _PERSONA_COPY["custom"]
    tpl = pack.get(key) or _PERSONA_COPY["custom"].get(key, "")
    return tpl.format(**fmt) if fmt else tpl


def _vibe_comment(human_msgs: int, active_users: int, songs: int, night_msgs: int, persona_id: str = "shiba_lively") -> str:
    if human_msgs == 0:
        return persona_copy(persona_id, "vibe_empty")
    if human_msgs < 15:
        return persona_copy(persona_id, "vibe_quiet")
    if human_msgs < 60:
        if songs >= 3:
            return persona_copy(persona_id, "vibe_songs")
        return persona_copy(persona_id, "vibe_normal")
    if human_msgs < 180:
        if night_msgs > human_msgs * 0.35:
            return persona_copy(persona_id, "vibe_night")
        return persona_copy(persona_id, "vibe_busy", users=active_users, msgs=human_msgs)
    return persona_copy(persona_id, "vibe_boom", users=active_users, msgs=human_msgs)


_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*([\s\S]*?)\s*```\s*$", re.I)
_EMOJI_STRIP_RE = re.compile(
    "[\U0001F300-\U0001FAFF\U00002700-\U000027BF\U0001F1E6-\U0001F1FF\u2600-\u26FF\uFE0F]+",
    flags=re.UNICODE,
)


def _clean_card_text(val, max_len: int = 120) -> str:
    s = _strip_forbidden_terms(str(val or ""))
    s = _EMOJI_STRIP_RE.sub("", s)
    s = " ".join(s.split()).strip()
    if len(s) > max_len:
        s = s[: max_len - 1].rstrip() + "…"
    return s


def _coerce_msg_id(val) -> int:
    if isinstance(val, int):
        return val if val > 0 else 0
    s = str(val or "").strip().lstrip("#").strip("[]")
    return int(s) if s.isdigit() else 0


def _is_valid_recap_obj(obj: Any) -> bool:
    if not isinstance(obj, dict):
        return False
    topics = obj.get("topics")
    tldr = obj.get("tldr")
    if isinstance(topics, list) and any(isinstance(t, dict) and str(t.get("title") or "").strip() for t in topics):
        return True
    if isinstance(tldr, str) and tldr.strip():
        return True
    return False


def _repair_truncated_recap_json(src: str) -> dict | None:
    """当 JSON 输出在末尾被 max_tokens 截断时，尝试保留已完整闭合的 topics 列表并补全尾括号。"""
    t_idx = src.find('"topics"')
    if t_idx < 0:
        return None
    lbrace = src.rfind("{", 0, t_idx)
    if lbrace < 0:
        return None
    body = src[lbrace:]
    # 尝试从后往前找到最后一个完整 topic 对象的闭合 `}`，补上 `]}` 解析
    pos = len(body)
    for _ in range(12):
        pos = body.rfind("}", 0, pos)
        if pos <= t_idx - lbrace:
            break
        for suffix in ("]}", "]}", '"}]}', '"]}'):
            cand = body[: pos + 1].rstrip().rstrip(",") + suffix
            try:
                obj = json.loads(cand)
            except json.JSONDecodeError:
                continue
            if _is_valid_recap_obj(obj):
                return obj
    return None


def _parse_recap_json(raw: str) -> dict | None:
    """稳健提取爬楼 JSON（兼容前置思考草稿、代码块包裹与末尾轻度截断修复）。"""
    src = str(raw or "").strip()
    if not src:
        return None
    fm = _FENCE_RE.match(src)
    if fm:
        src = fm.group(1).strip()
    try:
        obj = json.loads(src)
        if _is_valid_recap_obj(obj):
            return obj
    except json.JSONDecodeError:
        pass
    # 使用 raw_decode 扫描正文中所有 `{`，即使前面混入中转站未剥离的思考草稿，也能精准捞出后面的正式 JSON
    dec = json.JSONDecoder()
    best: dict | None = None
    idx = 0
    while True:
        idx = src.find("{", idx)
        if idx < 0:
            break
        try:
            cand, end = dec.raw_decode(src, idx)
        except json.JSONDecodeError:
            idx += 1
            continue
        if _is_valid_recap_obj(cand):
            best = cand
        idx = max(idx + 1, end)
    if best is not None:
        return best
    return _repair_truncated_recap_json(src)


_DRAFT_LEAK_HINTS = (
    "msg_id",
    "topic的",
    "points：",
    "points:",
    "result：",
    "body：",
    "需要确保",
    "json字段",
    "json格式",
    "输出json",
)


def _looks_like_reasoning_draft(raw: str) -> bool:
    """检测中转站未剥离的思考链草稿或残缺 JSON，严防直接发进群聊。"""
    s = str(raw or "").strip()
    if not s:
        return True
    if s.startswith(("{", "```json", "```JSON")):
        return True
    low = s.lower()
    hits = sum(1 for h in _DRAFT_LEAK_HINTS if h in low)
    if hits >= 2:
        return True
    if "msg_id" in low and ("body" in low or "who" in low or "topic" in low):
        return True
    return False


def _progress_bar(val: int, peak: int, width: int = 8) -> str:
    if peak <= 0 or val <= 0:
        return "░" * width
    filled = max(1, round(val / peak * width))
    return "▓" * filled + "░" * (width - filled)


def _linkify_anchors(html_text: str, anchor_map: dict[int, str]) -> str:
    def repl(m: re.Match[str]) -> str:
        mid = int(m.group(1))
        url = anchor_map.get(mid, "")
        if url:
            return f' <a href="{html.escape(url, quote=True)}">↗</a>'
        return ""
    return _ANCHOR_REF_RE.sub(repl, html_text)


def _strip_forbidden_terms(text: str) -> str:
    return (
        str(text or "")
        .replace("@主人兜底", "热情暖场")
        .replace("主人兜底", "热情暖场")
        .replace("owner_fallback", "暖场回复")
    )


def tg_message_link(chat_id: int, message_id: int) -> str:
    """为 Telegram 超级群 (-100xxxxxxxxxx) 构造 t.me/c 跳转链接。"""
    s = str(chat_id)
    if s.startswith("-100") and message_id > 0:
        return f"https://t.me/c/{s[4:]}/{message_id}"
    return ""


def _summarize_line(text: str, max_len: int = 72) -> str:
    clean = " ".join(re.sub(r"@[a-zA-Z0-9_]+", "", str(text or "")).split())
    return clean if len(clean) <= max_len else clean[: max_len - 1] + "…"


class RecapEngine:
    def __init__(self, config: Config, storage: Storage, llm: LLMClient):
        self.config = config
        self.storage = storage
        self.llm = llm
        self._cache_lock = threading.Lock()
        self._recap_cache: dict[tuple, tuple[float, str, dict]] = {}



    def _disp_name(self, name: str) -> str:
        return _short_display_name(name, anon_label=self.config.anon_admin_name or "柴柴主子")

    def format_stats_html(
        self,
        day: str,
        *,
        chat_id: int | None = None,
        title_override: str = "",
        persona: dict | None = None,
    ) -> tuple[str, dict]:
        pid = str((persona or {}).get("id") or "shiba_lively")
        stats = self.storage.collect_day_stats(day, chat_id=chat_id)
        hot = extract_hot_topics(stats.get("texts") or [], top_n=10, bot_aliases=self.config.bot_aliases)
        fb_bug = int(stats["feedback_by_kind"].get("bug", 0))
        fb_sug = int(stats["feedback_by_kind"].get("suggestion", 0))
        human_n = int(stats["human_messages"])
        active_n = int(stats["active_users"])
        total_chars = int(stats.get("total_chars") or 0)
        avg_msgs = stats.get("avg_msgs_per_user") or 0
        avg_chars = stats.get("avg_chars_per_msg") or 0
        q_cnt = int(stats.get("question_count") or 0)
        songs_n = int(stats["songs_total"])
        imgs_n = int(stats.get("images_total") or 0)
        night_n = int(stats.get("night_messages") or 0)
        metaphor = _char_fun_metaphor(total_chars)
        heading = title_override or "群聊今日数据刊"

        overview_lines = [
            f"消息 <b>{human_n}</b> 条  ·  参与 <b>{active_n}</b> 人  ·  人均 <b>{avg_msgs}</b> 条",
            f"字数 <b>{total_chars:,}</b> 字（{html.escape(metaphor)} · 句均 {avg_chars} 字）",
            f"提问 <b>{q_cnt}</b> 次  ·  答疑 <b>{stats['bot_replies']}</b> 次"
            + (f"（联网 {stats['web_searches']}）" if stats.get("web_searches") else "")
            + f"  ·  聊天 <b>{songs_n}</b> 首"
            + (f"  ·  绘图 <b>{imgs_n}</b> 张" if imgs_n else ""),
        ]
        if fb_bug + fb_sug > 0:
            overview_lines.append(f"反馈收录 <b>{fb_bug + fb_sug}</b> 条（Bug {fb_bug} · 建议 {fb_sug}）")

        blocks = [
            f"<b>{html.escape(heading)}</b>\n<code>{html.escape(day)}</code>",
            f"<blockquote>{html.escape(_vibe_comment(human_n, active_n, songs_n, night_n, persona_id=pid))}</blockquote>",
            "<b>活力概览</b>\n<blockquote>" + "\n".join(overview_lines) + "</blockquote>",
        ]

        # 24 小时活跃时段温度计
        hourly = stats.get("hourly") or [0] * 24
        if sum(hourly) > 0:
            buckets = [
                ("00–04", sum(hourly[0:4])),
                ("04–08", sum(hourly[4:8])),
                ("08–12", sum(hourly[8:12])),
                ("12–16", sum(hourly[12:16])),
                ("16–20", sum(hourly[16:20])),
                ("20–24", sum(hourly[20:24])),
            ]
            b_peak = max(v for _, v in buckets)
            h_lines = [f"<code>{label}</code>  <code>{_progress_bar(cnt, b_peak, width=10)}</code>  <b>{cnt}</b>" for label, cnt in buckets]
            ph = int(stats.get("peak_hour", -1))
            pc = int(stats.get("peak_hour_count", 0))
            if ph >= 0 and pc > 0:
                h_lines.append(
                    f"黄金高峰 <b>{ph:02d}:00–{(ph + 1) % 24:02d}:00</b>（{pc} 条）"
                    + (f"  ·  深夜冒泡 {night_n} 条" if night_n else "")
                )
            blocks.append("<b>活跃时段温度计</b>\n<blockquote>" + "\n".join(h_lines) + "</blockquote>")

        # 趣味群友荣誉榜
        top_users = stats.get("top_users") or []
        longest = stats.get("longest_writer")
        early = stats.get("early_bird")
        owl = stats.get("night_owl")
        djs = stats.get("top_djs") or []
        if top_users or djs:
            u_lines: list[str] = []
            for idx, u in enumerate(top_users[:5]):
                title_tag = _USER_TITLES[idx] if idx < len(_USER_TITLES) else "活跃群友"
                uname = self._disp_name(u["name"])
                uchars = int(u.get("chars") or 0)
                u_lines.append(f"<b>#{idx + 1}  {html.escape(uname)}</b>  <code>{title_tag}</code>  ·  {u['count']} 条 / {uchars:,} 字")
            awards: list[str] = []
            if longest:
                awards.append(f"长文王 · <b>{html.escape(self._disp_name(longest['name']))}</b>（句均 {longest['avg_chars']} 字 / 最长 {longest['max_len']} 字）")
            if early:
                elink = tg_message_link(early["chat_id"], early["message_id"])
                eref = f' <a href="{elink}">↗</a>' if elink else ""
                awards.append(f"早起鸟 · <b>{html.escape(self._disp_name(early['name']))}</b>（{early['time']} 率先冒泡）{eref}")
            if owl:
                olink = tg_message_link(owl["chat_id"], owl["message_id"])
                oref = f' <a href="{olink}">↗</a>' if olink else ""
                awards.append(f"守夜人 · <b>{html.escape(self._disp_name(owl['name']))}</b>（{owl['time']} 仍在线）{oref}")
            if djs:
                dj_str = " · ".join(f"<b>{html.escape(self._disp_name(d['name']))}</b>({d['count']}首)" for d in djs[:3])
                awards.append(f"聊天王 · {dj_str}")
            if awards:
                if u_lines:
                    u_lines.append("")
                u_lines.extend(awards)
            blocks.append("<b>趣味群友荣誉榜</b>\n<blockquote>" + "\n".join(u_lines) + "</blockquote>")

        # 热词与今日歌单
        extra_lines: list[str] = []
        if hot:
            extra_lines.append("热词  " + "  ".join(f"<code>{html.escape(k)}</code>" for k, _ in hot[:8]))
        if stats.get("top_songs"):
            song_items = []
            for s in stats["top_songs"][:5]:
                artist_p = f" - {s['artist']}" if s.get("artist") else ""
                cnt_p = f" ×{s['count']}" if s.get("count", 1) > 1 else ""
                song_items.append(f"《{html.escape(s['title'])}》{html.escape(artist_p)}{cnt_p}")
            extra_lines.append("歌单  " + " · ".join(song_items))
        if chat_id is None and len(stats.get("chats") or []) > 1:
            g_str = " · ".join(f"{html.escape(c['title'])}({c['count']})" for c in stats["chats"][:5])
            extra_lines.append(f"群聊  {g_str}")
        if extra_lines:
            blocks.append("<b>热词与歌单</b>\n<blockquote>" + "\n".join(extra_lines) + "</blockquote>")

        first_ts = float(stats.get("first_recorded_at") or 0.0)
        if first_ts > 0:
            fdt = datetime.fromtimestamp(first_ts, self.storage.tz)
            if fdt.strftime("%Y-%m-%d") == day and (fdt.hour > 0 or fdt.minute >= 30):
                blocks.append(f"<i>注：本群今日 {fdt.strftime('%H:%M')} 入群后开始记录，更早的历史消息 Telegram 不向机器人提供；明日起为全天统计。</i>")

        return "\n\n".join(blocks), stats

    def _format_transcript_for_llm(
        self,
        msgs: list[dict],
        *,
        max_chars_total: int = 6500,
        per_msg_chars: int = 180,
    ) -> tuple[str, dict[int, str]]:
        """把消息列表整理为带 HH:MM:SS、简洁昵称、[#message_id] 锚点与 (↪回复 ...) 关系链的逐条对话流（绝不合并相邻发言，自动过滤全部指令）。"""
        aliases = self.config.bot_aliases
        anchor_map: dict[int, str] = {}
        by_mid: dict[int, dict] = {}
        for m in msgs:
            mmid = int(m.get("message_id") or 0)
            if mmid > 0:
                by_mid[mmid] = m
        out_lines: list[str] = []
        used = 0
        for m in msgs:
            txt = " ".join(str(m.get("text") or "").split())
            if _is_chat_noise(txt, bot_aliases=aliases):
                continue
            mid = int(m.get("message_id") or 0)
            cid = int(m.get("chat_id") or 0)
            link = tg_message_link(cid, mid)
            if mid > 0 and link:
                anchor_map[mid] = link
            dt = datetime.fromtimestamp(float(m.get("created_at") or 0), self.storage.tz)
            who = self._disp_name(str(m.get("user_name") or m.get("username") or m.get("user_id") or "群友"))
            anchor_tag = f"[#{mid}]" if mid in anchor_map else ""
            # 还原真实回复链，防止高并发群聊里把平行对话误合并成同一件事
            r_id = int(m.get("reply_to_id") or 0)
            r_user = str(m.get("reply_to_user") or "").strip()
            r_txt = " ".join(str(m.get("reply_to_text") or "").split())[:42]
            if r_id > 0 and (not r_user or not r_txt):
                parent = by_mid.get(r_id)
                if parent:
                    if not r_user:
                        r_user = self._disp_name(str(parent.get("user_name") or parent.get("username") or "群友"))
                    if not r_txt:
                        r_txt = " ".join(str(parent.get("text") or "").split())[:42]
            if r_user:
                r_user = self._disp_name(r_user)
            reply_part = ""
            if r_id > 0 or r_user or r_txt:
                ref_who = f"{r_user}" if r_user else ""
                ref_id = f"#{r_id}" if r_id > 0 else ""
                ref_snip = f"「{r_txt}」" if r_txt else ""
                reply_part = f" (↪回复 {ref_who}{ref_id}{ref_snip})"
            snippet = txt[:per_msg_chars] + ("…" if len(txt) > per_msg_chars else "")
            line = f"{dt.strftime('%H:%M:%S')} {who}{anchor_tag}{reply_part}: {snippet}"
            if used + len(line) + 1 > max_chars_total:
                break
            out_lines.append(line)
            used += len(line) + 1
        return "\n".join(out_lines), anchor_map

    def _build_rule_based_recap_html(self, msgs: list[dict], anchor_map: dict[int, str]) -> str:
        """无大模型或上游短暂波动时的一时段一卡片时间线详版（时间本身可直接点击跳转原文）。"""
        aliases = self.config.bot_aliases
        buckets: dict[str, list[dict]] = {}
        order = ("凌晨", "上午", "下午", "晚间", "深夜")
        span_map = {"凌晨": "00–06", "上午": "06–12", "下午": "12–18", "晚间": "18–22", "深夜": "22–24"}
        slot_emoji = {"凌晨": "🌙", "上午": "🌅", "下午": "☀️", "晚间": "🌆", "深夜": "🌌"}
        for m in msgs:
            txt = " ".join(str(m.get("text") or "").split())
            if len(txt) < 2 or _is_chat_noise(txt, bot_aliases=aliases):
                continue
            dt = datetime.fromtimestamp(float(m.get("created_at") or 0), self.storage.tz)
            h = dt.hour
            slot = order[0] if h < 6 else (order[1] if h < 12 else (order[2] if h < 18 else (order[3] if h < 22 else order[4])))
            buckets.setdefault(slot, []).append({**m, "_hhmm": dt.strftime("%H:%M"), "_txt": txt})
        if not buckets:
            return "<blockquote>这段时间暂无可整理的实质聊天内容。</blockquote>"
        sections: list[str] = []
        for slot in order:
            grp = buckets.get(slot)
            if not grp:
                continue
            who_set = list(dict.fromkeys(self._disp_name(str(x.get("user_name") or "群友")) for x in grp))
            hot = extract_hot_topics([x["_txt"] for x in grp], top_n=4, bot_aliases=aliases)
            kw_txt = " · ".join(html.escape(k) for k, _ in hot)
            card_lines = [
                f"{slot_emoji.get(slot, '🕒')} <b>{slot} · {span_map[slot]}</b>",
                f"<i>{len(grp)} 条 · {len(who_set)} 人" + (f" · {kw_txt}" if kw_txt else "") + "</i>",
                "",
            ]
            picks = sorted(grp, key=lambda x: len(x["_txt"]), reverse=True)[:6]
            picks.sort(key=lambda x: float(x.get("created_at") or 0))
            for pk in picks:
                mid = int(pk.get("message_id") or 0)
                url = anchor_map.get(mid, "")
                t_chip = f'<a href="{html.escape(url, quote=True)}">{pk["_hhmm"]}</a>' if url else pk["_hhmm"]
                who = html.escape(self._disp_name(str(pk.get("user_name") or "群友")))
                preview = html.escape(pk["_txt"][:110] + ("…" if len(pk["_txt"]) > 110 else ""))
                card_lines.append(f"• {t_chip} <b>{who}</b>：{preview}")
            sections.append("<blockquote>" + "\n".join(card_lines) + "</blockquote>")
        return "\n\n".join(sections)

    @staticmethod
    def _pick_topic_emoji(tag: str, title: str, raw_emoji: Any = "") -> str:
        """优先采用模型给出的合法 emoji（拒绝汉字/字母数字误填），否则按主题词智能匹配高辨识度 emoji。"""
        cand = str(raw_emoji or "").strip()
        if cand and len(cand) <= 6 and not cand.isascii():
            has_cjk_or_alnum = any(
                ch.isalnum() or ("\u3000" <= ch <= "\u9fff") or ("\uf900" <= ch <= "\ufaff") or ("\uff00" <= ch <= "\uffef")
                for ch in cand
            )
            has_symbol = any(ord(ch) >= 0x2300 for ch in cand)
            if not has_cjk_or_alnum and has_symbol:
                return cand
        tag_low = str(tag or "").lower()
        title_low = str(title or "").lower()
        rules = (
            (("ai", "gpt", "claude", "gemini", "deepseek", "llm", "模型", "agent", "bot", "机器人", "柴柴"), "🤖"),
            (("vps", "网络", "节点", "线路", "代理", "延迟", "cn2", "cmin2", "电信", "移动", "联通", "机场", "cloudflare", "dns"), "🌐"),
            (("开发", "代码", "编程", "swift", "python", "git", "handoff", "接口", "前端", "后端", "架构", "脚本"), "💻"),
            (("bug", "报错", "修复", "排坑", "故障", "闪退", "卡顿", "异常", "问题"), "🛠️"),
            (("影音", "电影", "剧", "番", "emby", "jellyfin", "plex", "字幕", "杜比", "播放器", "tv"), "🎬"),
            (("音乐", "歌", "flac", "网易云", "无损", "聊天"), "🎵"),
            (("订阅", "拼车", "黑五", "续费", "账号", "会员", "内购", "tf", "价格", "优惠", "买"), "💳"),
            (("数码", "硬件", "iphone", "ipad", "mac", "nas", "硬盘", "手机", "显卡", "路由器"), "📦"),
            (("游戏", "steam", "switch", "ps5", "开黑"), "🎮"),
            (("公告", "通知", "更新", "发布", "版本", "进度"), "📢"),
            (("建议", "灵感", "功能", "共创", "想法", "优化"), "💡"),
            (("天气", "下雨", "降温", "台风"), "🌦️"),
            (("吃", "喝", "美食", "咖啡", "外卖", "奶茶", "饭"), "🍜"),
            (("生活", "日常", "祝福", "元旦", "圣诞", "摸鱼", "闲聊", "吐槽"), "💬"),
        )
        for hay in (tag_low, title_low):
            if not hay:
                continue
            for kws, em in rules:
                if any(k in hay for k in kws):
                    return em
        return "📌"

    def _clean_recap_str(self, val: Any, *, max_len: int) -> str:
        """清理爬楼字段文本，隐藏机器人 @username（以防金句或正文泄露 bot 账号名）。"""
        s = _clean_card_text(val, max_len=max_len + 32)
        if not s:
            return ""
        bot_name = self.config.bot_name or "柴柴"
        s = re.sub(r"@chaichai_bot\b", bot_name, s, flags=re.I)
        if getattr(self.config, "bot_username", ""):
            bu = str(self.config.bot_username).lstrip("@")
            if bu:
                s = re.sub(rf"@{re.escape(bu)}\b", bot_name, s, flags=re.I)
        s = " ".join(s.split())
        return s if len(s) <= max_len else s[: max_len - 1].rstrip() + "…"

    @staticmethod
    def _rich_inline_html(text: str, *, bold_speaker: bool = False) -> str:
        """将模型输出的轻量富文本（**加粗**、`高亮代码`、行首「说话人：」）安全渲染为 Telegram HTML。"""
        raw = str(text or "").strip()
        if not raw:
            return ""
        # 先转义 HTML，再安全还原行内代码与加粗
        placeholders: list[str] = []

        def _stash(snippet: str) -> str:
            idx = len(placeholders)
            placeholders.append(snippet)
            return f"\x00RT{idx}\x00"

        raw = re.sub(r"`([^`\n]{1,40})`", lambda m: _stash(f"<code>{html.escape(m.group(1))}</code>"), raw)
        esc = html.escape(raw)
        esc = re.sub(r"\*\*([^\n*]{1,50}?)\*\*", r"<b>\1</b>", esc)
        if bold_speaker and not esc.startswith("<b>"):
            # 行首「发言人：内容」自动加粗发言人，扫一眼就能区分是谁的观点
            m_sp = re.match(r"^([^：:\n]{1,18})([：:])\s*(.+)$", esc)
            if m_sp and not m_sp.group(1).startswith(("http", "结论", "要点", "注意")):
                esc = f"<b>{m_sp.group(1)}</b>{m_sp.group(2)}{m_sp.group(3)}"
        for idx, snippet in enumerate(placeholders):
            esc = esc.replace(f"\x00RT{idx}\x00", snippet)
        return esc

    @staticmethod
    def _quote_overlap_ratio(quote_txt: str, src_txt: str) -> float:
        """计算金句与真实原消息的去标点字符重合度，拦截 AI 瞎编或跨消息拼接的伪金句。"""
        q_norm = re.sub(r"[\s，。！？、,.!?;；:：'\"「」『』“”（）()【】\[\]—\-~～…·]+", "", str(quote_txt or "")).lower()
        s_norm = re.sub(r"[\s，。！？、,.!?;；:：'\"「」『』“”（）()【】\[\]—\-~～…·]+", "", str(src_txt or "")).lower()
        if not q_norm or not s_norm:
            return 0.0
        if q_norm in s_norm:
            return 1.0
        # 逐字符顺序/集合重合比例（取 2-gram 与单字折中，防止乱序巧合）
        if len(q_norm) >= 4:
            q_bi = {q_norm[i : i + 2] for i in range(len(q_norm) - 1)}
            s_bi = {s_norm[i : i + 2] for i in range(len(s_norm) - 1)}
            if q_bi:
                bi_ratio = len(q_bi & s_bi) / len(q_bi)
                if bi_ratio >= 0.45:
                    return bi_ratio
        hit = sum(1 for ch in q_norm if ch in s_norm)
        return hit / len(q_norm)

    def _is_worthy_recap_quote(
        self,
        raw_text: str,
        cleaned_text: str,
        q_mid: int,
        msg_texts: dict[int, str] | None,
    ) -> bool:
        """高能金句硬质检：拦截太短碎话、脏话粗口、调戏/@机器人、发码求码、链接及无法核验出处的伪金句。"""
        raw_s = str(raw_text or "").strip()
        s = str(cleaned_text or "").strip()
        if not s:
            return False
        # 1. 排除太短的口水词/碎句（去标点空白至少 8 个有效字）
        core = re.sub(r"[\s，。！？、,.!?;；:：'\"「」『』“”（）()【】\[\]—\-~～…·]+", "", s)
        if len(core) < 8:
            return False
        # 2. 排除链接、艾特机器人、指令、求码发码事务水话
        low_raw = raw_s.lower()
        if any(tok in low_raw for tok in ("http://", "https://", "t.me/", "@chaichai_bot", "/cc")):
            return False
        if getattr(self.config, "bot_username", ""):
            bu = str(self.config.bot_username).lstrip("@").lower()
            if bu and f"@{bu}" in low_raw:
                return False
        if _is_chat_noise(raw_s, bot_aliases=self.config.bot_aliases):
            return False
        if any(w in s for w in ("已私", "望发", "求码", "邀请码", "兑换码", "私聊发", "点下面", "几点开奖")):
            return False
        # 3. 排除粗口脏字、低俗词与单纯骂/调戏机器人
        bad_words = (
            "狗叫", "脑瘫", "叼毛", "傻逼", "傻比", "草泥马", "操你", "妈的", "他妈", "卧槽",
            "滚蛋", "老子的", "老子", "炮机", "臭狗", "舔狗", "你是个狗", "这机器人", "机器人是个",
        )
        if any(bw in raw_s or bw in s for bw in bad_words):
            return False
        # 4. 真实原文出处核验（当提供了真实消息字典时，严防 AI 编造或拼凑多条消息）
        if msg_texts:
            if q_mid and q_mid in msg_texts:
                if self._quote_overlap_ratio(s, msg_texts[q_mid]) < 0.55:
                    return False
            else:
                best_ratio = max((self._quote_overlap_ratio(s, v) for v in msg_texts.values()), default=0.0)
                if best_ratio < 0.55:
                    return False
        return True

    def _render_recap_json_html(
        self,
        data: dict,
        *,
        anchor_map: dict[int, str],
        grp_label: str,
        scope_label: str,
        time_span: str,
        count: int,
        users: int,
        sampled: bool,
        user_cnt: Counter[str],
        hot: list[tuple[str, int]],
        default_mood: str,
        msg_texts: dict[int, str] | None = None,
    ) -> str:
        """将模型输出的 JSON 渲染为「极致精炼、一屏抓重点、趣味有梗、单条发完」的 Telegram 富文本爬楼卡片。"""
        mood = self._clean_recap_str(data.get("mood"), max_len=12) or default_mood
        tldr = self._clean_recap_str(data.get("tldr"), max_len=140)
        sampled_tag = " · 抽样" if sampled else ""
        header = (
            f"🐾 <b>{html.escape(grp_label)} · 爬楼</b>  <code>{html.escape(mood)}</code>\n"
            f"<i>{html.escape(scope_label)}（{html.escape(time_span)}） · {count} 条 · {users} 人{sampled_tag}</i>"
        )
        blocks: list[str] = [header]

        raw_topics = data.get("topics") if isinstance(data.get("topics"), list) else []
        parsed_topics: list[dict] = []
        for item in raw_topics[:12]:
            if not isinstance(item, dict):
                continue
            title = self._clean_recap_str(item.get("title"), max_len=28)
            body = self._clean_recap_str(item.get("body"), max_len=160)
            if not title and not body:
                continue
            tag = self._clean_recap_str(item.get("tag"), max_len=6)
            em = self._pick_topic_emoji(tag, title, item.get("emoji"))
            result = self._clean_recap_str(item.get("result"), max_len=70)
            t_range = _clean_card_text(item.get("time"), max_len=14)
            mid = _coerce_msg_id(item.get("msg_id"))
            url = anchor_map.get(mid, "")
            prio = str(item.get("priority") or "").strip().lower()
            pts: list[str] = []
            if isinstance(item.get("points"), list):
                for pt in item["points"][:2]:
                    pt_txt = self._clean_recap_str(pt, max_len=75)
                    if pt_txt and pt_txt != body:
                        pts.append(pt_txt)
            parsed_topics.append({
                "title": title,
                "body": body,
                "tag": tag,
                "emoji": em,
                "result": result,
                "time": t_range,
                "url": url,
                "priority": prio,
                "points": pts,
            })

        # 1. 话题精简分层（去重零复读：顶部直接呈现核心重点卡片，其余支线收纳进 1 张可折叠清单，手机一屏看完！）
        has_explicit_split = (
            len(parsed_topics) > 4
            and any(t["priority"] == "high" for t in parsed_topics)
            and any(t["priority"] == "normal" for t in parsed_topics)
        )
        if not parsed_topics and tldr:
            blocks.append(self._rich_inline_html(tldr))
        boring_res = {"未深入", "话题转移", "未深入，话题转移", "未深入，话题转移。", "暂无定论", "暂无定论。", "未定", "未定。", "无结论", "无结论。"}

        def _render_compact_card(idx_num: int, t: dict) -> str:
            num = f"{idx_num:02d}"
            safe_title = html.escape(t["title"] or f"话题 {num}")
            title_html = f'<a href="{html.escape(t["url"], quote=True)}"><b>{safe_title}</b></a>' if t["url"] else f"<b>{safe_title}</b>"
            t_tail = f"  <i>{html.escape(t['time'])}</i>" if t["time"] else ""
            lines = [f"{t['emoji']} <b>{num}.</b> {title_html}{t_tail}"]
            if t["body"]:
                lines.append(self._rich_inline_html(t["body"]))
            elif t["points"]:
                for pt_txt in t["points"]:
                    lines.append(f"• {self._rich_inline_html(pt_txt, bold_speaker=True)}")
            if t["result"]:
                res_clean = re.sub(r"^(?:结论|一句话|划重点)[：:]\s*", "", t["result"]).strip()
                if res_clean and res_clean not in boring_res and res_clean not in t["body"]:
                    lines.append(f"▸ <u>{self._rich_inline_html(res_clean)}</u>")
            return "<blockquote>" + "\n".join(lines) + "</blockquote>"

        if has_explicit_split:
            high_items = [t for t in parsed_topics if t["priority"] == "high"][:4]
            norm_items = [t for t in parsed_topics if t not in high_items]
            blocks.append(f"🎯 <b>本段重点（{len(high_items)} 件）</b>")
            for seq_i, t in enumerate(high_items, start=1):
                blocks.append(_render_compact_card(seq_i, t))
            if norm_items:
                side_lines: list[str] = []
                for t in norm_items:
                    safe_title = html.escape(t["title"] or "支线")
                    t_html = f'<a href="{html.escape(t["url"], quote=True)}"><b>{safe_title}</b></a>' if t["url"] else f"<b>{safe_title}</b>"
                    brief = t["body"] or t["result"]
                    if len(brief) > 68:
                        brief = brief[:67].rstrip() + "…"
                    t_meta = f"（{html.escape(t['time'])}）" if t["time"] else ""
                    side_lines.append(f"• {t['emoji']} {t_html}{t_meta}" + (f" — {self._rich_inline_html(brief)}" if brief else ""))
                blocks.append(
                    f"📚 <b>其余支线（{len(norm_items)} 件 · 点开看全）</b>\n"
                    "<blockquote expandable>" + "\n".join(side_lines) + "</blockquote>"
                )
        elif parsed_topics:
            for seq_i, t in enumerate(parsed_topics, start=1):
                blocks.append(_render_compact_card(seq_i, t))

        # 3. 精选金句：宁缺毋滥（0-2条），通过真实出处与质量双重过滤，不达标直接整节隐藏
        quote_items: list[dict] = []
        raw_quotes = data.get("quotes")
        if isinstance(raw_quotes, list):
            quote_items.extend([q for q in raw_quotes if isinstance(q, dict)])
        raw_single_q = data.get("quote")
        if isinstance(raw_single_q, dict) and not quote_items:
            quote_items.append(raw_single_q)
        rendered_quotes: list[str] = []
        seen_q: set[str] = set()
        for q in quote_items[:8]:
            raw_qt = str(q.get("text") or "").strip().strip("「」\"“”")
            q_text = self._clean_recap_str(raw_qt, max_len=85).strip("「」\"“”")
            q_who = self._disp_name(_clean_card_text(q.get("who"), max_len=16)) if q.get("who") else ""
            q_mid = _coerce_msg_id(q.get("msg_id"))
            if not self._is_worthy_recap_quote(raw_qt, q_text, q_mid, msg_texts):
                continue
            q_key = q_text.lower()
            if q_key in seen_q:
                continue
            seen_q.add(q_key)
            q_url = anchor_map.get(q_mid, "")
            if q_who:
                who_html = f'<a href="{html.escape(q_url, quote=True)}">{html.escape(q_who)} ↗</a>' if q_url else html.escape(q_who)
                rendered_quotes.append(f"▸ 「{html.escape(q_text)}」 — {who_html}")
            else:
                rendered_quotes.append(f"▸ 「{html.escape(q_text)}」")
            if len(rendered_quotes) >= 2:
                break
        if rendered_quotes:
            blocks.append("💬 <b>高能金句</b>\n" + "\n".join(rendered_quotes))

        raw_todos = data.get("todo")
        todos = [self._clean_recap_str(x, max_len=55) for x in raw_todos[:2]] if isinstance(raw_todos, list) else []
        todos = [x for x in todos if x]
        if todos:
            blocks.append("📝 <b>待跟进</b>\n" + "\n".join(f"• {self._rich_inline_html(x)}" for x in todos))

        footer_lines: list[str] = ["────────────"]
        if len(user_cnt) >= 2:
            top_users = " · ".join(f"{n}({c})" for n, c in user_cnt.most_common(4))
            footer_lines.append(f"🔥 <b>活跃</b>：{html.escape(top_users)}")
        if hot:
            hot_txt = " · ".join(k for k, _ in hot[:6])
            footer_lines.append(f"🏷️ <b>热词</b>：{html.escape(hot_txt)}")
        outro = self._clean_recap_str(data.get("outro"), max_len=60)
        if outro:
            footer_lines.append(f"🐾 <i>{html.escape(outro)}</i>")
        if len(footer_lines) > 1:
            blocks.append("\n".join(footer_lines))
        return "\n\n".join(blocks)

    def build_recap(
        self,
        *,
        chat_id: int | None = None,
        chat_title: str = "",
        day: str = "",
        hours: float = 0.0,
        limit: int = 350,
        use_llm: bool = True,
        prompt_override: str = "",
        include_private: bool = False,
        persona: dict | None = None,
        expect_json: bool = True,
        member_glossary: str = "",
    ) -> tuple[str, dict]:
        """即时爬楼梳理：过滤全部指令，按激活人设生成紧凑 JSON 并渲染为「一话题一卡片」。"""
        aliases = self.config.bot_aliases
        pid = str((persona or {}).get("id") or "shiba_lively")
        default_mood = persona_copy(pid, "recap_default_mood")
        since_ts = (time.time() - hours * 3600.0) if (hours and hours > 0 and not day) else 0.0
        raw_limit = min(1400, max(limit, int(limit * 1.6)))
        msgs, total_raw = self.storage.fetch_messages_for_recap(
            chat_id=chat_id,
            day=day,
            since_ts=since_ts,
            limit=raw_limit,
            include_private=include_private or (chat_id is not None and chat_id > 0),
        )
        chat_msgs = [m for m in msgs if not _is_chat_noise(str(m.get("text") or ""), bot_aliases=aliases)][-limit:]

        auto_expanded = False
        if hours and hours > 0 and not day and len(chat_msgs) < 5:
            fb_msgs, fb_total = self.storage.fetch_messages_for_recap(
                chat_id=chat_id,
                limit=min(raw_limit, 160),
                include_private=include_private or (chat_id is not None and chat_id > 0),
            )
            fb_clean = [m for m in fb_msgs if not _is_chat_noise(str(m.get("text") or ""), bot_aliases=aliases)][-min(limit, 80):]
            if len(fb_clean) > len(chat_msgs):
                chat_msgs, total_raw = fb_clean, fb_total
                auto_expanded = True

        scope_label = (
            f"{day}"
            if day
            else (
                f"最近 {len(chat_msgs)} 条"
                if auto_expanded
                else (f"近 {hours:g} 小时" if hours and hours > 0 else f"最近 {limit} 条")
            )
        )
        grp_label = chat_title or (f"群 {chat_id}" if chat_id and chat_id < 0 else ("当前会话" if chat_id else "全部群聊"))

        if not chat_msgs:
            empty_html = (
                f"🐾 <b>{html.escape(grp_label)} · 爬楼详报</b>\n"
                f"<i>{html.escape(scope_label)} · {html.escape(default_mood)}</i>\n\n"
                f"<blockquote>{html.escape(persona_copy(pid, 'recap_empty'))}</blockquote>"
            )
            return empty_html, {"count": 0, "total": 0, "users": 0, "chars": 0, "scope": scope_label, "used_llm": False}

        transcript, anchor_map = self._format_transcript_for_llm(chat_msgs, max_chars_total=26000, per_msg_chars=260)
        if not transcript.strip():
            empty_html = (
                f"🐾 <b>{html.escape(grp_label)} · 爬楼详报</b>\n"
                f"<i>{html.escape(scope_label)} · {html.escape(default_mood)}</i>\n\n"
                f"<blockquote>{html.escape(persona_copy(pid, 'recap_empty'))}</blockquote>"
            )
            return empty_html, {"count": 0, "total": 0, "users": 0, "chars": 0, "scope": scope_label, "used_llm": False}

        user_cnt: Counter[str] = Counter()
        total_chars = 0
        for m in chat_msgs:
            t = str(m.get("text") or "").strip()
            total_chars += len(t)
            user_cnt[self._disp_name(str(m.get("user_name") or m.get("username") or m.get("user_id") or "群友"))] += 1
        t_start = datetime.fromtimestamp(float(chat_msgs[0].get("created_at") or 0), self.storage.tz).strftime("%m-%d %H:%M")
        t_end = datetime.fromtimestamp(float(chat_msgs[-1].get("created_at") or 0), self.storage.tz).strftime("%H:%M")
        time_span = t_start if t_start.endswith(t_end) else f"{t_start}–{t_end}"
        hot = extract_hot_topics([str(m.get("text") or "") for m in chat_msgs], top_n=8, bot_aliases=aliases)

        if len(chat_msgs) <= 3 and total_chars < 80:
            mini_lines: list[str] = []
            for m in chat_msgs:
                dt = datetime.fromtimestamp(float(m.get("created_at") or 0), self.storage.tz)
                who = html.escape(self._disp_name(str(m.get("user_name") or "群友")))
                txt = html.escape(" ".join(str(m.get("text") or "").split())[:100])
                url = anchor_map.get(int(m.get("message_id") or 0), "")
                t_chip = f'<a href="{html.escape(url, quote=True)}">{dt.strftime("%H:%M")}</a>' if url else dt.strftime("%H:%M")
                mini_lines.append(f"• {t_chip} <b>{who}</b>：{txt}")
            mini_html = (
                f"🐾 <b>{html.escape(grp_label)} · 爬楼详报</b>\n"
                f"<i>{html.escape(scope_label)}（{time_span}） · {len(chat_msgs)} 条 · {html.escape(default_mood)}</i>\n\n"
                f"✨ {html.escape(persona_copy(pid, 'recap_mini', count=len(chat_msgs)))}\n\n"
                "<blockquote>" + "\n".join(mini_lines) + "</blockquote>"
            )
            return mini_html, {
                "count": len(chat_msgs),
                "total": len(chat_msgs),
                "users": len(user_cnt),
                "chars": total_chars,
                "scope": scope_label,
                "time_range": time_span,
                "used_llm": False,
            }

        sys_prompt = (prompt_override or RECAP_PROMPT).strip()
        recap_effort = self.config.effective_recap_reasoning_effort
        cache_key = (
            chat_id,
            grp_label,
            day,
            round(float(hours or 0.0), 2),
            int(limit),
            scope_label,
            len(chat_msgs),
            int(chat_msgs[0].get("message_id") or 0),
            int(chat_msgs[-1].get("message_id") or 0),
            pid,
            recap_effort,
            hashlib.sha1(sys_prompt.encode("utf-8")).hexdigest()[:12],
        )
        if use_llm:
            now_ts = time.time()
            with self._cache_lock:
                hit = self._recap_cache.get(cache_key)
                if hit and now_ts - hit[0] <= 120.0:
                    return hit[1], {**hit[2], "cached": True}

        meta = {
            "count": len(chat_msgs),
            "total": len(chat_msgs),
            "users": len(user_cnt),
            "chars": total_chars,
            "scope": scope_label,
            "time_range": time_span,
            "used_llm": False,
        }
        sampled = total_raw > raw_limit
        rendered_html = ""
        ai_fallback_html = ""
        llm_failed = False

        if use_llm and self.llm.ready:
            p_temp = float((persona or {}).get("temperature", 0.55))
            # 专业/极简人设保持低温度，其余人设放开至 0.68–0.82 释放文采与趣味感，告别公文流水账
            if pid in {"shiba_pro", "shiba_concise"}:
                eff_temp = max(0.2, min(0.4, p_temp))
            else:
                eff_temp = max(0.65, min(0.84, p_temp + 0.12))
            glossary_part = f"\n\n{member_glossary.strip()}" if member_glossary and member_glossary.strip() else ""
            user_payload = (
                f"群名：{grp_label} | 时间：{time_span} | {len(chat_msgs)} 条 · {len(user_cnt)} 人\n"
                f"热词：{', '.join(k for k, _ in hot[:8]) or '无'}{glossary_part}\n\n"
                f"{transcript}"
            )
            llm_messages = [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_payload},
            ]
            # 开启思考模式时给足 8192 输出预算，防止思考草稿吃光 4096 tokens 导致 JSON 未写出就被截断
            thinking_on = recap_effort not in {"none", "minimal"}
            first_max_tokens = 8192 if thinking_on else 4096
            raw_ai = ""
            parsed: dict | None = None
            try:
                raw_ai = self.llm.chat(
                    llm_messages,
                    temperature=eff_temp,
                    max_tokens=first_max_tokens,
                    json_mode=expect_json,
                    reasoning_effort=recap_effort,
                    timeout_sec=78,
                )
                if expect_json:
                    parsed = _parse_recap_json(raw_ai)
            except LLMError as exc:
                llm_failed = True
                log.warning("recap llm summary primary failed: %s", exc)

            # 若要求 JSON 但首次返回思考草稿/残缺文本或思考耗尽报错，立刻静默切换无思考模式（reasoning_effort="none"）重试一次
            if expect_json and parsed is None and (thinking_on or llm_failed or _looks_like_reasoning_draft(raw_ai)):
                log.warning("recap primary output not valid json (len=%d, failed=%s), retrying with reasoning_effort=none", len(raw_ai), llm_failed)
                try:
                    raw_retry = self.llm.chat(
                        llm_messages,
                        temperature=eff_temp,
                        max_tokens=4096,
                        json_mode=True,
                        reasoning_effort="none",
                        timeout_sec=55,
                    )
                    parsed = _parse_recap_json(raw_retry)
                    if parsed is not None:
                        llm_failed = False
                except LLMError as exc2:
                    llm_failed = True
                    log.warning("recap llm retry(none) failed: %s", exc2)

            if parsed is not None:
                msg_texts = {
                    int(m.get("message_id") or 0): str(m.get("text") or "")
                    for m in chat_msgs
                    if int(m.get("message_id") or 0) > 0
                }
                rendered_html = self._render_recap_json_html(
                    parsed,
                    anchor_map=anchor_map,
                    grp_label=grp_label,
                    scope_label=scope_label,
                    time_span=time_span,
                    count=len(chat_msgs),
                    users=len(user_cnt),
                    sampled=sampled,
                    user_cnt=user_cnt,
                    hot=hot,
                    default_mood=default_mood,
                    msg_texts=msg_texts,
                )
                meta["used_llm"] = True
            elif not expect_json and raw_ai and not _looks_like_reasoning_draft(raw_ai):
                ai_fallback_html = _linkify_anchors(markdown_to_tg_html(_strip_forbidden_terms(raw_ai[:4800])), anchor_map)
                meta["used_llm"] = bool(ai_fallback_html)
            elif expect_json and raw_ai:
                # 严禁把模型思考草稿或残缺 JSON 原文吐到群里，干净回退到规则时间线卡片
                llm_failed = True
                log.warning("recap json parse failed after retry; suppressed non-json draft (len=%d)", len(raw_ai))

        if not rendered_html:
            sampled_tag = " · 抽样" if sampled else ""
            blocks = [
                f"🐾 <b>{html.escape(grp_label)} · 爬楼详报</b>\n"
                f"<i>{html.escape(scope_label)}（{html.escape(time_span)}） · {len(chat_msgs)} 条 · {len(user_cnt)} 人 · {html.escape(default_mood)}{sampled_tag}</i>",
                ai_fallback_html or self._build_rule_based_recap_html(chat_msgs, anchor_map),
            ]
            footer_lines: list[str] = ["────────────"]
            if len(user_cnt) >= 2:
                top_users = " · ".join(f"{n}({c})" for n, c in user_cnt.most_common(5))
                footer_lines.append(f"🔥 <b>活跃</b>：{html.escape(top_users)}")
            if hot:
                hot_txt = " · ".join(k for k, _ in hot[:8])
                footer_lines.append(f"🏷️ <b>热词</b>：{html.escape(hot_txt)}")
            if llm_failed:
                footer_lines.append(f"🐾 <i>{html.escape(persona_copy(pid, 'recap_fallback'))}</i>")
            if len(footer_lines) > 1:
                blocks.append("\n".join(footer_lines))
            rendered_html = "\n\n".join(blocks)

        if use_llm and meta["used_llm"]:
            with self._cache_lock:
                if len(self._recap_cache) >= 32:
                    oldest_k = min(self._recap_cache, key=lambda k: self._recap_cache[k][0])
                    self._recap_cache.pop(oldest_k, None)
                self._recap_cache[cache_key] = (time.time(), rendered_html, dict(meta))

        return rendered_html, meta

    def build_digest(
        self,
        day: str,
        *,
        use_llm: bool = True,
        prompt_override: str = "",
        chat_id: int | None = None,
        chat_title: str = "",
        persona: dict | None = None,
    ) -> tuple[str, list[dict], dict]:
        aliases = self.config.bot_aliases
        title_ov = f"{chat_title} · 每日数据刊" if chat_title else ""
        stats_html, stats = self.format_stats_html(day, chat_id=chat_id, title_override=title_ov, persona=persona)
        items = self.storage.list_feedback_by_day(day)
        if chat_id is not None:
            items = [it for it in items if int(it.get("chat_id") or 0) == int(chat_id)]

        msgs, _ = self.storage.fetch_messages_for_recap(
            chat_id=chat_id,
            day=day,
            limit=220,
            include_private=(chat_id is not None and chat_id > 0),
        )
        chat_msgs = [m for m in msgs if not _is_chat_noise(str(m.get("text") or ""), bot_aliases=aliases)][:180]
        if not chat_msgs and chat_id is None and stats.get("human_messages", 0) > 0:
            p_msgs, _ = self.storage.fetch_messages_for_recap(day=day, limit=140, include_private=True)
            chat_msgs = [m for m in p_msgs if not _is_chat_noise(str(m.get("text") or ""), bot_aliases=aliases)][:120]

        transcript, anchor_map = self._format_transcript_for_llm(chat_msgs, max_chars_total=8500, per_msg_chars=200)
        blocks = [stats_html]

        ai_html = ""
        if use_llm and self.llm.ready and (transcript.strip() or items):
            compact_fb = [
                {
                    "id": it["id"],
                    "app": "本群" if False else ("通用" if False else "通用"),
                    "kind": "Bug" if it["kind"] == "bug" else "建议",
                    "pri": it["suggested_pri"],
                    "mentions": it["mentions_count"],
                    "user": self._disp_name(it["user_name"]),
                    "text": it["raw_text"][:220],
                }
                for it in items[:30]
            ]
            songs_brief = [f"《{s['title']}》-{s['artist']}×{s['count']}" for s in (stats.get("top_songs") or [])[:5]]
            hot_brief = [f"{k}({v})" for k, v in extract_hot_topics(stats.get("texts") or [], top_n=8, bot_aliases=aliases)]
            top_u_brief = [f"{self._disp_name(u['name'])}({u['count']}条/{u.get('chars', 0)}字)" for u in (stats.get("top_users") or [])[:5]]
            fb_line = f"自动采集的产品反馈线索（{len(compact_fb)} 条）：{json.dumps(compact_fb, ensure_ascii=False)}\n" if compact_fb else ""
            payload_text = (
                f"群名：{chat_title or '综合群聊'} | 日期：{day}\n"
                f"统计概览：发言 {stats['human_messages']} 条、活跃 {stats['active_users']} 人、"
                f"总字数 {stats.get('total_chars', 0)} 字、答疑 {stats['bot_replies']} 次、"
                f"聊天 {stats['songs_total']} 首、绘图 {stats.get('images_total', 0)} 张\n"
                f"活跃群友：{', '.join(top_u_brief) or '暂无'}\n"
                f"高频热词：{', '.join(hot_brief) or '暂无'}\n"
                f"今日热门聊天：{', '.join(songs_brief) or '暂无'}\n"
                f"{fb_line}\n"
                f"【今日群聊讨论记录（{len(chat_msgs)} 条，按时间正序）】\n"
                f"{transcript or '（今天暂无实质聊天记录）'}"
            )
            p_temp = float((persona or {}).get("temperature", 0.45))
            try:
                raw_ai = self.llm.chat(
                    [
                        {"role": "system", "content": (prompt_override or DIGEST_PROMPT).strip()},
                        {"role": "user", "content": payload_text},
                    ],
                    temperature=max(0.2, min(0.68, p_temp)),
                    max_tokens=1800,
                    reasoning_effort=self.config.effective_recap_reasoning_effort,
                    timeout_sec=50,
                )
                ai_html = _linkify_anchors(markdown_to_tg_html(_strip_forbidden_terms(raw_ai[:3800])), anchor_map)
            except LLMError as exc:
                log.warning("digest llm summary skipped: %s", exc)

        if ai_html:
            blocks.append(ai_html)
        elif transcript.strip():
            blocks.append("<b>今日时段爬楼脉络</b>\n\n" + self._build_rule_based_recap_html(chat_msgs, anchor_map))

        if items:
            fb_lines: list[str] = []
            for it in items[:20]:
                tag = "本群" if False else ("通用" if False else "通用")
                klabel = "Bug" if it["kind"] == "bug" else "建议"
                dup_txt = f" ×{it['mentions_count']}" if it["mentions_count"] > 1 else ""
                st_txt = f" [{it['imported_receipt']}]" if it["status"] == "imported" and it["imported_receipt"] else (
                    " [已忽略]" if it["status"] == "ignored" else ""
                )
                link = tg_message_link(it["chat_id"], it["message_id"])
                ref = f' <a href="{link}">↗</a>' if link else ""
                who = html.escape(self._disp_name(it["user_name"] or "群友"))
                fb_lines.append(
                    f"<code>#{it['id']}</code> <code>{tag}·{klabel}</code>{dup_txt}{st_txt} "
                    f"{html.escape(it['summary'])} — {who}{ref}"
                )
            if len(items) > 20:
                fb_lines.append(f"<i>…其余 {len(items) - 20} 条可在后台或 /ccfeedbacks 查看</i>")
            blocks.append(f"<b>反馈明细（{len(items)}）</b>\n<blockquote>" + "\n".join(fb_lines) + "</blockquote>")
        elif any(k in (chat_title or "").lower() for k in ("反馈")):
            blocks.append("<i>今日暂无新收录的 Bug 或功能建议。</i>")

        return "\n\n".join(blocks), items, stats

