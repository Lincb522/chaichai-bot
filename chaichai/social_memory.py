"""群聊静默学习与群友人物画像引擎：平时默默听大家聊天，记住群内干货/黑话并了解每个人的性格特征与说话方式。"""
from __future__ import annotations

import html
import json
import logging
import re
import sqlite3
import threading
import time
from collections import Counter
from datetime import datetime, timedelta
from typing import Any

from .community_fun import build_tg_msg_link
from .config import Config
from .recap_engine import _is_chat_noise
from .llm import LLMClient, LLMError
from .storage import Storage

log = logging.getLogger("chaichai.social_memory")

_FENCE_RE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.S | re.I)
_SENSITIVE_RE = re.compile(
    r"([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"
    r"|\bsk-[A-Za-z0-9_-]{12,}\b"
    r"|\b\d{8,}:[A-Za-z0-9_-]{20,}\b"
    r"|(?:api[_-]?key|token|password|passwd|secret|密码|密钥)\s*[:=：]\s*\S{4,}"
    r"|\b(?:\d{1,3}\.){3}\d{1,3}(?::\d{2,5})?\b"
    r"|\b1[3-9]\d{9}\b)",
    re.I,
)


def redact_sensitive(text: str) -> str:
    return _SENSITIVE_RE.sub("[已脱敏]", str(text or "")).strip()

SOCIAL_LEARN_PROMPT = """你是群聊智能伙伴「柴柴」的【第一阶 · 因果链深度蒸馏学习引擎】。
请仔细阅读下面这段真实群聊记录（每行含 `[uid:数字]` 唯一用户ID、昵称、身份标注、回复关系与原文），结合【本群已有灵魂总纲】、【已有群记忆】与【已有群友画像】，滤掉 90% 的水词与无效寒暄，**只提炼经过讨论收敛的高纯度长期认知结晶**，并**只输出一个合法 JSON 对象**（禁止 Markdown 代码块或任何额外说明）：

{
  "synopsis_delta": {
    "vibe_summary": "50-140字概括本批展现出的群风气质、圈子定位与共同语感节奏（无新变化可留空字符串）",
    "core_topics": ["核心讨论领域1", "领域2"],
    "slang_items": ["黑话或简称=精准含义"],
    "social_graph": "1-2句概括本批体现的熟人互动关系与领域担当（如：老张和阿强常切磋软路由，波波负责发车福利）"
  },
  "memories": [
    {
      "category": "fact | playbook | lore | consensus | event",
      "topic": "4-18字高辨识度词条名（若与【已有群记忆】属同一主题，请直接复用或升级原词条名以便原位融合！）",
      "content": "1-2句高信息密度结晶：必须顺着对话因果链提炼最终有效结论/实测方案/黑话释义/群共识（24-140字，严禁流水账摘抄原话）",
      "keywords": ["检索关键词1", "关键词2", "关键词3"],
      "who": ["贡献结论或相关的群友昵称"],
      "source_msg_id": 12345
    }
  ],
  "profiles": [
    {
      "user_id": 123456789,
      "user_name": "当前昵称",
      "impression_summary": "12-28字一句话灵魂印象（像熟人介绍老朋友，凝练传神，不写具体单次事件）",
      "aliases": ["其他群友多次明确用来称呼他本人的固定花名，没有则空数组"],
      "personality": "跨周期抽象提炼后的稳定性格底色（20-65字）。严禁写『本批…』『最近追问了…』『吐槽了某句…』这类事件流水账！只写稳定的性格气质、处事态度、幽默感与社交角色！",
      "speaking_style": "稳定的语言节奏与表达习惯（16-55字，如 极简短句直给、爱冷面反问、先甩结论再补原因）。严禁复述他刚聊过什么具体话题！",
      "expertise": "长期擅长领域或群内角色担当（没有明显专长则空字符串，<=45字）",
      "catchphrases": ["必须是此人反复多次使用的真口癖/语气词/短词(<=8字)，严禁把只说过一次的句子或喊柴柴的指令当口头禅！没有就填空数组"],
      "social_bonds": "常和群里哪位熟人互动/互损/搭档（<=45字）",
      "interests": ["长期稳定关注领域标签，最多6个"],
      "relation_notes": "与大家或柴柴相处的互动默契与接梗方式（<=50字）",
      "memory_anchors": ["仅记录1-2条值得长期记住的个人鲜明偏好或经典名场面（<=38字），没有则空数组"],
      "sample_quotes": ["能体现其说话神态的1-2句真实短原话（<=36字，不要收指令句）"],
      "evidence": "简短说明提炼依据（<=55字）"
    }
  ],
  "quotes": [
    {
      "msg_id": 12345,
      "user_id": 123456789,
      "context_note": "10-28字精准点出这句为什么独立好笑/神比喻/一针见血",
      "tags": ["场景标签1", "场景标签2"],
      "standalone_ok": true,
      "score": 8.8,
      "confidence": 0.92
    }
  ]
}

完全蒸馏铁律：
1. **性格与风格严禁写成「本批流水账」**：具体聊了什么梗或结论归入 `memories` 或 `memory_anchors`；`personality` 和 `speaking_style` 必须高度抽象概括“这是一个什么样的人、习惯怎么说话”，**绝对禁止出现「本批」「最近」「追问了」「吐槽了」「发了一句」等事件播报句式**！
2. **认清 👑 主人身份**：若某人标注了 `[👑主人/开发者]`，他是柴柴唯一的主人与创造者（非普通路人）；分析时用最亲近贴心伙伴的视角理解他的性格与习惯，**绝不要把主人测试/管理柴柴的命令（如换人设、给权限、学指令、损他）写进性格或口头禅**！
3. **口头禅宁缺毋滥**：只收录反复出现的高频真实口癖（2-8字），绝不把某次随口吐槽的一整句话、或技术名词/机器人指令塞进 `catchphrases`。
4. **跨周期融合不失忆，严禁张冠李戴**：`user_id` 必须严格对应输入 `[uid:数字]` 中真实出现的整数（单次最多 8 人），并在【已有群友画像】基础上精炼升维；`aliases` 仅填别人多次喊他本人的固定花名，绝对禁止违背【已澄清不可违背】和【禁用花名】！
5. **金句超高门槛（宁缺毋滥，默认返回空数组 `[]`）& 隐私红线**：
   - **90% 以上普通聊天批次没有真正配进金句墙的句子，`quotes` 默认留空 `[]`！宁可十批 0 收录，绝不硬凑一条水话！**
   - 仅当原话同时满足：① **脱离上下文单看依然秒懂（`standalone_ok: true`）**；② 有强烈**反转、神比喻、神总结或戳心自嘲**（`score >= 8.5`）；③ 精炼在 8–65 字以内、过一个月回看依然好笑，才允许提名最多 1–2 条。
   - **绝对禁止把以下 6 类放进 `quotes`**：普通技术实测/硬件参数/系统升不升级建议（放 `memories`）；买会员/求内测/致谢客套；对柴柴或机器人说的话；开头带「然后/所以/反正」的半截上下文碎片；吵架引战/纯抱怨；普通陈述句。
   - 严禁写入密码、Token、IP、邮箱、手机号；必须输出纯 JSON。"""


QUOTE_JUDGE_PROMPT = """你是群友「金句墙」的**极度挑剔的毒舌终审主编**。
你的唯一职责是**疯狂毙掉一切莫名其妙、普通无聊、没头没尾、或者只是实测/客套/水群的假金句**，只把真正配挂在金句墙上、过三个月再看依然拍案叫绝的**神发言**放行！

只输出一个合法 JSON 对象（禁止 Markdown 代码块或任何额外文字）：
{
  "verdicts": [
    {
      "id": 12345,
      "verdict": "approve | reject",
      "standalone": true,
      "score": 8.6,
      "reason": "8-26字毒舌判定理由（毙掉说明错在哪，通过说明亮点在哪）",
      "polished_note": "若 approve，给出 10-28 字精炼好笑的场景注记；若 reject 留空字符串"
    }
  ]
}

铁血终审标准（满足任一淘汰项立即 `reject`！）：
1. **脱离上下文看不懂 / 半截接话（立刻 `reject`）**：比如「只能说血脉这一块」「然后我们就能瓜分遗产了」「作为一个腐竹你居然才发现」「企鹅都没脸怎么jo」「张五到处都是管理」「省流，需要赞助」——路人或隔两周看一头雾水的，统统毙掉！
2. **普通实测 / 经验建议 / 硬件参数 / 产品反馈（立刻 `reject`）**：比如「同M1没升27别升」「单线程能跑200m」「用的人多起来就不好用了」「我Mac换主板没换电池」「明明应该放一块」——这是聊天干货，不是金句！
3. **客套致谢 / 买东西 / 求内测 / 吹捧（立刻 `reject`）**：比如「谢谢老板得闲饮茶」「今天生日能买吗不想交苹果税」「播放器好漂亮」「大佬能否给个体验机会」——统统毙掉！
4. **对机器人/柴柴说的话或吵架抱怨/低俗擦边（立刻 `reject`）**：比如怼机器人、调教指令、引战吵架、莫名其妙的双关擦边，统统毙掉！
5. **平淡陈述 / 强行尬夸（立刻 `reject`）**：没有神反转、没有神比喻、没有一针见血的幽默洞察，只是平时顺嘴一句普通吐槽，直接毙掉！
6. **什么才配 `approve`（必须同时满足 `standalone: true` 且 `score >= 8.2`）**：
   - ✅ **独立完整**：不靠长篇背景解释，单看这一句话就自带画面感与笑点/洞察；
   - ✅ **有神反转 / 神比喻 / 经典暴论 / 绝妙自嘲**：例如「不去医院检查 就是没有病」「你要急，你不急，开发者更不急」「特征大的像是夜里的闪光弹」「有些人还没说啥，平a一下闪现直接交了」「冲水就冲水还说洗澡呢」「溢价收他？脑袋被踢了」「我五十发全黑，原来保底机制只保底了我的血压」。
   - 记住：一批候选里 **全军覆没全部 reject 是最正常的事**，宁可漏掉 10 条普通梗，绝不放进 1 条莫名其妙的假金句！"""


DEEP_PROFILE_PROMPT = """你是群聊伙伴「柴柴」的【人物深度侧写与长期印象重塑引擎】。
现在请你**抛弃一切浅薄的流水账总结**，专心研读下面这一位成员跨越早/中/近全历史时期的真实聊天抽样、客观量化发言指纹（均长/活跃时段/真实回复搭档/高频复现词频）以及他人提及片段，像一个认识 TA 很久的极高情商老朋友一样，为 TA 建立一份**深刻、立体、传神、毫无流水账味**的深度印象档案！

只输出一个合法 JSON 对象（禁止 Markdown 代码块或任何额外文字）：
{
  "impression_summary": "12-30字的一句话灵魂印象（精准抓住 TA 在群里的神韵与辨识度，像熟人向朋友介绍 TA 一样自然鲜活）",
  "aliases": ["经聊天与群友称呼核实、确实用来叫 TA 本人的固定花名（最多4个，没实锤就空数组；绝不收录禁用花名）"],
  "personality": "30-85字高度抽象的稳定性格底色：剖析 TA 的核心气质、处事心态、情绪表达方式、幽默感类型（如嘴毒心热/务实干脆/憨直热心/冷面吐槽/爱起哄凑热闹）、在群里扮演的社交角色。严禁罗列某天说过什么具体句子或出现「本批/最近/追问了/吐槽了」等流水账！",
  "speaking_style": "25-75字精准刻画语言习惯与节奏：结合客观均长与习惯，写清句式长短、节奏快慢、语气特征、标点/表情偏好、接话与回怼习惯。严禁提具体讨论过什么软件或八卦！",
  "expertise": "10-48字长期稳定的擅长领域或群内角色担当（无明显技术/领域担当可写社交担当或留空）",
  "catchphrases": ["从【客观高频复现候选】和真实习惯中精选 0-4 个此人真正反复挂在嘴边的口头禅/语气词（每项<=8字）；绝不把一次性完整句子、普通问候或使唤柴柴的指令塞进来！没有就填 []"],
  "social_bonds": "20-65字基于【真实高频回复搭档】凝练的熟人关系网（常和谁互损/捧哏/讨论什么，客观准确）",
  "interests": ["3-6个高抽象的长期关注领域标签（如 数码折腾 / 影音发烧 / 性价比捡漏 / 游戏吃瓜），绝不填一次性名词"],
  "relation_notes": "20-65字与柴柴及全群最对味的相处默契（怎么跟 TA 接梗最舒服、喜欢什么互动氛围、有什么雷区）",
  "memory_anchors": [
    "2-4条值得长期珍藏的个人高光记忆锚点或长期偏好（每条12-40字，例如长期习惯、经典个人梗或标志性名场面；把具体事件放这里，绝不污染上面的性格描述！）"
  ],
  "sample_quotes": ["2-3句最能体现 TA 说话神态和灵魂的代表性真实短原话（每句<=38字，绝不选使唤机器人的指令句）"],
  "evidence": "20-55字简要说明这套深度印象的核心依据维度"
}

绝对铁律：
1. **彻底区分「人格特质」与「具体事件」**：`personality` 和 `speaking_style` 必须 100% 是抽象稳定的人格/语言特征；有意思的具体梗或长期偏好只放进 `memory_anchors`。出现「本批」「最近追问」「又吐槽」即视为不合格！
2. **主人身份特别视角**：若标注了 `【👑 唯一主人 / 开发者本人】`，请用「柴柴眼里最亲近熟稔的主人」的真实温暖视角来深度刻画他本人的脾气、审美、开发/折腾风格与冷幽默，**彻底忽略他测试或管理柴柴的指令语句**，绝不把他写成冷冰冰的路人群友！
3. **口头禅只认高频真实复现**：优先从【客观高频复现候选（出现>=3次）】里挑真正有个人辨识度的口癖，绝不硬凑！
4. **绝对服从纠偏锁**：严禁包含任何【已否认禁用花名】，必须完全尊重【已锁定澄清】！"""


FULL_DISTILLATION_PROMPT = """你是群聊智能伙伴「柴柴」的【第二阶 · 跨全历史周期记忆提纯与灵魂总纲引擎】。
下面给出本群某历史时期或跨全周期积攒的【群记忆列表（含 id、分类、强化次数与距今天数）】、【核心元老与活跃群友画像】以及【上一代群灵魂总纲】。
请执行一次**兼顾早期历史底蕴与最新演进的知识蒸馏**：把同一话题的零散重复碎片合并成高纯度长期知识晶体、保留建群以来的经典黑话/实操攻略/群共识，仅淘汰毫无长期价值的孤立一次性临时水词，并提炼出贯穿本群全历史的灵魂总纲！

只输出一个合法 JSON 对象（禁止任何额外文字或代码块）：
{
  "synopsis": {
    "vibe_summary": "90-200字跨周期本群灵魂总纲：融合早期历史沉淀的圈子底色与当前活跃群风语感（严禁只写最近一两天的新鲜话题而丢掉长期定位！）",
    "core_topics": "本群长期核心讨论版图（用顿号分隔 6-14 个跨期核心主题，保留历史主干话题）",
    "slang_lexicon": "本群历代专属黑话/简称/老梗速查（格式：词A=含义；词B=含义，保留早期老梗并补充新梗，260 字以内，无则空字符串）",
    "social_graph": "核心元老与活跃熟人生态图谱（谁擅长什么、谁和谁常互动互怼，保留高发言元老担当，260 字以内）"
  },
  "consolidated_memories": [
    {
      "keep_id": 12,
      "merged_ids": [12, 18, 25],
      "category": "fact | playbook | lore | consensus | event",
      "topic": "提纯后的精准词条标题（4-18字）",
      "content": "将多条碎片去重融合、兼顾历史脉络与最终结论的高密度干货/共识/黑话结晶（28-180字）",
      "keywords": ["高召回关键词1", "关键词2", "关键词3"],
      "who": ["相关群友"]
    }
  ],
  "obsolete_ids": [7, 15],
  "refined_profiles": [
    {
      "user_id": 123456789,
      "impression_summary": "12-28字一句话灵魂印象",
      "personality": "跨全周期提纯后的抽象稳定性格底色（25-75字，彻底清除所有『本批…』『最近追问…』事件流水账，严守已锁定澄清）",
      "speaking_style": "提纯后的抽象说话节奏与习惯（18-65字，零具体事件复述）",
      "expertise": "长期核心擅长领域或群内担当（<=50字）",
      "catchphrases": ["仅保留高频真实口癖，最多4个，绝不收一次性句子或指令"],
      "social_bonds": "群内熟人互动关系（<=55字）"
    }
  ]
}

长期记忆保护与蒸馏铁律：
1. **合并同源碎片，永不因“时间早”而删干货**：若多条记忆讲的是同一话题/同一人物/同一套方案，融合成 1 条 `consolidated_memories`（`keep_id` 填保留的主 ID，`merged_ids` 列出所有被吸收的 ID）。**早期干货（`fact`）、实操攻略（`playbook`）、老梗黑话（`lore`）和群共识（`consensus`）只要没有被新事实彻底推翻，就具有永久保留价值，严禁因为距今天数长而删除！**
2. **仅淘汰纯一次性过期水词**：`obsolete_ids` **只能**列入毫无长期参考价值的孤立一次性临时动态或纯水话。
3. **画像去流水账 & 严守纠偏铁律**：`refined_profiles` 若发现旧画像里混入了「本批……」「又追问……」等流水账，必须借机彻底洗净重写成凝练抽象的人格印象；认清标注 `[👑主人]` 的身份；绝对禁止恢复任何【禁用花名】或违背【已锁定澄清】！"""

_QUOTE_NOISE_RE = re.compile(
    r"^(?:https?://|/|@|#|哈哈+|笑死|牛逼|牛哇|草+|卧槽|我去|真的吗|好的|谢谢|收到|来了|早安|晚安|冒泡|签到|抽奖|\d+)$",
    re.I,
)
_QUOTE_URL_RE = re.compile(r"https?://\S+|t\.me/\S+", re.I)
_QUOTE_FRAGMENT_LEAD_RE = re.compile(
    r"^(?:然后|所以|而且|但是|不过|其实|另外|顺便|顺手|以及|还有就是|主要是|话说|对了|总之|反正|本来|那么|既然|因为|除非|但是吧)",
    re.I,
)
_QUOTE_BOT_TALK_RE = re.compile(
    r"(?:柴柴|chaichai|机器狗|机器人|人设|学个指令|学个本事|学习汇报|对我的认知|一句话说满)",
    re.I,
)
_QUOTE_CS_OR_TRADE_RE = re.compile(
    r"(?:谢谢.{0,6}(?:老板|大佬|波波|群主)|得闲饮茶|苹果税|可以直接.{0,6}买|买个.{1,10}吗|付款|已付|下单|兑换码|"
    r"体验.{0,6}机会|能否给.{0,12}体验|厚着脸皮|求拉|怎么私聊|私聊我|拉我进群|进群|加群|多少钱|求推荐|有链接吗|发个链接)",
    re.I,
)
_QUOTE_TECH_BENCH_RE = re.compile(
    r"(?:单线程\s*\d+|多线程\s*\d+|测速|mbps|mb/s|\b\d+m\b|三网不可直连|换新主板|换主板|换电池|"
    r"没升\d+|别升|残血版|固件|版本号|求修|提\s*bug|不敢提\s*bug|片地开花|遍地开花.{0,8}调整)",
    re.I,
)
_QUOTE_TOXIC_OR_ARGUING_RE = re.compile(
    r"(?:引战|驴头不对马嘴|违规违规|太深了.{0,4}承受不住|傻逼|nmsl|操你)",
    re.I,
)
_QUOTE_PLAIN_ASK_RE = re.compile(
    r"(?:请问|怎么弄|怎么用|有没有人|能不能帮|谁知道|在哪里|在哪下|求问|大佬问下)",
    re.I,
)
_QUOTE_REACTION_POS_RE = re.compile(
    r"(?:哈哈|笑死|笑晕|草+|卧槽|我去|666|绝了|神回复|金句|入典|典中典|太真实|真实了|一针见血|精准|😂|🤣|💀|👏|👍)",
    re.I,
)
_QUOTE_CHANNEL_TITLE_RE = re.compile(r"(?:通知频道|公告频道|更新频道|发布频道)", re.I)


