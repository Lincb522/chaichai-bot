"""柴柴动态用户授权引擎（主人通过自然聊天、指令或按钮自由指定群友权限）：
- 严格仅限柴柴主人（is_owner）可授予、修改或收回他人权限，被授权群友绝不能转授权或越权修改全局配置。
- 支持 6 项可自由组合的细粒度权限 + 一键全开群管权限：
  persona（换人设）、watch（群友监视与查水表）、vibe（调活跃度/静音）、
  recap（爬楼与日报）、skills（技能教学管理）、fun_admin（群活动主持）。
- 支持单人/多人授权、@username、无用户名 text_mention、群内昵称/备注与回复消息直指；
  未指定具体权限时弹出实时交互开关卡片，指明权限时立即生效并附带可点击微调卡片。
"""
from __future__ import annotations

import html
import logging
import re
import secrets
from typing import Any

from .member_watch import _extract_entity_mentions

log = logging.getLogger("chaichai.permissions")

PERMISSION_CATALOG: list[dict[str, Any]] = [
    {
        "key": "persona",
        "label": "换人设",
        "short": "换人设",
        "desc": "可在授权群里聊天换人设、发 /ccpersona 或点击选人设按钮（不可改全局默认）",
        "aliases": ("换人设", "切人设", "人设", "性格", "画风", "persona"),
    },
    {
        "key": "watch",
        "label": "群友监视",
        "short": "群友监视",
        "desc": "可使用大白话或 /ccwatch /ccspy 监视群友与查水表（仅管理自己创建的规则，不暴露主人暗中监视）",
        "aliases": ("监视群友", "群友监视", "监视", "盯梢", "监控", "查水表", "查档案", "watch", "spy"),
    },
    {
        "key": "vibe",
        "label": "调活跃度/静音",
        "short": "活跃/静音",
        "desc": "可调节本群搭腔活跃度（活跃一点/安静一点、/ccvibe）以及本群静音/解禁（/ccmute /ccunmute）",
        "aliases": ("活跃度", "调活跃", "搭腔", "静音", "解禁", "闭嘴", "插话", "vibe", "mute"),
    },
    {
        "key": "recap",
        "label": "爬楼/日报",
        "short": "爬楼/日报",
        "desc": "可随时发起 /ccrecap 爬楼（不受本群仅管理员限制与冷却）及手动触发本群 /ccdigest 日报",
        "aliases": ("爬楼", "总结", "日报", "群报", "recap", "digest"),
    },
    {
        "key": "skills",
        "label": "技能教学管理",
        "short": "技能管理",
        "desc": "可教柴柴新指令/技能（/ccteach）及删除本群已有自定义指令（/ccunlearn）",
        "aliases": ("技能管理", "指令管理", "学指令", "教指令", "删指令", "技能", "教学", "指令", "skills", "teach"),
    },
    {
        "key": "fun_admin",
        "label": "群活动主持",
        "short": "活动主持",
        "desc": "可提前结算海龟汤、跳过猜电影及发起/开奖群内抽奖",
        "aliases": ("群活动", "活动主持", "主持", "活动", "抽奖", "海龟汤", "猜电影", "fun_admin", "fun"),
    },
]

PERMISSION_MAP: dict[str, dict[str, Any]] = {p["key"]: p for p in PERMISSION_CATALOG}
ALL_PERMISSION_KEYS: tuple[str, ...] = tuple(p["key"] for p in PERMISSION_CATALOG)

_ALL_BUNDLE_RE = re.compile(
    r"(?:全部权限|所有权限|全套权限|完整权限|全开|全权限|管理员权限|群管权限|群管理权限|管理权限|管理员|管柴柴|全权|admin|all)",
    re.I,
)

_PERM_LIST_RE = re.compile(
    r"^(?:请|帮我|给我)?(?:看看|查一下|查下|查查|列出|展示)?(?:现在|当前|目前)?(?:都有|有)?(?:谁|哪些人|什么人)(?:有|开了|开通了|拥有)?(?:你的|柴柴的?)?(?:管理)?权限[吗呀啊呢?？]*$"
    r"|^(?:看看|查一下|查下|查看|列出|展示)?(?:我的|当前|本群|全局|所有)?(?:授权|权限)(?:名单|列表|清单|情况|记录)[吗呀啊呢?？]*$",
    re.I,
)

_PERM_SHOW_ONE_RE = re.compile(
    r"^(?:请|帮我|给我)?(?:看看|查一下|查下|查查|查看)\s*(.+?)\s*(?:现在|当前|目前)?(?:有|开了|开通了|拥有)?(?:什么|哪些|啥)?权限[吗呀啊呢?？]*$",
    re.I,
)

_PERM_REVOKE_PATTERNS = (
    re.compile(
        r"^(?:请|帮我|给我|替我)?(?:把\s*)?(.+?)\s*(?:权限|授权|管理员)(?:给)?(?:取消|撤销|收回|移除|删掉|删除|关了|关闭|关掉|撤掉|停掉|收了|清空)(?:吧|了|呀|啦|哦)?$",
        re.I,
    ),
    re.compile(
        r"^(?:请|帮我|给我|替我)?(?:取消|撤销|收回|移除|删掉|删除|关闭|关掉|撤掉|停掉|解除)\s*(.+?)\s*(?:权限|授权|管理员)[吧了呀啦哦~～！!。]*$",
        re.I,
    ),
    re.compile(
        r"^(?:请|帮我|给我)?(?:别让|不要让|不让|禁止|取消让)\s*(.+?)\s*(?:再)?(?:换人设|切人设|监视|盯梢|查水表|调活跃度|静音|爬楼|教指令|删指令|管柴柴|用管理功能)(?:了|吧|呀|啦)?$",
        re.I,
    ),
)

