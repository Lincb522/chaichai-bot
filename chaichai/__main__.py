"""CLI 入口：python3 -m chaichai [--env PATH] [--admin-only] [--check | --search Q | --digest-now]"""
from __future__ import annotations

import argparse
from dataclasses import replace
import logging
from pathlib import Path
import signal
import sys

from .bot import ChaiChaiBot
from .config import Config
from .kb import KnowledgeBase
from .storage import Storage


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="柴柴（ChaiChai）— AI 真人群友 Telegram 机器人 + Web 管理后台")
    parser.add_argument("--env", type=Path, default=None, help="配置文件路径（默认 ./.env 或 /etc/chaichai/chaichai.env）")
    parser.add_argument("--admin-only", action="store_true", help="仅启动 Web 管理后台（未配置 Bot Token 时也可预览与配置）")
    parser.add_argument("--admin-host", type=str, default="", help="覆盖管理后台监听地址（默认 127.0.0.1）")
    parser.add_argument("--admin-port", type=int, default=None, help="覆盖管理后台监听端口（默认 8096）")
    parser.add_argument("--no-admin", action="store_true", help="禁用内置 Web 管理后台")
    parser.add_argument("--data-dir", type=Path, default=None, help="覆盖数据目录（SQLite 存放位置）")
    parser.add_argument("--check", action="store_true", help="仅检查配置与本地知识库状态后退出")
    parser.add_argument("--search", type=str, default="", help="测试本地 Markdown 知识库检索")
    parser.add_argument("--digest-now", action="store_true", help="立即生成并推送今日群聊简报")
    parser.add_argument("--day", type=str, default="", help="配合 --digest-now 指定日期 YYYY-MM-DD")
    parser.add_argument("--log-level", default="INFO", choices=("DEBUG", "INFO", "WARNING", "ERROR"))
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    cfg = Config.load(args.env)
    overrides: dict = {}
    if args.admin_host:
        overrides["admin_host"] = args.admin_host.strip()
    if args.admin_port is not None:
        overrides["admin_port"] = int(args.admin_port)
    if args.no_admin:
        overrides["admin_enabled"] = False
    if args.data_dir is not None:
        overrides["data_dir"] = args.data_dir.expanduser()
    if overrides:
        cfg = replace(cfg, **overrides)

    if args.search:
        storage = Storage(cfg.db_path, timezone=cfg.timezone)
        kb = KnowledgeBase(cfg.knowledge_dir, storage)
        hits = kb.search(args.search, top_k=5)
        print(f"Query: {args.search!r} -> {len(hits)} hit(s) across {kb.chunk_count} chunks")
        for i, h in enumerate(hits, 1):
            print(f"\n--- [{i}] {h.section} (source={h.source}, score={h.score:.2f}) ---")
            print(h.content[:500])
        return 0

    bot = ChaiChaiBot(cfg)
    eff = bot.config

    if args.check:
        persona = bot.runtime.get_persona()
        print(f"bot_token: {'SET' if eff.bot_token else 'MISSING'}")
        print(f"active_persona: {persona.get('name')} ({persona.get('id')})")
        print(f"owner_tg_ids: {eff.owner_tg_ids or 'EMPTY'}")
        print(f"owner_usernames: {eff.owner_usernames or 'EMPTY'}")
        print(f"allowed_chat_ids: {eff.allowed_chat_ids or 'ALL'}")
        print(f"tg_proxy_url: {'SET' if eff.tg_proxy_url else 'DIRECT'}")
        print(f"llm: {eff.llm_model if eff.llm_ready else 'MISSING'} (gate={eff.effective_gate_model if eff.llm_ready else '-'})")
        print(f"image_gen: {'ENABLED/' + eff.image_model if bot.image_gen.enabled else 'DISABLED'} (ready={bot.image_gen.ready})")
        print(f"web_search: {bot.web.active_provider}")
        print(f"kb_chunks: {bot.kb.chunk_count} (fts5={bot.kb._has_fts5}, dir={eff.knowledge_dir})")
        targets = bot.get_digest_targets()
        print(f"digest: {eff.digest_hour:02d}:{eff.digest_minute:02d} {eff.timezone} -> chats {targets or 'UNSET'}")
        print(f"admin_web: {'http://' + eff.admin_host + ':' + str(eff.admin_port) + (eff.admin_base_path or '/') if eff.admin_enabled else 'DISABLED'} (password={'SET' if eff.admin_password else 'AUTO/UNSET'})")
        return 0

    if args.digest_now:
        targets = bot.get_digest_targets()
        if not targets:
            print("ERROR: DIGEST_CHAT_ID、群组日报订阅或 OWNER_TG_IDS 未配置", file=sys.stderr)
            return 2
        day = args.day or bot.storage.day_key()
        res = bot.push_daily_digest_to_targets(day, targets)
        print(f"Digest sent for {day} -> sent={res['sent']} failed={res['failed']}")
        return 0 if res["sent"] else 1

    def _on_signal(_signum, _frame):
        logging.getLogger("chaichai").info("收到退出信号，柴柴准备下班啦…")
        bot.stop()

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    if args.admin_only:
        bot.serve_admin_only(host=eff.admin_host, port=eff.admin_port)
        return 0

    bot.start()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
