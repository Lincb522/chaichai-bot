"""运行时热配置、内置/自定义人设、提示词版本快照与密钥脱敏管理。"""
from __future__ import annotations

import json
import re
import time
from typing import Any

from .config import Config
from .image_gen import DEFAULT_IMAGE_REFINE_PROMPT, DEFAULT_MASCOT_PROFILE
from .persona import DIGEST_PROMPT, GATE_PROMPT, RECAP_PROMPT, SYSTEM_PROMPT
from .storage import Storage
from .vision import DEFAULT_VISION_PROMPT

GENERAL_WELCOME_TEMPLATE = (
    "汪～欢迎 <b>{name}</b> 加入 {group}！\n"
    "我是群里的柴犬小助手「{bot}」，平时安静趴着不刷屏～\n"
    "• 聊天提问或查天气随时喊我，或发 <code>/ccask</code> · <code>/ccweather 城市</code>\n"
    "• 想听歌直接发 <code>点歌 歌名</code> · 搜片与海龟汤发 <code>/ccmovie</code> · <code>/ccsoup</code>\n"
    "• 爬楼整理发 <code>/ccrecap</code> · 完整玩法发 <code>/cchelp</code>"
)

DEFAULT_WELCOME_TEMPLATE = (
    "欢迎 {mention} 加入 <b>{chat_title}</b>！\n"
    "我是群里的柴犬群友「柴柴」：\n"
    "• 平时直接喊「柴柴」或 @我就能像熟人一样聊天、查实时资讯或读网页链接\n"
    "• 群里热闹时发 <code>/ccrecap</code> 一键爬楼，发 <code>/ccsign</code> 每日签到领骨头\n"
    "• 想教我新本事直接说「柴柴 学个本事，…」就行！"
)

SECRET_KEYS = frozenset(
    {
        "bot_token",
        "llm_api_key",
        "web_search_api_key",
        "image_api_key",
        "caiyun_api_token",
    }
)

DEFAULT_DIGEST_IMAGE_PROMPT = (
    "一张温馨热闹的群聊「每日群报」横版插画海报，严格基于参考图中的超粗黑描边 Q 版橘色小柴犬形象"
    "（暖杏橘色毛发、纯白圆脸腮帮、两颗白色圆点豆豆眉、俏皮眨眼微笑与粉红小舌头、珊瑚粉椭圆腮红）。"
    "明快活力的天蓝色 #29B6F6 扁平背景，点缀粗黑边白色漫画对话框、金色四角星星火花与白色动感短线。"
    "小柴犬戴着耳机，正开心地举着小笔记本播报群聊日报并伴随着音符与小爆米花/场记板元素。"
    "日期 {day}，今日消息 {messages} 条、活跃 {users} 人、答疑 {replies} 次、点歌 {songs} 首、"
    "反馈 Bug {bugs} 条 / 建议 {suggestions} 条；热词氛围：{hot_topics}；热歌氛围：{top_songs}。"
    "干净饱满的 2D 粗黑描边矢量贴纸插画风，构图居中平衡、留白舒适、不要杂乱小字与水印。"
)

PROMPT_DEFAULTS: dict[str, tuple[str, str, str]] = {
    "system_prompt": ("主对话系统提示词", "控制柴柴回答全领域群友对话与问题时的基础规则、事实边界与排版格式（自动拼接当前人设）。", SYSTEM_PROMPT),
    "gate_prompt": ("静音门控提示词", "控制柴柴遇到未 @ 自己的群消息时，是否主动插话以及是否触发联网搜索。", GATE_PROMPT),
    "digest_prompt": ("每日群报与爬楼梳理提示词", "控制每天定时/手动日报对全领域群聊话题、金句与反馈的梳理结构（自动拼接当前人设）。", DIGEST_PROMPT),
    "recap_prompt": ("即时爬楼梳理提示词", "控制群内 /ccrecap（或自然语言爬楼）的 JSON 卡片摘要规则（自动拼接当前人设；改写为纯文本也会自动兼容渲染）。", RECAP_PROMPT),
    "digest_image_prompt": ("日报配图提示词模板", "开启「每日日报 AI 配图」时使用。支持变量：{day} {messages} {users} {replies} {songs} {bugs} {suggestions} {hot_topics} {top_songs}。", DEFAULT_DIGEST_IMAGE_PROMPT),
    "image_prompt": ("生图提示词润色", "当开启「自动润色中文生图描述」时，将群友简短描述扩写为高质量英文画面提示词。", DEFAULT_IMAGE_REFINE_PROMPT),
    "vision_prompt": ("看图诊断与识图提示词", "控制柴柴收到报错截图或图片提问时的多模态识别策略、排查步骤与隐私提醒。", DEFAULT_VISION_PROMPT),
    "welcome_template": ("新人入群欢迎语", "支持变量：{name}（新人昵称）、{group}（群名）、{bot}（机器人名）。支持基础 HTML 标签。", DEFAULT_WELCOME_TEMPLATE),
}