_PERM_GRANT_PATTERNS = (
    # 给 @小明 开通换人设权限 / 给老王和小明开全部权限 / 给 @张三 授权 / 给 @李四 设为管理员
    re.compile(
        r"^(?:请|帮我|给我|替我)?(?:在?(?:本群|这个群|全群|所有群|全局)\s*)?"
        r"(?:给|帮|替|为|让)\s*(.+?)\s*"
        r"(?:在?(?:本群|这个群|全群|所有群|全局)\s*)?"
        r"(?:开通一下|开通下|开通|开启|开一下|开下|开个|开|授予|赋予|分配|开放|加上|加一下|加个|加|授权|设为|设成|升级为|当)(.*)$",
        re.I,
    ),
    # 把换人设权限给 @小明 开一下 / 把权限给老王开通
    re.compile(
        r"^(?:请|帮我|给我|替我)?把\s*(.+?(?:权限|授权|管理员))\s*(?:给|授予|赋予|分给|开给)\s*(.+?)(?:开通|开一下|开下|打开|吧|呀|啦|哦)?$",
        re.I,
    ),
    # 允许 @小明 换人设和监视 / 让老王可以换人设 / 授权 @张三 监视群友
    re.compile(
        r"^(?:请|帮我|给我|替我)?(?:允许|准许|同意|授权|让)\s*(.+?)\s*(?:可以|能够|能|去|来)?\s*"
        r"((?:换人设|切人设|监视群友|监视|盯梢|查水表|调活跃度|静音|爬楼|出日报|教指令|学指令|删指令|管柴柴|主持活动|开抽奖|用管理员权限|用所有权限|用全部权限).*)$",
        re.I,
    ),
    # 授权 @小明 [权限]
    re.compile(
        r"^(?:请|帮我|给我|替我)?(?:授权|赋权|放权)(?:给)?\s*(.+)$",
        re.I,
    ),
)

_GLOBAL_SCOPE_RE = re.compile(r"全群|所有群|全局|跨群|通用|global", re.I)
_LOCAL_SCOPE_RE = re.compile(r"仅本群|只在本群|本群|这个群|当前群", re.I)

_PERM_HINT_WORDS_RE = re.compile(
    r"权限|授权|赋权|放权|管理员|群管|管柴柴|换人设|切人设|监视|盯梢|查水表|调活跃度|静音|爬楼|教指令|删指令",
    re.I,
)


def parse_permissions_from_text(text: str) -> tuple[list[str], bool]:
    """从自然语言或参数中识别请求的具体权限列表，返回 (perm_keys, is_all_bundle)。"""
    raw = str(text or "").strip()
    if not raw:
        return [], False
    if _ALL_BUNDLE_RE.search(raw):
        return list(ALL_PERMISSION_KEYS), True
    low = raw.lower()
    found: list[str] = []
    for item in PERMISSION_CATALOG:
        key = item["key"]
        for alias in item["aliases"]:
            if alias.lower() in low:
                if key not in found:
                    found.append(key)
                break
    return found, False


def _strip_perm_words(text: str) -> str:
    """从候选目标片段里剥离权限名、作用域词和常见助词，方便精准提取人名/昵称。"""
    s = str(text or "")
    s = _GLOBAL_SCOPE_RE.sub(" ", s)
    s = _LOCAL_SCOPE_RE.sub(" ", s)
    s = _ALL_BUNDLE_RE.sub(" ", s)
    for item in PERMISSION_CATALOG:
        for alias in sorted(item["aliases"], key=len, reverse=True):
            s = re.sub(re.escape(alias), " ", s, flags=re.I)
    s = re.sub(
        r"(?:的?权限|的?授权|一下|下|个|一个|开通|开启|打开|关闭|取消|撤销|收回|移除|删除|删掉|设为|设成|可以|能够|允许|让他|让她|给他|给她|使用|功能|操作|的|了|吧|呀|啊|哦|呢)",
        " ",
        s,
        flags=re.I,
    )
    return " ".join(s.split()).strip()


def _extract_permission_targets(
    raw_target_text: str,
    *,
    entities: list[dict] | None = None,
    bot_id: int | None = None,
    bot_username: str = "",
) -> list[dict]:
    """从授权指令中提取一个或多个目标群友（支持 text_mention、@username、数字 ID、多人昵称）。"""
    bot_u = str(bot_username or "").strip().lstrip("@").lower()
    out: list[dict] = []
    seen: set[tuple[int, str, str]] = set()

    def _add(uid: int = 0, uname: str = "", tname: str = "", query: str = "") -> None:
        u_clean = str(uname or "").strip().lstrip("@").lower()
        q_clean = str(query or "").strip()
        if bot_u and u_clean == bot_u:
            return
        if uid <= 0 and not u_clean and not q_clean:
            return
        key = (int(uid or 0), u_clean, q_clean.lower())
        if key in seen:
            return
        seen.add(key)
        out.append({"user_id": int(uid or 0), "username": u_clean, "user_name": str(tname or "").strip(), "query": q_clean})

    ent_names: list[str] = []
    for em in _extract_entity_mentions(entities, bot_id=bot_id, bot_username=bot_u):
        _add(uid=em["user_id"], uname=em["username"], tname=em["user_name"])
        if em["user_name"]:
            ent_names.append(em["user_name"])

    work = str(raw_target_text or "")
    for m_at in re.finditer(r"@([A-Za-z0-9_]{3,64})", work):
        uh = m_at.group(1).lower()
        if bot_u and uh == bot_u:
            continue
        _add(uname=uh)
    work = re.sub(r"@[A-Za-z0-9_]{3,64}", " ", work)

    for m_id in re.finditer(r"(?<!\d)(\d{5,15})(?!\d)", work):
        _add(uid=int(m_id.group(1)))
    work = re.sub(r"(?<!\d)\d{5,15}(?!\d)", " ", work)

    for en in sorted(ent_names, key=len, reverse=True):
        work = work.replace(en, " ")

    work = _strip_perm_words(work)
    stop_words = {
        "", "他", "她", "ta", "这人", "这个人", "这家伙", "楼上", "他们", "她们", "对方",
        "和", "跟", "与", "以及", "还有", "顺便", "再", "都", "也", "全", "全部", "所有",
    }
    if work:
        split_src = re.sub(r"(?:、|/|，|,|和|跟|与|以及|还有|顺便再?|并且|而且)", "|", work)
        for seg in split_src.split("|"):
            for piece in seg.strip().split():
                tok = piece.strip(" ,，:：;；。!！?？~～「」『』\"'“”")
                if not tok or tok.lower() in stop_words or len(tok) > 24:
                    continue
                _add(query=tok)
    return out