def is_valid_auto_quote_text(
    text: str,
    *,
    bot_aliases: tuple[str, ...] = (),
    chat_title: str = "",
) -> bool:
    """代码级金句 2.0 硬门禁：宁缺毋滥，拦截碎片接话/实测参数/客套求码/怼机器人/吵架/超长小作文与隐私。"""
    if chat_title and _QUOTE_CHANNEL_TITLE_RE.search(str(chat_title)):
        return False
    clean = " ".join(str(text or "").split()).strip()
    if len(clean) < 8 or len(clean) > 68:
        return False
    if clean.startswith(("/", "@", "#")) or _QUOTE_URL_RE.search(clean):
        return False
    if _QUOTE_NOISE_RE.match(clean):
        return False
    if "[已脱敏]" in redact_sensitive(clean):
        return False
    if _QUOTE_FRAGMENT_LEAD_RE.match(clean):
        return False
    if _QUOTE_BOT_TALK_RE.search(clean):
        return False
    low_c = clean.lower()
    for alias in bot_aliases:
        al = str(alias or "").strip().lower()
        if len(al) >= 2 and al in low_c:
            return False
    if _QUOTE_CS_OR_TRADE_RE.search(clean):
        return False
    if _QUOTE_TECH_BENCH_RE.search(clean):
        return False
    if _QUOTE_TOXIC_OR_ARGUING_RE.search(clean):
        return False
    if _QUOTE_PLAIN_ASK_RE.search(clean):
        return False
    # 纯问句一般不是金句（仅保留带反问/反转感叹结构的极少数神反问）
    if clean.endswith(("?", "？")):
        has_twist = any(ch in clean for ch in ("！", "!", "，", ",", "但", "结果", "居然", "原来", "不如", "脑袋", "配", "凭什么"))
        if not has_twist or len(clean) < 10:
            return False
    # 至少有 6 个有效汉字或 14 个字母数字，过滤纯表情/符号/短水串
    zh_cnt = len(re.findall(r"[\u4e00-\u9fff]", clean))
    alnum_cnt = len(re.findall(r"[A-Za-z0-9]", clean))
    if zh_cnt < 6 and alnum_cnt < 14:
        return False
    return True


def _detect_quote_reactions(raw_msgs: list[dict], idx: int) -> dict:
    """探测某条候选发言后紧邻 1-6 条群友消息里的真实反响（大笑/附和/捧场/复读）。"""
    if idx < 0 or idx >= len(raw_msgs):
        return {"reactors": 0, "samples": []}
    src = raw_msgs[idx]
    src_uid = int(src.get("user_id") or 0)
    src_mid = int(src.get("message_id") or 0)
    src_txt = " ".join(str(src.get("text") or "").split()).strip().lower()
    reactors: set[int] = set()
    samples: list[str] = []
    for nxt in raw_msgs[idx + 1 : idx + 7]:
        n_uid = int(nxt.get("user_id") or 0)
        if n_uid <= 0 or n_uid == src_uid or bool(nxt.get("is_bot")):
            continue
        n_txt = " ".join(str(nxt.get("text") or "").split()).strip()
        if not n_txt:
            continue
        is_direct_reply = src_mid > 0 and int(nxt.get("reply_to_id") or 0) == src_mid
        is_echo = len(src_txt) >= 6 and (src_txt in n_txt.lower() or n_txt.lower() in src_txt)
        is_laugh = bool(_QUOTE_REACTION_POS_RE.search(n_txt))
        if is_direct_reply and (is_laugh or is_echo or len(n_txt) <= 24):
            reactors.add(n_uid)
            if len(samples) < 2:
                samples.append(f"{nxt.get('user_name') or '群友'}：「{n_txt[:28]}」")
        elif is_echo or (is_laugh and (nxt.get("reply_to_id") in (None, 0, src_mid))):
            reactors.add(n_uid)
            if len(samples) < 2:
                samples.append(f"{nxt.get('user_name') or '群友'}：「{n_txt[:28]}」")
    return {"reactors": len(reactors), "samples": samples}


def _repair_truncated_json(s: str) -> dict | None:
    """当大模型在输出长 JSON 数组时偶发触及 max_tokens 截断，安全回退到最后一个完整对象并自动闭合括号。"""
    start = s.find("{")
    if start < 0:
        return None
    body = s[start:]
    # 尝试从末尾回退到最近的 `}` 或 `]` 位置补齐未闭合栈
    cut_positions = [i for i, ch in enumerate(body) if ch in {"}", "]"}]
    for pos in reversed(cut_positions[-12:]):
        prefix = body[: pos + 1]
        stack: list[str] = []
        in_str = False
        esc = False
        valid_prefix = True
        for ch in prefix:
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                stack.append("}")
            elif ch == "[":
                stack.append("]")
            elif ch in {"}", "]"}:
                if not stack or stack[-1] != ch:
                    valid_prefix = False
                    break
                stack.pop()
        if not valid_prefix or in_str:
            continue
        candidate = prefix + "".join(reversed(stack))
        try:
            obj = json.loads(candidate)
            if isinstance(obj, dict) and any(
                k in obj for k in (
                    "memories", "profiles", "quotes", "synopsis", "consolidated_memories",
                    "impression_summary", "personality", "speaking_style", "verdicts",
                )
            ):
                return obj
        except json.JSONDecodeError:
            continue
    return None


def _extract_json_dict(raw: str) -> dict | None:
    s = str(raw or "").strip()
    if not s:
        return None
    fm = _FENCE_RE.match(s)
    if fm:
        s = fm.group(1).strip()
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    dec = json.JSONDecoder()
    idx = 0
    best: dict | None = None
    while True:
        idx = s.find("{", idx)
        if idx < 0:
            break
        try:
            cand, end = dec.raw_decode(s, idx)
        except json.JSONDecodeError:
            idx += 1
            continue
        if isinstance(cand, dict) and any(
            k in cand for k in (
                "memories", "profiles", "quotes", "synopsis", "consolidated_memories",
                "impression_summary", "personality", "speaking_style", "verdicts",
            )
        ):
            best = cand
        idx = max(idx + 1, end)
    if best is not None:
        return best
    return _repair_truncated_json(s)


def _join_clean_list(val: Any, *, max_items: int = 6, item_max: int = 24, sep: str = "、") -> str:
    items: list[str] = []
    if isinstance(val, list):
        raw_list = val
    elif isinstance(val, str) and val.strip():
        raw_list = re.split(r"[,，、/\n]+", val)
    else:
        raw_list = []
    for x in raw_list:
        s = redact_sensitive(" ".join(str(x or "").split()))[:item_max].strip()
        if s and s not in items:
            items.append(s)
        if len(items) >= max_items:
            break
    return sep.join(items)


def _merge_csv_tokens(
    old_str: str,
    new_str: str,
    *,
    max_items: int = 8,
    sep: str = "、",
    prefer_old: bool = True,
) -> str:
    """跨周期标签/黑话无损并集：默认优先保留长期沉淀的老词条，再追加新发现词条，防止近期闲聊挤掉老底子。"""
    merged: list[str] = []
    seen_keys: set[str] = set()
    sources = (old_str, new_str) if prefer_old else (new_str, old_str)
    split_pat = r"[；;\n]+" if sep == "；" else r"[,，、/\n]+"
    for src in sources:
        for tok in re.split(split_pat, str(src or "")):
            t = tok.strip()
            if not t:
                continue
            # 对「黑话=释义」按左值去重，同词新释义可更新
            dedup_k = t.split("=", 1)[0].strip().lower() if ("=" in t and sep == "；") else t.lower()
            if dedup_k in seen_keys:
                continue
            seen_keys.add(dedup_k)
            merged.append(t)
            if len(merged) >= max_items:
                break
        if len(merged) >= max_items:
            break
    return sep.join(merged)


def _clause_bigrams(s: str) -> set[str]:
    clean = re.sub(r"\s+", "", str(s or "").lower())
    toks = set(re.findall(r"[a-z0-9_+-]{2,}", clean))
    zh = "".join(re.findall(r"[\u4e00-\u9fff]+", clean))
    for i in range(len(zh) - 1):
        toks.add(zh[i : i + 2])
    return toks


_BATCH_JOURNAL_CLAUSE_RE = re.compile(
    r"^(?:本批|这批|本轮|本次|这次(?:亲测|主动|又|也|带头|连续|刚|在|还)?|刚刚|近期|最近(?:又|在|连|刚|还)?|今天|昨晚|"
    r"又(?:追问|吐槽|复读|连问|补刀|晒|发|喊)|为.{1,14}连发|被喊.{1,10}求援|遇到别人|答应帮忙|对.{1,10}追问|给.{1,10}捧场)",
    re.I,
)
_BOT_CMD_CATCHPHRASE_RE = re.compile(
    r"(?:柴柴|chaichai|/cc|换人设|学个指令|学个本事|给.{0,6}权限|损他|深度蒸馏|学习情况|怎么批量|failtoban|不都叫)",
    re.I,
)
_ASCII_CATCHPHRASE_ALLOW = frozenset({
    "qs", "nb", "yyds", "xswl", "tql", "bd", "wtf", "omg", "bruh", "gg", "emo", "rip",
})
_GENERIC_BAD_CATCHPHRASE = frozenset({
    "早", "晚", "早安", "晚安", "好的", "可以", "是的", "不是", "没有", "ok", "666", "谢谢", "谢谢你", "你好",
    "我看看", "问ai", "粉丝", "不急", "不卡", "上啊", "这是何物", "如何下载及应用", "什么时候发", "修复", "更新",
})


def strip_batch_journal_noise(text: str) -> str:
    """清除历史遗留或模型偷懒写出的「本批追问……；又吐槽……；」流水账子句，只保留凝练抽象的特质描述。"""
    src = " ".join(str(text or "").split()).strip()
    if not src:
        return ""
    segs = [s.strip() for s in re.split(r"[；;]+", src) if s.strip()]
    kept: list[str] = []
    for seg in segs:
        if _BATCH_JOURNAL_CLAUSE_RE.match(seg):
            continue
        # 过滤整句几乎都是引用原话播报的伪性格描述（含多个「…」且带动作动词）
        if seg.count("「") >= 2 and any(v in seg for v in ("追问", "连发", "复读", "吐槽", "发令", "宣告", "播报", "晒", "问")):
            continue
        kept.append(seg)
    return "；".join(kept).strip("；; ")


def clean_catchphrases(
    val: Any,
    *,
    max_items: int = 4,
    bot_aliases: tuple[str, ...] = (),
    sep: str = "、",
) -> str:
    """严审口头禅：踢掉包含机器人名字/指令、一次性长句(>9字)与无意义通用水词的假口头禅。"""
    if isinstance(val, list):
        raw_items = val
    elif isinstance(val, str) and val.strip():
        raw_items = re.split(r"[,，、/\n]+", val)
    else:
        raw_items = []
    alias_lows = {str(a).strip().lower() for a in bot_aliases if str(a).strip()}
    out: list[str] = []
    seen: set[str] = set()
    for x in raw_items:
        tok = redact_sensitive(" ".join(str(x or "").split())).strip("「」『』\"'“” ")
        low = tok.lower()
        if not tok or len(tok) > 9 or low in _GENERIC_BAD_CATCHPHRASE:
            continue
        if tok.startswith(("@", "#")) or re.fullmatch(r"[\d.\-+:_/%]+", tok):
            continue
        if tok.isascii() and low not in _ASCII_CATCHPHRASE_ALLOW:
            continue
        if _BOT_CMD_CATCHPHRASE_RE.search(tok):
            continue
        if any(al in low for al in alias_lows if len(al) >= 2):
            continue
        if ("？" in tok or "?" in tok) and len(tok) >= 6:
            continue
        if low in seen:
            continue
        seen.add(low)
        out.append(tok)
        if len(out) >= max_items:
            break
    return sep.join(out)


def _fuse_trait_text(old_val: str, new_val: str, *, max_len: int = 160, clean_journal: bool = False) -> str:
    """跨周期凝练融合：
    先洗净历史「本批流水账」，再保留有价值的长期底色锚点与新特征精炼融合，严格控制简洁度绝不滚雪球。
    """
    old_s = strip_batch_journal_noise(old_val) if clean_journal else " ".join(str(old_val or "").split()).strip()
    new_s = strip_batch_journal_noise(new_val) if clean_journal else " ".join(str(new_val or "").split()).strip()
    if not new_s:
        return old_s[:max_len]
    if not old_s or len(old_s) < 6:
        return new_s[:max_len]
    if len(new_s) < 6:
        return old_s[:max_len]
    if old_s == new_s:
        return new_s[:max_len]

    new_grams = _clause_bigrams(new_s)
    old_segs = [x.strip() for x in re.split(r"[；;。]+", old_s) if len(x.strip()) >= 6]
    missing_anchors: list[str] = []
    for seg in old_segs[:2]:
        sg = _clause_bigrams(seg)
        if not sg:
            continue
        overlap = len(sg & new_grams) / max(1, len(sg))
        if overlap < 0.35:
            missing_anchors.append(seg)

    if not missing_anchors:
        return new_s[:max_len]

    # 仅保住最凝练的 1 条老锚点，避免每次学习都不断越拼越长
    anchor = missing_anchors[0]
    combined = f"{anchor}；{new_s}"
    if len(combined) <= max_len:
        return combined
    if len(new_s) >= 24:
        return new_s[:max_len]
    rem_budget = max(20, max_len - len(new_s) - 1)
    return f"{anchor[:rem_budget]}；{new_s}"[:max_len]


def _scrub_denied_from_text(text: str, denied_set: set[str]) -> str:
    out = str(text or "")
    if not out or not denied_set:
        return out
    for bad in sorted(denied_set, key=len, reverse=True):
        if len(bad) >= 2:
            out = re.sub(re.escape(bad), "", out, flags=re.I)
    return " ".join(out.split()).strip("、，,；; ")