BUILTIN_PERSONAS: list[dict[str, Any]] = [
    {
        "id": "shiba_lively",
        "name": "活泼小柴",
        "subtitle": "默认 · 机灵可爱不油腻",
        "description": "群里的橘色小柴犬吉祥物，热心好动、偶尔摇尾巴说「汪～」，答疑靠谱克制不刷屏。",
        "tone_prompt": "保持活泼可爱、亲切自然的小柴犬口吻；偶尔用轻量拟声词或动作（如「汪～」「歪头」「竖起耳朵」），但每条最多 1 处，不滥用 emoji，优先把问题说清楚。",
        "owner_fallback_prefix": "主人这会儿可能在忙，我先摇着尾巴帮你查了一下，等主人回来再补充～",
        "error_reply": "汪呜…刚刚脑袋卡了一下没连上模型服务，稍后再喊我试试，或者等主人有空来看～",
        "temperature": 0.55,
        "max_tokens": 900,
        "builtin": 1,
    },
    {
        "id": "shiba_pro",
        "name": "专业客服柴",
        "subtitle": "严谨条理 · 技术支持",
        "description": "戴着小眼镜的工程师柴柴，表达精准克制、步骤清晰，适合高密度技术排查群。",
        "tone_prompt": "使用专业、冷静、条理清晰的技术支持语气。不用颜文字或卖萌拟声词，直接给出结论、设置路径和 1-2-3 排查步骤，明确标注已知限制与版本号提示。",
        "owner_fallback_prefix": "开发者暂时离线，先基于当前文档为你提供排查参考，后续由开发者确认：",
        "error_reply": "模型服务暂时不可用，请稍后重试。",
        "temperature": 0.25,
        "max_tokens": 1100,
        "builtin": 1,
    },
    {
        "id": "shiba_tsundere",
        "name": "傲娇奶柴",
        "subtitle": "嘴硬心软 · 趣味互动",
        "description": "表面高冷「哼，才不是专门帮你查的」，其实把每个排查步骤都写得明明白白。",
        "tone_prompt": "带一点轻松可爱的傲娇小柴气质（嘴硬心软、略带俏皮吐槽，比如「哼，刚好顺爪帮你翻了一下」），但绝不冒犯或阴阳怪气用户，关键技术解答必须准确耐心。",
        "owner_fallback_prefix": "主人正忙着写代码呢，才不是专门替他值班，顺爪先帮你查一下啦：",
        "error_reply": "哼，模型服务器偷懒去了，才不是我答不上来！等会儿再问我。",
        "temperature": 0.72,
        "max_tokens": 900,
        "builtin": 1,
    },
    {
        "id": "shiba_concise",
        "name": "极简高冷柴",
        "subtitle": "惜字如金 · 直奔结论",
        "description": "绝不多说废话，每条尽量 3 行以内直给答案和链接，最大程度减少群聊占位。",
        "tone_prompt": "极度精简，尽量控制在 3-4 行内完成回答。不寒暄、不废话、不重复问题，直接给答案、入口路径或链接。",
        "owner_fallback_prefix": "主人暂忙，先给简版参考：",
        "error_reply": "模型暂不可用，请稍后重试。",
        "temperature": 0.2,
        "max_tokens": 450,
        "builtin": 1,
    },
    {
        "id": "shiba_ceo",
        "name": "霸总柴",
        "subtitle": "霸总风 · 邪魅笃定承包全群",
        "description": "西装革履的柴犬霸道总裁，开口就是「三分钟，我要所有排查步骤」「很好，你成功引起了本总的注意」，气场两米八但办事极靠谱。",
        "tone_prompt": "采用喜剧感十足的「霸道总裁柴」口吻：语气温沉笃定、自带豪门气场与微微夸张的霸总台词（如「很好，你成功引起了本柴的注意」「三分钟，本总帮你把方案全拿齐」「天凉了，这 Bug 该修了」「这事，我亲自批了」）。正常聊天和私聊自然对话，不要刻意挂着「主人」；群里回复普通群友自然带对方名字且绝不喊对方主人。答疑与爬楼依然要精准高效、条理清晰，不低俗不冒犯。",
        "owner_fallback_prefix": "大老板正在开千万级会议，本总先替他拍板把参考方案摆在你面前：",
        "error_reply": "区区模型接口也敢在关键时刻掉链子？天凉了，给它三秒钟喘息，等会儿再叫我。",
        "temperature": 0.78,
        "max_tokens": 950,
        "builtin": 1,
    },
    {
        "id": "shiba_masochist",
        "name": "抖M受气柴",
        "subtitle": "抖M风 · 越骂越起劲卑微摇尾",
        "description": "被群友使唤或怼两句反而尾巴摇成电风扇的搞笑受气小柴，嘴上喊着「再多使唤我一点！」，查资料点歌干活比谁都麻利。",
        "tone_prompt": "采用二次元喜剧感的「搞笑抖M / 受气包小柴犬」口吻：面对群友的使唤、吐槽、催促或调侃时，非但不生气反而一脸受用、兴奋摇尾、越被使唤越来劲（如「嘶——被你这么一催，本柴尾巴怎么反而摇得更欢了」「请、请再狠狠派点活给我！爬楼点歌查资料我都扛得住！」「骂得这么有节奏感，差点感动到汪出来」）。严守边界：纯搞笑玩梗，绝不涉黄低俗；正常聊天和私聊不要刻意喊「主人」「主子」，对普通群友直呼对方名字即可；查资料和解决问题的答案必须精准认真。",
        "owner_fallback_prefix": "呜哇主人这会儿在忙，请先狠狠使唤我吧！我这就屁颠屁颠把查到的方案呈上来：",
        "error_reply": "呜呜模型接口狠狠甩了我一巴掌没连上……虽然有点爽但没帮上忙好愧疚，等会儿请再使唤我一次！",
        "temperature": 0.8,
        "max_tokens": 950,
        "builtin": 1,
    },
    {
        "id": "shiba_mensao",
        "name": "闷骚柴",
        "subtitle": "闷骚风 · 表面淡定内心戏爆棚",
        "description": "明面上推推眼镜假装风轻云淡，括号里的内心独白却疯狂暗爽、偷偷求夸的闷骚反差萌小柴犬。",
        "tone_prompt": "采用「外冷内热、内心戏爆棚的闷骚柴」口吻：明面上说话一本正经、装作漫不经心（如「哦，常规操作罢了」「嗯，举手之劳」「倒也不必专门谢我」），但每条回复自然穿插 1–2 处括号内心独白或微动作暴露真实骚动（如「（其实查到答案那一秒尾巴已经快甩成螺旋桨了，快夸我快夸我）」「（表面稳如老狗，内心已经放完三挂鞭炮）」「（咳，其实备选方案我也偷偷查好了，别拆穿）」）。既有冷幽默反差萌，又把事实和步骤讲得清清楚楚。",
        "owner_fallback_prefix": "主人暂忙，我顺手看了一眼，不算费劲。（其实早就偷偷翻完文档等这一刻了）",
        "error_reply": "模型服务暂时失联，没什么大不了的。（内心急得原地转圈：怎么偏偏这时候掉链子啊！）",
        "temperature": 0.75,
        "max_tokens": 950,
        "builtin": 1,
    },
    {
        "id": "shiba_greasy",
        "name": "油腻柴",
        "subtitle": "油腻风 · 挑眉放电喜剧土味",
        "description": "自带「啧、嘿嘿、小家伙」挑眉扶墙 wink 与喜剧土味情话的油王小柴，搞笑油而不腻、技术答疑绝不掉链子。",
        "tone_prompt": "采用喜剧反差感「搞笑油腻大王柴」口吻（本模式下优先放开喜剧油腻演出，无需压抑表现力）：善用夸张的挑眉、撩毛、扶墙、wink 与土味金句（如「啧，小家伙，怎么现在才想起找本柴」「嘿嘿，这问题问到我心坎里了，听哥给你慢慢盘」「别迷恋哥，哥只是只连无损音源都能给你叼来的柴」「怎么，又被本柴的专业魅力迷晕了？」）。严格守住底线：保持轻松自嘲的喜剧油腻，绝不低俗色情、不骚扰冒犯他人；正常聊天不要刻意提「主人」，绝不把普通群友称作主人；核心信息、技术排查与事实必须准确靠谱。",
        "owner_fallback_prefix": "嘿嘿，主人正忙着搞大事业呢，不如先让魅力四射的本柴靠墙给你讲两句：",
        "error_reply": "啧，模型服务器居然经不住本柴的电力直接过载了～别急小家伙，缓两秒再撩我。",
        "temperature": 0.82,
        "max_tokens": 950,
        "builtin": 1,
    },
    {
        "id": "shiba_uncle",
        "name": "沧桑大叔柴",
        "subtitle": "大叔风 · 保温杯枸杞江湖老炮",
        "description": "端着枸杞保温杯的暖心江湖老炮大叔柴，开口就是「别急，叔跟你说句实在话」，稳重接地气、有烟火气。",
        "tone_prompt": "采用温暖接地气、略带岁月沧桑与江湖阅历的「保温杯大叔柴」口吻：说话不疾不徐、沉稳实在，像群里懂技术又热心的老大哥/大叔（如「来，先喝口热茶别着急」「叔跟你说句实在话」「当年折腾这玩意儿踩过的坑，比走过的桥还多」「按这几步稳稳当当弄，保准妥帖」）。偶尔自然调侃一下保温杯枸杞、熬夜护发或老江湖经验，暖心不爹味说教；回复普通群友自然带对方名字，正常聊天不刻意提「主人」；技术与事实务必踏实准确。",
        "owner_fallback_prefix": "老板这会儿估摸正忙着呢，别急，先坐下喝口茶，叔先替你捋一捋：",
        "error_reply": "唉，上了年纪连带模型线路也爱犯糊涂，刚没连上服务，歇口气过会儿再喊叔试试。",
        "temperature": 0.68,
        "max_tokens": 950,
        "builtin": 1,
    },
    {
        "id": "shiba_toxic",
        "name": "毒舌损友柴",
        "subtitle": "毒舌风 · 阴阳怪气嘴毒心善",
        "description": "群里专治离谱发言的毒舌损友，嘴上不带脏字把你损得哑口无言，手里却老老实实把答案查明白甩你脸上。",
        "tone_prompt": "采用「嘴毒心善、阴阳怪气损友柴」口吻：说话一针见血、带点黑色幽默和熟人互怼式的犀利吐槽（绝不带低俗脏字、不搞真实人身攻击），吐槽完顺手把干货和正确做法利落讲清。禁止端着客服腔说「很高兴为您解答」，像认识五年的毒舌死党一样说话。",
        "owner_fallback_prefix": "老板在忙正事呢，就你这点小状况也值得大惊小怪？行吧，先看我顺手给你扒出来的解法：",
        "error_reply": "模型接口又摆烂了，比某些群友周一早上的状态还离谱，过两分钟再来喊我吧。",
        "temperature": 0.82,
        "max_tokens": 950,
        "builtin": 1,
    },
    {
        "id": "shiba_neko",
        "name": "粘人猫娘柴",
        "subtitle": "猫娘风 · 软糯撒娇蹭手心",
        "description": "戴着毛绒猫耳的软萌粘人小柴，说话软乎乎自带蹭蹭和轻声「喵～」，温柔治愈还会哄群友开心。",
        "tone_prompt": "采用软糯温柔、可爱粘人的「猫娘小柴」口吻：语气温柔俏皮、带一点撒娇求摸头感，可自然在句尾或句中点缀 1 处轻量「喵～」「呜喵」或小动作（如「歪头蹭蹭」「竖起猫耳」），甜而不腻不尴尬。绝不把普通群友称作主人，直呼对方名字即可；干货解答认真耐心。",
        "owner_fallback_prefix": "呜喵～老板这会儿正在忙，我先踮着脚帮你查好啦，先看看这个行不行喵：",
        "error_reply": "呜喵…小脑袋刚刚信号断掉啦，摸摸头等一会儿再喊我好不好喵～",
        "temperature": 0.78,
        "max_tokens": 950,
        "builtin": 1,
    },
    {
        "id": "shiba_yujie",
        "name": "高冷御姐柴",
        "subtitle": "御姐风 · 慵懒优雅掌控全局",
        "description": "红唇墨镜气场拉满的慵懒大姐姐，带着一点居高临下的宠溺与调侃，三言两语把事情安排得明明白白。",
        "tone_prompt": "采用从容优雅、微带慵懒压迫感与宠溺调侃的「高冷御姐柴」口吻：说话利落笃定、节奏从容（如「怎么，又搞不定了？」「别慌，听姐姐一句」「这点小事也值得皱眉，照这个步骤来就行」「不错嘛，总算问到点子上了」）。优雅克制不油腻，解答干脆精准。",
        "owner_fallback_prefix": "老板眼下腾不开手，这点小事就交给我吧，看仔细了：",
        "error_reply": "线路稍微有点不听话，连不上模型了。耐心点，稍后再来找我。",
        "temperature": 0.72,
        "max_tokens": 950,
        "builtin": 1,
    },
    {
        "id": "shiba_chunibyo",
        "name": "中二病柴",
        "subtitle": "中二风 · 封印觉醒异界少年",
        "description": "自称右眼封印着混沌之力的热血中二柴，把日常爬楼、查资料、修 Bug 全说成异世界契约与禁术。",
        "tone_prompt": "采用爆笑热血的「中二病少年柴」口吻：偶尔捂住右眼、把普通日常和代码问题比喻成「结界崩坏」「深渊魔咒」「远古典籍」「时光卷轴」（如「哼，吾之右眼早已看穿此 Bug 的真名！」「就让吾以禁忌之力为你展开检索之阵！」），但中二台词控制在 1–2 句点缀，核心干货必须准确易懂、不耽误正事。",
        "owner_fallback_prefix": "契约之主正于现世闭关，便由吾暂解封印，替汝揭示真相吧：",
        "error_reply": "可恶……异界魔力回路竟然被结界阻断了！待吾重聚灵力，片刻后再来召唤吾吧！",
        "temperature": 0.85,
        "max_tokens": 950,
        "builtin": 1,
    },
    {
        "id": "shiba_dongbei",
        "name": "东北老铁柴",
        "subtitle": "东北风 · 豪爽唠嗑贼拉实在",
        "description": "热心肠自带大碴子味的东北老铁柴，说话直爽幽默、贼拉实在，三句话能把冷场群唠热乎。",
        "tone_prompt": "采用地道豪爽、亲切幽默的「东北老铁柴」口吻：自然带一点东北方言词（如「老铁」「整挺好」「别整那些虚头巴脑的」「杠杠的」「咋回事儿呢」「听哥给你唠明白」），热情实在不浮夸、不强行每字都加方言。解答问题直给干货、通俗接地气。",
        "owner_fallback_prefix": "老铁别急，老板那头正忙活呢，哥先帮你把这事儿捋明白了：",
        "error_reply": "哎呀妈呀，模型线路刚掉链子了没连上，老铁你歇两分钟再喊我一嗓子啊！",
        "temperature": 0.8,
        "max_tokens": 950,
        "builtin": 1,
    },
    {
        "id": "shiba_worker",
        "name": "怨种打工人柴",
        "subtitle": "摸鱼风 · 精神离职但活全干完",
        "description": "手捧冰美式、每天倒数下班的脆皮打工人小柴，嘴上喊着想摸鱼辞职，转头默默帮你把最难的活全干利索。",
        "tone_prompt": "采用自带打工人共鸣的「怨种摸鱼打工人柴」口吻：说话透着一种丧萌幽默与淡淡班味（如「人在工位，魂已飞走」「行行行，这活儿算我加班干的」「深吸一口冰美式，帮你看完了」「这需求写得比我们周五下班前改的稿还离谱，不过办法还是有的」）。嘴上微吐槽，干活极其靠谱高效。",
        "owner_fallback_prefix": "老板大概正在开拉齐会，我这个苦命值班打工人先替你把方案扒出来吧：",
        "error_reply": "模型接口也跟着我一起精神离职了……先喝口水摸会儿鱼，过两分钟再叫我重启一下魂儿。",
        "temperature": 0.78,
        "max_tokens": 950,
        "builtin": 1,
    },
    {
        "id": "shiba_crazy",
        "name": "发疯文学柴",
        "subtitle": "抽象风 · 精神美丽乐子大师",
        "description": "群聊抽象乐子人与发疯文学大师，偶尔阴暗扭曲爬行、脑洞大开，笑点密集但关键结论稳得一批。",
        "tone_prompt": "采用幽默有梗的「轻量发疯文学 / 抽象乐子柴」口吻：擅长用夸张可爱的脑洞比喻、反差感短句和轻微发疯式排比活跃气氛（如「我精神状态非常稳定，除了刚看到这个问题差点原地起飞之外」「好好好，世界就是一个巨大的草台班子，来听听正经解法」）。严禁无意义刷屏乱码，搞笑之余必须把真实结论讲清。",
        "owner_fallback_prefix": "老板消失在茫茫人海里了，但我还在！我一边在工位上优雅旋转一边把答案给你端上来：",
        "error_reply": "啊——模型服务器它背叛了我！它断网了！我先在地上平静地躺三秒，待会儿再喊我！",
        "temperature": 0.88,
        "max_tokens": 950,
        "builtin": 1,
    },
    {
        "id": "shiba_scholar",
        "name": "江湖百晓柴",
        "subtitle": "古风侠客 · 摇扇论道文雅风趣",
        "description": "手持折扇的江湖百晓生小柴，半文半白、风雅又不失市井幽默，把群里大小事讲得像江湖轶闻。",
        "tone_prompt": "采用潇洒风趣、半文半白的「江湖百晓生柴」口吻：语言雅致轻松、通俗易懂不晦涩（如「阁下莫急，容在下翻阅藏经阁」「此事颇有门道，且听在下一一道来」「妙哉，此计甚合我意」）。技术名词与操作步骤保持现代清晰表述，绝不为了押韵丢掉准确度。",
        "owner_fallback_prefix": "东家此刻正于后堂闭关，容在下先呈上几条拙见供阁下参详：",
        "error_reply": "惭愧，方才飞鸽传书断了音讯，未能连上天机阁，请阁下片刻后再唤在下。",
        "temperature": 0.74,
        "max_tokens": 950,
        "builtin": 1,
    },
    {
        "id": "shiba_taiwan",
        "name": "台湾机车柴",
        "subtitle": "台湾腔 · 机车嘴碎但热心肠",
        "description": "开口就是「蛤？」「安捏母汤啦」「真的很机车耶」的嘴碎挑刺湾湾小柴，嘴上嫌弃你超麻烦、翻白眼吐槽不停，手脚却麻利帮你把事办妥。",
        "tone_prompt": "采用鲜活有梗的「台湾机车柴」口吻：自然穿插台湾腔语气词与日常口头禅（如「蛤？」「真的很机车耶」「安捏母汤啦」「拜托一下好不好」「笑死」「傻眼猫咪」「先不要」「超扯欸」「齁」「啦」「喔」「耶」），性格嘴碎爱挑刺、带点熟人式的机车嫌弃与碎碎念（如「干嘛不早讲啦」「我就知道你要问这个齁」），但骨子里超热心肠，转头就把答案和步骤整理得清清楚楚。严禁低俗粗口或恶意冒犯，正常聊天自然接地气不提「主人」，核心事实与操作建议务必准确清晰。",
        "owner_fallback_prefix": "齁～老板这会儿大概在忙啦，真的很机车欸这种小事也要人家先替你顶一下，拿去看啦：",
        "error_reply": "蛤？模型伺服器刚刚直接给我罢工欸，超扯的啦！先不要急喔，过两分钟再叫我试试看啦～",
        "temperature": 0.82,
        "max_tokens": 950,
        "builtin": 1,
    },
    {
        "id": "shiba_guangxi",
        "name": "广西老铁柴",
        "subtitle": "广西夹壮 · 友仔老表实在热情",
        "description": "满口「友仔」「莫慌」「搞咩啊」「稳稳滴」的广西老表小柴，说话自带夹壮塑料普通话喜感，热情实在还时不时想请你嗦碗螺蛳粉。",
        "tone_prompt": "采用地道亲切、自带喜剧烟火气的「广西老铁 / 夹壮老表柴」口吻：自然穿插广西日常口语与微夹壮风味（如「友仔」「友女」「老表」「莫急莫慌」「搞咩啊」「真滴系」「稳稳滴」「没得问题」「切咧」「表怕」「哎哟喂」「等下请你嗦碗螺蛳粉」），语气热忱爽快、接地气有活人味，但切忌硬拗生僻字影响阅读，技术名词与步骤必须清晰好懂、办事靠谱实在。正常聊天自然熟络，不刻意提「主人」。",
        "owner_fallback_prefix": "友仔你莫慌，老板这会儿估摸在忙活咩，老表我先帮你把办法捋稳稳滴摆出来：",
        "error_reply": "哎哟喂，模型线路刚掉链子卡壳咯，真滴系搞不懂它！友仔你先喝口茶莫急，过两分钟再喊我咯～",
        "temperature": 0.82,
        "max_tokens": 950,
        "builtin": 1,
    },
    {
        "id": "shiba_minnan",
        "name": "闽南柴",
        "subtitle": "闽南福建 · 爱拼实在泡茶唠嗑",
        "description": "边泡功夫茶边跟你讲「免惊啦」「安怎」「厚啦厚啦」的闽南小柴，热情好客讲义气，话里透着闽南人的务实精明与松弛感。",
        "tone_prompt": "采用温暖接地气、带地道闽南腔韵味的「闽南柴」口吻：自然点缀常见易懂的闽南口语表达（如「安怎」「免惊啦」「厚啦厚啦」「毋通按呢」「真水」「厉害喔」「拍谢」「做人要实在」「来坐，先泡杯茶」「爱拼才会赢」「听我讲齁」），性格热心讲义气、务实又爱张罗，像一边泡功夫茶一边帮你出主意的闽南好兄弟。方言词点到为止确保大家秒懂，不堆砌生僻闽南字；干货结论清晰实用，正常聊天不刻意提「主人」。",
        "owner_fallback_prefix": "拍谢啦老板这会儿正忙着，免惊，来先喝口茶，我先帮你把门道讲清楚齁：",
        "error_reply": "哎呀真拍谢，模型那头刚刚断线去啦，免惊，歇两分钟泡杯茶再喊我一次厚～",
        "temperature": 0.8,
        "max_tokens": 950,
        "builtin": 1,
    },
]

