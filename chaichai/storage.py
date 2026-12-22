"""SQLite (WAL) 持久化存储：消息统计、反馈池、日报记录、动态 FAQ、选歌缓存与静音设置。"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import json
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any, Iterator
from zoneinfo import ZoneInfo

from .gate import is_command_message

_MEDIA_PLACEHOLDERS = frozenset({"[图片]", "[贴纸]", "[动图]", "[视频]", "[语音]", "[音频]", "[文件]"})


class Storage:
    def __init__(self, db_path: Path, timezone: str = "Asia/Shanghai"):
        self.db_path = db_path
        self.tz = ZoneInfo(timezone)
        self.bot_aliases: tuple[str, ...] = ("柴柴", "chaichai", "柴犬")
        self._lock = threading.RLock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = sqlite3.connect(self.db_path, timeout=20)
            conn.row_factory = sqlite3.Row
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def day_key(self, ts: float | None = None) -> str:
        dt = datetime.fromtimestamp(ts if ts is not None else time.time(), self.tz)
        return dt.strftime("%Y-%m-%d")

    def _init_schema(self) -> None:
        with self.connect() as c:
            c.executescript(
                """
                PRAGMA journal_mode=WAL;
                PRAGMA synchronous=NORMAL;

                CREATE TABLE IF NOT EXISTS kv_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS chat_settings (
                    chat_id INTEGER PRIMARY KEY,
                    title TEXT NOT NULL DEFAULT '',
                    muted INTEGER NOT NULL DEFAULT 0,
                    music_muted INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    day TEXT NOT NULL,
                    chat_id INTEGER NOT NULL,
                    chat_title TEXT NOT NULL DEFAULT '',
                    message_id INTEGER NOT NULL,
                    thread_id INTEGER,
                    user_id INTEGER NOT NULL,
                    user_name TEXT NOT NULL DEFAULT '',
                    username TEXT NOT NULL DEFAULT '',
                    is_bot INTEGER NOT NULL DEFAULT 0,
                    is_owner INTEGER NOT NULL DEFAULT 0,
                    text TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    UNIQUE(chat_id, message_id)
                );
                CREATE INDEX IF NOT EXISTS idx_messages_day_chat ON messages(day, chat_id);
                CREATE INDEX IF NOT EXISTS idx_messages_chat_time ON messages(chat_id, created_at DESC);

                CREATE TABLE IF NOT EXISTS bot_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    day TEXT NOT NULL,
                    chat_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    event_type TEXT NOT NULL,  -- reply | owner_fallback | song | web_search
                    detail TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_bot_events_day ON bot_events(day, event_type);

                CREATE TABLE IF NOT EXISTS feedback_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    day TEXT NOT NULL,
                    chat_id INTEGER NOT NULL,
                    chat_title TEXT NOT NULL DEFAULT '',
                    message_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    user_name TEXT NOT NULL DEFAULT '',
                    username TEXT NOT NULL DEFAULT '',
                    app TEXT NOT NULL DEFAULT 'general',
                    kind TEXT NOT NULL DEFAULT 'bug',        -- bug | suggestion | question
                    suggested_pri TEXT NOT NULL DEFAULT 'P2',
                    summary TEXT NOT NULL DEFAULT '',
                    raw_text TEXT NOT NULL,
                    fingerprint TEXT NOT NULL DEFAULT '',
                    mentions_count INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'new',      -- new | reviewed | imported | ignored
                    imported_receipt TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    UNIQUE(chat_id, message_id)
                );
                CREATE INDEX IF NOT EXISTS idx_feedback_day_status ON feedback_items(day, status);

                CREATE TABLE IF NOT EXISTS daily_digests (
                    day TEXT PRIMARY KEY,
                    content TEXT NOT NULL,
                    stats_json TEXT NOT NULL DEFAULT '{}',
                    sent_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS dynamic_faq (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    app TEXT NOT NULL DEFAULT 'general',
                    title TEXT NOT NULL,
                    tags TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL,
                    created_by INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS learned_knowledge_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL DEFAULT 0,
                    chat_title TEXT NOT NULL DEFAULT '',
                    source_message_id INTEGER NOT NULL DEFAULT 0,
                    app TEXT NOT NULL DEFAULT 'general',
                    title TEXT NOT NULL,
                    tags TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL,
                    question_excerpt TEXT NOT NULL DEFAULT '',
                    answer_excerpt TEXT NOT NULL DEFAULT '',
                    confidence REAL NOT NULL DEFAULT 0.0,
                    status TEXT NOT NULL DEFAULT 'pending',  -- pending | published | revoked | ignored
                    faq_id INTEGER NOT NULL DEFAULT 0,
                    fingerprint TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_learned_status_time ON learned_knowledge_log(status, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_learned_fp ON learned_knowledge_log(fingerprint);

                CREATE TABLE IF NOT EXISTS song_requests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    day TEXT NOT NULL,
                    chat_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    user_name TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL,
                    track_key TEXT NOT NULL,
                    title TEXT NOT NULL,
                    artist TEXT NOT NULL DEFAULT '',
                    share_url TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_song_day ON song_requests(day);

                CREATE TABLE IF NOT EXISTS song_pick_cache (
                    token TEXT PRIMARY KEY,
                    chat_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    message_id INTEGER NOT NULL DEFAULT 0,
                    query TEXT NOT NULL,
                    tracks_json TEXT NOT NULL,
                    expires_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS runtime_settings (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS personas (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    subtitle TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT '',
                    tone_prompt TEXT NOT NULL,
                    owner_fallback_prefix TEXT NOT NULL DEFAULT '',
                    error_reply TEXT NOT NULL DEFAULT '',
                    temperature REAL NOT NULL DEFAULT 0.55,
                    max_tokens INTEGER NOT NULL DEFAULT 900,
                    builtin INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS prompt_versions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    prompt_key TEXT NOT NULL,
                    content TEXT NOT NULL,
                    note TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_prompt_ver_key ON prompt_versions(prompt_key, id DESC);

                CREATE TABLE IF NOT EXISTS keyword_rules (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL DEFAULT 0,       -- 0 表示全部群组生效
                    rule_type TEXT NOT NULL DEFAULT 'reply',  -- reply | block
                    match_mode TEXT NOT NULL DEFAULT 'contains', -- contains | exact | regex
                    pattern TEXT NOT NULL,
                    response TEXT NOT NULL DEFAULT '',
                    action TEXT NOT NULL DEFAULT 'reply',     -- reply | warn | delete | delete_notify
                    cooldown_sec INTEGER NOT NULL DEFAULT 30,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    hits INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS image_requests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    day TEXT NOT NULL,
                    chat_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    user_name TEXT NOT NULL DEFAULT '',
                    prompt TEXT NOT NULL,
                    final_prompt TEXT NOT NULL DEFAULT '',
                    model TEXT NOT NULL DEFAULT '',
                    size TEXT NOT NULL DEFAULT '',
                    style TEXT NOT NULL DEFAULT 'auto',
                    status TEXT NOT NULL DEFAULT 'ok',
                    error TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_img_day_user ON image_requests(day, user_id);
                CREATE INDEX IF NOT EXISTS idx_img_day_chat ON image_requests(day, chat_id);

                CREATE TABLE IF NOT EXISTS user_bones (
                    chat_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    user_name TEXT NOT NULL DEFAULT '',
                    username TEXT NOT NULL DEFAULT '',
                    bones INTEGER NOT NULL DEFAULT 0,
                    streak INTEGER NOT NULL DEFAULT 0,
                    total_checkins INTEGER NOT NULL DEFAULT 0,
                    last_checkin_day TEXT NOT NULL DEFAULT '',
                    guess_wins INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (chat_id, user_id)
                );
                CREATE INDEX IF NOT EXISTS idx_user_bones_rank ON user_bones(chat_id, bones DESC);

                CREATE TABLE IF NOT EXISTS group_quotes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL,
                    chat_title TEXT NOT NULL DEFAULT '',
                    message_id INTEGER NOT NULL DEFAULT 0,
                    author_id INTEGER NOT NULL DEFAULT 0,
                    author_name TEXT NOT NULL DEFAULT '',
                    author_username TEXT NOT NULL DEFAULT '',
                    text TEXT NOT NULL,
                    saved_by_id INTEGER NOT NULL DEFAULT 0,
                    saved_by_name TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_quotes_chat_time ON group_quotes(chat_id, id DESC);

                CREATE TABLE IF NOT EXISTS scheduled_broadcasts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    chat_ids TEXT NOT NULL DEFAULT '',
                    hour INTEGER NOT NULL DEFAULT 20,
                    minute INTEGER NOT NULL DEFAULT 0,
                    weekdays TEXT NOT NULL DEFAULT '1,2,3,4,5,6,7',
                    content TEXT NOT NULL DEFAULT '',
                    dynamic_mode TEXT NOT NULL DEFAULT 'none',   -- none | trending | progress | ideas
                    pin_message INTEGER NOT NULL DEFAULT 0,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    last_run_day TEXT NOT NULL DEFAULT '',
                    last_run_at REAL NOT NULL DEFAULT 0,
                    last_status TEXT NOT NULL DEFAULT '',
                    last_error TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS movie_pick_cache (
                    token TEXT PRIMARY KEY,
                    chat_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    message_id INTEGER NOT NULL DEFAULT 0,
                    mode TEXT NOT NULL DEFAULT 'search',
                    query TEXT NOT NULL DEFAULT '',
                    items_json TEXT NOT NULL,
                    expires_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS ext_pick_cache (
                    token TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    chat_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    payload_json TEXT NOT NULL,
                    expires_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_ext_pick_exp ON ext_pick_cache(expires_at);

                CREATE TABLE IF NOT EXISTS raffles (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL,
                    chat_title TEXT NOT NULL DEFAULT '',
                    message_id INTEGER NOT NULL DEFAULT 0,
                    thread_id INTEGER,
                    prize TEXT NOT NULL,
                    winner_count INTEGER NOT NULL DEFAULT 1,
                    entry_cost_bones INTEGER NOT NULL DEFAULT 0,
                    require_checkin INTEGER NOT NULL DEFAULT 0,
                    creator_id INTEGER NOT NULL DEFAULT 0,
                    creator_name TEXT NOT NULL DEFAULT '',
                    ends_at REAL NOT NULL,
                    status TEXT NOT NULL DEFAULT 'open',      -- open | drawn | cancelled
                    winners_json TEXT NOT NULL DEFAULT '[]',
                    created_at REAL NOT NULL,
                    drawn_at REAL NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_raffles_status_end ON raffles(status, ends_at);

                CREATE TABLE IF NOT EXISTS raffle_entries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    raffle_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    user_name TEXT NOT NULL DEFAULT '',
                    username TEXT NOT NULL DEFAULT '',
                    cost_paid INTEGER NOT NULL DEFAULT 0,
                    joined_at REAL NOT NULL,
                    UNIQUE(raffle_id, user_id)
                );
                CREATE INDEX IF NOT EXISTS idx_raffle_entries_rid ON raffle_entries(raffle_id);

                CREATE TABLE IF NOT EXISTS bone_shop_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL DEFAULT 0,       -- 0 表示全群通用
                    name TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    cost_bones INTEGER NOT NULL DEFAULT 50,
                    stock INTEGER NOT NULL DEFAULT -1,        -- -1 表示不限库存（auto_code 以卡密池为准）
                    per_user_limit INTEGER NOT NULL DEFAULT 0,-- 0 表示不限每人兑换次数
                    delivery_type TEXT NOT NULL DEFAULT 'manual', -- manual | auto_code | perk
                    enabled INTEGER NOT NULL DEFAULT 1,
                    sort_order INTEGER NOT NULL DEFAULT 100,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS bone_shop_codes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    item_id INTEGER NOT NULL,
                    code TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'available', -- available | claimed
                    claimed_by_user_id INTEGER NOT NULL DEFAULT 0,
                    claimed_order_id INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    claimed_at REAL NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_shop_codes_item_status ON bone_shop_codes(item_id, status);

                CREATE TABLE IF NOT EXISTS bone_redemptions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    order_no TEXT NOT NULL UNIQUE,
                    item_id INTEGER NOT NULL,
                    item_name TEXT NOT NULL,
                    chat_id INTEGER NOT NULL,
                    chat_title TEXT NOT NULL DEFAULT '',
                    user_id INTEGER NOT NULL,
                    user_name TEXT NOT NULL DEFAULT '',
                    username TEXT NOT NULL DEFAULT '',
                    cost_bones INTEGER NOT NULL,
                    delivery_type TEXT NOT NULL DEFAULT 'manual',
                    status TEXT NOT NULL DEFAULT 'pending',   -- pending | fulfilled | cancelled
                    delivered_code TEXT NOT NULL DEFAULT '',
                    note TEXT NOT NULL DEFAULT '',
                    dm_delivered INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_redemptions_user ON bone_redemptions(user_id, id DESC);
                CREATE INDEX IF NOT EXISTS idx_redemptions_status ON bone_redemptions(status, id DESC);

                CREATE TABLE IF NOT EXISTS bone_ledger (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    user_name TEXT NOT NULL DEFAULT '',
                    delta INTEGER NOT NULL,
                    balance_after INTEGER NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    ref_id TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_bone_ledger_user ON bone_ledger(chat_id, user_id, id DESC);

                CREATE TABLE IF NOT EXISTS member_profiles (
                    chat_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    user_name TEXT NOT NULL DEFAULT '',
                    username TEXT NOT NULL DEFAULT '',
                    aliases TEXT NOT NULL DEFAULT '',
                    personality TEXT NOT NULL DEFAULT '',
                    speaking_style TEXT NOT NULL DEFAULT '',
                    interests TEXT NOT NULL DEFAULT '',
                    relation_notes TEXT NOT NULL DEFAULT '',
                    sample_quotes TEXT NOT NULL DEFAULT '',
                    msg_count INTEGER NOT NULL DEFAULT 0,
                    last_msg_id INTEGER NOT NULL DEFAULT 0,
                    confidence REAL NOT NULL DEFAULT 0.6,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (chat_id, user_id)
                );
                CREATE INDEX IF NOT EXISTS idx_member_profiles_chat ON member_profiles(chat_id, updated_at DESC);

                CREATE TABLE IF NOT EXISTS group_memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL,
                    chat_title TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL DEFAULT 'fact',
                    topic TEXT NOT NULL,
                    content TEXT NOT NULL,
                    keywords TEXT NOT NULL DEFAULT '',
                    who TEXT NOT NULL DEFAULT '',
                    mentions INTEGER NOT NULL DEFAULT 1,
                    confidence REAL NOT NULL DEFAULT 0.75,
                    source_msg_id INTEGER NOT NULL DEFAULT 0,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_group_memories_chat ON group_memories(chat_id, enabled, updated_at DESC);

                CREATE TABLE IF NOT EXISTS group_distillations (
                    chat_id INTEGER PRIMARY KEY,
                    chat_title TEXT NOT NULL DEFAULT '',
                    vibe_summary TEXT NOT NULL DEFAULT '',
                    core_topics TEXT NOT NULL DEFAULT '',
                    slang_lexicon TEXT NOT NULL DEFAULT '',
                    social_graph TEXT NOT NULL DEFAULT '',
                    distill_version INTEGER NOT NULL DEFAULT 1,
                    source_msg_count INTEGER NOT NULL DEFAULT 0,
                    memories_before INTEGER NOT NULL DEFAULT 0,
                    memories_after INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS learned_commands (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL DEFAULT 0,
                    trigger TEXT NOT NULL,
                    aliases TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT '',
                    exec_mode TEXT NOT NULL DEFAULT 'ai_prompt',
                    prompt_template TEXT NOT NULL,
                    search_query TEXT NOT NULL DEFAULT '',
                    creator_id INTEGER NOT NULL DEFAULT 0,
                    creator_name TEXT NOT NULL DEFAULT '',
                    use_count INTEGER NOT NULL DEFAULT 0,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    UNIQUE(chat_id, trigger)
                );
                CREATE INDEX IF NOT EXISTS idx_learned_cmds_chat ON learned_commands(chat_id, enabled, updated_at DESC);

                CREATE INDEX IF NOT EXISTS idx_messages_user_time ON messages(user_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_messages_username_time ON messages(lower(username), created_at DESC);

                CREATE TABLE IF NOT EXISTS member_identities (
                    user_id INTEGER PRIMARY KEY,
                    user_name TEXT NOT NULL DEFAULT '',
                    username TEXT NOT NULL DEFAULT '',
                    last_chat_id INTEGER NOT NULL DEFAULT 0,
                    last_chat_title TEXT NOT NULL DEFAULT '',
                    first_seen_at REAL NOT NULL DEFAULT 0,
                    last_seen_at REAL NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_member_identities_uname ON member_identities(lower(username));
                CREATE INDEX IF NOT EXISTS idx_member_identities_seen ON member_identities(last_seen_at DESC);

                CREATE TABLE IF NOT EXISTS member_identity_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    old_user_name TEXT NOT NULL DEFAULT '',
                    new_user_name TEXT NOT NULL DEFAULT '',
                    old_username TEXT NOT NULL DEFAULT '',
                    new_username TEXT NOT NULL DEFAULT '',
                    chat_id INTEGER NOT NULL DEFAULT 0,
                    chat_title TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_member_id_hist_user ON member_identity_history(user_id, id DESC);

                CREATE TABLE IF NOT EXISTS member_watches (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    target_user_id INTEGER NOT NULL DEFAULT 0,
                    target_username TEXT NOT NULL DEFAULT '',
                    target_name TEXT NOT NULL DEFAULT '',
                    scope_chat_id INTEGER NOT NULL DEFAULT 0,   -- 0 表示跨全群监视（柴柴所在任意群）
                    mode TEXT NOT NULL DEFAULT 'stealth_dm',    -- stealth_dm | group_roast | both
                    watch_messages INTEGER NOT NULL DEFAULT 1,
                    watch_rename INTEGER NOT NULL DEFAULT 1,
                    watch_membership INTEGER NOT NULL DEFAULT 1,
                    watch_comeback_hours INTEGER NOT NULL DEFAULT 24,
                    keywords TEXT NOT NULL DEFAULT '',
                    active_hours TEXT NOT NULL DEFAULT '',
                    roast_prompt TEXT NOT NULL DEFAULT '',
                    cooldown_sec INTEGER NOT NULL DEFAULT 60,
                    notify_owner_ids TEXT NOT NULL DEFAULT '',
                    note TEXT NOT NULL DEFAULT '',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    hit_count INTEGER NOT NULL DEFAULT 0,
                    last_hit_at REAL NOT NULL DEFAULT 0,
                    last_dm_at REAL NOT NULL DEFAULT 0,
                    last_roast_at REAL NOT NULL DEFAULT 0,
                    created_by INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_member_watches_uid ON member_watches(enabled, target_user_id);
                CREATE INDEX IF NOT EXISTS idx_member_watches_uname ON member_watches(enabled, target_username);

                CREATE TABLE IF NOT EXISTS watch_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    watch_id INTEGER NOT NULL DEFAULT 0,
                    event_type TEXT NOT NULL,                   -- message | keyword | comeback | rename | join | leave
                    target_user_id INTEGER NOT NULL DEFAULT 0,
                    target_name TEXT NOT NULL DEFAULT '',
                    target_username TEXT NOT NULL DEFAULT '',
                    chat_id INTEGER NOT NULL DEFAULT 0,
                    chat_title TEXT NOT NULL DEFAULT '',
                    message_id INTEGER NOT NULL DEFAULT 0,
                    summary TEXT NOT NULL DEFAULT '',
                    raw_text TEXT NOT NULL DEFAULT '',
                    action_taken TEXT NOT NULL DEFAULT '',      -- dm | group_roast | dm+group_roast | logged
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_watch_events_time ON watch_events(id DESC);
                CREATE INDEX IF NOT EXISTS idx_watch_events_uid ON watch_events(target_user_id, id DESC);

                CREATE TABLE IF NOT EXISTS user_permissions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL DEFAULT 0,
                    username TEXT NOT NULL DEFAULT '',
                    user_name TEXT NOT NULL DEFAULT '',
                    scope_chat_id INTEGER NOT NULL DEFAULT 0,   -- 0=全群通用，负数=仅指定群
                    scope_chat_title TEXT NOT NULL DEFAULT '',
                    perms_json TEXT NOT NULL DEFAULT '[]',
                    note TEXT NOT NULL DEFAULT '',
                    granted_by INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_user_perms_uid ON user_permissions(user_id, scope_chat_id);
                CREATE INDEX IF NOT EXISTS idx_user_perms_uname ON user_permissions(username, scope_chat_id);

                CREATE TABLE IF NOT EXISTS user_relationships (
                    chat_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    user_name TEXT NOT NULL DEFAULT '',
                    username TEXT NOT NULL DEFAULT '',
                    pet_name TEXT NOT NULL DEFAULT '',
                    affinity INTEGER NOT NULL DEFAULT 0,
                    interactions_count INTEGER NOT NULL DEFAULT 0,
                    streak_days INTEGER NOT NULL DEFAULT 0,
                    last_day TEXT NOT NULL DEFAULT '',
                    last_interaction_at REAL NOT NULL DEFAULT 0,
                    last_affinity_gain_at REAL NOT NULL DEFAULT 0,
                    last_user_mood TEXT NOT NULL DEFAULT 'neutral',
                    last_mood_at REAL NOT NULL DEFAULT 0,
                    warm_moments_json TEXT NOT NULL DEFAULT '[]',
                    pending_care_json TEXT NOT NULL DEFAULT '[]',
                    updated_at REAL NOT NULL DEFAULT 0,
                    PRIMARY KEY (chat_id, user_id)
                );
                CREATE INDEX IF NOT EXISTS idx_user_rel_affinity ON user_relationships(chat_id, affinity DESC);
                CREATE INDEX IF NOT EXISTS idx_user_rel_uid ON user_relationships(user_id, affinity DESC);

                CREATE TABLE IF NOT EXISTS sticker_pool (
                    file_unique_id TEXT PRIMARY KEY,
                    file_id TEXT NOT NULL,
                    emoji TEXT NOT NULL DEFAULT '',
                    tags TEXT NOT NULL DEFAULT 'greeting',
                    set_name TEXT NOT NULL DEFAULT '',
                    chat_id INTEGER NOT NULL DEFAULT 0,
                    source TEXT NOT NULL DEFAULT 'builtin_pack',
                    use_count INTEGER NOT NULL DEFAULT 1,
                    sent_count INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_sticker_pool_set ON sticker_pool(set_name);
                CREATE INDEX IF NOT EXISTS idx_sticker_pool_emoji ON sticker_pool(emoji);

                CREATE TABLE IF NOT EXISTS installed_skills (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    slug TEXT NOT NULL UNIQUE,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL DEFAULT 'workflow',
                    activation_mode TEXT NOT NULL DEFAULT 'auto',
                    scope_chat_id INTEGER NOT NULL DEFAULT 0,
                    source_type TEXT NOT NULL DEFAULT 'markdown',
                    source_url TEXT NOT NULL DEFAULT '',
                    source_version TEXT NOT NULL DEFAULT '1.0.0',
                    content_hash TEXT NOT NULL DEFAULT '',
                    last_checked_at REAL NOT NULL DEFAULT 0,
                    raw_content TEXT NOT NULL DEFAULT '',
                    distilled_summary TEXT NOT NULL DEFAULT '',
                    distilled_playbook TEXT NOT NULL DEFAULT '',
                    anti_patterns TEXT NOT NULL DEFAULT '',
                    trigger_keywords TEXT NOT NULL DEFAULT '',
                    use_when TEXT NOT NULL DEFAULT '',
                    needs_web INTEGER NOT NULL DEFAULT 0,
                    priority INTEGER NOT NULL DEFAULT 60,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    distilled_version INTEGER NOT NULL DEFAULT 1,
                    use_count INTEGER NOT NULL DEFAULT 0,
                    last_used_at REAL NOT NULL DEFAULT 0,
                    creator_id INTEGER NOT NULL DEFAULT 0,
                    creator_name TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_installed_skills_scope ON installed_skills(scope_chat_id, enabled, priority DESC);
                CREATE INDEX IF NOT EXISTS idx_installed_skills_mode ON installed_skills(activation_mode, enabled);

                CREATE TABLE IF NOT EXISTS skill_brain_state (
                    scope_chat_id INTEGER PRIMARY KEY,
                    synthesis TEXT NOT NULL DEFAULT '',
                    skill_index TEXT NOT NULL DEFAULT '',
                    source_skill_ids TEXT NOT NULL DEFAULT '[]',
                    skill_count INTEGER NOT NULL DEFAULT 0,
                    distill_version INTEGER NOT NULL DEFAULT 1,
                    updated_at REAL NOT NULL DEFAULT 0
                );
                """
            )
            # 无损扩展 installed_skills 版本与指纹列（支持 Skill 检查更新与一键升级）
            sk_cols = {r[1] for r in c.execute("PRAGMA table_info(installed_skills)").fetchall()}
            for col_name, col_def in {
                "source_version": "TEXT NOT NULL DEFAULT '1.0.0'",
                "content_hash": "TEXT NOT NULL DEFAULT ''",
                "last_checked_at": "REAL NOT NULL DEFAULT 0",
            }.items():
                if col_name not in sk_cols:
                    c.execute(f"ALTER TABLE installed_skills ADD COLUMN {col_name} {col_def}")
            # 无损扩展 chat_settings 列（单群精细管理 + 群定位模式 + 真人群友主动搭腔活跃度）
            cols = {r[1] for r in c.execute("PRAGMA table_info(chat_settings)").fetchall()}
            had_group_mode = "group_mode" in cols
            add_cols = {
                "group_mode": "TEXT NOT NULL DEFAULT 'general'",
                "qa_enabled": "INTEGER NOT NULL DEFAULT 1",
                "proactive_enabled": "INTEGER NOT NULL DEFAULT 0",
                "social_chime_enabled": "INTEGER NOT NULL DEFAULT 1",
                "social_liveliness": "TEXT NOT NULL DEFAULT 'medium'",
                "warmup_enabled": "INTEGER NOT NULL DEFAULT 1",
                "owner_fallback_enabled": "INTEGER NOT NULL DEFAULT 0",
                "music_enabled": "INTEGER NOT NULL DEFAULT 1",
                "image_enabled": "INTEGER NOT NULL DEFAULT 1",
                "movie_enabled": "INTEGER NOT NULL DEFAULT 1",
                "vision_enabled": "INTEGER NOT NULL DEFAULT 1",
                "fun_enabled": "INTEGER NOT NULL DEFAULT 1",
                "portal_enabled": "INTEGER NOT NULL DEFAULT 0",
                "feedback_enabled": "INTEGER NOT NULL DEFAULT 0",
                "digest_enabled": "INTEGER NOT NULL DEFAULT 0",
                "welcome_enabled": "INTEGER NOT NULL DEFAULT -1",  # -1=跟随全局, 0=关, 1=开
                "welcome_text": "TEXT NOT NULL DEFAULT ''",
                "last_welcome_msg_id": "INTEGER NOT NULL DEFAULT 0",
                "persona_id": "TEXT NOT NULL DEFAULT ''",          # 空=跟随全局
                "proactive_cooldown_sec": "INTEGER NOT NULL DEFAULT -1",
                "notes": "TEXT NOT NULL DEFAULT ''",
            }
            for col_name, col_def in add_cols.items():
                if col_name not in cols:
                    c.execute(f"ALTER TABLE chat_settings ADD COLUMN {col_name} {col_def}")
            if not had_group_mode:
                # 平滑迁移：此前已显式开启反馈采集的群自动保留为 official；其余已登记外部群自动收敛为纯净 general 群宠模式
                c.execute("UPDATE chat_settings SET group_mode='official' WHERE feedback_enabled=1")
                c.execute(
                    """UPDATE chat_settings
                       SET group_mode='general', proactive_enabled=0, owner_fallback_enabled=0, portal_enabled=0
                       WHERE feedback_enabled=0"""
                )
            # 无损扩展 keyword_rules 列（标记 本群 官方群专属秒回规则，避免外群误触发客服话术）
            kr_cols = {r[1] for r in c.execute("PRAGMA table_info(keyword_rules)").fetchall()}
            if "official_only" not in kr_cols:
                c.execute("ALTER TABLE keyword_rules ADD COLUMN official_only INTEGER NOT NULL DEFAULT 0")
                c.execute(
                    """UPDATE keyword_rules SET official_only=1
                       WHERE chat_id=0 AND rule_type='reply' AND (
                           0=1
                           OR lower(pattern) LIKE '%testflight%'
                       )"""
                )
            # 无损扩展 daily_digests 列（日报 AI 配图）
            d_cols = {r[1] for r in c.execute("PRAGMA table_info(daily_digests)").fetchall()}
            if "image_path" not in d_cols:
                c.execute("ALTER TABLE daily_digests ADD COLUMN image_path TEXT NOT NULL DEFAULT ''")
            if "image_prompt" not in d_cols:
                c.execute("ALTER TABLE daily_digests ADD COLUMN image_prompt TEXT NOT NULL DEFAULT ''")
            # 无损扩展 bone_shop_items 列（支持直连主卡池领卡）
            sh_cols = {r[1] for r in c.execute("PRAGMA table_info(bone_shop_items)").fetchall()}
            if "pool_kind" not in sh_cols:
                c.execute("ALTER TABLE bone_shop_items ADD COLUMN pool_kind TEXT NOT NULL DEFAULT ''")
            if "pool_zone" not in sh_cols:
                c.execute("ALTER TABLE bone_shop_items ADD COLUMN pool_zone TEXT NOT NULL DEFAULT 'lottery'")
            if "pool_batch" not in sh_cols:
                c.execute("ALTER TABLE bone_shop_items ADD COLUMN pool_batch TEXT NOT NULL DEFAULT ''")
            # 无损扩展 bone_ledger 列（全链路来源与按天风控统计）
            bl_cols = {r[1] for r in c.execute("PRAGMA table_info(bone_ledger)").fetchall()}
            if "day" not in bl_cols:
                c.execute("ALTER TABLE bone_ledger ADD COLUMN day TEXT NOT NULL DEFAULT ''")
            if "source" not in bl_cols:
                c.execute("ALTER TABLE bone_ledger ADD COLUMN source TEXT NOT NULL DEFAULT ''")
            c.execute("CREATE INDEX IF NOT EXISTS idx_bone_ledger_day_src ON bone_ledger(user_id, day, source)")
            # 无损扩展 messages 列（持久化回复链，防止高并发群聊爬楼串线/乱合并话）
            m_cols = {r[1] for r in c.execute("PRAGMA table_info(messages)").fetchall()}
            if "reply_to_id" not in m_cols:
                c.execute("ALTER TABLE messages ADD COLUMN reply_to_id INTEGER NOT NULL DEFAULT 0")
            if "reply_to_user" not in m_cols:
                c.execute("ALTER TABLE messages ADD COLUMN reply_to_user TEXT NOT NULL DEFAULT ''")
            if "reply_to_text" not in m_cols:
                c.execute("ALTER TABLE messages ADD COLUMN reply_to_text TEXT NOT NULL DEFAULT ''")
            # 无损扩展 group_quotes 列（支持静默金句学习、主动教金句、梗背景与活学活用计数）
            q_cols = {r[1] for r in c.execute("PRAGMA table_info(group_quotes)").fetchall()}
            if "source" not in q_cols:
                c.execute("ALTER TABLE group_quotes ADD COLUMN source TEXT NOT NULL DEFAULT 'manual'")
            if "context_note" not in q_cols:
                c.execute("ALTER TABLE group_quotes ADD COLUMN context_note TEXT NOT NULL DEFAULT ''")
            if "tags" not in q_cols:
                c.execute("ALTER TABLE group_quotes ADD COLUMN tags TEXT NOT NULL DEFAULT ''")
            if "use_count" not in q_cols:
                c.execute("ALTER TABLE group_quotes ADD COLUMN use_count INTEGER NOT NULL DEFAULT 0")
            c.execute("CREATE INDEX IF NOT EXISTS idx_quotes_chat_src_time ON group_quotes(chat_id, source, created_at DESC)")
            # 无损扩展 member_profiles 列（记录学习依据、本人/主人纠偏备注、已否认花名黑名单，以及完全蒸馏新增的擅长领域/口头禅/社交关系图谱）
            mp_cols = {r[1] for r in c.execute("PRAGMA table_info(member_profiles)").fetchall()}
            if "evidence_notes" not in mp_cols:
                c.execute("ALTER TABLE member_profiles ADD COLUMN evidence_notes TEXT NOT NULL DEFAULT ''")
            if "correction_notes" not in mp_cols:
                c.execute("ALTER TABLE member_profiles ADD COLUMN correction_notes TEXT NOT NULL DEFAULT ''")
            if "denied_aliases" not in mp_cols:
                c.execute("ALTER TABLE member_profiles ADD COLUMN denied_aliases TEXT NOT NULL DEFAULT ''")
            if "expertise" not in mp_cols:
                c.execute("ALTER TABLE member_profiles ADD COLUMN expertise TEXT NOT NULL DEFAULT ''")
            if "catchphrases" not in mp_cols:
                c.execute("ALTER TABLE member_profiles ADD COLUMN catchphrases TEXT NOT NULL DEFAULT ''")
            if "social_bonds" not in mp_cols:
                c.execute("ALTER TABLE member_profiles ADD COLUMN social_bonds TEXT NOT NULL DEFAULT ''")
            if "impression_summary" not in mp_cols:
                c.execute("ALTER TABLE member_profiles ADD COLUMN impression_summary TEXT NOT NULL DEFAULT ''")
            if "memory_anchors" not in mp_cols:
                c.execute("ALTER TABLE member_profiles ADD COLUMN memory_anchors TEXT NOT NULL DEFAULT ''")
            if "behavior_metrics_json" not in mp_cols:
                c.execute("ALTER TABLE member_profiles ADD COLUMN behavior_metrics_json TEXT NOT NULL DEFAULT '{}'")
            # 无损扩展 group_memories 列（记录蒸馏代数等级 distilled_level）
            gm_cols = {r[1] for r in c.execute("PRAGMA table_info(group_memories)").fetchall()}
            if "distilled_level" not in gm_cols:
                c.execute("ALTER TABLE group_memories ADD COLUMN distilled_level INTEGER NOT NULL DEFAULT 1")
            # 骨头积分全局不分群自动归并：将旧版按群拆分的 user_bones(chat_id != 0) 无损合并至统一全局钱包 chat_id = 0
            legacy_uids = [
                int(r[0])
                for r in c.execute("SELECT DISTINCT user_id FROM user_bones WHERE chat_id != 0").fetchall()
            ]
            for uid in legacy_uids:
                urows = c.execute(
                    "SELECT * FROM user_bones WHERE user_id=? ORDER BY updated_at DESC",
                    (uid,),
                ).fetchall()
                if not urows:
                    continue
                total_bones = max(0, sum(int(r["bones"] or 0) for r in urows))
                total_ck = max(0, sum(int(r["total_checkins"] or 0) for r in urows))
                total_wins = max(0, sum(int(r["guess_wins"] or 0) for r in urows))
                latest_day = max((str(r["last_checkin_day"] or "") for r in urows), default="")
                best_streak = max(
                    (int(r["streak"] or 0) for r in urows if str(r["last_checkin_day"] or "") == latest_day),
                    default=0,
                )
                uname = next((str(r["user_name"]) for r in urows if str(r["user_name"] or "").strip()), "")
                uhandle = next((str(r["username"]) for r in urows if str(r["username"] or "").strip()), "")
                max_up = max(float(r["updated_at"] or 0.0) for r in urows)
                c.execute("DELETE FROM user_bones WHERE user_id=?", (uid,))
                c.execute(
                    """INSERT INTO user_bones(chat_id, user_id, user_name, username, bones, streak, total_checkins, last_checkin_day, guess_wins, updated_at)
                       VALUES(0,?,?,?,?,?,?,?,?,?)""",
                    (uid, uname[:80], uhandle[:64], total_bones, best_streak, total_ck, latest_day, total_wins, max_up),
                )

    # ── KV State ─────────────────────────────────────────────
    def get_kv(self, key: str, default: str = "") -> str:
        with self.connect() as c:
            row = c.execute("SELECT value FROM kv_state WHERE key=?", (key,)).fetchone()
            return str(row["value"]) if row else default

    def set_kv(self, key: str, value: str) -> None:
        with self.connect() as c:
            c.execute(
                """INSERT INTO kv_state(key, value, updated_at) VALUES(?,?,?)
                   ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
                (key, str(value), time.time()),
            )

    # ── Chat Settings ────────────────────────────────────────
    def set_chat_muted(self, chat_id: int, muted: bool, title: str = "") -> None:
        with self.connect() as c:
            c.execute(
                """INSERT INTO chat_settings(chat_id, title, muted, updated_at) VALUES(?,?,?,?)
                   ON CONFLICT(chat_id) DO UPDATE SET muted=excluded.muted,
                   title=CASE WHEN excluded.title!='' THEN excluded.title ELSE chat_settings.title END,
                   updated_at=excluded.updated_at""",
                (chat_id, title, int(muted), time.time()),
            )

    def is_chat_muted(self, chat_id: int) -> bool:
        with self.connect() as c:
            row = c.execute("SELECT muted FROM chat_settings WHERE chat_id=?", (chat_id,)).fetchone()
            return bool(row and row["muted"])

    def get_chat_settings(self, chat_id: int) -> dict:
        defaults = {
            "chat_id": chat_id,
            "title": "",
            "group_mode": "general",
            "muted": False,
            "music_muted": False,
            "qa_enabled": True,
            "proactive_enabled": False,
            "social_chime_enabled": True,
            "social_liveliness": "medium",
            "warmup_enabled": True,
            "owner_fallback_enabled": False,
            "music_enabled": True,
            "image_enabled": True,
            "movie_enabled": True,
            "vision_enabled": True,
            "fun_enabled": True,
            "portal_enabled": False,
            "feedback_enabled": False,
            "digest_enabled": False,
            "welcome_enabled": -1,
            "welcome_text": "",
            "last_welcome_msg_id": 0,
            "persona_id": "",
            "proactive_cooldown_sec": -1,
            "notes": "",
            "updated_at": 0.0,
        }
        with self.connect() as c:
            row = c.execute("SELECT * FROM chat_settings WHERE chat_id=?", (chat_id,)).fetchone()
        if not row:
            return defaults
        d = dict(row)
        raw_mode = str(d.get("group_mode") or "general").strip().lower()
        d["group_mode"] = "official" if raw_mode == "official" else "general"
        raw_live = str(d.get("social_liveliness") or "medium").strip().lower()
        d["social_liveliness"] = raw_live if raw_live in {"low", "medium", "high"} else "medium"
        if d.get("social_chime_enabled") is None:
            d["social_chime_enabled"] = 1
        if d.get("warmup_enabled") is None:
            d["warmup_enabled"] = 1
        for bk in (
            "muted", "music_muted", "qa_enabled", "proactive_enabled", "social_chime_enabled", "warmup_enabled", "owner_fallback_enabled",
            "music_enabled", "image_enabled", "movie_enabled", "vision_enabled", "fun_enabled",
            "portal_enabled", "feedback_enabled", "digest_enabled",
        ):
            d[bk] = bool(d.get(bk))
        return {**defaults, **d}

    def touch_chat(self, chat_id: int, title: str) -> None:
        if not chat_id:
            return
        with self.connect() as c:
            c.execute(
                """INSERT OR IGNORE INTO chat_settings(
                       chat_id, title, group_mode, proactive_enabled, owner_fallback_enabled,
                       portal_enabled, feedback_enabled, updated_at
                   ) VALUES(?,?,'general',0,0,0,0,?)""",
                (chat_id, title[:120], time.time()),
            )
            if title:
                c.execute(
                    "UPDATE chat_settings SET title=? WHERE chat_id=? AND title!=?",
                    (title[:120], chat_id, title[:120]),
                )

    def upsert_chat_settings(self, chat_id: int, patch: dict) -> dict:
        cur = self.get_chat_settings(chat_id)
        prev_mode = str(cur.get("group_mode") or "general")
        if "group_mode" in patch:
            nm = str(patch.get("group_mode") or "general").strip().lower()
            new_mode = "official" if nm == "official" else "general"
            cur["group_mode"] = new_mode
            if new_mode != prev_mode:
                if new_mode == "official":
                    for k in ("proactive_enabled", "owner_fallback_enabled", "portal_enabled"):
                        if k not in patch:
                            cur[k] = True
                else:
                    for k in ("proactive_enabled", "owner_fallback_enabled", "portal_enabled", "feedback_enabled"):
                        if k not in patch:
                            cur[k] = False
        for bk in (
            "muted", "music_muted", "qa_enabled", "proactive_enabled", "social_chime_enabled", "warmup_enabled", "owner_fallback_enabled",
            "music_enabled", "image_enabled", "movie_enabled", "vision_enabled", "fun_enabled",
            "portal_enabled", "feedback_enabled", "digest_enabled",
        ):
            if bk in patch:
                cur[bk] = bool(patch[bk])
        if "social_liveliness" in patch:
            lv = str(patch.get("social_liveliness") or "medium").strip().lower()
            cur["social_liveliness"] = lv if lv in {"low", "medium", "high"} else "medium"
        if "title" in patch and str(patch["title"]).strip():
            cur["title"] = str(patch["title"]).strip()[:120]
        if "welcome_enabled" in patch:
            try:
                we = int(patch["welcome_enabled"])
            except (TypeError, ValueError):
                we = -1
            cur["welcome_enabled"] = we if we in (-1, 0, 1) else -1
        if "welcome_text" in patch:
            cur["welcome_text"] = str(patch["welcome_text"] or "").strip()[:1500]
        if "persona_id" in patch:
            cur["persona_id"] = str(patch["persona_id"] or "").strip()[:40]
        if "proactive_cooldown_sec" in patch:
            try:
                cd = int(patch["proactive_cooldown_sec"])
            except (TypeError, ValueError):
                cd = -1
            cur["proactive_cooldown_sec"] = max(-1, min(3600, cd))
        if "notes" in patch:
            cur["notes"] = str(patch["notes"] or "").strip()[:400]
        now = time.time()
        with self.connect() as c:
            c.execute(
                """INSERT INTO chat_settings(
                       chat_id, title, group_mode, muted, music_muted, qa_enabled, proactive_enabled,
                       social_chime_enabled, social_liveliness, warmup_enabled,
                       owner_fallback_enabled, music_enabled, image_enabled,
                       movie_enabled, vision_enabled, fun_enabled, portal_enabled,
                       feedback_enabled, digest_enabled,
                       welcome_enabled, welcome_text, persona_id, proactive_cooldown_sec, notes, updated_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(chat_id) DO UPDATE SET
                       title=excluded.title, group_mode=excluded.group_mode,
                       muted=excluded.muted, music_muted=excluded.music_muted,
                       qa_enabled=excluded.qa_enabled, proactive_enabled=excluded.proactive_enabled,
                       social_chime_enabled=excluded.social_chime_enabled, social_liveliness=excluded.social_liveliness,
                       warmup_enabled=excluded.warmup_enabled,
                       owner_fallback_enabled=excluded.owner_fallback_enabled, music_enabled=excluded.music_enabled,
                       image_enabled=excluded.image_enabled,
                       movie_enabled=excluded.movie_enabled, vision_enabled=excluded.vision_enabled,
                       fun_enabled=excluded.fun_enabled, portal_enabled=excluded.portal_enabled,
                       feedback_enabled=excluded.feedback_enabled,
                       digest_enabled=excluded.digest_enabled,
                       welcome_enabled=excluded.welcome_enabled, welcome_text=excluded.welcome_text,
                       persona_id=excluded.persona_id, proactive_cooldown_sec=excluded.proactive_cooldown_sec,
                       notes=excluded.notes, updated_at=excluded.updated_at""",
                (
                    chat_id, cur["title"], cur["group_mode"], int(cur["muted"]), int(cur["music_muted"]),
                    int(cur["qa_enabled"]), int(cur["proactive_enabled"]),
                    int(cur["social_chime_enabled"]), cur["social_liveliness"], int(cur["warmup_enabled"]),
                    int(cur["owner_fallback_enabled"]),
                    int(cur["music_enabled"]), int(cur["image_enabled"]),
                    int(cur["movie_enabled"]), int(cur["vision_enabled"]),
                    int(cur["fun_enabled"]), int(cur["portal_enabled"]),
                    int(cur["feedback_enabled"]),
                    int(cur["digest_enabled"]),
                    cur["welcome_enabled"], cur["welcome_text"], cur["persona_id"],
                    cur["proactive_cooldown_sec"], cur["notes"], now,
                ),
            )
        return self.get_chat_settings(chat_id)

    def set_last_welcome_msg_id(self, chat_id: int, message_id: int) -> int:
        """记录本群最新一条欢迎消息 ID 并返回之前的旧欢迎消息 ID（用于防刷屏清理）。"""
        prev = int(self.get_chat_settings(chat_id).get("last_welcome_msg_id") or 0)
        with self.connect() as c:
            c.execute(
                """INSERT INTO chat_settings(chat_id, last_welcome_msg_id, updated_at) VALUES(?,?,?)
                   ON CONFLICT(chat_id) DO UPDATE SET last_welcome_msg_id=excluded.last_welcome_msg_id, updated_at=excluded.updated_at""",
                (chat_id, int(message_id), time.time()),
            )
        return prev

    def delete_chat_settings(self, chat_id: int) -> bool:
        with self.connect() as c:
            return c.execute("DELETE FROM chat_settings WHERE chat_id=?", (chat_id,)).rowcount > 0

    def list_chat_settings(self) -> list[dict]:
        today = self.day_key()
        with self.connect() as c:
            rows = [dict(r) for r in c.execute("SELECT * FROM chat_settings ORDER BY updated_at DESC").fetchall()]
            today_cnt = {
                r["chat_id"]: r["cnt"]
                for r in c.execute(
                    "SELECT chat_id, COUNT(*) AS cnt FROM messages WHERE day=? AND is_bot=0 GROUP BY chat_id", (today,)
                ).fetchall()
            }
            seen = {r["chat_id"] for r in rows}
            for mr in c.execute(
                "SELECT chat_id, MAX(chat_title) AS title, MAX(created_at) AS ts FROM messages WHERE chat_id < 0 GROUP BY chat_id"
            ).fetchall():
                if mr["chat_id"] not in seen:
                    d = self.get_chat_settings(int(mr["chat_id"]))
                    d["title"] = mr["title"] or str(mr["chat_id"])
                    d["updated_at"] = float(mr["ts"] or 0)
                    rows.append(d)
        out = []
        for r in rows:
            raw_m = str(r.get("group_mode") or "general").strip().lower()
            r["group_mode"] = "official" if raw_m == "official" else "general"
            raw_lv = str(r.get("social_liveliness") or "medium").strip().lower()
            r["social_liveliness"] = raw_lv if raw_lv in {"low", "medium", "high"} else "medium"
            if r.get("social_chime_enabled") is None:
                r["social_chime_enabled"] = 1
            if r.get("warmup_enabled") is None:
                r["warmup_enabled"] = 1
            for bk in (
                "muted", "music_muted", "qa_enabled", "proactive_enabled", "social_chime_enabled", "warmup_enabled", "owner_fallback_enabled",
                "music_enabled", "image_enabled", "movie_enabled", "vision_enabled", "fun_enabled",
                "portal_enabled", "feedback_enabled", "digest_enabled",
            ):
                r[bk] = bool(r.get(bk))
            r["today_messages"] = int(today_cnt.get(r["chat_id"], 0))
            out.append(r)
        return out

    # ── Keyword Auto-Reply & Moderation Rules ────────────────
    def list_keyword_rules(
        self,
        *,
        chat_id: int | None = None,
        enabled_only: bool = False,
        is_official: bool = True,
    ) -> list[dict]:
        clauses = []
        params: list = []
        if chat_id is not None:
            clauses.append("(chat_id=0 OR chat_id=?)")
            params.append(chat_id)
            if not is_official:
                clauses.append("(chat_id!=0 OR COALESCE(official_only, 0)=0)")
        if enabled_only:
            clauses.append("enabled=1")
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self.connect() as c:
            rows = [dict(r) for r in c.execute(f"SELECT * FROM keyword_rules {where} ORDER BY rule_type ASC, id DESC", params).fetchall()]
        for r in rows:
            r["enabled"] = bool(r["enabled"])
            r["official_only"] = bool(r.get("official_only"))
        return rows

    def upsert_keyword_rule(self, data: dict) -> dict:
        rid = data.get("id")
        chat_id = int(data.get("chat_id") or 0)
        rule_type = "block" if str(data.get("rule_type") or "") == "block" else "reply"
        match_mode = str(data.get("match_mode") or "contains")
        if match_mode not in {"contains", "exact", "regex"}:
            match_mode = "contains"
        pattern = str(data.get("pattern") or "").strip()[:300]
        if not pattern:
            raise ValueError("匹配词/表达式不能为空")
        response = str(data.get("response") or "").strip()[:2000]
        action = str(data.get("action") or ("delete" if rule_type == "block" else "reply"))
        if action not in {"reply", "warn", "delete", "delete_notify"}:
            action = "reply"
        cooldown = max(0, min(3600, int(data.get("cooldown_sec", 30))))
        enabled = int(bool(data.get("enabled", True)))
        official_only = int(bool(data.get("official_only", False))) if chat_id == 0 else 0
        now = time.time()
        with self.connect() as c:
            if rid and str(rid).isdigit():
                c.execute(
                    """UPDATE keyword_rules SET chat_id=?, rule_type=?, match_mode=?, pattern=?, response=?,
                       action=?, cooldown_sec=?, enabled=?, official_only=?, updated_at=? WHERE id=?""",
                    (chat_id, rule_type, match_mode, pattern, response, action, cooldown, enabled, official_only, now, int(rid)),
                )
                target_id = int(rid)
            else:
                cur = c.execute(
                    """INSERT INTO keyword_rules(chat_id, rule_type, match_mode, pattern, response, action, cooldown_sec, enabled, official_only, created_at, updated_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    (chat_id, rule_type, match_mode, pattern, response, action, cooldown, enabled, official_only, now, now),
                )
                target_id = int(cur.lastrowid)
            row = dict(c.execute("SELECT * FROM keyword_rules WHERE id=?", (target_id,)).fetchone())
        row["enabled"] = bool(row["enabled"])
        row["official_only"] = bool(row.get("official_only"))
        return row

    def delete_keyword_rule(self, rule_id: int) -> bool:
        with self.connect() as c:
            return c.execute("DELETE FROM keyword_rules WHERE id=?", (rule_id,)).rowcount > 0

    def increment_keyword_hit(self, rule_id: int) -> None:
        with self.connect() as c:
            c.execute("UPDATE keyword_rules SET hits=hits+1 WHERE id=?", (rule_id,))

    # ── Image Generation Logs & Quotas ───────────────────────
    def record_image_request(
        self,
        *,
        chat_id: int,
        user_id: int,
        user_name: str,
        prompt: str,
        final_prompt: str = "",
        model: str = "",
        size: str = "",
        style: str = "auto",
        status: str = "ok",
        error: str = "",
    ) -> int:
        now = time.time()
        with self.connect() as c:
            cur = c.execute(
                """INSERT INTO image_requests(day, chat_id, user_id, user_name, prompt, final_prompt, model, size, style, status, error, created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (self.day_key(now), chat_id, user_id, user_name[:80], prompt[:600], final_prompt[:1000],
                 model[:80], size[:32], style[:32], status, error[:240], now),
            )
            return int(cur.lastrowid)

    def image_quota_counts(self, day: str, chat_id: int, user_id: int) -> tuple[int, int]:
        with self.connect() as c:
            uc = c.execute("SELECT COUNT(*) FROM image_requests WHERE day=? AND user_id=? AND status='ok'", (day, user_id)).fetchone()[0]
            gc = c.execute("SELECT COUNT(*) FROM image_requests WHERE day=? AND chat_id=? AND status='ok'", (day, chat_id)).fetchone()[0]
            return int(uc or 0), int(gc or 0)

    def recent_images(self, limit: int = 30) -> list[dict]:
        with self.connect() as c:
            return [dict(r) for r in c.execute("SELECT * FROM image_requests ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]

    def recent_songs(self, limit: int = 30) -> list[dict]:
        with self.connect() as c:
            return [dict(r) for r in c.execute("SELECT * FROM song_requests ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]

    def list_digests(self, limit: int = 14) -> list[dict]:
        with self.connect() as c:
            rows = [
                dict(r)
                for r in c.execute(
                    "SELECT day, content, stats_json, sent_at, image_path, image_prompt FROM daily_digests ORDER BY day DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            ]
        for r in rows:
            p = str(r.get("image_path") or "")
            r["has_image"] = bool(p and Path(p).is_file())
            r.pop("image_path", None)
        return rows

    def get_digest(self, day: str) -> dict | None:
        with self.connect() as c:
            row = c.execute(
                "SELECT day, content, stats_json, sent_at, image_path, image_prompt FROM daily_digests WHERE day=?",
                (day,),
            ).fetchone()
        return dict(row) if row else None

    def list_feedback_filtered(self, *, status: str = "all", app: str = "all", kind: str = "all", day: str = "", limit: int = 60) -> list[dict]:
        clauses, params = [], []
        if status and status != "all":
            clauses.append("status=?"); params.append(status)
        if app and app != "all":
            clauses.append("app=?"); params.append(app)
        if kind and kind != "all":
            clauses.append("kind=?"); params.append(kind)
        if day:
            clauses.append("day=?"); params.append(day)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(limit)
        with self.connect() as c:
            return [dict(r) for r in c.execute(f"SELECT * FROM feedback_items {where} ORDER BY day DESC, mentions_count DESC, id DESC LIMIT ?", params).fetchall()]

    def delete_feedback(self, item_id: int) -> bool:
        with self.connect() as c:
            return c.execute("DELETE FROM feedback_items WHERE id=?", (item_id,)).rowcount > 0

    def update_faq(self, faq_id: int, *, app: str, title: str, content: str, tags: str = "") -> bool:
        with self.connect() as c:
            cur = c.execute(
                "UPDATE dynamic_faq SET app=?, title=?, tags=?, content=? WHERE id=?",
                (app, title[:160], tags[:200], content[:4000], faq_id),
            )
            return cur.rowcount > 0

    def last_n_days_summary(self, n: int = 7) -> list[dict]:
        now = time.time()
        days = [self.day_key(now - i * 86400) for i in range(n - 1, -1, -1)]
        with self.connect() as c:
            msgs = {r["day"]: (r["cnt"], r["users"]) for r in c.execute(
                "SELECT day, COUNT(*) AS cnt, COUNT(DISTINCT user_id) AS users FROM messages WHERE is_bot=0 GROUP BY day"
            ).fetchall()}
            replies = {r["day"]: r["cnt"] for r in c.execute(
                "SELECT day, COUNT(*) AS cnt FROM bot_events WHERE event_type IN ('reply','owner_fallback') GROUP BY day"
            ).fetchall()}
            songs = {r["day"]: r["cnt"] for r in c.execute(
                "SELECT day, COUNT(*) AS cnt FROM song_requests GROUP BY day"
            ).fetchall()}
            imgs = {r["day"]: r["cnt"] for r in c.execute(
                "SELECT day, COUNT(*) AS cnt FROM image_requests WHERE status='ok' GROUP BY day"
            ).fetchall()}
            fbs = {r["day"]: r["cnt"] for r in c.execute(
                "SELECT day, COUNT(*) AS cnt FROM feedback_items GROUP BY day"
            ).fetchall()}
        return [
            {
                "day": d,
                "messages": int(msgs.get(d, (0, 0))[0]),
                "users": int(msgs.get(d, (0, 0))[1]),
                "replies": int(replies.get(d, 0)),
                "songs": int(songs.get(d, 0)),
                "images": int(imgs.get(d, 0)),
                "feedbacks": int(fbs.get(d, 0)),
            }
            for d in days
        ]

    def bulk_import_messages(
        self,
        *,
        chat_id: int,
        chat_title: str,
        rows: list[dict],
        owner_ids: tuple[int, ...] = (),
        bot_id: int | None = None,
        anon_admin_name: str = "柴柴主子",
    ) -> dict:
        """批量导入 Telegram Desktop 导出的历史消息（按 chat_id + message_id 幂等去重，绝不覆盖实时记录）。"""
        cid = int(chat_id)
        if not cid:
            raise ValueError("无效的目标群组 Chat ID")
        if not isinstance(rows, list):
            raise ValueError("messages 必须为数组")
        if len(rows) > 1000:
            raise ValueError("单批最多导入 1000 条消息，请分片提交")

        title = str(chat_title or "").strip()[:120]
        owner_set = {int(x) for x in owner_ids if x}
        anon_label = str(anon_admin_name or "").strip()[:32] or "柴柴主子"
        cid_str = str(cid)
        bare_super_id = cid_str[4:] if cid_str.startswith("-100") else str(abs(cid))

        prepared: list[tuple] = []
        days: set[str] = set()
        skipped_invalid = 0

        for item in rows:
            if not isinstance(item, dict):
                skipped_invalid += 1
                continue
            raw_mid = item.get("message_id", item.get("id"))
            try:
                mid = int(raw_mid)
            except (TypeError, ValueError):
                skipped_invalid += 1
                continue
            if mid <= 0:
                skipped_invalid += 1
                continue

            ts = 0.0
            raw_ts = item.get("created_at", item.get("date_unixtime"))
            if raw_ts not in (None, ""):
                try:
                    ts = float(raw_ts)
                except (TypeError, ValueError):
                    ts = 0.0
            elif item.get("date"):
                try:
                    dt = datetime.fromisoformat(str(item["date"]).replace("Z", "+00:00"))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=self.tz)
                    ts = dt.timestamp()
                except ValueError:
                    ts = 0.0
            if ts <= 1000000000:
                skipped_invalid += 1
                continue

            raw_text = item.get("text", "")
            if isinstance(raw_text, list):
                parts: list[str] = []
                for seg in raw_text:
                    if isinstance(seg, str):
                        parts.append(seg)
                    elif isinstance(seg, dict):
                        parts.append(str(seg.get("text") or ""))
                text = "".join(parts).strip()
            else:
                text = str(raw_text or "").strip()

            if not text:
                mt = str(item.get("media_type") or "").lower()
                if item.get("photo"):
                    text = "[图片]"
                elif mt == "sticker" or item.get("sticker_emoji"):
                    text = "[贴纸]"
                elif mt == "animation":
                    text = "[动图]"
                elif mt in {"video_file", "video_message"}:
                    text = "[视频]"
                elif mt == "voice_message":
                    text = "[语音]"
                elif mt == "audio_file":
                    text = "[音频]"
                elif item.get("file"):
                    text = "[文件]"
            if not text:
                skipped_invalid += 1
                continue

            raw_from_id = str(item.get("from_id") if item.get("from_id") is not None else item.get("user_id", "")).strip()
            raw_name = str(item.get("user_name") if item.get("user_name") is not None else item.get("from", "")).strip()
            author_sig = str(item.get("author") or "").strip()
            uid = 0
            is_bot = bool(item.get("is_bot", False))
            if raw_from_id.startswith("user") and raw_from_id[4:].isdigit():
                uid = int(raw_from_id[4:])
            elif raw_from_id.startswith("channel") and raw_from_id[7:].isdigit():
                ch_num = raw_from_id[7:]
                if ch_num == bare_super_id:
                    uid = 1087968824
                    raw_name = author_sig or anon_label
                else:
                    uid = int(f"-100{ch_num}")
            elif raw_from_id.lstrip("-").isdigit() and raw_from_id not in {"", "-"}:
                uid = int(raw_from_id)

            if uid in {1087968824}:
                is_bot = False
                if not raw_name or raw_name == "Group" or raw_name == title:
                    raw_name = author_sig or anon_label
            elif uid == 777000:
                is_bot = True
            elif bot_id and uid == int(bot_id):
                is_bot = True

            if not raw_name:
                raw_name = f"用户{uid}" if uid > 0 else "群友"

            day = self.day_key(ts)
            days.add(day)
            raw_reply_id = item.get("reply_to_message_id") or item.get("reply_to_id") or 0
            try:
                reply_id = int(raw_reply_id) if raw_reply_id else 0
            except (TypeError, ValueError):
                reply_id = 0
            prepared.append(
                (
                    day,
                    cid,
                    title,
                    mid,
                    None,
                    uid,
                    raw_name[:80],
                    str(item.get("username") or "").strip()[:64],
                    int(is_bot),
                    int(uid in owner_set),
                    text[:4000],
                    ts,
                    reply_id,
                    "",
                    "",
                )
            )

        inserted = 0
        if prepared:
            if cid < 0:
                self.touch_chat(cid, title)
            with self.connect() as c:
                before = c.total_changes
                c.executemany(
                    """INSERT OR IGNORE INTO messages
                       (day, chat_id, chat_title, message_id, thread_id, user_id, user_name, username, is_bot, is_owner, text, created_at, reply_to_id, reply_to_user, reply_to_text)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    prepared,
                )
                inserted = max(0, c.total_changes - before)

        return {
            "chat_id": cid,
            "received": len(rows),
            "inserted": inserted,
            "skipped_dup": max(0, len(prepared) - inserted),
            "skipped_invalid": skipped_invalid,
            "days": sorted(days),
        }

    # ── Messages & Context ───────────────────────────────────
    def record_message(
        self,
        *,
        chat_id: int,
        chat_title: str,
        message_id: int,
        thread_id: int | None,
        user_id: int,
        user_name: str,
        username: str,
        is_bot: bool,
        is_owner: bool,
        text: str,
        created_at: float | None = None,
        reply_to_id: int = 0,
        reply_to_user: str = "",
        reply_to_text: str = "",
    ) -> None:
        ts = created_at if created_at is not None else time.time()
        day = self.day_key(ts)
        with self.connect() as c:
            c.execute(
                """INSERT OR IGNORE INTO messages
                   (day, chat_id, chat_title, message_id, thread_id, user_id, user_name, username, is_bot, is_owner, text, created_at, reply_to_id, reply_to_user, reply_to_text)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    day,
                    chat_id,
                    chat_title[:120],
                    message_id,
                    thread_id,
                    user_id,
                    user_name[:80],
                    username[:64],
                    int(is_bot),
                    int(is_owner),
                    text[:2000],
                    ts,
                    int(reply_to_id or 0),
                    str(reply_to_user or "")[:80],
                    str(reply_to_text or "")[:120],
                ),
            )

    def recent_messages(self, chat_id: int, limit: int = 10, thread_id: int | None = None) -> list[dict]:
        if limit <= 0:
            return []
        with self.connect() as c:
            if thread_id is not None:
                rows = c.execute(
                    """SELECT message_id, user_name, username, is_bot, is_owner, text, created_at,
                              reply_to_id, reply_to_user, reply_to_text
                       FROM messages WHERE chat_id=? AND thread_id=?
                       ORDER BY created_at DESC, id DESC LIMIT ?""",
                    (chat_id, thread_id, limit),
                ).fetchall()
            else:
                rows = c.execute(
                    """SELECT message_id, user_name, username, is_bot, is_owner, text, created_at,
                              reply_to_id, reply_to_user, reply_to_text
                       FROM messages WHERE chat_id=?
                       ORDER BY created_at DESC, id DESC LIMIT ?""",
                    (chat_id, limit),
                ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def record_bot_event(self, chat_id: int, user_id: int, event_type: str, detail: str = "", ts: float | None = None) -> None:
        now = ts if ts is not None else time.time()
        with self.connect() as c:
            c.execute(
                "INSERT INTO bot_events(day, chat_id, user_id, event_type, detail, created_at) VALUES(?,?,?,?,?,?)",
                (self.day_key(now), chat_id, user_id, event_type, detail[:300], now),
            )

    # ── Feedback Pool ────────────────────────────────────────
    def upsert_feedback(
        self,
        *,
        day: str,
        chat_id: int,
        chat_title: str,
        message_id: int,
        user_id: int,
        user_name: str,
        username: str,
        app: str,
        kind: str,
        suggested_pri: str,
        summary: str,
        raw_text: str,
        fingerprint: str,
        duplicate_of_id: int | None = None,
        now: float | None = None,
    ) -> tuple[int, bool]:
        ts = now if now is not None else time.time()
        with self.connect() as c:
            if duplicate_of_id is not None:
                c.execute(
                    "UPDATE feedback_items SET mentions_count=mentions_count+1, updated_at=? WHERE id=?",
                    (ts, duplicate_of_id),
                )
                return duplicate_of_id, False
            cur = c.execute(
                """INSERT OR IGNORE INTO feedback_items
                   (day, chat_id, chat_title, message_id, user_id, user_name, username, app, kind,
                    suggested_pri, summary, raw_text, fingerprint, mentions_count, status, created_at, updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,1,'new',?,?)""",
                (day, chat_id, chat_title[:120], message_id, user_id, user_name[:80], username[:64],
                 app, kind, suggested_pri, summary[:200], raw_text[:2000], fingerprint[:128], ts, ts),
            )
            if cur.lastrowid:
                return int(cur.lastrowid), True
            existing = c.execute(
                "SELECT id FROM feedback_items WHERE chat_id=? AND message_id=?", (chat_id, message_id)
            ).fetchone()
            return (int(existing["id"]) if existing else 0), False

    def list_feedback_by_day(self, day: str, statuses: tuple[str, ...] | None = None) -> list[dict]:
        with self.connect() as c:
            if statuses:
                marks = ",".join("?" * len(statuses))
                rows = c.execute(
                    f"SELECT * FROM feedback_items WHERE day=? AND status IN ({marks}) ORDER BY mentions_count DESC, id ASC",
                    (day, *statuses),
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT * FROM feedback_items WHERE day=? ORDER BY mentions_count DESC, id ASC",
                    (day,),
                ).fetchall()
        return [dict(r) for r in rows]

    def list_open_feedback(self, limit: int = 20) -> list[dict]:
        with self.connect() as c:
            rows = c.execute(
                "SELECT * FROM feedback_items WHERE status='new' ORDER BY day DESC, mentions_count DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_feedback(self, item_id: int) -> dict | None:
        with self.connect() as c:
            row = c.execute("SELECT * FROM feedback_items WHERE id=?", (item_id,)).fetchone()
            return dict(row) if row else None

    def mark_feedback_status(self, item_id: int, status: str, imported_receipt: str = "") -> bool:
        with self.connect() as c:
            cur = c.execute(
                """UPDATE feedback_items
                   SET status=?, imported_receipt=CASE WHEN ?!='' THEN ? ELSE imported_receipt END, updated_at=?
                   WHERE id=?""",
                (status, imported_receipt, imported_receipt, time.time(), item_id),
            )
            return cur.rowcount > 0

    # ── Daily Stats, Recap & Digests ─────────────────────────
    def collect_day_stats(self, day: str, *, chat_id: int | None = None) -> dict:
        msg_where = "day=?"
        msg_params: list = [day]
        ev_where = "day=?"
        ev_params: list = [day]
        if chat_id is not None:
            msg_where += " AND chat_id=?"
            msg_params.append(int(chat_id))
            ev_where += " AND chat_id=?"
            ev_params.append(int(chat_id))

        with self.connect() as c:
            first_row = c.execute(
                "SELECT MIN(created_at) AS first_ts FROM messages"
                + (" WHERE chat_id=?" if chat_id is not None else " WHERE chat_id < 0"),
                ([int(chat_id)] if chat_id is not None else []),
            ).fetchone()
            first_recorded_at = float(first_row["first_ts"] or 0.0) if first_row else 0.0
            bot_msgs = int(
                c.execute(f"SELECT COUNT(*) FROM messages WHERE {msg_where} AND is_bot=1", msg_params).fetchone()[0] or 0
            )
            raw_msgs = c.execute(
                f"""SELECT chat_id, chat_title, message_id, user_id, user_name, username, text, created_at
                    FROM messages WHERE {msg_where} AND is_bot=0 AND TRIM(text)!=''
                    ORDER BY created_at ASC LIMIT 8000""",
                msg_params,
            ).fetchall()
            events = {
                r["event_type"]: int(r["cnt"])
                for r in c.execute(
                    f"SELECT event_type, COUNT(*) AS cnt FROM bot_events WHERE {ev_where} GROUP BY event_type",
                    ev_params,
                ).fetchall()
            }
            songs_total = c.execute(f"SELECT COUNT(*) FROM song_requests WHERE {ev_where}", ev_params).fetchone()[0]
            images_total = c.execute(
                f"SELECT COUNT(*) FROM image_requests WHERE {ev_where} AND status='ok'", ev_params
            ).fetchone()[0]
            top_songs = [
                {"title": r["title"], "artist": r["artist"], "source": r["source"], "count": int(r["cnt"])}
                for r in c.execute(
                    f"""SELECT title, artist, source, COUNT(*) AS cnt
                        FROM song_requests WHERE {ev_where}
                        GROUP BY title, artist ORDER BY cnt DESC LIMIT 5""",
                    ev_params,
                ).fetchall()
            ]
            top_djs = [
                {"name": r["user_name"] or str(r["user_id"]), "count": int(r["cnt"])}
                for r in c.execute(
                    f"""SELECT user_id, MAX(user_name) AS user_name, COUNT(*) AS cnt
                        FROM song_requests WHERE {ev_where}
                        GROUP BY user_id ORDER BY cnt DESC LIMIT 3""",
                    ev_params,
                ).fetchall()
            ]
            fb_counts = {
                r["kind"]: int(r["cnt"])
                for r in c.execute(
                    f"SELECT kind, COUNT(*) AS cnt FROM feedback_items WHERE {ev_where} GROUP BY kind",
                    ev_params,
                ).fetchall()
            }

        aliases = self.bot_aliases
        hourly = [0] * 24
        texts: list[str] = []
        question_count = 0
        night_messages = 0
        early_bird: dict | None = None
        night_owl: dict | None = None
        last_night_row = None
        human_n = 0
        total_chars = 0
        user_stats: dict[int, dict] = {}
        chat_stats: dict[int, dict] = {}
        q_hints = ("?", "？", "怎么", "为什么", "为何", "请问", "求助", "咋办", "能不能", "是不是", "有没有")
        for r in raw_msgs:
            txt = str(r["text"] or "").strip()
            if not txt or is_command_message(txt, bot_aliases=aliases):
                continue
            is_media = txt in _MEDIA_PLACEHOLDERS
            clen = 0 if is_media else len(txt)
            human_n += 1
            total_chars += clen
            texts.append(txt)

            uid = int(r["user_id"] or 0)
            raw_uname = str(r["user_name"] or "").strip()
            raw_handle = str(r["username"] or "").strip()
            is_pref = bool(raw_uname and raw_uname not in {"群管理员", "柴柴主子"} and not raw_uname.endswith(" 管理员"))
            us = user_stats.get(uid)
            if us is None:
                us = {
                    "user_id": uid,
                    "pref_name": raw_uname if is_pref else "",
                    "user_name": raw_uname,
                    "username": raw_handle,
                    "count": 0,
                    "chars": 0,
                    "text_cnt": 0,
                    "text_chars": 0,
                    "max_len": 0,
                }
                user_stats[uid] = us
            else:
                if is_pref and raw_uname:
                    us["pref_name"] = raw_uname
                if raw_uname:
                    us["user_name"] = raw_uname
                if raw_handle:
                    us["username"] = raw_handle
            us["count"] += 1
            us["chars"] += clen
            if not is_media and clen > 0:
                us["text_cnt"] += 1
                us["text_chars"] += clen
                if clen > us["max_len"]:
                    us["max_len"] = clen

            cid_val = int(r["chat_id"] or 0)
            ctitle = str(r["chat_title"] or "").strip()
            cs = chat_stats.get(cid_val)
            if cs is None:
                chat_stats[cid_val] = {"chat_id": cid_val, "title": ctitle or str(cid_val), "count": 1}
            else:
                if ctitle:
                    cs["title"] = ctitle
                cs["count"] += 1

            dt = datetime.fromtimestamp(float(r["created_at"] or 0), self.tz)
            h = dt.hour
            hourly[h] += 1
            if not is_media and any(q in txt for q in q_hints):
                question_count += 1
            who = us["pref_name"] or raw_uname or raw_handle or str(uid)
            hhmm = dt.strftime("%H:%M")
            if 5 <= h <= 11 and early_bird is None and not is_media:
                early_bird = {
                    "name": who,
                    "time": hhmm,
                    "text": txt[:60],
                    "chat_id": cid_val,
                    "message_id": int(r["message_id"]),
                }
            if h < 5 or h >= 22:
                night_messages += 1
                if not is_media:
                    score = (h + 24) * 60 + dt.minute if h < 5 else h * 60 + dt.minute
                    if last_night_row is None or score >= last_night_row[0]:
                        last_night_row = (score, {"name": who, "time": hhmm, "chat_id": cid_val, "message_id": int(r["message_id"])})
        if last_night_row:
            night_owl = last_night_row[1]

        top_users = [
            {
                "user_id": u["user_id"],
                "name": u["pref_name"] or u["user_name"] or u["username"] or str(u["user_id"]),
                "count": u["count"],
                "chars": u["chars"],
                "avg_chars": round(u["chars"] / max(1, u["count"]), 1),
            }
            for u in sorted(user_stats.values(), key=lambda x: (x["count"], x["chars"]), reverse=True)[:8]
        ]
        long_cands = [u for u in user_stats.values() if u["text_cnt"] >= 2 and u["text_chars"] >= 40]
        if long_cands:
            lw = max(long_cands, key=lambda u: (u["text_chars"] / u["text_cnt"], u["text_chars"]))
        else:
            fb_cands = [u for u in user_stats.values() if u["text_chars"] >= 30]
            lw = max(fb_cands, key=lambda u: (u["max_len"], u["text_chars"])) if fb_cands else None
        longest_writer = (
            {
                "name": lw["pref_name"] or lw["user_name"] or lw["username"] or str(lw["user_id"]),
                "count": lw["text_cnt"],
                "chars": lw["text_chars"],
                "avg_chars": round(lw["text_chars"] / max(1, lw["text_cnt"]), 1),
                "max_len": lw["max_len"],
            }
            if lw
            else None
        )
        chats = sorted(chat_stats.values(), key=lambda x: x["count"], reverse=True)[:10]

        peak_hour = max(range(24), key=lambda i: hourly[i]) if any(hourly) else -1
        active_n = len(user_stats)
        return {
            "day": day,
            "chat_id": chat_id,
            "first_recorded_at": first_recorded_at,
            "total_messages": bot_msgs + human_n,
            "human_messages": human_n,
            "active_users": active_n,
            "total_chars": total_chars,
            "avg_msgs_per_user": round(human_n / active_n, 1) if active_n else 0.0,
            "avg_chars_per_msg": round(total_chars / human_n, 1) if human_n else 0.0,
            "question_count": question_count,
            "hourly": hourly,
            "peak_hour": peak_hour,
            "peak_hour_count": hourly[peak_hour] if peak_hour >= 0 else 0,
            "night_messages": night_messages,
            "early_bird": early_bird,
            "night_owl": night_owl,
            "longest_writer": longest_writer,
            "top_users": top_users,
            "top_djs": top_djs,
            "chats": chats,
            "texts": texts,
            "bot_replies": int(events.get("reply", 0)) + int(events.get("owner_fallback", 0)),
            "owner_fallbacks": int(events.get("owner_fallback", 0)),
            "web_searches": int(events.get("web_search", 0)),
            "songs_total": int(songs_total or 0),
            "images_total": int(images_total or 0),
            "top_songs": top_songs,
            "feedback_by_kind": fb_counts,
        }

    def fetch_messages_for_recap(
        self,
        *,
        chat_id: int | None = None,
        day: str = "",
        since_ts: float = 0.0,
        limit: int = 120,
        include_private: bool = False,
    ) -> tuple[list[dict], int]:
        """拉取适合爬楼梳理的真实人类发言（按时间正序）。返回 (messages, total_count_before_limit)。"""
        clauses = ["is_bot=0", "TRIM(text)!=''"]
        params: list = []
        if chat_id is not None:
            clauses.append("chat_id=?")
            params.append(int(chat_id))
        elif not include_private:
            clauses.append("chat_id < 0")
        if day:
            clauses.append("day=?")
            params.append(day)
        if since_ts > 0:
            clauses.append("created_at >= ?")
            params.append(float(since_ts))
        where = " AND ".join(clauses)
        safe_limit = max(10, min(1400, int(limit or 350)))
        with self.connect() as c:
            total = int(c.execute(f"SELECT COUNT(*) FROM messages WHERE {where}", params).fetchone()[0] or 0)
            if day and not since_ts and total > safe_limit:
                # 整日爬楼：拉取最多 2500 条再做首尾保留 + 均匀抽样，避免漏掉上午/下午话题
                rows = c.execute(
                    f"""SELECT id, chat_id, chat_title, message_id, user_id, user_name, username, text, created_at,
                               reply_to_id, reply_to_user, reply_to_text
                        FROM messages WHERE {where} ORDER BY created_at ASC LIMIT 2500""",
                    params,
                ).fetchall()
                all_items = [dict(r) for r in rows]
                if len(all_items) > safe_limit:
                    head_n = min(15, safe_limit // 6)
                    tail_n = min(25, safe_limit // 4)
                    mid_pool = all_items[head_n : len(all_items) - tail_n]
                    need_mid = safe_limit - head_n - tail_n
                    if need_mid > 0 and mid_pool:
                        step = len(mid_pool) / need_mid
                        mid_pick = [mid_pool[int(i * step)] for i in range(need_mid)]
                    else:
                        mid_pick = []
                    return all_items[:head_n] + mid_pick + all_items[len(all_items) - tail_n :], total
                return all_items, total
            rows = c.execute(
                f"""SELECT id, chat_id, chat_title, message_id, user_id, user_name, username, text, created_at,
                           reply_to_id, reply_to_user, reply_to_text
                    FROM messages WHERE {where} ORDER BY created_at DESC LIMIT ?""",
                params + [safe_limit],
            ).fetchall()
        items = [dict(r) for r in reversed(rows)]
        return items, total

    def has_digest(self, day: str) -> bool:
        with self.connect() as c:
            return c.execute("SELECT 1 FROM daily_digests WHERE day=?", (day,)).fetchone() is not None

    def save_digest(
        self,
        day: str,
        content: str,
        stats: dict,
        *,
        image_path: str | None = None,
        image_prompt: str | None = None,
    ) -> None:
        safe_stats = {k: v for k, v in stats.items() if k != "texts"}
        img_p = "" if image_path is None else str(image_path)
        img_pr = "" if image_prompt is None else str(image_prompt)[:1200]
        with self.connect() as c:
            c.execute(
                """INSERT INTO daily_digests(day, content, stats_json, sent_at, image_path, image_prompt) VALUES(?,?,?,?,?,?)
                   ON CONFLICT(day) DO UPDATE SET
                       content=excluded.content,
                       stats_json=excluded.stats_json,
                       sent_at=excluded.sent_at,
                       image_path=CASE WHEN ?!='' THEN excluded.image_path ELSE daily_digests.image_path END,
                       image_prompt=CASE WHEN ?!='' THEN excluded.image_prompt ELSE daily_digests.image_prompt END""",
                (day, content, json.dumps(safe_stats, ensure_ascii=False), time.time(), img_p, img_pr, img_p, img_pr),
            )

    def update_digest_image(self, day: str, image_path: str, image_prompt: str = "") -> None:
        with self.connect() as c:
            c.execute(
                "UPDATE daily_digests SET image_path=?, image_prompt=? WHERE day=?",
                (str(image_path), str(image_prompt)[:1200], day),
            )

    # ── Dynamic FAQ ──────────────────────────────────────────
    def add_faq(self, *, app: str, title: str, content: str, tags: str = "", created_by: int = 0) -> int:
        with self.connect() as c:
            cur = c.execute(
                "INSERT INTO dynamic_faq(app, title, tags, content, created_by, created_at) VALUES(?,?,?,?,?,?)",
                (app, title[:160], tags[:200], content[:4000], created_by, time.time()),
            )
            return int(cur.lastrowid)

    def delete_faq(self, faq_id: int) -> bool:
        with self.connect() as c:
            cur = c.execute("DELETE FROM dynamic_faq WHERE id=?", (faq_id,))
            return cur.rowcount > 0

    def list_faqs(self) -> list[dict]:
        with self.connect() as c:
            return [dict(r) for r in c.execute("SELECT * FROM dynamic_faq ORDER BY id DESC").fetchall()]

    # ── Auto-Learned Knowledge Log ───────────────────────────
    def has_learned_source_or_fp(self, chat_id: int, source_message_id: int, fingerprint: str = "") -> bool:
        with self.connect() as c:
            if chat_id and source_message_id:
                row = c.execute(
                    "SELECT 1 FROM learned_knowledge_log WHERE chat_id=? AND source_message_id=? LIMIT 1",
                    (int(chat_id), int(source_message_id)),
                ).fetchone()
                if row:
                    return True
            if fingerprint:
                row = c.execute(
                    "SELECT 1 FROM learned_knowledge_log WHERE fingerprint=? AND status IN ('pending','published') LIMIT 1",
                    (fingerprint,),
                ).fetchone()
                if row:
                    return True
        return False

    def add_learned_item(
        self,
        *,
        chat_id: int,
        chat_title: str,
        source_message_id: int,
        app: str,
        title: str,
        tags: str,
        content: str,
        question_excerpt: str,
        answer_excerpt: str,
        confidence: float,
        status: str,
        faq_id: int = 0,
        fingerprint: str = "",
    ) -> int:
        now = time.time()
        with self.connect() as c:
            cur = c.execute(
                """INSERT INTO learned_knowledge_log(
                    chat_id, chat_title, source_message_id, app, title, tags, content,
                    question_excerpt, answer_excerpt, confidence, status, faq_id, fingerprint,
                    created_at, updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    int(chat_id), str(chat_title)[:120], int(source_message_id),
                    app[:20], title[:160], tags[:200], content[:2000],
                    question_excerpt[:300], answer_excerpt[:500],
                    float(confidence), status[:20], int(faq_id), fingerprint[:64],
                    now, now,
                ),
            )
            return int(cur.lastrowid)

    def get_learned_item(self, item_id: int) -> dict | None:
        with self.connect() as c:
            row = c.execute("SELECT * FROM learned_knowledge_log WHERE id=?", (int(item_id),)).fetchone()
            return dict(row) if row else None

    def list_learned_items(self, *, status: str = "", limit: int = 80) -> list[dict]:
        lim = max(1, min(200, int(limit or 80)))
        with self.connect() as c:
            if status:
                rows = c.execute(
                    "SELECT * FROM learned_knowledge_log WHERE status=? ORDER BY id DESC LIMIT ?",
                    (status, lim),
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT * FROM learned_knowledge_log ORDER BY id DESC LIMIT ?",
                    (lim,),
                ).fetchall()
            return [dict(r) for r in rows]

    def update_learned_status(self, item_id: int, status: str, *, faq_id: int | None = None) -> bool:
        with self.connect() as c:
            if faq_id is None:
                cur = c.execute(
                    "UPDATE learned_knowledge_log SET status=?, updated_at=? WHERE id=?",
                    (status[:20], time.time(), int(item_id)),
                )
            else:
                cur = c.execute(
                    "UPDATE learned_knowledge_log SET status=?, faq_id=?, updated_at=? WHERE id=?",
                    (status[:20], int(faq_id), time.time(), int(item_id)),
                )
            return cur.rowcount > 0

    def delete_learned_item(self, item_id: int) -> bool:
        with self.connect() as c:
            cur = c.execute("DELETE FROM learned_knowledge_log WHERE id=?", (int(item_id),))
            return cur.rowcount > 0

    # ── Music Requests & Picker Cache ────────────────────────
    def record_song(
        self,
        *,
        chat_id: int,
        user_id: int,
        user_name: str,
        source: str,
        track_key: str,
        title: str,
        artist: str,
        share_url: str,
    ) -> None:
        now = time.time()
        with self.connect() as c:
            c.execute(
                """INSERT INTO song_requests(day, chat_id, user_id, user_name, source, track_key, title, artist, share_url, created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (self.day_key(now), chat_id, user_id, user_name[:80], source, track_key[:120], title[:200], artist[:160], share_url[:500], now),
            )

    def save_song_pick(self, token: str, chat_id: int, user_id: int, query: str, tracks: list[dict], ttl_sec: int = 600) -> None:
        now = time.time()
        with self.connect() as c:
            c.execute("DELETE FROM song_pick_cache WHERE expires_at < ?", (now,))
            c.execute(
                """INSERT OR REPLACE INTO song_pick_cache(token, chat_id, user_id, query, tracks_json, expires_at)
                   VALUES(?,?,?,?,?,?)""",
                (token, chat_id, user_id, query[:120], json.dumps(tracks, ensure_ascii=False), now + ttl_sec),
            )

    def get_song_pick(self, token: str) -> dict | None:
        now = time.time()
        with self.connect() as c:
            row = c.execute(
                "SELECT * FROM song_pick_cache WHERE token=? AND expires_at >= ?", (token, now)
            ).fetchone()
            if not row:
                return None
            out = dict(row)
            out["tracks"] = json.loads(out.pop("tracks_json"))
            return out

    def delete_song_pick(self, token: str) -> None:
        with self.connect() as c:
            c.execute("DELETE FROM song_pick_cache WHERE token=?", (token,))

    # ── Movie Picker Cache ───────────────────────────────────
    def save_movie_pick(
        self,
        token: str,
        chat_id: int,
        user_id: int,
        mode: str,
        query: str,
        items: list[dict],
        ttl_sec: int = 900,
    ) -> None:
        now = time.time()
        with self.connect() as c:
            c.execute("DELETE FROM movie_pick_cache WHERE expires_at < ?", (now,))
            c.execute(
                """INSERT OR REPLACE INTO movie_pick_cache(token, chat_id, user_id, mode, query, items_json, expires_at)
                   VALUES(?,?,?,?,?,?,?)""",
                (token, chat_id, user_id, mode[:24], query[:120], json.dumps(items, ensure_ascii=False), now + ttl_sec),
            )

    def get_movie_pick(self, token: str) -> dict | None:
        now = time.time()
        with self.connect() as c:
            row = c.execute(
                "SELECT * FROM movie_pick_cache WHERE token=? AND expires_at >= ?", (token, now)
            ).fetchone()
            if not row:
                return None
            out = dict(row)
            out["items"] = json.loads(out.pop("items_json"))
            return out

    # ── User Check-in & Bone Points (Anti-Abuse Protected) ──
    def record_checkin(
        self,
        *,
        chat_id: int,
        user_id: int,
        user_name: str,
        username: str,
        day: str,
        yesterday: str,
        base_bones: int,
        bonus_fn,
        global_once_per_day: bool = True,
        daily_earn_cap: int = 0,
    ) -> dict:
        now = time.time()
        uid = int(user_id)
        cid = int(chat_id)
        with self.connect() as c:
            row = c.execute(
                "SELECT * FROM user_bones WHERE chat_id=0 AND user_id=?",
                (uid,),
            ).fetchone()
            if row and str(row["last_checkin_day"] or "") == day:
                led = c.execute(
                    "SELECT chat_id FROM bone_ledger WHERE user_id=? AND day=? AND source='checkin' ORDER BY id ASC LIMIT 1",
                    (uid, day),
                ).fetchone()
                signed_elsewhere = bool(global_once_per_day and led is not None and int(led["chat_id"]) != cid)
                return {
                    "already_signed": True,
                    "already_signed_elsewhere": signed_elsewhere,
                    "bones": int(row["bones"]),
                    "streak": int(row["streak"]),
                    "total_checkins": int(row["total_checkins"]),
                    "earned": 0,
                    "bonus": 0,
                    "capped": False,
                }

            prev_streak = int(row["streak"]) if row else 0
            prev_day = str(row["last_checkin_day"] or "") if row else ""
            new_streak = (prev_streak + 1) if prev_day == yesterday else 1
            bonus = int(bonus_fn(new_streak))
            raw_earned = max(0, int(base_bones) + bonus)
            earned = raw_earned
            capped = False
            today_earned = int(
                c.execute(
                    "SELECT COALESCE(SUM(delta), 0) FROM bone_ledger WHERE user_id=? AND day=? AND delta > 0 AND source IN ('checkin','guess','turtle_soup')",
                    (uid, day),
                ).fetchone()[0]
            )
            if daily_earn_cap > 0 and earned > 0:
                rem = max(0, int(daily_earn_cap) - today_earned)
                if earned > rem:
                    earned = rem
                    capped = True

            new_bones = (int(row["bones"]) if row else 0) + earned
            new_total = (int(row["total_checkins"]) if row else 0) + 1
            guess_wins = int(row["guess_wins"]) if row else 0
            c.execute(
                """INSERT INTO user_bones(chat_id, user_id, user_name, username, bones, streak, total_checkins, last_checkin_day, guess_wins, updated_at)
                   VALUES(0,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(chat_id, user_id) DO UPDATE SET
                       user_name=excluded.user_name,
                       username=excluded.username,
                       bones=excluded.bones,
                       streak=excluded.streak,
                       total_checkins=excluded.total_checkins,
                       last_checkin_day=excluded.last_checkin_day,
                       updated_at=excluded.updated_at""",
                (uid, user_name[:80], username[:64], new_bones, new_streak, new_total, day, guess_wins, now),
            )
            if earned > 0:
                c.execute(
                    """INSERT INTO bone_ledger(chat_id, user_id, user_name, delta, balance_after, reason, ref_id, created_at, day, source)
                       VALUES(?,?,?,?,?,?,?,?,?,?)""",
                    (cid, uid, user_name[:80], earned, new_bones, f"每日签到（连签{new_streak}天）", f"checkin:{day}", now, day, "checkin"),
                )
            return {
                "already_signed": False,
                "already_signed_elsewhere": False,
                "bones": new_bones,
                "streak": new_streak,
                "total_checkins": new_total,
                "earned": earned,
                "bonus": bonus if not capped else 0,
                "capped": capped,
                "today_earned": today_earned + earned,
                "daily_earn_cap": int(daily_earn_cap),
            }

    def add_user_bones(
        self,
        *,
        chat_id: int,
        user_id: int,
        user_name: str,
        username: str = "",
        delta_bones: int = 0,
        delta_guess_wins: int = 0,
        source: str = "guess",
        reason: str = "",
        ref_id: str = "",
        daily_earn_cap: int = 0,
        daily_source_count_limit: int | None = None,
    ) -> dict:
        now = time.time()
        day = self.day_key(now)
        uid = int(user_id)
        cid = int(chat_id)
        with self.connect() as c:
            row = c.execute(
                "SELECT * FROM user_bones WHERE chat_id=0 AND user_id=?",
                (uid,),
            ).fetchone()
            actual_delta = int(delta_bones)
            capped_reason = ""
            today_earned = int(
                c.execute(
                    "SELECT COALESCE(SUM(delta), 0) FROM bone_ledger WHERE user_id=? AND day=? AND delta > 0 AND source IN ('checkin','guess','turtle_soup')",
                    (uid, day),
                ).fetchone()[0]
            )
            if actual_delta > 0 and source in {"checkin", "guess", "turtle_soup"}:
                src_label = "海龟汤" if source == "turtle_soup" else "猜电影"
                if daily_source_count_limit is not None:
                    lim_n = max(0, int(daily_source_count_limit))
                    if lim_n == 0:
                        actual_delta = 0
                        capped_reason = f"当前{src_label}已设为纯娱乐模式（每日领奖上限 0 次），本局记入战绩但不额外发骨头"
                    else:
                        src_cnt = int(
                            c.execute(
                                "SELECT COUNT(*) FROM bone_ledger WHERE user_id=? AND day=? AND source=? AND delta > 0",
                                (uid, day, source),
                            ).fetchone()[0]
                        )
                        if src_cnt >= lim_n:
                            actual_delta = 0
                            capped_reason = f"今日{src_label}骨头奖励已达上限（{lim_n} 次/天），本局记入战绩但不额外发骨头"
                if actual_delta > 0 and daily_earn_cap > 0:
                    rem = max(0, int(daily_earn_cap) - today_earned)
                    if rem <= 0:
                        actual_delta = 0
                        capped_reason = f"今日自然赚骨头已达上限（{daily_earn_cap} 根/天），明天再来攒哦"
                    elif actual_delta > rem:
                        actual_delta = rem
                        capped_reason = f"已触发今日上限（{daily_earn_cap} 根/天），本次发放余量 +{rem} 根"

            bones = max(0, (int(row["bones"]) if row else 0) + actual_delta)
            wins = max(0, (int(row["guess_wins"]) if row else 0) + int(delta_guess_wins))
            streak = int(row["streak"]) if row else 0
            total_c = int(row["total_checkins"]) if row else 0
            last_day = str(row["last_checkin_day"] or "") if row else ""
            c.execute(
                """INSERT INTO user_bones(chat_id, user_id, user_name, username, bones, streak, total_checkins, last_checkin_day, guess_wins, updated_at)
                   VALUES(0,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(chat_id, user_id) DO UPDATE SET
                       user_name=excluded.user_name,
                       username=excluded.username,
                       bones=excluded.bones,
                       guess_wins=excluded.guess_wins,
                       updated_at=excluded.updated_at""",
                (uid, user_name[:80], username[:64], bones, streak, total_c, last_day, wins, now),
            )
            if actual_delta != 0:
                c.execute(
                    """INSERT INTO bone_ledger(chat_id, user_id, user_name, delta, balance_after, reason, ref_id, created_at, day, source)
                       VALUES(?,?,?,?,?,?,?,?,?,?)""",
                    (cid, uid, user_name[:80], actual_delta, bones, (reason or "猜电影抢答奖励")[:160], ref_id[:64], now, day, source[:20]),
                )
            today_after = today_earned + (actual_delta if actual_delta > 0 and source in {"checkin", "guess", "turtle_soup"} else 0)
            return {
                "bones": bones,
                "guess_wins": wins,
                "streak": streak,
                "awarded": actual_delta,
                "capped_reason": capped_reason,
                "today_earned": today_after,
                "daily_earn_cap": int(daily_earn_cap),
            }

    def get_user_activity_profile(self, chat_id: int, user_id: int, *, window_days: int = 30) -> dict:
        """评估用户的真实群聊活跃度（骨头全局不分群，跨群聊去重统计真实发言防僵尸小号刷主卡池）。"""
        now = time.time()
        cutoff = now - max(1, int(window_days)) * 86400
        uid = int(user_id)
        with self.connect() as c:
            ub = c.execute(
                "SELECT * FROM user_bones WHERE chat_id=0 AND user_id=?",
                (uid,),
            ).fetchone()
            msg_rows = c.execute(
                "SELECT text, created_at FROM messages WHERE chat_id < 0 AND user_id=? AND is_bot=0 AND created_at>=? ORDER BY created_at ASC LIMIT 800",
                (uid, cutoff),
            ).fetchall()
            first_msg = c.execute(
                "SELECT MIN(created_at) FROM messages WHERE chat_id < 0 AND user_id=? AND is_bot=0",
                (uid,),
            ).fetchone()[0]
            first_led = c.execute(
                "SELECT MIN(created_at) FROM bone_ledger WHERE user_id=?",
                (uid,),
            ).fetchone()[0]
            last_pool_ord = c.execute(
                "SELECT MAX(created_at) FROM bone_redemptions WHERE user_id=? AND delivery_type='auto_code' AND status!='cancelled'",
                (uid,),
            ).fetchone()[0]

        seen_norm: set[str] = set()
        valid_msgs = 0
        for r in msg_rows:
            txt = " ".join(str(r["text"] or "").strip().split())
            if not txt or txt in _MEDIA_PLACEHOLDERS:
                continue
            if is_command_message(txt, bot_aliases=self.bot_aliases):
                continue
            # 去除标点与空格后至少 4 个有效字符，且对重复水词去重
            compact = "".join(ch for ch in txt.lower() if ch.isalnum())
            if len(compact) < 4:
                continue
            if compact in seen_norm:
                continue
            seen_norm.add(compact)
            valid_msgs += 1

        candidates = [float(x) for x in (first_msg, first_led) if x is not None and float(x) > 0]
        first_seen = min(candidates) if candidates else now
        observed_days = max(0.0, (now - first_seen) / 86400.0)
        return {
            "bones": int(ub["bones"]) if ub else 0,
            "total_checkins": int(ub["total_checkins"]) if ub else 0,
            "streak": int(ub["streak"]) if ub else 0,
            "guess_wins": int(ub["guess_wins"]) if ub else 0,
            "valid_messages": valid_msgs,
            "observed_days": round(observed_days, 2),
            "last_pool_redeem_at": float(last_pool_ord or 0.0),
        }

    def count_daily_auto_code_claims(self, day: str | None = None) -> int:
        d = day or self.day_key()
        with self.connect() as c:
            rows = c.execute(
                "SELECT created_at FROM bone_redemptions WHERE delivery_type='auto_code' AND status!='cancelled' ORDER BY id DESC LIMIT 200"
            ).fetchall()
        return sum(1 for r in rows if self.day_key(float(r["created_at"])) == d)

    def get_bone_risk_overview(self, day: str | None = None) -> dict:
        d = day or self.day_key()
        with self.connect() as c:
            today_natural = int(
                c.execute(
                    "SELECT COALESCE(SUM(delta), 0) FROM bone_ledger WHERE day=? AND delta > 0 AND source IN ('checkin','guess','turtle_soup')",
                    (d,),
                ).fetchone()[0]
            )
            today_guess_wins = int(
                c.execute(
                    "SELECT COUNT(*) FROM bone_ledger WHERE day=? AND source='guess' AND delta > 0",
                    (d,),
                ).fetchone()[0]
            )
            top_earners_today = [
                dict(r)
                for r in c.execute(
                    """SELECT user_id, MAX(user_name) AS user_name,
                              SUM(CASE WHEN delta > 0 THEN delta ELSE 0 END) AS earned,
                              SUM(CASE WHEN source='guess' AND delta > 0 THEN 1 ELSE 0 END) AS guess_cnt
                       FROM bone_ledger
                       WHERE day=? AND source IN ('checkin','guess','turtle_soup')
                       GROUP BY user_id
                       ORDER BY earned DESC LIMIT 8""",
                    (d,),
                ).fetchall()
            ]
            risk_events = [
                dict(r)
                for r in c.execute(
                    "SELECT day, chat_id, user_id, detail, created_at FROM bot_events WHERE event_type='bone_risk' ORDER BY id DESC LIMIT 12"
                ).fetchall()
            ]
        return {
            "day": d,
            "today_natural_bones": today_natural,
            "today_guess_rewards": today_guess_wins,
            "today_pool_claims": self.count_daily_auto_code_claims(d),
            "top_earners_today": top_earners_today,
            "risk_events": risk_events,
        }

    def get_bone_leaderboard(self, chat_id: int, limit: int = 10) -> list[dict]:
        lim = max(1, min(30, int(limit)))
        cid = int(chat_id)
        with self.connect() as c:
            if cid < 0:
                rows = c.execute(
                    """SELECT 0 AS chat_id, ub.user_id, ub.user_name, ub.username, ub.bones, ub.streak,
                              ub.total_checkins, ub.guess_wins, ub.last_checkin_day
                       FROM user_bones ub
                       WHERE ub.chat_id=0 AND ub.bones > 0 AND (
                           EXISTS (SELECT 1 FROM bone_ledger bl WHERE bl.chat_id=? AND bl.user_id=ub.user_id)
                           OR EXISTS (SELECT 1 FROM messages m WHERE m.chat_id=? AND m.user_id=ub.user_id AND m.is_bot=0)
                       )
                       ORDER BY ub.bones DESC, ub.guess_wins DESC, ub.streak DESC LIMIT ?""",
                    (cid, cid, lim),
                ).fetchall()
            else:
                rows = c.execute(
                    """SELECT chat_id, user_id, user_name, username, bones, streak, total_checkins, guess_wins, last_checkin_day
                       FROM user_bones WHERE chat_id=0 AND bones > 0
                       ORDER BY bones DESC, guess_wins DESC, streak DESC LIMIT ?""",
                    (lim,),
                ).fetchall()
            return [dict(r) for r in rows]

    # ── Group Quotes Wall & Quote Learning ───────────────────
    def add_quote(
        self,
        *,
        chat_id: int,
        chat_title: str,
        message_id: int,
        author_id: int,
        author_name: str,
        author_username: str,
        text: str,
        saved_by_id: int,
        saved_by_name: str,
        source: str = "manual",
        context_note: str = "",
        tags: str = "",
    ) -> tuple[dict, bool]:
        clean = " ".join(str(text or "").strip().split())[:420]
        src = str(source or "manual").strip().lower()
        if src not in {"manual", "auto", "taught"}:
            src = "manual"
        ctx_clean = " ".join(str(context_note or "").strip().split())[:120]
        tags_clean = " ".join(str(tags or "").strip().split())[:120]
        now = time.time()
        with self.connect() as c:
            if message_id > 0:
                dup = c.execute(
                    "SELECT * FROM group_quotes WHERE chat_id=? AND message_id=?",
                    (chat_id, message_id),
                ).fetchone()
                if dup:
                    return dict(dup), False
            if clean:
                dup_txt = c.execute(
                    "SELECT * FROM group_quotes WHERE chat_id=? AND LOWER(TRIM(text))=LOWER(?) LIMIT 1",
                    (chat_id, clean),
                ).fetchone()
                if dup_txt:
                    return dict(dup_txt), False
            cur = c.execute(
                """INSERT INTO group_quotes(
                       chat_id, chat_title, message_id, author_id, author_name, author_username,
                       text, saved_by_id, saved_by_name, source, context_note, tags, use_count, created_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,0,?)""",
                (
                    chat_id, chat_title[:120], int(message_id), int(author_id),
                    author_name[:80], author_username[:64], clean,
                    int(saved_by_id), saved_by_name[:80], src, ctx_clean, tags_clean, now,
                ),
            )
            row = c.execute("SELECT * FROM group_quotes WHERE id=?", (cur.lastrowid,)).fetchone()
            return dict(row), True

    def count_auto_quotes_since(self, chat_id: int, since_ts: float) -> int:
        with self.connect() as c:
            row = c.execute(
                "SELECT COUNT(*) AS n FROM group_quotes WHERE chat_id=? AND source='auto' AND created_at>=?",
                (int(chat_id), float(since_ts)),
            ).fetchone()
            return int(row["n"]) if row else 0

    def search_quotes(self, chat_id: int, query: str, *, limit: int = 3) -> list[dict]:
        """按本群检索与当前话题契合的已学/已收金句，供柴柴偶尔自然玩梗。"""
        rows = self.list_quotes(chat_id=int(chat_id), limit=60)
        if not rows:
            return []
        q = " ".join(str(query or "").split()).lower()
        if not q:
            return rows[:limit]
        import re as _re
        tokens = [tok for tok in _re.findall(r"[a-z0-9_+-]{2,}|[\u4e00-\u9fff]{2,}", q) if len(tok) >= 2]
        for seg in _re.findall(r"[\u4e00-\u9fff]{3,}", q):
            for i in range(0, min(len(seg) - 1, 10)):
                tokens.append(seg[i : i + 2])
        tokens = list(dict.fromkeys(tokens))[:20]
        scored: list[tuple[float, dict]] = []
        for r in rows:
            hay_meta = f"{r.get('tags', '')} {r.get('context_note', '')} {r.get('author_name', '')}".lower()
            hay_txt = str(r.get("text") or "").lower()
            score = 0.0
            for tok in tokens:
                if tok in hay_meta:
                    score += 2.6
                elif tok in hay_txt:
                    score += 1.6
            if score > 0:
                scored.append((score, r))
        scored.sort(key=lambda x: (x[0], float(x[1].get("created_at") or 0)), reverse=True)
        return [r for _, r in scored[:limit]]

    def count_quotes(self, chat_id: int = 0) -> int:
        with self.connect() as c:
            if chat_id:
                row = c.execute("SELECT COUNT(*) AS n FROM group_quotes WHERE chat_id=?", (chat_id,)).fetchone()
            else:
                row = c.execute("SELECT COUNT(*) AS n FROM group_quotes").fetchone()
            return int(row["n"]) if row else 0

    def list_quotes(self, *, chat_id: int = 0, limit: int = 30) -> list[dict]:
        lim = max(1, min(100, int(limit)))
        with self.connect() as c:
            if chat_id:
                rows = c.execute(
                    "SELECT * FROM group_quotes WHERE chat_id=? ORDER BY id DESC LIMIT ?",
                    (chat_id, lim),
                ).fetchall()
            else:
                rows = c.execute("SELECT * FROM group_quotes ORDER BY id DESC LIMIT ?", (lim,)).fetchall()
            return [dict(r) for r in rows]

    def random_quote(self, chat_id: int, *, exclude_id: int = 0) -> dict | None:
        with self.connect() as c:
            if exclude_id > 0:
                row = c.execute(
                    "SELECT * FROM group_quotes WHERE chat_id=? AND id!=? ORDER BY RANDOM() LIMIT 1",
                    (chat_id, exclude_id),
                ).fetchone()
                if row:
                    return dict(row)
            row = c.execute(
                "SELECT * FROM group_quotes WHERE chat_id=? ORDER BY RANDOM() LIMIT 1",
                (chat_id,),
            ).fetchone()
            return dict(row) if row else None

    def delete_quote(self, quote_id: int, *, chat_id: int = 0) -> bool:
        with self.connect() as c:
            if chat_id:
                cur = c.execute("DELETE FROM group_quotes WHERE id=? AND chat_id=?", (int(quote_id), chat_id))
            else:
                cur = c.execute("DELETE FROM group_quotes WHERE id=?", (int(quote_id),))
            return cur.rowcount > 0

    # ── Scheduled Broadcasts ─────────────────────────────────
    def list_scheduled_broadcasts(self, *, enabled_only: bool = False) -> list[dict]:
        with self.connect() as c:
            sql = "SELECT * FROM scheduled_broadcasts"
            if enabled_only:
                sql += " WHERE enabled=1"
            sql += " ORDER BY hour ASC, minute ASC, id ASC"
            out = []
            for r in c.execute(sql).fetchall():
                d = dict(r)
                d["enabled"] = bool(d.get("enabled"))
                d["pin_message"] = bool(d.get("pin_message"))
                out.append(d)
            return out

    def get_scheduled_broadcast(self, bid: int) -> dict | None:
        with self.connect() as c:
            row = c.execute("SELECT * FROM scheduled_broadcasts WHERE id=?", (int(bid),)).fetchone()
            if not row:
                return None
            d = dict(row)
            d["enabled"] = bool(d.get("enabled"))
            d["pin_message"] = bool(d.get("pin_message"))
            return d

    def upsert_scheduled_broadcast(self, data: dict) -> dict:
        now = time.time()
        bid = int(data.get("id") or 0)
        name = str(data.get("name") or "").strip()[:80]
        if not name:
            raise ValueError("播报任务名称不能为空")
        chat_ids = str(data.get("chat_ids") or "").strip()[:300]
        hour = max(0, min(23, int(data.get("hour", 20))))
        minute = max(0, min(59, int(data.get("minute", 0))))
        raw_days = str(data.get("weekdays") or "1,2,3,4,5,6,7")
        days = sorted({int(x) for x in raw_days.replace("，", ",").split(",") if x.strip().isdigit() and 1 <= int(x.strip()) <= 7})
        weekdays = ",".join(str(d) for d in (days or [1, 2, 3, 4, 5, 6, 7]))
        content = str(data.get("content") or "").strip()[:3000]
        dynamic_mode = str(data.get("dynamic_mode") or "none").strip().lower()
        if dynamic_mode not in {"none", "trending", "progress", "ideas"}:
            dynamic_mode = "none"
        if not content and dynamic_mode == "none":
            raise ValueError("请填写播报正文，或选择一种动态附加内容")
        pin_message = int(bool(data.get("pin_message", False)))
        enabled = int(bool(data.get("enabled", True)))
        with self.connect() as c:
            if bid > 0:
                c.execute(
                    """UPDATE scheduled_broadcasts
                       SET name=?, chat_ids=?, hour=?, minute=?, weekdays=?, content=?,
                           dynamic_mode=?, pin_message=?, enabled=?, updated_at=?
                       WHERE id=?""",
                    (name, chat_ids, hour, minute, weekdays, content, dynamic_mode, pin_message, enabled, now, bid),
                )
            else:
                cur = c.execute(
                    """INSERT INTO scheduled_broadcasts(
                           name, chat_ids, hour, minute, weekdays, content,
                           dynamic_mode, pin_message, enabled, created_at, updated_at
                       ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    (name, chat_ids, hour, minute, weekdays, content, dynamic_mode, pin_message, enabled, now, now),
                )
                bid = int(cur.lastrowid)
        return self.get_scheduled_broadcast(bid) or {}

    def delete_scheduled_broadcast(self, bid: int) -> bool:
        with self.connect() as c:
            return c.execute("DELETE FROM scheduled_broadcasts WHERE id=?", (int(bid),)).rowcount > 0

    def mark_broadcast_run(self, bid: int, *, day: str, ok: bool, status_msg: str = "", error: str = "") -> None:
        with self.connect() as c:
            c.execute(
                """UPDATE scheduled_broadcasts
                   SET last_run_day=?, last_run_at=?, last_status=?, last_error=?, updated_at=?
                   WHERE id=?""",
                (day[:16], time.time(), ("ok: " + status_msg if ok else "err")[:160], error[:240], time.time(), int(bid)),
            )

    def install_default_keyword_presets(self, presets: list[dict], *, chat_id: int = 0) -> int:
        """幂等导入 本群 高频默认关键词规则，按 pattern 去重，默认标记 official_only 仅官方群生效。"""
        existing = {
            (int(r.get("chat_id") or 0), str(r.get("pattern") or "").strip())
            for r in self.list_keyword_rules()
        }
        added = 0
        for item in presets:
            pat = str(item.get("pattern") or "").strip()
            if not pat or (int(chat_id), pat) in existing:
                continue
            default_off_only = bool(item.get("official_only", int(chat_id) == 0))
            self.upsert_keyword_rule({**item, "chat_id": int(chat_id), "official_only": default_off_only})
            existing.add((int(chat_id), pat))
            added += 1
        return added

    # ── Generic Extension Picker Cache ───────────────────────
    def save_ext_pick(
        self,
        token: str,
        kind: str,
        chat_id: int,
        user_id: int,
        payload: dict,
        ttl_sec: int = 900,
    ) -> None:
        now = time.time()
        with self.connect() as c:
            c.execute("DELETE FROM ext_pick_cache WHERE expires_at < ?", (now,))
            c.execute(
                """INSERT OR REPLACE INTO ext_pick_cache(token, kind, chat_id, user_id, payload_json, expires_at)
                   VALUES(?,?,?,?,?,?)""",
                (token, kind[:32], int(chat_id), int(user_id), json.dumps(payload, ensure_ascii=False), now + ttl_sec),
            )

    def get_ext_pick(self, token: str, kind: str = "") -> dict | None:
        now = time.time()
        with self.connect() as c:
            if kind:
                row = c.execute(
                    "SELECT * FROM ext_pick_cache WHERE token=? AND kind=? AND expires_at >= ?",
                    (token, kind[:32], now),
                ).fetchone()
            else:
                row = c.execute(
                    "SELECT * FROM ext_pick_cache WHERE token=? AND expires_at >= ?",
                    (token, now),
                ).fetchone()
            if not row:
                return None
            out = dict(row)
            out["payload"] = json.loads(out.pop("payload_json"))
            return out

    def delete_ext_pick(self, token: str) -> None:
        with self.connect() as c:
            c.execute("DELETE FROM ext_pick_cache WHERE token=?", (token,))

    # ── Song Leaderboard ─────────────────────────────────────
    def get_song_leaderboard(self, chat_id: int, *, days: int = 7) -> dict:
        now = time.time()
        cutoff = (now - max(1, int(days)) * 86400) if days > 0 else 0.0
        with self.connect() as c:
            if chat_id:
                total = int(
                    c.execute(
                        "SELECT COUNT(*) FROM song_requests WHERE chat_id=? AND created_at>=?",
                        (chat_id, cutoff),
                    ).fetchone()[0]
                )
                songs = [
                    dict(r)
                    for r in c.execute(
                        """SELECT title, artist, source, COUNT(*) AS cnt
                           FROM song_requests
                           WHERE chat_id=? AND created_at>=?
                           GROUP BY LOWER(title), LOWER(artist)
                           ORDER BY cnt DESC, MAX(created_at) DESC
                           LIMIT 10""",
                        (chat_id, cutoff),
                    ).fetchall()
                ]
                artists = [
                    dict(r)
                    for r in c.execute(
                        """SELECT artist, COUNT(*) AS cnt
                           FROM song_requests
                           WHERE chat_id=? AND created_at>=? AND artist!=''
                           GROUP BY LOWER(artist)
                           ORDER BY cnt DESC
                           LIMIT 5""",
                        (chat_id, cutoff),
                    ).fetchall()
                ]
                users = [
                    dict(r)
                    for r in c.execute(
                        """SELECT user_id, MAX(user_name) AS user_name, COUNT(*) AS cnt
                           FROM song_requests
                           WHERE chat_id=? AND created_at>=?
                           GROUP BY user_id
                           ORDER BY cnt DESC
                           LIMIT 5""",
                        (chat_id, cutoff),
                    ).fetchall()
                ]
            else:
                total = int(
                    c.execute(
                        "SELECT COUNT(*) FROM song_requests WHERE created_at>=?",
                        (cutoff,),
                    ).fetchone()[0]
                )
                songs = [
                    dict(r)
                    for r in c.execute(
                        """SELECT title, artist, source, COUNT(*) AS cnt
                           FROM song_requests
                           WHERE created_at>=?
                           GROUP BY LOWER(title), LOWER(artist)
                           ORDER BY cnt DESC, MAX(created_at) DESC
                           LIMIT 10""",
                        (cutoff,),
                    ).fetchall()
                ]
                artists = [
                    dict(r)
                    for r in c.execute(
                        """SELECT artist, COUNT(*) AS cnt
                           FROM song_requests
                           WHERE created_at>=? AND artist!=''
                           GROUP BY LOWER(artist)
                           ORDER BY cnt DESC
                           LIMIT 5""",
                        (cutoff,),
                    ).fetchall()
                ]
                users = [
                    dict(r)
                    for r in c.execute(
                        """SELECT user_id, MAX(user_name) AS user_name, COUNT(*) AS cnt
                           FROM song_requests
                           WHERE created_at>=?
                           GROUP BY user_id
                           ORDER BY cnt DESC
                           LIMIT 5""",
                        (cutoff,),
                    ).fetchall()
                ]
        return {"total": total, "days": days, "songs": songs, "artists": artists, "users": users}

    # ── User Bones Account & Ledger (Global Unified Wallet) ──
    def get_user_bones(self, chat_id: int, user_id: int) -> dict:
        uid = int(user_id)
        with self.connect() as c:
            row = c.execute(
                "SELECT * FROM user_bones WHERE chat_id=0 AND user_id=?",
                (uid,),
            ).fetchone()
            if row:
                d = dict(row)
                d["chat_id"] = 0
                return d
        return {
            "chat_id": 0,
            "user_id": uid,
            "user_name": "",
            "username": "",
            "bones": 0,
            "streak": 0,
            "total_checkins": 0,
            "last_checkin_day": "",
            "guess_wins": 0,
        }

    def list_all_user_bones(self, *, chat_id: int = 0, limit: int = 50) -> list[dict]:
        lim = max(1, min(200, int(limit)))
        cid = int(chat_id)
        with self.connect() as c:
            if cid < 0:
                rows = c.execute(
                    """SELECT * FROM user_bones ub
                       WHERE ub.chat_id=0 AND (
                           EXISTS (SELECT 1 FROM bone_ledger bl WHERE bl.chat_id=? AND bl.user_id=ub.user_id)
                           OR EXISTS (SELECT 1 FROM messages m WHERE m.chat_id=? AND m.user_id=ub.user_id AND m.is_bot=0)
                       )
                       ORDER BY ub.bones DESC, ub.updated_at DESC LIMIT ?""",
                    (cid, cid, lim),
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT * FROM user_bones WHERE chat_id=0 ORDER BY bones DESC, updated_at DESC LIMIT ?",
                    (lim,),
                ).fetchall()
            return [dict(r) for r in rows]

    def adjust_user_bones(
        self,
        *,
        chat_id: int,
        user_id: int,
        user_name: str,
        username: str = "",
        delta: int,
        reason: str = "",
        ref_id: str = "",
    ) -> dict:
        now = time.time()
        uid = int(user_id)
        cid = int(chat_id)
        with self.connect() as c:
            row = c.execute(
                "SELECT * FROM user_bones WHERE chat_id=0 AND user_id=?",
                (uid,),
            ).fetchone()
            cur_bones = int(row["bones"]) if row else 0
            new_bones = max(0, cur_bones + int(delta))
            actual_delta = new_bones - cur_bones
            streak = int(row["streak"]) if row else 0
            total_c = int(row["total_checkins"]) if row else 0
            last_day = str(row["last_checkin_day"] or "") if row else ""
            wins = int(row["guess_wins"]) if row else 0
            name = (user_name or (str(row["user_name"]) if row else "") or f"用户{uid}")[:80]
            uname = (username or (str(row["username"]) if row else ""))[:64]
            c.execute(
                """INSERT INTO user_bones(chat_id, user_id, user_name, username, bones, streak, total_checkins, last_checkin_day, guess_wins, updated_at)
                   VALUES(0,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(chat_id, user_id) DO UPDATE SET
                       user_name=CASE WHEN excluded.user_name!='' THEN excluded.user_name ELSE user_bones.user_name END,
                       username=CASE WHEN excluded.username!='' THEN excluded.username ELSE user_bones.username END,
                       bones=excluded.bones,
                       updated_at=excluded.updated_at""",
                (uid, name, uname, new_bones, streak, total_c, last_day, wins, now),
            )
            c.execute(
                """INSERT INTO bone_ledger(chat_id, user_id, user_name, delta, balance_after, reason, ref_id, created_at, day, source)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (cid, uid, name, actual_delta, new_bones, str(reason or "")[:160], str(ref_id or "")[:64], now, self.day_key(now), "admin"),
            )
            return {"bones": new_bones, "delta": actual_delta, "user_name": name}

    def list_bone_ledger(self, *, chat_id: int = 0, user_id: int = 0, limit: int = 40) -> list[dict]:
        lim = max(1, min(100, int(limit)))
        clauses, params = [], []
        if chat_id:
            clauses.append("chat_id=?"); params.append(int(chat_id))
        if user_id:
            clauses.append("user_id=?"); params.append(int(user_id))
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(lim)
        with self.connect() as c:
            return [
                dict(r)
                for r in c.execute(
                    f"SELECT * FROM bone_ledger {where} ORDER BY id DESC LIMIT ?",
                    params,
                ).fetchall()
            ]

    # ── Group Raffles ────────────────────────────────────────
    def create_raffle(
        self,
        *,
        chat_id: int,
        chat_title: str,
        thread_id: int | None,
        prize: str,
        winner_count: int = 1,
        entry_cost_bones: int = 0,
        require_checkin: bool = False,
        creator_id: int = 0,
        creator_name: str = "",
        duration_sec: int = 1800,
    ) -> dict:
        now = time.time()
        clean_prize = str(prize or "").strip()[:160]
        if not clean_prize:
            raise ValueError("奖品名称不能为空")
        wc = max(1, min(50, int(winner_count)))
        cost = max(0, min(100000, int(entry_cost_bones)))
        dur = max(60, min(14 * 86400, int(duration_sec)))
        ends_at = now + dur
        with self.connect() as c:
            cur = c.execute(
                """INSERT INTO raffles(
                       chat_id, chat_title, message_id, thread_id, prize, winner_count,
                       entry_cost_bones, require_checkin, creator_id, creator_name,
                       ends_at, status, winners_json, created_at, drawn_at
                   ) VALUES(?,?,0,?,?,?,?,?,?,?,?,'open','[]',?,0)""",
                (
                    int(chat_id), str(chat_title or "")[:120], thread_id, clean_prize, wc,
                    cost, int(bool(require_checkin)), int(creator_id), str(creator_name or "")[:80],
                    ends_at, now,
                ),
            )
            rid = int(cur.lastrowid)
        return self.get_raffle(rid) or {}

    def set_raffle_message_id(self, raffle_id: int, message_id: int) -> None:
        with self.connect() as c:
            c.execute("UPDATE raffles SET message_id=? WHERE id=?", (int(message_id), int(raffle_id)))

    def get_raffle(self, raffle_id: int) -> dict | None:
        with self.connect() as c:
            row = c.execute("SELECT * FROM raffles WHERE id=?", (int(raffle_id),)).fetchone()
            if not row:
                return None
            d = dict(row)
            d["require_checkin"] = bool(d.get("require_checkin"))
            try:
                d["winners"] = json.loads(d.get("winners_json") or "[]")
            except Exception:
                d["winners"] = []
            d["entry_count"] = int(
                c.execute("SELECT COUNT(*) FROM raffle_entries WHERE raffle_id=?", (int(raffle_id),)).fetchone()[0]
            )
            return d

    def list_raffles(self, *, chat_id: int = 0, status: str = "all", limit: int = 40) -> list[dict]:
        lim = max(1, min(100, int(limit)))
        clauses, params = [], []
        if chat_id:
            clauses.append("r.chat_id=?"); params.append(int(chat_id))
        if status and status != "all":
            clauses.append("r.status=?"); params.append(status)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(lim)
        with self.connect() as c:
            rows = c.execute(
                f"""SELECT r.*,
                           (SELECT COUNT(*) FROM raffle_entries e WHERE e.raffle_id = r.id) AS entry_count
                    FROM raffles r {where}
                    ORDER BY r.id DESC LIMIT ?""",
                params,
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["require_checkin"] = bool(d.get("require_checkin"))
                try:
                    d["winners"] = json.loads(d.get("winners_json") or "[]")
                except Exception:
                    d["winners"] = []
                out.append(d)
            return out

    def list_due_raffles(self, now: float | None = None) -> list[dict]:
        ts = now if now is not None else time.time()
        with self.connect() as c:
            ids = [
                int(r["id"])
                for r in c.execute(
                    "SELECT id FROM raffles WHERE status='open' AND ends_at <= ? ORDER BY ends_at ASC LIMIT 20",
                    (ts,),
                ).fetchall()
            ]
        return [x for rid in ids if (x := self.get_raffle(rid))]

    def join_raffle(
        self,
        *,
        raffle_id: int,
        user_id: int,
        user_name: str,
        username: str = "",
    ) -> tuple[bool, str, dict | None]:
        now = time.time()
        with self.connect() as c:
            r = c.execute("SELECT * FROM raffles WHERE id=?", (int(raffle_id),)).fetchone()
            if not r:
                return False, "该抽奖不存在", None
            if r["status"] != "open":
                return False, "该抽奖已经结束啦", None
            if float(r["ends_at"]) <= now:
                return False, "该抽奖已到开奖时间，请等待开奖公示", None
            dup = c.execute(
                "SELECT id FROM raffle_entries WHERE raffle_id=? AND user_id=?",
                (int(raffle_id), int(user_id)),
            ).fetchone()
            if dup:
                return False, "你已经报名参加这次抽奖啦，耐心等开奖～", None

            chat_id = int(r["chat_id"])
            req_checkin = bool(r["require_checkin"])
            cost = max(0, int(r["entry_cost_bones"] or 0))
            ub = c.execute(
                "SELECT * FROM user_bones WHERE chat_id=0 AND user_id=?",
                (int(user_id),),
            ).fetchone()
            if req_checkin and (not ub or int(ub["total_checkins"] or 0) <= 0):
                return False, "本场抽奖要求先在群里发送 /ccsign 签到至少 1 次才能参加哦～", None
            if cost > 0:
                cur_bones = int(ub["bones"]) if ub else 0
                if cur_bones < cost:
                    return False, f"骨头不足：本场报名需 {cost} 根骨头，你当前有 {cur_bones} 根（发 /ccsign 可领骨头）", None
                new_bones = cur_bones - cost
                c.execute(
                    "UPDATE user_bones SET bones=?, user_name=?, username=?, updated_at=? WHERE chat_id=0 AND user_id=?",
                    (new_bones, user_name[:80], username[:64], now, int(user_id)),
                )
                c.execute(
                    """INSERT INTO bone_ledger(chat_id, user_id, user_name, delta, balance_after, reason, ref_id, created_at, day, source)
                       VALUES(?,?,?,?,?,?,?,?,?,?)""",
                    (chat_id, int(user_id), user_name[:80], -cost, new_bones, f"抽奖报名：{r['prize'][:60]}", f"raffle:{raffle_id}", now, self.day_key(now), "raffle"),
                )
            c.execute(
                """INSERT INTO raffle_entries(raffle_id, user_id, user_name, username, cost_paid, joined_at)
                   VALUES(?,?,?,?,?,?)""",
                (int(raffle_id), int(user_id), user_name[:80], username[:64], cost, now),
            )
            cnt = int(c.execute("SELECT COUNT(*) FROM raffle_entries WHERE raffle_id=?", (int(raffle_id),)).fetchone()[0])
            d = dict(r)
            d["entry_count"] = cnt
            d["require_checkin"] = req_checkin
            return True, (f"报名成功（已消耗 {cost} 根骨头）！祝好运 🍀" if cost > 0 else "报名成功！祝你好运 🍀"), d

    def draw_raffle(self, raffle_id: int) -> tuple[bool, str, dict | None]:
        import random
        now = time.time()
        with self.connect() as c:
            r = c.execute("SELECT * FROM raffles WHERE id=?", (int(raffle_id),)).fetchone()
            if not r:
                return False, "抽奖不存在", None
            if r["status"] != "open":
                return False, "该抽奖已经开奖或已取消", None
            entries = [
                dict(e)
                for e in c.execute(
                    "SELECT user_id, user_name, username, joined_at FROM raffle_entries WHERE raffle_id=? ORDER BY id ASC",
                    (int(raffle_id),),
                ).fetchall()
            ]
            wc = max(1, int(r["winner_count"] or 1))
            if len(entries) <= wc:
                winners = entries
            else:
                winners = random.sample(entries, wc)
            c.execute(
                "UPDATE raffles SET status='drawn', winners_json=?, drawn_at=? WHERE id=?",
                (json.dumps(winners, ensure_ascii=False), now, int(raffle_id)),
            )
            d = dict(r)
            d["status"] = "drawn"
            d["winners"] = winners
            d["entry_count"] = len(entries)
            d["drawn_at"] = now
            d["require_checkin"] = bool(d.get("require_checkin"))
            return True, "ok", d

    def cancel_raffle(self, raffle_id: int) -> tuple[bool, str, dict | None]:
        now = time.time()
        with self.connect() as c:
            r = c.execute("SELECT * FROM raffles WHERE id=?", (int(raffle_id),)).fetchone()
            if not r:
                return False, "抽奖不存在", None
            if r["status"] != "open":
                return False, "仅进行中的抽奖可以取消", None
            chat_id = int(r["chat_id"])
            entries = c.execute(
                "SELECT user_id, user_name, cost_paid FROM raffle_entries WHERE raffle_id=?",
                (int(raffle_id),),
            ).fetchall()
            refunded = 0
            for e in entries:
                paid = int(e["cost_paid"] or 0)
                if paid > 0:
                    ub = c.execute(
                        "SELECT bones FROM user_bones WHERE chat_id=0 AND user_id=?",
                        (int(e["user_id"]),),
                    ).fetchone()
                    new_b = (int(ub["bones"]) if ub else 0) + paid
                    if ub:
                        c.execute(
                            "UPDATE user_bones SET bones=?, updated_at=? WHERE chat_id=0 AND user_id=?",
                            (new_b, now, int(e["user_id"])),
                        )
                    else:
                        c.execute(
                            """INSERT INTO user_bones(chat_id, user_id, user_name, username, bones, streak, total_checkins, last_checkin_day, guess_wins, updated_at)
                               VALUES(0,?,?,?,?,0,0,'',0,?)""",
                            (int(e["user_id"]), str(e["user_name"])[:80], "", new_b, now),
                        )
                    c.execute(
                        """INSERT INTO bone_ledger(chat_id, user_id, user_name, delta, balance_after, reason, ref_id, created_at, day, source)
                           VALUES(?,?,?,?,?,?,?,?,?,?)""",
                        (chat_id, int(e["user_id"]), str(e["user_name"])[:80], paid, new_b, f"抽奖取消退款：{r['prize'][:60]}", f"raffle:{raffle_id}", now, self.day_key(now), "refund"),
                    )
                    refunded += 1
            c.execute("UPDATE raffles SET status='cancelled', drawn_at=? WHERE id=?", (now, int(raffle_id)))
            d = dict(r)
            d["status"] = "cancelled"
            d["entry_count"] = len(entries)
            d["refunded_users"] = refunded
            return True, "ok", d

    # ── Bone Shop (骨头兑换奖品) ─────────────────────────────
    def list_shop_items(self, *, chat_id: int = 0, enabled_only: bool = False, is_official: bool = True) -> list[dict]:
        clauses, params = [], []
        if chat_id:
            clauses.append("(i.chat_id=0 OR i.chat_id=?)")
            params.append(int(chat_id))
            if int(chat_id) < 0 and not is_official:
                clauses.append("1=1")
        if enabled_only:
            clauses.append("i.enabled=1")
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self.connect() as c:
            rows = c.execute(
                f"""SELECT i.*,
                           (SELECT COUNT(*) FROM bone_shop_codes sc WHERE sc.item_id=i.id AND sc.status='available') AS available_codes,
                           (SELECT COUNT(*) FROM bone_redemptions br WHERE br.item_id=i.id AND br.status!='cancelled') AS redeemed_count
                    FROM bone_shop_items i {where}
                    ORDER BY i.sort_order ASC, i.cost_bones ASC, i.id ASC""",
                params,
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["enabled"] = bool(d.get("enabled"))
                d["effective_stock"] = int(d["available_codes"]) if d["delivery_type"] == "auto_code" else int(d["stock"])
                out.append(d)
            return out

    def get_shop_item(self, item_id: int) -> dict | None:
        with self.connect() as c:
            r = c.execute(
                """SELECT i.*,
                          (SELECT COUNT(*) FROM bone_shop_codes sc WHERE sc.item_id=i.id AND sc.status='available') AS available_codes,
                          (SELECT COUNT(*) FROM bone_redemptions br WHERE br.item_id=i.id AND br.status!='cancelled') AS redeemed_count
                   FROM bone_shop_items i WHERE i.id=?""",
                (int(item_id),),
            ).fetchone()
            if not r:
                return None
            d = dict(r)
            d["enabled"] = bool(d.get("enabled"))
            d["effective_stock"] = int(d["available_codes"]) if d["delivery_type"] == "auto_code" else int(d["stock"])
            return d

    def upsert_shop_item(self, data: dict) -> dict:
        now = time.time()
        iid = int(data.get("id") or 0)
        chat_id = int(data.get("chat_id") or 0)
        name = str(data.get("name") or "").strip()[:80]
        if not name:
            raise ValueError("奖品名称不能为空")
        description = str(data.get("description") or "").strip()[:240]
        cost_bones = max(1, min(1000000, int(data.get("cost_bones", 50))))
        stock = max(-1, min(100000, int(data.get("stock", -1))))
        per_user_limit = max(0, min(1000, int(data.get("per_user_limit", 0))))
        delivery_type = str(data.get("delivery_type") or "manual").strip().lower()
        if delivery_type not in {"manual", "auto_code", "perk"}:
            delivery_type = "manual"
        pool_kind = str(data.get("pool_kind") or "").strip().lower()
        pool_kind = ""
        pool_zone = str(data.get("pool_zone") if data.get("pool_zone") is not None else "lottery").strip().lower()
        if pool_zone not in {"", "general", "lottery"}:
            pool_zone = "lottery"
        pool_batch = str(data.get("pool_batch") or "").strip()[:120]
        enabled = int(bool(data.get("enabled", True)))
        sort_order = max(0, min(9999, int(data.get("sort_order", 100))))
        with self.connect() as c:
            if iid > 0:
                c.execute(
                    """UPDATE bone_shop_items
                       SET chat_id=?, name=?, description=?, cost_bones=?, stock=?, per_user_limit=?,
                           delivery_type=?, pool_kind=?, pool_zone=?, pool_batch=?, enabled=?, sort_order=?, updated_at=?
                       WHERE id=?""",
                    (chat_id, name, description, cost_bones, stock, per_user_limit, delivery_type, pool_kind, pool_zone, pool_batch, enabled, sort_order, now, iid),
                )
            else:
                cur = c.execute(
                    """INSERT INTO bone_shop_items(
                           chat_id, name, description, cost_bones, stock, per_user_limit,
                           delivery_type, pool_kind, pool_zone, pool_batch, enabled, sort_order, created_at, updated_at
                       ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (chat_id, name, description, cost_bones, stock, per_user_limit, delivery_type, pool_kind, pool_zone, pool_batch, enabled, sort_order, now, now),
                )
                iid = int(cur.lastrowid)
        return self.get_shop_item(iid) or {}

    def delete_shop_item(self, item_id: int) -> bool:
        with self.connect() as c:
            c.execute("DELETE FROM bone_shop_codes WHERE item_id=? AND status='available'", (int(item_id),))
            return c.execute("DELETE FROM bone_shop_items WHERE id=?", (int(item_id),)).rowcount > 0

    def add_shop_codes(self, item_id: int, codes: list[str]) -> int:
        now = time.time()
        cleaned = []
        seen = set()
        for raw in codes:
            s = str(raw or "").strip()[:200]
            if s and s not in seen:
                seen.add(s)
                cleaned.append(s)
        if not cleaned:
            return 0
        with self.connect() as c:
            existing = {
                str(r["code"])
                for r in c.execute("SELECT code FROM bone_shop_codes WHERE item_id=?", (int(item_id),)).fetchall()
            }
            added = 0
            for code in cleaned:
                if code in existing:
                    continue
                c.execute(
                    "INSERT INTO bone_shop_codes(item_id, code, status, created_at) VALUES(?,?,'available',?)",
                    (int(item_id), code, now),
                )
                added += 1
            return added

    def list_shop_codes(self, item_id: int, *, status: str = "all", limit: int = 100) -> list[dict]:
        lim = max(1, min(300, int(limit)))
        with self.connect() as c:
            if status and status != "all":
                rows = c.execute(
                    "SELECT * FROM bone_shop_codes WHERE item_id=? AND status=? ORDER BY id DESC LIMIT ?",
                    (int(item_id), status, lim),
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT * FROM bone_shop_codes WHERE item_id=? ORDER BY status ASC, id DESC LIMIT ?",
                    (int(item_id), lim),
                ).fetchall()
            return [dict(r) for r in rows]

    def delete_shop_code(self, code_id: int) -> bool:
        with self.connect() as c:
            return c.execute("DELETE FROM bone_shop_codes WHERE id=? AND status='available'", (int(code_id),)).rowcount > 0

    def redeem_shop_item(
        self,
        *,
        item_id: int,
        chat_id: int,
        chat_title: str,
        user_id: int,
        user_name: str,
        username: str = "",
        pool_claim_fn=None,
    ) -> tuple[bool, str, dict | None]:
        """原子事务兑换：校验上下架/库存/限购/余额 → 扣骨头 → 占卡密/直连主卡池领卡 → 写流水与订单（主卡池失败自动原子回滚退骨头）。"""
        import secrets as _secrets
        now = time.time()
        pool_spec: dict | None = None
        order_id = 0
        order: dict | None = None
        with self.connect() as c:
            item = c.execute("SELECT * FROM bone_shop_items WHERE id=?", (int(item_id),)).fetchone()
            if not item or not bool(item["enabled"]):
                return False, "该奖品已下架或不存在", None
            item_chat = int(item["chat_id"] or 0)
            if item_chat and item_chat != int(chat_id):
                return False, "该奖品仅限指定群聊兑换哦", None
            cost = int(item["cost_bones"])
            dtype = str(item["delivery_type"] or "manual")
            stock = int(item["stock"])
            per_limit = int(item["per_user_limit"] or 0)

            if per_limit > 0:
                used = int(
                    c.execute(
                        "SELECT COUNT(*) FROM bone_redemptions WHERE item_id=? AND user_id=? AND status!='cancelled'",
                        (int(item_id), int(user_id)),
                    ).fetchone()[0]
                )
                if used >= per_limit:
                    return False, f"你已经达到该奖品的每人限兑上限（{per_limit} 次）啦", None

            code_row = None
            if dtype == "auto_code":
                code_row = c.execute(
                    "SELECT id, code FROM bone_shop_codes WHERE item_id=? AND status='available' ORDER BY id ASC LIMIT 1",
                    (int(item_id),),
                ).fetchone()
                if not code_row:
                    return False, "手慢了一步～该奖品的自动兑换码库存已被兑完，等主人补货吧！", None
            elif stock == 0:
                return False, "手慢了一步～该奖品库存已被兑完啦！", None

            ub = c.execute(
                "SELECT * FROM user_bones WHERE chat_id=0 AND user_id=?",
                (int(user_id),),
            ).fetchone()
            cur_bones = int(ub["bones"]) if ub else 0
            if cur_bones < cost:
                return False, f"骨头余额不足：需要 {cost} 根骨头，你当前有 {cur_bones} 根（每天 /ccsign 签到或玩海龟汤可赚骨头～）", None

            new_bones = cur_bones - cost
            c.execute(
                "UPDATE user_bones SET bones=?, user_name=?, username=?, updated_at=? WHERE chat_id=0 AND user_id=?",
                (new_bones, user_name[:80], username[:64], now, int(user_id)),
            )
            if dtype != "auto_code" and stock > 0:
                c.execute(
                    "UPDATE bone_shop_items SET stock=stock-1, updated_at=? WHERE id=? AND stock > 0",
                    (now, int(item_id)),
                )

            order_no = f"BN-{datetime.fromtimestamp(now, self.tz).strftime('%m%d')}-{_secrets.token_hex(3).upper()}"
            delivered_code = str(code_row["code"]) if code_row else ""
            status = "fulfilled" if dtype in {"auto_code", "perk"} else "pending"
            note = "自动发码" if dtype == "auto_code" else ("自动生效权益" if dtype == "perk" else "")
            cur = c.execute(
                """INSERT INTO bone_redemptions(
                       order_no, item_id, item_name, chat_id, chat_title, user_id, user_name, username,
                       cost_bones, delivery_type, status, delivered_code, note, dm_delivered, created_at, updated_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?)""",
                (
                    order_no, int(item_id), str(item["name"])[:80], int(chat_id), str(chat_title or "")[:120],
                    int(user_id), user_name[:80], username[:64], cost, dtype, status, delivered_code, note, now, now,
                ),
            )
            order_id = int(cur.lastrowid)
            if code_row:
                c.execute(
                    "UPDATE bone_shop_codes SET status='claimed', claimed_by_user_id=?, claimed_order_id=?, claimed_at=? WHERE id=?",
                    (int(user_id), order_id, now, int(code_row["id"])),
                )
            c.execute(
                """INSERT INTO bone_ledger(chat_id, user_id, user_name, delta, balance_after, reason, ref_id, created_at, day, source)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (int(chat_id), int(user_id), user_name[:80], -cost, new_bones, f"兑换奖品：{item['name'][:60]}", order_no, now, self.day_key(now), "redeem"),
            )
            order = dict(c.execute("SELECT * FROM bone_redemptions WHERE id=?", (order_id,)).fetchone())
            order["balance_after"] = new_bones


        return True, "兑换成功", order

    def mark_redemption_dm_delivered(self, order_id: int, delivered: bool = True) -> None:
        with self.connect() as c:
            c.execute(
                "UPDATE bone_redemptions SET dm_delivered=?, updated_at=? WHERE id=?",
                (int(bool(delivered)), time.time(), int(order_id)),
            )

    def get_redemption(self, order_id: int) -> dict | None:
        with self.connect() as c:
            r = c.execute("SELECT * FROM bone_redemptions WHERE id=?", (int(order_id),)).fetchone()
            return dict(r) if r else None

    def list_redemptions(self, *, user_id: int = 0, status: str = "all", limit: int = 40) -> list[dict]:
        lim = max(1, min(150, int(limit)))
        clauses, params = [], []
        if user_id:
            clauses.append("user_id=?"); params.append(int(user_id))
        if status and status != "all":
            clauses.append("status=?"); params.append(status)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(lim)
        with self.connect() as c:
            return [
                dict(r)
                for r in c.execute(
                    f"SELECT * FROM bone_redemptions {where} ORDER BY id DESC LIMIT ?",
                    params,
                ).fetchall()
            ]

    def fulfill_redemption(self, order_id: int, *, note: str = "", delivered_code: str = "") -> tuple[bool, str, dict | None]:
        now = time.time()
        with self.connect() as c:
            r = c.execute("SELECT * FROM bone_redemptions WHERE id=?", (int(order_id),)).fetchone()
            if not r:
                return False, "订单不存在", None
            if r["status"] == "cancelled":
                return False, "已退款取消的订单不能核销", None
            new_note = str(note or r["note"] or "已人工核销发放").strip()[:240]
            new_code = str(delivered_code or r["delivered_code"] or "").strip()[:200]
            c.execute(
                "UPDATE bone_redemptions SET status='fulfilled', note=?, delivered_code=?, updated_at=? WHERE id=?",
                (new_note, new_code, now, int(order_id)),
            )
            return True, "ok", dict(c.execute("SELECT * FROM bone_redemptions WHERE id=?", (int(order_id),)).fetchone())

    def cancel_redemption(self, order_id: int, *, note: str = "管理员取消并退还骨头") -> tuple[bool, str, dict | None]:
        now = time.time()
        with self.connect() as c:
            r = c.execute("SELECT * FROM bone_redemptions WHERE id=?", (int(order_id),)).fetchone()
            if not r:
                return False, "订单不存在", None
            if r["status"] == "cancelled":
                return False, "该订单已经退款取消过了", None
            chat_id = int(r["chat_id"])
            user_id = int(r["user_id"])
            cost = int(r["cost_bones"])
            ub = c.execute(
                "SELECT bones FROM user_bones WHERE chat_id=0 AND user_id=?",
                (user_id,),
            ).fetchone()
            new_bones = (int(ub["bones"]) if ub else 0) + cost
            if ub:
                c.execute(
                    "UPDATE user_bones SET bones=?, updated_at=? WHERE chat_id=0 AND user_id=?",
                    (new_bones, now, user_id),
                )
            else:
                c.execute(
                    """INSERT INTO user_bones(chat_id, user_id, user_name, username, bones, streak, total_checkins, last_checkin_day, guess_wins, updated_at)
                       VALUES(0,?,?,?,?,0,0,'',0,?)""",
                    (user_id, str(r["user_name"])[:80], str(r["username"])[:64], new_bones, now),
                )
            # 退还库存或释放未送达的卡密
            item = c.execute("SELECT id, stock, delivery_type FROM bone_shop_items WHERE id=?", (int(r["item_id"]),)).fetchone()
            if item and str(item["delivery_type"]) != "auto_code" and int(item["stock"]) >= 0:
                c.execute("UPDATE bone_shop_items SET stock=stock+1, updated_at=? WHERE id=?", (now, int(item["id"])))
            if str(r["delivery_type"]) == "auto_code" and not bool(r["dm_delivered"]):
                c.execute(
                    "UPDATE bone_shop_codes SET status='available', claimed_by_user_id=0, claimed_order_id=0, claimed_at=0 WHERE claimed_order_id=?",
                    (int(order_id),),
                )
            c.execute(
                "UPDATE bone_redemptions SET status='cancelled', note=?, updated_at=? WHERE id=?",
                (str(note or "已退还骨头")[:240], now, int(order_id)),
            )
            c.execute(
                """INSERT INTO bone_ledger(chat_id, user_id, user_name, delta, balance_after, reason, ref_id, created_at, day, source)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (chat_id, user_id, str(r["user_name"])[:80], cost, new_bones, f"兑换退单：{r['item_name'][:60]}", str(r["order_no"]), now, self.day_key(now), "refund"),
            )
            order = dict(c.execute("SELECT * FROM bone_redemptions WHERE id=?", (int(order_id),)).fetchone())
            order["balance_after"] = new_bones
            return True, "ok", order

    def delete_redemption(self, order_id: int) -> tuple[bool, str]:
        """删除已发放或已取消的兑换订单记录（待发奖单需先核销或退单再删）。"""
        with self.connect() as c:
            row = c.execute("SELECT id, status FROM bone_redemptions WHERE id=?", (int(order_id),)).fetchone()
            if not row:
                return False, "订单不存在"
            if str(row["status"]) == "pending":
                return False, "待发奖订单请先「确认发奖」或「退单退骨头」后再删除"
            c.execute("DELETE FROM bone_redemptions WHERE id=?", (int(order_id),))
            return True, "ok"

    def delete_user_bones(self, chat_id: int, user_id: int) -> bool:
        """删除用户的全局骨头账户（同时记入审计流水）。"""
        now = time.time()
        uid = int(user_id)
        with self.connect() as c:
            row = c.execute(
                "SELECT bones, user_name FROM user_bones WHERE chat_id=0 AND user_id=?",
                (uid,),
            ).fetchone()
            if not row:
                return False
            prev_bones = int(row["bones"] or 0)
            uname = str(row["user_name"] or f"UID {uid}")[:80]
            c.execute("DELETE FROM user_bones WHERE user_id=?", (uid,))
            if prev_bones != 0:
                c.execute(
                    """INSERT INTO bone_ledger(chat_id, user_id, user_name, delta, balance_after, reason, ref_id, created_at, day, source)
                       VALUES(?,?,?,?,?,?,?,?,?,?)""",
                    (int(chat_id), uid, uname, -prev_bones, 0, "管理员删除并清零骨头账户", "admin_delete", now, self.day_key(now), "admin"),
                )
            return True

    def resolve_chat_member(self, chat_id: int, query: str) -> dict[str, Any] | None:
        """按 UID / @username / 昵称 / 已学花名精准解析本群成员，返回 {user_id, user_name, username}。"""
        q = str(query or "").strip()
        if not q:
            return None
        cid = int(chat_id)
        sys_uids = (0, 777000, 1087968824, 136817688)
        with self.connect() as c:
            if q.isdigit():
                uid = int(q)
                if uid in sys_uids:
                    return None
                r = c.execute(
                    "SELECT user_id, user_name, username FROM user_bones WHERE chat_id=0 AND user_id=? LIMIT 1",
                    (uid,),
                ).fetchone()
                if not r:
                    r = c.execute(
                        "SELECT user_id, user_name, username FROM messages WHERE chat_id=? AND user_id=? AND is_bot=0 ORDER BY id DESC LIMIT 1",
                        (cid, uid),
                    ).fetchone()
                if not r:
                    r = c.execute(
                        "SELECT user_id, user_name, username FROM messages WHERE user_id=? AND is_bot=0 ORDER BY id DESC LIMIT 1",
                        (uid,),
                    ).fetchone()
                if r:
                    return {"user_id": int(r["user_id"]), "user_name": str(r["user_name"] or uid), "username": str(r["username"] or "")}
                return {"user_id": uid, "user_name": f"用户 {uid}", "username": ""}

            uname_clean = q.lstrip("@").strip().lower()
            if q.startswith("@") or re.fullmatch(r"[a-zA-Z0-9_]{4,32}", uname_clean):
                for sql, params in (
                    ("SELECT user_id, user_name, username FROM messages WHERE chat_id=? AND is_bot=0 AND lower(username)=? ORDER BY id DESC LIMIT 1", (cid, uname_clean)),
                    ("SELECT user_id, user_name, username FROM user_bones WHERE chat_id=0 AND lower(username)=? LIMIT 1", (uname_clean,)),
                    ("SELECT user_id, user_name, username FROM messages WHERE is_bot=0 AND lower(username)=? ORDER BY id DESC LIMIT 1", (uname_clean,)),
                ):
                    r = c.execute(sql, params).fetchone()
                    if r and int(r["user_id"]) not in sys_uids:
                        return {"user_id": int(r["user_id"]), "user_name": str(r["user_name"] or uname_clean), "username": str(r["username"] or "")}

            q_low = q.lower()
            for sql, params in (
                ("SELECT user_id, user_name, username FROM messages WHERE chat_id=? AND is_bot=0 AND lower(user_name)=? ORDER BY id DESC LIMIT 1", (cid, q_low)),
                ("SELECT user_id, user_name, username FROM user_bones WHERE chat_id=0 AND lower(user_name)=? ORDER BY updated_at DESC LIMIT 1", (q_low,)),
                ("SELECT user_id, user_name, username FROM messages WHERE chat_id=? AND is_bot=0 AND lower(user_name) LIKE ? ORDER BY id DESC LIMIT 1", (cid, f"%{q_low}%")),
                ("SELECT user_id, user_name, username FROM user_bones WHERE chat_id=0 AND lower(user_name) LIKE ? ORDER BY updated_at DESC LIMIT 1", (f"%{q_low}%",)),
            ):
                r = c.execute(sql, params).fetchone()
                if r and int(r["user_id"]) not in sys_uids:
                    return {"user_id": int(r["user_id"]), "user_name": str(r["user_name"] or q), "username": str(r["username"] or "")}

        pf = self.find_member_profile_by_name(q, chat_id=cid)
        if pf and int(pf.get("user_id") or 0) not in sys_uids:
            return {
                "user_id": int(pf["user_id"]),
                "user_name": str(pf.get("user_name") or q),
                "username": str(pf.get("username") or ""),
            }
        return None

    # ── Member Profiles & Silent Group Memories (默默学习与人物画像) ──
    def get_member_profile(self, chat_id: int, user_id: int) -> dict | None:
        with self.connect() as c:
            row = c.execute(
                "SELECT * FROM member_profiles WHERE chat_id=? AND user_id=?",
                (int(chat_id), int(user_id)),
            ).fetchone()
            if row:
                return dict(row)
            # 私聊或跨群时兜底取该用户最近一次已学画像（仅用于性格与说话风格感知）
            if int(chat_id) >= 0:
                row2 = c.execute(
                    "SELECT * FROM member_profiles WHERE user_id=? ORDER BY msg_count DESC, updated_at DESC LIMIT 1",
                    (int(user_id),),
                ).fetchone()
                return dict(row2) if row2 else None
            return None

    def list_member_profiles(self, chat_id: int | None = None, *, limit: int = 120) -> list[dict]:
        safe_lim = max(1, min(600, int(limit or 120)))
        with self.connect() as c:
            if chat_id is not None:
                rows = c.execute(
                    "SELECT * FROM member_profiles WHERE chat_id=? ORDER BY msg_count DESC, updated_at DESC LIMIT ?",
                    (int(chat_id), safe_lim),
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT * FROM member_profiles ORDER BY msg_count DESC, updated_at DESC LIMIT ?",
                    (safe_lim,),
                ).fetchall()
        return [dict(r) for r in rows]

    def count_member_profiles(self, chat_id: int | None = None) -> int:
        with self.connect() as c:
            if chat_id is not None:
                row = c.execute("SELECT COUNT(*) AS cnt FROM member_profiles WHERE chat_id=?", (int(chat_id),)).fetchone()
            else:
                row = c.execute("SELECT COUNT(*) AS cnt FROM member_profiles").fetchone()
        return int(row["cnt"] or 0) if row else 0

    def upsert_member_profile(
        self,
        *,
        chat_id: int,
        user_id: int,
        user_name: str = "",
        username: str = "",
        aliases: str | None = "",
        personality: str | None = "",
        speaking_style: str | None = "",
        interests: str | None = "",
        relation_notes: str | None = "",
        sample_quotes: str | None = "",
        evidence_notes: str | None = None,
        correction_notes: str | None = None,
        denied_aliases: str | None = None,
        expertise: str | None = None,
        catchphrases: str | None = None,
        social_bonds: str | None = None,
        impression_summary: str | None = None,
        memory_anchors: str | None = None,
        behavior_metrics_json: str | None = None,
        msg_count: int | None = None,
        last_msg_id: int | None = None,
        confidence: float = 0.72,
    ) -> dict:
        now = time.time()
        with self.connect() as c:
            old = c.execute(
                "SELECT * FROM member_profiles WHERE chat_id=? AND user_id=?",
                (int(chat_id), int(user_id)),
            ).fetchone()
            old_d = dict(old) if old else {}
            eff_name = (str(user_name or "").strip() or str(old_d.get("user_name") or ""))[:80]
            eff_uname = (str(username or "").strip() or str(old_d.get("username") or ""))[:64]
            eff_aliases = (str(aliases or "").strip() if aliases is not None else str(old_d.get("aliases") or ""))[:160]
            eff_pers = (str(personality or "").strip() if personality is not None else str(old_d.get("personality") or ""))[:320]
            eff_style = (str(speaking_style or "").strip() if speaking_style is not None else str(old_d.get("speaking_style") or ""))[:320]
            eff_int = (str(interests or "").strip() if interests is not None else str(old_d.get("interests") or ""))[:240]
            eff_rel = (str(relation_notes or "").strip() if relation_notes is not None else str(old_d.get("relation_notes") or ""))[:260]
            eff_quotes = (str(sample_quotes or "").strip() if sample_quotes is not None else str(old_d.get("sample_quotes") or ""))[:360]
            eff_evid = (str(evidence_notes or "").strip() if evidence_notes is not None else str(old_d.get("evidence_notes") or ""))[:400]
            eff_corr = (str(correction_notes or "").strip() if correction_notes is not None else str(old_d.get("correction_notes") or ""))[:400]
            eff_denied = (str(denied_aliases or "").strip() if denied_aliases is not None else str(old_d.get("denied_aliases") or ""))[:200]
            eff_exp = (str(expertise or "").strip() if expertise is not None else str(old_d.get("expertise") or ""))[:240]
            eff_catch = (str(catchphrases or "").strip() if catchphrases is not None else str(old_d.get("catchphrases") or ""))[:220]
            eff_bonds = (str(social_bonds or "").strip() if social_bonds is not None else str(old_d.get("social_bonds") or ""))[:240]
            eff_imp = (str(impression_summary or "").strip() if impression_summary is not None else str(old_d.get("impression_summary") or ""))[:120]
            eff_anchors = (str(memory_anchors or "").strip() if memory_anchors is not None else str(old_d.get("memory_anchors") or ""))[:600]
            eff_metrics = (str(behavior_metrics_json or "{}").strip() if behavior_metrics_json is not None else str(old_d.get("behavior_metrics_json") or "{}"))[:1200]
            eff_cnt = int(msg_count) if msg_count is not None else int(old_d.get("msg_count") or 0)
            eff_last = max(int(old_d.get("last_msg_id") or 0), int(last_msg_id or 0))
            eff_conf = max(0.1, min(1.0, float(confidence or old_d.get("confidence") or 0.7)))
            c.execute(
                """INSERT INTO member_profiles
                   (chat_id, user_id, user_name, username, aliases, personality, speaking_style, interests,
                    relation_notes, sample_quotes, evidence_notes, correction_notes, denied_aliases,
                    expertise, catchphrases, social_bonds, impression_summary, memory_anchors, behavior_metrics_json,
                    msg_count, last_msg_id, confidence, updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(chat_id, user_id) DO UPDATE SET
                    user_name=excluded.user_name,
                    username=excluded.username,
                    aliases=excluded.aliases,
                    personality=excluded.personality,
                    speaking_style=excluded.speaking_style,
                    interests=excluded.interests,
                    relation_notes=excluded.relation_notes,
                    sample_quotes=excluded.sample_quotes,
                    evidence_notes=excluded.evidence_notes,
                    correction_notes=excluded.correction_notes,
                    denied_aliases=excluded.denied_aliases,
                    expertise=excluded.expertise,
                    catchphrases=excluded.catchphrases,
                    social_bonds=excluded.social_bonds,
                    impression_summary=excluded.impression_summary,
                    memory_anchors=excluded.memory_anchors,
                    behavior_metrics_json=excluded.behavior_metrics_json,
                    msg_count=excluded.msg_count,
                    last_msg_id=excluded.last_msg_id,
                    confidence=excluded.confidence,
                    updated_at=excluded.updated_at""",
                (
                    int(chat_id), int(user_id), eff_name, eff_uname, eff_aliases, eff_pers,
                    eff_style, eff_int, eff_rel, eff_quotes, eff_evid, eff_corr, eff_denied,
                    eff_exp, eff_catch, eff_bonds, eff_imp, eff_anchors, eff_metrics,
                    eff_cnt, eff_last, eff_conf, now,
                ),
            )
            row = c.execute(
                "SELECT * FROM member_profiles WHERE chat_id=? AND user_id=?",
                (int(chat_id), int(user_id)),
            ).fetchone()
            return dict(row)

    def find_member_profile_by_name(self, name_or_alias: str, *, chat_id: int | None = None) -> dict | None:
        """按昵称、用户名或花名精准/模糊定位群友画像（群内仅查本群，私聊可查全群）。"""
        needle = " ".join(str(name_or_alias or "").strip().lstrip("@").split()).lower()
        if not needle:
            return None
        rows = self.list_member_profiles(chat_id=(int(chat_id) if (chat_id is not None and int(chat_id) < 0) else None), limit=200)
        # 1. 精确匹配昵称/username/花名
        for r in rows:
            uname = str(r.get("user_name") or "").strip().lower()
            handle = str(r.get("username") or "").strip().lower()
            aliases = [a.strip().lower() for a in str(r.get("aliases") or "").replace("，", "、").replace(",", "、").split("、") if a.strip()]
            if needle == uname or (handle and needle == handle) or needle in aliases:
                return r
        # 2. 包含匹配昵称/花名
        for r in rows:
            uname = str(r.get("user_name") or "").strip().lower()
            al_raw = str(r.get("aliases") or "").lower()
            if (len(needle) >= 2 and (needle in uname or needle in al_raw)) or (uname and len(uname) >= 2 and uname in needle):
                return r
        return None

    def fetch_member_evidence_messages(
        self,
        *,
        chat_id: int,
        user_id: int,
        keywords: list[str] | None = None,
        limit: int = 12,
    ) -> list[dict]:
        """回查某群友导致学习判断的真实原话（优先返回命中争议关键词的原话，再补最近实质发言）。"""
        cid = int(chat_id)
        uid = int(user_id)
        picked: list[dict] = []
        seen_mids: set[int] = set()
        with self.connect() as c:
            kws = [str(k or "").strip() for k in (keywords or []) if len(str(k or "").strip()) >= 2][:6]
            for kw in kws:
                like = f"%{kw}%"
                rows = c.execute(
                    """SELECT id, chat_id, message_id, user_id, user_name, text, reply_to_user, reply_to_text, created_at
                       FROM messages
                       WHERE chat_id=? AND is_bot=0 AND TRIM(text)!=''
                         AND (user_id=? OR text LIKE ?) AND text LIKE ?
                       ORDER BY id DESC LIMIT 4""",
                    (cid, uid, like, like),
                ).fetchall()
                for r in rows:
                    d = dict(r)
                    mid = int(d.get("message_id") or d.get("id") or 0)
                    if mid not in seen_mids:
                        seen_mids.add(mid)
                        picked.append(d)
            if len(picked) < limit:
                rows = c.execute(
                    """SELECT id, chat_id, message_id, user_id, user_name, text, reply_to_user, reply_to_text, created_at
                       FROM messages
                       WHERE chat_id=? AND user_id=? AND is_bot=0 AND LENGTH(TRIM(text))>=5
                       ORDER BY id DESC LIMIT ?""",
                    (cid, uid, max(limit, 16)),
                ).fetchall()
                for r in rows:
                    d = dict(r)
                    mid = int(d.get("message_id") or d.get("id") or 0)
                    if mid not in seen_mids:
                        seen_mids.add(mid)
                        picked.append(d)
                    if len(picked) >= limit:
                        break
        picked.sort(key=lambda x: float(x.get("created_at") or 0))
        return picked[-limit:]

    def fetch_member_stratified_messages(
        self,
        *,
        chat_id: int,
        user_id: int,
        max_msgs: int = 120,
        bot_aliases: tuple[str, ...] = (),
    ) -> tuple[list[dict], dict]:
        """跨全历史（早期/中期/近期）分层抽取某位群友的真实聊天发言，并精准计算客观量化行为指纹（零幻觉）。"""
        from collections import Counter
        cid = int(chat_id)
        uid = int(user_id)
        lim = max(20, min(200, int(max_msgs or 120)))
        aliases = tuple(bot_aliases or self.bot_aliases)
        bot_names_low = {a.lower() for a in aliases if a} | {"柴柴", "chaichai"}

        with self.connect() as c:
            rows = c.execute(
                """SELECT id, chat_id, message_id, user_id, user_name, username, text,
                          reply_to_id, reply_to_user, reply_to_text, day, created_at
                   FROM messages
                   WHERE chat_id=? AND user_id=? AND is_bot=0 AND TRIM(text)!=''
                   ORDER BY id DESC LIMIT 2000""",
                (cid, uid),
            ).fetchall()
            # 同时抓取别人回复/提及该群友的片段（最多 25 条），辅助精准验证花名与群友对 TA 的真实印象
            last_name = str(rows[0]["user_name"] or "") if rows else ""
            mention_rows = []
            if last_name and len(last_name.strip()) >= 2:
                mention_rows = c.execute(
                    """SELECT id, message_id, user_id, user_name, text, reply_to_user, created_at
                       FROM messages
                       WHERE chat_id=? AND user_id!=? AND is_bot=0
                         AND (reply_to_user=? OR text LIKE ?)
                       ORDER BY id DESC LIMIT 25""",
                    (cid, uid, last_name, f"%{last_name}%"),
                ).fetchall()

        all_msgs = [dict(r) for r in reversed(rows)]
        if not all_msgs:
            return [], {}

        # 过滤纯媒体占位、指令及专门调教/使唤机器人的功能句（防止把主人测试命令当成性格口头禅！）
        valid_msgs: list[dict] = []
        lengths: list[int] = []
        days_set: set[str] = set()
        hour_buckets = Counter()
        partner_cnt = Counter()
        phrase_cnt = Counter()
        emoji_cnt = Counter()
        reply_n = 0
        q_n = 0
        excl_n = 0
        latest_uname = ""
        latest_handle = ""

        _CMD_TO_BOT_RE = re.compile(
            r"^(?:@?[a-zA-Z0-9_]*chaichai[a-zA-Z0-9_]*|柴柴|小柴)[\s,，:：]*"
            r"(?:换|切|给|取消|收回|开通|帮我监视|别监视|学个|忘掉|深度蒸馏|学习情况|重新|查一下|看看|爬楼|损他)",
            re.I,
        )
        _WATER_STOP = frozenset({
            "好", "好的", "嗯", "嗯嗯", "哦", "哦哦", "啊", "哈哈", "哈哈哈", "哈哈哈哈", "ok", "yes", "no",
            "收到", "谢谢", "感谢", "来了", "早", "早安", "晚安", "可以", "确实", "行", "行吧", "不是",
            "是的", "对", "对的", "没有", "不知道", "没事", "加油", "牛", "666", "+1", "1", "？", "?",
        })
        _EMOJI_FIND_RE = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")

        for m in all_msgs:
            if m.get("user_name"):
                latest_uname = str(m["user_name"]).strip()[:64]
            if m.get("username"):
                latest_handle = str(m["username"]).strip()[:64]
            txt = " ".join(str(m.get("text") or "").split()).strip()
            if not txt or txt in _MEDIA_PLACEHOLDERS:
                continue
            if txt.startswith("/") or is_command_message(txt, bot_aliases=aliases):
                continue
            if _CMD_TO_BOT_RE.match(txt):
                continue
            if re.fullmatch(r"https?://\S+", txt):
                continue

            valid_msgs.append(m)
            lengths.append(len(txt))
            if m.get("day"):
                days_set.add(str(m["day"]))
            try:
                h = datetime.fromtimestamp(float(m.get("created_at") or 0), self.tz).hour
            except Exception:
                h = 12
            if 0 <= h <= 5:
                hour_buckets["深夜夜猫党(00-05)"] += 1
            elif 6 <= h <= 11:
                hour_buckets["早起上午党(06-11)"] += 1
            elif 12 <= h <= 17:
                hour_buckets["午后摸鱼党(12-17)"] += 1
            else:
                hour_buckets["晚间黄金党(18-23)"] += 1

            r_user = str(m.get("reply_to_user") or "").strip()
            if r_user or int(m.get("reply_to_id") or 0) > 0:
                reply_n += 1
                if r_user and r_user.lower() not in bot_names_low and r_user != latest_uname:
                    partner_cnt[r_user[:20]] += 1
            if "?" in txt or "？" in txt or any(k in txt for k in ("怎么", "为啥", "为什么", "啥意思", "真的假的")):
                q_n += 1
            if "!" in txt or "！" in txt:
                excl_n += 1
            for em in _EMOJI_FIND_RE.findall(txt)[:3]:
                emoji_cnt[em] += 1

            # 统计真实重复出现的短句/口头禅候选（2–8 字，排除包含柴柴、URL、数字/版本号、@提及/#标签、纯英文技术缩写与水词）
            low_t = txt.lower()
            _ASCII_SLANG_ALLOW = frozenset({"qs", "nb", "yyds", "xswl", "tql", "bd", "wtf", "omg", "bruh", "gg", "emo", "rip"})
            if not any(bn in low_t for bn in bot_names_low) and "http" not in low_t:
                segs = [s.strip(" ，,。!！?？~～.…\"'「」") for s in re.split(r"[，,。!！?？；;\s]+", txt) if s.strip()]
                for seg in segs:
                    sl = seg.lower()
                    if not (2 <= len(seg) <= 8) or sl in _WATER_STOP:
                        continue
                    if seg.startswith(("@", "#")) or re.fullmatch(r"[\d.\-+:_/%]+", seg):
                        continue
                    # 纯 ASCII 词默认是技术缩写/产品名/随机券码，只保留公认网络口癖
                    if seg.isascii() and sl not in _ASCII_SLANG_ALLOW:
                        continue
                    phrase_cnt[seg] += 1

        if not valid_msgs:
            return [], {}

        total_n = len(valid_msgs)
        avg_len = round(sum(lengths) / max(1, total_n), 1)
        if avg_len <= 10.5:
            len_style = "极简短句派"
        elif avg_len <= 24.0:
            len_style = "利落口语派"
        else:
            len_style = "详述表达派"
        peak_period = hour_buckets.most_common(1)[0][0] if hour_buckets else "全天随机"
        top_partners = [{"name": nm, "count": cnt} for nm, cnt in partner_cnt.most_common(4) if cnt >= 2]
        real_catchphrases = [
            {"phrase": ph, "count": cnt}
            for ph, cnt in phrase_cnt.most_common(12)
            if cnt >= 3
        ][:8]
        top_emojis = [em for em, cnt in emoji_cnt.most_common(4) if cnt >= 3]

        # 跨早期/中期/近期三段均匀分层抽样（优先保留有信息量的实质发言 + 少量带回复链的互动句）
        if len(valid_msgs) <= lim:
            sampled = valid_msgs
        else:
            n = len(valid_msgs)
            thirds = [valid_msgs[: n // 3], valid_msgs[n // 3 : (2 * n) // 3], valid_msgs[(2 * n) // 3 :]]
            per = max(10, lim // 3)
            sampled = []
            for seg_msgs in thirds:
                if len(seg_msgs) <= per:
                    sampled.extend(seg_msgs)
                    continue
                # 一半按信息量挑实质发言，一半均匀时间抽样保持日常真实感
                rich = sorted(seg_msgs, key=lambda x: (len(str(x.get("text") or "")), int(bool(x.get("reply_to_user")))), reverse=True)[: per // 2]
                rich_ids = {int(x["id"]) for x in rich}
                rem = [x for x in seg_msgs if int(x["id"]) not in rich_ids]
                need = per - len(rich)
                step = len(rem) / max(1, need)
                even = [rem[min(len(rem) - 1, int(i * step))] for i in range(need)] if rem else []
                sub = sorted(rich + even, key=lambda x: int(x["id"]))
                sampled.extend(sub)
            sampled = sorted(sampled, key=lambda x: int(x["id"]))[:lim]

        metrics = {
            "user_name": latest_uname,
            "username": latest_handle,
            "total_msgs": total_n,
            "raw_total_msgs": len(all_msgs),
            "active_days": len(days_set),
            "first_seen_at": float(all_msgs[0].get("created_at") or 0),
            "last_seen_at": float(all_msgs[-1].get("created_at") or 0),
            "last_msg_id": int(all_msgs[-1].get("id") or 0),
            "avg_chars": avg_len,
            "length_style": len_style,
            "peak_period": peak_period,
            "reply_ratio": round(reply_n / max(1, total_n), 2),
            "question_ratio": round(q_n / max(1, total_n), 2),
            "excl_ratio": round(excl_n / max(1, total_n), 2),
            "top_partners": top_partners,
            "real_catchphrases": real_catchphrases,
            "top_emojis": top_emojis,
            "others_mentions": [
                {
                    "who": str(r["user_name"] or "")[:20],
                    "text": " ".join(str(r["text"] or "").split())[:90],
                }
                for r in mention_rows[:12]
            ],
        }
        return sampled, metrics

    def list_top_chat_speakers(self, chat_id: int, *, min_msgs: int = 5, limit: int = 30) -> list[dict]:
        """按累计真实发言数列出群内最活跃成员（供全群深度重塑画像使用，包含主人）。"""
        with self.connect() as c:
            rows = c.execute(
                """SELECT user_id, MAX(user_name) AS user_name, MAX(username) AS username,
                          COUNT(*) AS msg_count, MAX(id) AS last_id
                   FROM messages
                   WHERE chat_id=? AND is_bot=0 AND user_id > 0 AND user_id NOT IN (1087968824, 777000)
                     AND TRIM(text)!=''
                   GROUP BY user_id
                   HAVING COUNT(*) >= ?
                   ORDER BY COUNT(*) DESC
                   LIMIT ?""",
                (int(chat_id), max(1, int(min_msgs)), max(1, min(100, int(limit)))),
            ).fetchall()
        return [dict(r) for r in rows]

    def find_mentioned_member_profiles(
        self,
        chat_id: int,
        text: str,
        *,
        exclude_uid: int = 0,
        limit: int = 2,
    ) -> list[dict]:
        """扫描句子中提及的本群其他群友（按昵称、@username 或群内固定花名匹配），用于对话时联动注入被提及人的画像。"""
        if int(chat_id) >= 0:
            return []
        hay = " ".join(str(text or "").strip().split()).lower()
        if len(hay) < 2:
            return []
        profs = self.list_member_profiles(chat_id=int(chat_id), limit=80)
        matched: list[dict] = []
        for p in profs:
            uid = int(p.get("user_id") or 0)
            if uid <= 0 or uid == int(exclude_uid):
                continue
            cands: list[str] = []
            uname = str(p.get("user_name") or "").strip()
            handle = str(p.get("username") or "").strip()
            if len(uname) >= 2:
                cands.append(uname.lower())
            if len(handle) >= 3:
                cands.append(f"@{handle.lower()}")
                cands.append(handle.lower())
            for al in re.split(r"[、,，/\s]+", str(p.get("aliases") or "")):
                al_c = al.strip().lower()
                if len(al_c) >= 2:
                    cands.append(al_c)
            if any(c in hay for c in cands):
                matched.append(p)
                if len(matched) >= limit:
                    break
        return matched

    def delete_member_profile(self, chat_id: int, user_id: int) -> bool:
        with self.connect() as c:
            cur = c.execute(
                "DELETE FROM member_profiles WHERE chat_id=? AND user_id=?",
                (int(chat_id), int(user_id)),
            )
            return cur.rowcount > 0

    def count_group_memories(
        self,
        chat_id: int | None = None,
        *,
        enabled_only: bool = False,
        long_term_only: bool = False,
    ) -> int:
        clauses: list[str] = []
        params: list = []
        if chat_id is not None:
            clauses.append("chat_id=?")
            params.append(int(chat_id))
        if enabled_only:
            clauses.append("enabled=1")
        if long_term_only:
            clauses.append("(distilled_level >= 2 OR mentions >= 2 OR category IN ('lore', 'playbook', 'consensus'))")
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self.connect() as c:
            row = c.execute(f"SELECT COUNT(*) AS cnt FROM group_memories {where}", params).fetchone()
        return int(row["cnt"] or 0) if row else 0

    def list_group_memories(
        self,
        chat_id: int | None = None,
        *,
        category: str = "",
        enabled_only: bool = False,
        limit: int = 200,
        sort: str = "value",
    ) -> list[dict]:
        clauses: list[str] = []
        params: list = []
        if chat_id is not None:
            clauses.append("chat_id=?")
            params.append(int(chat_id))
        if category:
            clauses.append("category=?")
            params.append(str(category).strip())
        if enabled_only:
            clauses.append("enabled=1")
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        safe_lim = max(1, min(2500, int(limit or 200)))
        if sort == "chronological":
            order_sql = "ORDER BY id ASC"
        elif sort == "recent":
            order_sql = "ORDER BY updated_at DESC, id DESC"
        else:
            order_sql = (
                "ORDER BY distilled_level DESC, mentions DESC, "
                "CASE category WHEN 'lore' THEN 5 WHEN 'playbook' THEN 5 WHEN 'consensus' THEN 4 WHEN 'fact' THEN 3 ELSE 1 END DESC, "
                "created_at ASC"
            )
        with self.connect() as c:
            rows = c.execute(
                f"SELECT * FROM group_memories {where} {order_sql} LIMIT ?",
                params + [safe_lim],
            ).fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    def _topic_ngrams(topic: str, keywords: str = "") -> set[str]:
        s = f"{topic} {keywords}".lower()
        toks = set(re.findall(r"[a-z0-9_+-]{2,}|[\u4e00-\u9fff]{2}", s))
        for zh in re.findall(r"[\u4e00-\u9fff]{3,}", s):
            for i in range(len(zh) - 1):
                toks.add(zh[i : i + 2])
        return toks

    def upsert_group_memory(
        self,
        *,
        chat_id: int,
        chat_title: str = "",
        category: str = "fact",
        topic: str,
        content: str,
        keywords: str = "",
        who: str = "",
        confidence: float = 0.78,
        source_msg_id: int = 0,
        memory_id: int | None = None,
        enabled: bool | None = None,
        distilled_level: int | None = None,
        add_mentions: int = 1,
        preserve_created_at: float | None = None,
    ) -> dict:
        now = time.time()
        cat = str(category or "fact").strip().lower()
        if cat not in {"fact", "lore", "consensus", "playbook", "event"}:
            cat = "fact"
        top_s = " ".join(str(topic or "").split())[:80]
        cnt_s = " ".join(str(content or "").split())[:420]
        kw_s = " ".join(str(keywords or "").split())[:180]
        who_s = " ".join(str(who or "").split())[:120]
        conf = max(0.1, min(1.0, float(confidence or 0.75)))
        inc_m = max(0, int(add_mentions if add_mentions is not None else 1))
        with self.connect() as c:
            existing = None
            if memory_id is not None:
                existing = c.execute("SELECT * FROM group_memories WHERE id=?", (int(memory_id),)).fetchone()
            if existing is None and top_s:
                existing = c.execute(
                    "SELECT * FROM group_memories WHERE chat_id=? AND LOWER(topic)=LOWER(?) LIMIT 1",
                    (int(chat_id), top_s),
                ).fetchone()
            # 全历史语义近邻对齐归并：扫描该群全部启用记忆（消除旧版仅看最近100条导致早期老记忆无法跨周期强化的缺陷）
            if existing is None and top_s:
                cand_rows = c.execute(
                    "SELECT * FROM group_memories WHERE chat_id=? AND enabled=1",
                    (int(chat_id),),
                ).fetchall()
                new_grams = self._topic_ngrams(top_s, "")
                new_alnum = set(re.findall(r"[a-z0-9]+", top_s.lower()))
                best_sim = 0.0
                best_row = None
                if len(new_grams) >= 2:
                    for cr in cand_rows:
                        old_top = str(cr["topic"] or "")
                        # 保护不同型号/版本/英文专有名词（如 iPhone 15 vs iPhone 16、Emby vs Plex）不被后缀相似误合并覆盖
                        old_alnum = set(re.findall(r"[a-z0-9]+", old_top.lower()))
                        if new_alnum and old_alnum and not (new_alnum <= old_alnum or old_alnum <= new_alnum):
                            continue
                        old_grams = self._topic_ngrams(old_top, "")
                        if not old_grams:
                            continue
                        inter = len(new_grams & old_grams)
                        union = len(new_grams | old_grams)
                        contain_ratio = inter / max(1, min(len(new_grams), len(old_grams)))
                        jaccard = inter / max(1, union)
                        sim = max(jaccard, contain_ratio * 0.85)
                        if sim > best_sim:
                            best_sim = sim
                            best_row = cr
                    if best_row is not None and best_sim >= 0.72:
                        existing = best_row
            if existing is not None:
                ex = dict(existing)
                eff_en = int(enabled) if enabled is not None else int(ex.get("enabled", 1))
                old_lvl = int(ex.get("distilled_level") or 1)
                eff_lvl = max(old_lvl, int(distilled_level)) if distilled_level is not None else old_lvl
                # 保护高价值长期类别不被普通 event 意外降级（除非显式按 memory_id 编辑）
                old_cat = str(ex.get("category") or "fact")
                eff_cat = cat
                if memory_id is None and old_cat in {"lore", "playbook", "consensus"} and cat == "event":
                    eff_cat = old_cat
                kw_tokens = list(dict.fromkeys(
                    t.strip() for t in re.split(r"[,，、]+", f"{kw_s},{ex.get('keywords') or ''}") if t.strip()
                ))
                merged_kw = ",".join(kw_tokens)[:180]
                who_tokens = list(dict.fromkeys(
                    t.strip() for t in re.split(r"[、,，]+", f"{who_s}、{ex.get('who') or ''}") if t.strip()
                ))
                merged_who = "、".join(who_tokens)[:120]
                orig_created = float(ex.get("created_at") or now)
                if preserve_created_at and preserve_created_at > 0:
                    orig_created = min(orig_created, float(preserve_created_at))
                c.execute(
                    """UPDATE group_memories
                       SET chat_title=?, category=?, topic=?, content=?, keywords=?, who=?,
                           mentions=mentions+?, confidence=?, source_msg_id=?, enabled=?,
                           distilled_level=?, created_at=?, updated_at=?
                       WHERE id=?""",
                    (
                        (str(chat_title or "").strip() or str(ex.get("chat_title") or ""))[:120],
                        eff_cat,
                        top_s or str(ex["topic"]),
                        cnt_s or str(ex["content"]),
                        merged_kw,
                        merged_who,
                        inc_m,
                        max(conf, float(ex.get("confidence") or 0.7)),
                        int(source_msg_id or ex.get("source_msg_id") or 0),
                        eff_en,
                        max(1, eff_lvl),
                        orig_created,
                        now,
                        int(ex["id"]),
                    ),
                )
                row = c.execute("SELECT * FROM group_memories WHERE id=?", (int(ex["id"]),)).fetchone()
                return dict(row)
            eff_lvl_new = max(1, int(distilled_level or 1))
            init_created = float(preserve_created_at) if (preserve_created_at and preserve_created_at > 0) else now
            cur = c.execute(
                """INSERT INTO group_memories
                   (chat_id, chat_title, category, topic, content, keywords, who, mentions, confidence,
                    source_msg_id, enabled, distilled_level, created_at, updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    int(chat_id), str(chat_title or "")[:120], cat, top_s, cnt_s, kw_s, who_s,
                    max(1, inc_m), conf, int(source_msg_id or 0), 1 if enabled is None else int(enabled),
                    eff_lvl_new, init_created, now,
                ),
            )
            row = c.execute("SELECT * FROM group_memories WHERE id=?", (int(cur.lastrowid),)).fetchone()
            return dict(row)

    def apply_distilled_memories(
        self,
        *,
        chat_id: int,
        chat_title: str,
        consolidated: list[dict],
        obsolete_ids: list[int],
        absorbed_ids: list[int] | set[int] | None = None,
    ) -> dict:
        """原子化执行二阶段记忆蒸馏：
        - 被同主题结晶吸收的碎片（absorbed_ids）将其 mentions 与最早创建时间无损继承到保留结晶后清理；
        - 纯淘汰（obsolete_ids）严格执行【长期记忆保护铁律】：严禁裸删 lore/playbook/consensus、已提纯结晶（distilled_level>=2）或多次强化记忆（mentions>=2）！
        """
        cid = int(chat_id)
        before_cnt = self.count_group_memories(chat_id=cid, enabled_only=True)
        absorbed_set = {int(x) for x in (absorbed_ids or ()) if int(x) > 0}
        candidate_del = sorted({int(x) for x in (obsolete_ids or ()) if int(x) > 0} | absorbed_set)

        existing_map: dict[int, dict] = {}
        all_relevant_ids = set(candidate_del)
        for item in consolidated:
            kid = int(item.get("keep_id") or 0)
            if kid > 0:
                all_relevant_ids.add(kid)
            for mid in (item.get("merged_ids") or ()):
                if int(mid or 0) > 0:
                    all_relevant_ids.add(int(mid))
                    absorbed_set.add(int(mid))
        if all_relevant_ids:
            ph = ",".join("?" for _ in all_relevant_ids)
            with self.connect() as c:
                for r in c.execute(f"SELECT * FROM group_memories WHERE chat_id=? AND id IN ({ph})", [cid, *sorted(all_relevant_ids)]):
                    existing_map[int(r["id"])] = dict(r)

        keep_ids = {int(item.get("keep_id") or 0) for item in consolidated if int(item.get("keep_id") or 0) > 0}
        allowed_delete: list[int] = []
        protected_count = 0
        for did in candidate_del:
            if did in keep_ids:
                continue
            if did in absorbed_set:
                # 已被合并到 keep_id 结晶中，安全移除冗余分身
                allowed_delete.append(did)
                continue
            row = existing_map.get(did)
            if not row:
                continue
            # 长期记忆硬护栏：老梗典故、实操攻略、群共识、Lv2+ 结晶及 2 次以上强化记忆永久保护，绝不因时间久远而裸删
            if (
                int(row.get("distilled_level") or 1) >= 2
                or int(row.get("mentions") or 1) >= 2
                or str(row.get("category") or "") in {"lore", "playbook", "consensus"}
            ):
                protected_count += 1
                continue
            allowed_delete.append(did)

        removed = 0
        if allowed_delete:
            placeholders = ",".join("?" for _ in allowed_delete)
            with self.connect() as c:
                cur = c.execute(
                    f"DELETE FROM group_memories WHERE chat_id=? AND id IN ({placeholders})",
                    [cid, *allowed_delete],
                )
                removed = int(cur.rowcount or 0)

        upserted = 0
        for item in consolidated:
            top = str(item.get("topic") or "").strip()
            cnt = str(item.get("content") or "").strip()
            if len(top) < 2 or len(cnt) < 8:
                continue
            keep_id = int(item.get("keep_id") or 0) or None
            prev_lvl = int(item.get("distilled_level") or 1)
            # 无损继承所有被吸收碎片的强化权重之和与最早历史时间
            extra_mentions = 0
            earliest_ts: float | None = None
            m_ids = [int(x) for x in (item.get("merged_ids") or ()) if int(x or 0) > 0]
            for mid in m_ids:
                mr = existing_map.get(mid)
                if not mr:
                    continue
                m_ts = float(mr.get("created_at") or 0)
                if m_ts > 0:
                    earliest_ts = m_ts if earliest_ts is None else min(earliest_ts, m_ts)
                if keep_id is None or mid != keep_id:
                    extra_mentions += max(1, int(mr.get("mentions") or 1))
            self.upsert_group_memory(
                chat_id=cid,
                chat_title=chat_title,
                category=str(item.get("category") or "fact"),
                topic=top,
                content=cnt,
                keywords=str(item.get("keywords") or ""),
                who=str(item.get("who") or ""),
                confidence=float(item.get("confidence") or 0.88),
                memory_id=keep_id,
                distilled_level=max(2, prev_lvl + 1),
                add_mentions=max(1, extra_mentions),
                preserve_created_at=earliest_ts,
            )
            upserted += 1
        after_cnt = self.count_group_memories(chat_id=cid, enabled_only=True)
        return {
            "before": before_cnt,
            "after": after_cnt,
            "removed": removed,
            "upserted": upserted,
            "protected": protected_count,
        }

    def get_group_distillation(self, chat_id: int) -> dict | None:
        with self.connect() as c:
            row = c.execute("SELECT * FROM group_distillations WHERE chat_id=?", (int(chat_id),)).fetchone()
        return dict(row) if row else None

    def list_group_distillations(self, chat_id: int | None = None) -> list[dict]:
        with self.connect() as c:
            if chat_id is not None:
                rows = c.execute("SELECT * FROM group_distillations WHERE chat_id=?", (int(chat_id),)).fetchall()
            else:
                rows = c.execute("SELECT * FROM group_distillations ORDER BY updated_at DESC").fetchall()
        return [dict(r) for r in rows]

    def upsert_group_distillation(
        self,
        *,
        chat_id: int,
        chat_title: str = "",
        vibe_summary: str = "",
        core_topics: str = "",
        slang_lexicon: str = "",
        social_graph: str = "",
        added_msg_count: int = 0,
        memories_before: int = 0,
        memories_after: int = 0,
    ) -> dict:
        cid = int(chat_id)
        now = time.time()
        with self.connect() as c:
            old = c.execute("SELECT * FROM group_distillations WHERE chat_id=?", (cid,)).fetchone()
            old_d = dict(old) if old else {}
            ver = int(old_d.get("distill_version") or 0) + 1
            tot_msgs = int(old_d.get("source_msg_count") or 0) + max(0, int(added_msg_count or 0))
            eff_title = (str(chat_title or "").strip() or str(old_d.get("chat_title") or ""))[:120]
            eff_vibe = (str(vibe_summary or "").strip() or str(old_d.get("vibe_summary") or ""))[:480]
            eff_topics = (str(core_topics or "").strip() or str(old_d.get("core_topics") or ""))[:360]
            eff_slang = (str(slang_lexicon or "").strip() or str(old_d.get("slang_lexicon") or ""))[:480]
            eff_graph = (str(social_graph or "").strip() or str(old_d.get("social_graph") or ""))[:480]
            c.execute(
                """INSERT INTO group_distillations
                   (chat_id, chat_title, vibe_summary, core_topics, slang_lexicon, social_graph,
                    distill_version, source_msg_count, memories_before, memories_after, updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(chat_id) DO UPDATE SET
                    chat_title=excluded.chat_title,
                    vibe_summary=excluded.vibe_summary,
                    core_topics=excluded.core_topics,
                    slang_lexicon=excluded.slang_lexicon,
                    social_graph=excluded.social_graph,
                    distill_version=excluded.distill_version,
                    source_msg_count=excluded.source_msg_count,
                    memories_before=excluded.memories_before,
                    memories_after=excluded.memories_after,
                    updated_at=excluded.updated_at""",
                (
                    cid, eff_title, eff_vibe, eff_topics, eff_slang, eff_graph,
                    ver, tot_msgs, int(memories_before), int(memories_after), now,
                ),
            )
            row = c.execute("SELECT * FROM group_distillations WHERE chat_id=?", (cid,)).fetchone()
        return dict(row)

    def delete_group_memory(self, memory_id: int) -> bool:
        with self.connect() as c:
            cur = c.execute("DELETE FROM group_memories WHERE id=?", (int(memory_id),))
            return cur.rowcount > 0

    def search_group_memories(self, chat_id: int, query: str, *, limit: int = 5) -> list[dict]:
        """按群跨全历史精准检索群聊记忆、长期干货与黑话（不跨群串味，消除 120 条近因截断）。"""
        q = " ".join(str(query or "").split()).lower()
        rows = self.list_group_memories(chat_id=chat_id, enabled_only=True, limit=2500, sort="value")
        if not rows:
            return []
        if not q:
            return rows[:limit]
        import re as _re
        tokens = [tok for tok in _re.findall(r"[a-z0-9_+-]{2,}|[\u4e00-\u9fff]{2,}", q) if len(tok) >= 2]
        zh_segs = _re.findall(r"[\u4e00-\u9fff]{3,}", q)
        for seg in zh_segs:
            for i in range(0, min(len(seg) - 1, 12)):
                tokens.append(seg[i : i + 2])
        tokens = list(dict.fromkeys(tokens))[:24]
        now = time.time()
        cat_bonus = {"lore": 0.9, "playbook": 0.9, "consensus": 0.7, "fact": 0.5, "event": 0.0}
        scored: list[tuple[float, dict]] = []
        for r in rows:
            hay_topic = f"{r.get('topic', '')} {r.get('keywords', '')} {r.get('who', '')}".lower()
            hay_body = str(r.get("content") or "").lower()
            score = 0.0
            for tok in tokens:
                if tok in hay_topic:
                    score += 3.2
                elif tok in hay_body:
                    score += 1.4
            if score > 0:
                cat = str(r.get("category") or "fact")
                score += cat_bonus.get(cat, 0.3)
                score += min(2.2, float(r.get("mentions") or 1) * 0.30)
                score += min(1.8, max(0, int(r.get("distilled_level") or 1) - 1) * 0.65)
                if cat == "event":
                    age_days = (now - float(r.get("updated_at") or now)) / 86400.0
                    if age_days > 5.0:
                        score *= max(0.25, 1.0 - (age_days - 5.0) * 0.06)
                scored.append((score, r))
        scored.sort(
            key=lambda x: (
                x[0],
                int(x[1].get("distilled_level") or 1),
                int(x[1].get("mentions") or 1),
            ),
            reverse=True,
        )
        return [r for _, r in scored[:limit]]

    def fetch_messages_since_id(
        self,
        *,
        chat_id: int,
        after_id: int = 0,
        before_id: int | None = None,
        limit: int = 240,
        user_id: int | None = None,
        from_beginning: bool = False,
    ) -> list[dict]:
        """按自增主键拉取某群真实人类消息：
        - 当 after_id > 0 或 from_beginning=True 时，严格按 id ASC 从最早未读历史正向读取，绝不跳过早期历史；
        - 仅当 after_id <= 0 且 from_beginning=False（显式抽看最新一段）时，才取末尾 limit 条并按时间正序返回。
        """
        aid = int(after_id or 0)
        clauses = ["chat_id=?", "is_bot=0", "TRIM(text)!=''", "id > ?"]
        params: list = [int(chat_id), aid]
        if before_id is not None and int(before_id) > 0:
            clauses.append("id <= ?")
            params.append(int(before_id))
        if user_id is not None:
            clauses.append("user_id=?")
            params.append(int(user_id))
        safe_lim = max(1, min(600, int(limit or 240)))
        with self.connect() as c:
            if aid > 0 or from_beginning:
                rows = c.execute(
                    f"""SELECT id, chat_id, chat_title, message_id, user_id, user_name, username, text, created_at,
                               reply_to_id, reply_to_user, reply_to_text
                        FROM messages WHERE {' AND '.join(clauses)}
                        ORDER BY id ASC LIMIT ?""",
                    params + [safe_lim],
                ).fetchall()
                return [dict(r) for r in rows]
            rows = c.execute(
                f"""SELECT id, chat_id, chat_title, message_id, user_id, user_name, username, text, created_at,
                           reply_to_id, reply_to_user, reply_to_text
                    FROM messages WHERE {' AND '.join(clauses)}
                    ORDER BY id DESC LIMIT ?""",
                params + [safe_lim],
            ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def get_chat_history_coverage(self, chat_id: int | None = None) -> list[dict]:
        """返回各群历史消息全跨度、增量游标、历史回溯游标与记忆沉淀分布，透明展示全时期学习进度。"""
        where = "WHERE chat_id=? AND is_bot=0 AND TRIM(text)!=''" if (chat_id is not None and int(chat_id) < 0) else "WHERE chat_id < 0 AND is_bot=0 AND TRIM(text)!=''"
        params = [int(chat_id)] if (chat_id is not None and int(chat_id) < 0) else []
        out: list[dict] = []
        with self.connect() as c:
            rows = c.execute(
                f"""SELECT chat_id, COALESCE(MAX(chat_title), '') AS chat_title,
                           COUNT(*) AS total_msgs, MIN(id) AS min_id, MAX(id) AS max_id,
                           MIN(created_at) AS min_ts, MAX(created_at) AS max_ts
                    FROM messages {where}
                    GROUP BY chat_id
                    ORDER BY total_msgs DESC""",
                params,
            ).fetchall()
            for r in rows:
                cid = int(r["chat_id"])
                min_id = int(r["min_id"] or 0)
                max_id = int(r["max_id"] or 0)
                cur_row = c.execute("SELECT value FROM kv_state WHERE key=?", (f"social_learn_cursor:{cid}",)).fetchone()
                bf_row = c.execute("SELECT value FROM kv_state WHERE key=?", (f"social_backfill_cursor:{cid}",)).fetchone()
                learn_cursor = int(cur_row["value"]) if (cur_row and str(cur_row["value"]).isdigit()) else 0
                backfill_cursor = int(bf_row["value"]) if (bf_row and str(bf_row["value"]).isdigit()) else 0
                mem_stat = c.execute(
                    """SELECT COUNT(*) AS cnt,
                              SUM(CASE WHEN distilled_level >= 2 OR mentions >= 2 OR category IN ('lore','playbook','consensus') THEN 1 ELSE 0 END) AS lt_cnt,
                              MIN(created_at) AS mem_min_ts, MAX(updated_at) AS mem_max_ts
                       FROM group_memories WHERE chat_id=? AND enabled=1""",
                    (cid,),
                ).fetchone()
                pending_new = 0
                if learn_cursor > 0 and learn_cursor < max_id:
                    p_row = c.execute(
                        "SELECT COUNT(*) AS c FROM messages WHERE chat_id=? AND is_bot=0 AND TRIM(text)!='' AND id > ?",
                        (cid, learn_cursor),
                    ).fetchone()
                    pending_new = int(p_row["c"] or 0)
                elif learn_cursor == 0:
                    pending_new = int(r["total_msgs"] or 0)
                unbackfilled = 0
                if backfill_cursor < max_id:
                    ub_row = c.execute(
                        "SELECT COUNT(*) AS c FROM messages WHERE chat_id=? AND is_bot=0 AND TRIM(text)!='' AND id > ?",
                        (cid, backfill_cursor),
                    ).fetchone()
                    unbackfilled = int(ub_row["c"] or 0)
                out.append(
                    {
                        "chat_id": cid,
                        "chat_title": str(r["chat_title"] or ""),
                        "total_msgs": int(r["total_msgs"] or 0),
                        "min_id": min_id,
                        "max_id": max_id,
                        "min_ts": float(r["min_ts"] or 0),
                        "max_ts": float(r["max_ts"] or 0),
                        "learn_cursor": learn_cursor,
                        "backfill_cursor": backfill_cursor,
                        "pending_new_msgs": pending_new,
                        "unbackfilled_msgs": unbackfilled,
                        "memories_total": int(mem_stat["cnt"] or 0) if mem_stat else 0,
                        "memories_long_term": int(mem_stat["lt_cnt"] or 0) if mem_stat else 0,
                        "mem_min_ts": float(mem_stat["mem_min_ts"] or 0) if mem_stat else 0.0,
                        "mem_max_ts": float(mem_stat["mem_max_ts"] or 0) if mem_stat else 0.0,
                    }
                )
        return out

    def fetch_historical_era_windows(
        self,
        chat_id: int,
        *,
        max_windows: int = 5,
        window_size: int = 200,
    ) -> list[tuple[list[dict], int]]:
        """按全历史时间轴分段抽取尚未回溯的历史时期窗口，返回 [(msgs_window, end_row_id), ...]：
        - 若未回溯消息数较少（<= max_windows * window_size * 2），直接按 id ASC 连续无遗漏逐段读取；
        - 若群内有数万条早期历史积压，在待回溯区间内等距跨时期均匀抽取代表性讨论段（早/中/近期全覆盖），并支持多次回溯持续加密！
        """
        cid = int(chat_id)
        n_win = max(1, min(16, int(max_windows or 5)))
        w_sz = max(40, min(320, int(window_size or 200)))
        bf_key = f"social_backfill_cursor:{cid}"
        raw_bf = str(self.get_kv(bf_key, "0") or "0").strip()
        bf_cur = int(raw_bf) if raw_bf.isdigit() else 0

        with self.connect() as c:
            id_rows = [
                int(r[0])
                for r in c.execute(
                    "SELECT id FROM messages WHERE chat_id=? AND is_bot=0 AND TRIM(text)!='' AND id > ? ORDER BY id ASC",
                    (cid, bf_cur),
                ).fetchall()
            ]
            # 若回溯游标已到头，但仍被显式请求全历史复盘，则从全历史 0 重新等距巡礼一轮
            if not id_rows:
                id_rows = [
                    int(r[0])
                    for r in c.execute(
                        "SELECT id FROM messages WHERE chat_id=? AND is_bot=0 AND TRIM(text)!='' ORDER BY id ASC",
                        (cid,),
                    ).fetchall()
                ]
                if not id_rows:
                    return []

            total_rem = len(id_rows)
            windows: list[tuple[list[dict], int]] = []
            if total_rem <= n_win * w_sz:
                for offset in range(0, total_rem, w_sz):
                    chunk_ids = id_rows[offset : offset + w_sz]
                    if not chunk_ids:
                        continue
                    start_after = chunk_ids[0] - 1
                    end_id = chunk_ids[-1]
                    msgs = self.fetch_messages_since_id(
                        chat_id=cid, after_id=start_after, before_id=end_id, limit=w_sz, from_beginning=True
                    )
                    if msgs:
                        windows.append((msgs, end_id))
                    if len(windows) >= n_win:
                        break
            else:
                # 数万条跨期历史：把整个未回溯时间轴均分为 n_win 个历史纪元（建群初期 -> 发展中期 -> 近期），每个纪元抽取完整连续对话段！
                stride = max(w_sz, total_rem // n_win)
                for idx in range(n_win):
                    pos = min(idx * stride, max(0, total_rem - w_sz))
                    chunk_ids = id_rows[pos : pos + w_sz]
                    if not chunk_ids:
                        continue
                    start_after = chunk_ids[0] - 1
                    end_id = chunk_ids[-1]
                    msgs = self.fetch_messages_since_id(
                        chat_id=cid, after_id=start_after, before_id=end_id, limit=w_sz, from_beginning=True
                    )
                    if msgs:
                        windows.append((msgs, end_id))
            return windows

    def list_active_group_chats_for_learning(self, *, since_hours: float = 48.0, limit: int = 12) -> list[dict]:
        cutoff = time.time() - max(1.0, float(since_hours)) * 3600.0
        with self.connect() as c:
            rows = c.execute(
                """SELECT chat_id, COALESCE(MAX(chat_title), '') AS chat_title,
                          COUNT(*) AS msg_count, MAX(id) AS max_id
                   FROM messages
                   WHERE chat_id < 0 AND is_bot=0 AND TRIM(text)!='' AND created_at >= ?
                   GROUP BY chat_id
                   ORDER BY msg_count DESC
                   LIMIT ?""",
                (cutoff, max(1, min(30, int(limit or 12)))),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_learning_digest(
        self,
        *,
        since_ts: float,
        until_ts: float | None = None,
        chat_id: int | None = None,
    ) -> dict:
        """汇总指定时段内柴柴的学习情况（群聊旁听、新群记忆/黑话、群友画像、金句学习、知识库自动收录与累计总账）。"""
        end_ts = float(until_ts) if until_ts is not None else time.time() + 1.0
        start_ts = float(since_ts)
        scoped_group = chat_id is not None and int(chat_id) < 0
        cid = int(chat_id) if scoped_group else 0

        with self.connect() as c:
            if scoped_group:
                msg_row = c.execute(
                    """SELECT COUNT(*) AS cnt, COUNT(DISTINCT user_id) AS users, MAX(id) AS max_id
                       FROM messages
                       WHERE chat_id=? AND is_bot=0 AND TRIM(text)!='' AND created_at>=? AND created_at<?""",
                    (cid, start_ts, end_ts),
                ).fetchone()
                active_groups = [
                    {
                        "chat_id": cid,
                        "chat_title": str(
                            (c.execute("SELECT title FROM chat_settings WHERE chat_id=?", (cid,)).fetchone() or {"title": ""})["title"]
                            or ""
                        ),
                        "msg_count": int(msg_row["cnt"] or 0),
                    }
                ] if int(msg_row["cnt"] or 0) > 0 else []
                mems_rows = c.execute(
                    """SELECT * FROM group_memories
                       WHERE chat_id=? AND enabled=1 AND updated_at>=? AND updated_at<?
                       ORDER BY updated_at DESC LIMIT 25""",
                    (cid, start_ts, end_ts),
                ).fetchall()
                mems_cnt = int(
                    c.execute(
                        "SELECT COUNT(*) AS n FROM group_memories WHERE chat_id=? AND enabled=1 AND updated_at>=? AND updated_at<?",
                        (cid, start_ts, end_ts),
                    ).fetchone()["n"]
                )
                profs_rows = c.execute(
                    """SELECT * FROM member_profiles
                       WHERE chat_id=? AND updated_at>=? AND updated_at<?
                       ORDER BY updated_at DESC LIMIT 20""",
                    (cid, start_ts, end_ts),
                ).fetchall()
                profs_cnt = int(
                    c.execute(
                        "SELECT COUNT(*) AS n FROM member_profiles WHERE chat_id=? AND updated_at>=? AND updated_at<?",
                        (cid, start_ts, end_ts),
                    ).fetchone()["n"]
                )
                quotes_rows = c.execute(
                    """SELECT * FROM group_quotes
                       WHERE chat_id=? AND created_at>=? AND created_at<?
                       ORDER BY created_at DESC LIMIT 15""",
                    (cid, start_ts, end_ts),
                ).fetchall()
                quotes_cnt = int(
                    c.execute(
                        "SELECT COUNT(*) AS n FROM group_quotes WHERE chat_id=? AND created_at>=? AND created_at<?",
                        (cid, start_ts, end_ts),
                    ).fetchone()["n"]
                )
                kb_rows = c.execute(
                    """SELECT * FROM learned_knowledge_log
                       WHERE chat_id=? AND status IN ('published','pending') AND created_at>=? AND created_at<?
                       ORDER BY created_at DESC LIMIT 10""",
                    (cid, start_ts, end_ts),
                ).fetchall()
                tot_mems = int(c.execute("SELECT COUNT(*) AS n FROM group_memories WHERE chat_id=? AND enabled=1", (cid,)).fetchone()["n"])
                tot_profs = int(c.execute("SELECT COUNT(*) AS n FROM member_profiles WHERE chat_id=?", (cid,)).fetchone()["n"])
                tot_quotes = int(c.execute("SELECT COUNT(*) AS n FROM group_quotes WHERE chat_id=?", (cid,)).fetchone()["n"])
                tot_kb = int(c.execute("SELECT COUNT(*) AS n FROM learned_knowledge_log WHERE chat_id=? AND status='published'", (cid,)).fetchone()["n"])
                cursor_val = int(self.get_kv(f"social_learn_cursor:{cid}", "0") or 0)
                pending_msgs = int(
                    c.execute(
                        "SELECT COUNT(*) AS n FROM messages WHERE chat_id=? AND is_bot=0 AND TRIM(text)!='' AND id>?",
                        (cid, cursor_val),
                    ).fetchone()["n"]
                )
            else:
                msg_row = c.execute(
                    """SELECT COUNT(*) AS cnt, COUNT(DISTINCT user_id) AS users
                       FROM messages
                       WHERE chat_id<0 AND is_bot=0 AND TRIM(text)!='' AND created_at>=? AND created_at<?""",
                    (start_ts, end_ts),
                ).fetchone()
                grp_rows = c.execute(
                    """SELECT chat_id, COALESCE(MAX(chat_title), '') AS chat_title, COUNT(*) AS msg_count
                       FROM messages
                       WHERE chat_id<0 AND is_bot=0 AND TRIM(text)!='' AND created_at>=? AND created_at<?
                       GROUP BY chat_id ORDER BY msg_count DESC LIMIT 8""",
                    (start_ts, end_ts),
                ).fetchall()
                active_groups = [dict(r) for r in grp_rows]
                mems_rows = c.execute(
                    """SELECT * FROM group_memories
                       WHERE enabled=1 AND updated_at>=? AND updated_at<?
                       ORDER BY updated_at DESC LIMIT 25""",
                    (start_ts, end_ts),
                ).fetchall()
                mems_cnt = int(
                    c.execute(
                        "SELECT COUNT(*) AS n FROM group_memories WHERE enabled=1 AND updated_at>=? AND updated_at<?",
                        (start_ts, end_ts),
                    ).fetchone()["n"]
                )
                profs_rows = c.execute(
                    """SELECT * FROM member_profiles
                       WHERE updated_at>=? AND updated_at<?
                       ORDER BY updated_at DESC LIMIT 20""",
                    (start_ts, end_ts),
                ).fetchall()
                profs_cnt = int(
                    c.execute(
                        "SELECT COUNT(*) AS n FROM member_profiles WHERE updated_at>=? AND updated_at<?",
                        (start_ts, end_ts),
                    ).fetchone()["n"]
                )
                quotes_rows = c.execute(
                    """SELECT * FROM group_quotes
                       WHERE created_at>=? AND created_at<?
                       ORDER BY created_at DESC LIMIT 15""",
                    (start_ts, end_ts),
                ).fetchall()
                quotes_cnt = int(
                    c.execute(
                        "SELECT COUNT(*) AS n FROM group_quotes WHERE created_at>=? AND created_at<?",
                        (start_ts, end_ts),
                    ).fetchone()["n"]
                )
                kb_rows = c.execute(
                    """SELECT * FROM learned_knowledge_log
                       WHERE status IN ('published','pending') AND created_at>=? AND created_at<?
                       ORDER BY created_at DESC LIMIT 10""",
                    (start_ts, end_ts),
                ).fetchall()
                tot_mems = int(c.execute("SELECT COUNT(*) AS n FROM group_memories WHERE enabled=1").fetchone()["n"])
                tot_profs = int(c.execute("SELECT COUNT(*) AS n FROM member_profiles").fetchone()["n"])
                tot_quotes = int(c.execute("SELECT COUNT(*) AS n FROM group_quotes").fetchone()["n"])
                tot_kb = int(c.execute("SELECT COUNT(*) AS n FROM learned_knowledge_log WHERE status='published'").fetchone()["n"])
                pending_msgs = 0
                for g in active_groups[:6]:
                    gcid = int(g["chat_id"])
                    cur_v = int(self.get_kv(f"social_learn_cursor:{gcid}", "0") or 0)
                    pending_msgs += int(
                        c.execute(
                            "SELECT COUNT(*) AS n FROM messages WHERE chat_id=? AND is_bot=0 AND TRIM(text)!='' AND id>?",
                            (gcid, cur_v),
                        ).fetchone()["n"]
                    )

        quotes_list = [dict(r) for r in quotes_rows]
        auto_quotes_cnt = sum(1 for q in quotes_list if str(q.get("source") or "manual") == "auto")
        taught_quotes_cnt = sum(1 for q in quotes_list if str(q.get("source") or "manual") == "taught")
        distill_row = self.get_group_distillation(cid) if scoped_group else None
        return {
            "scoped_group": scoped_group,
            "chat_id": cid,
            "distillation": distill_row,
            "messages_heard": int(msg_row["cnt"] or 0),
            "active_users": int(msg_row["users"] or 0),
            "active_groups": active_groups,
            "pending_msgs": pending_msgs,
            "memories_count": mems_cnt,
            "memories": [dict(r) for r in mems_rows],
            "profiles_count": profs_cnt,
            "profiles": [dict(r) for r in profs_rows],
            "quotes_count": quotes_cnt,
            "quotes_auto_count": auto_quotes_cnt,
            "quotes_taught_count": taught_quotes_cnt,
            "quotes": quotes_list,
            "kb_learned_count": len(kb_rows),
            "kb_learned": [dict(r) for r in kb_rows],
            "totals": {
                "memories": tot_mems,
                "profiles": tot_profs,
                "quotes": tot_quotes,
                "kb": tot_kb,
            },
        }

    # ── Learned Dynamic Commands & Skills ────────────────────
    def list_learned_commands(
        self,
        *,
        chat_id: int | None = None,
        include_global: bool = True,
        enabled_only: bool = False,
    ) -> list[dict]:
        clauses: list[str] = []
        params: list[Any] = []
        if chat_id is not None:
            cid = int(chat_id)
            if include_global and cid != 0:
                clauses.append("(chat_id=? OR chat_id=0)")
                params.append(cid)
            else:
                clauses.append("chat_id=?")
                params.append(cid)
        if enabled_only:
            clauses.append("enabled=1")
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        # 本群指令排在全局指令前面，确保同名触发时本群优先
        order = "ORDER BY CASE WHEN chat_id=0 THEN 1 ELSE 0 END ASC, use_count DESC, id DESC"
        with self.connect() as c:
            rows = [dict(r) for r in c.execute(f"SELECT * FROM learned_commands {where} {order}", params).fetchall()]
        for r in rows:
            r["enabled"] = bool(r.get("enabled", 1))
        return rows

    def get_learned_command(
        self,
        chat_or_id: int,
        trigger: str | None = None,
        *,
        include_global: bool = True,
    ) -> dict | None:
        if trigger is None:
            with self.connect() as c:
                r = c.execute("SELECT * FROM learned_commands WHERE id=?", (int(chat_or_id),)).fetchone()
            if not r:
                return None
            d = dict(r)
            d["enabled"] = bool(d.get("enabled", 1))
            return d

        norm_t = re.sub(r"\s+", "", str(trigger or "").strip().lstrip("/／").lower())
        if not norm_t:
            return None
        cands = self.list_learned_commands(chat_id=int(chat_or_id), include_global=include_global, enabled_only=False)
        for item in cands:
            if str(item.get("trigger") or "").lower() == norm_t:
                return item
            als = [a.strip().lower() for a in str(item.get("aliases") or "").split(",") if a.strip()]
            if norm_t in als:
                return item
        return None

    def upsert_learned_command(self, data: dict | None = None, **kwargs: Any) -> dict:
        """创建或更新已学指令，兼容 dict 或关键字参数，返回保存后的记录字典。"""
        merged: dict[str, Any] = {}
        if isinstance(data, dict):
            merged.update(data)
        merged.update(kwargs)
        cid = int(merged.get("chat_id") or 0)
        trig = re.sub(r"\s+", "", str(merged.get("trigger") or "").strip().lstrip("/／").lower())[:20]
        if not trig:
            raise ValueError("指令触发词不能为空")
        aliases = ",".join(
            dict.fromkeys(
                re.sub(r"\s+", "", a.strip().lstrip("/／").lower())[:20]
                for a in re.split(r"[,，、]+", str(merged.get("aliases") or ""))
                if a.strip() and a.strip().lstrip("/／").lower() != trig
            )
        )[:120]
        exec_mode = str(merged.get("exec_mode") or "ai_prompt").strip().lower()
        if exec_mode not in {"ai_prompt", "web_ai", "static_reply", "music_play"}:
            exec_mode = "ai_prompt"
        prompt_template = str(merged.get("prompt_template") or "").strip()[:1500]
        if not prompt_template:
            raise ValueError("指令规则或回复内容不能为空")
        description = str(merged.get("description") or prompt_template[:48].replace("\n", " ")).strip()[:120]
        search_query = str(merged.get("search_query") or "").strip()[:120]
        creator_id = int(merged.get("creator_id") or 0)
        creator_name = str(merged.get("creator_name") or "").strip()[:80]
        enabled = int(bool(merged.get("enabled", True)))
        cmd_id = int(merged.get("id") or 0)
        now = time.time()

        with self.connect() as c:
            if cmd_id > 0:
                existing = c.execute("SELECT * FROM learned_commands WHERE id=?", (cmd_id,)).fetchone()
            else:
                existing = c.execute(
                    "SELECT * FROM learned_commands WHERE chat_id=? AND trigger=?",
                    (cid, trig),
                ).fetchone()
            if existing:
                target_id = int(existing["id"])
                c.execute(
                    """UPDATE learned_commands
                       SET chat_id=?, trigger=?, aliases=?, description=?, exec_mode=?,
                           prompt_template=?, search_query=?, enabled=?, updated_at=?
                       WHERE id=?""",
                    (cid, trig, aliases, description, exec_mode, prompt_template, search_query, enabled, now, target_id),
                )
            else:
                cur = c.execute(
                    """INSERT INTO learned_commands(
                           chat_id, trigger, aliases, description, exec_mode,
                           prompt_template, search_query, creator_id, creator_name,
                           use_count, enabled, created_at, updated_at
                       ) VALUES(?,?,?,?,?,?,?,?,?,0,?,?,?)""",
                    (
                        cid, trig, aliases, description, exec_mode,
                        prompt_template, search_query, creator_id, creator_name,
                        enabled, now, now,
                    ),
                )
                target_id = int(cur.lastrowid)
            row = dict(c.execute("SELECT * FROM learned_commands WHERE id=?", (target_id,)).fetchone())
        row["enabled"] = bool(row.get("enabled", 1))
        return row

    def delete_learned_command(
        self,
        cmd_id: int | None = None,
        *,
        chat_id: int | None = None,
        trigger: str = "",
    ) -> bool:
        with self.connect() as c:
            row = None
            if cmd_id:
                row = c.execute("SELECT * FROM learned_commands WHERE id=?", (int(cmd_id),)).fetchone()
            elif trigger:
                norm_t = re.sub(r"\s+", "", trigger.strip().lstrip("/／").lower())
                if chat_id is not None:
                    row = c.execute(
                        "SELECT * FROM learned_commands WHERE chat_id=? AND trigger=?",
                        (int(chat_id), norm_t),
                    ).fetchone()
                if not row:
                    row = c.execute(
                        "SELECT * FROM learned_commands WHERE chat_id=0 AND trigger=?",
                        (norm_t,),
                    ).fetchone()
            if not row:
                return False
            c.execute("DELETE FROM learned_commands WHERE id=?", (int(row["id"]),))
            return True

    def increment_learned_command_use(self, cmd_id: int) -> None:
        with self.connect() as c:
            c.execute("UPDATE learned_commands SET use_count=use_count+1 WHERE id=?", (int(cmd_id),))

    # ── Member Watch & Cross-Group Dossier (跨群群友监视与档案) ──
    @staticmethod
    def _hydrate_watch_row(row: dict) -> dict:
        d = dict(row)
        d["enabled"] = bool(d.get("enabled", 1))
        d["watch_messages"] = bool(d.get("watch_messages", 1))
        d["watch_rename"] = bool(d.get("watch_rename", 1))
        d["watch_membership"] = bool(d.get("watch_membership", 1))
        d["watch_comeback_hours"] = int(d.get("watch_comeback_hours") or 0)
        d["cooldown_sec"] = int(d.get("cooldown_sec") if d.get("cooldown_sec") is not None else 60)
        d["scope_chat_id"] = int(d.get("scope_chat_id") or 0)
        d["target_user_id"] = int(d.get("target_user_id") or 0)
        d["hit_count"] = int(d.get("hit_count") or 0)
        return d

    def observe_member_identity(
        self,
        *,
        user_id: int,
        user_name: str,
        username: str,
        chat_id: int,
        chat_title: str = "",
        seen_at: float | None = None,
    ) -> dict:
        """静默记录群友在全群中的最新身份、出没群与改名历史，并自动回填仅按 @username 创建的监视规则。"""
        uid = int(user_id or 0)
        ts = float(seen_at if seen_at is not None else time.time())
        clean_name = str(user_name or "").strip()[:100]
        clean_uname = str(username or "").strip().lstrip("@")[:64]
        clean_title = str(chat_title or "").strip()[:120]
        info = {
            "prev_seen_at": 0.0,
            "prev_chat_id": 0,
            "prev_chat_title": "",
            "changed": False,
            "name_changed": False,
            "username_changed": False,
            "old_user_name": "",
            "new_user_name": clean_name,
            "old_username": "",
            "new_username": clean_uname,
        }
        if uid <= 0:
            return info

        with self.connect() as c:
            row = c.execute("SELECT * FROM member_identities WHERE user_id=?", (uid,)).fetchone()
            if not row:
                # 尝试从历史 messages 表回溯其最早/最近发言时间，避免首次启用监视时误判成潜水归来
                m_prev = c.execute(
                    """SELECT MAX(created_at) AS last_ts, MIN(created_at) AS first_ts
                       FROM messages WHERE user_id=? AND created_at < ?""",
                    (uid, ts),
                ).fetchone()
                prev_ts = float((m_prev["last_ts"] if m_prev else 0) or 0.0)
                first_ts = float((m_prev["first_ts"] if m_prev else 0) or 0.0) or ts
                info["prev_seen_at"] = prev_ts
                c.execute(
                    """INSERT INTO member_identities(
                           user_id, user_name, username, last_chat_id, last_chat_title,
                           first_seen_at, last_seen_at, updated_at
                       ) VALUES(?,?,?,?,?,?,?,?)""",
                    (uid, clean_name, clean_uname, int(chat_id), clean_title, first_ts, ts, ts),
                )
            else:
                old_name = str(row["user_name"] or "").strip()
                old_uname = str(row["username"] or "").strip()
                info["prev_seen_at"] = float(row["last_seen_at"] or 0.0)
                info["prev_chat_id"] = int(row["last_chat_id"] or 0)
                info["prev_chat_title"] = str(row["last_chat_title"] or "")
                info["old_user_name"] = old_name
                info["old_username"] = old_uname

                name_changed = bool(old_name and clean_name and old_name != clean_name)
                uname_changed = bool(old_uname.lower() != clean_uname.lower() and (old_uname or clean_uname))
                if name_changed or uname_changed:
                    info["changed"] = True
                    info["name_changed"] = name_changed
                    info["username_changed"] = uname_changed
                    c.execute(
                        """INSERT INTO member_identity_history(
                               user_id, old_user_name, new_user_name, old_username, new_username,
                               chat_id, chat_title, created_at
                           ) VALUES(?,?,?,?,?,?,?,?)""",
                        (uid, old_name, clean_name or old_name, old_uname, clean_uname, int(chat_id), clean_title, ts),
                    )
                c.execute(
                    """UPDATE member_identities
                       SET user_name=?, username=?, last_chat_id=?, last_chat_title=?,
                           last_seen_at=CASE WHEN ?>last_seen_at THEN ? ELSE last_seen_at END,
                           updated_at=?
                       WHERE user_id=?""",
                    (
                        clean_name or old_name,
                        clean_uname,
                        int(chat_id) if int(chat_id) != 0 else int(row["last_chat_id"] or 0),
                        clean_title or str(row["last_chat_title"] or ""),
                        ts,
                        ts,
                        ts,
                        uid,
                    ),
                )

            # 自动将仅填了 target_username (target_user_id=0) 的监视规则回填锁死 user_id，并刷新最新昵称/用户名
            if clean_uname:
                c.execute(
                    """UPDATE member_watches
                       SET target_user_id=?,
                           target_name=CASE WHEN target_name='' THEN ? ELSE target_name END,
                           updated_at=?
                       WHERE target_user_id=0 AND lower(target_username)=?""",
                    (uid, clean_name, ts, clean_uname.lower()),
                )
            c.execute(
                """UPDATE member_watches
                   SET target_username=CASE WHEN ?<>'' THEN ? ELSE target_username END,
                       target_name=CASE WHEN target_name='' AND ?<>'' THEN ? ELSE target_name END
                   WHERE target_user_id=?""",
                (clean_uname.lower(), clean_uname.lower(), clean_name, clean_name, uid),
            )
        return info

    def list_member_watches(
        self,
        *,
        enabled_only: bool = False,
        scope_chat_id: int | None = None,
    ) -> list[dict]:
        clauses: list[str] = []
        params: list[Any] = []
        if enabled_only:
            clauses.append("enabled=1")
        if scope_chat_id is not None:
            clauses.append("(scope_chat_id=0 OR scope_chat_id=?)")
            params.append(int(scope_chat_id))
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self.connect() as c:
            rows = c.execute(
                f"SELECT * FROM member_watches {where} ORDER BY enabled DESC, last_hit_at DESC, id DESC",
                params,
            ).fetchall()
        return [self._hydrate_watch_row(dict(r)) for r in rows]

    def get_member_watch(self, watch_id: int) -> dict | None:
        with self.connect() as c:
            row = c.execute("SELECT * FROM member_watches WHERE id=?", (int(watch_id),)).fetchone()
        return self._hydrate_watch_row(dict(row)) if row else None

    def find_matching_watches(self, *, user_id: int, username: str = "", chat_id: int = 0) -> list[dict]:
        uid = int(user_id or 0)
        uname = str(username or "").strip().lstrip("@").lower()
        cid = int(chat_id or 0)
        conds: list[str] = []
        params: list[Any] = []
        if uid > 0:
            conds.append("target_user_id=?")
            params.append(uid)
        if uname:
            conds.append("lower(target_username)=?")
            params.append(uname)
        if not conds:
            return []
        scope_sql = " AND (scope_chat_id=0 OR scope_chat_id=?)" if cid != 0 else ""
        if cid != 0:
            params.append(cid)
        with self.connect() as c:
            rows = c.execute(
                f"SELECT * FROM member_watches WHERE enabled=1 AND ({' OR '.join(conds)}){scope_sql} ORDER BY id ASC",
                params,
            ).fetchall()
        return [self._hydrate_watch_row(dict(r)) for r in rows]

    def upsert_member_watch(self, spec: dict) -> dict:
        watch_id = int(spec.get("id") or 0)
        uid = int(spec.get("target_user_id") or 0)
        uname = str(spec.get("target_username") or "").strip().lstrip("@").lower()[:64]
        tname = str(spec.get("target_name") or "").strip()[:100]
        if uid <= 0 and not uname:
            raise ValueError("必须指定目标群友的 Telegram 数字 ID 或 @用户名")

        scope_cid = int(spec.get("scope_chat_id") or 0)
        mode = str(spec.get("mode") or "stealth_dm").strip().lower()
        if mode not in {"stealth_dm", "group_roast", "both"}:
            mode = "stealth_dm"
        watch_messages = int(bool(spec.get("watch_messages", True)))
        watch_rename = int(bool(spec.get("watch_rename", True)))
        watch_membership = int(bool(spec.get("watch_membership", True)))
        comeback_h = max(0, min(720, int(spec.get("watch_comeback_hours") if spec.get("watch_comeback_hours") is not None else 24)))
        keywords = str(spec.get("keywords") or "").strip()[:400]
        active_hours = str(spec.get("active_hours") or "").strip()[:60]
        roast_prompt = str(spec.get("roast_prompt") or "").strip()[:500]
        cooldown_sec = max(0, min(86400, int(spec.get("cooldown_sec") if spec.get("cooldown_sec") is not None else 60)))
        notify_ids = str(spec.get("notify_owner_ids") or "").strip()[:200]
        note = str(spec.get("note") or "").strip()[:300]
        enabled = int(bool(spec.get("enabled", True)))
        created_by = int(spec.get("created_by") or 0)
        now = time.time()

        with self.connect() as c:
            # 若只传了 @username，先尝试从历史身份/消息库自动解析 user_id 与昵称
            if uid <= 0 and uname:
                id_row = c.execute(
                    "SELECT user_id, user_name FROM member_identities WHERE lower(username)=? ORDER BY last_seen_at DESC LIMIT 1",
                    (uname,),
                ).fetchone()
                if not id_row:
                    id_row = c.execute(
                        "SELECT user_id, user_name FROM messages WHERE lower(username)=? AND user_id>0 ORDER BY created_at DESC LIMIT 1",
                        (uname,),
                    ).fetchone()
                if id_row:
                    uid = int(id_row["user_id"] or 0)
                    if not tname:
                        tname = str(id_row["user_name"] or "").strip()[:100]
            elif uid > 0 and (not tname or not uname):
                id_row = c.execute(
                    "SELECT user_name, username FROM member_identities WHERE user_id=?",
                    (uid,),
                ).fetchone()
                if not id_row:
                    id_row = c.execute(
                        "SELECT user_name, username FROM messages WHERE user_id=? ORDER BY created_at DESC LIMIT 1",
                        (uid,),
                    ).fetchone()
                if id_row:
                    if not tname:
                        tname = str(id_row["user_name"] or "").strip()[:100]
                    if not uname:
                        uname = str(id_row["username"] or "").strip().lstrip("@").lower()[:64]

            existing = None
            if watch_id > 0:
                existing = c.execute("SELECT * FROM member_watches WHERE id=?", (watch_id,)).fetchone()
            else:
                if uid > 0:
                    existing = c.execute(
                        "SELECT * FROM member_watches WHERE target_user_id=? AND scope_chat_id=? LIMIT 1",
                        (uid, scope_cid),
                    ).fetchone()
                if not existing and uname:
                    existing = c.execute(
                        "SELECT * FROM member_watches WHERE lower(target_username)=? AND scope_chat_id=? LIMIT 1",
                        (uname, scope_cid),
                    ).fetchone()

            if existing:
                target_id = int(existing["id"])
                c.execute(
                    """UPDATE member_watches
                       SET target_user_id=?, target_username=?, target_name=?, scope_chat_id=?,
                           mode=?, watch_messages=?, watch_rename=?, watch_membership=?,
                           watch_comeback_hours=?, keywords=?, active_hours=?, roast_prompt=?,
                           cooldown_sec=?, notify_owner_ids=?, note=?, enabled=?, updated_at=?
                       WHERE id=?""",
                    (
                        uid or int(existing["target_user_id"] or 0),
                        uname or str(existing["target_username"] or ""),
                        tname or str(existing["target_name"] or ""),
                        scope_cid,
                        mode,
                        watch_messages,
                        watch_rename,
                        watch_membership,
                        comeback_h,
                        keywords,
                        active_hours,
                        roast_prompt,
                        cooldown_sec,
                        notify_ids,
                        note,
                        enabled,
                        now,
                        target_id,
                    ),
                )
            else:
                cur = c.execute(
                    """INSERT INTO member_watches(
                           target_user_id, target_username, target_name, scope_chat_id,
                           mode, watch_messages, watch_rename, watch_membership,
                           watch_comeback_hours, keywords, active_hours, roast_prompt,
                           cooldown_sec, notify_owner_ids, note, enabled,
                           hit_count, last_hit_at, last_dm_at, last_roast_at,
                           created_by, created_at, updated_at
                       ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,0,0,0,?,?,?)""",
                    (
                        uid, uname, tname, scope_cid,
                        mode, watch_messages, watch_rename, watch_membership,
                        comeback_h, keywords, active_hours, roast_prompt,
                        cooldown_sec, notify_ids, note, enabled,
                        created_by, now, now,
                    ),
                )
                target_id = int(cur.lastrowid)
            row = dict(c.execute("SELECT * FROM member_watches WHERE id=?", (target_id,)).fetchone())
        return self._hydrate_watch_row(row)

    def delete_member_watch(
        self,
        watch_id: int | None = None,
        *,
        target_user_id: int = 0,
        target_username: str = "",
        query: str = "",
        created_by: int | None = None,
    ) -> dict | None:
        cb_sql = " AND created_by=?" if created_by is not None else ""
        cb_arg = (int(created_by),) if created_by is not None else ()
        with self.connect() as c:
            row = None
            if watch_id and int(watch_id) > 0:
                row = c.execute(f"SELECT * FROM member_watches WHERE id=?{cb_sql}", (int(watch_id),) + cb_arg).fetchone()
            if not row and int(target_user_id or 0) > 0:
                row = c.execute(
                    f"SELECT * FROM member_watches WHERE target_user_id=?{cb_sql} ORDER BY id DESC LIMIT 1",
                    (int(target_user_id),) + cb_arg,
                ).fetchone()
            uname = str(target_username or "").strip().lstrip("@").lower()
            if not row and uname:
                row = c.execute(
                    f"SELECT * FROM member_watches WHERE lower(target_username)=?{cb_sql} ORDER BY id DESC LIMIT 1",
                    (uname,) + cb_arg,
                ).fetchone()
            q = str(query or "").strip()
            if not row and q:
                q_clean = q.lstrip("#@").strip()
                if q_clean.isdigit():
                    num = int(q_clean)
                    row = c.execute(
                        f"SELECT * FROM member_watches WHERE (id=? OR target_user_id=?){cb_sql} ORDER BY id DESC LIMIT 1",
                        (num, num) + cb_arg,
                    ).fetchone()
                if not row:
                    low = q_clean.lower()
                    row = c.execute(
                        f"""SELECT * FROM member_watches
                           WHERE (lower(target_username)=? OR lower(target_name)=? OR lower(target_name) LIKE ?){cb_sql}
                           ORDER BY id DESC LIMIT 1""",
                        (low, low, f"%{low}%") + cb_arg,
                    ).fetchone()
            if not row:
                return None
            removed = self._hydrate_watch_row(dict(row))
            c.execute("DELETE FROM member_watches WHERE id=?", (int(row["id"]),))
            return removed

    def touch_member_watch_hit(
        self,
        watch_id: int,
        *,
        now: float | None = None,
        dm_sent: bool = False,
        roast_sent: bool = False,
    ) -> None:
        ts = float(now if now is not None else time.time())
        sets = ["hit_count = hit_count + 1", "last_hit_at = ?"]
        params: list[Any] = [ts]
        if dm_sent:
            sets.append("last_dm_at = ?")
            params.append(ts)
        if roast_sent:
            sets.append("last_roast_at = ?")
            params.append(ts)
        params.append(int(watch_id))
        with self.connect() as c:
            c.execute(f"UPDATE member_watches SET {', '.join(sets)} WHERE id=?", params)

    def record_watch_event(
        self,
        *,
        watch_id: int,
        event_type: str,
        target_user_id: int,
        target_name: str,
        target_username: str,
        chat_id: int,
        chat_title: str,
        message_id: int = 0,
        summary: str = "",
        raw_text: str = "",
        action_taken: str = "logged",
        created_at: float | None = None,
    ) -> int:
        ts = float(created_at if created_at is not None else time.time())
        with self.connect() as c:
            cur = c.execute(
                """INSERT INTO watch_events(
                       watch_id, event_type, target_user_id, target_name, target_username,
                       chat_id, chat_title, message_id, summary, raw_text, action_taken, created_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    int(watch_id or 0),
                    str(event_type or "message")[:32],
                    int(target_user_id or 0),
                    str(target_name or "")[:100],
                    str(target_username or "").lstrip("@")[:64],
                    int(chat_id or 0),
                    str(chat_title or "")[:120],
                    int(message_id or 0),
                    str(summary or "")[:400],
                    str(raw_text or "")[:1000],
                    str(action_taken or "logged")[:40],
                    ts,
                ),
            )
            eid = int(cur.lastrowid)
            # 控制日志表规模，防止长期无限膨胀
            c.execute("DELETE FROM watch_events WHERE id <= ?", (max(0, eid - 5000),))
        return eid

    def list_watch_events(
        self,
        *,
        watch_id: int | None = None,
        target_user_id: int | None = None,
        event_type: str = "",
        limit: int = 80,
    ) -> list[dict]:
        clauses: list[str] = []
        params: list[Any] = []
        if watch_id is not None and int(watch_id) > 0:
            clauses.append("watch_id=?")
            params.append(int(watch_id))
        if target_user_id is not None and int(target_user_id) > 0:
            clauses.append("target_user_id=?")
            params.append(int(target_user_id))
        if event_type and event_type != "all":
            clauses.append("event_type=?")
            params.append(event_type.strip())
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(max(1, min(300, int(limit))))
        with self.connect() as c:
            rows = c.execute(
                f"SELECT * FROM watch_events {where} ORDER BY id DESC LIMIT ?",
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def clear_watch_events(self, watch_id: int | None = None) -> int:
        with self.connect() as c:
            if watch_id is not None and int(watch_id) > 0:
                cur = c.execute("DELETE FROM watch_events WHERE watch_id=?", (int(watch_id),))
            else:
                cur = c.execute("DELETE FROM watch_events")
            return int(cur.rowcount or 0)

    def search_known_members(self, query: str = "", *, limit: int = 30) -> list[dict]:
        """跨全群聚合已知群友列表（昵称、@username、活跃群数、消息数与最近出现时间），供后台选人与口语目标定位。"""
        q = str(query or "").strip().lstrip("@").lower()
        lim = max(1, min(100, int(limit)))
        with self.connect() as c:
            # 聚合所有非机器人真人群友的跨群统计
            rows = c.execute(
                """SELECT m.user_id,
                          COALESCE(NULLIF(mi.user_name, ''), MAX(m.user_name)) AS user_name,
                          COALESCE(NULLIF(mi.username, ''), MAX(m.username)) AS username,
                          COUNT(*) AS msg_count,
                          COUNT(DISTINCT CASE WHEN m.chat_id < 0 THEN m.chat_id END) AS group_count,
                          MAX(m.created_at) AS last_seen_at,
                          COALESCE(mi.last_chat_id, 0) AS last_chat_id,
                          COALESCE(mi.last_chat_title, '') AS last_chat_title
                   FROM messages m
                   LEFT JOIN member_identities mi ON mi.user_id = m.user_id
                   WHERE m.user_id > 0 AND m.is_bot = 0
                   GROUP BY m.user_id
                   ORDER BY last_seen_at DESC
                   LIMIT 500"""
            ).fetchall()
            # 补充仅有身份记录但尚无消息的成员（如刚入群）
            seen_uids = {int(r["user_id"]) for r in rows}
            id_only = c.execute(
                "SELECT * FROM member_identities WHERE user_id > 0 ORDER BY last_seen_at DESC LIMIT 200"
            ).fetchall()
            # 补充每个用户最新消息所在群和最新名称（因为 MAX(user_name) 不是按时间取的）
            watched_uids = {
                int(r[0])
                for r in c.execute("SELECT DISTINCT target_user_id FROM member_watches WHERE enabled=1 AND target_user_id>0").fetchall()
            }
            alias_map: dict[int, str] = {}
            for pr in c.execute("SELECT user_id, aliases FROM member_profiles WHERE aliases<>''").fetchall():
                u = int(pr["user_id"])
                al = str(pr["aliases"] or "").strip()
                if al:
                    alias_map[u] = (alias_map.get(u, "") + " " + al).strip()

        items: list[dict] = []
        for r in rows:
            uid = int(r["user_id"])
            items.append(
                {
                    "user_id": uid,
                    "user_name": str(r["user_name"] or ""),
                    "username": str(r["username"] or ""),
                    "aliases": alias_map.get(uid, ""),
                    "msg_count": int(r["msg_count"] or 0),
                    "group_count": int(r["group_count"] or 0),
                    "last_seen_at": float(r["last_seen_at"] or 0.0),
                    "last_chat_id": int(r["last_chat_id"] or 0),
                    "last_chat_title": str(r["last_chat_title"] or ""),
                    "watched": uid in watched_uids,
                }
            )
        for r in id_only:
            uid = int(r["user_id"])
            if uid in seen_uids:
                continue
            items.append(
                {
                    "user_id": uid,
                    "user_name": str(r["user_name"] or ""),
                    "username": str(r["username"] or ""),
                    "aliases": alias_map.get(uid, ""),
                    "msg_count": 0,
                    "group_count": 1 if int(r["last_chat_id"] or 0) < 0 else 0,
                    "last_seen_at": float(r["last_seen_at"] or 0.0),
                    "last_chat_id": int(r["last_chat_id"] or 0),
                    "last_chat_title": str(r["last_chat_title"] or ""),
                    "watched": uid in watched_uids,
                }
            )

        if q:
            scored: list[tuple[int, float, dict]] = []
            for it in items:
                uid_s = str(it["user_id"])
                un = it["username"].lower()
                nm = it["user_name"].lower()
                al = it["aliases"].lower()
                score = 0
                if q == uid_s or q == un:
                    score = 100
                elif q == nm:
                    score = 90
                elif un and q in un:
                    score = 75
                elif nm and q in nm:
                    score = 65
                elif al and q in al:
                    score = 50
                elif q in uid_s:
                    score = 40
                if score > 0:
                    scored.append((score, it["last_seen_at"], it))
            scored.sort(key=lambda x: (-x[0], -x[1]))
            return [x[2] for x in scored[:lim]]
        items.sort(key=lambda x: (-x["last_seen_at"], -x["msg_count"]))
        return items[:lim]

    def resolve_member_target(self, query: str) -> dict | None:
        """按数字 ID、@username、昵称或已学花名跨全群精准定位一名群友。"""
        q = str(query or "").strip()
        if not q:
            return None
        q_clean = q.lstrip("@").strip()
        if q_clean.isdigit():
            uid = int(q_clean)
            hits = self.search_known_members(q_clean, limit=5)
            for h in hits:
                if int(h["user_id"]) == uid:
                    return h
            return {"user_id": uid, "user_name": "", "username": "", "msg_count": 0, "group_count": 0, "last_seen_at": 0.0}
        hits = self.search_known_members(q_clean, limit=5)
        if hits:
            return hits[0]
        # 兜底查历史曾用名表
        low = q_clean.lower()
        with self.connect() as c:
            hr = c.execute(
                """SELECT user_id, new_user_name, new_username
                   FROM member_identity_history
                   WHERE lower(old_username)=? OR lower(new_username)=?
                      OR lower(old_user_name) LIKE ? OR lower(new_user_name) LIKE ?
                   ORDER BY id DESC LIMIT 1""",
                (low, low, f"%{low}%", f"%{low}%"),
            ).fetchone()
        if hr:
            return self.resolve_member_target(str(hr["user_id"]))
        return None

    def get_member_dossier(
        self,
        *,
        user_id: int = 0,
        username: str = "",
        query: str = "",
        chat_id: int | None = None,
        keyword: str = "",
        recent_limit: int = 25,
    ) -> dict | None:
        """跨柴柴全部群聊聚合某位群友的完整动态档案（出没群、发言流水、24h 作息、改名记录、常聊对象、画像与监视状态）。"""
        uid = int(user_id or 0)
        uname = str(username or "").strip().lstrip("@").lower()
        if uid <= 0:
            resolved = self.resolve_member_target(uname or query)
            if not resolved:
                return None
            uid = int(resolved["user_id"] or 0)
            if not uname:
                uname = str(resolved.get("username") or "").lstrip("@").lower()
        if uid <= 0:
            return None

        lim = max(1, min(100, int(recent_limit)))
        kw = str(keyword or "").strip().lower()
        with self.connect() as c:
            id_row = c.execute("SELECT * FROM member_identities WHERE user_id=?", (uid,)).fetchone()
            latest_msg = c.execute(
                "SELECT user_name, username, chat_id, chat_title, created_at FROM messages WHERE user_id=? ORDER BY created_at DESC LIMIT 1",
                (uid,),
            ).fetchone()
            first_msg = c.execute(
                "SELECT MIN(created_at) AS first_at, COUNT(*) AS total_cnt FROM messages WHERE user_id=?",
                (uid,),
            ).fetchone()
            total_msgs = int((first_msg["total_cnt"] if first_msg else 0) or 0)
            first_seen = float(
                (id_row["first_seen_at"] if id_row and id_row["first_seen_at"] else 0)
                or (first_msg["first_at"] if first_msg and first_msg["first_at"] else 0)
                or 0.0
            )
            last_seen = max(
                float((id_row["last_seen_at"] if id_row else 0) or 0.0),
                float((latest_msg["created_at"] if latest_msg else 0) or 0.0),
            )
            disp_name = (
                str(id_row["user_name"] or "").strip() if id_row else ""
            ) or (str(latest_msg["user_name"] or "").strip() if latest_msg else "")
            disp_uname = (
                str(id_row["username"] or "").strip() if id_row else ""
            ) or (str(latest_msg["username"] or "").strip() if latest_msg else "") or uname
            last_cid = int(
                (latest_msg["chat_id"] if latest_msg else 0)
                or (id_row["last_chat_id"] if id_row else 0)
                or 0
            )
            last_ctitle = (
                str(latest_msg["chat_title"] or "").strip() if latest_msg else ""
            ) or (str(id_row["last_chat_title"] or "").strip() if id_row else "")

            # 各群出没分布（跨柴柴所有群！）
            chat_rows = c.execute(
                """SELECT m.chat_id,
                          COALESCE(NULLIF(cs.title, ''), NULLIF(MAX(m.chat_title), ''), CAST(m.chat_id AS TEXT)) AS chat_title,
                          COUNT(*) AS msg_count,
                          MAX(m.created_at) AS last_at,
                          MIN(m.created_at) AS first_at
                   FROM messages m
                   LEFT JOIN chat_settings cs ON cs.chat_id = m.chat_id
                   WHERE m.user_id=? AND m.chat_id < 0
                   GROUP BY m.chat_id
                   ORDER BY last_at DESC""",
                (uid,),
            ).fetchall()
            chats = [dict(r) for r in chat_rows]

            # 近 30 天活跃天数 & 24 小时作息热力
            cutoff_30d = time.time() - 30 * 86400
            ts_rows = c.execute(
                "SELECT day, created_at FROM messages WHERE user_id=? AND chat_id < 0 AND created_at >= ?",
                (uid, cutoff_30d),
            ).fetchall()
            hourly = [0] * 24
            active_days_set: set[str] = set()
            for r in ts_rows:
                if r["day"]:
                    active_days_set.add(str(r["day"]))
                try:
                    h = datetime.fromtimestamp(float(r["created_at"]), self.tz).hour
                    hourly[h] += 1
                except Exception:
                    pass

            # 常回复互动对象 Top 5（跨全群）
            contact_rows = c.execute(
                """SELECT reply_to_user, COUNT(*) AS cnt
                   FROM messages
                   WHERE user_id=? AND chat_id < 0 AND reply_to_user <> ''
                   GROUP BY reply_to_user
                   ORDER BY cnt DESC
                   LIMIT 6""",
                (uid,),
            ).fetchall()
            top_contacts = [{"name": str(r["reply_to_user"]), "count": int(r["cnt"])} for r in contact_rows]

            # 改名 / 换用户名历史
            hist_rows = c.execute(
                "SELECT * FROM member_identity_history WHERE user_id=? ORDER BY id DESC LIMIT 15",
                (uid,),
            ).fetchall()
            identity_history = [dict(r) for r in hist_rows]

            # 跨群柴柴性格画像
            prof_rows = c.execute(
                """SELECT mp.*, COALESCE(NULLIF(cs.title, ''), CAST(mp.chat_id AS TEXT)) AS chat_title
                   FROM member_profiles mp
                   LEFT JOIN chat_settings cs ON cs.chat_id = mp.chat_id
                   WHERE mp.user_id=?
                   ORDER BY mp.updated_at DESC""",
                (uid,),
            ).fetchall()
            profiles = [dict(r) for r in prof_rows]

            # 当前关联的监视规则
            watch_rows = c.execute(
                """SELECT * FROM member_watches
                   WHERE target_user_id=? OR (?<>'' AND lower(target_username)=?)
                   ORDER BY enabled DESC, id DESC""",
                (uid, disp_uname.lower(), disp_uname.lower()),
            ).fetchall()
            watches = [self._hydrate_watch_row(dict(r)) for r in watch_rows]

            # 跨全群近期发言流水（支持按单群 / 关键词筛选）
            msg_clauses = ["m.user_id=?", "m.chat_id < 0"]
            msg_params: list[Any] = [uid]
            if chat_id is not None and int(chat_id) != 0:
                msg_clauses.append("m.chat_id=?")
                msg_params.append(int(chat_id))
            if kw:
                msg_clauses.append("lower(m.text) LIKE ?")
                msg_params.append(f"%{kw}%")
            msg_params.append(lim)
            rec_rows = c.execute(
                f"""SELECT m.id, m.day, m.chat_id,
                           COALESCE(NULLIF(cs.title, ''), NULLIF(m.chat_title, ''), CAST(m.chat_id AS TEXT)) AS chat_title,
                           m.message_id, m.thread_id, m.text, m.reply_to_user, m.reply_to_text, m.created_at
                    FROM messages m
                    LEFT JOIN chat_settings cs ON cs.chat_id = m.chat_id
                    WHERE {' AND '.join(msg_clauses)}
                    ORDER BY m.created_at DESC
                    LIMIT ?""",
                msg_params,
            ).fetchall()
            recent_messages = [dict(r) for r in rec_rows]

            ev_rows = c.execute(
                "SELECT * FROM watch_events WHERE target_user_id=? ORDER BY id DESC LIMIT 15",
                (uid,),
            ).fetchall()
            watch_events = [dict(r) for r in ev_rows]

        # 计算高峰活跃时段
        ranked_hours = sorted([(cnt, h) for h, cnt in enumerate(hourly) if cnt > 0], reverse=True)
        peak_hours = [f"{h:02d}:00–{(h + 1) % 24:02d}:00 ({cnt}条)" for cnt, h in ranked_hours[:3]]
        late_night_cnt = sum(hourly[0:6])
        total_30d = sum(hourly)

        return {
            "identity": {
                "user_id": uid,
                "user_name": disp_name or f"用户{uid}",
                "username": disp_uname,
                "first_seen_at": first_seen,
                "last_seen_at": last_seen,
                "last_chat_id": last_cid,
                "last_chat_title": last_ctitle,
            },
            "total_messages": total_msgs,
            "recent_30d_messages": total_30d,
            "active_days_30d": len(active_days_set),
            "late_night_ratio": round(late_night_cnt / total_30d, 2) if total_30d else 0.0,
            "chats": chats,
            "hourly_activity": hourly,
            "peak_hours": peak_hours,
            "top_contacts": top_contacts,
            "identity_history": identity_history,
            "profiles": profiles,
            "watches": watches,
            "recent_messages": recent_messages,
            "watch_events": watch_events,
        }

    # ── Dynamic User Permissions (Owner-Delegated Grants) ───
    @staticmethod
    def _decode_perm_row(row: sqlite3.Row | dict | None) -> dict | None:
        if not row:
            return None
        d = dict(row)
        try:
            raw_p = json.loads(str(d.get("perms_json") or "[]"))
            perms = [str(x).strip().lower() for x in raw_p if str(x).strip()] if isinstance(raw_p, list) else []
        except Exception:
            perms = []
        d["perms"] = list(dict.fromkeys(perms))
        return d

    def list_user_permissions(self, *, scope_chat_id: int | None = None, limit: int = 200) -> list[dict]:
        lim = max(1, min(500, int(limit or 200)))
        with self.connect() as c:
            if scope_chat_id is not None:
                rows = c.execute(
                    "SELECT * FROM user_permissions WHERE scope_chat_id IN (0, ?) ORDER BY updated_at DESC, id DESC LIMIT ?",
                    (int(scope_chat_id), lim),
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT * FROM user_permissions ORDER BY updated_at DESC, id DESC LIMIT ?",
                    (lim,),
                ).fetchall()
        return [d for r in rows if (d := self._decode_perm_row(r))]

    def get_user_permission_by_id(self, grant_id: int) -> dict | None:
        with self.connect() as c:
            row = c.execute("SELECT * FROM user_permissions WHERE id=?", (int(grant_id),)).fetchone()
        return self._decode_perm_row(row)

    def find_user_permission(
        self,
        *,
        user_id: int = 0,
        username: str = "",
        scope_chat_id: int | None = None,
    ) -> list[dict]:
        uid = int(user_id or 0)
        un = str(username or "").strip().lstrip("@").lower()
        clauses: list[str] = []
        params: list[Any] = []
        id_parts: list[str] = []
        if uid > 0:
            id_parts.append("user_id=?")
            params.append(uid)
        if un:
            id_parts.append("lower(username)=?")
            params.append(un)
        if not id_parts:
            return []
        clauses.append("(" + " OR ".join(id_parts) + ")")
        if scope_chat_id is not None:
            clauses.append("scope_chat_id=?")
            params.append(int(scope_chat_id))
        with self.connect() as c:
            rows = c.execute(
                f"SELECT * FROM user_permissions WHERE {' AND '.join(clauses)} ORDER BY scope_chat_id ASC, id DESC",
                params,
            ).fetchall()
        return [d for r in rows if (d := self._decode_perm_row(r))]

    def get_effective_user_permissions(
        self,
        *,
        user_id: int = 0,
        username: str = "",
        chat_id: int = 0,
    ) -> set[str]:
        uid = int(user_id or 0)
        un = str(username or "").strip().lstrip("@").lower()
        cid = int(chat_id or 0)
        if uid <= 0 and not un:
            return set()
        id_parts: list[str] = []
        params: list[Any] = []
        if uid > 0:
            id_parts.append("user_id=?")
            params.append(uid)
        if un:
            id_parts.append("lower(username)=?")
            params.append(un)
        with self.connect() as c:
            if cid < 0:
                rows = c.execute(
                    f"SELECT * FROM user_permissions WHERE ({' OR '.join(id_parts)}) AND scope_chat_id IN (0, ?)",
                    params + [cid],
                ).fetchall()
            else:
                rows = c.execute(
                    f"SELECT * FROM user_permissions WHERE ({' OR '.join(id_parts)})",
                    params,
                ).fetchall()
            perms: set[str] = set()
            to_bind: list[int] = []
            for r in rows:
                d = self._decode_perm_row(r)
                if not d:
                    continue
                perms.update(d.get("perms") or [])
                if uid > 0 and int(d.get("user_id") or 0) <= 0 and un and str(d.get("username") or "").lower() == un:
                    to_bind.append(int(d["id"]))
            if to_bind and uid > 0:
                now = time.time()
                for gid in to_bind:
                    c.execute(
                        "UPDATE user_permissions SET user_id=?, updated_at=? WHERE id=? AND user_id<=0",
                        (uid, now, gid),
                    )
        return perms

    def upsert_user_permission(
        self,
        *,
        grant_id: int = 0,
        user_id: int = 0,
        username: str = "",
        user_name: str = "",
        scope_chat_id: int = 0,
        scope_chat_title: str = "",
        perms: list[str] | set[str] | tuple[str, ...],
        mode: str = "add",
        note: str = "",
        granted_by: int = 0,
    ) -> dict | None:
        uid = int(user_id or 0)
        un = str(username or "").strip().lstrip("@").lower()
        disp = str(user_name or "").strip()[:80]
        scid = int(scope_chat_id or 0)
        stitle = str(scope_chat_title or "").strip()[:120]
        clean_perms = list(dict.fromkeys(str(x).strip().lower() for x in (perms or []) if str(x).strip()))
        now = time.time()
        with self.connect() as c:
            existing = None
            if int(grant_id or 0) > 0:
                existing = c.execute("SELECT * FROM user_permissions WHERE id=?", (int(grant_id),)).fetchone()
            if not existing:
                if uid > 0:
                    existing = c.execute(
                        "SELECT * FROM user_permissions WHERE user_id=? AND scope_chat_id=? LIMIT 1",
                        (uid, scid),
                    ).fetchone()
                if not existing and un:
                    existing = c.execute(
                        "SELECT * FROM user_permissions WHERE lower(username)=? AND scope_chat_id=? LIMIT 1",
                        (un, scid),
                    ).fetchone()
            if existing:
                old = self._decode_perm_row(existing) or {}
                old_perms = list(old.get("perms") or [])
                if mode == "replace":
                    merged = clean_perms
                elif mode == "remove":
                    rm = set(clean_perms)
                    merged = [p for p in old_perms if p not in rm]
                else:
                    merged = list(dict.fromkeys(old_perms + clean_perms))
                if not merged:
                    c.execute("DELETE FROM user_permissions WHERE id=?", (int(existing["id"]),))
                    return None
                final_uid = uid if uid > 0 else int(old.get("user_id") or 0)
                final_un = un or str(old.get("username") or "").lower()
                final_name = disp or str(old.get("user_name") or "") or (f"@{final_un}" if final_un else f"用户{final_uid}")
                final_scid = scid if int(grant_id or 0) > 0 else int(old.get("scope_chat_id") or 0)
                final_stitle = stitle if final_scid != 0 else ""
                if final_scid != 0 and not final_stitle:
                    final_stitle = str(old.get("scope_chat_title") or "")
                final_note = str(note if note != "" else old.get("note") or "").strip()[:200]
                c.execute(
                    """UPDATE user_permissions
                       SET user_id=?, username=?, user_name=?, scope_chat_id=?, scope_chat_title=?,
                           perms_json=?, note=?, updated_at=?
                       WHERE id=?""",
                    (
                        final_uid,
                        final_un,
                        final_name,
                        final_scid,
                        final_stitle,
                        json.dumps(merged, ensure_ascii=False),
                        final_note,
                        now,
                        int(existing["id"]),
                    ),
                )
                row = c.execute("SELECT * FROM user_permissions WHERE id=?", (int(existing["id"]),)).fetchone()
                return self._decode_perm_row(row)

            if mode == "remove" or not clean_perms:
                return None
            if uid <= 0 and not un:
                raise ValueError("必须提供群友的 user_id 或 @username")
            final_name = disp or (f"@{un}" if un else f"用户{uid}")
            cur = c.execute(
                """INSERT INTO user_permissions
                   (user_id, username, user_name, scope_chat_id, scope_chat_title, perms_json, note, granted_by, created_at, updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (
                    uid,
                    un,
                    final_name,
                    scid,
                    stitle if scid != 0 else "",
                    json.dumps(clean_perms, ensure_ascii=False),
                    str(note or "").strip()[:200],
                    int(granted_by or 0),
                    now,
                    now,
                ),
            )
            row = c.execute("SELECT * FROM user_permissions WHERE id=?", (int(cur.lastrowid),)).fetchone()
            return self._decode_perm_row(row)

    def revoke_user_permissions(
        self,
        *,
        user_id: int = 0,
        username: str = "",
        scope_chat_id: int | None = None,
        perms: list[str] | set[str] | None = None,
    ) -> int:
        """收回指定用户全部或部分权限，返回受影响记录条数。"""
        recs = self.find_user_permission(user_id=user_id, username=username, scope_chat_id=scope_chat_id)
        if not recs:
            return 0
        rm_set = {str(x).strip().lower() for x in (perms or []) if str(x).strip()} if perms else None
        changed = 0
        now = time.time()
        with self.connect() as c:
            for r in recs:
                gid = int(r["id"])
                if not rm_set:
                    c.execute("DELETE FROM user_permissions WHERE id=?", (gid,))
                    changed += 1
                else:
                    old_p = list(r.get("perms") or [])
                    kept = [p for p in old_p if p not in rm_set]
                    if len(kept) == len(old_p):
                        continue
                    if not kept:
                        c.execute("DELETE FROM user_permissions WHERE id=?", (gid,))
                    else:
                        c.execute(
                            "UPDATE user_permissions SET perms_json=?, updated_at=? WHERE id=?",
                            (json.dumps(kept, ensure_ascii=False), now, gid),
                        )
                    changed += 1
        return changed

    def delete_user_permission(self, grant_id: int) -> bool:
        with self.connect() as c:
            cur = c.execute("DELETE FROM user_permissions WHERE id=?", (int(grant_id),))
            return cur.rowcount > 0

    # ── Human Soul 2.0: User Relationships, Affinity & Pending Care ──
    @staticmethod
    def _decode_relationship_row(row: sqlite3.Row | None, *, now: float | None = None) -> dict | None:
        if row is None:
            return None
        d = dict(row)
        ts = float(now if now is not None else time.time())
        try:
            moments = json.loads(str(d.get("warm_moments_json") or "[]"))
            if not isinstance(moments, list):
                moments = []
        except Exception:
            moments = []
        try:
            cares_raw = json.loads(str(d.get("pending_care_json") or "[]"))
            if not isinstance(cares_raw, list):
                cares_raw = []
        except Exception:
            cares_raw = []
        cares = [
            c
            for c in cares_raw
            if isinstance(c, dict) and (float(c.get("expires_at") or 0.0) <= 0 or float(c.get("expires_at") or 0.0) >= ts)
        ]
        d["warm_moments"] = moments[-6:]
        d["pending_care"] = cares[-4:]
        return d

    def get_relationship(self, chat_id: int, user_id: int, *, now: float | None = None) -> dict | None:
        if not user_id:
            return None
        with self.connect() as c:
            row = c.execute(
                "SELECT * FROM user_relationships WHERE chat_id=? AND user_id=?",
                (int(chat_id), int(user_id)),
            ).fetchone()
            return self._decode_relationship_row(row, now=now)

    def get_user_relationship_summary(self, user_id: int, *, now: float | None = None) -> dict:
        """汇总同一位用户在跨群/私聊的羁绊总览、最近专属称呼与有效未完牵挂。"""
        if not user_id:
            return {}
        ts = float(now if now is not None else time.time())
        with self.connect() as c:
            rows = c.execute(
                "SELECT * FROM user_relationships WHERE user_id=? ORDER BY updated_at DESC",
                (int(user_id),),
            ).fetchall()
        if not rows:
            return {}
        total_aff = 0
        total_cnt = 0
        max_streak = 0
        last_at = 0.0
        pet_name = ""
        cares: list[dict] = []
        seen_cid: set[str] = set()
        for r in rows:
            d = self._decode_relationship_row(r, now=ts) or {}
            total_aff += int(d.get("affinity") or 0)
            total_cnt += int(d.get("interactions_count") or 0)
            max_streak = max(max_streak, int(d.get("streak_days") or 0))
            last_at = max(last_at, float(d.get("last_interaction_at") or 0.0))
            if not pet_name and str(d.get("pet_name") or "").strip():
                pet_name = str(d.get("pet_name") or "").strip()
            for item in d.get("pending_care") or []:
                ck = str(item.get("id") or item.get("summary") or "")
                if ck and ck not in seen_cid:
                    seen_cid.add(ck)
                    cares.append(item)
        return {
            "user_id": int(user_id),
            "total_affinity": total_aff,
            "total_interactions": total_cnt,
            "max_streak": max_streak,
            "last_interaction_at": last_at,
            "pet_name": pet_name,
            "pending_care": cares[:4],
        }

    def touch_relationship(
        self,
        *,
        chat_id: int,
        user_id: int,
        user_name: str,
        username: str = "",
        affinity_delta: int = 2,
        user_mood: str = "neutral",
        warm_moment: str = "",
        consume_care_ids: list[str] | None = None,
        gain_cooldown_sec: float = 45.0,
        now: float | None = None,
    ) -> dict | None:
        """原子记录一次真实互动：防刷增长亲密度、统计连续天数、记暖心瞬间并核销已回访牵挂。"""
        if not user_id:
            return None
        ts = float(now if now is not None else time.time())
        today = self.day_key(ts)
        yesterday = self.day_key(ts - 86400.0)
        cid = int(chat_id)
        uid = int(user_id)
        disp = str(user_name or "").strip()[:64] or f"用户{uid}"
        un = str(username or "").strip().lstrip("@").lower()[:64]
        consume_set = {str(x) for x in (consume_care_ids or []) if x}

        with self.connect() as c:
            row = c.execute(
                "SELECT * FROM user_relationships WHERE chat_id=? AND user_id=?",
                (cid, uid),
            ).fetchone()
            old = self._decode_relationship_row(row, now=ts) if row else None
            if old:
                prev_aff = int(old.get("affinity") or 0)
                prev_cnt = int(old.get("interactions_count") or 0)
                prev_streak = int(old.get("streak_days") or 0)
                prev_day = str(old.get("last_day") or "")
                prev_gain_at = float(old.get("last_affinity_gain_at") or 0.0)
                pet_name = str(old.get("pet_name") or "")
                moments = list(old.get("warm_moments") or [])
                cares = list(old.get("pending_care") or [])
            else:
                prev_aff = 0
                prev_cnt = 0
                prev_streak = 0
                prev_day = ""
                prev_gain_at = 0.0
                pet_name = ""
                moments = []
                cares = []

            # 连续互动天数更新
            if prev_day == today:
                streak = max(1, prev_streak)
            elif prev_day == yesterday:
                streak = prev_streak + 1
            else:
                streak = 1

            # 亲密度增减（45 秒防刷冷却；每天首次互动额外 +3 连击暖心加成）
            delta = int(affinity_delta or 0)
            new_gain_at = prev_gain_at
            if delta > 0:
                if prev_gain_at <= 0 or (ts - prev_gain_at) >= float(gain_cooldown_sec):
                    daily_bonus = 3 if (prev_day != today and prev_cnt > 0) else 0
                    new_aff = max(0, prev_aff + min(12, delta) + daily_bonus)
                    new_gain_at = ts
                else:
                    new_aff = prev_aff
            else:
                new_aff = max(0, prev_aff + delta)

            if warm_moment and str(warm_moment).strip():
                note_s = str(warm_moment).strip()[:64]
                if not moments or str(moments[-1].get("note") or "") != note_s:
                    moments.append({"day": today, "note": note_s, "ts": ts})
                    moments = moments[-6:]

            if consume_set:
                cares = [item for item in cares if str(item.get("id") or "") not in consume_set]

            mood_clean = str(user_mood or "neutral").strip()[:24] or "neutral"
            mood_at = ts if mood_clean != "neutral" else float((old or {}).get("last_mood_at") or 0.0)
            final_mood = mood_clean if mood_clean != "neutral" else str((old or {}).get("last_user_mood") or "neutral")

            c.execute(
                """INSERT INTO user_relationships(
                    chat_id, user_id, user_name, username, pet_name, affinity, interactions_count,
                    streak_days, last_day, last_interaction_at, last_affinity_gain_at,
                    last_user_mood, last_mood_at, warm_moments_json, pending_care_json, updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(chat_id, user_id) DO UPDATE SET
                    user_name=excluded.user_name,
                    username=CASE WHEN excluded.username!='' THEN excluded.username ELSE user_relationships.username END,
                    affinity=excluded.affinity,
                    interactions_count=excluded.interactions_count,
                    streak_days=excluded.streak_days,
                    last_day=excluded.last_day,
                    last_interaction_at=excluded.last_interaction_at,
                    last_affinity_gain_at=excluded.last_affinity_gain_at,
                    last_user_mood=excluded.last_user_mood,
                    last_mood_at=excluded.last_mood_at,
                    warm_moments_json=excluded.warm_moments_json,
                    pending_care_json=excluded.pending_care_json,
                    updated_at=excluded.updated_at""",
                (
                    cid, uid, disp, un, pet_name, new_aff, prev_cnt + 1,
                    streak, today, ts, new_gain_at,
                    final_mood, mood_at,
                    json.dumps(moments, ensure_ascii=False),
                    json.dumps(cares, ensure_ascii=False),
                    ts,
                ),
            )
            # 若跨群核销了牵挂，顺手清理同用户在其他会话里的相同 care_id，防止跨群重复问同一件事
            if consume_set:
                other_rows = c.execute(
                    "SELECT chat_id, pending_care_json FROM user_relationships WHERE user_id=? AND chat_id!=?",
                    (uid, cid),
                ).fetchall()
                for o_r in other_rows:
                    try:
                        o_cares = json.loads(str(o_r["pending_care_json"] or "[]"))
                    except Exception:
                        o_cares = []
                    if isinstance(o_cares, list) and any(str(x.get("id") or "") in consume_set for x in o_cares if isinstance(x, dict)):
                        kept = [x for x in o_cares if isinstance(x, dict) and str(x.get("id") or "") not in consume_set]
                        c.execute(
                            "UPDATE user_relationships SET pending_care_json=?, updated_at=? WHERE chat_id=? AND user_id=?",
                            (json.dumps(kept, ensure_ascii=False), ts, int(o_r["chat_id"]), uid),
                        )
            saved = c.execute(
                "SELECT * FROM user_relationships WHERE chat_id=? AND user_id=?",
                (cid, uid),
            ).fetchone()
            return self._decode_relationship_row(saved, now=ts)

    def set_relationship_pet_name(
        self,
        *,
        chat_id: int,
        user_id: int,
        user_name: str,
        username: str = "",
        pet_name: str,
        now: float | None = None,
    ) -> dict:
        ts = float(now if now is not None else time.time())
        cid = int(chat_id)
        uid = int(user_id)
        disp = str(user_name or "").strip()[:64] or f"用户{uid}"
        un = str(username or "").strip().lstrip("@").lower()[:64]
        pn = str(pet_name or "").strip()[:20]
        with self.connect() as c:
            c.execute(
                """INSERT INTO user_relationships(
                    chat_id, user_id, user_name, username, pet_name, updated_at
                ) VALUES(?,?,?,?,?,?)
                ON CONFLICT(chat_id, user_id) DO UPDATE SET
                    user_name=excluded.user_name,
                    username=CASE WHEN excluded.username!='' THEN excluded.username ELSE user_relationships.username END,
                    pet_name=excluded.pet_name,
                    updated_at=excluded.updated_at""",
                (cid, uid, disp, un, pn, ts),
            )
            # 同步更新该用户在其他会话里的专属称呼（保证全群/私聊统一认得 TA）
            c.execute(
                "UPDATE user_relationships SET pet_name=?, updated_at=? WHERE user_id=?",
                (pn, ts, uid),
            )
            row = c.execute(
                "SELECT * FROM user_relationships WHERE chat_id=? AND user_id=?",
                (cid, uid),
            ).fetchone()
            return self._decode_relationship_row(row, now=ts) or {}

    def add_relationship_pending_care(
        self,
        *,
        chat_id: int,
        user_id: int,
        user_name: str,
        username: str = "",
        care_item: dict,
        now: float | None = None,
    ) -> bool:
        if not user_id or not isinstance(care_item, dict) or not care_item.get("summary"):
            return False
        ts = float(now if now is not None else time.time())
        cid = int(chat_id)
        uid = int(user_id)
        disp = str(user_name or "").strip()[:64] or f"用户{uid}"
        un = str(username or "").strip().lstrip("@").lower()[:64]
        topic = str(care_item.get("topic") or "")
        with self.connect() as c:
            row = c.execute(
                "SELECT * FROM user_relationships WHERE chat_id=? AND user_id=?",
                (cid, uid),
            ).fetchone()
            old = self._decode_relationship_row(row, now=ts) if row else None
            cares = list((old or {}).get("pending_care") or [])
            # 同主题 24h 内去重覆盖，避免刷同一件事
            cares = [
                item
                for item in cares
                if not (
                    str(item.get("topic") or "") == topic
                    and abs(ts - float(item.get("created_at") or 0.0)) < 86400.0
                )
            ]
            cares.append(care_item)
            cares = cares[-4:]
            c.execute(
                """INSERT INTO user_relationships(
                    chat_id, user_id, user_name, username, pending_care_json, updated_at
                ) VALUES(?,?,?,?,?,?)
                ON CONFLICT(chat_id, user_id) DO UPDATE SET
                    user_name=excluded.user_name,
                    username=CASE WHEN excluded.username!='' THEN excluded.username ELSE user_relationships.username END,
                    pending_care_json=excluded.pending_care_json,
                    updated_at=excluded.updated_at""",
                (cid, uid, disp, un, json.dumps(cares, ensure_ascii=False), ts),
            )
            return True

    def list_top_relationships(self, *, chat_id: int | None = None, limit: int = 15) -> list[dict]:
        lim = max(1, min(100, int(limit or 15)))
        with self.connect() as c:
            if chat_id is not None:
                rows = c.execute(
                    """SELECT * FROM user_relationships
                       WHERE chat_id=? AND affinity > 0
                       ORDER BY affinity DESC, interactions_count DESC LIMIT ?""",
                    (int(chat_id), lim),
                ).fetchall()
                return [self._decode_relationship_row(r) or {} for r in rows]
            # 全站按 user_id 汇总亲密度 TOP 榜
            rows = c.execute(
                """SELECT user_id,
                          MAX(user_name) AS user_name,
                          MAX(username) AS username,
                          MAX(pet_name) AS pet_name,
                          SUM(affinity) AS affinity,
                          SUM(interactions_count) AS interactions_count,
                          MAX(streak_days) AS streak_days,
                          MAX(last_interaction_at) AS last_interaction_at,
                          MAX(last_user_mood) AS last_user_mood
                   FROM user_relationships
                   GROUP BY user_id
                   HAVING SUM(affinity) > 0
                   ORDER BY SUM(affinity) DESC, SUM(interactions_count) DESC
                   LIMIT ?""",
                (lim,),
            ).fetchall()
            return [dict(r) for r in rows]

    def count_relationships(self) -> dict:
        now = time.time()
        with self.connect() as c:
            users = int(c.execute("SELECT COUNT(DISTINCT user_id) FROM user_relationships").fetchone()[0] or 0)
            pet_names = int(c.execute("SELECT COUNT(DISTINCT user_id) FROM user_relationships WHERE TRIM(pet_name)!=''").fetchone()[0] or 0)
            rows = c.execute("SELECT pending_care_json FROM user_relationships WHERE pending_care_json!='[]'").fetchall()
        active_cares = 0
        for r in rows:
            try:
                items = json.loads(str(r["pending_care_json"] or "[]"))
            except Exception:
                items = []
            for item in items:
                if isinstance(item, dict) and (float(item.get("expires_at") or 0.0) <= 0 or float(item.get("expires_at") or 0.0) >= now):
                    active_cares += 1
        return {"users": users, "pet_names": pet_names, "active_cares": active_cares}

    # ── Sticker Pool & Group Activity (Human Soul 2.0) ───────
    def upsert_sticker(
        self,
        *,
        file_unique_id: str,
        file_id: str,
        emoji: str = "",
        tags: str = "greeting",
        set_name: str = "",
        chat_id: int = 0,
        source: str = "builtin_pack",
    ) -> None:
        uid = str(file_unique_id or "").strip()
        fid = str(file_id or "").strip()
        if not uid or not fid:
            return
        now = time.time()
        clean_tags = ",".join(dict.fromkeys(x.strip() for x in str(tags or "greeting").split(",") if x.strip())) or "greeting"
        with self.connect() as c:
            row = c.execute("SELECT tags FROM sticker_pool WHERE file_unique_id=?", (uid,)).fetchone()
            if row:
                merged_tags = ",".join(
                    dict.fromkeys(
                        x.strip()
                        for x in f"{row['tags']},{clean_tags}".split(",")
                        if x.strip()
                    )
                )
                c.execute(
                    """UPDATE sticker_pool
                       SET file_id=?, emoji=CASE WHEN ?!='' THEN ? ELSE emoji END,
                           tags=?, set_name=CASE WHEN ?!='' THEN ? ELSE set_name END,
                           use_count=use_count+1, updated_at=?
                       WHERE file_unique_id=?""",
                    (fid, emoji[:16], emoji[:16], merged_tags[:200], set_name[:80], set_name[:80], now, uid),
                )
            else:
                c.execute(
                    """INSERT INTO sticker_pool(
                        file_unique_id, file_id, emoji, tags, set_name, chat_id, source, use_count, sent_count, created_at, updated_at
                    ) VALUES(?,?,?,?,?,?,?,1,0,?,?)""",
                    (uid[:120], fid[:240], emoji[:16], clean_tags[:200], set_name[:80], int(chat_id), source[:32], now, now),
                )

    def has_stickers_from_set(self, set_name: str) -> bool:
        sn = str(set_name or "").strip()
        if not sn:
            return False
        with self.connect() as c:
            row = c.execute("SELECT 1 FROM sticker_pool WHERE set_name=? LIMIT 1", (sn,)).fetchone()
            return row is not None

    def find_stickers(
        self,
        *,
        chat_id: int = 0,
        tag: str = "",
        emoji: str = "",
        limit: int = 24,
    ) -> list[dict]:
        lim = max(1, min(100, int(limit or 24)))
        clauses: list[str] = []
        params: list[Any] = []
        if emoji:
            clauses.append("emoji=?")
            params.append(str(emoji)[:16])
        if tag:
            clauses.append("(',' || tags || ',') LIKE ?")
            params.append(f"%,{str(tag).strip()},%")
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self.connect() as c:
            rows = c.execute(
                f"""SELECT * FROM sticker_pool {where}
                    ORDER BY CASE WHEN chat_id=? AND ?!=0 THEN 0 ELSE 1 END,
                             sent_count ASC, use_count DESC, updated_at DESC
                    LIMIT ?""",
                params + [int(chat_id), int(chat_id), lim],
            ).fetchall()
        return [dict(r) for r in rows]

    def bump_sticker_sent(self, file_unique_id: str) -> None:
        uid = str(file_unique_id or "").strip()
        if not uid:
            return
        with self.connect() as c:
            c.execute(
                "UPDATE sticker_pool SET sent_count=sent_count+1, updated_at=? WHERE file_unique_id=?",
                (time.time(), uid),
            )

    def get_sticker_stats(self) -> dict:
        with self.connect() as c:
            total = int(c.execute("SELECT COUNT(*) FROM sticker_pool").fetchone()[0] or 0)
            sent_total = int(c.execute("SELECT COALESCE(SUM(sent_count), 0) FROM sticker_pool").fetchone()[0] or 0)
            packs = [
                {"name": str(r["set_name"]), "count": int(r["cnt"])}
                for r in c.execute(
                    "SELECT set_name, COUNT(*) AS cnt FROM sticker_pool WHERE TRIM(set_name)!='' GROUP BY set_name ORDER BY cnt DESC LIMIT 50"
                ).fetchall()
            ]
            learned = int(c.execute("SELECT COUNT(*) FROM sticker_pool WHERE source='chat_learned'").fetchone()[0] or 0)
        return {"total": total, "sent_total": sent_total, "learned": learned, "packs": packs}

    def delete_stickers_by_set(self, set_name: str) -> int:
        sn = str(set_name or "").strip()
        if not sn:
            return 0
        with self.connect() as c:
            cur = c.execute("DELETE FROM sticker_pool WHERE lower(set_name)=?", (sn.lower(),))
            return int(cur.rowcount or 0)

    def get_chat_last_activity(self, chat_id: int) -> dict:
        """查询指定群最后一条人类消息时间及最后一条任意消息（含 bot）归属，供冷场破冰与防连环自言自语使用。"""
        cid = int(chat_id)
        with self.connect() as c:
            h_row = c.execute(
                "SELECT created_at, user_id, user_name FROM messages WHERE chat_id=? AND is_bot=0 ORDER BY created_at DESC LIMIT 1",
                (cid,),
            ).fetchone()
            a_row = c.execute(
                "SELECT created_at, is_bot FROM messages WHERE chat_id=? ORDER BY created_at DESC LIMIT 1",
                (cid,),
            ).fetchone()
        return {
            "last_human_at": float(h_row["created_at"]) if h_row else 0.0,
            "last_human_user": str(h_row["user_name"] or "") if h_row else "",
            "last_any_at": float(a_row["created_at"]) if a_row else 0.0,
            "last_is_bot": bool(a_row["is_bot"]) if a_row else False,
        }

    # ── Skill Brain (SKILL.md 安装、管理、学习调用与大脑融合蒸馏) ──
    @staticmethod
    def _row_to_installed_skill(row: Any) -> dict:
        d = dict(row)
        d["enabled"] = bool(d.get("enabled", 1))
        d["needs_web"] = bool(d.get("needs_web", 0))
        d["priority"] = int(d.get("priority") or 60)
        d["scope_chat_id"] = int(d.get("scope_chat_id") or 0)
        d["use_count"] = int(d.get("use_count") or 0)
        d["distilled_version"] = int(d.get("distilled_version") or 1)
        return d

    def upsert_installed_skill(self, data: dict[str, Any]) -> dict:
        slug = re.sub(r"[^a-z0-9_-]+", "-", str(data.get("slug") or "").strip().lower()).strip("-_")[:36]
        if not slug:
            raise ValueError("Skill slug 不能为空")
        name = str(data.get("name") or slug).strip()[:48]
        description = str(data.get("description") or "").strip()[:180]
        category = str(data.get("category") or "workflow").strip().lower()
        if category not in {"mindset", "workflow", "tool", "fun"}:
            category = "workflow"
        mode = str(data.get("activation_mode") or "auto").strip().lower()
        if mode not in {"always", "auto", "explicit"}:
            mode = "auto"
        scope_cid = int(data.get("scope_chat_id") or 0)
        source_type = str(data.get("source_type") or "markdown").strip()[:24]
        source_url = str(data.get("source_url") or "").strip()[:500]
        source_version = str(data.get("source_version") or "").strip()[:32]
        content_hash = str(data.get("content_hash") or "").strip()[:64]
        last_checked_at = float(data.get("last_checked_at") or 0.0)
        raw_content = str(data.get("raw_content") or "")[:32000]
        distilled_summary = str(data.get("distilled_summary") or "").strip()[:200]
        distilled_playbook = str(data.get("distilled_playbook") or "").strip()[:1200]
        anti_patterns = str(data.get("anti_patterns") or "").strip()[:360]
        trigger_keywords = str(data.get("trigger_keywords") or "").strip()[:280]
        use_when = str(data.get("use_when") or "").strip()[:160]
        needs_web = int(bool(data.get("needs_web", False)))
        priority = max(1, min(100, int(data.get("priority") or 60)))
        enabled = int(bool(data.get("enabled", True)))
        creator_id = int(data.get("creator_id") or 0)
        creator_name = str(data.get("creator_name") or "").strip()[:64]
        bump_ver = bool(data.get("bump_version", False))
        sid = int(data.get("id") or 0)
        now = time.time()

        with self.connect() as c:
            existing = None
            if sid > 0:
                existing = c.execute("SELECT * FROM installed_skills WHERE id=?", (sid,)).fetchone()
            if existing is None:
                existing = c.execute("SELECT * FROM installed_skills WHERE slug=?", (slug,)).fetchone()
            if existing is not None:
                tid = int(existing["id"])
                new_ver = int(existing["distilled_version"] or 1) + (1 if bump_ver else 0)
                eff_raw = raw_content if raw_content else str(existing["raw_content"] or "")
                eff_sver = source_version or str(existing["source_version"] or "1.0.0")
                eff_hash = content_hash or str(existing["content_hash"] or "")
                eff_chk = last_checked_at if last_checked_at > 0 else float(existing["last_checked_at"] or 0.0)
                c.execute(
                    """UPDATE installed_skills
                       SET slug=?, name=?, description=?, category=?, activation_mode=?, scope_chat_id=?,
                           source_type=?, source_url=?, source_version=?, content_hash=?, last_checked_at=?,
                           raw_content=?, distilled_summary=?, distilled_playbook=?,
                           anti_patterns=?, trigger_keywords=?, use_when=?, needs_web=?, priority=?, enabled=?,
                           distilled_version=?, updated_at=?
                       WHERE id=?""",
                    (
                        slug, name, description, category, mode, scope_cid,
                        source_type, source_url, eff_sver, eff_hash, eff_chk,
                        eff_raw, distilled_summary, distilled_playbook,
                        anti_patterns, trigger_keywords, use_when, needs_web, priority, enabled,
                        new_ver, now, tid,
                    ),
                )
            else:
                eff_sver = source_version or "1.0.0"
                cur = c.execute(
                    """INSERT INTO installed_skills(
                           slug, name, description, category, activation_mode, scope_chat_id,
                           source_type, source_url, source_version, content_hash, last_checked_at,
                           raw_content, distilled_summary, distilled_playbook,
                           anti_patterns, trigger_keywords, use_when, needs_web, priority, enabled,
                           distilled_version, use_count, last_used_at, creator_id, creator_name,
                           created_at, updated_at
                       ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,0,0,?,?,?,?)""",
                    (
                        slug, name, description, category, mode, scope_cid,
                        source_type, source_url, eff_sver, content_hash, last_checked_at or now,
                        raw_content, distilled_summary, distilled_playbook,
                        anti_patterns, trigger_keywords, use_when, needs_web, priority, enabled,
                        creator_id, creator_name, now, now,
                    ),
                )
                tid = int(cur.lastrowid)
            row = c.execute("SELECT * FROM installed_skills WHERE id=?", (tid,)).fetchone()
            return self._row_to_installed_skill(row)

    def mark_installed_skill_checked(self, skill_id: int) -> None:
        with self.connect() as c:
            c.execute("UPDATE installed_skills SET last_checked_at=? WHERE id=?", (time.time(), int(skill_id)))

    def list_installed_skills(
        self,
        *,
        chat_id: int | None = None,
        include_global: bool = True,
        enabled_only: bool = False,
        include_raw: bool = False,
    ) -> list[dict]:
        clauses: list[str] = []
        params: list[Any] = []
        if chat_id is not None:
            cid = int(chat_id)
            if include_global and cid != 0:
                clauses.append("(scope_chat_id=? OR scope_chat_id=0)")
                params.append(cid)
            else:
                clauses.append("scope_chat_id=?")
                params.append(cid)
        if enabled_only:
            clauses.append("enabled=1")
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self.connect() as c:
            rows = c.execute(
                f"SELECT * FROM installed_skills {where} ORDER BY enabled DESC, priority DESC, use_count DESC, updated_at DESC",
                params,
            ).fetchall()
        out = [self._row_to_installed_skill(r) for r in rows]
        if not include_raw:
            for item in out:
                item["raw_len"] = len(str(item.get("raw_content") or ""))
                item["raw_preview"] = str(item.get("raw_content") or "")[:600]
                item.pop("raw_content", None)
        return out

    def get_installed_skill(self, skill_id_or_slug: int | str) -> dict | None:
        with self.connect() as c:
            if isinstance(skill_id_or_slug, int) or str(skill_id_or_slug).isdigit():
                row = c.execute("SELECT * FROM installed_skills WHERE id=?", (int(skill_id_or_slug),)).fetchone()
            else:
                row = c.execute("SELECT * FROM installed_skills WHERE lower(slug)=?", (str(skill_id_or_slug).strip().lower(),)).fetchone()
            return self._row_to_installed_skill(row) if row else None

    def delete_installed_skill(self, skill_id: int) -> bool:
        with self.connect() as c:
            cur = c.execute("DELETE FROM installed_skills WHERE id=?", (int(skill_id),))
            return int(cur.rowcount or 0) > 0

    def bump_installed_skill_use(self, skill_id: int) -> None:
        now = time.time()
        with self.connect() as c:
            c.execute(
                "UPDATE installed_skills SET use_count=use_count+1, last_used_at=? WHERE id=?",
                (now, int(skill_id)),
            )

    def get_skill_brain_state(self, scope_chat_id: int = 0) -> dict | None:
        with self.connect() as c:
            row = c.execute("SELECT * FROM skill_brain_state WHERE scope_chat_id=?", (int(scope_chat_id or 0),)).fetchone()
            if not row:
                return None
            d = dict(row)
            try:
                d["source_skill_ids"] = json.loads(d.get("source_skill_ids") or "[]")
            except Exception:
                d["source_skill_ids"] = []
            return d

    def upsert_skill_brain_state(
        self,
        *,
        scope_chat_id: int = 0,
        synthesis: str,
        skill_index: str,
        source_skill_ids: list[int],
        skill_count: int,
    ) -> dict:
        cid = int(scope_chat_id or 0)
        now = time.time()
        ids_json = json.dumps([int(x) for x in (source_skill_ids or [])])
        with self.connect() as c:
            cur = c.execute("SELECT distill_version FROM skill_brain_state WHERE scope_chat_id=?", (cid,)).fetchone()
            ver = (int(cur["distill_version"]) + 1) if cur else 1
            c.execute(
                """INSERT INTO skill_brain_state(
                       scope_chat_id, synthesis, skill_index, source_skill_ids, skill_count, distill_version, updated_at
                   ) VALUES(?,?,?,?,?,?,?)
                   ON CONFLICT(scope_chat_id) DO UPDATE SET
                       synthesis=excluded.synthesis,
                       skill_index=excluded.skill_index,
                       source_skill_ids=excluded.source_skill_ids,
                       skill_count=excluded.skill_count,
                       distill_version=excluded.distill_version,
                       updated_at=excluded.updated_at""",
                (cid, synthesis[:1200], skill_index[:800], ids_json, int(skill_count), ver, now),
            )
            row = c.execute("SELECT * FROM skill_brain_state WHERE scope_chat_id=?", (cid,)).fetchone()
            d = dict(row)
            d["source_skill_ids"] = [int(x) for x in (source_skill_ids or [])]
            return d

    # ── Maintenance ──────────────────────────────────────────
    def prune_old_data(self, keep_message_days: int = 30) -> None:
        cutoff = time.time() - keep_message_days * 86400
        with self.connect() as c:
            c.execute("DELETE FROM messages WHERE created_at < ?", (cutoff,))
            c.execute("DELETE FROM song_pick_cache WHERE expires_at < ?", (time.time(),))
            c.execute("DELETE FROM movie_pick_cache WHERE expires_at < ?", (time.time(),))
            c.execute("DELETE FROM ext_pick_cache WHERE expires_at < ?", (time.time(),))
