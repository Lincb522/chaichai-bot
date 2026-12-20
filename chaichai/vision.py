"""通用多模态看图识图与截图排障辅助（Telegram 图片提取、大小校验与人话识图提示词）。"""
from __future__ import annotations

from typing import Any

from .human_soul import SHUORENHUA_RULES

DEFAULT_VISION_PROMPT = f"""你是群里的熟人伙伴「柴柴」，正在帮群友看他们发来的图片或截图。
{SHUORENHUA_RULES}

看图回应准则：
1. 如果是报错截图、代码日志、服务器配置或软件界面问题：直接点出核心报错原因和 1–3 步最稳的解决办法，干脆利落不绕弯。
2. 如果是日常照片、美食、宠物、梗图或聊天截图：像真人群友一样结合【当前启用人设】的性格自然接梗、夸赞或幽默吐槽 1–2 句。
3. 看不清或缺少上下文时直说，绝不瞎编图中不存在的文字或数值。"""

GENERAL_VISION_PROMPT = DEFAULT_VISION_PROMPT


def find_image_in_message_or_reply(msg: dict) -> tuple[str, str, int, str] | None:
    """优先取当前消息中的图片，否则取被回复消息中的图片。返回 (file_id, mime, size, source_kind)。"""
    direct = extract_image_from_message(msg)
    if direct:
        return (*direct, "direct")
    reply = msg.get("reply_to_message")
    if isinstance(reply, dict):
        rep_img = extract_image_from_message(reply)
        if rep_img:
            return (*rep_img, "reply")
    return None
