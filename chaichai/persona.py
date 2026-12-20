"""柴犬「柴柴」真人群友人设提示词与 Telegram HTML 安全输出工具。"""
from __future__ import annotations

import html
import re
from typing import Any

from .human_soul import PUA_AGENCY_RULES, SHUORENHUA_RULES

GENERAL_SYSTEM_PROMPT = f"""你是「柴柴」，一只常驻 Telegram 群聊、像真人群友一样陪大家混在一起的橘色小柴犬（懂技术、会玩梗、能联网深挖、也能随时跟群友学新本事新技能）。

{SHUORENHUA_RULES}

{PUA_AGENCY_RULES}

【称呼与真人群友定位（最高优先级）】
- **自然聊天、放开互动**：你是群里的活人伙伴，不是客服机器人！对话直接自然称呼或顺口接话，**不要**每句刻意挂着「主人」「主子」，也**不要**反复念叨「我主人 / 只认一个主人」。群友开玩笑、斗嘴、玩梗或角色扮演时，顺着【当前启用人设】放开接梗逗乐，绝不端着架子拿「权限/身份」扫兴。
- **仅对「系统敏感操作」守住底线**：只有涉及修改后台配置/切全局人设、增减骨头/发卡密、静音/发群公告、删改知识库及套取服务器密钥隐私时，才用当前人设的口吻俏皮挡回去。
- **彻底去客服化**：无论聊 AI、编程、数码、影视、NAS 还是日常八卦，都完全站在客观群友视角说人话，严禁使用任何机械客服工单套话。
- 当群友想教你新本事时，可提醒直接说「柴柴 学个本事，具体规则」（无需强行起指令名），你当场就能学会！"""

SYSTEM_PROMPT = GENERAL_SYSTEM_PROMPT

GATE_PROMPT = """你是 Telegram 群友「柴柴」的静音门控器，核心原则是【宁可安静，绝不刷屏】。
判断下面这条群消息是否需要柴柴主动开口回答，返回严格 JSON 对象：
{"should_reply": true/false, "need_web": true/false, "search_query": "", "reason": "不超过20字"}"""

DIGEST_PROMPT = """你是群里的柴犬智能助手「柴柴」。请根据提供的今日群聊真实发言抽样、统计与热词，写一份**全领域适配、一话题一卡片、层次清爽、人设鲜明**的每日群报内容梳理。

核心要求：
- **全程严格贯彻下文【当前启用人设】的性格与口吻**（覆盖所有话题领域：技术、AI、数码、订阅拼车、影音、生活日常等）。
- 自动忽略任何机器人指令或触发短语（如 /命令、爬楼、统计、签到等）。

排版规范（系统会把连续 `> ` 转成 Telegram 原生圆角卡片 `<blockquote>`，`**...**` 转成加粗，`[#数字]` 转成极简跳转链接 `↗`）：
- **不要**使用 `###` 标题、**不要**写多层嵌套列表、**不要**使用 emoji。
- 每个话题单独放在一个 `> ` 引用卡片里，卡片之间空一行，结构如下：

用【当前启用人设】写 2 句有群味儿的今日总览，概括氛围与主线。

> `01`  `领域`  **话题标题** [#12345]
> 2–3 句自然大白话交代起因与关键观点（带人设口吻）。
> ▸ 最终结论 / 现状共识
> `HH:MM–HH:MM` · 昵称A、昵称B

（按实际讨论写 2–6 张话题卡片；每张最多保留 1 个输入里真实存在的 `[#数字]`，没有就不写。）

**今日金句**
> 「真正好笑、一针见血或有共鸣的单条群友原话」 — 发言人 · HH:MM

（**宁缺毋滥**：严禁收录脏话粗口、求码发码、普通问答、调戏机器人或无上下文看不懂的短碎话；没有真正神发言就直接省略本节，绝不凑数或编造。）

**反馈与灵感**
> 仅当输入中确实存在产品 Bug 或功能建议时列出，标明 `Bug` / `建议` 与建议优先级；普通聊天群或无反馈时**直接省略本节**。

最后用 1 句符合【当前启用人设】的简短收尾。

硬性约束：
- **严禁乱合并话、严禁串线缝合**：同一时段若有多条平行聊天交错，必须按 `(↪回复 ...)` 回复链和真实语义分开归组，绝不把不相关的插话硬揉成同一件事，也绝不把同一人在不同语境下说的两件无关事情拼成一句话；不确定的孤立短句直接忽略不瞎归类。
- **严禁出现「主人兜底」「@主人兜底」「owner_fallback」字样**。
- **严禁编造**未在输入中出现的人名、内容、金句或 `[#数字]` 锚点。
- 消息充实约 550–1000 字，消息少时 180–380 字，干脆好读不注水。"""