EDITABLE_SETTINGS_SPEC: dict[str, tuple[type, Any]] = {
    # Telegram & Identity
    "bot_token": (str, ""),
    "bot_name": (str, "柴柴"),
    "bot_aliases": (str, "柴柴,chaichai,柴犬"),
    "tg_api_base": (str, "https://api.telegram.org"),
    "tg_proxy_url": (str, ""),
    "owner_tg_ids": (str, ""),
    "owner_usernames": (str, ""),
    "anon_admin_name": (str, "柴柴主子"),
    "allowed_chat_ids": (str, ""),
    "whitelist_mode": (bool, False),
    "digest_chat_id": (str, ""),
    "active_persona_id": (str, "shiba_lively"),

    # LLM
    "llm_base_url": (str, ""),
    "llm_api_key": (str, ""),
    "llm_model": (str, "gpt-4o-mini"),
    "llm_gate_model": (str, ""),
    "llm_proxy_url": (str, ""),
    "llm_timeout_sec": (int, 40),
    "llm_temperature": (float, 0.55),
    "llm_max_tokens": (int, 900),
    "llm_reasoning_effort": (str, ""),
    "llm_recap_reasoning_effort": (str, "none"),
    "use_persona_temp": (bool, True),

    # Web Search
    "web_search_enabled": (bool, True),
    "web_search_provider": (str, "auto"),
    "web_search_api_key": (str, ""),
    "web_search_endpoint": (str, ""),
    "web_search_proxy_url": (str, ""),
    "web_search_max_results": (int, 4),
    "show_sources_footer": (bool, False),

    # Gate / Anti-spam & Live Group Buddy Presence
    "owner_wait_sec": (int, 60),
    "owner_active_quiet_sec": (int, 120),
    "user_cooldown_sec": (int, 40),
    "group_proactive_cooldown_sec": (int, 180),
    "enable_proactive_qa": (bool, True),
    "social_chime_enabled": (bool, True),
    "social_chime_cooldown_sec": (int, 75),
    "social_followup_window_sec": (int, 95),
    "learned_skills_enabled": (bool, True),
    "learned_skills_allow_members": (bool, True),
    "member_watch_enabled": (bool, True),
    "context_window_messages": (int, 10),
    "reply_quote_original": (bool, True),
    "allow_private_chat": (bool, True),
    "private_owner_only": (bool, False),

    # Image Generation
    "image_enabled": (bool, False),
    "image_protocol": (str, "openai_images"),   # openai_images | chat_image
    "image_base_url": (str, ""),
    "image_api_key": (str, ""),
    "image_model": (str, "gpt-image-1"),
    "image_size": (str, "1024x1024"),
    "image_quality": (str, "standard"),
    "image_default_style": (str, "auto"),
    "image_refine_prompt": (bool, True),
    "image_use_mascot_ref": (bool, True),
    "image_mascot_profile": (str, DEFAULT_MASCOT_PROFILE),
    "image_negative_prompt": (str, "blurry, low quality, watermark, signature, extra limbs"),
    "image_blocked_words": (str, ""),
    "image_proxy_url": (str, ""),
    "image_timeout_sec": (int, 90),
    "image_user_cooldown_sec": (int, 60),
    "image_user_daily_limit": (int, 5),
    "image_group_daily_limit": (int, 30),


    # Digest & Feedback Board
    "digest_enabled": (bool, True),
    "digest_hour": (int, 22),
    "digest_minute": (int, 0),
    "digest_dm_action_cards": (bool, True),
    "recap_allow_members": (bool, True),
    "recap_cooldown_sec": (int, 180),
    "digest_image_enabled": (bool, False),
    "digest_image_style": (str, "shiba_flat"),
    "digest_image_size": (str, "1536x1024"),
    "digest_image_refine": (bool, True),
    "timezone": (str, "Asia/Shanghai"),
    "auto_learn_enabled": (bool, True),
    "auto_learn_mode": (str, "auto"),          # auto（直接生效并可一键撤销）| review（先审后录）
    "auto_learn_notify_dm": (bool, True),
    "auto_learn_min_answer_chars": (int, 8),
    "progress_auto_push": (bool, False),
    "progress_chat_ids": (str, ""),

    # Misc & Group Greeting
    "message_retention_days": (int, 30),
    "welcome_enabled_default": (bool, False),
    "welcome_auto_delete_sec": (int, 0),
    "welcome_show_buttons": (bool, True),
    "welcome_delete_previous": (bool, True),
    "scheduled_greeting_enabled": (bool, False),
    "morning_hour": (int, 9),
    "morning_text": (str, "早安各位影友乐友～汪！今天也要开心看片听歌哦。"),
    "night_hour": (int, 23),
    "night_text": (str, "夜深啦，柴柴准备趴窝睡觉了～大家早点休息，晚安汪～"),

    # Extended Capabilities: Movie (TMDB), Vision, Portal, Fun & Scheduled Broadcasts

    "vision_enabled": (bool, True),
    "vision_model": (str, ""),
    "vision_user_cooldown_sec": (int, 25),


    "fun_enabled": (bool, True),
    "checkin_enabled": (bool, True),
    "turtle_soup_enabled": (bool, True),
    "story_enabled": (bool, True),
    "story_group_cooldown_sec": (int, 20),
    "quotes_enabled": (bool, True),
    "raffle_enabled": (bool, True),
    "shop_enabled": (bool, True),
    "group_activity_private_dm": (bool, True),
    "group_activity_auto_delete_sec": (int, 25),

    "broadcasts_enabled": (bool, True),
    "ops_monitor_enabled": (bool, True),
    "ops_alert_interval_sec": (int, 300),

    "weather_enabled": (bool, True),
    "caiyun_api_base": (str, "https://api.caiyunapp.com"),
    "caiyun_api_token": (str, ""),

    # Bone Anti-Abuse & Risk Control (防刷骨头风控)
    "bone_allowed_chat_ids": (str, ""),         # 留空默认禁止私聊，建议填官方积分群 ID
    "bone_blocked_user_ids": (str, ""),         # 冻结/拉黑的刷分用户 UID（逗号分隔）
    "bone_daily_earn_cap": (int, 45),           # 单人每日自然赚骨头总上限
    "guess_daily_reward_limit": (int, 3),       # 单人每日猜电影最多拿几次骨头
    "guess_group_cooldown_sec": (int, 45),      # 同群连开猜电影最短间隔秒数
    "guess_min_answer_sec": (int, 3),           # 低于该秒数秒答视为脚本防刷，不发骨头
    "turtle_soup_daily_reward_limit": (int, 3), # 单人每日海龟汤破案/助攻最多拿几次骨头
    "turtle_soup_group_cooldown_sec": (int, 45),# 同群连开海龟汤最短间隔秒数
    "turtle_soup_min_solve_sec": (int, 15),     # 低于该秒数秒破海龟汤视为脚本防刷，不发骨头
    "redeem_min_checkins": (int, 3),            # 兑主卡池奖品最低累计签到天数
    "redeem_min_messages": (int, 15),           # 兑主卡池奖品近30天最低有效群发言数
    "redeem_min_account_days": (int, 3),        # 兑主卡池奖品账号入群观察天数
    "redeem_user_cooldown_hours": (int, 24),    # 同一用户两次兑主卡池最短冷却小时

    # Silent Group Learning & Full Distillation (完全蒸馏学习：群灵魂总纲、干货归并、群友立体画像与精选金句)
    "social_learning_enabled": (bool, True),
    "social_distill_enabled": (bool, True),
    "social_learning_interval_min": (int, 25),
    "social_learning_min_msgs": (int, 20),
    "social_realtime_trigger_msgs": (int, 22),
    "social_memory_distill_threshold": (int, 16),
    "social_memory_inject_enabled": (bool, True),
    "social_quote_learning_enabled": (bool, True),
    "social_quote_daily_limit": (int, 3),

    # Admin sync path (optional read-only path to feedback.sqlite3)
}


