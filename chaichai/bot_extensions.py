"""柴柴扩展能力 Mixin：多模态看图识图、每日幸运签到、骨头积分榜、群友金句墙与定时群播报。"""
from __future__ import annotations

from datetime import datetime, timedelta
import html
import json
import logging
import re
import secrets
import threading
import time
from typing import Any

from .community_fun import (
    format_checkin_html,
    format_quote_card_html,
    format_quote_list_html,
    format_rank_html,
    roll_daily_fortune,
    streak_bonus,
)
from .gate import (
    CHECKIN_NATURAL_RE,
    GUESS_NATURAL_RE,
    IDEAS_NATURAL_RE,
    MOVIE_PICK_NATURAL_RE,
    MOVIE_SEARCH_NATURAL_RE,
    QUOTE_SAVE_NATURAL_RE,
    QUOTE_SHOW_NATURAL_RE,
    RANK_NATURAL_RE,
    TICKET_NATURAL_RE,
    TRENDING_NATURAL_RE,
    is_command_message,
)
from .llm import LLMError
from .persona import build_help_html, markdown_to_tg_html
from .vision import GENERAL_VISION_PROMPT, find_image_in_message_or_reply

log = logging.getLogger("chaichai.ext")


class ChaiChaiExtensionsMixin:
    """挂载在 ChaiChaiBot 上的扩展能力集合（依赖 self.api/storage/runtime/llm/kb/tmdb/portal）。"""

    def _init_extensions_state(self) -> None:
        self._movie_cooldowns: dict[tuple[int, int], float] = {}
        self._vision_cooldowns: dict[tuple[int, int], float] = {}
        # {chat_id: {"round_id": str, "entry": MovieEntry, "started_at": float, "starter_id": int, "hints_used": int, "attempts": dict, "reveal_votes": set[int], "prompt_msg_id": int}}
        self._guess_sessions: dict[int, dict[str, Any]] = {}
        self._guess_last_end: dict[int, float] = {}
        self._guess_reveal_user_cd: dict[tuple[int, int], float] = {}
        self._guess_lock = threading.Lock()



    @staticmethod
    def _parse_id_set(raw: Any) -> set[int]:
        out: set[int] = set()
        for part in str(raw or "").replace("，", ",").replace(";", ",").replace(" ", ",").split(","):
            s = part.strip()
            if s and s.lstrip("-").isdigit() and s != "-":
                out.add(int(s))
        return out

    def _bone_earn_guard(self, *, chat_id: int, chat_type: str, user_id: int, rt: dict) -> tuple[bool, str]:
        """校验当前会话与用户是否允许赚取骨头（防私聊刷分、防野生小群刷分、防黑名单刷分）。"""
        blocked = self._parse_id_set(rt.get("bone_blocked_user_ids"))
        if int(user_id) in blocked:
            return False, "你的骨头账户已被风控冻结，暂无法领取骨头（如有误判请联系管理员）。"
        if chat_type == "private" or int(chat_id) > 0:
            return False, "私聊模式仅支持体验玩法，请在群聊中参与签到/猜电影/海龟汤领取骨头哦（骨头全群互通）～"
        allowed = self._parse_id_set(rt.get("bone_allowed_chat_ids"))
        if allowed and int(chat_id) not in allowed:
            return False, "本群未开启骨头积分发放（仅指定群计入骨头），可继续纯娱乐体验～"
        return True, ""

    # ── 功能开关判定 ──────────────────────────────────────────
    def _feature_enabled(self, feature: str, *, chat_type: str, cs: dict, rt: dict) -> bool:
        if not rt.get(f"{feature}_enabled", True):
            return False
        if chat_type != "private" and cs:
            if not cs.get(f"{feature}_enabled", True):
                return False
            if feature == "music" and cs.get("music_muted"):
                return False
        return True

    def _bot_deep_link(self, start_param: str = "shop") -> str:
        uname = str(getattr(self, "bot_username", "") or "").strip().lstrip("@")
        if not uname:
            return ""
        return f"https://t.me/{uname}?start={start_param}"

    def _schedule_auto_delete(
        self,
        chat_id: int,
        msg_ids: list[int] | tuple[int, ...],
        *,
        delay_sec: int | None = None,
        rt: dict | None = None,
    ) -> None:
        """群聊防刷屏定时撤回（绝不删除私聊消息；delay_sec=0 时跳过）。"""
        if int(chat_id) >= 0:
            return
        eff_rt = rt if rt is not None else self.runtime.get_all()
        if delay_sec is None:
            raw_d = eff_rt.get("group_activity_auto_delete_sec", 25)
            sec = int(raw_d) if raw_d is not None else 25
        else:
            sec = int(delay_sec)
        if sec <= 0:
            return
        clean_ids = [int(m) for m in msg_ids if m and int(m) > 0]
        if not clean_ids:
            return

        def _cleanup() -> None:
            if getattr(self, "_stop", None) and self._stop.is_set():
                return
            for mid in clean_ids:
                try:
                    self.api.delete_message(chat_id, mid)
                except Exception:
                    pass

        t = threading.Timer(float(sec), _cleanup)
        t.daemon = True
        t.start()

    def _check_ext_cooldown(
        self,
        bucket: dict[tuple[int, int], float],
        chat_id: int,
        user_id: int,
        cooldown_sec: int,
        *,
        is_owner: bool,
    ) -> int:
        if is_owner or cooldown_sec <= 0:
            return 0
        now = time.time()
        key = (chat_id, user_id)
        with self._pending_lock:
            prev = bucket.get(key, 0.0)
            if now - prev < cooldown_sec:
                return max(1, int(cooldown_sec - (now - prev)) + 1)
            bucket[key] = now
        return 0

    # ── 1. 影视搜片 / 今晚看什么 / 热播榜 ──────────────────────






    # ── 2. 看图诊断报错 & 多模态视觉问答 ──────────────────────
    def _handle_vision_request(
        self,
        *,
        chat_id: int,
        chat_type: str,
        message_id: int,
        thread_id: int | None,
        user_id: int,
        user_name: str,
        is_owner: bool,
        prompt_text: str,
        msg: dict,
        cs: dict,
        rt: dict,
    ) -> bool:
        if not self._feature_enabled("vision", chat_type=chat_type, cs=cs, rt=rt):
            return False
        img_info = find_image_in_message_or_reply(msg)
        if not img_info:
            return False
        if not self.llm.ready:
            self.api.send_message(chat_id, "模型接口尚未配置，暂时无法看图诊断哦～", reply_to_message_id=message_id, thread_id=thread_id)
            return True
        wait = self._check_ext_cooldown(
            self._vision_cooldowns, chat_id, user_id, int(rt.get("vision_user_cooldown_sec", 25) or 25), is_owner=is_owner
        )
        if wait:
            self.api.send_message(chat_id, f"汪～柴柴还在擦眼镜，{wait} 秒后再发图让我看哦～", reply_to_message_id=message_id, thread_id=thread_id)
            return True

        file_id, mime_hint, _ = img_info[:3]
        self.api.send_chat_action(chat_id, "typing", thread_id=thread_id)
        try:
            fmeta = self.api.get_file(file_id)
            fpath = str(fmeta.get("file_path") or "").strip()
            if not fpath:
                raise RuntimeError("未获取到图片下载地址")
            img_bytes, mime = self.api.download_file(fpath, max_bytes=4 * 1024 * 1024)
        except Exception as exc:
            self.api.send_message(
                chat_id,
                f"汪呜…这张图片下载失败了（{html.escape(str(exc)[:80])}），换张清晰的小图再试试吧～",
                reply_to_message_id=message_id,
                thread_id=thread_id,
            )
            return True

        is_official = self._is_official_chat(chat_id, chat_type, cs=cs)
        kb_block = ""
        if is_official:
            if chat_type != "private" or not prompt_text.strip():
                q_hint = prompt_text.strip() or "本群 报错 截图 排查 设置"
                kb_hits = self.kb.search(q_hint, top_k=4)
                if kb_hits:
                    parts = [f"【{h.section}】\n{h.content[:500]}" for h in kb_hits]
                    kb_block = "\n\n【本地知识库参考（优先依据以下事实）】\n" + "\n---\n".join(parts)

        persona = self._effective_persona(chat_id)
        id_block = self._compose_identity_block(chat_id=chat_id, user_name=user_name, is_owner=is_owner)
        sys_prompt = (
            self._compose_persona_prompt(
                "vision_prompt",
                persona,
                task_scope="看图诊断与识图" if is_official else "看图识图与群友互动",
                base_override=(None if is_official else GENERAL_VISION_PROMPT),
            )
            + "\n\n"
            + id_block
            + kb_block
        )
        role_tag = "你真正的主人" if is_owner else "普通群友，不是主人"
        user_q = (
            f"提问者：{user_name}（身份：{role_tag}）\n"
            + (f"附言：{prompt_text.strip()}" if prompt_text.strip() else "用户发来一张截图/图片，请你识别内容；若是报错或软件界面，请给出清晰的 1-2-3 排查步骤。")
        )
        vision_model = str(rt.get("vision_model") or "").strip() or None
        try:
            answer = self.llm.chat_vision(
                sys_prompt,
                user_q,
                img_bytes,
                mime_type=mime or mime_hint,
                model=vision_model,
                timeout_sec=65,
            )
        except LLMError as exc:
            log.warning("vision call failed: %s", exc)
            self.api.send_message(
                chat_id,
                f"汪呜…看图失败了（{html.escape(str(exc)[:100])}）。请确认当前模型（或在后台填写的 Vision 模型）支持图片输入哦～",
                reply_to_message_id=message_id,
                thread_id=thread_id,
            )
            return True

        from .bot import _sanitize_non_owner_address
        answer = _sanitize_non_owner_address(answer, user_name, is_owner=is_owner)
        self.api.send_message(
            chat_id,
            markdown_to_tg_html(answer),
            reply_to_message_id=message_id if rt.get("reply_quote_original", True) else None,
            thread_id=thread_id,
        )
        self.storage.record_bot_event(chat_id, user_id, "vision", (prompt_text or "image")[:80])
        return True

    # ── 3. 公开工单进度查询 & 共创热榜 ────────────────────────




    # ── 4. 群友互动玩法：每日观影签到 / 骨头榜 / 猜电影 / 金句墙 ──
    def _execute_checkin_core(
        self,
        *,
        chat_id: int,
        chat_type: str,
        user_id: int,
        user_name: str,
        username: str,
        cs: dict,
        rt: dict,
        with_movie: bool = True,
    ) -> dict:
        now_dt = datetime.now(self.tz)
        day = now_dt.strftime("%Y-%m-%d")
        yesterday = (now_dt - timedelta(days=1)).strftime("%Y-%m-%d")
        fortune_title, good_for, avoid, note, hint, base_bones = roll_daily_fortune(user_id, day)
        can_earn, deny_note = self._bone_earn_guard(chat_id=chat_id, chat_type=chat_type, user_id=user_id, rt=rt)
        daily_cap = int(rt["bone_daily_earn_cap"]) if rt.get("bone_daily_earn_cap") is not None else 45
        if can_earn:
            res = self.storage.record_checkin(
                chat_id=chat_id,
                user_id=user_id,
                user_name=user_name,
                username=username,
                day=day,
                yesterday=yesterday,
                base_bones=base_bones,
                bonus_fn=streak_bonus,
                global_once_per_day=True,
                daily_earn_cap=daily_cap,
            )
        else:
            cur_u = self.storage.get_user_bones(chat_id, user_id)
            res = {
                "already_signed": False,
                "already_signed_elsewhere": False,
                "bones": int(cur_u.get("bones") or 0),
                "streak": int(cur_u.get("streak") or 0),
                "total_checkins": int(cur_u.get("total_checkins") or 0),
                "earned": 0,
                "bonus": 0,
                "capped": False,
                "today_earned": 0,
                "daily_earn_cap": daily_cap,
            }
        movie = None
        body = format_checkin_html(
            user_name=user_name,
            day_key=day,
            already_signed=res["already_signed"],
            fortune_title=fortune_title,
            good_for=good_for,
            avoid=avoid,
            note=note,
            earned=res["earned"],
            bonus=res["bonus"],
            total_bones=res["bones"],
            streak=res["streak"],
            movie=movie,
        )
        if not can_earn:
            body += f"\n\n<i>🛡️ {html.escape(deny_note)}</i>"
        elif res.get("already_signed_elsewhere"):
            body += "\n\n<i>🛡️ 你今天已在其他群领取过每日签到骨头，每人每天全平台限领 1 次哦～</i>"
        elif res.get("capped"):
            body += f"\n\n<i>🛡️ 今日自然赚骨头已触发每日上限（{int(res.get('today_earned') or 0)}/{daily_cap} 根），明天再来攒哦～</i>"
        elif not res["already_signed"] and daily_cap > 0:
            body += f"\n<i>今日已攒骨头：{int(res.get('today_earned') or 0)} / {daily_cap} 根</i>"
        if can_earn and not res["already_signed"]:
            self.storage.record_bot_event(chat_id, user_id, "checkin", fortune_title[:60])
        return {
            "day": day,
            "fortune_title": fortune_title,
            "good_for": good_for,
            "avoid": avoid,
            "note": note,
            "can_earn": can_earn,
            "deny_note": deny_note,
            "daily_cap": daily_cap,
            "res": res,
            "body": body,
        }

    def _handle_checkin(
        self,
        *,
        chat_id: int,
        chat_type: str,
        message_id: int,
        thread_id: int | None,
        user_id: int,
        user_name: str,
        username: str,
        cs: dict,
        rt: dict,
    ) -> None:
        if not self._feature_enabled("fun", chat_type=chat_type, cs=cs, rt=rt) or not rt.get("checkin_enabled", True):
            return
        ck = self._execute_checkin_core(
            chat_id=chat_id, chat_type=chat_type, user_id=user_id,
            user_name=user_name, username=username, cs=cs, rt=rt, with_movie=True,
        )
        body = ck["body"]
        res = ck["res"]
        private_dm = bool(rt.get("group_activity_private_dm", True))
        raw_del = rt.get("group_activity_auto_delete_sec", 25)
        auto_del = int(raw_del) if raw_del is not None else 25

        # 群聊开启「仅本人可见私聊模式」时，优先私聊发送完整签文（绝不刷屏群聊），群内只留极简回执并定时自动清理
        if chat_type != "private" and chat_id < 0 and private_dm and int(user_id) > 0:
            dm_sent = False
            try:
                self.api.send_message(int(user_id), body, disable_preview=True)
                dm_sent = True
            except Exception:
                dm_sent = False
            del_hint = f"（{auto_del} 秒后自动清理）" if auto_del > 0 else ""
            link = self._bot_deep_link("shop")
            markup = {"inline_keyboard": [[{"text": "💬 私聊查看签文与骨头商店 ↗", "url": link}]]} if (not dm_sent and link) else None
            if res["already_signed"]:
                brief = (
                    f"<b>{html.escape(user_name)}</b> 今日已经签过到啦（当前 {res['bones']} 骨头），"
                    + ("详情已发你私聊，仅你可见" if dm_sent else "点击下方开启私聊可私密查看与逛商店")
                    + del_hint
                )
            elif not ck["can_earn"]:
                brief = (
                    f"<b>{html.escape(user_name)}</b> 抽签完成（{html.escape(ck['fortune_title'])} · {html.escape(ck['deny_note'])}）"
                    + ("，完整签文已私聊发你" if dm_sent else "")
                    + del_hint
                )
            else:
                brief = (
                    f"<b>{html.escape(user_name)}</b> 签到成功：<b>+{res['earned']} 根骨头</b>（共 {res['bones']} 根 · 连签 {res['streak']} 天）！"
                    + ("完整运势签已私聊发你，仅你可见" if dm_sent else "点下方开启私聊可私密收签文与逛商店")
                    + del_hint
                )
            sent = self.api.send_message(
                chat_id, brief, reply_to_message_id=message_id, thread_id=thread_id,
                reply_markup=markup, disable_preview=True,
            )
            bot_mid = int(sent.get("message_id") or 0) if isinstance(sent, dict) else 0
            self._schedule_auto_delete(chat_id, [bot_mid, message_id], delay_sec=auto_del, rt=rt)
            return

        sent = self.api.send_message(chat_id, body, reply_to_message_id=message_id, thread_id=thread_id, disable_preview=True)
        if chat_type != "private" and chat_id < 0:
            bot_mid = int(sent.get("message_id") or 0) if isinstance(sent, dict) else 0
            self._schedule_auto_delete(chat_id, [bot_mid, message_id], delay_sec=auto_del, rt=rt)

    def _handle_rank(
        self,
        *,
        chat_id: int,
        chat_type: str,
        chat_title: str,
        message_id: int,
        thread_id: int | None,
        cs: dict,
        rt: dict,
    ) -> None:
        if not self._feature_enabled("fun", chat_type=chat_type, cs=cs, rt=rt):
            return
        rows = self.storage.get_bone_leaderboard(chat_id, limit=10)
        body = format_rank_html(chat_title or ("私聊" if chat_type == "private" else "本群"), rows)
        sent = self.api.send_message(chat_id, body, reply_to_message_id=message_id, thread_id=thread_id)
        if chat_type != "private" and chat_id < 0:
            bot_mid = int(sent.get("message_id") or 0) if isinstance(sent, dict) else 0
            self._schedule_auto_delete(chat_id, [bot_mid, message_id], rt=rt)



    def _handle_quote_save(
        self,
        *,
        chat_id: int,
        chat_type: str,
        chat_title: str,
        message_id: int,
        thread_id: int | None,
        user_id: int,
        user_name: str,
        reply_to: dict | None,
        cs: dict,
        rt: dict,
        source: str = "manual",
        context_note: str = "",
        inline_text: str = "",
        is_owner: bool = False,
    ) -> None:
        if not self._feature_enabled("fun", chat_type=chat_type, cs=cs, rt=rt) or not rt.get("quotes_enabled", True):
            return
        if inline_text:
            raw_in = " ".join(str(inline_text).strip().split())
            # 支持「金句正文 — 作者名」或「金句正文 - 作者名」写法
            m_sep = re.match(r"^(.+?)\s*(?:——|—|--)\s*([^\s]{1,24})$", raw_in)
            if m_sep and len(m_sep.group(1).strip()) >= 4:
                qtext = m_sep.group(1).strip("「」\"' ")
                author_name = m_sep.group(2).strip()
            else:
                qtext = raw_in.strip("「」\"' ")
                author_name = user_name
            if len(qtext) < 4:
                self.api.send_message(chat_id, "这句太短啦，换一句更有梗的金句教柴柴吧～", reply_to_message_id=message_id, thread_id=thread_id)
                return
            quote, created = self.storage.add_quote(
                chat_id=chat_id,
                chat_title=chat_title or ("私聊金句本" if chat_type == "private" else str(chat_id)),
                message_id=message_id,
                author_id=user_id,
                author_name=author_name,
                author_username="",
                text=qtext,
                saved_by_id=user_id,
                saved_by_name=user_name,
                source=source or "taught",
                context_note=context_note,
            )
            total = self.storage.count_quotes(chat_id)
            prefix = "记在小本本里啦！柴柴学会这句金句了～\n\n" if created else "这句金句柴柴早就背熟啦～\n\n"
            body = prefix + format_quote_card_html(quote, total_count=total)
            row_btns = [{"text": "随机抽一条", "callback_data": f"quote:rnd:{quote['id']}"}, {"text": "最新列表", "callback_data": "quote:list:0"}]
            if is_owner:
                row_btns.append({"text": "删除这条", "callback_data": f"quote:del:{quote['id']}"})
            self.api.send_message(chat_id, body, reply_to_message_id=message_id, thread_id=thread_id, reply_markup={"inline_keyboard": [row_btns]})
            return
        if not isinstance(reply_to, dict) or not reply_to:
            self.api.send_message(
                chat_id,
                "汪～想教柴柴金句可以：\n1. <b>回复某条神发言</b>发 <code>/ccquote</code> 或喊「柴柴 学这句金句」\n2. 直接发「柴柴 学个金句：具体内容」\n3. 发 <code>/ccquotes</code> 或「来一句金句」回顾！",
                reply_to_message_id=message_id,
                thread_id=thread_id,
            )
            return
        qtext = str(reply_to.get("text") or reply_to.get("caption") or "").strip()
        if len(qtext) < 2 or is_command_message(qtext, bot_aliases=self.config.bot_aliases):
            self.api.send_message(chat_id, "这条消息太短或者是指示命令，换一条精彩原话收藏吧～", reply_to_message_id=message_id, thread_id=thread_id)
            return
        r_from = reply_to.get("from") or {}
        if r_from.get("is_bot") and int(r_from.get("id") or 0) not in {1087968824, 136817688}:
            self.api.send_message(chat_id, "机器人的话就不上群友金句墙啦，留给各位大佬的神发言～", reply_to_message_id=message_id, thread_id=thread_id)
            return
        author_id = int(r_from.get("id") or 0)
        author_name = (
            str(reply_to.get("author_signature") or "").strip()
            or str(rt.get("anon_admin_name") or "柴柴主子")
            if author_id == 1087968824
            else (
                f"{r_from.get('first_name', '')} {r_from.get('last_name', '')}".strip()
                or str(r_from.get("username") or f"用户{author_id}")
            )
        )
        quote, created = self.storage.add_quote(
            chat_id=chat_id,
            chat_title=chat_title or str(chat_id),
            message_id=int(reply_to.get("message_id") or 0),
            author_id=author_id,
            author_name=author_name,
            author_username=str(r_from.get("username") or ""),
            text=qtext,
            saved_by_id=user_id,
            saved_by_name=user_name,
            source=source,
            context_note=context_note,
        )
        total = self.storage.count_quotes(chat_id)
        if created:
            prefix = "收到！柴柴已经把这句金句学进脑子里并钉上墙啦～\n\n" if source == "taught" else "已钉上本群金句墙！\n\n"
        else:
            prefix = "这条神发言柴柴早就记住上墙啦～\n\n"
        body = prefix + format_quote_card_html(quote, total_count=total)
        row_btns = [{"text": "随机抽一条", "callback_data": f"quote:rnd:{quote['id']}"}, {"text": "最新列表", "callback_data": "quote:list:0"}]
        if is_owner:
            row_btns.append({"text": "删除这条", "callback_data": f"quote:del:{quote['id']}"})
        markup = {"inline_keyboard": [row_btns]}
        self.api.send_message(chat_id, body, reply_to_message_id=message_id, thread_id=thread_id, reply_markup=markup)

    def _handle_quote_show(
        self,
        *,
        chat_id: int,
        chat_type: str,
        chat_title: str,
        message_id: int,
        thread_id: int | None,
        arg: str,
        cs: dict,
        rt: dict,
        is_owner: bool = False,
    ) -> None:
        if not self._feature_enabled("fun", chat_type=chat_type, cs=cs, rt=rt) or not rt.get("quotes_enabled", True):
            return
        # 私聊查看时自动展示全群已学/收藏金句汇总
        query_cid = 0 if chat_type == "private" else chat_id
        disp_title = "全群汇总" if chat_type == "private" else chat_title
        if arg.strip().lower() in {"list", "all", "列表", "最新"}:
            quotes = self.storage.list_quotes(chat_id=query_cid, limit=10)
            total = self.storage.count_quotes(query_cid)
            markup = {"inline_keyboard": [[{"text": "随机抽一条", "callback_data": "quote:rnd:0"}]]} if quotes else None
            self.api.send_message(chat_id, format_quote_list_html(disp_title, quotes, total), reply_to_message_id=message_id, thread_id=thread_id, reply_markup=markup)
            return
        q = self.storage.random_quote(chat_id) if query_cid else (self.storage.list_quotes(chat_id=0, limit=1) or [None])[0]
        if not q:
            self.api.send_message(
                chat_id,
                format_quote_list_html(disp_title, [], 0),
                reply_to_message_id=message_id,
                thread_id=thread_id,
            )
            return
        total = self.storage.count_quotes(query_cid)
        row_btns = [{"text": "换一条金句", "callback_data": f"quote:rnd:{q['id']}"}, {"text": "最新列表", "callback_data": "quote:list:0"}]
        if is_owner:
            row_btns.append({"text": "删除这条", "callback_data": f"quote:del:{q['id']}"})
        markup = {"inline_keyboard": [row_btns]}
        self.api.send_message(chat_id, format_quote_card_html(q, total_count=total), reply_to_message_id=message_id, thread_id=thread_id, reply_markup=markup)

    # ── 5. 定时播报器执行引擎 ──────────────────────────────────
    def _compose_broadcast_html(self, job: dict) -> str:
        parts: list[str] = []
        raw_content = str(job.get("content") or "").strip()
        if raw_content:
            parts.append(raw_content)
        mode = str(job.get("dynamic_mode") or "none").lower()
        return "\n\n".join(p for p in parts if p).strip()

    def execute_broadcast_job(self, job: dict, *, day: str = "", test_only: bool = False) -> dict:
        raw_cids = str(job.get("chat_ids") or "").replace("，", ",").replace(" ", ",")
        targets: list[int] = []
        for seg in raw_cids.split(","):
            s = seg.strip()
            if not s:
                continue
            try:
                cid = int(s)
                if cid not in targets:
                    targets.append(cid)
            except ValueError:
                continue
        if not targets:
            # 留空则发往所有开启了非静音的活跃群组
            for g in self.storage.list_chat_settings():
                cid = int(g["chat_id"])
                if cid < 0 and not g.get("muted") and self.config.is_chat_allowed(cid, "supergroup"):
                    targets.append(cid)
        if not targets:
            raise RuntimeError("没有可用的目标群组，请填写目标 Chat ID")

        body = self._compose_broadcast_html(job)
        if not body:
            raise RuntimeError("播报内容为空（正文与动态模块均无内容）")

        sent_ok: list[int] = []
        errors: list[str] = []
        pin_flag = bool(job.get("pin_message"))
        for cid in targets:
            try:
                sent = self.api.send_message(cid, body, disable_preview=True)
                if pin_flag and isinstance(sent, dict) and sent.get("message_id"):
                    self.api.pin_chat_message(cid, int(sent["message_id"]), disable_notification=True)
                sent_ok.append(cid)
            except Exception as exc:
                errors.append(f"{cid}: {str(exc)[:60]}")

        if not test_only and job.get("id"):
            self.storage.mark_broadcast_run(
                int(job["id"]),
                day=day or self.storage.day_key(),
                ok=bool(sent_ok),
                status_msg=f"已推送 {len(sent_ok)}/{len(targets)} 个群",
                error="; ".join(errors),
            )
        return {"ok": bool(sent_ok), "sent": sent_ok, "errors": errors, "preview_len": len(body)}

    def _run_due_broadcasts(self, now_dt: datetime, day: str, rt: dict) -> None:
        if not rt.get("broadcasts_enabled", True):
            return
        iso_wd = str(now_dt.isoweekday())  # 1=Mon .. 7=Sun
        for job in self.storage.list_scheduled_broadcasts(enabled_only=True):
            if str(job.get("last_run_day") or "") == day:
                continue
            wds = {w.strip() for w in str(job.get("weekdays") or "1,2,3,4,5,6,7").split(",") if w.strip()}
            if iso_wd not in wds:
                continue
            h = int(job.get("hour", 20))
            m = int(job.get("minute", 0))
            # 到达设定时刻后的 15 分钟窗口内触发，避免重启错过后在半夜补发
            now_min = now_dt.hour * 60 + now_dt.minute
            target_min = h * 60 + m
            if target_min <= now_min < target_min + 15:
                try:
                    self.execute_broadcast_job(job, day=day, test_only=False)
                except Exception as exc:
                    log.warning("scheduled broadcast #%s failed: %s", job.get("id"), exc)
                    self.storage.mark_broadcast_run(int(job["id"]), day=day, ok=False, error=str(exc))

    # ── 6. 统一分发入口（自然语言 / 命令 / 回调按钮）──────────
    def _try_handle_extension_command(
        self,
        *,
        cmd: str,
        arg: str,
        chat_id: int,
        chat_type: str,
        chat_title: str,
        message_id: int,
        thread_id: int | None,
        user_id: int,
        user_name: str,
        username: str,
        is_owner: bool,
        reply_to: dict,
        raw_msg: dict,
        cs: dict,
        rt: dict,
    ) -> bool:
        if cmd in {"diag", "vision", "see"}:
            if not self._feature_enabled("vision", chat_type=chat_type, cs=cs, rt=rt):
                return True
            if not self._handle_vision_request(
                chat_id=chat_id, chat_type=chat_type, message_id=message_id, thread_id=thread_id,
                user_id=user_id, user_name=user_name, is_owner=is_owner, prompt_text=arg, msg=raw_msg, cs=cs, rt=rt,
            ):
                self.api.send_message(
                    chat_id,
                    "汪～请<b>带上截图</b>发送 <code>/ccdiag 问题说明</code>，或者直接<b>回复一张报错截图</b>发 <code>/ccdiag</code>，我就能帮你看图排查啦！",
                    reply_to_message_id=message_id,
                    thread_id=thread_id,
                )
            return True
        if cmd in {"sign", "checkin"}:
            self._handle_checkin(
                chat_id=chat_id, chat_type=chat_type, message_id=message_id, thread_id=thread_id,
                user_id=user_id, user_name=user_name, username=username, cs=cs, rt=rt,
            )
            return True
        if cmd in {"rank", "bones", "top"}:
            self._handle_rank(
                chat_id=chat_id, chat_type=chat_type, chat_title=chat_title,
                message_id=message_id, thread_id=thread_id, cs=cs, rt=rt,
            )
            return True
        if cmd == "quote":
            self._handle_quote_save(
                chat_id=chat_id, chat_type=chat_type, chat_title=chat_title,
                message_id=message_id, thread_id=thread_id, user_id=user_id, user_name=user_name,
                reply_to=reply_to, cs=cs, rt=rt,
            )
            return True
        if cmd == "quotes":
            self._handle_quote_show(
                chat_id=chat_id, chat_type=chat_type, chat_title=chat_title,
                message_id=message_id, thread_id=thread_id, arg=arg, cs=cs, rt=rt,
            )
            return True
        return False

    def _try_handle_extension_natural(
        self,
        *,
        text: str,
        chat_id: int,
        chat_type: str,
        chat_title: str,
        message_id: int,
        thread_id: int | None,
        user_id: int,
        user_name: str,
        username: str,
        is_owner: bool,
        reply_to: dict,
        cs: dict,
        rt: dict,
    ) -> bool:
        clean = " ".join(text.split())
        if not clean or len(clean) > 48:
            return False

        m = MOVIE_SEARCH_NATURAL_RE.match(clean)
        mp = MOVIE_PICK_NATURAL_RE.fullmatch(clean)
        if CHECKIN_NATURAL_RE.fullmatch(clean):
            self._handle_checkin(
                chat_id=chat_id, chat_type=chat_type, message_id=message_id, thread_id=thread_id,
                user_id=user_id, user_name=user_name, username=username, cs=cs, rt=rt,
            )
            return True
        if RANK_NATURAL_RE.fullmatch(clean):
            self._handle_rank(
                chat_id=chat_id, chat_type=chat_type, chat_title=chat_title,
                message_id=message_id, thread_id=thread_id, cs=cs, rt=rt,
            )
            return True
        if QUOTE_SAVE_NATURAL_RE.fullmatch(clean) and reply_to:
            self._handle_quote_save(
                chat_id=chat_id, chat_type=chat_type, chat_title=chat_title,
                message_id=message_id, thread_id=thread_id, user_id=user_id, user_name=user_name,
                reply_to=reply_to, cs=cs, rt=rt,
            )
            return True
        if QUOTE_SHOW_NATURAL_RE.fullmatch(clean):
            self._handle_quote_show(
                chat_id=chat_id, chat_type=chat_type, chat_title=chat_title,
                message_id=message_id, thread_id=thread_id, arg="", cs=cs, rt=rt,
            )
            return True
        mt = TICKET_NATURAL_RE.match(clean)
        return False

    def _try_handle_extension_callback(
        self,
        *,
        data: str,
        cq_id: str,
        chat_id: int,
        msg_id: int,
        thread_id: int | None,
        user_id: int,
        is_owner: bool,
        msg: dict,
    ) -> bool:
        rt = self.runtime.get_all()
        chat_obj = msg.get("chat") or {}
        chat_title = str(chat_obj.get("title") or chat_obj.get("username") or "")
        chat_type = str(chat_obj.get("type") or ("group" if chat_id < 0 else "private"))
        cs = self.storage.get_chat_settings(chat_id) if chat_type != "private" else {}

        if data.startswith("welcome:"):
            act = data.split(":", 1)[1]
            is_off = self._is_official_chat(chat_id, chat_type, cs=cs)
            if act == "help":
                self.api.answer_callback_query(cq_id)
                persona = self._effective_persona(chat_id)
                self.api.send_message(
                    chat_id,
                    build_help_html(
                        self.config.bot_name,
                        self.bot_username,
                        is_owner=is_owner,
                        is_official=is_off,
                        owner_fallback_enabled=bool(cs.get("owner_fallback_enabled", False)) if chat_type != "private" else True,
                        image_enabled=self.image_gen.enabled,
                        movie_enabled=bool(rt.get("movie_enabled", True)),
                        vision_enabled=bool(rt.get("vision_enabled", True)),
                        fun_enabled=bool(rt.get("fun_enabled", True)),
                        portal_enabled=bool(rt.get("portal_enabled", True)) and bool(cs.get("portal_enabled", False)),
                        persona_name=str(persona.get("name") or ""),
                    ),
                    thread_id=thread_id,
                )
                return True
            return True


        if data.startswith("quote:"):
            if not self._feature_enabled("fun", chat_type=chat_type, cs=cs, rt=rt) or not rt.get("quotes_enabled", True):
                self.api.answer_callback_query(cq_id, "金句墙功能当前已关闭", show_alert=True)
                return True
            parts = data.split(":")
            act = parts[1] if len(parts) > 1 else ""
            query_cid = 0 if chat_type == "private" else chat_id
            disp_title = "全群汇总" if chat_type == "private" else chat_title
            if act == "del":
                if not is_owner:
                    self.api.answer_callback_query(cq_id, "仅管理员可删除金句", show_alert=True)
                    return True
                qid = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
                ok = self.storage.delete_quote(qid, chat_id=(0 if chat_type == "private" else chat_id)) if qid > 0 else False
                if ok and msg_id:
                    try:
                        self.api.edit_message_text(chat_id, msg_id, f"🗑️ 已将金句 <code>#{qid}</code> 从金句墙移除。", reply_markup={"inline_keyboard": []})
                    except Exception:
                        pass
                self.api.answer_callback_query(cq_id, "已删除该条金句" if ok else "该金句已不存在")
                return True
            if act == "rnd":
                excl = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
                if query_cid:
                    q = self.storage.random_quote(chat_id, exclude_id=excl)
                else:
                    pool = [x for x in self.storage.list_quotes(chat_id=0, limit=30) if int(x["id"]) != excl]
                    q = pool[0] if pool else (self.storage.list_quotes(chat_id=0, limit=1) or [None])[0]
                if not q:
                    self.api.answer_callback_query(cq_id, "还没有更多金句啦～")
                    return True
                total = self.storage.count_quotes(query_cid)
                row_btns = [{"text": "换一条金句", "callback_data": f"quote:rnd:{q['id']}"}, {"text": "最新列表", "callback_data": "quote:list:0"}]
                if is_owner:
                    row_btns.append({"text": "删除这条", "callback_data": f"quote:del:{q['id']}"})
                markup = {"inline_keyboard": [row_btns]}
                try:
                    self.api.edit_message_text(chat_id, msg_id, format_quote_card_html(q, total_count=total), reply_markup=markup, disable_preview=True)
                except Exception:
                    pass
                self.api.answer_callback_query(cq_id)
                return True
            if act == "list":
                quotes = self.storage.list_quotes(chat_id=query_cid, limit=10)
                total = self.storage.count_quotes(query_cid)
                markup = {"inline_keyboard": [[{"text": "随机抽一条", "callback_data": "quote:rnd:0"}]]}
                try:
                    self.api.edit_message_text(chat_id, msg_id, format_quote_list_html(disp_title, quotes, total), reply_markup=markup, disable_preview=True)
                except Exception:
                    pass
                self.api.answer_callback_query(cq_id)
                return True
            return True


        return False
