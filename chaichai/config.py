"""环境变量与配置文件加载（严格无明文默认密钥）。"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path


def _parse_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        key = k.strip()
        val = v.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in {"'", '"'}:
            val = val[1:-1]
        if key:
            out[key] = val
    return out


def _csv_ints(raw: str) -> tuple[int, ...]:
    items: list[int] = []
    text = str(raw or "")
    for sep in ("，", "；", ";", "\n", "\r", "\t", " "):
        text = text.replace(sep, ",")
    for part in text.split(","):
        s = part.strip()
        if not s:
            continue
        try:
            items.append(int(s))
        except ValueError:
            continue
    return tuple(dict.fromkeys(items))


def _csv_strs(raw: str) -> tuple[str, ...]:
    text = str(raw or "")
    for sep in ("，", "；", ";", "\n", "\r"):
        text = text.replace(sep, ",")
    items = [p.strip().lstrip("@").lower() for p in text.split(",") if p.strip()]
    return tuple(dict.fromkeys(items))


def _int_env(env: dict[str, str], key: str, default: int, lo: int, hi: int) -> int:
    try:
        v = int(str(env.get(key, "")).strip() or default)
    except ValueError:
        v = default
    return max(lo, min(hi, v))


def _bool_env(env: dict[str, str], key: str, default: bool) -> bool:
    raw = str(env.get(key, "")).strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Config:
    # Telegram
    bot_token: str = ""
    bot_name: str = "柴柴"
    bot_aliases: tuple[str, ...] = ("柴柴", "chaichai", "柴犬")
    tg_api_base: str = "https://api.telegram.org"
    tg_proxy_url: str = ""
    poll_timeout_sec: int = 25

    # Ownership & scope
    owner_tg_ids: tuple[int, ...] = ()
    owner_usernames: tuple[str, ...] = ()
    anon_admin_name: str = "柴柴主子"
    allowed_chat_ids: tuple[int, ...] = ()  # 空表示不限制群组
    digest_chat_id: int = 0                 # 兼容单目标；多目标请使用 digest_chat_ids
    digest_chat_ids: tuple[int, ...] = ()   # 支持填多个群组（负数）或私聊 Chat ID

    # Storage & Knowledge
    data_dir: Path = field(default_factory=lambda: Path("./data"))
    knowledge_dir: Path = field(default_factory=lambda: Path(__file__).resolve().parent / "knowledge")
    timezone: str = "Asia/Shanghai"

    # LLM (OpenAI-compatible)
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = "gpt-4o-mini"
    llm_gate_model: str = ""                # 可选轻量门控模型，留空则复用 llm_model
    llm_proxy_url: str = ""
    llm_timeout_sec: int = 40
    llm_temperature: float = 0.55
    llm_max_tokens: int = 900
    llm_reasoning_effort: str = ""          # "" | none | minimal | low | medium | high
    llm_recap_reasoning_effort: str = "none"  # ""(跟随默认) | none | minimal | low | medium | high

    @property
    def effective_recap_reasoning_effort(self) -> str:
        return self.llm_recap_reasoning_effort or self.llm_reasoning_effort

    # Web Search (optional online knowledge base)
    web_search_enabled: bool = True
    web_search_provider: str = "auto"       # auto | tavily | searxng | bocha | ddg | off
    web_search_api_key: str = ""
    web_search_endpoint: str = ""
    web_search_proxy_url: str = ""
    web_search_max_results: int = 4

    # Restraint Gate / Anti-spam
    owner_wait_sec: int = 60                # 有人 @主人 后等待主人回复的秒数
    owner_active_quiet_sec: int = 120       # 主人发言后静默不主动插话的秒数
    user_cooldown_sec: int = 40             # 同一用户主动问答冷却
    group_proactive_cooldown_sec: int = 180 # 同群主动插话冷却
    enable_proactive_qa: bool = True        # 是否允许对未 @ 但明确求助的产品问题主动回答
    context_window_messages: int = 10       # 传入 LLM 的最近群聊上下文条数

    # Daily Digest
    digest_hour: int = 22                   # 北京时间每日汇总小时 (0-23)
    digest_minute: int = 0

    # Weather (Open-Meteo free + optional Caiyun API)
    caiyun_api_base: str = "https://api.caiyunapp.com"
    caiyun_api_token: str = ""


    # Image Generation (optional, can also be configured in Web Admin)
    image_enabled: bool = False
    image_protocol: str = "openai_images"   # openai_images | chat_image
    image_base_url: str = ""
    image_api_key: str = ""
    image_model: str = "gpt-image-1"
    image_size: str = "1024x1024"
    image_quality: str = "standard"
    image_proxy_url: str = ""

    # Web Admin Console
    admin_enabled: bool = True
    admin_host: str = "127.0.0.1"
    admin_port: int = 8096
    admin_password: str = ""
    admin_secret: str = ""
    admin_base_path: str = ""               # e.g. /chaichai/admin when behind Nginx subpath

    @property
    def db_path(self) -> Path:
        return self.data_dir / "chaichai.sqlite3"

    @property
    def effective_gate_model(self) -> str:
        return self.llm_gate_model.strip() or self.llm_model.strip()

    @property
    def llm_ready(self) -> bool:
        return bool(self.llm_base_url.strip() and self.llm_api_key.strip() and self.llm_model.strip())

    @property
    def configured_digest_chat_ids(self) -> tuple[int, ...]:
        items: list[int] = []
        for cid in self.digest_chat_ids:
            if cid and cid not in items:
                items.append(cid)
        if self.digest_chat_id and self.digest_chat_id not in items:
            items.append(self.digest_chat_id)
        return tuple(items)

    @property
    def effective_digest_chat_ids(self) -> tuple[int, ...]:
        cfg = self.configured_digest_chat_ids
        if cfg:
            return cfg
        return (self.owner_tg_ids[0],) if self.owner_tg_ids else ()

    @property
    def effective_digest_chat_id(self) -> int:
        ids = self.effective_digest_chat_ids
        return ids[0] if ids else 0

    def is_owner(self, user_id: int | None, username: str | None = None) -> bool:
        if user_id is not None and user_id in self.owner_tg_ids:
            return True
        if username and username.strip().lstrip("@").lower() in self.owner_usernames:
            return True
        return False

    def is_chat_allowed(self, chat_id: int, chat_type: str = "") -> bool:
        if chat_type == "private":
            return True
        if not self.allowed_chat_ids:
            return True
        return chat_id in self.allowed_chat_ids

    @classmethod
    def load(cls, env_file: Path | None = None) -> "Config":
        merged: dict[str, str] = {}
        candidate = env_file or Path(os.environ.get("CHAICHAI_ENV_FILE", ".env"))
        try:
            has_env_file = candidate.is_file()
        except OSError:
            has_env_file = False
        if has_env_file:
            try:
                merged.update(_parse_env_file(candidate))
            except OSError:
                pass
        merged.update(os.environ)

        def s(key: str, default: str = "") -> str:
            return str(merged.get(key, default) or default).strip()

        aliases_raw = s("CHAICHAI_ALIASES", "柴柴,chaichai,柴犬")
        aliases = tuple(p.strip().lower() for p in aliases_raw.split(",") if p.strip()) or ("柴柴", "chaichai")
        try:
            temp = float(s("LLM_TEMPERATURE", "0.55"))
        except ValueError:
            temp = 0.55
        temp = max(0.0, min(1.5, temp))

        digest_ids = _csv_ints(s("DIGEST_CHAT_ID", ""))
        return cls(
            bot_token=s("TELEGRAM_BOT_TOKEN"),
            bot_name=s("CHAICHAI_NAME", "柴柴"),
            bot_aliases=aliases,
            tg_api_base=s("TELEGRAM_API_BASE", "https://api.telegram.org").rstrip("/"),
            tg_proxy_url=s("TELEGRAM_PROXY_URL", ""),
            poll_timeout_sec=_int_env(merged, "TELEGRAM_POLL_TIMEOUT", 25, 5, 55),
            owner_tg_ids=_csv_ints(s("OWNER_TG_IDS")),
            owner_usernames=_csv_strs(s("OWNER_TG_USERNAMES")),
            allowed_chat_ids=_csv_ints(s("ALLOWED_CHAT_IDS")),
            digest_chat_id=digest_ids[0] if digest_ids else 0,
            digest_chat_ids=digest_ids,
            data_dir=Path(s("CHAICHAI_DATA_DIR", "./data")).expanduser(),
            knowledge_dir=Path(s("CHAICHAI_KNOWLEDGE_DIR", str(Path(__file__).resolve().parent / "knowledge"))).expanduser(),
            timezone=s("CHAICHAI_TIMEZONE", "Asia/Shanghai"),
            llm_base_url=s("LLM_BASE_URL").rstrip("/"),
            llm_api_key=s("LLM_API_KEY"),
            llm_model=s("LLM_MODEL", "gpt-4o-mini"),
            llm_gate_model=s("LLM_GATE_MODEL", ""),
            llm_proxy_url=s("LLM_PROXY_URL", s("TELEGRAM_PROXY_URL", "")),
            llm_timeout_sec=_int_env(merged, "LLM_TIMEOUT_SEC", 40, 5, 120),
            llm_temperature=temp,
            llm_max_tokens=_int_env(merged, "LLM_MAX_TOKENS", 900, 128, 4096),
            llm_reasoning_effort=s("LLM_REASONING_EFFORT", "").lower(),
            llm_recap_reasoning_effort=s("LLM_RECAP_REASONING_EFFORT", "none").lower(),
            web_search_enabled=_bool_env(merged, "WEB_SEARCH_ENABLED", True),
            web_search_provider=s("WEB_SEARCH_PROVIDER", "auto").lower(),
            web_search_api_key=s("WEB_SEARCH_API_KEY", ""),
            web_search_endpoint=s("WEB_SEARCH_ENDPOINT", "").rstrip("/"),
            web_search_proxy_url=s("WEB_SEARCH_PROXY_URL", s("TELEGRAM_PROXY_URL", "")),
            web_search_max_results=_int_env(merged, "WEB_SEARCH_MAX_RESULTS", 4, 1, 8),
            owner_wait_sec=_int_env(merged, "OWNER_WAIT_SEC", 60, 10, 600),
            owner_active_quiet_sec=_int_env(merged, "OWNER_ACTIVE_QUIET_SEC", 120, 0, 1800),
            user_cooldown_sec=_int_env(merged, "USER_COOLDOWN_SEC", 40, 0, 600),
            group_proactive_cooldown_sec=_int_env(merged, "GROUP_PROACTIVE_COOLDOWN_SEC", 180, 0, 3600),
            enable_proactive_qa=_bool_env(merged, "ENABLE_PROACTIVE_QA", True),
            context_window_messages=_int_env(merged, "CONTEXT_WINDOW_MESSAGES", 10, 0, 30),
            digest_hour=_int_env(merged, "DIGEST_HOUR", 22, 0, 23),
            digest_minute=_int_env(merged, "DIGEST_MINUTE", 0, 0, 59),
            caiyun_api_base=s("CAIYUN_API_BASE", "https://api.caiyunapp.com").rstrip("/"),
            caiyun_api_token=s("CAIYUN_API_TOKEN", ""),
            image_enabled=_bool_env(merged, "IMAGE_ENABLED", False),
            image_protocol=s("IMAGE_PROTOCOL", "openai_images").lower(),
            image_base_url=s("IMAGE_BASE_URL", "").rstrip("/"),
            image_api_key=s("IMAGE_API_KEY", ""),
            image_model=s("IMAGE_MODEL", "gpt-image-1"),
            image_size=s("IMAGE_SIZE", "1024x1024"),
            image_quality=s("IMAGE_QUALITY", "standard"),
            image_proxy_url=s("IMAGE_PROXY_URL", s("LLM_PROXY_URL", s("TELEGRAM_PROXY_URL", ""))),
            admin_enabled=_bool_env(merged, "CHAICHAI_ADMIN_ENABLED", True),
            admin_host=s("CHAICHAI_ADMIN_HOST", "127.0.0.1"),
            admin_port=_int_env(merged, "CHAICHAI_ADMIN_PORT", 8096, 0, 65535),
            admin_password=s("CHAICHAI_ADMIN_PASSWORD", ""),
            admin_secret=s("CHAICHAI_ADMIN_SECRET", ""),
            admin_base_path=("/" + s("CHAICHAI_ADMIN_BASE_PATH", "").strip("/")) if s("CHAICHAI_ADMIN_BASE_PATH", "").strip("/") else "",
        )
