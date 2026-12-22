"""柴柴活人情感灵魂 2.0 扩展：
1. 智能情绪贴纸引擎（StickerSoulManager）：
   - 内置实测可用的 Telegram 公开柴犬/萌宠贴纸包自动同步 + 群聊静默收集群友贴纸 + 手动收藏/导入任意贴纸包；
   - 按贴纸自带 Emoji 自动映射 11 类情绪与场景桶，实现「回复带贴图 / 纯贴图斗图回复 / 主动发贴图」，严格单群冷却与最近防复读。
2. 每日随机暖场热场 + 冷场自动破冰引擎（ProactiveWarmupEngine）：
   - 每天每群在清醒窗口内生成不固定的随机自然时刻冒泡热场；
   - 监测活跃群长时间无人发言（默认 ≥ 6h）时主动出来找自然好接的话题，严守「上一条是柴柴暖场没人接绝不连环自言自语」底线，并可顺手配贴切贴纸。

纯标准库，零私有服务依赖。
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import html
import logging
import random
import re
import threading
import time
from typing import Any
from zoneinfo import ZoneInfo

log = logging.getLogger("chaichai.sticker_warmup")

# 经实测 100% 可用且情绪覆盖丰富的 Telegram 公开柴犬 & 官方萌宠贴纸包
DEFAULT_STICKER_PACKS: tuple[str, ...] = ("ShibaDog", "Shiba_Inu", "UtyaDuck")

# Emoji -> 情绪/场景标签映射（一张贴纸可同时命中多个标签）
_EMOJI_TAG_RULES: tuple[tuple[str, str], ...] = (
    ("celebrating", "🎉🏆🔥🥳🤩🙌👏💪💯😎✨🥂🍾🌈🌟🥇"),
    ("laugh", "😂🤣😆😁😜😛🤪🙃😹😄😃"),
    ("affectionate", "❤️❤🥰😍😘😚💘🤗🫶💓💕🌹💋💖💗"),
    ("distressed", "😢😭😔😞💔🥺😿😥😓🙁☹️😣😖"),
    ("exhausted", "😴😪🥱😫😩😵💦💤⏰"),
    ("frustrated", "😡😠🤬😤😒🙄💢👎"),
    ("anxious", "😨😱😰😳😬😧😦😟😮😲"),
    ("teasing", "😈😏🌚🤡🤷🤪👀💅"),
    ("greeting", "👋😊😀😃😄🙂🐶🐕☀️🌸🍺"),
    ("curious", "🤔👀❓🧐😶🫥🤫😐"),
    ("approve", "👍👌🫡🤝🙏✅"),
)

# 情绪名 / 场景名 -> 优先检索的贴纸标签序列
EMOTION_TO_STICKER_TAGS: dict[str, tuple[str, ...]] = {
    "celebrating": ("celebrating", "laugh", "approve"),
    "laugh": ("laugh", "celebrating", "teasing"),
    "affectionate": ("affectionate", "greeting", "approve"),
    "distressed": ("affectionate", "distressed"),
    "exhausted": ("exhausted", "affectionate", "greeting"),
    "frustrated": ("frustrated", "teasing", "distressed"),
    "anxious": ("affectionate", "anxious", "approve"),
    "teasing_banter": ("teasing", "laugh", "frustrated"),
    "teasing": ("teasing", "laugh"),
    "lonely_bored": ("greeting", "curious", "affectionate"),
    "reunion": ("greeting", "affectionate", "celebrating"),
    "daily_warmup": ("greeting", "laugh", "curious", "affectionate"),
    "idle_icebreaker": ("curious", "greeting", "teasing", "exhausted"),
    "neutral": ("greeting", "laugh", "curious", "approve"),
}

# 中文情绪别名 -> 标准标签
CN_TAG_ALIAS: dict[str, str] = {
    "开心": "celebrating", "高兴": "celebrating", "庆祝": "celebrating", "喜讯": "celebrating", "牛": "celebrating",
    "笑": "laugh", "大笑": "laugh", "搞笑": "laugh", "哈哈": "laugh", "乐": "laugh",
    "暖": "affectionate", "爱": "affectionate", "贴贴": "affectionate", "抱抱": "affectionate", "安慰": "affectionate", "比心": "affectionate", "夸": "affectionate",
    "难过": "distressed", "哭": "distressed", "委屈": "distressed", "破防": "distressed", "伤心": "distressed",
    "困": "exhausted", "累": "exhausted", "熬夜": "exhausted", "晚安": "exhausted", "睡觉": "exhausted", "摸鱼": "exhausted",
    "气": "frustrated", "生气": "frustrated", "无语": "frustrated", "炸毛": "frustrated", "烦": "frustrated",
    "慌": "anxious", "震惊": "anxious", "紧张": "anxious", "吓": "anxious",
    "损": "teasing", "嘲讽": "teasing", "坏笑": "teasing", "搞怪": "teasing", "阴阳": "teasing", "傲娇": "teasing",
    "打招呼": "greeting", "早安": "greeting", "嗨": "greeting", "你好": "greeting", "柴犬": "greeting", "暖场": "greeting",
    "好奇": "curious", "吃瓜": "curious", "暗中观察": "curious", "探头": "curious", "问号": "curious",
    "赞": "approve", "点赞": "approve", "收到": "approve", "ok": "approve", "棒": "approve",
}

_STICKER_PACK_URL_RE = re.compile(r"(?:https?://)?(?:t\.me|telegram\.me)/addstickers/([A-Za-z0-9_]{3,64})", re.I)
_STICKER_COLLECT_NATURAL_RE = re.compile(
    r"^(?:请|麻烦|帮我)?(?:收藏|记住|记下|收下|学一下|存一下|存下)(?:这[张个枚])?(?:贴纸|贴图|表情包)(?:\s*(.+))?$",
    re.I,
)
_STICKER_IMPORT_NATURAL_RE = re.compile(
    r"^(?:请|麻烦|帮我)?(?:导入|添加|收藏|收录|学习)(?:这个|这套)?(?:贴纸包|贴图包|表情包)[\s:：]*(.+)$",
    re.I,
)


def map_emoji_to_tags(emoji: str, extra_hint: str = "") -> list[str]:
    """根据贴纸自带 Emoji 及可选中文提示映射为标准情绪标签列表。"""
    em = str(emoji or "").strip()
    tags: list[str] = []
    for tag, chars in _EMOJI_TAG_RULES:
        if em and any(ch in em for ch in chars):
            tags.append(tag)
    hint = str(extra_hint or "").strip().lower()
    if hint:
        for tok in re.split(r"[\s,，/|]+", hint):
            if not tok:
                continue
            if tok in EMOTION_TO_STICKER_TAGS:
                tags.append(tok)
            else:
                for k, v in CN_TAG_ALIAS.items():
                    if k in tok:
                        tags.append(v)
    if not tags:
        tags.append("greeting")
    return list(dict.fromkeys(tags))


def extract_sticker_pack_name(raw: str) -> str:
    """从链接 `https://t.me/addstickers/ShibaDog` 或纯包名中提取合法贴纸包名。"""
    s = str(raw or "").strip()
    if not s:
        return ""
    m = _STICKER_PACK_URL_RE.search(s)
    if m:
        return m.group(1)
    tok = s.split()[0].strip()
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{2,63}", tok):
        return tok
    return ""


def extract_natural_sticker_intent(text: str, *, has_reply_sticker: bool = False) -> dict[str, str] | None:
    """识别自然口语收藏贴纸或导入整套贴纸包意图（支持直接回复任意贴纸说「导入这套贴纸包」）。"""
    s = " ".join(str(text or "").strip().split())
    if not s or len(s) > 120:
        return None
    m_url = _STICKER_PACK_URL_RE.search(s)
    if m_url and any(k in s for k in ("贴纸", "贴图", "表情", "导入", "添加", "收藏", "收下", "学")):
        return {"action": "import_pack", "pack": m_url.group(1), "tags": ""}
    if has_reply_sticker and re.search(r"(?:导入|添加|加入|收下|收藏|收录|拉取)(?:这[套个])?(?:整套)?(?:贴纸包|贴图包|表情包|整套)", s):
        return {"action": "import_reply_pack", "pack": "", "tags": ""}
    m_imp = _STICKER_IMPORT_NATURAL_RE.match(s)
    if m_imp:
        pk = extract_sticker_pack_name(m_imp.group(1))
        if pk:
            return {"action": "import_pack", "pack": pk, "tags": ""}
    if has_reply_sticker:
        m_col = _STICKER_COLLECT_NATURAL_RE.match(s)
        if m_col:
            return {"action": "save_reply", "pack": "", "tags": str(m_col.group(1) or "").strip()}
    return None


class StickerSoulManager:
    """智能情绪贴纸管理器：三源收集 + 情绪精准匹配 + 单群防刷冷却 + 最近防复读。"""

    def __init__(self, storage: Any, api: Any):
        self.storage = storage
        self.api = api
        self._lock = threading.Lock()
        self._chat_cooldowns: dict[int, float] = {}
        self._recent_sent: dict[int, list[str]] = {}
        self._synced_packs: dict[str, float] = {}
        self._seed_running = False

    def parse_pack_names(self, raw_csv: str) -> list[str]:
        items = [extract_sticker_pack_name(x) for x in re.split(r"[,，\s;]+", str(raw_csv or "")) if x.strip()]
        out = [x for x in items if x]
        return list(dict.fromkeys(out)) or list(DEFAULT_STICKER_PACKS)

    def sync_sticker_pack(self, pack_name: str, *, source: str = "pack", max_items: int = 50) -> dict[str, Any]:
        """拉取指定 Telegram 贴纸包并缓存至 SQLite sticker_pool。"""
        name = extract_sticker_pack_name(pack_name)
        if not name:
            return {"ok": False, "error": "贴纸包名称不合法"}
        if not hasattr(self.api, "get_sticker_set"):
            return {"ok": False, "error": "当前 API 客户端不支持读取贴纸包"}
        res = self.api.get_sticker_set(name)
        if not isinstance(res, dict):
            return {"ok": False, "error": f"未能读取贴纸包 {name}"}
        stickers = res.get("stickers") or []
        title = str(res.get("title") or name)
        added = 0
        for st in stickers[: max(1, int(max_items))]:
            if not isinstance(st, dict):
                continue
            fid = str(st.get("file_id") or "").strip()
            uid = str(st.get("file_unique_id") or fid).strip()
            if not fid:
                continue
            em = str(st.get("emoji") or "").strip()
            tags = map_emoji_to_tags(em)
            self.storage.upsert_sticker(
                file_unique_id=uid,
                file_id=fid,
                emoji=em,
                tags=",".join(tags),
                set_name=name,
                chat_id=0,
                source=source,
            )
            added += 1
        with self._lock:
            self._synced_packs[name] = time.time()
        return {"ok": True, "name": name, "title": title, "count": added}

    def ensure_default_packs_seeded(self, packs_csv: str, *, async_mode: bool = True) -> None:
        """若贴纸池过空或默认包尚未同步，异步拉取默认贴纸包（避免阻断消息响应）。"""
        pack_list = self.parse_pack_names(packs_csv)
        now = time.time()
        need: list[str] = []
        with self._lock:
            if self._seed_running:
                return
            for pk in pack_list:
                last_t = self._synced_packs.get(pk, 0.0)
                if now - last_t >= 6 * 3600:
                    if not self.storage.has_stickers_from_set(pk):
                        need.append(pk)
                    else:
                        self._synced_packs[pk] = now
            if not need:
                return
            self._seed_running = True

        def _run() -> None:
            try:
                for pk in need:
                    try:
                        r = self.sync_sticker_pack(pk, source="builtin_pack", max_items=45)
                        if r.get("ok"):
                            log.info("synced sticker pack %s (%s): %d stickers", pk, r.get("title"), r.get("count"))
                    except Exception as exc:
                        log.debug("sticker pack sync skipped (%s): %s", pk, exc)
            finally:
                with self._lock:
                    self._seed_running = False

        if async_mode:
            threading.Thread(target=_run, name="chaichai-sticker-seed", daemon=True).start()
        else:
            _run()

    def observe_sticker_message(
        self,
        *,
        chat_id: int,
        sticker_obj: dict[str, Any],
        auto_collect: bool = True,
        extra_tags: str = "",
        source: str = "chat_learned",
    ) -> dict[str, Any] | None:
        """记录群友发出的贴纸（按 file_unique_id 去重并自动打情绪标签）。"""
        if not isinstance(sticker_obj, dict):
            return None
        fid = str(sticker_obj.get("file_id") or "").strip()
        uid = str(sticker_obj.get("file_unique_id") or fid).strip()
        if not fid:
            return None
        em = str(sticker_obj.get("emoji") or "").strip()
        set_name = str(sticker_obj.get("set_name") or "").strip()
        tags = map_emoji_to_tags(em, extra_tags)
        if auto_collect:
            self.storage.upsert_sticker(
                file_unique_id=uid,
                file_id=fid,
                emoji=em,
                tags=",".join(tags),
                set_name=set_name,
                chat_id=int(chat_id),
                source=source,
            )
        return {
            "file_id": fid,
            "file_unique_id": uid,
            "emoji": em,
            "set_name": set_name,
            "tags": tags,
        }

    def can_send_sticker(self, chat_id: int, *, cooldown_sec: int = 120, now: float | None = None) -> bool:
        ts = float(now if now is not None else time.time())
        cd = max(10, int(cooldown_sec or 120))
        with self._lock:
            last = self._chat_cooldowns.get(int(chat_id), 0.0)
            return (ts - last) >= cd

    def mark_sticker_sent(self, chat_id: int, file_unique_id: str, *, now: float | None = None) -> None:
        ts = float(now if now is not None else time.time())
        cid = int(chat_id)
        with self._lock:
            self._chat_cooldowns[cid] = ts
            hist = self._recent_sent.setdefault(cid, [])
            if file_unique_id:
                hist.append(file_unique_id)
                del hist[:-8]

    def pick_sticker(
        self,
        *,
        chat_id: int,
        emotion_or_scene: str = "neutral",
        prefer_emoji: str = "",
        exclude_unique_id: str = "",
        rng: random.Random | None = None,
    ) -> dict[str, Any] | None:
        """从贴纸池中挑出与当前情绪/表情最契合的一张贴纸（优先本群熟画风、避开近期复读）。"""
        cid = int(chat_id)
        with self._lock:
            recent = set(self._recent_sent.get(cid, []))
        if exclude_unique_id:
            recent.add(exclude_unique_id)

        tags: list[str] = []
        if prefer_emoji:
            tags.extend(map_emoji_to_tags(prefer_emoji))
        tags.extend(EMOTION_TO_STICKER_TAGS.get(str(emotion_or_scene or "neutral"), ("greeting", "laugh")))
        tags = list(dict.fromkeys(tags))

        picker = rng or random
        # 1. 先按精准 Emoji 匹配不同图（斗图超有默契）
        if prefer_emoji:
            same_em = self.storage.find_stickers(chat_id=cid, emoji=prefer_emoji, limit=18)
            fresh = [s for s in same_em if s.get("file_unique_id") not in recent]
            pool = fresh or [s for s in same_em if s.get("file_unique_id") != exclude_unique_id]
            if pool:
                return picker.choice(pool[:6])

        # 2. 按情绪标签依次匹配（优先本群收藏 + 全局精选）
        for tag in tags:
            rows = self.storage.find_stickers(chat_id=cid, tag=tag, limit=24)
            fresh = [s for s in rows if s.get("file_unique_id") not in recent]
            pool = fresh or [s for s in rows if s.get("file_unique_id") != exclude_unique_id]
            if pool:
                return picker.choice(pool[:8])

        # 3. 兜底任意可用贴纸
        any_rows = self.storage.find_stickers(chat_id=cid, limit=24)
        fresh = [s for s in any_rows if s.get("file_unique_id") not in recent]
        pool = fresh or [s for s in any_rows if s.get("file_unique_id") != exclude_unique_id]
        return picker.choice(pool[:10]) if pool else None

    def send_related_sticker(
        self,
        *,
        chat_id: int,
        emotion_or_scene: str,
        prefer_emoji: str = "",
        exclude_unique_id: str = "",
        reply_to_message_id: int | None = None,
        thread_id: int | None = None,
        cooldown_sec: int = 120,
        bypass_cooldown: bool = False,
        packs_csv: str = "",
        now: float | None = None,
    ) -> dict[str, Any] | None:
        """选图 + 冷却检查 + 真实发送贴纸，成功返回所发贴纸字典，失败或冷却中返回 None。"""
        if not hasattr(self.api, "send_sticker"):
            return None
        if not bypass_cooldown and not self.can_send_sticker(chat_id, cooldown_sec=cooldown_sec, now=now):
            return None
        chosen = self.pick_sticker(
            chat_id=chat_id,
            emotion_or_scene=emotion_or_scene,
            prefer_emoji=prefer_emoji,
            exclude_unique_id=exclude_unique_id,
        )
        if not chosen:
            if packs_csv:
                self.ensure_default_packs_seeded(packs_csv, async_mode=True)
            return None
        try:
            sent = self.api.send_sticker(
                chat_id,
                str(chosen["file_id"]),
                reply_to_message_id=reply_to_message_id,
                thread_id=thread_id,
            )
            if sent:
                uid = str(chosen.get("file_unique_id") or "")
                self.mark_sticker_sent(chat_id, uid, now=now)
                self.storage.bump_sticker_sent(uid)
                return chosen
        except Exception as exc:
            log.debug("send_related_sticker skipped (%s): %s", chat_id, exc)
        return None


# ── 2. 每日随机暖场热场 + 冷场自动破冰引擎 ─────────────────────
WARMUP_PROMPT_TEMPLATE = """你是群里的活人群友「柴柴」。现在你要主动在群里冒个泡{scene_title}。
请直接用【当前启用人设】的性格、口癖和方言，说 **1–2 句极其自然、松弛、像真人群友随手敲出来的开场话茬**（20–75 字以内）。