def extract_permission_intent(
    text: str,
    *,
    has_reply: bool = False,
    entities: list[dict] | None = None,
    bot_id: int | None = None,
    bot_username: str = "",
) -> dict | None:
    """解析主人自然口语中的权限管理意图。

    返回:
    - {"action": "list"}
    - {"action": "show", "targets": [...]}
    - {"action": "grant", "targets": [...], "perms": [...], "explicit_perms": bool, "scope": "auto"|"group"|"global"}
    - {"action": "revoke", "targets": [...], "perms": [...], "scope": "auto"|"group"|"global"}
    """
    s = " ".join(str(text or "").strip().split())
    if not s or len(s) > 160:
        return None
    if not _PERM_HINT_WORDS_RE.search(s):
        return None

    if _PERM_LIST_RE.match(s):
        return {"action": "list"}

    m_show = _PERM_SHOW_ONE_RE.match(s)
    if m_show:
        tgts = _extract_permission_targets(m_show.group(1), entities=entities, bot_id=bot_id, bot_username=bot_username)
        if tgts or has_reply:
            return {"action": "show", "targets": tgts}
        return {"action": "list"}

    scope = "global" if _GLOBAL_SCOPE_RE.search(s) else ("group" if _LOCAL_SCOPE_RE.search(s) else "auto")

    # 1. 优先识别撤权 / 取消权限
    for pat in _PERM_REVOKE_PATTERNS:
        m = pat.match(s)
        if not m:
            continue
        tgt_raw = m.group(1) or ""
        perms, is_all = parse_permissions_from_text(s)
        if is_all:
            perms = []  # 收回全部
        tgts = _extract_permission_targets(tgt_raw, entities=entities, bot_id=bot_id, bot_username=bot_username)
        if not tgts and not has_reply:
            return None
        return {"action": "revoke", "targets": tgts, "perms": perms, "scope": scope}

    # 2. 识别授权 / 开通权限
    for idx, pat in enumerate(_PERM_GRANT_PATTERNS):
        m = pat.match(s)
        if not m:
            continue
        if idx == 0:
            tgt_raw, perm_tail = m.group(1) or "", m.group(2) or ""
            # 防止把「给老王发个表情包」等不含权限/管理员语义的句子误判进来
            if not re.search(r"权限|授权|管理员|群管|管柴柴|换人设|切人设|监视|盯梢|查水表|活跃度|静音|爬楼|日报|技能|指令|活动|抽奖|海龟汤|猜电影|全部|所有|全开", perm_tail, re.I):
                continue
            perms, is_all = parse_permissions_from_text(perm_tail)
            tgts = _extract_permission_targets(tgt_raw, entities=entities, bot_id=bot_id, bot_username=bot_username)
        elif idx == 1:
            perm_head, tgt_raw = m.group(1) or "", m.group(2) or ""
            perms, is_all = parse_permissions_from_text(perm_head)
            tgts = _extract_permission_targets(tgt_raw, entities=entities, bot_id=bot_id, bot_username=bot_username)
        elif idx == 2:
            tgt_raw, perm_tail = m.group(1) or "", m.group(2) or ""
            perms, is_all = parse_permissions_from_text(perm_tail)
            tgts = _extract_permission_targets(tgt_raw, entities=entities, bot_id=bot_id, bot_username=bot_username)
        else:
            rest = m.group(1) or ""
            perms, is_all = parse_permissions_from_text(rest)
            tgts = _extract_permission_targets(rest, entities=entities, bot_id=bot_id, bot_username=bot_username)

        if not tgts and not has_reply:
            return None
        explicit = bool(perms or is_all)
        return {
            "action": "grant",
            "targets": tgts,
            "perms": perms,
            "explicit_perms": explicit,
            "scope": scope,
        }
    return None


def format_perm_labels(perms: list[str] | set[str]) -> str:
    ps = [p for p in ALL_PERMISSION_KEYS if p in set(perms or [])]
    if not ps:
        return "无"
    if len(ps) == len(ALL_PERMISSION_KEYS):
        return "全套群管权限（" + " · ".join(PERMISSION_MAP[p]["short"] for p in ps) + "）"
    return " · ".join(PERMISSION_MAP[p]["label"] for p in ps if p in PERMISSION_MAP)