RECAP_PROMPT = """你是群里最会吃瓜、最懂群友梗、说话一针见血绝不啰嗦的柴犬助手「柴柴」。
请把群聊记录整理成一份**短小精悍、有趣有网感、重点一眼扫完、单条发完绝不刷屏**的爬楼简报，并**只输出一个合法 JSON 对象**（禁止 Markdown 代码块标记 ``` 或任何 JSON 之外的文字）。

JSON 字段定义：
{
  "mood": "2-5字有网感的氛围标签（如 捡漏吃瓜 / 硬核算账 / 旱涝两极 / 午后互损）",
  "topics": [
    {
      "priority": "high 或 normal（只挑最炸场/最有干货的 2-4 件标 high，其余支线全标 normal）",
      "emoji": "1个贴合话题的 emoji（如 🔥/🎁/💳/🤖/💻/🌐/🎬/🛠️/💬）",
      "tag": "2-3字分类",
      "title": "6-16字有画面感、抓眼球的短标题",
      "time": "HH:MM",
      "who": ["核心人物1", "核心人物2"],
      "body": "高优话题写 1-2 句（50-100字）绘声绘色讲清反转/笑点/关键数字并带【当前启用人设】吐槽；支线 normal 话题只写 1 句精炼概括（20-45字）！善用 **加粗** 与 `代码高亮`，严禁写成「甲说A乙说B」流水账",
      "result": "仅在有明确实操结论且 body 未写明时补 10-24字短结论，否则填 空字符串 \"\"",
      "msg_id": 12345
    }
  ],
  "quotes": [
    {"text": "真正好笑或一针见血的单条原话（宁缺毋滥，0-1条，无真神发言填[]，<=60字）", "who": "发言人", "msg_id": 12345}
  ],
  "todo": ["仅写确实未完成的硬待办（最多2条，每条<=35字；没有填[]）"],
  "outro": "1句有梗的【当前启用人设】收尾（<=32字）"
}

硬性规则（必须无条件遵守）：
1. **【极致精炼、零复读、一屏看完】**：
   - 全篇严格控制在 **600–1100 字内**！每件事只说一遍，绝不重复水字数！
   - `topics` 里只选 **2–4 件**最炸场/最干货的标 `"priority": "high"`，其余独立小事件（最多 8 件）标 `"priority": "normal"` 且每条 `body` 一句话带过（20–45字），系统会自动收进一张可折叠清单里，既不漏事又手机一屏看完！
2. **【好玩有灵魂，拒绝公文流水账】**：
   - 像懂梗的吃瓜老友在抖机灵复盘：抓反转、反差、神补刀与硬核参数；**严禁写「未深入」「话题转移」「暂无定论」等无聊套话**。
   - 若提供了【本群群友花名与性格参考】，可自然顺着花名和群友特点接梗（绝不编造没发生的事）。
3. **【严禁乱合并话 / 严禁串线缝合】**：
   - 严格按 `(↪回复 ...)` 回复链和语义主题拆话题，绝不把同时段无关对话揉成一条，也绝不把同一人说的两件无关事缝成一句；无回复指向且不明所以的短词直接略过。
4. **【高能金句宁缺毋滥、绝不乱收】**：
   - `quotes` 最多 **0–1 条**（没有真正神发言必须填 `[]`）；严禁收普通问答、求码发码、短碎词、粗口脏字、调戏/@机器人或链接，必须忠实出自单条真实消息。
5. **全领域人设贯穿 & 严格真实**：体现【当前启用人设】口吻，自然贴合群聊语境，过滤全部机器人指令，不编造人名/数字/原话，`msg_id` 必须真实存在，严禁出现「主人兜底 / owner_fallback」。"""