硬性要求：
1. **绝对禁止说任何尴尬机器人套话**：严禁说「大家好，群里好久没人说话了」「我来活跃一下气氛」「大家今天过得怎么样呀」「新的一天加油哦」。
2. **要有活人感和好接的话茬**：可以顺着当前时间点（干饭、摸鱼、周五倒计时、晚间看片听歌、周末躺平）、本群平时爱聊的熟梗/话题氛围，或者抛一个轻松有趣的小吐槽/小问题，让群友一眼就想接一嘴。
3. 可选使用 `||` 自然分成 2 条极短连发气泡（不强制）。不要列清单、不要加标题、不要发网址。
{isolation_note}"""

_FALLBACK_WARMUP_LINES: dict[str, tuple[str, ...]] = {
    "morning": (
        "刚摸着手机醒过来，大伙今天这班上得还顺溜不？",
        "上午这波摸鱼启动了没有，有没有啥新鲜瓜分我一口～",
    ),
    "lunch": (
        "到饭点了各位，今天中午打算吃啥，让我云蹭一口解解馋～",
        "午休时间到！刚扒拉完饭准备趴着刷会儿群，大家都在忙啥呢",
    ),
    "afternoon": (
        "下午这会儿最容易犯困了，各位打工人还在硬扛还是已经开摸了？",
        "摸鱼雷达响了，今天群里大伙都在折腾啥好玩意儿呢",
    ),
    "friday_eve": (
        "周五下午的空气都是甜的！各位今晚和周末安排啥节目了？",
        "倒数下班啦！这周大伙最想吐槽或者最爽的事是啥，来唠两句～",
    ),
    "evening": (
        "下班没各位？晚饭整点啥硬菜犒劳自己呀",
        "忙完一天终于松口气了，大伙今晚准备看片、听歌还是继续冲浪？",
    ),
    "night_prime": (
        "晚上黄金冲浪档上线～大伙今晚都在刷啥好片或者听啥歌呢？",
        "天黑了该出来冒泡啦，有没有啥今天遇到的离谱事分享出来乐呵乐呵",
    ),
    "idle": (
        "探个狗头出来瞅一眼，大伙今天这是都埋头搞大事去了吗～",
        "半天没听见动静，我偷偷出来刷个存在感，最近大伙都在折腾啥新东西呢？",
        "悄咪咪冒个泡，有没有人来唠五毛钱的，不然我又要自己啃骨头去了～",
    ),
}


def compute_daily_random_minute(
    day: str,
    chat_id: int,
    *,
    start_hour: int = 10,
    end_hour: int = 21,
) -> int:
    """按日期与群 ID 生成每天各不相同的自然随机分钟数（[start_hour*60, end_hour*60)）。"""
    sh = max(7, min(22, int(start_hour or 10)))
    eh = max(sh + 1, min(23, int(end_hour or 21)))
    lo = sh * 60
    hi = eh * 60 - 1
    digest = hashlib.sha256(f"{day}:{int(chat_id)}:chaichai-daily-warmup".encode("utf-8")).digest()
    val = int.from_bytes(digest[:4], "big")
    return lo + (val % max(1, hi - lo + 1))


class ProactiveWarmupEngine:
    """每日随机暖场热场 + 长时间冷场自动破冰找话题调度引擎。"""

    def __init__(self, bot: Any):
        self.bot = bot
        self._lock = threading.Lock()
        self._last_check_at: float = 0.0

    def _state_key(self, chat_id: int) -> str:
        return f"warmup_state:{int(chat_id)}"

    def _load_state(self, chat_id: int) -> dict[str, Any]:
        raw = self.bot.storage.get_kv(self._state_key(chat_id))
        if not raw:
            return {}
        try:
            import json
            d = json.loads(raw)
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def _save_state(self, chat_id: int, state: dict[str, Any]) -> None:
        import json
        self.bot.storage.set_kv(self._state_key(chat_id), json.dumps(state, ensure_ascii=False))

    def build_warmup_message(
        self,
        *,
        chat_id: int,
        kind: str,  # daily_warmup | idle_icebreaker
        rt: dict[str, Any],
        now: float | None = None,
    ) -> str:
        """结合昼夜生物钟、本群记忆总纲、近期话题与当前人设生成自然开场白。"""
        ts = float(now if now is not None else time.time())
        circ = self.bot.soul.circadian(ts)
        persona = self.bot._effective_persona(chat_id)
        is_official = self.bot._is_official_chat(chat_id)

        if not self.bot.llm.ready:
            pool = _FALLBACK_WARMUP_LINES["idle"] if kind == "idle_icebreaker" else _FALLBACK_WARMUP_LINES.get(circ["slot"], _FALLBACK_WARMUP_LINES["afternoon"])
            return random.choice(pool)

        scene_title = (
            "暖场热场（今天还没跟大家打过招呼，顺手出来自然唠一嘴）"
            if kind == "daily_warmup"
            else "冷场破冰（群里安静了好几个小时，自然探头出来找个轻松好接的话题）"
        )
        isolation_note = (
            "当前是独立通用交流群，严禁提 本系统 或任何产品客服词。"
            if not is_official
            else "轻松群友闲聊口吻，不要生硬推销产品或播报客服公告。"
        )
        sys_prompt = self.bot._compose_persona_prompt(
            "system_prompt",
            persona,
            task_scope="主动暖场找话题",
            base_override=WARMUP_PROMPT_TEMPLATE.format(scene_title=scene_title, isolation_note=isolation_note),
        )
        parts = [
            f"【此刻时间与生物钟】{circ['weekday_cn']} {circ['time_str']}（{circ['label']}）· {circ['vibe']}"
        ]
        distill = self.bot.storage.get_group_distillation(chat_id) if hasattr(self.bot.storage, "get_group_distillation") else None
        if isinstance(distill, dict) and distill:
            vibe_s = str(distill.get("vibe_summary") or "").strip()
            topics_s = str(distill.get("core_topics") or "").strip()
            if vibe_s or topics_s:
                parts.append(f"【本群平时画风与高频话题】{vibe_s[:160]} {topics_s[:160]}".strip())
        recent = self.bot.storage.recent_messages(chat_id, limit=6)
        human_recent = [m for m in recent if not m.get("is_bot") and str(m.get("text") or "").strip()]
        if human_recent:
            lines = [f"- {m.get('user_name') or '群友'}: {str(m.get('text') or '')[:70]}" for m in human_recent[-4:]]
            parts.append("【群里之前最近聊到的话题（仅供参考背景，别生硬复读）】\n" + "\n".join(lines))
        parts.append("请现在直接说出你的 1–2 句自然开场话茬（严禁解释或加引号）：")

        try:
            raw = self.bot.llm.chat(
                [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": "\n\n".join(parts)},
                ],
                temperature=min(0.92, max(0.65, float(persona.get("temperature", 0.72)))),
                max_tokens=180,
            )
            from .human_soul import polish_human_reply
            cleaned = polish_human_reply(raw)
            if cleaned and len(cleaned) >= 4:
                return cleaned
        except Exception as exc:
            log.debug("warmup llm fallback (%s): %s", chat_id, exc)
        pool = _FALLBACK_WARMUP_LINES["idle"] if kind == "idle_icebreaker" else _FALLBACK_WARMUP_LINES.get(circ["slot"], _FALLBACK_WARMUP_LINES["afternoon"])
        return random.choice(pool)

    def trigger_group_warmup(
        self,
        chat_id: int,
        *,
        kind: str = "daily_warmup",
        rt: dict[str, Any] | None = None,
        now: float | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """对指定群执行一次活人暖场/冷场破冰（发自然话题 + 可选贴切贴纸，并记录防连环自言自语状态）。"""
        ts = float(now if now is not None else time.time())
        eff_rt = rt if rt is not None else self.bot.runtime.get_all()
        tz_name = str(eff_rt.get("timezone") or self.bot.config.timezone or "Asia/Shanghai")
        try:
            dt = datetime.fromtimestamp(ts, ZoneInfo(tz_name))
        except Exception:
            dt = datetime.fromtimestamp(ts)
        day = dt.strftime("%Y-%m-%d")

        text = self.build_warmup_message(chat_id=chat_id, kind=kind, rt=eff_rt, now=ts)
        prev_ctx = getattr(self.bot._reply_ctx, "info", None)
        self.bot._reply_ctx.info = None
        try:
            sent, stored = self.bot._send_human_reply(
                chat_id=chat_id,
                answer_text=text,
                quote_id=None,
                thread_id=None,
                footer_html="",
                rt=eff_rt,
                allow_split=bool(eff_rt.get("human_multi_bubble_enabled", True)),
            )
        finally:
            self.bot._reply_ctx.info = prev_ctx

        sticker_sent = None
        if eff_rt.get("human_stickers_enabled", True) and hasattr(self.bot, "stickers"):
            sticker_sent = self.bot.stickers.send_related_sticker(
                chat_id=chat_id,
                emotion_or_scene=kind,
                cooldown_sec=int(eff_rt.get("human_sticker_cooldown_sec", 120) or 120),
                bypass_cooldown=force,
                packs_csv=str(eff_rt.get("human_sticker_packs") or ""),
                now=ts,
            )

        if isinstance(sent, dict) and sent.get("message_id"):
            self.bot.storage.record_message(
                chat_id=chat_id,
                chat_title="",
                message_id=int(sent["message_id"]),
                thread_id=None,
                user_id=self.bot.bot_id or 0,
                user_name=self.bot.config.bot_name,
                username=self.bot.bot_username,
                is_bot=True,
                is_owner=False,
                text=stored or text,
                created_at=ts,
            )

        st = self._load_state(chat_id)
        if st.get("day") != day:
            st = {"day": day, "count": 0, "daily_done": False, "last_sent_at": 0.0, "last_kind": ""}
        st["count"] = int(st.get("count") or 0) + 1
        if kind == "daily_warmup":
            st["daily_done"] = True
        st["last_sent_at"] = ts
        st["last_kind"] = kind
        self._save_state(chat_id, st)
        self.bot.storage.record_bot_event(chat_id, 0, kind, (stored or text)[:100])
        return {"ok": True, "chat_id": int(chat_id), "kind": kind, "text": stored or text, "sticker": bool(sticker_sent)}

    def tick(self, rt: dict[str, Any], *, now: float | None = None, bypass_throttle: bool = False) -> list[dict[str, Any]]:
        """后台调度巡检：检查各活跃群是否到达今日随机暖场时间或长时间冷场破冰条件。"""
        ts = float(now if now is not None else time.time())
        if not bypass_throttle:
            with self._lock:
                if ts - self._last_check_at < 55.0:
                    return []
                self._last_check_at = ts

        if not rt.get("human_emotion_enabled", True):
            return []
        daily_on = bool(rt.get("human_daily_warmup_enabled", True))
        idle_on = bool(rt.get("human_idle_icebreak_enabled", True))
        if not daily_on and not idle_on:
            return []

        tz_name = str(rt.get("timezone") or self.bot.config.timezone or "Asia/Shanghai")
        try:
            dt = datetime.fromtimestamp(ts, ZoneInfo(tz_name))
        except Exception:
            dt = datetime.fromtimestamp(ts)
        day = dt.strftime("%Y-%m-%d")
        now_min = dt.hour * 60 + dt.minute

        start_h = max(7, min(22, int(rt.get("human_warmup_start_hour", 10) or 10)))
        end_h = max(start_h + 1, min(23, int(rt.get("human_warmup_end_hour", 22) or 22)))
        if not (start_h <= dt.hour < end_h):
            return []

        idle_hours = max(2.0, min(48.0, float(rt.get("human_idle_icebreak_hours", 6) or 6)))
        daily_cap = max(1, min(5, int(rt.get("human_warmup_daily_limit", 2) or 2)))
        results: list[dict[str, Any]] = []

        for g in self.bot.storage.list_chat_settings():
            cid = int(g.get("chat_id") or 0)
            if cid >= 0 or g.get("muted") or not g.get("qa_enabled", True):
                continue
            if not bool(g.get("warmup_enabled", True)):
                continue
            if not self.bot.config.is_chat_allowed(cid, "supergroup"):
                continue

            activity = self.bot.storage.get_chat_last_activity(cid)
            last_human_ts = float(activity.get("last_human_at") or 0.0)
            last_any_is_bot = bool(activity.get("last_is_bot", False))
            # 14 天内从未有真实群友说过话的冷/空群不打扰
            if last_human_ts <= 0 or (ts - last_human_ts) > 14 * 86400.0:
                continue

            st = self._load_state(cid)
            same_day = st.get("day") == day
            sent_today = int(st.get("count") or 0) if same_day else 0
            daily_done = bool(st.get("daily_done")) if same_day else False
            last_sent = float(st.get("last_sent_at") or 0.0)
            if sent_today >= daily_cap:
                continue
            if last_sent > 0 and (ts - last_sent) < 4 * 3600.0:
                continue

            # 严守防尬底线：上次暖场/破冰发完后若至今没有任何真实人类回复，绝不再发第二条自言自语！
            if last_sent > 0 and last_human_ts <= last_sent:
                continue

            chosen_kind = ""
            if daily_on and not daily_done:
                target_min = compute_daily_random_minute(day, cid, start_hour=start_h, end_hour=min(end_h, 21))
                # 到达随机时刻后（且群内不在疯狂秒回热聊中，至少空闲 2 分钟再温柔插入）
                if target_min <= now_min <= target_min + 45 and (ts - last_human_ts) >= 120.0:
                    chosen_kind = "daily_warmup"

            if not chosen_kind and idle_on and not last_any_is_bot:
                if (ts - last_human_ts) >= idle_hours * 3600.0:
                    chosen_kind = "idle_icebreaker"

            if chosen_kind:
                try:
                    res = self.trigger_group_warmup(cid, kind=chosen_kind, rt=rt, now=ts)
                    results.append(res)
                    # 单轮巡检最多触发 2 个群，避免同时给多个群齐发显得像群发脚本
                    if len(results) >= 2:
                        break
                except Exception as exc:
                    log.debug("warmup tick failed for %s: %s", cid, exc)
        return results