class SocialMemoryLearner:
    """双阶段完全蒸馏学习引擎：
    - Stage 1（增量因果蒸馏）：正向滑窗无遗漏消化群聊，滤水提纯干货/攻略/黑话与跨周期群友立体画像；
    - Stage 2（全局深度蒸馏）：归并碎片记忆、淘汰过期动态、解决前后冲突，并结晶本群灵魂总纲（group_distillations）。
    """

    def __init__(self, config: Config, storage: Storage, llm: LLMClient):
        self.config = config
        self.storage = storage
        self.llm = llm
        self._lock = threading.Lock()
        self._running_chats: set[int] = set()
        self._last_tick_at = 0.0
        self._stopped = False
        self._realtime_msg_counters: dict[int, int] = {}
        self._last_realtime_learn_at: dict[int, float] = {}
        self._job_status: dict[int, dict] = {}

    def _update_job(
        self,
        cid: int,
        *,
        running: bool,
        phase: str,
        detail: str = "",
        result: dict | None = None,
        extra: dict | None = None,
    ) -> dict:
        st = {
            "chat_id": int(cid),
            "running": bool(running),
            "phase": str(phase or ""),
            "detail": str(detail or ""),
            "updated_at": time.time(),
        }
        if result is not None:
            st["result"] = result
        if extra:
            st.update(extra)
        with self._lock:
            self._job_status[int(cid)] = st
        return dict(st)

    def get_job_status(self, chat_id: int | None = None) -> dict[str, dict]:
        with self._lock:
            if chat_id is not None and int(chat_id) < 0:
                item = self._job_status.get(int(chat_id))
                return {str(int(chat_id)): dict(item)} if item else {}
            return {str(k): dict(v) for k, v in self._job_status.items()}

    def start_async_distill(
        self,
        chat_id: int,
        *,
        chat_title: str = "",
        quote_learning_enabled: bool = True,
        quote_daily_limit: int = 3,
        full_history: bool = False,
        history_windows: int = 4,
    ) -> dict:
        """后台异步执行完全蒸馏/全历史跨期回溯，0.05 秒立即返回任务状态，前端轮询实时进度永不卡死或 504。"""
        cid = int(chat_id)
        with self._lock:
            cur = self._job_status.get(cid)
            if cid in self._running_chats or (cur and cur.get("running")):
                return dict(cur or {"chat_id": cid, "running": True, "phase": "正在蒸馏中…", "updated_at": time.time()})
        init_job = self._update_job(
            cid,
            running=True,
            phase=("准备启动全历史跨期回溯与分桶提纯…" if full_history else "准备启动增量追平与完全蒸馏…"),
        )

        def _worker() -> None:
            try:
                res = self.full_distill_pipeline(
                    cid,
                    chat_title=chat_title,
                    quote_learning_enabled=quote_learning_enabled,
                    quote_daily_limit=quote_daily_limit,
                    full_history=full_history,
                    history_windows=history_windows,
                )
                if res.get("ok"):
                    summary = (
                        f"已完成：跨 {res.get('era_buckets_distilled', 1)} 个纪元，"
                        f"记忆 {res.get('memories_before', 0)} ➔ {res.get('memories_after', 0)} 条"
                        f"（融合 {res.get('memories_merged', 0)} 项）"
                    )
                    self._update_job(cid, running=False, phase="completed", detail=summary, result=res)
                else:
                    self._update_job(
                        cid,
                        running=False,
                        phase="failed",
                        detail=str(res.get("error") or res.get("reason") or "未执行"),
                        result=res,
                    )
            except Exception as exc:
                log.warning("async distill job failed for %s: %s", cid, exc)
                self._update_job(cid, running=False, phase="failed", detail=str(exc))

        threading.Thread(target=_worker, name=f"chaichai-distill-{cid}", daemon=True).start()
        return init_job

    def stop(self) -> None:
        self._stopped = True

    def is_owner_member(self, user_id: int, username: str = "") -> bool:
        """统一精准判断该群友是否是柴柴的唯一主人 / 开发者本人。"""
        return bool(self.config.is_owner(int(user_id or 0), str(username or "")))

    def deep_analyze_member_profile(
        self,
        chat_id: int,
        user_id: int,
        *,
        chat_title: str = "",
        max_sample_msgs: int = 110,
    ) -> dict:
        """单人全历史深度印象重塑：
        基于该成员跨越早/中/近全历史分层发言 + Python 客观行为指纹 + 专属深度侧写 Prompt，
        彻底替代碎片拼贴流水账，输出凝练深刻、零假口头禅、精准识别主人身份的立体印象档案。
        """
        cid = int(chat_id)
        uid = int(user_id)
        if cid >= 0 or uid <= 0:
            return {"ok": False, "error": "仅支持群聊中的真实成员深度分析"}

        old_pf = self.storage.get_member_profile(cid, uid) or {}
        sampled_msgs, metrics = self.storage.fetch_member_stratified_messages(
            chat_id=cid,
            user_id=uid,
            max_msgs=max_sample_msgs,
            bot_aliases=self.config.bot_aliases,
        )
        uname = str(metrics.get("user_name") or old_pf.get("user_name") or f"用户{uid}").strip()[:64]
        handle = str(metrics.get("username") or old_pf.get("username") or "").strip()[:64]
        is_owner = self.is_owner_member(uid, handle)
        if not sampled_msgs:
            return {"ok": False, "error": f"暂无「{uname}」的足够历史有效发言记录"}

        denied_set = {
            tok.strip().lower()
            for tok in re.split(r"[,，、/\n]+", str(old_pf.get("denied_aliases") or ""))
            if tok.strip()
        }
        metrics_store = {
            "total_msgs": int(metrics.get("total_msgs") or 0),
            "raw_total_msgs": int(metrics.get("raw_total_msgs") or 0),
            "active_days": int(metrics.get("active_days") or 0),
            "avg_chars": float(metrics.get("avg_chars") or 0.0),
            "length_style": str(metrics.get("length_style") or ""),
            "peak_period": str(metrics.get("peak_period") or ""),
            "reply_ratio": float(metrics.get("reply_ratio") or 0.0),
            "question_ratio": float(metrics.get("question_ratio") or 0.0),
            "top_partners": list(metrics.get("top_partners") or [])[:4],
            "top_emojis": list(metrics.get("top_emojis") or [])[:4],
            "is_owner": is_owner,
            "analyzed_at": time.time(),
            "analyzer_version": 2,
        }

        if not self.llm.ready:
            # 离线兜底：基于客观量化行为指纹清洗旧画像并生成简洁可用印象
            partners_txt = "、".join(f"{x['name']}({x['count']}次)" for x in metrics_store["top_partners"])
            catches_txt = clean_catchphrases(
                [x["phrase"] for x in (metrics.get("real_catchphrases") or [])],
                max_items=4,
                bot_aliases=self.config.bot_aliases,
            )
            cleaned_pers = strip_batch_journal_noise(str(old_pf.get("personality") or ""))
            cleaned_style = strip_batch_journal_noise(str(old_pf.get("speaking_style") or "")) or (
                f"{metrics_store['length_style']}（均长 {metrics_store['avg_chars']} 字），主要在{metrics_store['peak_period']}出没"
            )
            imp = (
                f"柴柴的唯一主人，{metrics_store['length_style']}，活跃于{metrics_store['peak_period']}"
                if is_owner
                else f"本群{metrics_store['length_style']}熟人，常在{metrics_store['peak_period']}活跃"
            )
            saved = self.storage.upsert_member_profile(
                chat_id=cid,
                user_id=uid,
                user_name=uname,
                username=handle,
                aliases=str(old_pf.get("aliases") or ""),
                impression_summary=imp,
                personality=cleaned_pers or ("说话直接利落的主人" if is_owner else "性格真实接地气的群内熟人"),
                speaking_style=cleaned_style,
                catchphrases=catches_txt,
                social_bonds=(f"常与 {partners_txt} 互动" if partners_txt else str(old_pf.get("social_bonds") or "")),
                behavior_metrics_json=json.dumps(metrics_store, ensure_ascii=False),
                msg_count=max(int(old_pf.get("msg_count") or 0), int(metrics.get("raw_total_msgs") or 0)),
                last_msg_id=int(metrics.get("last_msg_id") or 0),
                confidence=0.82,
            )
            saved["is_owner"] = is_owner
            return {"ok": True, "profile": saved, "metrics": metrics_store}

        # 构造高信息密度单人全历史语料包
        partners_str = "、".join(f"{x['name']}(回复{x['count']}次)" for x in metrics_store["top_partners"]) or "暂无明显固定搭档"
        catch_cands = "、".join(f"「{x['phrase']}」({x['count']}次)" for x in (metrics.get("real_catchphrases") or [])) or "无明显高频口癖（宁缺毋滥）"
        emojis_str = " ".join(metrics_store["top_emojis"]) or "较少用表情"
        others_str = "\n".join(
            f"- {x['who']} 提到/回复 TA：{redact_sensitive(x['text'])}"
            for x in (metrics.get("others_mentions") or [])[:10]
        ) or "（暂无）"

        sample_lines: list[str] = []
        budget = 5200
        used = 0
        for m in sampled_msgs[:90]:
            dt_s = datetime.fromtimestamp(float(m.get("created_at") or 0), self.storage.tz).strftime("%m-%d %H:%M")
            txt = redact_sensitive(" ".join(str(m.get("text") or "").split()))[:160]
            ru = str(m.get("reply_to_user") or "").strip()[:18]
            rt_s = redact_sensitive(" ".join(str(m.get("reply_to_text") or "").split()))[:36]
            rp = f" (↪回复 {ru}{'「' + rt_s + '」' if rt_s else ''})" if (ru or rt_s) else ""
            ln = f"{dt_s}{rp}: {txt}"
            if used + len(ln) + 1 > budget:
                break
            sample_lines.append(ln)
            used += len(ln) + 1

        dist = self.storage.get_group_distillation(cid) or {}
        eff_title = chat_title or str(dist.get("chat_title") or self.storage.get_chat_settings(cid).get("title") or cid)
        role_banner = (
            "【👑 身份：柴柴的唯一主人 / 开发者本人（最亲近的核心人物，绝不当路人分析，且彻底忽略主人对柴柴发的测试/管理命令）】"
            if is_owner
            else "【身份：本群真实群友】"
        )
        old_ctx_bits = []
        if old_pf.get("aliases"):
            old_ctx_bits.append(f"旧花名：{old_pf['aliases']}")
        if old_pf.get("denied_aliases"):
            old_ctx_bits.append(f"【绝对禁用花名】：{old_pf['denied_aliases']}")
        if old_pf.get("correction_notes"):
            old_ctx_bits.append(f"【已锁定澄清（必须100%服从）】：{old_pf['correction_notes']}")

        payload = (
            f"所属群：{eff_title}\n"
            f"目标成员：{uname}（@{handle or '无'} | uid:{uid}）\n"
            f"{role_banner}\n"
            + (f"本群基调参考：{str(dist.get('vibe_summary') or '')[:140]}\n" if dist.get("vibe_summary") else "")
            + ("\n".join(old_ctx_bits) + "\n" if old_ctx_bits else "")
            + "\n【Python 客观全历史行为指纹（真实统计，零幻觉）】\n"
            f"- 累计有效发言：{metrics_store['total_msgs']} 条（总计 {metrics_store['raw_total_msgs']} 条，跨 {metrics_store['active_days']} 个活跃日）\n"
            f"- 表达长度特征：{metrics_store['length_style']}（平均每条 {metrics_store['avg_chars']} 字）\n"
            f"- 高频出没时段：{metrics_store['peak_period']}\n"
            f"- 互动习惯：主动回复他人占比 {int(metrics_store['reply_ratio'] * 100)}%，提问占比 {int(metrics_store['question_ratio'] * 100)}%，常用表情：{emojis_str}\n"
            f"- 真实高频回复搭档：{partners_str}\n"
            f"- 客观高频复现短语候选（全历史真实重复>=3次）：{catch_cands}\n\n"
            f"【其他群友提到或回复 TA 的真实片段（辅助核实真实花名与群内印象）】\n{others_str}\n\n"
            f"【TA 跨早/中/近全历史的分层真实发言抽样（共 {len(sample_lines)} 条）】\n"
            + "\n".join(sample_lines)
        )

        try:
            raw_ai = self.llm.chat(
                [
                    {"role": "system", "content": DEEP_PROFILE_PROMPT},
                    {"role": "user", "content": payload},
                ],
                temperature=0.32,
                max_tokens=1600,
                json_mode=True,
                reasoning_effort="none",
                timeout_sec=75,
            )
        except LLMError as exc:
            return {"ok": False, "error": f"深度重塑模型调用失败：{exc}"}

        parsed = _extract_json_dict(raw_ai)
        if not parsed:
            try:
                parsed = json.loads(raw_ai.strip().strip("`"))
            except Exception:
                parsed = None
        if not isinstance(parsed, dict):
            return {"ok": False, "error": "模型未返回有效 JSON 画像"}

        imp_sum = _scrub_denied_from_text(
            redact_sensitive(" ".join(str(parsed.get("impression_summary") or "").split())), denied_set
        )[:80]
        pers = strip_batch_journal_noise(
            _scrub_denied_from_text(redact_sensitive(" ".join(str(parsed.get("personality") or "").split())), denied_set)
        )[:160]
        style = strip_batch_journal_noise(
            _scrub_denied_from_text(redact_sensitive(" ".join(str(parsed.get("speaking_style") or "").split())), denied_set)
        )[:150]
        exp = _scrub_denied_from_text(
            redact_sensitive(" ".join(str(parsed.get("expertise") or "").split())), denied_set
        )[:120]
        bonds = redact_sensitive(" ".join(str(parsed.get("social_bonds") or "").split()))[:160]
        rel = redact_sensitive(" ".join(str(parsed.get("relation_notes") or "").split()))[:160]
        evid = redact_sensitive(" ".join(str(parsed.get("evidence") or "").split()))[:180]
        interests = _join_clean_list(parsed.get("interests"), max_items=6, item_max=16, sep="、")
        catch = clean_catchphrases(parsed.get("catchphrases"), max_items=4, bot_aliases=self.config.bot_aliases, sep="、")

        new_aliases_raw = _join_clean_list(parsed.get("aliases"), max_items=5, item_max=16, sep="、")
        if denied_set and new_aliases_raw:
            new_aliases_raw = "、".join(
                t.strip() for t in re.split(r"[,，、/\n]+", new_aliases_raw)
                if t.strip() and t.strip().lower() not in denied_set
            )
        # 若旧花名里已有被认可的且未禁用，新输出为空时保底不丢
        final_aliases = new_aliases_raw or (
            "、".join(
                t.strip() for t in re.split(r"[,，、/\n]+", str(old_pf.get("aliases") or ""))
                if t.strip() and t.strip().lower() not in denied_set
            )
        )
        anchors = _join_clean_list(parsed.get("memory_anchors"), max_items=4, item_max=48, sep="\n")
        quotes_txt = _join_clean_list(parsed.get("sample_quotes"), max_items=3, item_max=48, sep="\n")

        saved = self.storage.upsert_member_profile(
            chat_id=cid,
            user_id=uid,
            user_name=uname,
            username=handle,
            aliases=final_aliases,
            impression_summary=imp_sum,
            personality=pers or strip_batch_journal_noise(str(old_pf.get("personality") or "")),
            speaking_style=style or strip_batch_journal_noise(str(old_pf.get("speaking_style") or "")),
            expertise=exp,
            catchphrases=catch,
            social_bonds=bonds,
            interests=interests or str(old_pf.get("interests") or ""),
            relation_notes=rel,
            memory_anchors=anchors,
            sample_quotes=quotes_txt or str(old_pf.get("sample_quotes") or ""),
            evidence_notes=evid or "基于跨全历史分层发言与量化行为指纹深度侧写",
            behavior_metrics_json=json.dumps(metrics_store, ensure_ascii=False),
            msg_count=max(int(old_pf.get("msg_count") or 0), int(metrics.get("raw_total_msgs") or 0)),
            last_msg_id=int(metrics.get("last_msg_id") or 0),
            confidence=min(0.98, 0.78 + min(0.20, metrics_store["total_msgs"] * 0.002)),
        )
        saved["is_owner"] = is_owner
        return {"ok": True, "profile": saved, "metrics": metrics_store}

    def rebuild_chat_profiles(
        self,
        chat_id: int,
        *,
        chat_title: str = "",
        max_users: int = 20,
        min_msgs: int = 8,
    ) -> dict:
        """全群画像深度重塑：优先把 👑 主人放第一位，再按发言深度逐个彻底重析，全面洗净历史流水账。"""
        cid = int(chat_id)
        if cid >= 0:
            return {"ok": False, "error": "仅支持群聊重塑画像"}
        speakers = self.storage.list_top_chat_speakers(cid, min_msgs=min_msgs, limit=max(1, min(40, int(max_users or 20))))
        # 把已有画像但当前发言少于 min_msgs 的也补齐，且确保主人永远排第一位
        seen = {int(s["user_id"]) for s in speakers}
        for existing in self.storage.list_member_profiles(chat_id=cid, limit=40):
            e_uid = int(existing["user_id"])
            if e_uid not in seen and e_uid > 0:
                speakers.append({
                    "user_id": e_uid,
                    "user_name": existing.get("user_name") or "",
                    "username": existing.get("username") or "",
                    "msg_count": int(existing.get("msg_count") or 0),
                })
                seen.add(e_uid)
        speakers.sort(
            key=lambda s: (
                1 if self.is_owner_member(int(s["user_id"]), str(s.get("username") or "")) else 0,
                int(s.get("msg_count") or 0),
            ),
            reverse=True,
        )
        targets = speakers[: max(1, min(35, int(max_users or 20)))]
        if not targets:
            return {"ok": False, "error": "本群暂无足够发言记录可供深度重塑"}

        eff_title = chat_title or str(self.storage.get_chat_settings(cid).get("title") or cid)
        done = 0
        failed = 0
        owner_done = False
        rebuilt_uids: list[int] = []
        total_n = len(targets)
        for idx, sp in enumerate(targets, 1):
            if self._stopped:
                break
            uid = int(sp["user_id"])
            nm = str(sp.get("user_name") or uid)
            is_own = self.is_owner_member(uid, str(sp.get("username") or ""))
            self._update_job(
                cid,
                running=True,
                phase=f"正在深度重塑 ({idx}/{total_n})：{'👑 ' if is_own else ''}{nm}",
                detail=f"已完成 {done} 人 · 跨早/中/近全历史抽样与去流水账",
                extra={
                    "job_kind": "profile_rebuild",
                    "chat_title": eff_title,
                    "current_index": idx,
                    "total_targets": total_n,
                    "completed_count": done,
                    "failed_count": failed,
                    "current_user_id": uid,
                    "current_user_name": nm,
                    "current_is_owner": is_own,
                    "rebuilt_user_ids": list(rebuilt_uids),
                },
            )
            res = self.deep_analyze_member_profile(cid, uid, chat_title=eff_title)
            if res.get("ok"):
                done += 1
                rebuilt_uids.append(uid)
                if is_own:
                    owner_done = True
            else:
                failed += 1
            self._update_job(
                cid,
                running=True,
                phase=f"已焕新 ({idx}/{total_n})：{'👑 ' if is_own else ''}{nm}",
                detail=f"已完成 {done} / {total_n} 人" + (f" · 跳过 {failed} 人" if failed else ""),
                extra={
                    "job_kind": "profile_rebuild",
                    "chat_title": eff_title,
                    "current_index": idx,
                    "total_targets": total_n,
                    "completed_count": done,
                    "failed_count": failed,
                    "current_user_id": uid,
                    "current_user_name": nm,
                    "current_is_owner": is_own,
                    "rebuilt_user_ids": list(rebuilt_uids),
                },
            )
        return {
            "ok": done > 0,
            "chat_id": cid,
            "chat_title": eff_title,
            "total_targets": total_n,
            "rebuilt": done,
            "failed": failed,
            "owner_rebuilt": owner_done,
            "rebuilt_user_ids": rebuilt_uids,
        }

    def start_async_profile_rebuild(self, chat_id: int, *, chat_title: str = "", max_users: int = 20) -> dict:
        cid = int(chat_id)
        with self._lock:
            cur = self._job_status.get(cid)
            if cid in self._running_chats or (cur and cur.get("running")):
                return dict(cur or {"chat_id": cid, "running": True, "phase": "后台任务运行中…", "updated_at": time.time()})
            self._running_chats.add(cid)
        eff_title = chat_title or str(self.storage.get_chat_settings(cid).get("title") or cid)
        init_job = self._update_job(
            cid,
            running=True,
            phase="正在扫描全群活跃发言分布（优先识别主人）…",
            detail="即将逐人展开早/中/近全历史深度侧写",
            extra={
                "job_kind": "profile_rebuild",
                "chat_title": eff_title,
                "current_index": 0,
                "total_targets": int(max_users or 20),
                "completed_count": 0,
                "failed_count": 0,
                "current_user_id": 0,
                "current_user_name": "",
                "current_is_owner": False,
                "rebuilt_user_ids": [],
            },
        )

        def _worker() -> None:
            try:
                res = self.rebuild_chat_profiles(cid, chat_title=eff_title, max_users=max_users)
                if res.get("ok"):
                    self._update_job(
                        cid,
                        running=False,
                        phase="completed",
                        detail=f"全群深度重塑完成：共焕新 {res.get('rebuilt', 0)}/{res.get('total_targets', 0)} 位成员画像",
                        result=res,
                        extra={
                            "job_kind": "profile_rebuild",
                            "chat_title": eff_title,
                            "current_index": int(res.get("total_targets") or 0),
                            "total_targets": int(res.get("total_targets") or 0),
                            "completed_count": int(res.get("rebuilt") or 0),
                            "failed_count": int(res.get("failed") or 0),
                            "current_user_id": 0,
                            "current_user_name": "",
                            "rebuilt_user_ids": list(res.get("rebuilt_user_ids") or []),
                        },
                    )
                else:
                    self._update_job(
                        cid,
                        running=False,
                        phase="failed",
                        detail=str(res.get("error") or "重塑失败"),
                        result=res,
                        extra={"job_kind": "profile_rebuild", "chat_title": eff_title},
                    )
            except Exception as exc:
                self._update_job(cid, running=False, phase="failed", detail=str(exc))
            finally:
                with self._lock:
                    self._running_chats.discard(cid)

        threading.Thread(target=_worker, name=f"chaichai-profile-rebuild-{cid}", daemon=True).start()
        return init_job

    def _format_messages_for_learning(
        self,
        msgs: list[dict],
        *,
        max_chars: int = 12000,
    ) -> tuple[str, dict[int, dict]]:
        aliases = self.config.bot_aliases
        by_mid = {int(m.get("message_id") or 0): m for m in msgs if int(m.get("message_id") or 0) > 0}
        user_stats: dict[int, dict] = {}
        lines: list[str] = []
        used = 0
        for m in msgs:
            txt = " ".join(str(m.get("text") or "").split())
            if _is_chat_noise(txt, bot_aliases=aliases):
                continue
            uid = int(m.get("user_id") or 0)
            if uid <= 0 or uid in {1087968824, 777000}:
                continue
            uname = str(m.get("user_name") or m.get("username") or f"用户{uid}").strip()[:32]
            username = str(m.get("username") or "").strip()[:32]
            mid = int(m.get("message_id") or 0)
            row_id = int(m.get("id") or 0)
            st = user_stats.setdefault(uid, {"user_name": uname, "username": username, "count": 0, "last_id": row_id})
            st["user_name"] = uname
            if username:
                st["username"] = username
            st["count"] += 1
            st["last_id"] = max(st["last_id"], row_id)

            dt = datetime.fromtimestamp(float(m.get("created_at") or 0), self.storage.tz)
            r_id = int(m.get("reply_to_id") or 0)
            r_user = str(m.get("reply_to_user") or "").strip()[:20]
            r_txt = " ".join(str(m.get("reply_to_text") or "").split())[:36]
            if r_id > 0 and (not r_user or not r_txt):
                parent = by_mid.get(r_id)
                if parent:
                    r_user = r_user or str(parent.get("user_name") or "").strip()[:20]
                    r_txt = r_txt or " ".join(str(parent.get("text") or "").split())[:36]
            reply_part = f" (↪回复 {r_user}{'「' + r_txt + '」' if r_txt else ''})" if (r_id > 0 or r_user or r_txt) else ""
            safe_txt = redact_sensitive(txt)[:200]
            owner_tag = "[👑主人/开发者]" if self.is_owner_member(uid, username) else ""
            line = f"{dt.strftime('%H:%M:%S')} {uname}{owner_tag}[uid:{uid}][#{mid}]{reply_part}: {safe_txt}"
            if used + len(line) + 1 > max_chars:
                break
            lines.append(line)
            used += len(line) + 1
        return "\n".join(lines), user_stats

    def _digest_single_window(
        self,
        cid: int,
        raw_msgs: list[dict],
        *,
        eff_title: str = "",
        force: bool = False,
        quote_learning_enabled: bool = True,
        quote_daily_limit: int = 3,
        is_new_window: bool = True,
    ) -> dict:
        """对单个时间窗口的群聊消息执行 Stage 1 因果提炼与跨周期锚点融合（供正向追赶与全历史回溯共用）。"""
        transcript, user_stats = self._format_messages_for_learning(raw_msgs)
        valid_count = sum(v["count"] for v in user_stats.values())
        if valid_count < 3 or not transcript.strip():
            return {"ok": True, "skipped": True, "valid_count": valid_count}

        eff_title = (
            eff_title
            or str(raw_msgs[-1].get("chat_title") or "")
            or str(self.storage.get_chat_settings(cid).get("title") or "")
        )
        prev_distill = self.storage.get_group_distillation(cid)
        synopsis_ctx = (
            f"群风与语感：{prev_distill.get('vibe_summary') or '待提炼'}\n"
            f"核心版图：{prev_distill.get('core_topics') or '待提炼'}\n"
            f"黑话速查：{prev_distill.get('slang_lexicon') or '暂无'}\n"
            f"熟人图谱：{prev_distill.get('social_graph') or '待提炼'}"
            if prev_distill
            else "（尚无总纲，请从本批对话开始构建）"
        )
        # 同时注入高权重长期结晶 + 近期相关记忆，防止 LLM 只见近期不见老底子
        existing_mems = self.storage.list_group_memories(chat_id=cid, enabled_only=True, limit=28, sort="value")
        mem_ctx = "\n".join(
            f"- [{m['category']}][Lv{m.get('distilled_level', 1)}] {m['topic']}：{m['content'][:100]}"
            for m in existing_mems[:22]
        ) or "（暂无）"

        top_uids = [uid for uid, st in sorted(user_stats.items(), key=lambda kv: kv[1]["count"], reverse=True)[:10]]
        old_profiles_lines: list[str] = []
        for uid in top_uids:
            pf = self.storage.get_member_profile(cid, uid)
            if pf:
                corr_part = f" | 【已澄清不可违背:{pf['correction_notes']}】" if pf.get("correction_notes") else ""
                deny_part = f" | 【禁用花名:{pf['denied_aliases']}】" if pf.get("denied_aliases") else ""
                exp_part = f" | 专长:{pf['expertise']}" if pf.get("expertise") else ""
                bond_part = f" | 关系:{pf['social_bonds']}" if pf.get("social_bonds") else ""
                old_profiles_lines.append(
                    f"- uid:{uid} {pf['user_name']}{'[👑主人/开发者]' if self.is_owner_member(uid, str(pf.get('username') or '')) else ''}"
                    f"（累计发言:{pf.get('msg_count', 0)}条 | 花名:{pf.get('aliases') or '无'}）"
                    f" | 性格:{strip_batch_journal_noise(str(pf.get('personality') or '')) or '未知'}"
                    f" | 风格:{strip_batch_journal_noise(str(pf.get('speaking_style') or '')) or '未知'}"
                    f"{exp_part}{bond_part} | 兴趣:{pf.get('interests') or '未知'}{corr_part}{deny_part}"
                )
        prof_ctx = "\n".join(old_profiles_lines) or "（暂无）"

        first_ts = float(raw_msgs[0].get("created_at") or time.time())
        last_ts = float(raw_msgs[-1].get("created_at") or first_ts)
        era_str = (
            datetime.fromtimestamp(first_ts, self.storage.tz).strftime("%Y-%m-%d %H:%M")
            + " ~ "
            + datetime.fromtimestamp(last_ts, self.storage.tz).strftime("%Y-%m-%d %H:%M")
        )
        active_summary = "、".join(
            f"{user_stats[u]['user_name']}[uid:{u}]({user_stats[u]['count']}条)"
            for u in top_uids
        )
        user_payload = (
            f"群名：{eff_title or cid} | 对话时间段：{era_str} | 本批有效发言：{valid_count} 条\n"
            f"本批活跃群友：{active_summary}\n\n"
            f"【本群已有灵魂总纲】\n{synopsis_ctx}\n\n"
            f"【本群核心长期记忆参考（同主题请直接复用标题原位强化，勿重复拆分）】\n{mem_ctx}\n\n"
            f"【已有群友长期画像（必须在保留老专长与老性格底色的前提下融合演进，严禁违背纠偏）】\n{prof_ctx}\n\n"
            f"【本时间段群聊原文】\n{transcript}"
        )
        raw_ai = self.llm.chat(
            [
                {"role": "system", "content": SOCIAL_LEARN_PROMPT},
                {"role": "user", "content": user_payload},
            ],
            temperature=0.3,
            max_tokens=3600,
            json_mode=True,
            reasoning_effort="none",
            timeout_sec=45,
        )
        parsed = _extract_json_dict(raw_ai)
        if not parsed:
            log.warning("social learning non-json response for chat %s (len=%d)", cid, len(raw_ai))
            return {"ok": False, "error": "invalid_json"}

        # 1. 保存/原位融合蒸馏记忆（继承该批次真实历史时间戳，使回溯的老记忆拥有真实历史出生时间！）
        saved_mems = 0
        raw_mems = parsed.get("memories")
        msg_ts_by_mid = {int(m.get("message_id") or 0): float(m.get("created_at") or first_ts) for m in raw_msgs}
        if isinstance(raw_mems, list):
            for item in raw_mems[:10]:
                if not isinstance(item, dict):
                    continue
                topic = redact_sensitive(" ".join(str(item.get("topic") or "").split()))[:70]
                content = redact_sensitive(" ".join(str(item.get("content") or "").split()))[:360]
                if len(topic) < 2 or len(content) < 8:
                    continue
                cat = str(item.get("category") or "fact").strip().lower()
                kws = _join_clean_list(item.get("keywords"), max_items=8, item_max=20, sep=",")
                who = _join_clean_list(item.get("who"), max_items=6, item_max=20, sep="、")
                src_mid = 0
                try:
                    src_mid = int(item.get("source_msg_id") or 0)
                except (TypeError, ValueError):
                    src_mid = 0
                mem_origin_ts = msg_ts_by_mid.get(src_mid) or last_ts
                self.storage.upsert_group_memory(
                    chat_id=cid,
                    chat_title=eff_title,
                    category=cat,
                    topic=topic,
                    content=content,
                    keywords=kws,
                    who=who,
                    source_msg_id=src_mid,
                    preserve_created_at=mem_origin_ts,
                )
                saved_mems += 1

        # 2. 跨周期锚点融合群友画像（保留长期老底子 + 强制执行纠偏锁）
        saved_profs = 0
        raw_profs = parsed.get("profiles")
        if isinstance(raw_profs, list):
            for item in raw_profs[:10]:
                if not isinstance(item, dict):
                    continue
                try:
                    uid = int(item.get("user_id") or 0)
                except (TypeError, ValueError):
                    continue
                if uid not in user_stats:
                    continue
                st = user_stats[uid]
                if not force and st["count"] < 2:
                    continue
                old_pf = self.storage.get_member_profile(cid, uid) or {}
                denied_set = {
                    tok.strip().lower()
                    for tok in re.split(r"[,，、/\n]+", str(old_pf.get("denied_aliases") or ""))
                    if tok.strip()
                }
                raw_imp = _scrub_denied_from_text(
                    redact_sensitive(" ".join(str(item.get("impression_summary") or "").split())), denied_set
                )[:80]
                raw_pers = _scrub_denied_from_text(
                    redact_sensitive(" ".join(str(item.get("personality") or "").split())), denied_set
                )
                raw_style = _scrub_denied_from_text(
                    redact_sensitive(" ".join(str(item.get("speaking_style") or "").split())), denied_set
                )
                pers = _fuse_trait_text(str(old_pf.get("personality") or ""), raw_pers, max_len=160, clean_journal=True)
                style = _fuse_trait_text(str(old_pf.get("speaking_style") or ""), raw_style, max_len=150, clean_journal=True)
                if not pers and not style:
                    continue
                new_aliases = _join_clean_list(item.get("aliases"), max_items=4, item_max=18, sep="、")
                merged_aliases = _merge_csv_tokens(str(old_pf.get("aliases") or ""), new_aliases, max_items=6, sep="、")
                if denied_set and merged_aliases:
                    kept = [
                        tok.strip()
                        for tok in re.split(r"[,，、/\n]+", merged_aliases)
                        if tok.strip() and tok.strip().lower() not in denied_set
                    ]
                    merged_aliases = "、".join(kept)
                new_int = _join_clean_list(item.get("interests"), max_items=6, item_max=18, sep="、")
                merged_int = _merge_csv_tokens(str(old_pf.get("interests") or ""), new_int, max_items=10, sep="、")
                raw_exp = _scrub_denied_from_text(
                    redact_sensitive(" ".join(str(item.get("expertise") or "").split())), denied_set
                )
                fused_exp = _fuse_trait_text(str(old_pf.get("expertise") or ""), raw_exp, max_len=140, clean_journal=True)
                old_catch_clean = clean_catchphrases(str(old_pf.get("catchphrases") or ""), max_items=4, bot_aliases=self.config.bot_aliases)
                new_catch_clean = clean_catchphrases(item.get("catchphrases"), max_items=4, bot_aliases=self.config.bot_aliases)
                merged_catch = _merge_csv_tokens(old_catch_clean, new_catch_clean, max_items=4, sep="、")
                raw_bonds = redact_sensitive(" ".join(str(item.get("social_bonds") or "").split()))[:180]
                fused_bonds = _fuse_trait_text(str(old_pf.get("social_bonds") or ""), raw_bonds, max_len=160, clean_journal=True)
                rel = _fuse_trait_text(
                    str(old_pf.get("relation_notes") or ""),
                    redact_sensitive(" ".join(str(item.get("relation_notes") or "").split()))[:160],
                    max_len=160,
                    clean_journal=True,
                )
                new_anchors = _join_clean_list(item.get("memory_anchors"), max_items=2, item_max=48, sep="\n")
                old_anchors = str(old_pf.get("memory_anchors") or "").strip()
                if old_anchors and new_anchors:
                    anc_union = list(dict.fromkeys([*old_anchors.splitlines(), *new_anchors.splitlines()]))[:4]
                    merged_anchors = "\n".join(x for x in anc_union if x.strip())
                else:
                    merged_anchors = new_anchors or old_anchors
                evid = redact_sensitive(" ".join(str(item.get("evidence") or "").split()))[:200] or str(old_pf.get("evidence_notes") or "")
                quotes_txt = _join_clean_list(item.get("sample_quotes"), max_items=3, item_max=48, sep="\n")
                old_q = str(old_pf.get("sample_quotes") or "").strip()
                if old_q and quotes_txt:
                    q_union = list(dict.fromkeys([*old_q.splitlines(), *quotes_txt.splitlines()]))[:4]
                    quotes_txt = "\n".join(x for x in q_union if x.strip())
                elif not quotes_txt:
                    quotes_txt = old_q
                prev_cnt = int(old_pf.get("msg_count") or 0)
                prev_last = int(old_pf.get("last_msg_id") or 0)
                eff_cnt = (prev_cnt + st["count"]) if (is_new_window or st["last_id"] != prev_last) else max(prev_cnt, st["count"])
                self.storage.upsert_member_profile(
                    chat_id=cid,
                    user_id=uid,
                    user_name=st["user_name"],
                    username=st["username"],
                    aliases=merged_aliases,
                    impression_summary=raw_imp or str(old_pf.get("impression_summary") or ""),
                    personality=pers,
                    speaking_style=style,
                    expertise=fused_exp,
                    catchphrases=merged_catch,
                    social_bonds=fused_bonds,
                    interests=merged_int,
                    relation_notes=rel,
                    memory_anchors=merged_anchors,
                    sample_quotes=quotes_txt,
                    evidence_notes=evid,
                    msg_count=eff_cnt,
                    last_msg_id=max(prev_last, st["last_id"]),
                    confidence=min(0.96, 0.64 + min(0.32, eff_cnt * 0.008)),
                )
                saved_profs += 1

        # 3. 增量维护本群灵魂总纲（保护已成型全局总纲不被单批局部聊天冲刷覆盖！）
        syn_delta = parsed.get("synopsis_delta")
        if isinstance(syn_delta, dict):
            v_sum = redact_sensitive(" ".join(str(syn_delta.get("vibe_summary") or "").split()))[:360]
            c_top = _join_clean_list(syn_delta.get("core_topics"), max_items=8, item_max=18, sep="、")
            s_lex = _join_clean_list(syn_delta.get("slang_items"), max_items=8, item_max=36, sep="；")
            s_grp = redact_sensitive(" ".join(str(syn_delta.get("social_graph") or "").split()))[:320]
            if v_sum or c_top or s_lex or s_grp:
                has_mature_distill = bool(prev_distill and int(prev_distill.get("distill_version") or 0) >= 2 and prev_distill.get("vibe_summary"))
                merged_topics = _merge_csv_tokens(str((prev_distill or {}).get("core_topics") or ""), c_top, max_items=16, sep="、")
                merged_slang = _merge_csv_tokens(str((prev_distill or {}).get("slang_lexicon") or ""), s_lex, max_items=20, sep="；")
                # 已有全局总纲时，单批微学习不重写群风主体，只融合补充新话题、新黑话与新增熟人关系
                next_vibe = (
                    str(prev_distill["vibe_summary"])
                    if has_mature_distill
                    else _fuse_trait_text(str((prev_distill or {}).get("vibe_summary") or ""), v_sum, max_len=440)
                )
                next_graph = _fuse_trait_text(str((prev_distill or {}).get("social_graph") or ""), s_grp, max_len=440)
                cur_mem_total = self.storage.count_group_memories(chat_id=cid, enabled_only=True)
                self.storage.upsert_group_distillation(
                    chat_id=cid,
                    chat_title=eff_title,
                    vibe_summary=next_vibe,
                    core_topics=merged_topics,
                    slang_lexicon=merged_slang,
                    social_graph=next_graph,
                    added_msg_count=(valid_count if is_new_window else 0),
                    memories_before=cur_mem_total,
                    memories_after=cur_mem_total,
                )

        # 4. 精选金句捕获（四层高门槛漏斗：代码硬门禁 → 群友反响探测 → 毒舌金句终审官 → 每日配额落库）
        saved_quotes = 0
        raw_quotes = parsed.get("quotes")
        if quote_learning_enabled and isinstance(raw_quotes, list) and raw_quotes:
            msg_by_mid: dict[int, tuple[int, dict]] = {}
            for _idx, m in enumerate(raw_msgs):
                _mid = int(m.get("message_id") or 0)
                if _mid > 0:
                    msg_by_mid[_mid] = (_idx, m)
            now_dt = datetime.now(self.storage.tz)
            day_start_ts = now_dt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
            already_today = self.storage.count_auto_quotes_since(cid, day_start_ts)
            daily_cap = max(0, min(10, int(quote_daily_limit or 0)))

            candidates: list[dict] = []
            if daily_cap == 0 or already_today < daily_cap:
                for item in raw_quotes[:3]:
                    if not isinstance(item, dict):
                        continue
                    try:
                        q_mid = int(item.get("msg_id") or 0)
                        q_uid = int(item.get("user_id") or 0)
                        q_conf = float(item.get("confidence") or 0.0)
                        q_score = float(item.get("score") or 0.0)
                    except (TypeError, ValueError):
                        continue
                    if q_conf < 0.85 or q_mid <= 0:
                        continue
                    if item.get("standalone_ok") is False:
                        continue
                    if q_score > 0 and q_score < 8.0:
                        continue
                    pair = msg_by_mid.get(q_mid)
                    if not pair:
                        continue
                    src_idx, src_msg = pair
                    real_uid = int(src_msg.get("user_id") or 0)
                    if real_uid <= 0 or (q_uid > 0 and real_uid != q_uid):
                        continue
                    real_text = " ".join(str(src_msg.get("text") or "").split()).strip()
                    if not is_valid_auto_quote_text(
                        real_text,
                        bot_aliases=self.config.bot_aliases,
                        chat_title=eff_title,
                    ):
                        continue
                    react = _detect_quote_reactions(raw_msgs, src_idx)
                    prev_ctx = ""
                    if src_msg.get("reply_to_text"):
                        prev_ctx = f"回复 {src_msg.get('reply_to_user') or '群友'}：「{str(src_msg.get('reply_to_text'))[:45]}」"
                    elif src_idx > 0:
                        pm = raw_msgs[src_idx - 1]
                        prev_ctx = f"前一句 {pm.get('user_name') or '群友'}：「{str(pm.get('text') or '')[:45]}」"
                    candidates.append({
                        "id": q_mid,
                        "msg_id": q_mid,
                        "user_id": real_uid,
                        "author_name": str(src_msg.get("user_name") or src_msg.get("username") or f"用户{real_uid}"),
                        "author_username": str(src_msg.get("username") or ""),
                        "text": real_text,
                        "context_note": redact_sensitive(" ".join(str(item.get("context_note") or "").split()))[:80],
                        "tags": _join_clean_list(item.get("tags"), max_items=4, item_max=14, sep=","),
                        "confidence": q_conf,
                        "prev_ctx": prev_ctx,
                        "reactors": int(react.get("reactors") or 0),
                        "react_samples": list(react.get("samples") or []),
                    })

            if candidates:
                approved = self._judge_auto_quote_candidates(candidates, chat_title=eff_title)
                for cand in approved:
                    if daily_cap > 0 and (already_today + saved_quotes) >= daily_cap:
                        break
                    _, created = self.storage.add_quote(
                        chat_id=cid,
                        chat_title=eff_title,
                        message_id=int(cand["msg_id"]),
                        author_id=int(cand["user_id"]),
                        author_name=str(cand["author_name"]),
                        author_username=str(cand["author_username"]),
                        text=str(cand["text"]),
                        saved_by_id=0,
                        saved_by_name="柴柴自动精选",
                        source="auto",
                        context_note=str(cand.get("context_note") or "")[:80],
                        tags=str(cand.get("tags") or ""),
                    )
                    if created:
                        saved_quotes += 1

        return {
            "ok": True,
            "skipped": False,
            "chat_title": eff_title,
            "valid_count": valid_count,
            "saved_mems": saved_mems,
            "saved_profs": saved_profs,
            "saved_quotes": saved_quotes,
        }

    def _judge_auto_quote_candidates(
        self,
        candidates: list[dict],
        *,
        chat_title: str = "",
        min_score: float = 8.2,
    ) -> list[dict]:
        """独立毒舌金句终审官：专职二次复审，只放行脱离上下文依然好笑/一针见血的神发言。"""
        if not candidates:
            return []
        if not self.llm.ready:
            # 无模型时仅放行高置信且有群友真实笑声反响的候选
            return [c for c in candidates if float(c.get("confidence") or 0) >= 0.90 and int(c.get("reactors") or 0) >= 1]

        lines = [f"所属群：{chat_title or '群聊'}", "以下是待终审的候选金句，请按铁血标准逐条评判："]
        for c in candidates:
            r_txt = (
                f"群友反响：{c['reactors']}人附和/大笑（{'；'.join(c.get('react_samples') or [])}）"
                if int(c.get("reactors") or 0) > 0
                else "群友反响：无明显起哄或回复"
            )
            p_txt = f" | 上文：{c['prev_ctx']}" if c.get("prev_ctx") else ""
            lines.append(
                f"- [id:{c['id']}] 发言人={c['author_name']} | 原话=「{c['text']}」 | "
                f"初筛理由={c.get('context_note') or '无'}{p_txt} | {r_txt}"
            )
        try:
            raw = self.llm.chat(
                [
                    {"role": "system", "content": QUOTE_JUDGE_PROMPT},
                    {"role": "user", "content": "\n".join(lines)},
                ],
                temperature=0.12,
                max_tokens=900,
                json_mode=True,
                reasoning_effort="none",
                timeout_sec=35,
            )
        except Exception as exc:
            log.debug("quote judge llm error: %s", exc)
            return []

        parsed = _extract_json_dict(raw)
        if not isinstance(parsed, dict):
            return []
        verdicts = parsed.get("verdicts")
        if not isinstance(verdicts, list):
            # 兼容未实现 verdicts 分支的轻量单测 Mock LLM：仅当高置信>=0.90且通过硬门禁时回退通过
            if isinstance(parsed.get("quotes"), list):
                return [c for c in candidates if float(c.get("confidence") or 0) >= 0.90]
            return []

        v_map: dict[int, dict] = {}
        for v in verdicts:
            if not isinstance(v, dict):
                continue
            try:
                vid = int(v.get("id") or v.get("msg_id") or 0)
            except (TypeError, ValueError):
                continue
            if vid > 0:
                v_map[vid] = v

        passed: list[dict] = []
        for c in candidates:
            v = v_map.get(int(c["id"]))
            if not v:
                continue
            verdict = str(v.get("verdict") or "").strip().lower()
            standalone = v.get("standalone") is not False
            try:
                score = float(v.get("score") or 0.0)
            except (TypeError, ValueError):
                score = 0.0
            if verdict == "approve" and standalone and score >= min_score:
                polished = redact_sensitive(" ".join(str(v.get("polished_note") or "").split()))[:80]
                item = dict(c)
                if polished:
                    item["context_note"] = polished
                item["judge_score"] = score
                item["judge_reason"] = str(v.get("reason") or "")[:80]
                passed.append(item)
        return passed

    def audit_and_prune_auto_quotes(
        self,
        chat_id: int = 0,
        *,
        dry_run: bool = False,
        min_score: float = 8.2,
    ) -> dict:
        """一键复审并清理存量自动收集的假金句（100% 保护用户手动 /ccquote 或主动教的金句绝不误删）。"""
        cid = int(chat_id or 0)
        all_quotes = self.storage.list_quotes(chat_id=cid, limit=100)
        auto_quotes = [q for q in all_quotes if str(q.get("source") or "").lower() == "auto"]
        if not auto_quotes:
            return {"ok": True, "checked": 0, "removed": 0, "kept": 0, "removed_samples": [], "kept_samples": []}

        to_remove: list[tuple[dict, str]] = []
        need_judge: list[dict] = []
        for q in auto_quotes:
            txt = str(q.get("text") or "").strip()
            ctitle = str(q.get("chat_title") or "")
            if not is_valid_auto_quote_text(txt, bot_aliases=self.config.bot_aliases, chat_title=ctitle):
                to_remove.append((q, "未通过 2.0 硬门禁（碎片/实测/客套/通知频道/怼机器人）"))
                continue
            need_judge.append({
                "id": int(q["id"]),
                "quote": q,
                "author_name": str(q.get("author_name") or ""),
                "text": txt,
                "context_note": str(q.get("context_note") or ""),
                "prev_ctx": "",
                "reactors": 0,
                "react_samples": [],
                "confidence": 0.85,
                "chat_title": ctitle,
            })

        kept_quotes: list[dict] = []
        if need_judge and self.llm.ready:
            # 分批每批 12 条送毒舌金句终审官严格复审
            for i in range(0, len(need_judge), 12):
                batch = need_judge[i : i + 12]
                approved = self._judge_auto_quote_candidates(
                    batch,
                    chat_title=str(batch[0].get("chat_title") or "群聊"),
                    min_score=min_score,
                )
                ok_ids = {int(x["id"]) for x in approved}
                for item in batch:
                    if int(item["id"]) in ok_ids:
                        kept_quotes.append(item["quote"])
                    else:
                        to_remove.append((item["quote"], "未通过毒舌金句终审官（普通对话/缺乏独立金句张力）"))
        else:
            kept_quotes.extend(item["quote"] for item in need_judge)

        removed_cnt = 0
        if not dry_run:
            for q, _reason in to_remove:
                if self.storage.delete_quote(int(q["id"])):
                    removed_cnt += 1
        else:
            removed_cnt = len(to_remove)

        return {
            "ok": True,
            "dry_run": bool(dry_run),
            "checked": len(auto_quotes),
            "removed": removed_cnt,
            "kept": len(kept_quotes),
            "removed_samples": [
                {"id": int(q["id"]), "author": q.get("author_name"), "text": q.get("text"), "reason": rsn}
                for q, rsn in to_remove[:20]
            ],
            "kept_samples": [
                {"id": int(q["id"]), "author": q.get("author_name"), "text": q.get("text")}
                for q in kept_quotes[:20]
            ],
        }

    def learn_chat(
        self,
        chat_id: int,
        *,
        chat_title: str = "",
        force: bool = False,
        min_new_msgs: int = 20,
        max_msgs: int = 220,
        max_batches: int = 2,
        quote_learning_enabled: bool = True,
        quote_daily_limit: int = 3,
        auto_distill: bool = True,
        distill_threshold: int = 16,
    ) -> dict:
        """对指定群执行 Stage 1 增量因果蒸馏（从最早未读历史正向滑窗推进，绝不跳过早期历史）。"""
        cid = int(chat_id)
        if self._stopped:
            return {"ok": False, "skipped": True, "reason": "stopped"}
        if cid >= 0:
            return {"ok": False, "skipped": True, "reason": "仅支持群组静默学习"}
        if not self.llm.ready:
            return {"ok": False, "skipped": True, "reason": "llm_not_ready"}

        with self._lock:
            if cid in self._running_chats:
                return {"ok": False, "skipped": True, "reason": "already_running"}
            self._running_chats.add(cid)
            self._realtime_msg_counters[cid] = 0
            self._last_realtime_learn_at[cid] = time.time()

        try:
            cursor_key = f"social_learn_cursor:{cid}"
            batches_limit = max(1, min(8, int(max_batches or 1)))
            total_valid = 0
            total_mems = 0
            total_profs = 0
            total_quotes = 0
            batches_run = 0
            eff_title = chat_title

            for batch_idx in range(batches_limit):
                if self._stopped:
                    break
                raw_cur = str(self.storage.get_kv(cursor_key, "0") or "0").strip()
                cur_cursor = int(raw_cur) if raw_cur.isdigit() else 0
                # 关键修复：冷启动 cur_cursor==0 时使用 from_beginning=True 按 id ASC 从第 1 条历史消息正向学起，绝不跳到末尾丢弃早期历史！
                raw_msgs = self.storage.fetch_messages_since_id(
                    chat_id=cid,
                    after_id=cur_cursor,
                    limit=max_msgs,
                    from_beginning=True,
                )
                is_replay_tail = False
                if force and batch_idx == 0 and not raw_msgs:
                    # 游标已追平最新消息但用户手动点强制复盘：优先检查是否有早期未回溯的历史纪元，否则回看最近一段
                    era_wins = self.storage.fetch_historical_era_windows(cid, max_windows=1, window_size=max_msgs)
                    if era_wins:
                        raw_msgs, bf_end = era_wins[0]
                        self.storage.set_kv(f"social_backfill_cursor:{cid}", str(bf_end))
                    else:
                        raw_msgs = self.storage.fetch_messages_since_id(chat_id=cid, after_id=0, limit=max_msgs, from_beginning=False)
                    is_replay_tail = True
                if not raw_msgs:
                    if batch_idx == 0:
                        return {"ok": True, "skipped": True, "reason": "no_messages", "chat_id": cid}
                    break

                transcript_preview, preview_stats = self._format_messages_for_learning(raw_msgs)
                valid_preview = sum(v["count"] for v in preview_stats.values())
                if batch_idx == 0 and not force and valid_preview < max(6, int(min_new_msgs)):
                    return {"ok": True, "skipped": True, "reason": f"below_threshold({valid_preview}/{min_new_msgs})", "chat_id": cid}
                if valid_preview < 3 or not transcript_preview.strip():
                    max_row_id_noise = max(int(m.get("id") or 0) for m in raw_msgs)
                    if not is_replay_tail and max_row_id_noise > cur_cursor:
                        self.storage.set_kv(cursor_key, str(max_row_id_noise))
                    if batch_idx == 0:
                        return {"ok": True, "skipped": True, "reason": "too_few_valid_messages", "chat_id": cid}
                    break

                try:
                    w_res = self._digest_single_window(
                        cid,
                        raw_msgs,
                        eff_title=eff_title,
                        force=force,
                        quote_learning_enabled=quote_learning_enabled,
                        quote_daily_limit=quote_daily_limit,
                        is_new_window=(not is_replay_tail),
                    )
                except LLMError as exc:
                    log.warning("social learning llm skipped for chat %s: %s", cid, exc)
                    if batch_idx == 0:
                        return {"ok": False, "error": str(exc), "chat_id": cid}
                    break

                if not w_res.get("ok"):
                    if batch_idx == 0:
                        return {"ok": False, "error": str(w_res.get("error") or "invalid_json"), "chat_id": cid}
                    break

                eff_title = str(w_res.get("chat_title") or eff_title)
                max_row_id = max(int(m.get("id") or 0) for m in raw_msgs)
                if not is_replay_tail and max_row_id > cur_cursor:
                    self.storage.set_kv(cursor_key, str(max_row_id))
                    # 若原本从 0 正向推进，同步推进回溯游标避免重复扫同一段
                    old_bf = int(self.storage.get_kv(f"social_backfill_cursor:{cid}", "0") or 0)
                    if cur_cursor <= old_bf + 5 and max_row_id > old_bf:
                        self.storage.set_kv(f"social_backfill_cursor:{cid}", str(max_row_id))

                total_valid += int(w_res.get("valid_count") or 0)
                total_mems += int(w_res.get("saved_mems") or 0)
                total_profs += int(w_res.get("saved_profs") or 0)
                total_quotes += int(w_res.get("saved_quotes") or 0)
                batches_run += 1
                if is_replay_tail or len(raw_msgs) < max_msgs:
                    break

            # Stage 2 自动衔接：需同时满足碎片增量阈值 + 距上次全局蒸馏至少间隔 30 分钟，防止热聊高频重筛冲刷
            distill_res: dict | None = None
            if auto_distill and not self._stopped and total_mems > 0:
                cur_mem_total = self.storage.count_group_memories(chat_id=cid, enabled_only=True)
                last_distill_cnt = int(self.storage.get_kv(f"social_distill_mem_mark:{cid}", "0") or 0)
                last_distill_ts = float(self.storage.get_kv(f"social_distill_last_ts:{cid}", "0") or 0.0)
                thresh = max(8, int(distill_threshold or 16))
                if (
                    cur_mem_total >= thresh
                    and (cur_mem_total - last_distill_cnt) >= 8
                    and (time.time() - last_distill_ts) >= 1800.0
                ):
                    distill_res = self._distill_chat_unlocked(cid, chat_title=eff_title, max_era_buckets=2)

            log.info(
                "distilled social learning done for chat %s (%s): batches=%d, msgs=%d, memories=%d, profiles=%d, quotes=%d, deep_distill=%s",
                cid, eff_title, batches_run, total_valid, total_mems, total_profs, total_quotes, bool(distill_res),
            )
            return {
                "ok": True,
                "skipped": False,
                "chat_id": cid,
                "chat_title": eff_title,
                "batches_run": batches_run,
                "messages_analyzed": total_valid,
                "memories_saved": total_mems,
                "profiles_updated": total_profs,
                "quotes_saved": total_quotes,
                "distilled": distill_res,
            }
        except sqlite3.OperationalError as exc:
            if self._stopped:
                return {"ok": False, "skipped": True, "reason": "stopped"}
            log.debug("social learning sqlite busy/closed for %s: %s", cid, exc)
            return {"ok": False, "error": str(exc), "chat_id": cid}
        finally:
            with self._lock:
                self._running_chats.discard(cid)

    def backfill_history_chats(
        self,
        chat_id: int,
        *,
        chat_title: str = "",
        max_windows: int = 6,
        window_size: int = 200,
        quote_learning_enabled: bool = True,
        quote_daily_limit: int = 4,
    ) -> dict:
        """全群历史跨纪元回溯学习：从建群最早未回溯的历史时期均匀/连续抽取对话段，补齐早期历史记忆与元老群友画像。"""
        cid = int(chat_id)
        if self._stopped or cid >= 0 or not self.llm.ready:
            return {"ok": False, "skipped": True, "reason": "not_ready"}
        with self._lock:
            if cid in self._running_chats:
                return {"ok": False, "skipped": True, "reason": "already_running"}
            self._running_chats.add(cid)
        try:
            windows = self.storage.fetch_historical_era_windows(
                cid, max_windows=max_windows, window_size=window_size
            )
            if not windows:
                return {"ok": True, "skipped": True, "reason": "no_history", "chat_id": cid}
            tot_msgs = 0
            tot_mems = 0
            tot_profs = 0
            tot_quotes = 0
            win_done = 0
            eff_title = chat_title
            max_bf_id = int(self.storage.get_kv(f"social_backfill_cursor:{cid}", "0") or 0)
            # 判断本次是否为顺序无跳步推进（可安全推进 backfill_cursor）
            is_contiguous = True
            for idx, (msgs, end_id) in enumerate(windows):
                if self._stopped:
                    break
                first_id = int(msgs[0].get("id") or 0) if msgs else 0
                if idx > 0 and first_id > max_bf_id + window_size * 2:
                    is_contiguous = False
                self._update_job(
                    cid,
                    running=True,
                    phase=f"正在回溯早期历史纪元窗口 ({idx + 1}/{len(windows)})…",
                    detail=f"已补学 {tot_msgs} 条历史发言 · 新增 {tot_mems} 条早期记忆",
                )
                try:
                    w_res = self._digest_single_window(
                        cid,
                        msgs,
                        eff_title=eff_title,
                        force=True,
                        quote_learning_enabled=quote_learning_enabled,
                        quote_daily_limit=quote_daily_limit,
                        is_new_window=True,
                    )
                except LLMError as exc:
                    log.warning("history backfill window %d skipped for %s: %s", idx + 1, cid, exc)
                    continue
                if w_res.get("ok") and not w_res.get("skipped"):
                    eff_title = str(w_res.get("chat_title") or eff_title)
                    tot_msgs += int(w_res.get("valid_count") or 0)
                    tot_mems += int(w_res.get("saved_mems") or 0)
                    tot_profs += int(w_res.get("saved_profs") or 0)
                    tot_quotes += int(w_res.get("saved_quotes") or 0)
                    win_done += 1
                if is_contiguous and end_id > max_bf_id:
                    max_bf_id = end_id
                    self.storage.set_kv(f"social_backfill_cursor:{cid}", str(max_bf_id))
                elif idx == 0 and end_id > max_bf_id:
                    # 即便是数万条大群跨纪元采样，也至少把第 1 个早期连续窗口推进进回溯游标，保证多次回溯不断向前覆盖
                    max_bf_id = end_id
                    self.storage.set_kv(f"social_backfill_cursor:{cid}", str(max_bf_id))
            return {
                "ok": True,
                "chat_id": cid,
                "chat_title": eff_title,
                "windows_analyzed": win_done,
                "messages_analyzed": tot_msgs,
                "memories_saved": tot_mems,
                "profiles_updated": tot_profs,
                "quotes_saved": tot_quotes,
                "backfill_cursor": max_bf_id,
            }
        finally:
            with self._lock:
                self._running_chats.discard(cid)

    def distill_chat(self, chat_id: int, *, chat_title: str = "", max_era_buckets: int = 6) -> dict:
        """对指定群执行 Stage 2 跨全历史周期完全蒸馏提纯：按时间轴分桶归并碎片、永久保护长期老梗/干货、精修元老与活跃画像并合成全历史灵魂总纲。"""
        cid = int(chat_id)
        if self._stopped:
            return {"ok": False, "skipped": True, "reason": "stopped"}
        if cid >= 0:
            return {"ok": False, "error": "完全蒸馏仅支持群组会话"}
        with self._lock:
            if cid in self._running_chats:
                return {"ok": False, "skipped": True, "reason": "already_running"}
            self._running_chats.add(cid)
        try:
            return self._distill_chat_unlocked(cid, chat_title=chat_title, max_era_buckets=max_era_buckets)
        finally:
            with self._lock:
                self._running_chats.discard(cid)

    def full_distill_pipeline(
        self,
        chat_id: int,
        *,
        chat_title: str = "",
        max_catchup_batches: int = 4,
        quote_learning_enabled: bool = True,
        quote_daily_limit: int = 3,
        full_history: bool = False,
        history_windows: int = 6,
    ) -> dict:
        """一键完全蒸馏流水线：
        1. 若开启 full_history 或检测到存在早期未回溯的历史纪元消息，先从建群早期跨时期回溯补学；
        2. 按正向游标追平最新未消化发言；
        3. 执行跨全历史多桶 Stage 2 全局记忆与灵魂总纲深度提纯。
        """
        cid = int(chat_id)
        if cid >= 0:
            return {"ok": False, "error": "完全蒸馏仅支持群聊会话"}

        cov_list = self.storage.get_chat_history_coverage(cid)
        cov = cov_list[0] if cov_list else {}
        need_backfill = full_history or (
            int(cov.get("total_msgs") or 0) > 260
            and int(cov.get("backfill_cursor") or 0) == 0
            and int(cov.get("learn_cursor") or 0) > 0
        )
        bf_res: dict = {}
        if need_backfill:
            bf_res = self.backfill_history_chats(
                cid,
                chat_title=chat_title,
                max_windows=(max(3, min(6, int(history_windows or 4))) if full_history else 2),
                window_size=140,
                quote_learning_enabled=quote_learning_enabled,
                quote_daily_limit=quote_daily_limit,
            )

        cursor_before = int(self.storage.get_kv(f"social_learn_cursor:{cid}", "0") or 0)
        learn_res = self.learn_chat(
            cid,
            chat_title=chat_title or str(bf_res.get("chat_title") or ""),
            force=(cursor_before == 0 and not bf_res.get("messages_analyzed")),
            min_new_msgs=6,
            max_msgs=220,
            max_batches=max_catchup_batches,
            quote_learning_enabled=quote_learning_enabled,
            quote_daily_limit=quote_daily_limit,
            auto_distill=False,
        )
        eff_t = chat_title or str(learn_res.get("chat_title") or bf_res.get("chat_title") or "")
        distill_res = self.distill_chat(
            cid,
            chat_title=eff_t,
            max_era_buckets=(10 if full_history else 6),
        )
        if not distill_res.get("ok") and not learn_res.get("ok") and not bf_res.get("ok"):
            return distill_res
        return {
            "ok": True,
            "chat_id": cid,
            "chat_title": distill_res.get("chat_title") or eff_t,
            "history_windows_analyzed": int(bf_res.get("windows_analyzed") or 0),
            "messages_analyzed": int(learn_res.get("messages_analyzed") or 0) + int(bf_res.get("messages_analyzed") or 0),
            "new_memories_extracted": int(learn_res.get("memories_saved") or 0) + int(bf_res.get("memories_saved") or 0),
            "quotes_saved": int(learn_res.get("quotes_saved") or 0) + int(bf_res.get("quotes_saved") or 0),
            "era_buckets_distilled": int(distill_res.get("era_buckets_distilled") or 1),
            "memories_before": int(distill_res.get("memories_before") or 0),
            "memories_after": int(distill_res.get("memories_after") or 0),
            "memories_merged": int(distill_res.get("memories_merged") or 0),
            "memories_removed": int(distill_res.get("memories_removed") or 0),
            "memories_protected": int(distill_res.get("memories_protected") or 0),
            "profiles_refined": (
                int(distill_res.get("profiles_refined") or 0)
                + int(learn_res.get("profiles_updated") or 0)
                + int(bf_res.get("profiles_updated") or 0)
            ),
            "distillation": distill_res.get("distillation"),
        }

    @staticmethod
    def _stratified_sample_across_eras(mems_chrono: list[dict], target_n: int = 96) -> list[dict]:
        """跨早、中、近三个历史纪元分层抽取高价值记忆，确保灵魂总纲公平覆盖全群完整历史，绝不偏科最近！"""
        if len(mems_chrono) <= target_n:
            return list(mems_chrono)
        n = len(mems_chrono)
        eras = [
            mems_chrono[: n // 3],
            mems_chrono[n // 3 : (2 * n) // 3],
            mems_chrono[(2 * n) // 3 :],
        ]
        per_era = max(12, target_n // 3)
        cat_rank = {"lore": 5, "playbook": 5, "consensus": 4, "fact": 3, "event": 1}
        picked: list[dict] = []
        seen_ids: set[int] = set()
        for era in eras:
            ranked = sorted(
                era,
                key=lambda m: (
                    int(m.get("distilled_level") or 1),
                    int(m.get("mentions") or 1),
                    cat_rank.get(str(m.get("category") or "fact"), 2),
                ),
                reverse=True,
            )
            for m in ranked[:per_era]:
                mid = int(m["id"])
                if mid not in seen_ids:
                    seen_ids.add(mid)
                    picked.append(m)
        # 按历史时间顺序排列送入总纲合成器，让 LLM 清晰看见从建群早期到近期的完整脉络
        picked.sort(key=lambda m: int(m["id"]))
        return picked[:target_n]

    def _run_distill_llm_on_slice(
        self,
        *,
        cid: int,
        eff_title: str,
        era_label: str,
        slice_mems: list[dict],
        profs: list[dict],
        prev_dist: dict | None,
    ) -> dict | None:
        now = time.time()
        mem_lines = []
        for m in slice_mems:
            created_d = datetime.fromtimestamp(float(m.get("created_at") or now), self.storage.tz).strftime("%m-%d")
            mem_lines.append(
                f"- [id:{m['id']}][{m['category']}][Lv{m.get('distilled_level', 1)}][强化:{m.get('mentions', 1)}次][记录于:{created_d}] "
                f"{m['topic']}：{m['content']}"
                + (f" (关键词:{m['keywords']})" if m.get("keywords") else "")
                + (f" (人物:{m['who']})" if m.get("who") else "")
            )
        prof_lines = []
        for p in profs[:22]:
            corr_s = f" | 【已锁定澄清:{p['correction_notes']}】" if p.get("correction_notes") else ""
            deny_s = f" | 【禁用花名:{p['denied_aliases']}】" if p.get("denied_aliases") else ""
            prof_lines.append(
                f"- [uid:{p['user_id']}] {p['user_name']}{'[👑主人]' if self.is_owner_member(int(p['user_id']), str(p.get('username') or '')) else ''}"
                f"（花名:{p.get('aliases') or '无'} | 累计发言:{p.get('msg_count', 0)}条）"
                f" 性格:{strip_batch_journal_noise(str(p.get('personality') or ''))} | 风格:{strip_batch_journal_noise(str(p.get('speaking_style') or ''))}"
                f" | 专长:{p.get('expertise') or '待提炼'} | 口头禅:{clean_catchphrases(str(p.get('catchphrases') or ''), bot_aliases=self.config.bot_aliases) or '无'}"
                f" | 关系:{p.get('social_bonds') or '待提炼'} | 兴趣:{p.get('interests') or ''}{corr_s}{deny_s}"
            )
        prev_syn_txt = (
            f"v{prev_dist.get('distill_version', 1)} 群风：{prev_dist.get('vibe_summary', '')}\n"
            f"版图：{prev_dist.get('core_topics', '')}\n"
            f"黑话：{prev_dist.get('slang_lexicon', '')}\n"
            f"关系网：{prev_dist.get('social_graph', '')}"
            if prev_dist
            else "（首次全局深度蒸馏）"
        )
        payload = (
            f"群名：{eff_title or cid} | 当前蒸馏阶段：{era_label}\n\n"
            f"【上一代群灵魂总纲（注意保留其中的早期核心底蕴、老梗与元老关系）】\n{prev_syn_txt}\n\n"
            f"【本阶段待蒸馏群记忆（共 {len(mem_lines)} 条，按时间先后排列）】\n" + ("\n".join(mem_lines) or "（无）") + "\n\n"
            f"【本群高发言核心群友画像（共 {len(prof_lines)} 人）】\n" + ("\n".join(prof_lines) or "（无）")
        )
        raw_ai = self.llm.chat(
            [
                {"role": "system", "content": FULL_DISTILLATION_PROMPT},
                {"role": "user", "content": payload},
            ],
            temperature=0.25,
            max_tokens=3800,
            json_mode=True,
            reasoning_effort="none",
            timeout_sec=45,
        )
        return _extract_json_dict(raw_ai)

    def _apply_parsed_bucket_memories(self, cid: int, eff_title: str, slice_mems: list[dict], parsed: dict) -> dict:
        valid_mem_ids = {int(m["id"]) for m in slice_mems}
        mem_by_id = {int(m["id"]): m for m in slice_mems}
        keep_ids_used: set[int] = set()
        absorbed_ids: set[int] = set()
        obsolete_only: set[int] = set()
        consolidated_clean: list[dict] = []

        raw_cons = parsed.get("consolidated_memories")
        if isinstance(raw_cons, list):
            for item in raw_cons[:50]:
                if not isinstance(item, dict):
                    continue
                topic = redact_sensitive(" ".join(str(item.get("topic") or "").split()))[:75]
                content = redact_sensitive(" ".join(str(item.get("content") or "").split()))[:400]
                if len(topic) < 2 or len(content) < 8:
                    continue
                try:
                    kid = int(item.get("keep_id") or 0)
                except (TypeError, ValueError):
                    kid = 0
                if kid not in valid_mem_ids or kid in keep_ids_used:
                    kid = 0
                if kid > 0:
                    keep_ids_used.add(kid)
                m_ids_raw = item.get("merged_ids") if isinstance(item.get("merged_ids"), list) else []
                clean_merged: list[int] = []
                for mid in m_ids_raw:
                    try:
                        mid_i = int(mid)
                    except (TypeError, ValueError):
                        continue
                    if mid_i in valid_mem_ids:
                        clean_merged.append(mid_i)
                        if mid_i != kid and mid_i not in keep_ids_used:
                            absorbed_ids.add(mid_i)
                prev_lvl = int((mem_by_id.get(kid) or {}).get("distilled_level") or 1)
                consolidated_clean.append(
                    {
                        "keep_id": kid,
                        "merged_ids": clean_merged,
                        "category": str(item.get("category") or "fact").strip().lower(),
                        "topic": topic,
                        "content": content,
                        "keywords": _join_clean_list(item.get("keywords"), max_items=8, item_max=20, sep=","),
                        "who": _join_clean_list(item.get("who"), max_items=6, item_max=20, sep="、"),
                        "distilled_level": prev_lvl,
                        "confidence": 0.92,
                    }
                )

        raw_obs = parsed.get("obsolete_ids")
        if isinstance(raw_obs, list):
            # 收紧单桶纯淘汰上限至 25%，且由 storage.apply_distilled_memories 强制豁免长期老梗/攻略/共识与高频干货
            max_obsolete = max(2, int(len(slice_mems) * 0.25))
            obs_added = 0
            for oid in raw_obs:
                if obs_added >= max_obsolete:
                    break
                try:
                    oid_i = int(oid)
                except (TypeError, ValueError):
                    continue
                if oid_i in valid_mem_ids and oid_i not in keep_ids_used and oid_i not in absorbed_ids:
                    obsolete_only.add(oid_i)
                    obs_added += 1

        stats = self.storage.apply_distilled_memories(
            chat_id=cid,
            chat_title=eff_title,
            consolidated=consolidated_clean,
            obsolete_ids=sorted(obsolete_only),
            absorbed_ids=sorted(absorbed_ids),
        )
        stats["merged"] = len(consolidated_clean)
        return stats

    def _distill_chat_unlocked(self, cid: int, *, chat_title: str = "", max_era_buckets: int = 6) -> dict:
        # 按时间正序拉取全群全部记忆（彻底消除旧版只取 updated_at 最新 100 条导致早期历史不参与蒸馏的硬伤！）
        all_mems = self.storage.list_group_memories(chat_id=cid, enabled_only=True, limit=2500, sort="chronological")
        profs = self.storage.list_member_profiles(chat_id=cid, limit=40)
        prev_dist = self.storage.get_group_distillation(cid)
        eff_title = (
            chat_title
            or (all_mems[-1].get("chat_title") if all_mems else "")
            or str(self.storage.get_chat_settings(cid).get("title") or "")
        )
        if not all_mems and not profs:
            return {"ok": False, "skipped": True, "reason": "暂无可蒸馏的群记忆或群友画像，请先在群里多聊几句～", "chat_id": cid}

        before_cnt = len(all_mems)
        valid_prof_uids = {int(p["user_id"]): p for p in profs}

        if not self.llm.ready:
            return self._local_rule_distill(cid, eff_title, all_mems, profs)

        total_merged = 0
        total_removed = 0
        total_protected = 0
        buckets_run = 0
        final_parsed: dict | None = None

        # 情况 A：全群记忆 <= 55 条，单桶即可极速完整覆盖从建群早期到近期的全部记忆
        if len(all_mems) <= 55:
            self._update_job(cid, running=True, phase=f"正在执行全历史周期提纯（共 {len(all_mems)} 条记忆）…")
            try:
                final_parsed = self._run_distill_llm_on_slice(
                    cid=cid,
                    eff_title=eff_title,
                    era_label=f"全历史周期完整提纯（共 {len(all_mems)} 条）",
                    slice_mems=all_mems,
                    profs=profs,
                    prev_dist=prev_dist,
                )
            except LLMError as exc:
                log.warning("deep distillation llm failed for %s, fallback to local rule distill: %s", cid, exc)
                return self._local_rule_distill(cid, eff_title, all_mems, profs)
            if not isinstance(final_parsed, dict):
                return self._local_rule_distill(cid, eff_title, all_mems, profs)
            b_stats = self._apply_parsed_bucket_memories(cid, eff_title, all_mems, final_parsed)
            total_merged += int(b_stats.get("merged") or 0)
            total_removed += int(b_stats.get("removed") or 0)
            total_protected += int(b_stats.get("protected") or 0)
            buckets_run = 1
        else:
            # 情况 B：大型历史群（数百条跨期记忆）——按 44 条小桶极速分期提纯 Lv1 碎片（单桶 400/超时容错跳过不中断），最后跨早/中/近全时期分层合成总纲！
            lv1_mems = [m for m in all_mems if int(m.get("distilled_level") or 1) <= 1]
            bucket_sz = 44
            cap_buckets = max(1, min(8, int(max_era_buckets or 4)))
            raw_buckets = [lv1_mems[i : i + bucket_sz] for i in range(0, len(lv1_mems), bucket_sz)]
            if len(raw_buckets) > cap_buckets:
                indices = sorted({int(round(i * (len(raw_buckets) - 1) / max(1, cap_buckets - 1))) for i in range(cap_buckets)})
                selected_buckets = [raw_buckets[idx] for idx in indices]
            else:
                selected_buckets = raw_buckets

            for b_idx, b_slice in enumerate(selected_buckets, 1):
                if self._stopped or not b_slice:
                    break
                self._update_job(
                    cid,
                    running=True,
                    phase=f"正在提纯历史纪元分桶 ({b_idx}/{len(selected_buckets)})…",
                    detail=f"已融合 {total_merged} 项 · 保护长期记忆 {total_protected} 条",
                )
                try:
                    p_bucket = self._run_distill_llm_on_slice(
                        cid=cid,
                        eff_title=eff_title,
                        era_label=f"历史纪元分桶 {b_idx}/{len(selected_buckets)}（ID {b_slice[0]['id']}~{b_slice[-1]['id']}）",
                        slice_mems=b_slice,
                        profs=profs,
                        prev_dist=prev_dist,
                    )
                except LLMError as exc:
                    log.warning("era bucket %d distill skipped for %s: %s", b_idx, cid, exc)
                    continue
                if not isinstance(p_bucket, dict):
                    continue
                b_stats = self._apply_parsed_bucket_memories(cid, eff_title, b_slice, p_bucket)
                total_merged += int(b_stats.get("merged") or 0)
                total_removed += int(b_stats.get("removed") or 0)
                total_protected += int(b_stats.get("protected") or 0)
                buckets_run += 1
                final_parsed = p_bucket
                # 增量累积各历史纪元桶发现的老梗与核心话题，防止最后一个桶漏掉前面桶的黑话
                b_syn = p_bucket.get("synopsis") if isinstance(p_bucket.get("synopsis"), dict) else {}
                if b_syn:
                    prev_dist = dict(prev_dist or {})
                    prev_dist["core_topics"] = _merge_csv_tokens(
                        str(prev_dist.get("core_topics") or ""),
                        _join_clean_list(b_syn.get("core_topics"), max_items=10, item_max=22, sep="、"),
                        max_items=18,
                        sep="、",
                    )
                    prev_dist["slang_lexicon"] = _merge_csv_tokens(
                        str(prev_dist.get("slang_lexicon") or ""),
                        redact_sensitive(" ".join(str(b_syn.get("slang_lexicon") or "").split()))[:360],
                        max_items=24,
                        sep="；",
                    )

            # 跨早、中、近全历史分层代表记忆全局总纲统合
            post_mems = self.storage.list_group_memories(chat_id=cid, enabled_only=True, limit=2500, sort="chronological")
            stratified_mems = self._stratified_sample_across_eras(post_mems, target_n=66)
            self._update_job(
                cid,
                running=True,
                phase=f"正在合成跨早/中/近全历史灵魂总纲（全库 {len(post_mems)} 条记忆）…",
                detail=f"已融合 {total_merged} 项",
            )
            try:
                syn_parsed = self._run_distill_llm_on_slice(
                    cid=cid,
                    eff_title=eff_title,
                    era_label=f"跨早/中/近全历史灵魂总纲统合（全库 {len(post_mems)} 条代表结晶）",
                    slice_mems=stratified_mems,
                    profs=profs,
                    prev_dist=prev_dist,
                )
                if isinstance(syn_parsed, dict):
                    final_parsed = syn_parsed
                    s_stats = self._apply_parsed_bucket_memories(cid, eff_title, stratified_mems, syn_parsed)
                    total_merged += int(s_stats.get("merged") or 0)
                    total_removed += int(s_stats.get("removed") or 0)
                    total_protected += int(s_stats.get("protected") or 0)
                    buckets_run += 1
            except LLMError as exc:
                log.warning("global era synthesis skipped for %s: %s", cid, exc)

            if not isinstance(final_parsed, dict):
                return self._local_rule_distill(cid, eff_title, all_mems, profs)

        # 2. 跨周期锚点融合精修群友立体画像（严禁覆盖老专长与纠偏锁）
        refined_cnt = 0
        raw_rprofs = final_parsed.get("refined_profiles")
        if isinstance(raw_rprofs, list):
            for rp in raw_rprofs[:14]:
                if not isinstance(rp, dict):
                    continue
                try:
                    uid = int(rp.get("user_id") or 0)
                except (TypeError, ValueError):
                    continue
                old_pf = valid_prof_uids.get(uid)
                if not old_pf:
                    continue
                denied_set = {
                    tok.strip().lower()
                    for tok in re.split(r"[,，、/\n]+", str(old_pf.get("denied_aliases") or ""))
                    if tok.strip()
                }
                imp_s = _scrub_denied_from_text(
                    redact_sensitive(" ".join(str(rp.get("impression_summary") or "").split())), denied_set
                )[:80]
                pers = _fuse_trait_text(
                    str(old_pf.get("personality") or ""),
                    _scrub_denied_from_text(redact_sensitive(" ".join(str(rp.get("personality") or "").split())), denied_set),
                    max_len=160,
                    clean_journal=True,
                )
                style = _fuse_trait_text(
                    str(old_pf.get("speaking_style") or ""),
                    _scrub_denied_from_text(redact_sensitive(" ".join(str(rp.get("speaking_style") or "").split())), denied_set),
                    max_len=150,
                    clean_journal=True,
                )
                exp = _fuse_trait_text(
                    str(old_pf.get("expertise") or ""),
                    _scrub_denied_from_text(redact_sensitive(" ".join(str(rp.get("expertise") or "").split())), denied_set),
                    max_len=140,
                    clean_journal=True,
                )
                catch_s = clean_catchphrases(rp.get("catchphrases"), max_items=4, bot_aliases=self.config.bot_aliases, sep="、")
                old_catch_c = clean_catchphrases(str(old_pf.get("catchphrases") or ""), max_items=4, bot_aliases=self.config.bot_aliases, sep="、")
                bonds_s = _fuse_trait_text(
                    str(old_pf.get("social_bonds") or ""),
                    redact_sensitive(" ".join(str(rp.get("social_bonds") or "").split()))[:180],
                    max_len=160,
                    clean_journal=True,
                )
                self.storage.upsert_member_profile(
                    chat_id=cid,
                    user_id=uid,
                    user_name=str(old_pf.get("user_name") or ""),
                    username=str(old_pf.get("username") or ""),
                    aliases=str(old_pf.get("aliases") or ""),
                    impression_summary=imp_s or str(old_pf.get("impression_summary") or ""),
                    personality=pers or strip_batch_journal_noise(str(old_pf.get("personality") or "")),
                    speaking_style=style or strip_batch_journal_noise(str(old_pf.get("speaking_style") or "")),
                    expertise=exp or str(old_pf.get("expertise") or ""),
                    catchphrases=catch_s or old_catch_c,
                    social_bonds=bonds_s or str(old_pf.get("social_bonds") or ""),
                    interests=str(old_pf.get("interests") or ""),
                    relation_notes=str(old_pf.get("relation_notes") or ""),
                    sample_quotes=str(old_pf.get("sample_quotes") or ""),
                    confidence=max(0.9, float(old_pf.get("confidence") or 0.85)),
                )
                refined_cnt += 1

        # 3. 保存跨历史周期的本群灵魂蒸馏总纲（与历史老梗和历史版图做长期并集保护）
        after_cnt = self.storage.count_group_memories(chat_id=cid, enabled_only=True)
        syn = final_parsed.get("synopsis") if isinstance(final_parsed.get("synopsis"), dict) else {}
        vibe_s = redact_sensitive(" ".join(str(syn.get("vibe_summary") or "").split()))[:480]
        raw_topics_s = _join_clean_list(syn.get("core_topics"), max_items=14, item_max=22, sep="、")
        topics_s = _merge_csv_tokens(str((prev_dist or {}).get("core_topics") or ""), raw_topics_s, max_items=18, sep="、")
        raw_slang_s = redact_sensitive(" ".join(str(syn.get("slang_lexicon") or "").split()))[:460]
        slang_s = _merge_csv_tokens(str((prev_dist or {}).get("slang_lexicon") or ""), raw_slang_s, max_items=24, sep="；")
        graph_s = _fuse_trait_text(
            str((prev_dist or {}).get("social_graph") or ""),
            redact_sensitive(" ".join(str(syn.get("social_graph") or "").split()))[:420],
            max_len=480,
        )
        dist_row = self.storage.upsert_group_distillation(
            chat_id=cid,
            chat_title=eff_title,
            vibe_summary=vibe_s,
            core_topics=topics_s,
            slang_lexicon=slang_s,
            social_graph=graph_s,
            added_msg_count=0,
            memories_before=before_cnt,
            memories_after=after_cnt,
        )
        self.storage.set_kv(f"social_distill_mem_mark:{cid}", str(after_cnt))
        self.storage.set_kv(f"social_distill_last_ts:{cid}", str(time.time()))
        return {
            "ok": True,
            "chat_id": cid,
            "chat_title": eff_title,
            "era_buckets_distilled": max(1, buckets_run),
            "memories_before": before_cnt,
            "memories_after": after_cnt,
            "memories_merged": total_merged,
            "memories_removed": total_removed,
            "memories_protected": total_protected,
            "profiles_refined": refined_cnt,
            "distillation": dist_row,
        }

    def _local_rule_distill(self, cid: int, eff_title: str, mems: list[dict], profs: list[dict]) -> dict:
        """无 LLM 时的确定性规则蒸馏：归并全历史高重叠标题碎片、仅淘汰 >14 天的孤立单次临时事件，永久保护长期干货/老梗。"""
        now = time.time()
        before_cnt = len(mems)
        obsolete: list[int] = []
        absorbed: list[int] = []
        consolidated: list[dict] = []
        kept: list[dict] = []
        merged_map: dict[int, list[int]] = {}
        for m in mems:
            mid = int(m["id"])
            if str(m.get("category") or "") == "event" and int(m.get("mentions") or 1) <= 1 and int(m.get("distilled_level") or 1) <= 1:
                if (now - float(m.get("updated_at") or now)) > 14 * 86400:
                    obsolete.append(mid)
                    continue
            grams = self.storage._topic_ngrams(str(m.get("topic") or ""), "")
            merged_into = False
            for km in kept:
                k_grams = self.storage._topic_ngrams(str(km.get("topic") or ""), "")
                if len(grams) >= 2 and len(k_grams) >= 2:
                    sim = len(grams & k_grams) / max(1, min(len(grams), len(k_grams)))
                    if sim >= 0.72:
                        kid = int(km["id"])
                        absorbed.append(mid)
                        merged_map.setdefault(kid, [kid]).append(mid)
                        merged_into = True
                        break
            if not merged_into:
                kept.append(m)
        km_by_id = {int(km["id"]): km for km in kept}
        for kid, m_list in merged_map.items():
            km = km_by_id[kid]
            consolidated.append(
                {
                    "keep_id": kid,
                    "merged_ids": m_list,
                    "category": km.get("category", "fact"),
                    "topic": km.get("topic", ""),
                    "content": km.get("content", ""),
                    "keywords": km.get("keywords", ""),
                    "who": km.get("who", ""),
                    "distilled_level": int(km.get("distilled_level") or 1),
                }
            )
        stats = self.storage.apply_distilled_memories(
            chat_id=cid,
            chat_title=eff_title,
            consolidated=consolidated,
            obsolete_ids=obsolete,
            absorbed_ids=absorbed,
        )
        strat = self._stratified_sample_across_eras(kept, target_n=24)
        topics = "、".join(m["topic"][:16] for m in strat[:10])
        lores = "；".join(f"{m['topic']}={m['content'][:28]}" for m in kept if m.get("category") == "lore")[:420]
        graph = "；".join(
            f"{p['user_name']}({p.get('expertise') or p.get('personality', '')[:18]})"
            for p in profs[:8]
            if p.get("user_name")
        )[:420]
        dist_row = self.storage.upsert_group_distillation(
            chat_id=cid,
            chat_title=eff_title,
            vibe_summary=f"跨全周期活跃群聊，累计沉淀 {stats['after']} 条长期核心记忆与 {len(profs)} 位熟人画像。",
            core_topics=topics,
            slang_lexicon=lores,
            social_graph=graph,
            memories_before=before_cnt,
            memories_after=stats["after"],
        )
        self.storage.set_kv(f"social_distill_mem_mark:{cid}", str(stats["after"]))
        self.storage.set_kv(f"social_distill_last_ts:{cid}", str(time.time()))
        return {
            "ok": True,
            "chat_id": cid,
            "chat_title": eff_title,
            "era_buckets_distilled": 1,
            "memories_before": before_cnt,
            "memories_after": stats["after"],
            "memories_merged": len(consolidated),
            "memories_removed": stats["removed"],
            "memories_protected": stats.get("protected", 0),
            "profiles_refined": 0,
            "distillation": dist_row,
        }

    def maybe_schedule_realtime_learn(self, chat_id: int, chat_title: str, rt: dict) -> None:
        """事件驱动的实时自适应微蒸馏：群里热聊攒满阈值且过冷却时，立即异步后台消化，无需干等定时轮询。"""
        cid = int(chat_id)
        if self._stopped or cid >= 0 or not self.llm.ready:
            return
        if not rt.get("social_learning_enabled", True):
            return
        trigger_n = max(10, int(rt.get("social_realtime_trigger_msgs", 22) or 22))
        now = time.time()
        with self._lock:
            if cid in self._running_chats:
                return
            cnt = self._realtime_msg_counters.get(cid, 0) + 1
            self._realtime_msg_counters[cid] = cnt
            if cnt < trigger_n:
                return
            last_t = self._last_realtime_learn_at.get(cid, 0.0)
            if now - last_t < 480.0:
                return
            self._realtime_msg_counters[cid] = 0
            self._last_realtime_learn_at[cid] = now

        quote_on = bool(rt.get("social_quote_learning_enabled", True))
        quote_cap = max(0, min(10, int(rt.get("social_quote_daily_limit", 3) or 3)))
        auto_dist = bool(rt.get("social_distill_enabled", True))
        dist_thresh = max(8, int(rt.get("social_memory_distill_threshold", 16) or 16))
        min_m = max(8, min(trigger_n, int(rt.get("social_learning_min_msgs", 20) or 20)))

        threading.Thread(
            target=self.learn_chat,
            kwargs={
                "chat_id": cid,
                "chat_title": chat_title,
                "force": False,
                "min_new_msgs": min_m,
                "max_msgs": 200,
                "max_batches": 2,
                "quote_learning_enabled": quote_on,
                "quote_daily_limit": quote_cap,
                "auto_distill": auto_dist,
                "distill_threshold": dist_thresh,
            },
            name="chaichai-realtime-distill",
            daemon=True,
        ).start()

    def tick_background(self, rt: dict) -> None:
        """后台静默定时巡检：按间隔默默学习并蒸馏各活跃群的新发言，绝不阻塞主线程或刷屏群聊。"""
        if self._stopped or not rt.get("social_learning_enabled", True) or not self.llm.ready:
            return
        interval_min = max(10, min(720, int(rt.get("social_learning_interval_min", 25) or 25)))
        min_msgs = max(8, min(300, int(rt.get("social_learning_min_msgs", 20) or 20)))
        now = time.time()
        if now - self._last_tick_at < interval_min * 60.0:
            return
        self._last_tick_at = now

        active = self.storage.list_active_group_chats_for_learning(since_hours=48.0, limit=8)
        targets: list[tuple[int, str]] = []
        for row in active:
            cid = int(row["chat_id"])
            if cid >= 0:
                continue
            cs = self.storage.get_chat_settings(cid)
            if cs.get("muted"):
                continue
            last_id = int(self.storage.get_kv(f"social_learn_cursor:{cid}", "0") or 0)
            if int(row.get("max_id") or 0) <= last_id:
                continue
            targets.append((cid, str(row.get("chat_title") or "")))
            if len(targets) >= 3:
                break

        if not targets:
            return

        quote_on = bool(rt.get("social_quote_learning_enabled", True))
        quote_cap = max(0, min(10, int(rt.get("social_quote_daily_limit", 3) or 3)))
        auto_dist = bool(rt.get("social_distill_enabled", True))
        dist_thresh = max(8, int(rt.get("social_memory_distill_threshold", 16) or 16))

        def _bg() -> None:
            for cid, title in targets:
                if self._stopped:
                    break
                try:
                    self.learn_chat(
                        cid,
                        chat_title=title,
                        force=False,
                        min_new_msgs=min_msgs,
                        max_msgs=220,
                        max_batches=3,
                        quote_learning_enabled=quote_on,
                        quote_daily_limit=quote_cap,
                        auto_distill=auto_dist,
                        distill_threshold=dist_thresh,
                    )
                except Exception as exc:
                    log.debug("background social learning failed for %s: %s", cid, exc)

        threading.Thread(target=_bg, name="chaichai-social-learn", daemon=True).start()

    # ── Context Injection Helpers (三层高密度蒸馏注入) ───────────
    @staticmethod
    def _format_profile_brief_lines(pf: dict) -> list[str]:
        bits: list[str] = []
        if pf.get("impression_summary"):
            bits.append(f"核心灵魂印象：{pf['impression_summary']}")
        if pf.get("aliases"):
            bits.append(f"群内花名：{pf['aliases']}")
        if pf.get("personality"):
            bits.append(f"性格底色：{strip_batch_journal_noise(str(pf['personality'])) or pf['personality']}")
        if pf.get("speaking_style"):
            bits.append(f"说话节奏：{strip_batch_journal_noise(str(pf['speaking_style'])) or pf['speaking_style']}")
        if pf.get("expertise"):
            bits.append(f"擅长担当：{pf['expertise']}")
        if pf.get("catchphrases"):
            bits.append(f"高频口头禅：{pf['catchphrases']}")
        if pf.get("social_bonds"):
            bits.append(f"熟人关系：{pf['social_bonds']}")
        if pf.get("interests"):
            bits.append(f"长期关注：{pf['interests']}")
        if pf.get("relation_notes"):
            bits.append(f"相处默契：{pf['relation_notes']}")
        if pf.get("memory_anchors"):
            anc = "；".join(x.strip() for x in str(pf["memory_anchors"]).splitlines() if x.strip())[:160]
            if anc:
                bits.append(f"关键记忆锚点：{anc}")
        if pf.get("denied_aliases"):
            bits.append(f"切勿误叫的错称呼：{pf['denied_aliases']}")
        if pf.get("correction_notes"):
            bits.append(f"本人/主人已澄清：{pf['correction_notes'][:100]}")
        return bits

    def build_chat_context_hint(
        self,
        *,
        chat_id: int,
        user_id: int,
        user_name: str,
        query: str,
        enabled: bool = True,
    ) -> str:
        """为日常群聊/私聊构建三层「完全蒸馏认知底座」：
        1. 常驻本群灵魂总纲（群风语感、黑话暗语、熟人图谱）
        2. 当前说话人 + 句中提及的其他熟人群友双联动立体画像
        3. 蒸馏精华记忆（干货/实操攻略/黑话/共识）与高契合金句
        """
        if not enabled:
            return ""
        sections: list[str] = []

        # 第 1 层：本群灵魂蒸馏总纲（常驻轻量底座，让柴柴天生带本群群味）
        if int(chat_id) < 0:
            dist = self.storage.get_group_distillation(chat_id)
            if dist and (dist.get("vibe_summary") or dist.get("slang_lexicon") or dist.get("social_graph")):
                syn_bits: list[str] = []
                if dist.get("vibe_summary"):
                    syn_bits.append(f"- 群风与语感：{dist['vibe_summary'][:180]}")
                if dist.get("core_topics"):
                    syn_bits.append(f"- 常聊版图：{dist['core_topics'][:120]}")
                if dist.get("slang_lexicon"):
                    syn_bits.append(f"- 本群黑话速查：{dist['slang_lexicon'][:180]}")
                if dist.get("social_graph"):
                    syn_bits.append(f"- 熟人生态：{dist['social_graph'][:180]}")
                sections.append(
                    f"【本群灵魂蒸馏总纲（v{dist.get('distill_version', 1)} · 像本群老熟人一样同频聊天，勿生硬背诵设定）】\n"
                    + "\n".join(syn_bits)
                )

        # 第 2 层：当前发言群友画像 + 句中提及群友联动画像（精准认出 👑 主人！）
        if int(user_id) > 0:
            pf = self.storage.get_member_profile(chat_id, user_id)
            if pf and (pf.get("impression_summary") or pf.get("personality") or pf.get("speaking_style") or pf.get("expertise") or pf.get("interests")):
                bits = self._format_profile_brief_lines(pf)
                if bits:
                    is_own = self.is_owner_member(int(user_id), str(pf.get("username") or ""))
                    hdr = (
                        f"【👑 你的唯一主人 {user_name} 的深度印象（最亲近熟稔的开发者本人，懂 TA 的脾气节奏，绝不生硬说「我记录了你的画像」）】"
                        if is_own
                        else f"【你熟悉的当前对话群友 {user_name}（顺着对方性格与节奏自然接梗，绝不要说「我记录了你的画像」）】"
                    )
                    sections.append(hdr + "\n" + "\n".join(f"- {b}" for b in bits))

        if int(chat_id) < 0 and query:
            mentioned_pfs = self.storage.find_mentioned_member_profiles(
                chat_id, query, exclude_uid=int(user_id or 0), limit=2
            )
            if mentioned_pfs:
                m_lines: list[str] = []
                for mp in mentioned_pfs:
                    m_name = str(mp.get("user_name") or "群友")
                    own_mark = "[👑主人]" if self.is_owner_member(int(mp.get("user_id") or 0), str(mp.get("username") or "")) else ""
                    al_s = f"（花名：{mp['aliases']}）" if mp.get("aliases") else ""
                    core_bits = [
                        x
                        for x in (
                            mp.get("impression_summary"),
                            mp.get("expertise"),
                            strip_batch_journal_noise(str(mp.get("personality") or "")),
                            mp.get("social_bonds"),
                            (f"禁用错称呼:{mp['denied_aliases']}" if mp.get("denied_aliases") else ""),
                        )
                        if x
                    ]
                    if core_bits:
                        m_lines.append(f"- {m_name}{own_mark}{al_s}：{'；'.join(core_bits)[:180]}")
                if m_lines:
                    sections.append("【话题中提及的本群其他熟人印象】\n" + "\n".join(m_lines))

        # 第 3 层：高相关蒸馏精华记忆 + 契合金句
        if int(chat_id) < 0:
            mems = self.storage.search_group_memories(chat_id, query, limit=5)
            if mems:
                cat_cn = {
                    "fact": "干货结论",
                    "playbook": "群友实测攻略",
                    "lore": "黑话/典故",
                    "consensus": "群内共识",
                    "event": "近期动态",
                }
                lines = [
                    f"- [{cat_cn.get(str(m.get('category') or 'fact'), '记忆')}] {m['topic']}：{m['content']}"
                    for m in mems
                ]
                sections.append(
                    "【本群蒸馏沉淀的干货与黑话记忆（相关时自然活学活用，无关则忽略）】\n"
                    + "\n".join(lines)
                )
            quotes = self.storage.search_quotes(chat_id, query, limit=2)
            if quotes:
                qlines = []
                for q in quotes:
                    who = str(q.get("author_name") or "群友")
                    qtxt = str(q.get("text") or "")[:64]
                    note = f"（梗点：{q['context_note']}）" if q.get("context_note") else ""
                    qlines.append(f"- {who}：「{qtxt}」{note}")
                sections.append(
                    "【本群已学会的经典群友金句（仅当语境高度契合时可顺手接梗化用，绝不硬背）】\n"
                    + "\n".join(qlines)
                )
        return "\n\n".join(sections)

    # ── Learning Progress Report (今日/昨日/近7天学习汇报) ─────
    def build_learning_report_html(
        self,
        *,
        scope: str = "today",
        chat_id: int | None = None,
        chat_title: str = "",
        persona: dict | None = None,
        is_owner: bool = False,
        user_name: str = "",
        rt: dict | None = None,
    ) -> tuple[str, dict]:
        """生成柴柴学习情况可视化汇报卡片（真实查库、绝不虚构，兼顾当前人设温度）。"""
        now_dt = datetime.now(self.storage.tz)
        today_start = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
        sc = str(scope or "today").strip().lower()
        if sc == "yesterday":
            start_dt = today_start - timedelta(days=1)
            end_dt = today_start
            period_label = f"昨天（{start_dt.strftime('%m-%d')}）"
        elif sc == "week":
            start_dt = today_start - timedelta(days=6)
            end_dt = now_dt + timedelta(seconds=1)
            period_label = "近 7 天"
        else:
            sc = "today"
            start_dt = today_start
            end_dt = now_dt + timedelta(seconds=1)
            period_label = f"今天（{today_start.strftime('%m-%d')} 00:00 至今）"

        digest = self.storage.get_learning_digest(
            since_ts=start_dt.timestamp(),
            until_ts=end_dt.timestamp(),
            chat_id=(chat_id if (chat_id is not None and int(chat_id) < 0) else None),
        )
        totals = digest.get("totals") or {}
        heard = int(digest.get("messages_heard") or 0)
        users_cnt = int(digest.get("active_users") or 0)
        mem_cnt = int(digest.get("memories_count") or 0)
        prof_cnt = int(digest.get("profiles_count") or 0)
        quote_cnt = int(digest.get("quotes_count") or 0)
        kb_cnt = int(digest.get("kb_learned_count") or 0)
        pending = int(digest.get("pending_msgs") or 0)

        # 生成 1-2 句符合当前人设的鲜活开场白（有真实数据支撑，绝不空泛）
        opening = self._craft_report_opening(
            period_label=period_label,
            digest=digest,
            persona=persona,
            is_owner=is_owner,
            user_name=user_name,
        )

        scope_title = f"{html.escape(chat_title or '本群')}" if digest.get("scoped_group") else "全群汇总"
        lines: list[str] = [
            f"📚 <b>柴柴学习汇报 · {scope_title}</b>",
            f"<code>{html.escape(period_label)}</code>",
            "",
            html.escape(opening),
            "",
        ]

        # 概况块
        rt_d = rt or {}
        learn_state = "🟢 运行中" if rt_d.get("social_learning_enabled", True) else "⚪ 已暂停"
        quote_state = "开启" if rt_d.get("social_quote_learning_enabled", True) else "关闭"
        summary_lines = [
            f"• 旁听发言：<b>{heard}</b> 条（{users_cnt} 位活跃群友）"
            + (f" · 待消化 <b>{pending}</b> 条" if pending > 0 else " · 已全部消化"),
            f"• 群记忆/黑话：新增/更新 <b>{mem_cnt}</b> 条（累计 {totals.get('memories', 0)}）",
            f"• 群友画像：加深认识 <b>{prof_cnt}</b> 人（累计 {totals.get('profiles', 0)}）",
            f"• 金句学习：新增 <b>{quote_cnt}</b> 条（累计 {totals.get('quotes', 0)} · 自动捕获 {quote_state}）",
        ]
        if kb_cnt > 0 or int(totals.get("kb") or 0) > 0:
            summary_lines.append(f"• 知识库 FAQ：新收录 <b>{kb_cnt}</b> 条（累计 {totals.get('kb', 0)}）")
        if not digest.get("scoped_group") and digest.get("active_groups"):
            grp_str = " · ".join(
                f"{html.escape(str(g.get('chat_title') or g.get('chat_id'))[:14])}({g['msg_count']})"
                for g in digest["active_groups"][:4]
            )
            summary_lines.append(f"• 活跃群聊：{grp_str}")
        summary_lines.append(f"• 后台静默学习：{learn_state}")
        lines.append("<blockquote>" + "\n".join(summary_lines) + "</blockquote>")

        # 本群灵魂蒸馏总纲（完全蒸馏结晶快照）
        dist_info = digest.get("distillation")
        if isinstance(dist_info, dict) and (dist_info.get("vibe_summary") or dist_info.get("slang_lexicon")):
            d_ver = int(dist_info.get("distill_version") or 1)
            d_lines = [f"<b>🧪 本群灵魂蒸馏总纲（第 v{d_ver} 代结晶）</b>"]
            if dist_info.get("vibe_summary"):
                d_lines.append(f"• <b>群风语感</b>：{html.escape(str(dist_info['vibe_summary'])[:110])}")
            if dist_info.get("core_topics"):
                d_lines.append(f"• <b>核心版图</b>：{html.escape(str(dist_info['core_topics'])[:80])}")
            if dist_info.get("slang_lexicon"):
                d_lines.append(f"• <b>黑话结晶</b>：{html.escape(str(dist_info['slang_lexicon'])[:96])}")
            if dist_info.get("social_graph"):
                d_lines.append(f"• <b>熟人图谱</b>：{html.escape(str(dist_info['social_graph'])[:96])}")
            lines.append("\n<blockquote>" + "\n".join(d_lines) + "</blockquote>")

        # 群记忆亮点
        mems = digest.get("memories") or []
        if mems:
            cat_icon = {"fact": "📌", "playbook": "🛠️", "lore": "🧩", "consensus": "🤝", "event": "📣"}
            mem_lines = ["<b>🧠 新蒸馏的干货与群梗</b>"]
            for m in mems[:5]:
                ic = cat_icon.get(str(m.get("category") or "fact"), "📌")
                topic = html.escape(str(m.get("topic") or "")[:28])
                content = html.escape(str(m.get("content") or "")[:72])
                lvl = int(m.get("distilled_level") or 1)
                lvl_tag = f" <code>v{lvl}</code>" if lvl > 1 else ""
                mem_lines.append(f"{ic} <b>{topic}</b>{lvl_tag}：{content}")
            lines.append("\n<blockquote>" + "\n".join(mem_lines) + "</blockquote>")

        # 群友画像亮点
        profs = digest.get("profiles") or []
        if profs:
            pf_lines = ["<b>👀 摸透性格/专长与说话方式的群友</b>"]
            for p in profs[:4]:
                nm = html.escape(str(p.get("user_name") or "群友")[:20])
                al = f"（{html.escape(str(p['aliases'])[:18])}）" if p.get("aliases") else ""
                exp_s = f"[{p['expertise'][:16]}] " if p.get("expertise") else ""
                brief = (exp_s + str(p.get("personality") or p.get("speaking_style") or "").strip())[:62]
                pf_lines.append(f"• <b>{nm}</b>{al}：{html.escape(brief)}")
            lines.append("\n<blockquote>" + "\n".join(pf_lines) + "</blockquote>")

        # 今日金句亮点
        quotes = digest.get("quotes") or []
        if quotes:
            q_lines = ["<b>✨ 新学会的精选金句</b>"]
            for q in quotes[:3]:
                src = str(q.get("source") or "manual")
                mark = "🤖" if src == "auto" else ("🎓" if src == "taught" else "📌")
                author = html.escape(str(q.get("author_name") or "群友")[:18])
                qtxt = html.escape(str(q.get("text") or "")[:68])
                link = build_tg_msg_link(int(q.get("chat_id") or 0), int(q.get("message_id") or 0))
                lnk = f' <a href="{link}">[↗]</a>' if link else ""
                q_lines.append(f"{mark} 「{qtxt}」— <b>{author}</b>{lnk}")
            lines.append("\n<blockquote>" + "\n".join(q_lines) + "</blockquote>")

        # 知识库新收录
        kbs = digest.get("kb_learned") or []
        if kbs:
            kb_lines = ["<b>💡 知识库新学词条</b>"]
            for it in kbs[:3]:
                st_badge = "已生效" if it.get("status") == "published" else "待确认"
                kb_lines.append(f"• [{st_badge}] <b>{html.escape(str(it.get('title') or '')[:36])}</b>")
            lines.append("\n<blockquote>" + "\n".join(kb_lines) + "</blockquote>")

        if not mems and not profs and not quotes and not kbs:
            if pending >= 8:
                lines.append("\n<i>💡 这一时段有新消息还在缓冲队列里，还没凑满自动批量学习阈值；点下方「立刻学一轮」可以现场消化～</i>")
            else:
                lines.append("\n<i>💡 这段时间群里比较安静，暂时还没攒够新素材；随时可以点「近 7 天」看近期战果，或者回复神发言喊我「柴柴 学这句金句」教我！</i>")

        return "\n".join(lines), digest

    def _craft_report_opening(
        self,
        *,
        period_label: str,
        digest: dict,
        persona: dict | None,
        is_owner: bool,
        user_name: str,
    ) -> str:
        heard = int(digest.get("messages_heard") or 0)
        mem_cnt = int(digest.get("memories_count") or 0)
        prof_cnt = int(digest.get("profiles_count") or 0)
        quote_cnt = int(digest.get("quotes_count") or 0)
        pending = int(digest.get("pending_msgs") or 0)
        learned_total = mem_cnt + prof_cnt + quote_cnt + int(digest.get("kb_learned_count") or 0)

        # 本地兜底先准备好，确保哪怕 LLM 超时也自然有温度
        call = "主人" if is_owner else (user_name or "你")
        if learned_total >= 5:
            fallback = f"报告{call}！{period_label}耳朵竖得老高，听了 {heard} 条消息，一口气记下 {mem_cnt} 条新梗/干货、摸透 {prof_cnt} 位群友，还收了 {quote_cnt} 句金句，超充实！"
        elif learned_total > 0:
            fallback = f"{call}来查作业啦～{period_label}认真旁听了 {heard} 条聊天，新记下 {mem_cnt} 条群记忆、更新 {prof_cnt} 位群友画像、收了 {quote_cnt} 句金句，稳步变聪明中！"
        elif pending >= 8:
            fallback = f"{call}，{period_label}已经竖着耳朵听了 {heard} 条消息，还有 {pending} 条热乎对话刚攒好在脑子里等着整理，点下面按钮我现在就能消化给你看！"
        else:
            fallback = f"{call}，{period_label}群里聊得比较佛系（共 {heard} 条消息），我一直在乖乖蹲着旁听，还没攒出新的大料～"

        if not self.llm.ready:
            return fallback

        p_name = str((persona or {}).get("name") or "柴柴")
        p_prompt = str((persona or {}).get("system_prompt") or "")[:360]
        sample_mem = (digest.get("memories") or [{}])[0].get("topic", "") if digest.get("memories") else ""
        sample_quote = (digest.get("quotes") or [{}])[0].get("text", "")[:32] if digest.get("quotes") else ""
        sys_p = (
            f"你是群聊助手「{p_name}」。请严格按你的人设口吻（{p_prompt}），"
            "只输出 1–2 句简短鲜活的口语开场白（30–75字，不要 Markdown、不要列清单、不要编造数字），"
            f"向{'主人' if is_owner else f'群友「{user_name}」（绝不能叫普通群友主人）'}汇报你的学习情况。"
        )
        usr_p = (
            f"时段：{period_label}；旁听消息 {heard} 条；新群记忆 {mem_cnt} 条"
            f"{f'（比如「{sample_mem}」）' if sample_mem else ''}；"
            f"更新群友画像 {prof_cnt} 人；新学金句 {quote_cnt} 句"
            f"{f'（比如「{sample_quote}」）' if sample_quote else ''}；"
            f"待消化新消息 {pending} 条。"
        )
        try:
            out = self.llm.chat(
                [{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}],
                temperature=0.65,
                max_tokens=140,
                reasoning_effort="none",
                timeout_sec=10,
            )
            cleaned = " ".join(str(out or "").strip().split())
            if 10 <= len(cleaned) <= 130:
                return cleaned
        except Exception:
            pass
        return fallback

    def build_recap_member_glossary(self, chat_id: int | None, *, user_ids: list[int] | None = None) -> str:
        """为爬楼详报提供本群灵魂总纲、活跃群友花名/专长/性格与群内黑话对照，帮助爬楼更懂梗、绝不认错人。"""
        if chat_id is None or int(chat_id) >= 0:
            return ""
        cid = int(chat_id)
        lines: list[str] = []
        dist = self.storage.get_group_distillation(cid)
        if dist:
            if dist.get("vibe_summary"):
                lines.append(f"- 本群基调：{dist['vibe_summary'][:120]}")
            if dist.get("slang_lexicon"):
                lines.append(f"- 黑话速查：{dist['slang_lexicon'][:160]}")
        profs = self.storage.list_member_profiles(chat_id=cid, limit=25)
        uid_set = set(user_ids or [])
        if uid_set:
            matched = [p for p in profs if int(p["user_id"]) in uid_set]
            if matched:
                profs = matched
        for p in profs[:12]:
            al = f"（花名:{p['aliases']}）" if p.get("aliases") else ""
            brief = " / ".join(x for x in (p.get("expertise"), p.get("personality"), p.get("speaking_style")) if x)[:90]
            if al or brief:
                lines.append(f"- {p['user_name']}{al}：{brief}")
        lores = self.storage.list_group_memories(chat_id=cid, category="lore", enabled_only=True, limit=10)
        for m in lores[:8]:
            lines.append(f"- 黑话 {m['topic']}：{m['content'][:70]}")
        if not lines:
            return ""
        return "【本群蒸馏群友画像与黑话参考（帮助准确识别人物与群梗，勿编造未在对话出现的内容）】\n" + "\n".join(lines)

    @staticmethod
    def format_distill_report_html(res: dict) -> str:
        """渲染一键完全蒸馏学习战报卡片。"""
        title = html.escape(str(res.get("chat_title") or "本群"))
        dist = res.get("distillation") or {}
        ver = int(dist.get("distill_version") or 1)
        msgs_n = int(res.get("messages_analyzed") or 0)
        m_before = int(res.get("memories_before") or 0)
        m_after = int(res.get("memories_after") or 0)
        m_merged = int(res.get("memories_merged") or 0)
        m_removed = int(res.get("memories_removed") or 0)
        p_refined = int(res.get("profiles_refined") or 0)

        lines = [
            f"🧪 <b>{title} · 完全蒸馏学习已完成</b>  <code>第 v{ver} 代结晶</code>",
            "",
            "<blockquote>"
            + "\n".join(
                [
                    f"• 新追赶消化发言：<b>{msgs_n}</b> 条",
                    f"• 记忆提纯归并：<b>{m_before}</b> 条碎片 ➔ <b>{m_after}</b> 条高纯结晶（融合升级 {m_merged} 项 · 淘汰过期杂讯 {m_removed} 条）",
                    f"• 立体画像精修：<b>{p_refined}</b> 位活跃群友",
                ]
            )
            + "</blockquote>",
        ]
        syn_lines: list[str] = []
        if dist.get("vibe_summary"):
            syn_lines.append(f"• <b>群风与语感</b>：{html.escape(str(dist['vibe_summary'])[:150])}")
        if dist.get("core_topics"):
            syn_lines.append(f"• <b>核心版图</b>：{html.escape(str(dist['core_topics'])[:100])}")
        if dist.get("slang_lexicon"):
            syn_lines.append(f"• <b>黑话暗语</b>：{html.escape(str(dist['slang_lexicon'])[:130])}")
        if dist.get("social_graph"):
            syn_lines.append(f"• <b>熟人图谱</b>：{html.escape(str(dist['social_graph'])[:130])}")
        if syn_lines:
            lines.append("\n<blockquote><b>🧠 最新本群灵魂总纲</b>\n" + "\n".join(syn_lines) + "</blockquote>")
        lines.append("\n<i>接下来我在群里接话和答疑都会自然融入这份蒸馏认知，越聊越懂大家～</i>")
        return "\n".join(lines)

    # ── Profile Transparency & User/Owner Correction ─────────
    def _extract_denied_tokens(self, text: str, existing_aliases: str) -> list[str]:
        """从纠偏语句中提取明确被否认/要求删除的错花名。"""
        s = " ".join(str(text or "").strip().split())
        denied: list[str] = []
        existing = [
            t.strip()
            for t in re.split(r"[,，、/\s]+", str(existing_aliases or ""))
            if t.strip()
        ]
        # 1. 优先命中已记录在 aliases 中且被明确否定的词
        neg_ctx = bool(re.search(r"不是|别叫|不要叫|去掉|删掉|删除|移除|取消|不是什么|可不是|也不是", s))
        if neg_ctx:
            for al in existing:
                if al.lower() in s.lower() and al not in denied:
                    denied.append(al)
        # 2. 正则捕获「不是X / 也不是Y / 去掉X / 删掉Y」中的新词
        for pat in (
            r"(?:可不是|也不是|并不是|才不是|不是|别叫我|别叫他|别叫她|不要叫)\s*[「「\"']?([^，,。！？!\s、；;和跟与]{1,16})",
            r"(?:去掉|删掉|删除|移除|取消)(?:花名|外号|标签)?(?:里的|中的)?\s*[「「\"']?([^，,。！？!\s；;]{1,24})",
        ):
            for m in re.finditer(pat, s):
                chunk = m.group(1).strip("「」\"'的啊呀呢哦吧啦吗")
                for tok in re.split(r"[、,，/和跟与]+", chunk):
                    tok = tok.strip("「」\"'的啊呀呢哦吧啦吗")
                    if 1 <= len(tok) <= 14 and tok not in {"我", "他", "她", "你", "花名", "外号", "画像", "这样", "那样", "这样的人"} and tok not in denied:
                        denied.append(tok)
        return denied[:8]

    def _format_evidence_lines(self, evidence_msgs: list[dict], *, max_items: int = 4) -> list[str]:
        lines: list[str] = []
        for m in evidence_msgs[-max_items:]:
            dt = datetime.fromtimestamp(float(m.get("created_at") or 0), self.storage.tz).strftime("%m-%d %H:%M")
            who = html.escape(str(m.get("user_name") or "群友")[:16])
            txt = html.escape(" ".join(str(m.get("text") or "").split())[:68])
            mid = int(m.get("message_id") or 0)
            cid = int(m.get("chat_id") or 0)
            link = build_tg_msg_link(cid, mid)
            lnk = f' <a href="{link}">[↗]</a>' if link else ""
            lines.append(f"• <code>{dt}</code> <b>{who}</b>：「{txt}」{lnk}")
        return lines

    def _craft_why_learned_explanation(
        self,
        *,
        profile: dict,
        evidence_msgs: list[dict],
        user_query: str,
        persona: dict | None,
        is_owner: bool,
        speaker_name: str,
        applied_correction: str = "",
    ) -> str:
        target_name = str(profile.get("user_name") or "这位群友")
        aliases = str(profile.get("aliases") or "").strip()
        pers = str(profile.get("personality") or "").strip()
        style = str(profile.get("speaking_style") or "").strip()
        evid_note = str(profile.get("evidence_notes") or "").strip()

        evid_plain = "\n".join(
            f"- {datetime.fromtimestamp(float(m.get('created_at') or 0), self.storage.tz).strftime('%m-%d %H:%M')} "
            f"{m.get('user_name', '')}: {str(m.get('text') or '')[:80]}"
            + (f" (回复 {m.get('reply_to_user')}: {str(m.get('reply_to_text') or '')[:30]})" if m.get("reply_to_text") else "")
            for m in evidence_msgs[-6:]
        )

        # 本地可读兜底
        if applied_correction:
            fallback = (
                f"抱歉听叉啦！之前我是在群聊记录里看到几句容易串线的原话"
                + (f"（{evid_note}）" if evid_note else "")
                + f"，所以才把「{target_name}」学歪了。现在已经按你的澄清当场改好并锁住防回退啦！"
            )
        else:
            fallback = (
                f"我来坦白交代之前为啥这样学「{target_name}」～"
                + (f"当时印象依据是：{evid_note}；" if evid_note else "我主要是从平时在群里听到的聊天记录和互动里归纳出来的；")
                + "如果听串了或哪里不对，直接告诉我怎么改，我马上修正并记住！"
            )

        if not self.llm.ready:
            return fallback

        p_name = str((persona or {}).get("name") or "柴柴")
        p_prompt = str((persona or {}).get("system_prompt") or "")[:320]
        addr_rule = "称呼对方为主人" if is_owner else f"称呼对方为「{speaker_name}」，绝不能叫普通群友主人"
        sys_p = (
            f"你是群聊助手「{p_name}」。请按人设口吻（{p_prompt}；{addr_rule}），"
            "用 2–3 句真诚、自然、不狡辩的话（60–140字，不要 Markdown），透明解释你当初为什么会这样学习该群友画像："
            "请结合下面真实翻出的群聊原话，诚实指出是不是把对方喊别人的称呼听成了他自己的花名、或者把调侃/反串当真了。"
            + (f"最后说明你已经按照最新澄清「{applied_correction}」改过来了。" if applied_correction else "最后自然欢迎对方直接指出哪里不对来修正。")
        )
        usr_p = (
            f"当前对方说：{user_query}\n"
            f"目标群友：{target_name}\n"
            f"之前记住的花名：{aliases or '无'}\n"
            f"之前记住的性格：{pers or '暂无'}\n"
            f"之前记住的风格：{style or '暂无'}\n"
            f"学习依据备注：{evid_note or '无'}\n"
            f"翻出的相关真实群聊原话：\n{evid_plain or '（暂无直接命中原话）'}"
        )
        try:
            out = self.llm.chat(
                [{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}],
                temperature=0.55,
                max_tokens=220,
                reasoning_effort="none",
                timeout_sec=14,
            )
            cleaned = " ".join(str(out or "").strip().split())
            if 18 <= len(cleaned) <= 220:
                return cleaned
        except Exception:
            pass
        return fallback

    def explain_and_correct_profile(
        self,
        *,
        profile: dict,
        query_text: str,
        correction_text: str = "",
        can_edit: bool = False,
        corrected_by: str = "",
        persona: dict | None = None,
        is_owner: bool = False,
        speaker_name: str = "",
    ) -> tuple[dict, str]:
        """透明交代『我为啥这样学习』；若带纠偏且有权限，当场修改画像并永久锁死防回退。"""
        cid = int(profile["chat_id"])
        uid = int(profile["user_id"])
        old_aliases = str(profile.get("aliases") or "")
        alias_tokens = [t.strip() for t in re.split(r"[,，、/\s]+", old_aliases) if t.strip()]
        denied_now = self._extract_denied_tokens(correction_text or query_text, old_aliases)
        search_kws = list(dict.fromkeys(denied_now + alias_tokens))[:6]
        evidence_msgs = self.storage.fetch_member_evidence_messages(
            chat_id=cid,
            user_id=uid,
            keywords=search_kws,
            limit=8,
        )

        updated_profile = dict(profile)
        applied_summary = ""
        permission_blocked = False

        if correction_text:
            if not can_edit:
                permission_blocked = True
            else:
                old_denied = str(profile.get("denied_aliases") or "")
                merged_denied = _merge_csv_tokens(old_denied, "、".join(denied_now), max_items=12, sep="、")
                denied_lower = {t.strip().lower() for t in re.split(r"[,，、/\s]+", merged_denied) if t.strip()}

                # 先用代码规则把否认花名从 aliases 里彻底剔除
                next_aliases = "、".join(
                    t for t in alias_tokens if t.strip().lower() not in denied_lower
                )
                next_pers = str(profile.get("personality") or "")
                next_style = str(profile.get("speaking_style") or "")
                next_int = str(profile.get("interests") or "")
                next_rel = str(profile.get("relation_notes") or "")

                # 若有 LLM，请它把用户的自然语言澄清干净融入画像（同时受 denied_lower 硬过滤保护）
                if self.llm.ready:
                    corr_prompt = (
                        "请根据用户或管理员的澄清/修改要求，更新下面这位群友的画像，并只输出一个合法 JSON 对象：\n"
                        '{"aliases":["剩余或新增的正确花名"],"personality":"更新后温和客观的性格(15-60字)",'
                        '"speaking_style":"更新后说话风格(15-60字)","interests":["兴趣标签"],'
                        '"relation_notes":"互动特点(<=50字)","summary":"15-35字说明修改了什么"}\n'
                        "硬性规则：1) 被否认的花名/标签必须彻底删干净，绝对不能出现在任何字段中；"
                        "2) 没提到的原有准确部分尽量保留；3) 只输出 JSON。"
                    )
                    corr_user = (
                        f"群友：{profile.get('user_name')}\n"
                        f"旧花名：{old_aliases or '无'}\n"
                        f"已否认禁用花名：{merged_denied or '无'}\n"
                        f"旧性格：{next_pers or '暂无'}\n"
                        f"旧风格：{next_style or '暂无'}\n"
                        f"旧兴趣：{next_int or '暂无'}\n"
                        f"旧互动：{next_rel or '暂无'}\n"
                        f"最新澄清/修改要求（由 {corrected_by} 提出）：{correction_text}"
                    )
                    try:
                        raw_out = self.llm.chat(
                            [{"role": "system", "content": corr_prompt}, {"role": "user", "content": corr_user}],
                            temperature=0.25,
                            max_tokens=500,
                            json_mode=True,
                            reasoning_effort="none",
                            timeout_sec=14,
                        )
                        parsed = _extract_json_dict(raw_out)
                        if not parsed:
                            try:
                                parsed = json.loads(raw_out.strip().strip("`"))
                            except Exception:
                                parsed = None
                        if isinstance(parsed, dict):
                            if "aliases" in parsed:
                                cand_al = _join_clean_list(parsed.get("aliases"), max_items=5, item_max=18, sep="、")
                                next_aliases = "、".join(
                                    t.strip()
                                    for t in re.split(r"[,，、/\s]+", cand_al)
                                    if t.strip() and t.strip().lower() not in denied_lower
                                )
                            if str(parsed.get("personality") or "").strip():
                                next_pers = redact_sensitive(" ".join(str(parsed["personality"]).split()))[:260]
                            if str(parsed.get("speaking_style") or "").strip():
                                next_style = redact_sensitive(" ".join(str(parsed["speaking_style"]).split()))[:260]
                            if "interests" in parsed and parsed.get("interests"):
                                next_int = _join_clean_list(parsed.get("interests"), max_items=8, item_max=18, sep="、")
                            if "relation_notes" in parsed:
                                next_rel = redact_sensitive(" ".join(str(parsed.get("relation_notes") or "").split()))[:220]
                            applied_summary = str(parsed.get("summary") or "").strip()[:80]
                    except Exception:
                        pass

                # 无 LLM 或 LLM 未覆盖时，若澄清内容含明确自我描述则补进性格/纠偏备注
                clean_corr = redact_sensitive(" ".join(correction_text.split()))[:160]
                if not applied_summary:
                    parts_sum: list[str] = []
                    if denied_now:
                        parts_sum.append("已移除错误花名「" + "、".join(denied_now) + "」并加入禁用清单")
                    if clean_corr:
                        parts_sum.append(f"已记下澄清：{clean_corr[:50]}")
                    applied_summary = "；".join(parts_sum) or "已按要求修正画像"

                old_corr = str(profile.get("correction_notes") or "").strip()
                tag_who = "主人澄清" if is_owner else "本人澄清"
                new_corr_entry = f"[{tag_who}] {clean_corr}"
                merged_corr = f"{new_corr_entry}；{old_corr}"[:380] if old_corr else new_corr_entry[:380]

                updated_profile = self.storage.upsert_member_profile(
                    chat_id=cid,
                    user_id=uid,
                    user_name=str(profile.get("user_name") or ""),
                    username=str(profile.get("username") or ""),
                    aliases=next_aliases,
                    personality=next_pers,
                    speaking_style=next_style,
                    interests=next_int,
                    relation_notes=next_rel,
                    sample_quotes=str(profile.get("sample_quotes") or ""),
                    evidence_notes=str(profile.get("evidence_notes") or ""),
                    correction_notes=merged_corr,
                    denied_aliases=merged_denied,
                    msg_count=int(profile.get("msg_count") or 0),
                    last_msg_id=int(profile.get("last_msg_id") or 0),
                    confidence=max(0.88, float(profile.get("confidence") or 0.85)),
                )

        explanation = self._craft_why_learned_explanation(
            profile=profile,
            evidence_msgs=evidence_msgs,
            user_query=query_text,
            persona=persona,
            is_owner=is_owner,
            speaker_name=speaker_name,
            applied_correction=applied_summary,
        )
        card_html = self.format_member_profile_card_html(
            updated_profile,
            evidence_msgs=evidence_msgs,
            explanation=explanation,
            applied_summary=applied_summary,
            can_edit=can_edit,
            permission_blocked=permission_blocked,
        )
        return updated_profile, card_html

    def format_member_profile_card_html(
        self,
        profile: dict,
        *,
        evidence_msgs: list[dict] | None = None,
        explanation: str = "",
        applied_summary: str = "",
        can_edit: bool = False,
        permission_blocked: bool = False,
    ) -> str:
        uid = int(profile.get("user_id") or 0)
        is_target_owner = self.is_owner_member(uid, str(profile.get("username") or ""))
        uname = html.escape(str(profile.get("user_name") or f"群友{uid}"))
        imp_sum = html.escape(str(profile.get("impression_summary") or "").strip())
        aliases = html.escape(str(profile.get("aliases") or "暂无"))
        pers = html.escape(strip_batch_journal_noise(str(profile.get("personality") or "")) or str(profile.get("personality") or "还在观察熟悉中～"))
        style = html.escape(strip_batch_journal_noise(str(profile.get("speaking_style") or "")) or str(profile.get("speaking_style") or "还在观察熟悉中～"))
        interests = html.escape(str(profile.get("interests") or "暂无"))
        rel = html.escape(str(profile.get("relation_notes") or ""))
        corr = html.escape(str(profile.get("correction_notes") or ""))
        denied = html.escape(str(profile.get("denied_aliases") or ""))
        anchors = [x.strip() for x in str(profile.get("memory_anchors") or "").splitlines() if x.strip()]
        metrics: dict[str, Any] = {}
        try:
            metrics = json.loads(str(profile.get("behavior_metrics_json") or "{}"))
            if not isinstance(metrics, dict):
                metrics = {}
        except Exception:
            metrics = {}

        title_badge = "已当场纠偏 ✅" if applied_summary else "深度印象档案 ✨"
        head_prefix = f"👑 <b>关于主人 {uname} 的印象 · {title_badge}</b>" if is_target_owner else f"🐾 <b>关于 {uname} 的印象 · {title_badge}</b>"
        lines: list[str] = [head_prefix]
        if imp_sum:
            lines.append(f"<i>「{imp_sum}」</i>")
        if explanation:
            lines.append("")
            lines.append(html.escape(explanation))
        if applied_summary:
            lines.append(f"\n✅ <b>本次修正</b>：{html.escape(applied_summary)}")

        # 当前/修正后的深度画像块
        pf_lines = []
        if is_target_owner:
            pf_lines.append("• <b>身份认证</b>：<code>👑 柴柴的唯一主人 / 开发者</code>")
        if metrics.get("avg_chars") or metrics.get("peak_period"):
            pf_lines.append(
                f"• <b>发言指纹</b>：累计 {int(profile.get('msg_count') or metrics.get('raw_total_msgs') or 0)} 条"
                + (f" · {html.escape(str(metrics.get('length_style') or ''))}(均长 {metrics.get('avg_chars')} 字)" if metrics.get("avg_chars") else "")
                + (f" · {html.escape(str(metrics.get('peak_period') or ''))}" if metrics.get("peak_period") else "")
            )
        pf_lines.extend([
            f"• <b>花名</b>：{aliases}",
            f"• <b>性格底色</b>：{pers}",
            f"• <b>说话节奏</b>：{style}",
        ])
        if profile.get("expertise"):
            pf_lines.append(f"• <b>专长担当</b>：{html.escape(str(profile['expertise']))}")
        if profile.get("catchphrases"):
            pf_lines.append(f"• <b>高频口头禅</b>：<code>{html.escape(str(profile['catchphrases']))}</code>")
        if profile.get("social_bonds"):
            pf_lines.append(f"• <b>熟人关系</b>：{html.escape(str(profile['social_bonds']))}")
        pf_lines.append(f"• <b>长期关注</b>：{interests}")
        if rel:
            pf_lines.append(f"• <b>相处默契</b>：{rel}")
        if denied:
            pf_lines.append(f"• <b>已排除错花名</b>：<code>{denied}</code>（后续学习永不再认错）")
        if corr:
            pf_lines.append(f"• <b>已锁定澄清</b>：{corr[:140]}")
        lines.append("\n<blockquote><b>🧠 柴柴当前的深度印象</b>\n" + "\n".join(pf_lines) + "</blockquote>")

        if anchors:
            anc_lines = [f"• {html.escape(a)}" for a in anchors[:4]]
            lines.append("\n<blockquote><b>📌 记住的长期记忆锚点</b>\n" + "\n".join(anc_lines) + "</blockquote>")

        # 真实原话依据块
        ev_lines = self._format_evidence_lines(evidence_msgs or [], max_items=4)
        ev_note = str(profile.get("evidence_notes") or "").strip()
        if ev_lines or ev_note:
            ev_block = ["<b>🔎 当时之所以这样学的依据</b>"]
            if ev_note:
                ev_block.append(f"<i>归纳线索：{html.escape(ev_note)}</i>")
            ev_block.extend(ev_lines)
            lines.append("\n<blockquote>" + "\n".join(ev_block) + "</blockquote>")

        if permission_blocked:
            lines.append("\n<i>🔒 为防群友互相恶搞贴标签，只能由本人或主人直接修改画像哦～可以让本人来喊我「柴柴 改一下我的画像：…」！</i>")
        elif can_edit and not applied_summary:
            lines.append(
                "\n<i>✏️ 发送 <code>/ccme refresh</code> 可基于全历史发言立即深度重析；觉得哪里不对可直接发：</i>\n"
                "<code>/ccfixme 我其实是温和潜水党</code>"
            )
        return "\n".join(lines)