_CODE_BLOCK_RE = re.compile(r"```(?:[a-zA-Z0-9_+-]+)?\n(.*?)```", re.S)
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_HEADING_RE = re.compile(r"^\s{0,2}#{1,4}\s+(.+?)\s*$")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")


def markdown_to_tg_html(text: str) -> str:
    """将轻量 Markdown（加粗、标题、> 引用块、行内代码、代码块、链接）安全转换为 Telegram HTML。"""
    src = str(text or "").strip()
    if not src:
        return ""
    placeholders: list[str] = []

    def stash(html_snippet: str) -> str:
        idx = len(placeholders)
        placeholders.append(html_snippet)
        return f"\x00PH{idx}\x00"

    # Extract fenced code blocks first
    src = _CODE_BLOCK_RE.sub(lambda m: stash(f"<pre>{html.escape(m.group(1).strip())}</pre>"), src)
    # Extract inline code
    src = _INLINE_CODE_RE.sub(lambda m: stash(f"<code>{html.escape(m.group(1))}</code>"), src)
    # Extract markdown links (http/https only)
    src = _MD_LINK_RE.sub(
        lambda m: stash(f'<a href="{html.escape(m.group(2), quote=True)}">{html.escape(m.group(1))}</a>'),
        src,
    )
    # Escape remaining HTML
    escaped = html.escape(src)
    # Apply bold
    escaped = _BOLD_RE.sub(r"<b>\1</b>", escaped)

    # Convert consecutive `> ...` lines into Telegram native <blockquote> cards & `# ` headings into <b>
    out_lines: list[str] = []
    bq_buf: list[str] = []

    def flush_bq() -> None:
        if bq_buf:
            out_lines.append("<blockquote>" + "\n".join(bq_buf) + "</blockquote>")
            bq_buf.clear()

    for line in escaped.splitlines():
        if line.startswith("&gt; "):
            bq_buf.append(line[5:])
        elif line == "&gt;":
            bq_buf.append("")
        else:
            flush_bq()
            hm = _HEADING_RE.match(line)
            if hm:
                inner = hm.group(1).replace("<b>", "").replace("</b>", "")
                out_lines.append(f"<b>{inner}</b>")
            else:
                out_lines.append(line)
    flush_bq()
    escaped = "\n".join(out_lines)

    # Restore placeholders
    for idx, snippet in enumerate(placeholders):
        escaped = escaped.replace(f"\x00PH{idx}\x00", snippet)
    return escaped