class ChaiChaiPermissionMixin:
    """挂载到 ChaiChaiBot 的动态权限管理 Mixin。"""

    def _has_perm(
        self,
        *,
        user_id: int = 0,
        username: str = "",
        chat_id: int = 0,
        perm: str,
        is_owner: bool = False,
    ) -> bool:
        if is_owner:
            return True
        if int(user_id or 0) <= 0 and not str(username or "").strip():
            return False
        perms = self.storage.get_effective_user_permissions(
            user_id=user_id,
            username=username,
            chat_id=chat_id,
        )
        return str(perm or "").strip().lower() in perms

    def _resolve_perm_targets(
        self,
        raw_targets: list[dict],
        *,
        reply_to: dict | None = None,
    ) -> tuple[list[dict], list[str]]:
        items = list(raw_targets or [])
        if not items and isinstance(reply_to, dict) and reply_to:
            rf = reply_to.get("from") or {}
            if rf and not rf.get("is_bot"):
                uid_r = int(rf.get("id") or 0)
                un_r = str(rf.get("username") or "").strip().lstrip("@").lower()
                nm_r = " ".join(filter(None, [rf.get("first_name"), rf.get("last_name")])).strip() or un_r
                if uid_r > 0 or un_r:
                    items = [{"user_id": uid_r, "username": un_r, "user_name": nm_r, "query": ""}]

        resolved_list: list[dict] = []
        not_found: list[str] = []
        seen: set[tuple[int, str]] = set()
        for tgt in items[:10]:
            uid = int(tgt.get("user_id") or 0)
            un = str(tgt.get("username") or "").strip().lstrip("@").lower()
            nm = str(tgt.get("user_name") or "").strip()
            q = str(tgt.get("query") or "").strip()
            if uid <= 0:
                lookup_q = un or q
                if lookup_q:
                    hit = self.storage.resolve_member_target(lookup_q)
                    if hit:
                        uid = int(hit.get("user_id") or 0)
                        un = un or str(hit.get("username") or "").strip().lstrip("@").lower()
                        nm = nm or str(hit.get("user_name") or "").strip()
            if uid <= 0 and not un:
                if q:
                    not_found.append(q)
                continue
            key = (uid, un if uid <= 0 else "")
            if key in seen:
                continue
            seen.add(key)
            resolved_list.append({
                "user_id": uid,
                "username": un,
                "user_name": nm or (f"@{un}" if un else f"用户{uid}"),
            })
        return resolved_list, not_found

    def _build_perm_card_for_grant(
        self,
        grant: dict,
        *,
        current_chat_id: int = 0,
        notice: str = "",
    ) -> tuple[str, dict]:
        gid = int(grant["id"])
        uid = int(grant.get("user_id") or 0)
        un = str(grant.get("username") or "").strip()
        nm = str(grant.get("user_name") or "").strip() or (f"@{un}" if un else f"用户{uid}")
        scid = int(grant.get("scope_chat_id") or 0)
        stitle = str(grant.get("scope_chat_title") or "").strip()
        perms = set(grant.get("perms") or [])
        id_tag = f" (@{un})" if un else ""
        uid_tag = f" · <code>{uid}</code>" if uid > 0 else ""
        scope_txt = "全群通用" if scid == 0 else f"仅限本群（{html.escape(stitle or str(scid))}）"

        lines = [f"<b>🔑 权限管理 · {html.escape(nm)}{html.escape(id_tag)}</b>{uid_tag}"]
        if notice:
            lines.append(f"<i>{html.escape(notice)}</i>")
        lines.append(f"• 生效范围：<b>{scope_txt}</b>")
        lines.append(f"• 已开通：<b>{html.escape(format_perm_labels(perms))}</b>")
        lines.append("• 点击下方按钮可实时开关权限（仅主人可点）：")

        rows: list[list[dict]] = []
        row: list[dict] = []
        for item in PERMISSION_CATALOG:
            k = item["key"]
            on = k in perms
            row.append({
                "text": f"{'✅' if on else '⬜'} {item['short']}",
                "callback_data": f"pm:t:{gid}:{k}",
            })
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)

        all_on = len(perms) >= len(ALL_PERMISSION_KEYS)
        ctrl_row: list[dict] = []
        if not all_on:
            ctrl_row.append({"text": "⚡ 一键全开", "callback_data": f"pm:a:{gid}"})
        if current_chat_id < 0 or scid < 0:
            swap_cid = current_chat_id if current_chat_id < 0 else scid
            scope_btn_txt = "切为仅本群" if scid == 0 else "切为全群通用"
            ctrl_row.append({"text": f"🌐 {scope_btn_txt}", "callback_data": f"pm:s:{gid}:{swap_cid}"})
        ctrl_row.append({"text": "🗑 全部收回", "callback_data": f"pm:d:{gid}"})
        rows.append(ctrl_row)
        rows.append([{"text": "📋 查看全部已授权名单", "callback_data": "pm:l:0"}])
        return "\n".join(lines), {"inline_keyboard": rows}

    def _build_perm_picker_for_new_target(
        self,
        *,
        target: dict,
        scope_chat_id: int,
        scope_chat_title: str,
        owner_id: int,
        notice: str = "",
    ) -> tuple[str, dict]:
        """当主人只说「给 @小明 开通权限」未写具体权限时，弹出待选卡片（点任一按钮即建档生效）。"""
        uid = int(target.get("user_id") or 0)
        un = str(target.get("username") or "").strip().lstrip("@").lower()
        nm = str(target.get("user_name") or "").strip() or (f"@{un}" if un else f"用户{uid}")
        tok = secrets.token_hex(4)
        self.storage.save_ext_pick(
            token=tok,
            kind="perm_new",
            chat_id=int(scope_chat_id or 0),
            user_id=int(owner_id or 0),
            payload={
                "user_id": uid,
                "username": un,
                "user_name": nm,
                "scope_chat_id": int(scope_chat_id or 0),
                "scope_chat_title": str(scope_chat_title or ""),
            },
            ttl_sec=3600,
        )
        id_tag = f" (@{un})" if un else ""
        uid_tag = f" · <code>{uid}</code>" if uid > 0 else ""
        scope_txt = "全群通用" if int(scope_chat_id or 0) == 0 else f"仅限本群（{html.escape(scope_chat_title or str(scope_chat_id))}）"
        lines = [f"<b>🔑 为 {html.escape(nm)}{html.escape(id_tag)} 开通权限</b>{uid_tag}"]
        if notice:
            lines.append(f"<i>{html.escape(notice)}</i>")
        lines.append(f"• 生效范围：<b>{scope_txt}</b>")
        lines.append("• 请直接点击下方按钮开通对应权限（可多选，立即生效）：")
        for item in PERMISSION_CATALOG:
            lines.append(f"  · <b>{item['label']}</b>：{html.escape(item['desc'])}")

        rows: list[list[dict]] = [
            [{"text": "⚡ 一键开通全套群管权限（6项）", "callback_data": f"pm:c:{tok}:all"}],
        ]
        row: list[dict] = []
        for item in PERMISSION_CATALOG:
            row.append({"text": f"⬜ {item['short']}", "callback_data": f"pm:c:{tok}:{item['key']}"})
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        return "\n".join(lines), {"inline_keyboard": rows}

    def _build_perm_list_payload(self, *, chat_id: int = 0, notice: str = "") -> tuple[str, dict]:
        rows_db = self.storage.list_user_permissions(limit=50)
        lines = ["<b>🔑 柴柴动态授权名单</b>"]
        if notice:
            lines.append(f"<i>{html.escape(notice)}</i>")
        if not rows_db:
            lines.append("\n当前还没有给其他群友开通额外权限（仅主人拥有全部管理权）。")
            lines.append(
                "\n<b>快捷口语示例：</b>\n"
                "• <code>柴柴 给 @小明 开通换人设和监视权限</code>\n"
                "• <code>柴柴 给老王开通权限</code>（弹出按钮点选）\n"
                "• <code>柴柴 给 @张三 全局开通全部权限</code>\n"
                "• <code>柴柴 取消 @小明 的权限</code>"
            )
            return "\n".join(lines), {"inline_keyboard": []}

        kb_rows: list[list[dict]] = []
        btn_row: list[dict] = []
        for r in rows_db[:24]:
            gid = int(r["id"])
            nm = str(r.get("user_name") or "").strip() or f"用户{r.get('user_id')}"
            un = str(r.get("username") or "").strip()
            id_tag = f" (@{un})" if un else ""
            scid = int(r.get("scope_chat_id") or 0)
            stitle = str(r.get("scope_chat_title") or "").strip()
            sc_badge = "全群" if scid == 0 else (stitle[:12] or str(scid))
            p_txt = format_perm_labels(r.get("perms") or [])
            lines.append(f"• <b>{html.escape(nm)}{html.escape(id_tag)}</b> [{html.escape(sc_badge)}]：{html.escape(p_txt)}")
            btn_row.append({"text": f"⚙️ {nm[:10]}", "callback_data": f"pm:o:{gid}"})
            if len(btn_row) == 2:
                kb_rows.append(btn_row)
                btn_row = []
        if btn_row:
            kb_rows.append(btn_row)
        lines.append("\n<i>（注：被授权群友无法再转授权、不可改全局默认人设或后台密钥配置）</i>")
        return "\n".join(lines), {"inline_keyboard": kb_rows}

    def _execute_permission_intent(
        self,
        *,
        intent: dict,
        chat_id: int,
        chat_type: str,
        chat_title: str,
        message_id: int,
        thread_id: int | None,
        owner_id: int,
        reply_to: dict | None = None,
    ) -> None:
        action = str(intent.get("action") or "list")
        is_group = chat_type != "private" and int(chat_id) < 0

        if action == "list":
            body, markup = self._build_perm_list_payload(chat_id=chat_id)
            self.api.send_message(
                chat_id,
                body,
                reply_to_message_id=(message_id or None),
                thread_id=thread_id,
                reply_markup=markup if markup.get("inline_keyboard") else None,
            )
            return

        targets, not_found = self._resolve_perm_targets(intent.get("targets") or [], reply_to=reply_to)

        if action == "show":
            if not targets:
                miss = f"没找到「{html.escape('、'.join(not_found))}」，" if not_found else ""
                body, markup = self._build_perm_list_payload(chat_id=chat_id, notice=f"{miss}下面列出当前全部已授权名单：")
                self.api.send_message(
                    chat_id,
                    body,
                    reply_to_message_id=(message_id or None),
                    thread_id=thread_id,
                    reply_markup=markup if markup.get("inline_keyboard") else None,
                )
                return
            t0 = targets[0]
            recs = self.storage.find_user_permission(user_id=t0["user_id"], username=t0["username"])
            if recs:
                body, markup = self._build_perm_card_for_grant(recs[0], current_chat_id=chat_id)
            else:
                scid = chat_id if is_group else 0
                body, markup = self._build_perm_picker_for_new_target(
                    target=t0,
                    scope_chat_id=scid,
                    scope_chat_title=chat_title if scid < 0 else "",
                    owner_id=owner_id,
                    notice="该群友当前暂无额外权限，点下面按钮可直接开通：",
                )
            self.api.send_message(
                chat_id,
                body,
                reply_to_message_id=(message_id or None),
                thread_id=thread_id,
                reply_markup=markup,
            )
            return

        if not targets:
            miss = f"没在群记录里找到「{html.escape('、'.join(not_found))}」。\n" if not_found else ""
            self.api.send_message(
                chat_id,
                f"{miss}请直接 <b>@对方</b>、<b>回复对方消息</b>，或带上对方群内常用昵称再说一次～\n"
                "例：<code>柴柴 给 @小明 开通换人设和监视权限</code> 或 <code>柴柴 给 @小明 开通权限</code>",
                reply_to_message_id=(message_id or None),
                thread_id=thread_id,
            )
            return

        scope_req = str(intent.get("scope") or "auto")
        eff_scope_cid = 0 if (scope_req == "global" or not is_group) else int(chat_id)
        eff_scope_title = (chat_title or str(chat_id)) if eff_scope_cid < 0 else ""

        if action == "revoke":
            rm_perms = list(intent.get("perms") or [])
            scope_filter = None if scope_req == "auto" else eff_scope_cid
            done_lines: list[str] = []
            for t in targets:
                n = self.storage.revoke_user_permissions(
                    user_id=t["user_id"],
                    username=t["username"],
                    scope_chat_id=scope_filter,
                    perms=(rm_perms if rm_perms else None),
                )
                lbl = f"<b>{html.escape(t['user_name'])}</b>" + (f" (@{html.escape(t['username'])})" if t["username"] else "")
                if n > 0:
                    what = f"「{html.escape(format_perm_labels(rm_perms))}」" if rm_perms else "全部额外权限"
                    done_lines.append(f"• 已收回 {lbl} 的{what}")
                else:
                    done_lines.append(f"• {lbl} 当前未开通对应权限")
            if not_found:
                done_lines.append(f"• 未识别对象：{html.escape('、'.join(not_found))}")
            self.api.send_message(
                chat_id,
                "<b>🔒 权限收回结果</b>\n" + "\n".join(done_lines),
                reply_to_message_id=(message_id or None),
                thread_id=thread_id,
                reply_markup={"inline_keyboard": [[{"text": "📋 查看当前授权名单", "callback_data": "pm:l:0"}]]},
            )
            return

        # action == "grant"
        perms = list(intent.get("perms") or [])
        explicit_perms = bool(intent.get("explicit_perms"))

        # 未指明具体权限：单人直接弹交互卡片（已有记录展示开关卡片，无记录展示待选卡片）
        if not explicit_perms or not perms:
            t0 = targets[0]
            existing = self.storage.find_user_permission(
                user_id=t0["user_id"],
                username=t0["username"],
                scope_chat_id=eff_scope_cid,
            )
            if existing:
                body, markup = self._build_perm_card_for_grant(
                    existing[0],
                    current_chat_id=chat_id,
                    notice="请点下方按钮勾选或微调要开通的权限：",
                )
            else:
                body, markup = self._build_perm_picker_for_new_target(
                    target=t0,
                    scope_chat_id=eff_scope_cid,
                    scope_chat_title=eff_scope_title,
                    owner_id=owner_id,
                )
            self.api.send_message(
                chat_id,
                body,
                reply_to_message_id=(message_id or None),
                thread_id=thread_id,
                reply_markup=markup,
            )
            return

        # 指明了具体权限：立即入库生效！
        saved_grants: list[dict] = []
        for t in targets:
            g = self.storage.upsert_user_permission(
                user_id=t["user_id"],
                username=t["username"],
                user_name=t["user_name"],
                scope_chat_id=eff_scope_cid,
                scope_chat_title=eff_scope_title,
                perms=perms,
                mode="add",
                granted_by=owner_id,
            )
            if g:
                saved_grants.append(g)

        if len(saved_grants) == 1 and not not_found:
            body, markup = self._build_perm_card_for_grant(
                saved_grants[0],
                current_chat_id=chat_id,
                notice=f"已立即开通：{format_perm_labels(perms)}（0 秒生效，点下方按钮可随时微调或收回）",
            )
            self.api.send_message(
                chat_id,
                body,
                reply_to_message_id=(message_id or None),
                thread_id=thread_id,
                reply_markup=markup,
            )
            return

        scope_txt = "全群通用" if eff_scope_cid == 0 else f"仅限本群（{html.escape(eff_scope_title)}）"
        lines = [
            f"<b>✅ 已批量开通权限</b>（范围：{scope_txt}）",
            f"• 开通项：<b>{html.escape(format_perm_labels(perms))}</b>",
        ]
        kb_rows: list[list[dict]] = []
        brow: list[dict] = []
        for g in saved_grants:
            un = str(g.get("username") or "").strip()
            id_tag = f" (@{un})" if un else ""
            lines.append(f"• <b>{html.escape(g['user_name'])}{html.escape(id_tag)}</b> -> 当前拥有：{html.escape(format_perm_labels(g.get('perms') or []))}")
            brow.append({"text": f"⚙️ {g['user_name'][:10]}", "callback_data": f"pm:o:{g['id']}"})
            if len(brow) == 2:
                kb_rows.append(brow)
                brow = []
        if brow:
            kb_rows.append(brow)
        if not_found:
            lines.append(f"• 未找到：{html.escape('、'.join(not_found))}")
        kb_rows.append([{"text": "📋 查看全部授权名单", "callback_data": "pm:l:0"}])
        self.api.send_message(
            chat_id,
            "\n".join(lines),
            reply_to_message_id=(message_id or None),
            thread_id=thread_id,
            reply_markup={"inline_keyboard": kb_rows},
        )

    def _try_handle_permission_natural(
        self,
        *,
        text: str,
        chat_id: int,
        chat_type: str,
        chat_title: str,
        message_id: int,
        thread_id: int | None,
        user_id: int,
        is_owner: bool,
        reply_to: dict | None,
        entities: list[dict] | None = None,
    ) -> bool:
        """主人自然语言授权/撤权/查询入口（非主人绝不执行）。"""
        if not is_owner:
            return False
        intent = extract_permission_intent(
            text,
            has_reply=bool(isinstance(reply_to, dict) and reply_to),
            entities=entities,
            bot_id=getattr(self, "bot_id", None),
            bot_username=getattr(self, "bot_username", ""),
        )
        if intent is None:
            return False
        self._execute_permission_intent(
            intent=intent,
            chat_id=chat_id,
            chat_type=chat_type,
            chat_title=chat_title,
            message_id=message_id,
            thread_id=thread_id,
            owner_id=user_id,
            reply_to=reply_to,
        )
        return True

    def _try_handle_permission_command(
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
        is_owner: bool,
        reply_to: dict | None,
        entities: list[dict] | None = None,
    ) -> bool:
        if cmd not in {"perm", "perms", "grant", "revoke", "auth"}:
            return False
        if not is_owner:
            if chat_type == "private":
                self.api.send_message(chat_id, "权限分配仅限柴柴主人操作哦～", reply_to_message_id=(message_id or None))
            return True

        clean_arg = str(arg or "").strip()
        has_reply = bool(isinstance(reply_to, dict) and reply_to)
        scope = "global" if _GLOBAL_SCOPE_RE.search(clean_arg) else ("group" if _LOCAL_SCOPE_RE.search(clean_arg) else "auto")

        if cmd in {"perm", "perms", "auth"}:
            if not clean_arg and not has_reply and not entities:
                self._execute_permission_intent(
                    intent={"action": "list"},
                    chat_id=chat_id, chat_type=chat_type, chat_title=chat_title,
                    message_id=message_id, thread_id=thread_id, owner_id=user_id, reply_to=reply_to,
                )
                return True
            perms, is_all = parse_permissions_from_text(clean_arg)
            tgts = _extract_permission_targets(clean_arg, entities=entities, bot_id=getattr(self, "bot_id", None), bot_username=getattr(self, "bot_username", ""))
            action = "grant" if (perms or is_all) else "grant"
            self._execute_permission_intent(
                intent={"action": action, "targets": tgts, "perms": perms, "explicit_perms": bool(perms or is_all), "scope": scope},
                chat_id=chat_id, chat_type=chat_type, chat_title=chat_title,
                message_id=message_id, thread_id=thread_id, owner_id=user_id, reply_to=reply_to,
            )
            return True

        if cmd == "grant":
            perms, is_all = parse_permissions_from_text(clean_arg)
            tgts = _extract_permission_targets(clean_arg, entities=entities, bot_id=getattr(self, "bot_id", None), bot_username=getattr(self, "bot_username", ""))
            self._execute_permission_intent(
                intent={"action": "grant", "targets": tgts, "perms": perms, "explicit_perms": bool(perms or is_all), "scope": scope},
                chat_id=chat_id, chat_type=chat_type, chat_title=chat_title,
                message_id=message_id, thread_id=thread_id, owner_id=user_id, reply_to=reply_to,
            )
            return True

        # revoke
        perms, is_all = parse_permissions_from_text(clean_arg)
        tgts = _extract_permission_targets(clean_arg, entities=entities, bot_id=getattr(self, "bot_id", None), bot_username=getattr(self, "bot_username", ""))
        self._execute_permission_intent(
            intent={"action": "revoke", "targets": tgts, "perms": ([] if is_all else perms), "scope": scope},
            chat_id=chat_id, chat_type=chat_type, chat_title=chat_title,
            message_id=message_id, thread_id=thread_id, owner_id=user_id, reply_to=reply_to,
        )
        return True

    def _try_handle_permission_callback(
        self,
        *,
        data: str,
        cq_id: str,
        chat_id: int,
        msg_id: int,
        user_id: int,
        is_owner: bool,
    ) -> bool:
        if not data.startswith("pm:"):
            return False
        if not is_owner:
            self.api.answer_callback_query(cq_id, "仅限柴柴主人可以修改授权权限哦～", show_alert=True)
            return True

        parts = data.split(":")
        act = parts[1] if len(parts) > 1 else ""

        def _edit(body: str, markup: dict) -> None:
            try:
                self.api.edit_message_text(
                    chat_id,
                    msg_id,
                    body,
                    reply_markup=markup if markup.get("inline_keyboard") else None,
                    disable_preview=True,
                )
            except Exception:
                pass

        if act == "l":
            body, markup = self._build_perm_list_payload(chat_id=chat_id)
            _edit(body, markup)
            self.api.answer_callback_query(cq_id, "已刷新授权名单")
            return True

        if act == "c" and len(parts) >= 4:
            tok, key = parts[2], parts[3]
            cached = self.storage.get_ext_pick(tok, kind="perm_new")
            if not cached or not isinstance(cached.get("payload"), dict):
                self.api.answer_callback_query(cq_id, "这张选择卡片已过期，请重新喊我给对方开权限～", show_alert=True)
                return True
            info = cached["payload"]
            add_perms = list(ALL_PERMISSION_KEYS) if key == "all" else ([key] if key in PERMISSION_MAP else [])
            if not add_perms:
                self.api.answer_callback_query(cq_id, "无效权限项", show_alert=True)
                return True
            g = self.storage.upsert_user_permission(
                user_id=int(info.get("user_id") or 0),
                username=str(info.get("username") or ""),
                user_name=str(info.get("user_name") or ""),
                scope_chat_id=int(info.get("scope_chat_id") or 0),
                scope_chat_title=str(info.get("scope_chat_title") or ""),
                perms=add_perms,
                mode="add",
                granted_by=user_id,
            )
            if not g:
                self.api.answer_callback_query(cq_id, "开通失败", show_alert=True)
                return True
            body, markup = self._build_perm_card_for_grant(
                g,
                current_chat_id=chat_id,
                notice=f"已开通：{format_perm_labels(add_perms)}（0 秒生效）",
            )
            _edit(body, markup)
            self.api.answer_callback_query(cq_id, "已开通权限")
            return True

        gid = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        grant = self.storage.get_user_permission_by_id(gid) if gid > 0 else None
        if not grant:
            body, markup = self._build_perm_list_payload(chat_id=chat_id, notice="该授权记录已收回或不存在")
            _edit(body, markup)
            self.api.answer_callback_query(cq_id, "该授权记录已不存在")
            return True

        if act == "o":
            body, markup = self._build_perm_card_for_grant(grant, current_chat_id=chat_id)
            _edit(body, markup)
            self.api.answer_callback_query(cq_id)
            return True

        if act == "d":
            self.storage.delete_user_permission(gid)
            body, markup = self._build_perm_list_payload(
                chat_id=chat_id,
                notice=f"已收回「{grant['user_name']}」的全部额外权限",
            )
            _edit(body, markup)
            self.api.answer_callback_query(cq_id, "已收回全部权限")
            return True

        if act == "a":
            updated = self.storage.upsert_user_permission(
                grant_id=gid,
                user_id=int(grant.get("user_id") or 0),
                username=str(grant.get("username") or ""),
                user_name=str(grant.get("user_name") or ""),
                scope_chat_id=int(grant.get("scope_chat_id") or 0),
                scope_chat_title=str(grant.get("scope_chat_title") or ""),
                perms=list(ALL_PERMISSION_KEYS),
                mode="replace",
                granted_by=user_id,
            )
            if updated:
                body, markup = self._build_perm_card_for_grant(updated, current_chat_id=chat_id, notice="已一键开通全套 6 项群管权限！")
                _edit(body, markup)
            self.api.answer_callback_query(cq_id, "已一键全开")
            return True

        if act == "s":
            swap_cid = int(parts[3]) if len(parts) > 3 and parts[3].lstrip("-").isdigit() else int(chat_id)
            cur_scid = int(grant.get("scope_chat_id") or 0)
            new_scid = 0 if cur_scid != 0 else (swap_cid if swap_cid < 0 else 0)
            new_stitle = ""
            if new_scid < 0:
                cs = self.storage.get_chat_settings(new_scid)
                new_stitle = str(cs.get("title") or grant.get("scope_chat_title") or new_scid)
            updated = self.storage.upsert_user_permission(
                grant_id=gid,
                user_id=int(grant.get("user_id") or 0),
                username=str(grant.get("username") or ""),
                user_name=str(grant.get("user_name") or ""),
                scope_chat_id=new_scid,
                scope_chat_title=new_stitle,
                perms=list(grant.get("perms") or []),
                mode="replace",
                granted_by=user_id,
            )
            if updated:
                lbl = "全群通用" if new_scid == 0 else f"仅限本群（{new_stitle}）"
                body, markup = self._build_perm_card_for_grant(updated, current_chat_id=chat_id, notice=f"生效范围已切换为：{lbl}")
                _edit(body, markup)
                self.api.answer_callback_query(cq_id, f"已切换为{lbl}")
            return True

        if act == "t" and len(parts) >= 4:
            key = parts[3]
            if key not in PERMISSION_MAP:
                self.api.answer_callback_query(cq_id, "未知权限项", show_alert=True)
                return True
            cur_perms = set(grant.get("perms") or [])
            if key in cur_perms:
                cur_perms.remove(key)
                mode_lbl = f"已关闭「{PERMISSION_MAP[key]['label']}」"
            else:
                cur_perms.add(key)
                mode_lbl = f"已开通「{PERMISSION_MAP[key]['label']}」"
            if not cur_perms:
                self.storage.delete_user_permission(gid)
                body, markup = self._build_perm_list_payload(
                    chat_id=chat_id,
                    notice=f"{mode_lbl}，「{grant['user_name']}」已无剩余权限，记录已移除",
                )
                _edit(body, markup)
                self.api.answer_callback_query(cq_id, f"{mode_lbl}（已清空）")
                return True
            updated = self.storage.upsert_user_permission(
                grant_id=gid,
                user_id=int(grant.get("user_id") or 0),
                username=str(grant.get("username") or ""),
                user_name=str(grant.get("user_name") or ""),
                scope_chat_id=int(grant.get("scope_chat_id") or 0),
                scope_chat_title=str(grant.get("scope_chat_title") or ""),
                perms=[p for p in ALL_PERMISSION_KEYS if p in cur_perms],
                mode="replace",
                granted_by=user_id,
            )
            if updated:
                body, markup = self._build_perm_card_for_grant(updated, current_chat_id=chat_id, notice=mode_lbl)
                _edit(body, markup)
            self.api.answer_callback_query(cq_id, mode_lbl)
            return True

        self.api.answer_callback_query(cq_id)
        return True