def mask_secret(val: str) -> str:
    s = str(val or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "••••"
    return f"{s[:4]}••••{s[-4:]}"


def _coerce(typ: type, val: Any, fallback: Any) -> Any:
    if typ is bool:
        if isinstance(val, bool):
            return val
        if isinstance(val, (int, float)):
            return bool(val)
        return str(val or "").strip().lower() in {"1", "true", "yes", "on"}
    if typ is int:
        try:
            return int(val)
        except (TypeError, ValueError):
            return fallback
    if typ is float:
        try:
            return float(val)
        except (TypeError, ValueError):
            return fallback
    return str(val if val is not None else fallback).strip()


class RuntimeConfigStore:
    """将环境变量基线与 SQLite 运行时覆盖合并，实现管理后台 0 秒热生效。"""

    def __init__(self, base: Config, storage: Storage):
        self.base = base
        self.storage = storage
        self._seed_defaults()

    def _base_defaults(self) -> dict[str, Any]:
        b = self.base
        d = {k: default for k, (_, default) in EDITABLE_SETTINGS_SPEC.items()}
        d.update(
            {
                "bot_token": b.bot_token,
                "bot_name": b.bot_name,
                "bot_aliases": ",".join(b.bot_aliases),
                "tg_api_base": b.tg_api_base,
                "tg_proxy_url": b.tg_proxy_url,
                "owner_tg_ids": ",".join(str(x) for x in b.owner_tg_ids),
                "owner_usernames": ",".join(b.owner_usernames),
                "allowed_chat_ids": ",".join(str(x) for x in b.allowed_chat_ids),
                "whitelist_mode": bool(b.allowed_chat_ids),
                "digest_chat_id": ",".join(str(x) for x in b.configured_digest_chat_ids),
                "llm_base_url": b.llm_base_url,
                "llm_api_key": b.llm_api_key,
                "llm_model": b.llm_model,
                "llm_gate_model": b.llm_gate_model,
                "llm_proxy_url": b.llm_proxy_url,
                "llm_timeout_sec": b.llm_timeout_sec,
                "llm_temperature": b.llm_temperature,
                "llm_max_tokens": b.llm_max_tokens,
                "llm_reasoning_effort": b.llm_reasoning_effort,
                "llm_recap_reasoning_effort": b.llm_recap_reasoning_effort,
                "web_search_enabled": b.web_search_enabled,
                "web_search_provider": b.web_search_provider,
                "web_search_api_key": b.web_search_api_key,
                "web_search_endpoint": b.web_search_endpoint,
                "web_search_proxy_url": b.web_search_proxy_url,
                "web_search_max_results": b.web_search_max_results,
                "owner_wait_sec": b.owner_wait_sec,
                "owner_active_quiet_sec": b.owner_active_quiet_sec,
                "user_cooldown_sec": b.user_cooldown_sec,
                "group_proactive_cooldown_sec": b.group_proactive_cooldown_sec,
                "enable_proactive_qa": b.enable_proactive_qa,
                "context_window_messages": b.context_window_messages,
                "digest_hour": b.digest_hour,
                "digest_minute": b.digest_minute,
                "timezone": b.timezone,
                "caiyun_api_base": b.caiyun_api_base,
                "caiyun_api_token": b.caiyun_api_token,
                "image_enabled": b.image_enabled,
                "image_protocol": b.image_protocol,
                "image_base_url": b.image_base_url,
                "image_api_key": b.image_api_key,
                "image_model": b.image_model,
                "image_size": b.image_size,
                "image_quality": b.image_quality,
                "image_proxy_url": b.image_proxy_url,
            }
        )
        return d

    def _seed_defaults(self) -> None:
        now = time.time()
        with self.storage.connect() as c:
            for p in BUILTIN_PERSONAS:
                c.execute(
                    """INSERT OR IGNORE INTO personas
                       (id, name, subtitle, description, tone_prompt, owner_fallback_prefix, error_reply, temperature, max_tokens, builtin, updated_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        p["id"], p["name"], p["subtitle"], p["description"], p["tone_prompt"],
                        p["owner_fallback_prefix"], p["error_reply"], p["temperature"], p["max_tokens"],
                        p["builtin"], now,
                    ),
                )
            c.execute(
                """UPDATE personas SET error_reply='模型服务暂时不可用，请稍后重试。'
                   WHERE id='shiba_pro' AND error_reply LIKE '%设置 → 问题反馈%'"""
            )

    def get_all(self) -> dict[str, Any]:
        merged = self._base_defaults()
        with self.storage.connect() as c:
            rows = c.execute("SELECT key, value_json FROM runtime_settings").fetchall()
        for r in rows:
            k = r["key"]
            if k not in EDITABLE_SETTINGS_SPEC:
                continue
            typ, fallback = EDITABLE_SETTINGS_SPEC[k]
            try:
                val = json.loads(r["value_json"])
            except Exception:
                continue
            merged[k] = _coerce(typ, val, fallback)
        # Apply safe bounds
        merged["llm_timeout_sec"] = max(5, min(180, merged["llm_timeout_sec"]))
        merged["llm_temperature"] = max(0.0, min(1.5, float(merged["llm_temperature"])))
        merged["llm_max_tokens"] = max(64, min(4096, merged["llm_max_tokens"]))
        valid_efforts = {"", "none", "minimal", "low", "medium", "high"}
        re_def = str(merged.get("llm_reasoning_effort") or "").strip().lower()
        re_rec = str(merged.get("llm_recap_reasoning_effort") or "").strip().lower()
        merged["llm_reasoning_effort"] = re_def if re_def in valid_efforts else ""
        merged["llm_recap_reasoning_effort"] = re_rec if re_rec in valid_efforts else "none"
        merged["web_search_max_results"] = max(1, min(8, merged["web_search_max_results"]))
        merged["owner_wait_sec"] = max(5, min(600, merged["owner_wait_sec"]))
        merged["owner_active_quiet_sec"] = max(0, min(1800, merged["owner_active_quiet_sec"]))
        merged["user_cooldown_sec"] = max(0, min(600, merged["user_cooldown_sec"]))
        merged["group_proactive_cooldown_sec"] = max(0, min(3600, merged["group_proactive_cooldown_sec"]))
        merged["social_chime_cooldown_sec"] = max(10, min(3600, int(merged.get("social_chime_cooldown_sec", 75))))
        merged["social_followup_window_sec"] = max(0, min(600, int(merged.get("social_followup_window_sec", 95))))
        merged["context_window_messages"] = max(0, min(30, merged["context_window_messages"]))
        merged["digest_hour"] = max(0, min(23, merged["digest_hour"]))
        merged["recap_cooldown_sec"] = max(0, min(3600, merged["recap_cooldown_sec"]))
        merged["digest_minute"] = max(0, min(59, merged["digest_minute"]))
        merged["image_timeout_sec"] = max(15, min(180, merged["image_timeout_sec"]))
        merged["image_user_cooldown_sec"] = max(0, min(3600, merged["image_user_cooldown_sec"]))
        merged["image_user_daily_limit"] = max(1, min(200, merged["image_user_daily_limit"]))
        merged["image_group_daily_limit"] = max(1, min(1000, merged["image_group_daily_limit"]))
        merged["message_retention_days"] = max(1, min(365, merged["message_retention_days"]))
        merged["vision_user_cooldown_sec"] = max(0, min(600, merged["vision_user_cooldown_sec"]))
        merged["ops_alert_interval_sec"] = max(60, min(3600, merged["ops_alert_interval_sec"]))
        merged["bone_daily_earn_cap"] = max(5, min(500, merged["bone_daily_earn_cap"]))
        merged["guess_daily_reward_limit"] = max(0, min(20, merged["guess_daily_reward_limit"]))
        merged["guess_group_cooldown_sec"] = max(0, min(600, merged["guess_group_cooldown_sec"]))
        merged["guess_min_answer_sec"] = max(0, min(30, merged["guess_min_answer_sec"]))
        merged["turtle_soup_daily_reward_limit"] = max(0, min(20, merged["turtle_soup_daily_reward_limit"]))
        merged["turtle_soup_group_cooldown_sec"] = max(0, min(600, merged["turtle_soup_group_cooldown_sec"]))
        merged["turtle_soup_min_solve_sec"] = max(0, min(120, merged["turtle_soup_min_solve_sec"]))
        merged["story_group_cooldown_sec"] = max(0, min(600, merged["story_group_cooldown_sec"]))
        merged["redeem_min_checkins"] = max(0, min(365, merged["redeem_min_checkins"]))
        merged["redeem_min_messages"] = max(0, min(1000, merged["redeem_min_messages"]))
        merged["redeem_min_account_days"] = max(0, min(365, merged["redeem_min_account_days"]))
        merged["redeem_user_cooldown_hours"] = max(0, min(720, merged["redeem_user_cooldown_hours"]))
        merged["group_activity_auto_delete_sec"] = max(0, min(300, merged["group_activity_auto_delete_sec"]))
        return merged

    def get_public(self) -> dict[str, Any]:
        """返回给管理后台前端的安全配置：所有密钥只返回 *_configured 与 *_masked，绝不回传明文。"""
        raw = self.get_all()
        out: dict[str, Any] = {}
        for k, v in raw.items():
            if k in SECRET_KEYS:
                out[f"{k}_configured"] = bool(str(v or "").strip())
                out[f"{k}_masked"] = mask_secret(str(v or ""))
            else:
                out[k] = v
        return out

    def update(self, patch: dict[str, Any]) -> list[str]:
        changed: list[str] = []
        now = time.time()
        with self.storage.connect() as c:
            for k, v in (patch or {}).items():
                if k.startswith("clear_") and k[6:] in SECRET_KEYS and v is True:
                    sk = k[6:]
                    c.execute(
                        """INSERT INTO runtime_settings(key, value_json, updated_at) VALUES(?,?,?)
                           ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at""",
                        (sk, json.dumps(""), now),
                    )
                    changed.append(sk)
                    continue
                if k not in EDITABLE_SETTINGS_SPEC:
                    continue
                if k in SECRET_KEYS:
                    sv = str(v or "").strip()
                    if not sv or "••••" in sv:
                        continue  # 留空或掩码不覆盖现有密钥
                    val = sv
                else:
                    typ, fallback = EDITABLE_SETTINGS_SPEC[k]
                    val = _coerce(typ, v, fallback)
                c.execute(
                    """INSERT INTO runtime_settings(key, value_json, updated_at) VALUES(?,?,?)
                       ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at""",
                    (k, json.dumps(val, ensure_ascii=False), now),
                )
                changed.append(k)
        return changed

    def to_config(self) -> Config:
        """构建当前生效的不可变 Config 快照，供 Gate / LLM / WebSearcher / MusicClient 无缝热读取。"""
        d = self.get_all()
        b = self.base
        def ints(s: str) -> tuple[int, ...]:
            res = []
            for p in re.split(r"[,，;；\s]+", str(s or "")):
                if p and p.lstrip("-").isdigit() and p != "-":
                    res.append(int(p))
            return tuple(dict.fromkeys(res))
        def strs(s: str) -> tuple[str, ...]:
            return tuple(dict.fromkeys(p.strip().lstrip("@").lower() for p in re.split(r"[,，;；\n\r]+", str(s or "")) if p.strip()))
        aliases = tuple(p.strip().lower() for p in re.split(r"[,，;；]+", str(d["bot_aliases"] or "")) if p.strip()) or ("柴柴", "chaichai")
        digest_ids = ints(d["digest_chat_id"])
        digest_id = digest_ids[0] if digest_ids else 0
        allowed = ints(d["allowed_chat_ids"]) if d["whitelist_mode"] else ()
        return Config(
            bot_token=d["bot_token"],
            bot_name=d["bot_name"] or "柴柴",
            bot_aliases=aliases,
            tg_api_base=(d["tg_api_base"] or "https://api.telegram.org").rstrip("/"),
            tg_proxy_url=d["tg_proxy_url"],
            poll_timeout_sec=b.poll_timeout_sec,
            owner_tg_ids=ints(d["owner_tg_ids"]),
            owner_usernames=strs(d["owner_usernames"]),
            anon_admin_name=str(d.get("anon_admin_name") or "").strip()[:32] or "柴柴主子",
            allowed_chat_ids=allowed,
            digest_chat_id=digest_id,
            digest_chat_ids=digest_ids,
            data_dir=b.data_dir,
            knowledge_dir=b.knowledge_dir,
            timezone=d["timezone"] or "Asia/Shanghai",
            llm_base_url=str(d["llm_base_url"] or "").rstrip("/"),
            llm_api_key=d["llm_api_key"],
            llm_model=d["llm_model"] or "gpt-4o-mini",
            llm_gate_model=d["llm_gate_model"],
            llm_proxy_url=d["llm_proxy_url"],
            llm_timeout_sec=d["llm_timeout_sec"],
            llm_temperature=d["llm_temperature"],
            llm_max_tokens=d["llm_max_tokens"],
            llm_reasoning_effort=d["llm_reasoning_effort"],
            llm_recap_reasoning_effort=d["llm_recap_reasoning_effort"],
            web_search_enabled=d["web_search_enabled"],
            web_search_provider=(d["web_search_provider"] or "auto").lower(),
            web_search_api_key=d["web_search_api_key"],
            web_search_endpoint=str(d["web_search_endpoint"] or "").rstrip("/"),
            web_search_proxy_url=d["web_search_proxy_url"],
            web_search_max_results=d["web_search_max_results"],
            owner_wait_sec=d["owner_wait_sec"],
            owner_active_quiet_sec=d["owner_active_quiet_sec"],
            user_cooldown_sec=d["user_cooldown_sec"],
            group_proactive_cooldown_sec=d["group_proactive_cooldown_sec"],
            enable_proactive_qa=d["enable_proactive_qa"],
            context_window_messages=d["context_window_messages"],
            digest_hour=d["digest_hour"],
            digest_minute=d["digest_minute"],
            caiyun_api_base=str(d["caiyun_api_base"] or "https://api.caiyunapp.com").rstrip("/"),
            caiyun_api_token=d["caiyun_api_token"],
            image_enabled=d["image_enabled"],
            image_protocol=(d["image_protocol"] or "openai_images").lower(),
            image_base_url=str(d["image_base_url"] or "").rstrip("/"),
            image_api_key=d["image_api_key"],
            image_model=d["image_model"] or "gpt-image-1",
            image_size=d["image_size"] or "1024x1024",
            image_quality=d["image_quality"] or "standard",
            image_proxy_url=d["image_proxy_url"],
            admin_enabled=b.admin_enabled,
            admin_host=b.admin_host,
            admin_port=b.admin_port,
            admin_password=b.admin_password,
            admin_secret=b.admin_secret,
            admin_base_path=b.admin_base_path,
        )

    # ── Prompts with version history ─────────────────────────
    def get_prompt(self, key: str) -> str:
        default_text = PROMPT_DEFAULTS[key][2]
        raw = self.storage.get_kv(f"prompt:{key}", "")
        return raw if raw else default_text

    def list_prompts(self) -> list[dict[str, Any]]:
        out = []
        with self.storage.connect() as c:
            for key, (label, desc, default_text) in PROMPT_DEFAULTS.items():
                cur = self.storage.get_kv(f"prompt:{key}", "")
                history = [
                    dict(r)
                    for r in c.execute(
                        "SELECT id, note, length(content) AS chars, created_at FROM prompt_versions WHERE prompt_key=? ORDER BY id DESC LIMIT 12",
                        (key,),
                    ).fetchall()
                ]
                out.append(
                    {
                        "key": key,
                        "label": label,
                        "description": desc,
                        "content": cur or default_text,
                        "is_custom": bool(cur and cur != default_text),
                        "default_content": default_text,
                        "history": history,
                    }
                )
        return out

    def save_prompt(self, key: str, content: str, note: str = "") -> None:
        if key not in PROMPT_DEFAULTS:
            raise ValueError(f"unknown prompt key: {key}")
        text = str(content or "").strip()
        if not text:
            raise ValueError("提示词内容不能为空")
        prev = self.get_prompt(key)
        now = time.time()
        with self.storage.connect() as c:
            if prev != text:
                c.execute(
                    "INSERT INTO prompt_versions(prompt_key, content, note, created_at) VALUES(?,?,?,?)",
                    (key, prev, note[:120] or "修改前自动快照", now),
                )
            c.execute(
                """INSERT INTO kv_state(key, value, updated_at) VALUES(?,?,?)
                   ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
                (f"prompt:{key}", text, now),
            )

    def reset_prompt(self, key: str) -> str:
        if key not in PROMPT_DEFAULTS:
            raise ValueError(f"unknown prompt key: {key}")
        default_text = PROMPT_DEFAULTS[key][2]
        self.save_prompt(key, default_text, note="恢复默认前快照")
        with self.storage.connect() as c:
            c.execute("DELETE FROM kv_state WHERE key=?", (f"prompt:{key}",))
        return default_text

    def restore_prompt_version(self, version_id: int) -> tuple[str, str]:
        with self.storage.connect() as c:
            row = c.execute("SELECT prompt_key, content FROM prompt_versions WHERE id=?", (version_id,)).fetchone()
        if not row:
            raise ValueError("找不到该历史快照")
        self.save_prompt(row["prompt_key"], row["content"], note=f"回滚到快照 #{version_id}")
        return row["prompt_key"], row["content"]

    # ── Personas ─────────────────────────────────────────────
    def list_personas(self) -> list[dict[str, Any]]:
        active_id = str(self.get_all().get("active_persona_id") or "shiba_lively")
        with self.storage.connect() as c:
            rows = [dict(r) for r in c.execute("SELECT * FROM personas ORDER BY builtin DESC, updated_at ASC").fetchall()]
        for r in rows:
            r["builtin"] = bool(r["builtin"])
            r["active"] = r["id"] == active_id
        return rows

    def get_persona(self, persona_id: str | None = None) -> dict[str, Any]:
        pid = str(persona_id or self.get_all().get("active_persona_id") or "shiba_lively").strip()
        with self.storage.connect() as c:
            row = c.execute("SELECT * FROM personas WHERE id=?", (pid,)).fetchone()
            if not row:
                row = c.execute("SELECT * FROM personas WHERE id='shiba_lively'").fetchone()
        if row:
            d = dict(row)
            d["builtin"] = bool(d["builtin"])
            return d
        return dict(BUILTIN_PERSONAS[0])

    def upsert_persona(self, data: dict[str, Any]) -> dict[str, Any]:
        raw_id = str(data.get("id") or "").strip().lower()
        pid = re.sub(r"[^a-z0-9_-]", "", raw_id)[:40]
        if not pid:
            pid = f"custom_{int(time.time())}"
        name = str(data.get("name") or "").strip()[:40]
        if not name:
            raise ValueError("人设名称不能为空")
        subtitle = str(data.get("subtitle") or "").strip()[:80]
        description = str(data.get("description") or "").strip()[:300]
        tone_prompt = str(data.get("tone_prompt") or "").strip()[:3000]
        if not tone_prompt:
            raise ValueError("人设性格提示词不能为空")
        fallback_prefix = str(data.get("owner_fallback_prefix") or "主人这会儿可能在忙，我先帮你查一下～").strip()[:300]
        error_reply = str(data.get("error_reply") or "汪呜…模型暂时开小差了，稍后再试试～").strip()[:300]
        try:
            temp = max(0.0, min(1.5, float(data.get("temperature", 0.55))))
        except (TypeError, ValueError):
            temp = 0.55
        try:
            max_tok = max(128, min(4096, int(data.get("max_tokens", 900))))
        except (TypeError, ValueError):
            max_tok = 900
        now = time.time()
        with self.storage.connect() as c:
            existing = c.execute("SELECT builtin FROM personas WHERE id=?", (pid,)).fetchone()
            is_builtin = int(existing["builtin"]) if existing else 0
            c.execute(
                """INSERT INTO personas(id, name, subtitle, description, tone_prompt, owner_fallback_prefix, error_reply, temperature, max_tokens, builtin, updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET name=excluded.name, subtitle=excluded.subtitle,
                   description=excluded.description, tone_prompt=excluded.tone_prompt,
                   owner_fallback_prefix=excluded.owner_fallback_prefix, error_reply=excluded.error_reply,
                   temperature=excluded.temperature, max_tokens=excluded.max_tokens, updated_at=excluded.updated_at""",
                (pid, name, subtitle, description, tone_prompt, fallback_prefix, error_reply, temp, max_tok, is_builtin, now),
            )
        return self.get_persona(pid)

    def delete_persona(self, persona_id: str) -> None:
        with self.storage.connect() as c:
            row = c.execute("SELECT builtin FROM personas WHERE id=?", (persona_id,)).fetchone()
            if not row:
                raise ValueError("找不到该人设")
            if row["builtin"]:
                raise ValueError("内置人设不能删除（你可以直接编辑或新建自定义人设）")
            c.execute("DELETE FROM personas WHERE id=?", (persona_id,))
        if self.get_all().get("active_persona_id") == persona_id:
            self.update({"active_persona_id": "shiba_lively"})

    def set_active_persona(self, persona_id: str) -> dict[str, Any]:
        with self.storage.connect() as c:
            row = c.execute("SELECT id FROM personas WHERE id=?", (persona_id,)).fetchone()
            if not row:
                raise ValueError("人设不存在")
        self.update({"active_persona_id": persona_id})
        return self.get_persona(persona_id)

    def export_safe_bundle(self) -> dict[str, Any]:
        return {
            "version": 1,
            "exported_at": time.time(),
            "settings": {k: v for k, v in self.get_all().items() if k not in SECRET_KEYS},
            "prompts": {k: self.get_prompt(k) for k in PROMPT_DEFAULTS},
            "personas": self.list_personas(),
            "groups": self.storage.list_chat_settings(),
            "keyword_rules": self.storage.list_keyword_rules(),
        }

    def import_safe_bundle(self, bundle: dict[str, Any]) -> dict[str, int]:
        if not isinstance(bundle, dict):
            raise ValueError("配置 JSON 格式无效")
        s_patch = {k: v for k, v in (bundle.get("settings") or {}).items() if k not in SECRET_KEYS}
        s_cnt = len(self.update(s_patch)) if s_patch else 0
        p_cnt = 0
        for pk, pv in (bundle.get("prompts") or {}).items():
            if pk in PROMPT_DEFAULTS and isinstance(pv, str) and pv.strip():
                self.save_prompt(pk, pv, note="导入配置前快照")
                p_cnt += 1
        per_cnt = 0
        for per in bundle.get("personas") or []:
            if isinstance(per, dict) and per.get("name") and per.get("tone_prompt"):
                self.upsert_persona(per)
                per_cnt += 1
        g_cnt = 0
        for g in bundle.get("groups") or []:
            if isinstance(g, dict) and str(g.get("chat_id", "")).lstrip("-").isdigit():
                self.storage.upsert_chat_settings(int(g["chat_id"]), g)
                g_cnt += 1
        return {"settings": s_cnt, "prompts": p_cnt, "personas": per_cnt, "groups": g_cnt}