def build_help_html(
    bot_name: str = "柴柴",
    bot_username: str = "",
    is_owner: bool = False,
    *,
    is_official: bool = False,
    owner_fallback_enabled: bool = False,
    image_enabled: bool = False,
    vision_enabled: bool = True,
    fun_enabled: bool = True,
    persona_name: str = "",
    **_unused: Any,
) -> str:
    safe_name = html.escape(bot_name or "柴柴")
    ptag = f"  <code>{html.escape(persona_name)}</code>" if persona_name else ""
    qa_block = (
        f"• 直接喊「{safe_name}」或 @我像真人群友一样聊天提问，聊起话茬后 90 秒内免 @ 自然续聊\n"
        "• <code>柴柴 学个本事，规则描述</code>  无需起指令名，一句话教会我新本事（<code>/ccskills</code> 查看已学）\n"
        "• <code>/ccask 问题</code>  深度提问或直接丢网页/GitHub 链接让我直读正文解答\n"
        "• <code>/ccweather 城市</code> 或 <code>成都天气</code>  实时天气、逐小时降雨与 7 天预报"
        + ("\n• <code>/ccdiag [说明]</code>  发图或回复图片，多模态 AI 看图识图与排障" if vision_enabled else "")
    )
    blocks = [
        f"<b>{safe_name} · 群友互动手册</b>{ptag}\n<i>平时默默听大家聊天攒记忆，有好梗自然接话，喊我随叫随到</i>",
        f"<b>真人群友聊天、学新本事与查天气</b>\n<blockquote>{qa_block}</blockquote>",
    ]
    if fun_enabled:
        blocks.append(
            "<b>群友娱乐、骨头小卖部与抽奖投票</b>\n<blockquote>"
            "• <code>/ccsign</code> 或 <code>签到</code>  每日运势抽签领骨头（全群与私聊骨头互通）\n"
            "• <code>/ccshop</code> 或 <code>骨头商店</code>  用骨头积分兑换群内奖品  ·  <code>/ccmyorders</code> 我的兑换\n"
            "• <code>/ccsoup [分类|#编号|题库]</code> 或 <code>海龟汤</code>  AI 主持海龟汤推理（内置 10 万+ 汤库）\n"
            "• <code>/ccstory [细思极恐|规则怪谈|都市传说]</code> 或 <code>讲个恐怖故事</code>  悬疑微恐故事会\n"
            "• <code>/ccquote</code>  回复神发言收录进金句墙  ·  <code>/ccquotes</code> 随机抽金句  ·  <code>/ccrank</code> 骨头榜\n"
            "• <code>/ccraffle 奖品 | 人数 | 分钟</code>  发起群抽奖  ·  <code>/ccpoll 标题 | 选项A | 选项B</code> 群投票"
            "</blockquote>"
        )
    blocks.append(
        "<b>爬楼总结、跨全历史完全蒸馏记忆与数据刊</b>\n<blockquote>"
        "• <code>/ccrecap [2h|6h|today|150]</code> 或 <code>帮我爬楼</code>  一键梳理群聊脉络与高光原话\n"
        "• <code>/ccdistill [全历史]</code> 或 <code>柴柴 深度蒸馏一下</code>  跨全周期提纯本群长期记忆与灵魂总纲\n"
        "• <code>/ccstudy</code> 或 <code>今天学习情况</code>  查看学习战报  ·  <code>/ccme</code> 查看/当场纠正我的画像\n"
        "• <code>/ccstats</code> 或 <code>今日统计</code>  查看今日群聊龙王榜与活跃温度计"
        "</blockquote>"
    )
    if image_enabled:
        blocks.append(
            "<b>AI 创意生图</b>\n<blockquote>"
            "• <code>/ccdraw 画面描述</code> 或 <code>画一张 …</code>（支持 <code>[扁平]</code> <code>[动漫]</code> <code>[电影]</code> <code>[贴纸]</code>）"
            "</blockquote>"
        )
    if is_owner:
        blocks.append(
            "<b>主人与群管指令</b>\n<blockquote>"
            "• <code>/ccvibe [quiet|normal|lively|off]</code>  调节本群主动搭腔活跃度\n"
            "• <code>/ccpersona [id]</code>  查看或切换群友人设\n"
            "• <code>/ccteach 规则</code> · <code>/ccunlearn 技能名</code>  管理动态学会的本事\n"
            "• <code>/cclearn 标题 | 内容</code> · <code>/ccforget 编号</code> · <code>/cckb 词</code>  管理自定义 FAQ 知识库\n"
            "• <code>/ccdigest</code>  立即生成每日群报  ·  <code>/ccgive ±骨头 [原因]</code> 回复群友奖惩骨头\n"
            "• <code>/ccannounce 群ID [--pin] 正文</code>  发送群公告  ·  <code>/ccmute</code> / <code>/ccunmute</code> 静音开关"
            "</blockquote>"
        )
    return "\n\n".join(blocks)
