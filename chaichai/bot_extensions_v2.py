"""柴柴社区与工具扩展 Mixin：全国四视图天气、全局骨头小卖部（人工/本地自动发码/权益）、群抽奖、群投票、骨头打赏与群公告。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import html
import logging
import re
import secrets
import time
from typing import Any

from .gate import (
    ANIME_NATURAL_RE,
    DISCOVER_NATURAL_RE,
    LYRIC_NATURAL_RE,
    MY_ORDERS_NATURAL_RE,
    PLATFORM_RANK_NATURAL_RE,
    RATING_NATURAL_RE,
    SHOP_NATURAL_RE,
    SONG_RANK_NATURAL_RE,
    SUBTITLE_NATURAL_RE,
    detect_weather_view,
    extract_natural_weather_city,
    wants_weather_forecast,
)
from .weather import WeatherError, format_weather_html

log = logging.getLogger("chaichai.ext2")
_BJT = timezone(timedelta(hours=8))

_DELIVERY_LABELS = {
        "auto_code": "自动发码",
    "manual": "人工发放",
    "perk": "群内权益",
}
_ORDER_STATUS_LABELS = {
    "pending": "待发放",
    "fulfilled": "已发放",
    "cancelled": "已退骨头",
}


def _fmt_dt(ts: float) -> str:
    try:
        return datetime.fromtimestamp(float(ts), _BJT).strftime("%m-%d %H:%M")
    except Exception:
        return ""


def _user_mention_html(user_id: int, user_name: str, username: str = "") -> str:
    label = html.escape(str(user_name or f"用户{user_id}")[:40])
    if username:
        return f'<a href="tg://user?id={int(user_id)}">{label}</a> (@{html.escape(username.lstrip("@"))})'
    return f'<a href="tg://user?id={int(user_id)}">{label}</a>'


def _format_raffle_card_html(r: dict) -> str:
    rid = int(r["id"])
    prize = html.escape(str(r.get("prize") or "神秘奖品"))
    wc = int(r.get("winner_count") or 1)
    cnt = int(r.get("entry_count") or 0)
    cost = int(r.get("entry_cost_bones") or 0)
    req_ck = bool(r.get("require_checkin"))
    status = str(r.get("status") or "open")
    ends_s = _fmt_dt(float(r.get("ends_at") or 0))
    creator = html.escape(str(r.get("creator_name") or "管理员"))

    reqs: list[str] = []
    if cost > 0:
        reqs.append(f"消耗 {cost} 根骨头")
    if req_ck:
        reqs.append("需先在本群 /ccsign 签到")
    req_line = " · ".join(reqs) if reqs else "免费零门槛"

    if status == "open":
        return (
            f"<b>🎉 群抽奖 #{rid} 进行中</b>\n\n"
            f"🎁 <b>奖品</b>：{prize}\n"
            f"🏆 <b>名额</b>：抽取 <b>{wc}</b> 位幸运群友\n"
            f"🐾 <b>门槛</b>：{html.escape(req_line)}\n"
            f"⏰ <b>开奖时间</b>：{ends_s}（北京时间）\n"
            f"👥 <b>当前已报名</b>：<b>{cnt}</b> 人 · 发起人：{creator}\n\n"
            f"<i>点击下方按钮立即报名，到点自动公正开奖并公示！</i>"
        )
    if status == "cancelled":
        return (
            f"<b>🚫 群抽奖 #{rid} 已取消</b>\n\n"
            f"🎁 <b>奖品</b>：{prize}\n"
            f"👥 原报名人数：{cnt} 人（如收取过骨头已全部自动退还）"
        )

    winners = r.get("winners") or []
    if winners:
        w_lines = [
            f"  {i}. {_user_mention_html(int(w['user_id']), str(w.get('user_name') or ''), str(w.get('username') or ''))}"
            for i, w in enumerate(winners, start=1)
        ]
        w_block = "\n".join(w_lines)
    else:
        w_block = "  <i>本场无人报名，流拍啦～</i>"
    return (
        f"<b>🎊 群抽奖 #{rid} 已开奖！</b>\n\n"
        f"🎁 <b>奖品</b>：{prize}\n"
        f"👥 <b>参与人数</b>：{cnt} 人 · 抽取 {wc} 位\n"
        f"🏆 <b>中奖名单</b>：\n{w_block}\n\n"
        f"<i>恭喜以上中奖群友！请联系发起人（{creator}）核对领奖～</i>"
    )


def _raffle_markup(r: dict) -> dict | None:
    if str(r.get("status") or "") != "open":
        return None
    rid = int(r["id"])
    cnt = int(r.get("entry_count") or 0)
    cost = int(r.get("entry_cost_bones") or 0)
    join_txt = f"🐾 我要参加（{cnt}人 · {cost}骨头）" if cost > 0 else f"🐾 我要参加（{cnt}人）"
    return {
        "inline_keyboard": [
            [{"text": join_txt, "callback_data": f"rf:join:{rid}"}],
            [
                {"text": "提前开奖（管理员）", "callback_data": f"rf:draw:{rid}"},
                {"text": "取消抽奖", "callback_data": f"rf:cancel:{rid}"},
            ],
        ]
    }


def _format_shop_html(chat_title: str, items: list[dict], balance: int) -> str:
    lines = [
        f"<b>🦴 柴柴骨头小卖部 · {html.escape(chat_title or '积分商城')}</b>",
        f"<i>你当前可用余额：<b>{balance}</b> 根骨头 · 每天 /ccsign 签到或猜电影可攒骨头</i>",
        "",
    ]
    if not items:
        lines.append("货架暂时空空如也～等主人在管理后台上架福利奖品后再来逛吧！")
        return "\n".join(lines)
    for idx, it in enumerate(items[:10], start=1):
        name = html.escape(str(it.get("name") or "神秘奖品"))
        cost = int(it.get("cost_bones") or 0)
        eff_stock = int(it.get("effective_stock", -1))
        stock_s = "不限量" if eff_stock < 0 else (f"余 {eff_stock} 份" if eff_stock > 0 else "已兑完")
        dtype = _DELIVERY_LABELS.get(str(it.get("delivery_type") or "manual"), "人工发放")
        lim = int(it.get("per_user_limit") or 0)
        lim_s = f" · 限兑{lim}次" if lim > 0 else ""
        lines.append(f"<b>{idx}. {name}</b>  —  <code>{cost} 骨头</code>")
        desc = str(it.get("description") or "").strip()
        meta = f"{dtype} · {stock_s}{lim_s}"
        lines.append(f"   <i>{html.escape(meta)}" + (f" · {html.escape(desc[:56])}" if desc else "") + "</i>")
    lines.append("\n<i>点击下方按钮选择想兑换的奖品（兑换前会二次确认）；发 <code>/ccmyorders</code> 可查兑换记录。</i>")
    return "\n".join(lines)


class ChaiChaiExtensionsV2Mixin:
    """挂载在 ChaiChaiBot 上的第二批生态与互动扩展能力。"""

    def _init_extensions_v2_state(self) -> None:
        self._last_ops_check_at: float = 0.0
        self._last_raffle_check_at: float = 0.0
        self._sub_cooldowns: dict[tuple[int, int], float] = {}

    def _is_chat_admin_or_owner(self, chat_id: int, user_id: int, *, is_owner: bool, chat_type: str = "", username: str = "") -> bool:
        if is_owner:
            return True
        if hasattr(self, "_has_perm") and self._has_perm(user_id=user_id, username=username, chat_id=chat_id, perm="fun_admin"):
            return True
        if chat_type == "private":
            return False
        if user_id == 1087968824:  # GroupAnonymousBot
            return True
        member = self.api.get_chat_member(chat_id, user_id)
        status = str(member.get("status") or "").lower()
        return status in {"creator", "administrator"}

    # ── 1. 爱优腾芒热播榜 (/ccbang) ──────────────────────────


    # ── 2. 多源口碑评分 (/ccrate) ─────────────────────────────

    # ── 3. Bangumi 每日新番与搜番 (/ccanime) ──────────────────


    # ── 4. ASSRT 中文字幕一键代找 (/ccsub) ────────────────────


    # ── 5. 本群 官方发现页片单 (/cclist) ────────────────────


    # ── 6. 歌词反查 (/cclyric) 与 本群点歌热榜 (/ccsongrank) ──


    # ── 7. 群抽奖 (/ccraffle) & 快速投票 (/ccpoll) ───────────
    def _handle_raffle_cmd(
        self,
        *,
        chat_id: int,
        chat_type: str,
        chat_title: str,
        message_id: int,
        thread_id: int | None,
        user_id: int,
        user_name: str,
        is_owner: bool,
        arg: str,
        cs: dict,
        rt: dict,
    ) -> None:
        if not rt.get("raffle_enabled", True) or not self._feature_enabled("fun", chat_type=chat_type, cs=cs, rt=rt):
            return
        if chat_type == "private":
            self.api.send_message(chat_id, "群抽奖请在目标群聊中发送 <code>/ccraffle 奖品 | 人数 | 分钟 [| 骨头门槛]</code>，或在柴柴管理后台一键发起哦～", reply_to_message_id=message_id)
            return
        if not self._is_chat_admin_or_owner(chat_id, user_id, is_owner=is_owner, chat_type=chat_type):
            self.api.send_message(chat_id, "汪～发起群抽奖需要本群管理员或柴柴主人权限哦。", reply_to_message_id=message_id, thread_id=thread_id)
            return
        raw = str(arg or "").strip()
        if not raw:
            ex_prize = "本群 买断兑换码" if self._is_official_chat(chat_id, chat_type, cs=cs) else "周末奶茶免单券"
            self.api.send_message(
                chat_id,
                "<b>发起群抽奖用法</b>\n"
                "• <code>/ccraffle 奖品名称 | 中奖人数 | 时长分钟 [| 骨头报名费] [| 签到]</code>\n"
                f"• 示例：<code>/ccraffle {ex_prize} | 2 | 60</code>\n"
                "• 骨头抽奖示例：<code>/ccraffle 神秘周边 | 1 | 120 | 20 | 签到</code>\n"
                "• 简写：<code>/ccraffle 幸运奖 1 30</code>（1人 · 30分钟）",
                reply_to_message_id=message_id,
                thread_id=thread_id,
            )
            return

        prize = ""
        winner_count = 1
        minutes = 30
        cost_bones = 0
        req_checkin = False

        if "|" in raw or "｜" in raw:
            parts = [p.strip() for p in re.split(r"[|｜]", raw) if p.strip()]
            prize = parts[0] if parts else ""
            if len(parts) >= 2 and re.search(r"\d+", parts[1]):
                winner_count = int(re.search(r"\d+", parts[1]).group(0))  # type: ignore[union-attr]
            if len(parts) >= 3 and re.search(r"\d+", parts[2]):
                m_val = int(re.search(r"\d+", parts[2]).group(0))  # type: ignore[union-attr]
                minutes = m_val * 60 if any(u in parts[2].lower() for u in ("小时", "h", "hr")) else m_val
            for extra in parts[3:]:
                if "签到" in extra:
                    req_checkin = True
                elif re.search(r"\d+", extra):
                    cost_bones = int(re.search(r"\d+", extra).group(0))  # type: ignore[union-attr]
        else:
            toks = raw.split()
            if len(toks) >= 3 and toks[-1].isdigit() and toks[-2].isdigit():
                prize = " ".join(toks[:-2])
                winner_count = int(toks[-2])
                minutes = int(toks[-1])
            elif len(toks) >= 2 and toks[-1].isdigit():
                prize = " ".join(toks[:-1])
                winner_count = int(toks[-1])
            else:
                prize = raw

        try:
            raffle = self.storage.create_raffle(
                chat_id=chat_id,
                chat_title=chat_title,
                thread_id=thread_id,
                prize=prize,
                winner_count=winner_count,
                entry_cost_bones=cost_bones,
                require_checkin=req_checkin,
                creator_id=user_id,
                creator_name=user_name,
                duration_sec=max(1, minutes) * 60,
            )
        except ValueError as exc:
            self.api.send_message(chat_id, f"汪呜…{html.escape(str(exc))}", reply_to_message_id=message_id, thread_id=thread_id)
            return

        sent = self.api.send_message(
            chat_id,
            _format_raffle_card_html(raffle),
            thread_id=thread_id,
            reply_markup=_raffle_markup(raffle),
        )
        mid = int((sent or {}).get("message_id") or 0)
        if mid:
            self.storage.set_raffle_message_id(int(raffle["id"]), mid)
        self.storage.record_bot_event(chat_id, user_id, "raffle_start", prize[:80])

    def _finalize_raffle_announcement(self, raffle: dict) -> None:
        chat_id = int(raffle["chat_id"])
        mid = int(raffle.get("message_id") or 0)
        thread_id = raffle.get("thread_id")
        card_html = _format_raffle_card_html(raffle)
        if mid > 0:
            try:
                self.api.edit_message_text(chat_id, mid, card_html, reply_markup=None, disable_preview=True)
            except Exception:
                pass
        if raffle.get("status") == "drawn":
            winners = raffle.get("winners") or []
            if winners:
                mentions = "、".join(_user_mention_html(int(w["user_id"]), str(w.get("user_name") or ""), str(w.get("username") or "")) for w in winners)
                self.api.send_message(
                    chat_id,
                    f"🎉 <b>开奖啦！</b> 群抽奖 #{raffle['id']}【{html.escape(str(raffle.get('prize') or ''))}】\n"
                    f"恭喜中奖：{mentions}\n<i>共 {int(raffle.get('entry_count') or 0)} 人参与，请尽快联系管理员领奖～</i>",
                    thread_id=thread_id,
                    reply_to_message_id=mid or None,
                )
            else:
                self.api.send_message(
                    chat_id,
                    f"群抽奖 #{raffle['id']}【{html.escape(str(raffle.get('prize') or ''))}】时间到，本场无人报名已自动结束～",
                    thread_id=thread_id,
                )

    def _handle_poll_cmd(
        self,
        *,
        chat_id: int,
        chat_type: str,
        message_id: int,
        thread_id: int | None,
        arg: str,
        cs: dict,
        rt: dict,
    ) -> None:
        if not rt.get("raffle_enabled", True) or not self._feature_enabled("fun", chat_type=chat_type, cs=cs, rt=rt):
            return
        raw = str(arg or "").strip()
        if not raw or ("|" not in raw and "｜" not in raw):
            self.api.send_message(
                chat_id,
                "<b>快速发起群投票用法</b>\n"
                "• <code>/ccpoll 问题 | 选项1 | 选项2 [| 选项3...]</code>\n"
                "• 加 <code>[多选]</code> 支持多选，加 <code>[匿名]</code> 开启匿名投票\n"
                "• 示例：<code>/ccpoll [多选] 下个版本最想先做哪个？ | 字幕样式自定义 | 弹幕过滤 | 播放列表</code>",
                reply_to_message_id=message_id,
                thread_id=thread_id,
            )
            return
        multi = "[多选]" in raw or "【多选】" in raw
        anon = "[匿名]" in raw or "【匿名】" in raw
        clean = re.sub(r"[\[【](?:多选|匿名)[\]】]", "", raw).strip()
        parts = [p.strip() for p in re.split(r"[|｜]", clean) if p.strip()]
        if len(parts) < 3:
            self.api.send_message(chat_id, "请用 <code>|</code> 分隔投票标题和至少 2 个选项哦～", reply_to_message_id=message_id, thread_id=thread_id)
            return
        try:
            self.api.send_poll(
                chat_id,
                parts[0],
                parts[1:11],
                is_anonymous=anon,
                allows_multiple_answers=multi,
                reply_to_message_id=message_id,
                thread_id=thread_id,
            )
        except Exception as exc:
            self.api.send_message(chat_id, f"发起投票失败：{html.escape(str(exc)[:100])}", reply_to_message_id=message_id, thread_id=thread_id)

    def _enrich_shop_items(self, items: list[dict]) -> list[dict]:
        return [dict(it) for it in (items or [])]

    def _bone_redeem_guard(
        self,
        *,
        item: dict,
        scope_chat: int,
        user_id: int,
        is_owner: bool,
        rt: dict,
    ) -> tuple[bool, str]:
        """骨头商店兑换风控守卫：黑名单、官方群白名单、主卡池真人活跃门槛与全局熔断阀。"""
        blocked = self._parse_id_set(rt.get("bone_blocked_user_ids"))
        if int(user_id) in blocked:
            return False, "你的骨头账户已被风控冻结，暂无法兑换奖品（如有疑问请联系管理员）。"
        allowed = self._parse_id_set(rt.get("bone_allowed_chat_ids"))
        if allowed and int(scope_chat) < 0 and int(scope_chat) not in allowed:
            return False, "仅限在指定积分群或私聊中使用骨头兑换奖品哦～"
        dtype = str(item.get("delivery_type") or "manual")
        return True, ""


    # ── 8. 骨头小卖部：兑换奖品 (/ccshop /ccmyorders /ccgive) ─
    def _build_shop_markup(self, items: list[dict], chat_id: int) -> dict:
        rows: list[list[dict]] = []
        row: list[dict] = []
        for idx, it in enumerate(items[:10], start=1):
            eff_stock = int(it.get("effective_stock", -1))
            sold_out = eff_stock == 0
            label = f"{idx}. {str(it.get('name') or '')[:10]}" + (" (空)" if sold_out else f" · {int(it['cost_bones'])}🦴")
            row.append({"text": label, "callback_data": f"sh:pick:{it['id']}:{chat_id}"})
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append(
            [
                {"text": "我的兑换记录", "callback_data": "sh:orders:0:0"},
                {"text": "刷新货架", "callback_data": f"sh:ref:0:{chat_id}"},
            ]
        )
        return {"inline_keyboard": rows}

    def _build_shop_panel_payload(self, chat_id: int) -> tuple[str, dict]:
        """构建可置顶在群里的常驻「骨头商店 & 每日签到」入口卡（点击均仅本人可见，0 群刷屏）。"""
        is_off = self._is_official_chat(chat_id)
        items = self._enrich_shop_items(self.storage.list_shop_items(chat_id=chat_id, enabled_only=True, is_official=is_off))
        rt = self.runtime.get_all()
        daily_cap = int(rt["bone_daily_earn_cap"]) if rt.get("bone_daily_earn_cap") is not None else 45
        lines = [
            "<b>🦴 柴柴骨头小卖部 · 群内常驻活动台</b>",
            "<i>点击下方按钮即可签到、群内直接逛商店、查订单与排行（无需私聊）。</i>",
            "",
        ]
        if items:
            lines.append("<b>当前在架福利</b>")
            for idx, it in enumerate(items[:8], start=1):
                eff_st = int(it.get("effective_stock", -1))
                st_txt = "已兑完" if eff_st == 0 else ("不限量" if eff_st < 0 else f"余 {eff_st} 份")
                lines.append(f"• {idx}. <b>{html.escape(str(it['name']))}</b>  —  <b>{int(it['cost_bones'])}</b> 骨头（{st_txt}）")
        else:
            lines.append("<i>货架正在备货中，先点下方签到攒骨头吧～</i>")
        lines.append("")
        lines.append(f"<i>每日自然获取骨头上限 {daily_cap} 根 · 群内直接点选兑换，虚拟卡密仍私聊防泄露。</i>")

        cid = int(chat_id)
        rows: list[list[dict]] = [
            [
                {"text": "📅 每日签到领骨头", "callback_data": f"panel:sign:{cid}"},
                {"text": "🦴 打开骨头商店", "callback_data": f"panel:shop:{cid}"},
            ],
            [
                {"text": "📦 我的兑换记录", "callback_data": f"panel:orders:{cid}"},
                {"text": "🏆 我的骨头与排行", "callback_data": f"panel:rank:{cid}"},
            ],
        ]
        return "\n".join(lines), {"inline_keyboard": rows}

    def publish_shop_panel(self, chat_id: int, *, pin: bool = True, thread_id: int | None = None) -> dict:
        """发送并置顶骨头商店常驻入口卡到目标群，返回发送与置顶结果。"""
        cid = int(chat_id)
        if cid >= 0:
            raise ValueError("请选择一个有效的群组 Chat ID（负数）")
        body, markup = self._build_shop_panel_payload(cid)
        sent = self.api.send_message(cid, body, thread_id=thread_id, reply_markup=markup, disable_preview=True)
        mid = int((sent or {}).get("message_id") or 0)
        pinned = False
        if pin and mid > 0:
            try:
                pinned = bool(self.api.pin_chat_message(cid, mid))
            except Exception:
                pinned = False
        if mid > 0:
            self.storage.set_kv(f"shop_panel_mid:{cid}", str(mid))
        return {"ok": mid > 0, "chat_id": cid, "message_id": mid, "pinned": pinned}

    def _send_shop_to_user_dm(self, *, user_id: int, scope_chat: int, chat_title: str, rt: dict) -> bool:
        """将完整骨头商店货架（绑定全局骨头余额）私聊发送给用户本人（仅本人可见）。"""
        is_off = True if int(scope_chat) >= 0 else self._is_official_chat(int(scope_chat))
        items = self._enrich_shop_items(self.storage.list_shop_items(chat_id=scope_chat, enabled_only=True, is_official=is_off))
        bal = int(self.storage.get_user_bones(0, user_id).get("bones") or 0)
        body = _format_shop_html(chat_title or "骨头小卖部", items, bal)
        markup = self._build_shop_markup(items, scope_chat or user_id)
        try:
            self.api.send_message(int(user_id), body, reply_markup=markup, disable_preview=True)
            return True
        except Exception:
            return False

    def _handle_shop(
        self,
        *,
        chat_id: int,
        chat_type: str,
        chat_title: str,
        message_id: int,
        thread_id: int | None,
        user_id: int,
        is_owner: bool = False,
        arg: str = "",
        cs: dict,
        rt: dict,
    ) -> None:
        sub = str(arg or "").strip().lower()
        if sub in {"pin", "置顶", "panel", "面板"}:
            if chat_type == "private":
                self.api.send_message(chat_id, "请在需要置顶商店入口的群里发送 <code>/ccshop pin</code>，或在管理后台一键置顶哦～", reply_to_message_id=message_id)
                return
            if not self._is_chat_admin_or_owner(chat_id, user_id, is_owner=is_owner, chat_type=chat_type):
                self.api.send_message(chat_id, "只有本群管理员或柴柴主人可以置顶商店入口卡哦～", reply_to_message_id=message_id, thread_id=thread_id)
                return
            res = self.publish_shop_panel(chat_id, pin=True, thread_id=thread_id)
            if not res.get("pinned"):
                tip = self.api.send_message(chat_id, "已发送骨头商店入口卡（未自动置顶，请检查柴柴是否拥有群置顶权限，或手动置顶上方卡片）。", thread_id=thread_id)
                tip_mid = int((tip or {}).get("message_id") or 0)
                self._schedule_auto_delete(chat_id, [tip_mid, message_id], delay_sec=15, rt=rt)
            elif message_id > 0:
                self._schedule_auto_delete(chat_id, [message_id], delay_sec=5, rt=rt)
            return

        if not rt.get("shop_enabled", True) or not self._feature_enabled("fun", chat_type=chat_type, cs=cs, rt=rt):
            return
        scope_chat = chat_id if chat_type != "private" else 0
        is_off = self._is_official_chat(chat_id, chat_type, cs=cs)
        # 商店直接在当前会话展示货架与全局互通骨头余额；外部通用群自动隐藏主卡池/本群 商品
        items = self._enrich_shop_items(self.storage.list_shop_items(chat_id=scope_chat, enabled_only=True, is_official=is_off))
        bal = int(self.storage.get_user_bones(0, user_id).get("bones") or 0)
        body = _format_shop_html(chat_title if chat_type != "private" else "全部可用奖品", items, bal)
        markup = self._build_shop_markup(items, scope_chat or chat_id)
        sent = self.api.send_message(chat_id, body, reply_to_message_id=message_id, thread_id=thread_id, reply_markup=markup, disable_preview=True)
        if chat_type != "private" and chat_id < 0:
            bot_mid = int((sent or {}).get("message_id") or 0)
            raw_del = rt.get("group_activity_auto_delete_sec", 25)
            auto_del = int(raw_del) if raw_del is not None else 25
            if auto_del > 0:
                self._schedule_auto_delete(chat_id, [bot_mid, message_id], delay_sec=max(60, auto_del), rt=rt)

    def _format_my_orders_html(self, user_id: int, *, include_codes: bool = True) -> str:
        orders = self.storage.list_redemptions(user_id=user_id, limit=12)
        if not orders:
            return "你还没有兑换过奖品哦～发 <code>/ccshop</code> 逛逛柴柴骨头小卖部吧！"
        lines = ["<b>🦴 我的骨头兑换记录</b>", ""]
        for o in orders[:10]:
            st = _ORDER_STATUS_LABELS.get(str(o.get("status") or ""), str(o.get("status") or ""))
            t_s = _fmt_dt(float(o.get("created_at") or 0))
            lines.append(
                f"• <code>{html.escape(str(o['order_no']))}</code>  <b>{html.escape(str(o['item_name']))}</b>\n"
                f"  状态：<b>{html.escape(st)}</b> · 消耗 {int(o['cost_bones'])} 骨头 · {t_s}"
            )
            if include_codes and o.get("delivered_code") and o.get("status") != "cancelled":
                lines.append(f"  🎁 兑换码：<code>{html.escape(str(o['delivered_code']))}</code>")
                if not o.get("dm_delivered"):
                    self.storage.mark_redemption_dm_delivered(int(o["id"]), True)
            elif not include_codes and o.get("delivered_code") and o.get("status") != "cancelled":
                lines.append("  <i>（含专属兑换码，为防泄露请私聊柴柴发送 /ccmyorders 查看）</i>")
            if o.get("note") and o.get("status") != "pending":
                lines.append(f"  备注：<i>{html.escape(str(o['note'])[:80])}</i>")
        return "\n".join(lines)

    def _handle_my_orders(
        self,
        *,
        chat_id: int,
        chat_type: str,
        message_id: int,
        thread_id: int | None,
        user_id: int,
        cs: dict | None = None,
        rt: dict | None = None,
    ) -> None:
        eff_rt = rt if rt is not None else self.runtime.get_all()
        eff_cs = cs if cs is not None else (self.storage.get_chat_settings(chat_id) if chat_type != "private" else {})
        if chat_type != "private" and (
            not eff_rt.get("shop_enabled", True) or not self._feature_enabled("fun", chat_type=chat_type, cs=eff_cs, rt=eff_rt)
        ):
            return
        # 直接在当前会话展示订单记录（群内自动隐藏明文卡密防泄露，不再强制拦截去私聊）
        body = self._format_my_orders_html(user_id, include_codes=(chat_type == "private"))
        sent = self.api.send_message(chat_id, body, reply_to_message_id=message_id, thread_id=thread_id, disable_preview=True)
        if chat_type != "private" and chat_id < 0:
            bot_mid = int((sent or {}).get("message_id") or 0)
            self._schedule_auto_delete(chat_id, [bot_mid, message_id], rt=eff_rt)

    def _notify_owners_new_order(self, order: dict) -> None:
        owners = self.config.owner_tg_ids
        if not owners:
            return
        who = _user_mention_html(int(order["user_id"]), str(order.get("user_name") or ""), str(order.get("username") or ""))
        txt = (
            f"<b>🛒 新骨头兑换单待处理</b>\n\n"
            f"• 单号：<code>{html.escape(str(order['order_no']))}</code>\n"
            f"• 奖品：<b>{html.escape(str(order['item_name']))}</b>（消耗 {int(order['cost_bones'])} 骨头）\n"
            f"• 兑换人：{who}\n"
            f"• 来源群：{html.escape(str(order.get('chat_title') or order.get('chat_id')))}\n"
            f"• 时间：{_fmt_dt(float(order.get('created_at') or 0))}\n\n"
            f"<i>发货后可点下方按钮一键标记已发，或在柴柴管理后台「骨头商店」填写发货备注。</i>"
        )
        markup = {
            "inline_keyboard": [
                [
                    {"text": "✅ 标记已发奖", "callback_data": f"sh:ok:{order['id']}:0"},
                    {"text": "↩️ 驳回并退骨头", "callback_data": f"sh:rej:{order['id']}:0"},
                ]
            ]
        }
        try:
            self.api.send_message(int(owners[0]), txt, reply_markup=markup, disable_preview=True)
        except Exception as exc:
            log.debug("notify owner order failed: %s", exc)

    def _handle_give_bones(
        self,
        *,
        chat_id: int,
        chat_type: str,
        message_id: int,
        thread_id: int | None,
        is_owner: bool,
        arg: str,
        reply_to: dict | None,
    ) -> None:
        if not is_owner:
            self.api.send_message(chat_id, "只有柴柴主人可以手动发放或调整骨头哦～", reply_to_message_id=message_id, thread_id=thread_id)
            return
        if chat_type == "private":
            self.api.send_message(chat_id, "请在对应群聊中回复某位群友并发送 <code>/ccgive 50 活动奖励</code>，或在后台「骨头商店」指定群调额～", reply_to_message_id=message_id)
            return
        if not isinstance(reply_to, dict) or not isinstance(reply_to.get("from"), dict):
            self.api.send_message(chat_id, "请先<b>回复</b>要发骨头的群友消息，再发 <code>/ccgive 50 [原因]</code>（填负数可扣除）。", reply_to_message_id=message_id, thread_id=thread_id)
            return
        toks = str(arg or "").strip().split(None, 1)
        if not toks or not re.fullmatch(r"[+-]?\d{1,6}", toks[0]):
            self.api.send_message(chat_id, "请输入整数骨头数，例如 <code>/ccgive 50 反馈优质建议</code>。", reply_to_message_id=message_id, thread_id=thread_id)
            return
        delta = int(toks[0])
        reason = (toks[1].strip() if len(toks) > 1 else "主人手动调整")[:120]
        target = reply_to["from"]
        tid = int(target.get("id") or 0)
        tname = " ".join(x for x in (target.get("first_name"), target.get("last_name")) if x).strip() or f"用户{tid}"
        tuname = str(target.get("username") or "").strip()
        res = self.storage.adjust_user_bones(
            chat_id=chat_id, user_id=tid, user_name=tname, username=tuname,
            delta=delta, reason=reason, ref_id="owner_manual",
        )
        verb = f"+{res['delta']}" if res["delta"] >= 0 else str(res["delta"])
        self.api.send_message(
            chat_id,
            f"🦴 已为 {_user_mention_html(tid, tname, tuname)} 调整骨头 <b>{verb}</b> 根\n"
            f"当前余额：<b>{res['bones']}</b> 根 · 原因：{html.escape(reason)}",
            reply_to_message_id=message_id,
            thread_id=thread_id,
        )

    # ── 9. 开发者私人运维管家 (/ccops /ccannounce) ────────────


    def _handle_announce_cmd(
        self,
        *,
        chat_id: int,
        message_id: int,
        thread_id: int | None,
        is_owner: bool,
        arg: str,
    ) -> None:
        if not is_owner:
            self.api.send_message(chat_id, "只有柴柴主人可以远程发送群公告哦～", reply_to_message_id=message_id, thread_id=thread_id)
            return
        raw = str(arg or "").strip()
        if not raw:
            chats = self.storage.list_chat_settings()
            clist = "\n".join(f"• <code>{c['chat_id']}</code>  {html.escape(str(c.get('title') or ''))}" for c in chats[:8])
            self.api.send_message(
                chat_id,
                "<b>远程官方群公告用法</b>\n"
                "<code>/ccannounce &lt;群ID或群名关键词&gt; [--pin] &lt;公告正文&gt;</code>\n\n"
                f"<b>已知群列表</b>：\n{clist or '暂无群记录'}",
                reply_to_message_id=message_id,
                thread_id=thread_id,
            )
            return
        toks = raw.split(None, 1)
        if len(toks) < 2:
            self.api.send_message(chat_id, "请在群标识后面写上公告正文哦～", reply_to_message_id=message_id, thread_id=thread_id)
            return
        target_key, body_raw = toks[0].strip(), toks[1].strip()
        pin = False
        if body_raw.startswith("--pin "):
            pin = True
            body_raw = body_raw[6:].strip()
        elif body_raw.endswith(" --pin"):
            pin = True
            body_raw = body_raw[:-6].strip()
        if not body_raw:
            self.api.send_message(chat_id, "公告正文不能为空哦～", reply_to_message_id=message_id, thread_id=thread_id)
            return

        target_chat_id = 0
        target_title = target_key
        if target_key.lstrip("-").isdigit():
            target_chat_id = int(target_key)
        else:
            for c in self.storage.list_chat_settings():
                if target_key.lower() in str(c.get("title") or "").lower():
                    target_chat_id = int(c["chat_id"])
                    target_title = str(c.get("title") or target_chat_id)
                    break
        if not target_chat_id:
            self.api.send_message(chat_id, f"未找到匹配「{html.escape(target_key)}」的群组，请改用具体 Chat ID。", reply_to_message_id=message_id, thread_id=thread_id)
            return

        formatted = f"<b>📢 官方公告</b>\n\n{html.escape(body_raw)}"
        try:
            sent = self.api.send_message(target_chat_id, formatted, disable_preview=True)
            pinned_ok = False
            if pin and isinstance(sent, dict) and sent.get("message_id"):
                pinned_ok = self.api.pin_chat_message(target_chat_id, int(sent["message_id"]))
            self.api.send_message(
                chat_id,
                f"✅ 已向 <b>{html.escape(str(target_title))}</b>（<code>{target_chat_id}</code>）发送公告"
                + ("并已自动置顶！" if pinned_ok else ("（置顶失败，请确认柴柴拥有置顶权限）" if pin else "。")),
                reply_to_message_id=message_id,
                thread_id=thread_id,
            )
        except Exception as exc:
            self.api.send_message(chat_id, f"发送公告失败：{html.escape(str(exc)[:120])}", reply_to_message_id=message_id, thread_id=thread_id)

    # ── 9.5 实时天气查询 (/ccweather) ─────────────────────────
    def _build_weather_markup(self, city: str, *, view: str = "now", show_forecast: bool = False) -> dict:
        eff_view = view if view in {"now", "hourly", "forecast", "life"} else ("forecast" if show_forecast else "now")
        c = str(city or "").strip()[:18]
        all_tabs = [
            ("now", "📍 实况总览", f"wt:now:{c}"),
            ("hourly", "🕒 逐小时", f"wt:hr:{c}"),
            ("forecast", "📅 未来7天", f"wt:fc:{c}"),
            ("life", "🌿 空气与生活", f"wt:life:{c}"),
        ]
        tab_row = [{"text": lbl, "callback_data": cb} for k, lbl, cb in all_tabs if k != eff_view]
        ref_code = {"now": "rn", "hourly": "rh", "forecast": "rf", "life": "rl"}[eff_view]
        return {
            "inline_keyboard": [
                tab_row,
                [
                    {"text": "🔄 刷新", "callback_data": f"wt:{ref_code}:{c}"},
                    {"text": "⭐ 设为默认城市", "callback_data": f"wt:def:{c}"},
                ],
            ]
        }

    def _handle_weather(
        self,
        *,
        chat_id: int,
        chat_type: str = "group",
        message_id: int,
        thread_id: int | None,
        user_id: int,
        arg: str,
        cs: dict | None = None,
        rt: dict,
        view: str = "",
        show_forecast: bool = False,
    ) -> None:
        if not rt.get("weather_enabled", True):
            return
        if chat_type != "private" and cs and cs.get("muted"):
            return
        raw = str(arg or "").strip()
        if raw.lower().startswith(("set ", "默认 ", "绑定 ")):
            city_to_bind = raw.split(None, 1)[1].strip()[:24]
            if not city_to_bind:
                self.api.send_message(chat_id, "请在后面写上城市名，例如 <code>/ccweather set 上海</code>。", reply_to_message_id=message_id, thread_id=thread_id)
                return
            try:
                _, _, std_city = self.weather.resolve_city(city_to_bind)
            except WeatherError as exc:
                self.api.send_message(chat_id, f"汪呜…{html.escape(str(exc))}", reply_to_message_id=message_id, thread_id=thread_id)
                return
            self.storage.set_kv(f"weather_city:{user_id}", std_city)
            self.api.send_message(
                chat_id,
                f"⭐ 已把你的默认城市设为 <b>{html.escape(std_city)}</b>！以后直接发 <code>天气</code> 或 <code>/ccweather</code> 就能秒查哦～",
                reply_to_message_id=message_id,
                thread_id=thread_id,
            )
            return

        city = raw
        if not city:
            city = self.storage.get_kv(f"weather_city:{user_id}", "").strip()
        if not city:
            self.api.send_message(
                chat_id,
                "汪～想查哪个城市的天气？（全国省/地级市/县级市/区县都已内置，随便搜！）\n"
                "• 实况与预报：<code>泉州天气</code>、<code>丰泽区几点下雨</code>、<code>北京朝阳未来一周</code>\n"
                "• 空气与生活：<code>义乌空气质量</code>、<code>泉州几点日落</code>、<code>晋江适合洗车吗</code>\n"
                "• 绑定默认城市：<code>/ccweather set 泉州</code>，以后发 <code>天气</code> 秒查！",
                reply_to_message_id=message_id,
                thread_id=thread_id,
            )
            return

        self.api.send_chat_action(chat_id, "typing", thread_id=thread_id)
        try:
            rep = self.weather.fetch_weather(city)
        except WeatherError as exc:
            self.api.send_message(chat_id, f"汪呜…{html.escape(str(exc))}", reply_to_message_id=message_id, thread_id=thread_id)
            return
        eff_view = view if view in {"now", "hourly", "forecast", "life"} else ("forecast" if show_forecast else "now")
        sent_w = self.api.send_message(
            chat_id,
            format_weather_html(rep, view=eff_view),
            reply_to_message_id=message_id,
            thread_id=thread_id,
            reply_markup=self._build_weather_markup(rep.city, view=eff_view),
            disable_preview=True,
        )
        if chat_type != "private" and chat_id < 0:
            bot_mid = int((sent_w or {}).get("message_id") or 0)
            self._schedule_auto_delete(chat_id, [bot_mid, message_id], rt=rt)
        self.storage.record_bot_event(chat_id, user_id, "weather", f"{rep.city}:{rep.provider}")

    # ── 定时巡检钩子（主循环自动调用） ─────────────────────────
    def _tick_v2_background(self) -> None:
        now = time.time()
        # 1. 到期抽奖自动开奖（每 15 秒扫一次）
        if now - self._last_raffle_check_at >= 15.0:
            self._last_raffle_check_at = now
            try:
                for due in self.storage.list_due_raffles(now):
                    ok, _, drawn = self.storage.draw_raffle(int(due["id"]))
                    if ok and drawn:
                        self._finalize_raffle_announcement(drawn)
            except Exception as exc:
                log.warning("tick_raffles failed: %s", exc)

        # 2. 同机服务探活与异常私聊告警（按配置间隔）

    # ── 统一 V2 命令入口 ──────────────────────────────────────
    def _try_handle_v2_command(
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
        reply_to: dict | None,
    ) -> bool:
        rt = self.runtime.get_all()
        cs = self.storage.get_chat_settings(chat_id) if chat_type != "private" else {}

        if cmd in {"raffle", "lottery"}:
            self._handle_raffle_cmd(chat_id=chat_id, chat_type=chat_type, chat_title=chat_title, message_id=message_id, thread_id=thread_id, user_id=user_id, user_name=user_name, is_owner=is_owner, arg=arg, cs=cs, rt=rt)
            return True
        if cmd == "poll":
            self._handle_poll_cmd(chat_id=chat_id, chat_type=chat_type, message_id=message_id, thread_id=thread_id, arg=arg, cs=cs, rt=rt)
            return True
        if cmd in {"shop", "store"}:
            self._handle_shop(chat_id=chat_id, chat_type=chat_type, chat_title=chat_title, message_id=message_id, thread_id=thread_id, user_id=user_id, is_owner=is_owner, arg=arg, cs=cs, rt=rt)
            return True
        if cmd == "panel":
            self._handle_shop(chat_id=chat_id, chat_type=chat_type, chat_title=chat_title, message_id=message_id, thread_id=thread_id, user_id=user_id, is_owner=is_owner, arg="pin", cs=cs, rt=rt)
            return True
        if cmd in {"myorders", "orders"}:
            self._handle_my_orders(chat_id=chat_id, chat_type=chat_type, message_id=message_id, thread_id=thread_id, user_id=user_id, cs=cs, rt=rt)
            return True
        if cmd == "give":
            self._handle_give_bones(chat_id=chat_id, chat_type=chat_type, message_id=message_id, thread_id=thread_id, is_owner=is_owner, arg=arg, reply_to=reply_to)
            return True
        if cmd == "announce":
            self._handle_announce_cmd(chat_id=chat_id, message_id=message_id, thread_id=thread_id, is_owner=is_owner, arg=arg)
            return True
        if cmd in {"weather", "wt", "tq"}:
            self._handle_weather(chat_id=chat_id, chat_type=chat_type, message_id=message_id, thread_id=thread_id, user_id=user_id, arg=arg, cs=cs, rt=rt)
            return True
        return False

    # ── 统一 V2 自然语言入口 ──────────────────────────────────
    def _try_handle_v2_natural(
        self,
        *,
        clean: str,
        chat_id: int,
        chat_type: str,
        chat_title: str,
        message_id: int,
        thread_id: int | None,
        user_id: int,
        is_owner: bool,
    ) -> bool:
        rt = self.runtime.get_all()
        cs = self.storage.get_chat_settings(chat_id) if chat_type != "private" else {}

        mb = PLATFORM_RANK_NATURAL_RE.fullmatch(clean)
        mr = RATING_NATURAL_RE.match(clean)
        ms = SUBTITLE_NATURAL_RE.match(clean)
        ma = ANIME_NATURAL_RE.fullmatch(clean)
        md = DISCOVER_NATURAL_RE.fullmatch(clean)
        ml = LYRIC_NATURAL_RE.match(clean)
        if SHOP_NATURAL_RE.fullmatch(clean):
            self._handle_shop(chat_id=chat_id, chat_type=chat_type, chat_title=chat_title, message_id=message_id, thread_id=thread_id, user_id=user_id, cs=cs, rt=rt)
            return True
        if MY_ORDERS_NATURAL_RE.fullmatch(clean):
            self._handle_my_orders(chat_id=chat_id, chat_type=chat_type, message_id=message_id, thread_id=thread_id, user_id=user_id, cs=cs, rt=rt)
            return True
        w_city = extract_natural_weather_city(clean, bot_aliases=self.config.bot_aliases)
        if w_city is not None:
            self._handle_weather(
                chat_id=chat_id,
                chat_type=chat_type,
                message_id=message_id,
                thread_id=thread_id,
                user_id=user_id,
                arg=w_city,
                cs=cs,
                rt=rt,
                view=detect_weather_view(clean),
            )
            return True
        return False

    # ── 统一 V2 Callback 入口 ─────────────────────────────────
    def _try_handle_v2_callback(
        self,
        *,
        data: str,
        cq_id: str,
        chat_id: int,
        msg_id: int,
        thread_id: int | None,
        user_id: int,
        user_name: str,
        username: str,
        is_owner: bool,
        msg: dict,
    ) -> bool:
        rt = self.runtime.get_all()
        chat_obj = msg.get("chat") or {}
        chat_title = str(chat_obj.get("title") or chat_obj.get("username") or "")
        chat_type = str(chat_obj.get("type") or ("group" if chat_id < 0 else "private"))
        cs = self.storage.get_chat_settings(chat_id) if chat_type != "private" else {}

        # A. 电影海报卡扩展快捷按钮：mv:rate / mv:det

        # B. 爱优腾芒热播榜切换/翻页

        # C. Bangumi 星期切换

        # D. ASSRT 字幕搜索/选包/下载直发

        # E. 本群 官方发现页片单浏览

        # F. 歌词卡片切歌 / 直接播放

        # G. 点歌热榜周期切换

        # G.5 常驻置顶「骨头小卖部 & 签到台」零刷屏回调（100% 仅点击者本人可见！）
        if data.startswith("panel:"):
            parts = data.split(":")
            act = parts[1] if len(parts) >= 2 else ""
            scope_cid = int(parts[2]) if len(parts) >= 3 and parts[2].lstrip("-").isdigit() else chat_id
            scope_cs = self.storage.get_chat_settings(scope_cid) if scope_cid < 0 else cs
            if not self._feature_enabled("fun", chat_type="supergroup" if scope_cid < 0 else chat_type, cs=scope_cs, rt=rt):
                self.api.answer_callback_query(cq_id, "本群互动玩法当前已关闭～", show_alert=True)
                return True
            if act == "sign":
                if not rt.get("checkin_enabled", True):
                    self.api.answer_callback_query(cq_id, "每日签到当前已关闭～", show_alert=True)
                    return True
                ck = self._execute_checkin_core(
                    chat_id=scope_cid, chat_type="supergroup" if scope_cid < 0 else chat_type,
                    user_id=user_id, user_name=user_name, username=username,
                    cs=scope_cs, rt=rt, with_movie=False,
                )
                r = ck["res"]
                if r["already_signed"]:
                    extra = "（今日已在其他群领过，全平台限 1 次）" if r.get("already_signed_elsewhere") else ""
                    alert = f"📅 {user_name} 今日已签过到{extra}\n签位：{ck['fortune_title']}\n当前骨头：{r['bones']} 根 · 连签 {r['streak']} 天"
                elif not ck["can_earn"]:
                    alert = f"📅 {user_name} 抽签：{ck['fortune_title']}\n🛡️ {ck['deny_note']}"
                else:
                    cap_s = f"（今日 {int(r.get('today_earned') or 0)}/{ck['daily_cap']}）" if ck["daily_cap"] > 0 else ""
                    alert = (
                        f"📅 {user_name} 签到成功！\n"
                        f"签位：{ck['fortune_title']}\n"
                        f"本次 +{r['earned']} 根骨头{cap_s}\n"
                        f"当前共 {r['bones']} 根 · 连签 {r['streak']} 天"
                    )
                self.api.answer_callback_query(cq_id, alert[:190], show_alert=True)
                return True
            if act == "shop":
                if not rt.get("shop_enabled", True):
                    self.api.answer_callback_query(cq_id, "骨头商店当前已关闭～", show_alert=True)
                    return True
                is_off_p = self._is_official_chat(scope_cid) if scope_cid < 0 else True
                items = self._enrich_shop_items(self.storage.list_shop_items(chat_id=scope_cid, enabled_only=True, is_official=is_off_p))
                bal = int(self.storage.get_user_bones(0, user_id).get("bones") or 0)
                body = _format_shop_html(chat_title or "骨头小卖部", items, bal)
                markup = self._build_shop_markup(items, scope_cid or chat_id)
                sent = self.api.send_message(chat_id, body, thread_id=thread_id, reply_markup=markup, disable_preview=True)
                if chat_id < 0:
                    bot_mid = int((sent or {}).get("message_id") or 0)
                    raw_del = rt.get("group_activity_auto_delete_sec", 25)
                    auto_del = int(raw_del) if raw_del is not None else 25
                    if auto_del > 0:
                        self._schedule_auto_delete(chat_id, [bot_mid], delay_sec=max(60, auto_del), rt=rt)
                self.api.answer_callback_query(cq_id, "🦴 骨头商店已在群内打开，直接点选兑换即可！")
                return True
            if act == "orders":
                if not rt.get("shop_enabled", True):
                    self.api.answer_callback_query(cq_id, "骨头商店当前已关闭～", show_alert=True)
                    return True
                orders = self.storage.list_redemptions(user_id=user_id, limit=5)
                if not orders:
                    self.api.answer_callback_query(cq_id, "📦 你还没有兑换过奖品，点「打开骨头商店」逛逛吧！", show_alert=True)
                    return True
                lines = [f"📦 {user_name} 的最近兑换记录："]
                has_code = False
                for o in orders[:5]:
                    st = _ORDER_STATUS_LABELS.get(str(o.get("status") or ""), str(o.get("status") or ""))
                    lines.append(f"• {str(o['item_name'])[:14]} · {st} (-{int(o['cost_bones'])}🦴)")
                    if o.get("delivered_code") and o.get("status") != "cancelled":
                        has_code = True
                if has_code:
                    lines.append("（含卡密订单可私聊发 /ccmyorders 取码）")
                self.api.answer_callback_query(cq_id, "\n".join(lines)[:190], show_alert=True)
                return True
            if act == "rank":
                me = self.storage.get_user_bones(scope_cid, user_id)
                top = self.storage.get_bone_leaderboard(scope_cid, limit=5)
                lines = [f"🏆 {user_name}：当前 {int(me.get('bones') or 0)} 骨头（连签 {int(me.get('streak') or 0)} 天）", "— 本群 Top 5 —"]
                for i, u in enumerate(top, start=1):
                    lines.append(f"{i}. {str(u.get('user_name') or u.get('user_id'))[:12]} · {int(u.get('bones') or 0)}🦴")
                self.api.answer_callback_query(cq_id, "\n".join(lines)[:190], show_alert=True)
                return True
            self.api.answer_callback_query(cq_id)
            return True

        # H. 群抽奖报名 / 提前开奖 / 取消
        if data.startswith("rf:"):
            parts = data.split(":")
            if len(parts) < 3 or not parts[2].isdigit():
                self.api.answer_callback_query(cq_id, "参数无效")
                return True
            act, rid = parts[1], int(parts[2])
            if act == "join":
                if not rt.get("raffle_enabled", True) or not self._feature_enabled("fun", chat_type=chat_type, cs=cs, rt=rt):
                    self.api.answer_callback_query(cq_id, "本群互动抽奖玩法当前已关闭～", show_alert=True)
                    return True
                ok, reason, raffle = self.storage.join_raffle(raffle_id=rid, user_id=user_id, user_name=user_name, username=username)
                self.api.answer_callback_query(cq_id, reason[:180], show_alert=not ok)
                if ok and raffle:
                    try:
                        self.api.edit_message_text(chat_id, msg_id, _format_raffle_card_html(raffle), reply_markup=_raffle_markup(raffle), disable_preview=True)
                    except Exception:
                        pass
                return True
            if act in {"draw", "cancel"}:
                cur_r = self.storage.get_raffle(rid)
                is_creator = bool(cur_r and int(cur_r.get("creator_id") or 0) == int(user_id))
                if not is_creator and not self._is_chat_admin_or_owner(chat_id, user_id, is_owner=is_owner, chat_type=chat_type):
                    self.api.answer_callback_query(cq_id, "只有发起人、本群管理员或柴柴主人可以操作开奖/取消哦～", show_alert=True)
                    return True
                if act == "draw":
                    ok, reason, drawn = self.storage.draw_raffle(rid)
                    self.api.answer_callback_query(cq_id, "开奖完成！" if ok else reason, show_alert=not ok)
                    if ok and drawn:
                        self._finalize_raffle_announcement(drawn)
                else:
                    ok, reason, cancelled = self.storage.cancel_raffle(rid)
                    self.api.answer_callback_query(cq_id, "抽奖已取消并退还骨头" if ok else reason, show_alert=not ok)
                    if ok and cancelled:
                        self._finalize_raffle_announcement(cancelled)
                return True
            return True

        # I. 骨头小卖部兑换、二次确认、主人私聊一键核销/退款
        if data.startswith("sh:"):
            parts = data.split(":")
            if len(parts) < 4:
                self.api.answer_callback_query(cq_id)
                return True
            act = parts[1]
            p2 = int(parts[2]) if parts[2].lstrip("-").isdigit() else 0
            p3 = int(parts[3]) if parts[3].lstrip("-").isdigit() else 0
            if act in {"ref", "pick", "cf", "orders"}:
                chk_chat = p3 if p3 < 0 else (chat_id if chat_id < 0 else 0)
                chk_cs = self.storage.get_chat_settings(chk_chat) if chk_chat < 0 else {}
                if not rt.get("shop_enabled", True) or (chk_chat < 0 and not self._feature_enabled("fun", chat_type="supergroup", cs=chk_cs, rt=rt)):
                    self.api.answer_callback_query(cq_id, "骨头商店或本群互动玩法当前已关闭～", show_alert=True)
                    return True

            if act == "ref":
                scope_chat = p3 or (chat_id if chat_type != "private" else 0)
                is_off_r = self._is_official_chat(scope_chat) if scope_chat < 0 else True
                items = self._enrich_shop_items(self.storage.list_shop_items(chat_id=scope_chat, enabled_only=True, is_official=is_off_r))
                bal = int(self.storage.get_user_bones(0, user_id).get("bones") or 0)
                try:
                    self.api.edit_message_text(chat_id, msg_id, _format_shop_html(chat_title or "积分商城", items, bal), reply_markup=self._build_shop_markup(items, scope_chat or chat_id), disable_preview=True)
                except Exception:
                    pass
                self.api.answer_callback_query(cq_id, "已刷新")
                return True

            if act == "orders":
                self.api.answer_callback_query(cq_id)
                self._handle_my_orders(chat_id=chat_id, chat_type=chat_type, message_id=0, thread_id=thread_id, user_id=user_id)
                return True

            if act == "pick":
                raw_item = self.storage.get_shop_item(p2)
                if not raw_item or not raw_item.get("enabled"):
                    self.api.answer_callback_query(cq_id, "该奖品已下架或不存在", show_alert=True)
                    return True
                item = self._enrich_shop_items([raw_item])[0]
                scope_chat = p3 or chat_id
                guard_ok, guard_msg = self._bone_redeem_guard(
                    item=item, scope_chat=scope_chat, user_id=user_id, is_owner=is_owner, rt=rt,
                )
                if not guard_ok:
                    self.api.answer_callback_query(cq_id, guard_msg[:180], show_alert=True)
                    return True
                bal = int(self.storage.get_user_bones(scope_chat, user_id).get("bones") or 0)
                cost = int(item["cost_bones"])
                eff_stock = int(item.get("effective_stock", -1))
                if eff_stock == 0:
                    self.api.answer_callback_query(cq_id, "该奖品已被兑完啦，等补货吧！", show_alert=True)
                    return True
                if bal < cost:
                    self.api.answer_callback_query(cq_id, f"骨头不足：需 {cost} 根，你当前有 {bal} 根（发 /ccsign 可领骨头）", show_alert=True)
                    return True
                confirm_tok = secrets.token_hex(4)
                self.storage.save_ext_pick(confirm_tok, "shop_confirm", scope_chat, user_id, {"item_id": p2, "scope_chat": scope_chat}, ttl_sec=180)
                dtype = _DELIVERY_LABELS.get(str(item.get("delivery_type") or "manual"), "人工发放")
                txt = (
                    f"<b>🦴 确认兑换奖品</b>\n\n"
                    f"• 兑换人：{_user_mention_html(user_id, user_name, username)}\n"
                    f"• 奖品：<b>{html.escape(str(item['name']))}</b>\n"
                    f"• 方式：{html.escape(dtype)}\n"
                    f"• 消耗：<b>{cost}</b> 根骨头（当前余额 {bal} → 兑后余 {bal - cost} 根）\n\n"
                    f"<i>请点击下方确认按钮完成兑换（3 分钟内有效）。</i>"
                )
                markup = {
                    "inline_keyboard": [
                        [
                            {"text": f"✅ 确认消耗 {cost} 骨头兑换", "callback_data": f"sh:cf:{confirm_tok}:0"},
                            {"text": "返回货架", "callback_data": f"sh:ref:0:{scope_chat}"},
                        ]
                    ]
                }
                self.api.answer_callback_query(cq_id)
                self.api.send_message(chat_id, txt, thread_id=thread_id, reply_markup=markup)
                return True

            if act == "cf":
                ctok = parts[2]
                pick = self.storage.get_ext_pick(ctok, "shop_confirm")
                if not pick:
                    self.api.answer_callback_query(cq_id, "确认弹窗已过期，请重新点击兑换～", show_alert=True)
                    return True
                if int(pick["user_id"]) != int(user_id):
                    self.api.answer_callback_query(cq_id, "只能由发起兑换的本人确认哦～", show_alert=True)
                    return True
                self.storage.delete_ext_pick(ctok)
                item_id = int(pick["payload"]["item_id"])
                scope_chat = int(pick["payload"]["scope_chat"])
                raw_check = self.storage.get_shop_item(item_id)
                if raw_check:
                    guard_ok, guard_msg = self._bone_redeem_guard(
                        item=raw_check, scope_chat=scope_chat, user_id=user_id, is_owner=is_owner, rt=rt,
                    )
                    if not guard_ok:
                        self.api.answer_callback_query(cq_id, guard_msg[:180], show_alert=True)
                        return True
                ok, reason, order = self.storage.redeem_shop_item(
                    item_id=item_id,
                    chat_id=scope_chat,
                    chat_title=chat_title,
                    user_id=user_id,
                    user_name=user_name,
                    username=username,
                    pool_claim_fn=None,
                )
                if not ok or not order:
                    self.api.answer_callback_query(cq_id, reason[:180], show_alert=True)
                    return True
                self.api.answer_callback_query(cq_id, "兑换成功！")
                self.storage.record_bot_event(chat_id, user_id, "shop_redeem", f"{order['item_name']} (-{order['cost_bones']})")

                # 根据发奖类型做不同投递（绝不在群聊明文曝光卡密！）
                dm_note = ""
                if order["delivery_type"] in {"auto_code"} and order.get("delivered_code"):
                    try:
                        self.api.send_message(
                            user_id,
                            f"<b>🎁 你的骨头兑换奖品已自动送达！</b>\n\n"
                            f"• 单号：<code>{html.escape(str(order['order_no']))}</code>\n"
                            f"• 奖品：<b>{html.escape(str(order['item_name']))}</b>\n"
                            f"• 专属兑换码：<code>{html.escape(str(order['delivered_code']))}</code>\n\n"
                            f"<i>请妥善保管兑换码，随时可发 /ccmyorders 再次查看。</i>",
                        )
                        self.storage.mark_redemption_dm_delivered(int(order["id"]), True)
                        dm_note = "专属兑换码已从卡池秒发到你的<b>私聊</b>里啦，快去查收～"
                    except Exception:
                        dm_note = "⚠️ 柴柴暂时无法主动私聊你（可能未点过 Start），兑换码已安全保留在你的订单里，请<b>点我头像发一句 <code>/ccmyorders</code></b> 即可秒领！"
                elif order["delivery_type"] == "perk":
                    dm_note = "专属权益已自动记录生效！"
                else:
                    dm_note = "已第一时间私聊通知主人安排发奖，发完会通知你哦～"
                    self._notify_owners_new_order(order)

                done_txt = (
                    f"<b>🎉 骨头兑换成功！</b>\n\n"
                    f"• 单号：<code>{html.escape(str(order['order_no']))}</code>\n"
                    f"• 兑换人：{_user_mention_html(user_id, user_name, username)}\n"
                    f"• 奖品：<b>{html.escape(str(order['item_name']))}</b>\n"
                    f"• 消耗：<b>{int(order['cost_bones'])}</b> 根骨头 · 剩余余额：<b>{int(order.get('balance_after', 0))}</b> 根\n"
                    f"• 发奖进度：{dm_note}"
                )
                try:
                    self.api.edit_message_text(chat_id, msg_id, done_txt, reply_markup=None, disable_preview=True)
                except Exception:
                    self.api.send_message(chat_id, done_txt, thread_id=thread_id, disable_preview=True)
                return True

            if act in {"ok", "rej"}:
                if not is_owner:
                    self.api.answer_callback_query(cq_id, "仅限柴柴主人操作核销/退单", show_alert=True)
                    return True
                if act == "ok":
                    ok, reason, order = self.storage.fulfill_redemption(p2, note="主人已通过私聊一键确认发奖")
                    self.api.answer_callback_query(cq_id, "已标记为已发放！" if ok else reason, show_alert=not ok)
                    if ok and order:
                        try:
                            self.api.edit_message_text(
                                chat_id, msg_id,
                                f"✅ <b>订单 {html.escape(str(order['order_no']))} 已核销发奖</b>\n奖品：{html.escape(str(order['item_name']))} · 用户：{html.escape(str(order['user_name']))}",
                                reply_markup=None,
                            )
                        except Exception:
                            pass
                        try:
                            self.api.send_message(
                                int(order["user_id"]),
                                f"🎉 你兑换的 <b>{html.escape(str(order['item_name']))}</b>（单号 <code>{html.escape(str(order['order_no']))}</code>）主人已确认发奖啦！",
                            )
                        except Exception:
                            pass
                else:
                    ok, reason, order = self.storage.cancel_redemption(p2, note="主人驳回并全额退还骨头")
                    self.api.answer_callback_query(cq_id, "已驳回并全额退还骨头" if ok else reason, show_alert=not ok)
                    if ok and order:
                        try:
                            self.api.edit_message_text(
                                chat_id, msg_id,
                                f"↩️ <b>订单 {html.escape(str(order['order_no']))} 已退单并退还 {int(order['cost_bones'])} 根骨头</b>",
                                reply_markup=None,
                            )
                        except Exception:
                            pass
                        try:
                            self.api.send_message(
                                int(order["user_id"]),
                                f"你的兑换单 <code>{html.escape(str(order['order_no']))}</code>（{html.escape(str(order['item_name']))}）已退单，消耗的 <b>{int(order['cost_bones'])}</b> 根骨头已全额原路退回（当前余额 {int(order.get('balance_after', 0))} 根）。",
                            )
                        except Exception:
                            pass
                return True
            return True

        # J. 运维巡检刷新

        # K. 天气卡片交互：四视图切换（实况 / 逐小时 / 未来7天 / 空气与生活）+ 原地刷新 + 设为默认城市
        if data.startswith("wt:"):
            parts = data.split(":", 2)
            if len(parts) == 3:
                act, city = parts[1], parts[2].strip()
                if act == "def":
                    self.storage.set_kv(f"weather_city:{user_id}", city)
                    self.api.answer_callback_query(cq_id, f"已将 {city} 设为你的默认城市！以后发「天气」秒查", show_alert=False)
                    return True
                view_map = {
                    "now": ("now", False),
                    "hr": ("hourly", False),
                    "fc": ("forecast", False),
                    "life": ("life", False),
                    "ref": ("now", True),
                    "rn": ("now", True),
                    "rh": ("hourly", True),
                    "rf": ("forecast", True),
                    "rl": ("life", True),
                }
                target_view, force_ref = view_map.get(act, ("now", False))
                try:
                    rep = self.weather.fetch_weather(city, force_refresh=force_ref)
                    self.api.edit_message_text(
                        chat_id, msg_id, format_weather_html(rep, view=target_view),
                        reply_markup=self._build_weather_markup(rep.city, view=target_view),
                        disable_preview=True,
                    )
                    self.api.answer_callback_query(cq_id, "已更新" if force_ref else "")
                except Exception as exc:
                    self.api.answer_callback_query(cq_id, f"刷新失败：{str(exc)[:60]}")
                return True

        return False
