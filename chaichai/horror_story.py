"""柴柴深夜故事屋：全网搜集 + 内置精选恐怖悬疑小故事引擎（零第三方依赖 · AI 沉浸讲述 · 防剧透解析）。"""
from __future__ import annotations

from dataclasses import dataclass
import html
import json
import logging
import re
import secrets
import ssl
import threading
import time
from typing import Any
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from .llm import LLMError

log = logging.getLogger("chaichai.story")

STORY_CATEGORIES: dict[str, tuple[str, str]] = {
    "twist": ("细思极恐", "🕵️"),
    "rules": ("规则怪谈", "📜"),
    "urban": ("都市传说", "🌃"),
    "mystery": ("悬疑奇案", "🔍"),
    "micro": ("三句话微恐", "⚡"),
}

STORY_CATEGORY_ALIASES: dict[str, str] = {
    "细思极恐": "twist",
    "反转": "twist",
    "恐怖": "twist",
    "鬼故事": "twist",
    "惊悚": "twist",
    "微恐": "micro",
    "twist": "twist",
    "规则": "rules",
    "规则怪谈": "rules",
    "怪谈": "rules",
    "守则": "rules",
    "rules": "rules",
    "都市": "urban",
    "都市传说": "urban",
    "传说": "urban",
    "灵异": "urban",
    "日本怪谈": "urban",
    "urban": "urban",
    "悬疑": "mystery",
    "推理": "mystery",
    "奇案": "mystery",
    "未解之谜": "mystery",
    "侦探": "mystery",
    "mystery": "mystery",
    "三句话": "micro",
    "短篇": "micro",
    "超短": "micro",
    "极短": "micro",
    "一句话": "micro",
    "两句话": "micro",
    "micro": "micro",
}

_WIKI_SEED_TOPICS: dict[str, tuple[str, ...]] = {
    "urban": (
        "如月车站", "后室", "八尺大人", "电梯游戏", "都市传说列表",
        "玛丽·赛勒斯特号", "裂口女", "花子", "瘦长人", "黑色大丽花",
        "迪亚特洛夫事件", "弗兰南群岛", "切尔诺贝利", "百慕大三角", "九龙城寨",
    ),
    "mystery": (
        "玛丽·赛勒斯特号", "弗兰南群岛灯塔", "迪亚特洛夫事件", "塔曼·舒德案",
        "D·B·库珀", "伏尼契手稿", "蓝可儿死亡事件", "辛德勒", "失踪事件", "悬案",
    ),
    "rules": (
        "后室", "SCP基金会", "都市传说", "怪谈", "阈值空间", "网络怪谈",
    ),
    "twist": (
        "都市传说", "日本怪谈", "四谷怪谈", "聊斋志异", "皿屋敷", "恐怖谷理论",
    ),
    "micro": (
        "恐怖谷理论", "都市传说", "灵异故事", "怪谈",
    ),
}

_GNEWS_QUERIES: dict[str, tuple[str, ...]] = {
    "twist": ("细思极恐 恐怖故事", "悬疑反转 短篇故事", "深夜微恐 怪谈"),
    "rules": ("规则怪谈 短篇", "规则怪谈 守则 悬疑", "网络怪谈 规则"),
    "urban": ("都市传说 怪谈", "日本怪谈 都市传说", "神秘事件 都市传说"),
    "mystery": ("悬疑推理 奇案 未解之谜", "真实悬案 神秘失踪", "悬疑短篇 推理故事"),
    "micro": ("两句话恐怖故事 微恐", "细思极恐 极短故事", "深夜微恐 反转"),
}

_BING_EN_QUERIES: dict[str, tuple[str, ...]] = {
    "twist": ("short scary story twist reddit", "creepypasta short twist story"),
    "rules": ("rules horror story list creepypasta", "night shift rules scary story"),
    "urban": ("creepy urban legend short story", "japanese urban legend horror"),
    "mystery": ("unsolved eerie mystery short story", "creepy disappearance true mystery"),
    "micro": ("two sentence horror best stories", "three sentence horror twist"),
}


@dataclass(frozen=True)
class HorrorStoryEntry:
    story_id: str
    title: str
    category: str
    chill_level: int         # 1~3 惊悚后劲
    body: str
    twist_note: str          # 细思极恐解析（放进 <tg-spoiler>）
    source_label: str = "全网高分精选库"
    source_url: str = ""
    from_web: bool = False

    @property
    def category_label(self) -> str:
        return STORY_CATEGORIES.get(self.category, ("细思极恐", "🕵️"))[0]

    @property
    def category_emoji(self) -> str:
        return STORY_CATEGORIES.get(self.category, ("细思极恐", "🕵️"))[1]

    @property
    def chill_stars(self) -> str:
        n = max(1, min(3, int(self.chill_level)))
        return "🌶️" * n


# ════════════════════════════════════════════════════════════════════
# 内置全网高口碑恐怖悬疑小故事库（精选 5 大流派 · 篇篇有后劲与反转）
# ════════════════════════════════════════════════════════════════════

_BUILTIN_RAW: tuple[tuple[str, str, int, str, str, str], ...] = (
    # ── 细思极恐 / 反转 (twist) ──
    (
        "衣柜里的百叶窗", "twist", 3,
        "独居的林野喜欢睡前刷旧相册。他翻到半个月前在乡下废弃老宅拍的一张窗景照，当时四周明明空无一人。\n\n"
        "他随手把黑漆漆的破窗洞放大到极限，呼吸骤然一滞——那个硬币大小的黑洞里，赫然贴着一只布满血丝、死死盯着镜头的眼睛。\n\n"
        "他浑身发冷，正要删掉照片，手机突然震了一下。陌生号码发来一张刚截下的实时照片，配文只有四个字：「抓到你了。」\n\n"
        "照片的视角，是从他卧室紧闭的衣柜百叶窗缝里往床边拍的。",
        "你以为你在放大照片审视远方的诡异，实际上那道视线早就顺着线索跟进了你的卧室，而此刻他就躲在你触手可及的衣柜里看着你低头看手机。",
        "全网经典微恐精选",
    ),
    (
        "楼梯间的高跟鞋", "twist", 3,
        "深夜加班回家，老式公寓电梯检修，小温只能独自爬楼梯。\n\n"
        "走到三楼转角，身后突然响起古怪的节奏：「哒、哒、咚——哒、哒、咚——」，像高跟鞋和光脚交替落地。她加快脚步，身后的声音也猛然急促起来。\n\n"
        "快到五楼时她没忍住猛一回头，昏暗的声控灯下，一个男人正四肢着地、以极度扭曲的姿势飞快向上爬——他的双手套着高跟鞋，双脚光着，倒转着脑袋朝她咧嘴笑。\n\n"
        "小温魂飞魄散，疯了似的拧开防盗门冲进屋里反锁。靠在门背大口喘气时，客厅黑暗里传来男友温和的声音：「回来得真晚，楼道里好像有什么东西在追你啊？」\n\n"
        "小温僵住了——男友昨天就去外地出差了，而且她今天穿的本来就是平底运动鞋，男人手套着的那双红高跟鞋，一直摆在自家玄关鞋柜里。",
        "双重反转：楼道里的怪人手上套的是她家玄关的鞋，说明屋里早被潜入；而门内黑暗里温和开口的那个人，才是一直守在“安全屋”里等她自投罗网的同伙。",
        "全网经典悬疑精选",
    ),
    (
        "多出来的一双拖鞋", "twist", 2,
        "小苏租下了一间价格便宜得离谱的单身公寓，房东临走时只叮嘱了一句：「晚上十一点以后别往床底看，灰大。」\n\n"
        "第一周相安无事，只是她总觉得每晚睡前放在床边的室内拖鞋，第二天早上鞋尖都会整整齐齐调转 180 度，变成朝向床底的方向。\n\n"
        "周五晚上她特意把拖鞋用手机拍了照，鞋尖冲外摆好，然后假装关灯睡着。半夜两点，她听见床板下方传来极轻的布料摩擦声，接着床头柜上的手机屏幕亮了一下。\n\n"
        "她眯着眼偷看手机提示——智能门锁 App 推送了一条记录：「23:41，屋内反锁已从室内手动解除。」紧接着，她感觉床垫正下方，有什么东西轻轻顶了一下她的后背。",
        "鞋尖朝向床底说明有人一直从床下进出；而门锁在 23:41 从室内手动解开，意味着床底下的人并不是刚进来，而是正在给外面的同伴开门。",
        "全网经典微恐精选",
    ),
    (
        "外卖小票的备注", "twist", 3,
        "独居女生阿禾半夜点了一份夜宵，怕不安全，特意在备注里写：「放门口鞋柜上就行，我男朋友在洗澡，别敲门。」\n\n"
        "二十分钟后，门外传来轻手轻脚放下袋子的声音。她透过猫眼等骑手进电梯后，才小心翼翼开门拿了外卖。\n\n"
        "刚把餐盒放上餐桌，她发现白色热敏纸小票背面，被人用黑色圆珠笔急匆匆写了两行字：\n\n"
        "「别回头看浴室。我刚从你家对楼送完单过来，你浴室的磨砂玻璃里，真的站着一个很高的人影。」",
        "阿禾本来是为了防陌生人编造“男朋友在洗澡”的善意谎言，结果外面的骑手真的在磨砂玻璃里看到了一个一直站在浴室里的陌生人影。",
        "全网高赞都市微恐",
    ),
    (
        "录音笔里的呼吸声", "twist", 2,
        "有梦游困扰的周明买了支声控录音笔放在床头，想听听自己半夜究竟会不会说梦话。\n\n"
        "第一晚录音长达三小时，前两个小时只有均匀的呼吸声。快进到凌晨两点四十分，背景里突然响起一阵极轻的翻页声，接着一个陌生的低哑嗓音贴着麦克风轻声数数：「一、二、三……好了，他睡熟了。」\n\n"
        "周明吓得直接报了警，警察来检查门窗完好无损，笑他是不是电视忘关。送走警察后，周明越想越不对，又把录音笔里那段音频用电脑降噪放大。\n\n"
        "在「他睡熟了」后面三秒，响起的不是脚步声，而是他自己无比清晰的声音回了一句：「今晚换我出来走走吗？」",
        "门窗完好是因为屋里根本没有外人——另一个人格每天趁他熟睡接管身体，而放录音笔监听的计划，对方从第一天就全知道。",
        "全网心理悬疑精选",
    ),
    (
        "照片里的第五个人", "twist", 3,
        "四个大学室友毕业前去深山民宿团建，请路过的山民大爷用拍立得帮他们拍了张四人合照。\n\n"
        "照片显影后，大家笑成一团，只有站在最边上的阿哲脸色刷白——四个人身后那扇黑漆漆的木窗里，竟隐约站着第五个人，正微笑着把双手搭在前面两人的肩膀上。\n\n"
        "室友们安慰他是玻璃反光看花了眼。当晚大暴雨停电，四人挤在一间房里不敢睡，互相聊起照片的事，越聊越怕，干脆借着手机手电筒再把那张拍立得翻出来仔细看。\n\n"
        "手机光打上去的一瞬间，四个人同时发出了尖叫——照片里，窗户后面空空荡荡，可原本四个人的合照，只剩下了三个人，而刚刚站在最边上的阿哲，不见了。\n\n"
        "这时，黑暗的墙角传来阿哲笑嘻嘻的声音：「你们在找我吗？我一直在你们背后呀。」",
        "拍立得并不是拍到了身后的陌生人，而是实时映出了“谁已经被替换掉”的真相——当阿哲从照片里消失的那一刻，坐在房里和他们聊天的就已经不是真正的阿哲了。",
        "全网经典怪谈精选",
    ),
    (
        "凌晨三点的快递柜", "twist", 2,
        "失眠的陆远凌晨三点下楼买烟，路过小区门口空无一人的丰巢快递柜时，屏幕突然自己亮了，「咔哒」一声弹开了最底层一个超大号格口。\n\n"
        "陆远以为系统故障，走过去想顺手帮它合上，却看见格口深处蜷缩着一个穿着红雨衣的小女孩，正抱着膝盖小声发抖：「叔叔，别告诉外面那个人我在这里。」\n\n"
        "陆远心头一紧，刚想问是谁在追她，身后保安亭方向走过来一个提着手电筒的男人，满头大汗地问：「兄弟，看见我女儿了吗？穿红雨衣的，大半夜跟我赌气跑出来了。」\n\n"
        "陆远刚松了口气想指快递柜，余光却扫见男人左手垂在身侧，指缝里正一滴一滴往下渗着深红色的水，而格口里的小女孩拼命朝他摇头，嘴型一字一顿地比划着：\n\n"
        "「他不是我爸爸，我爸爸已经在柜子最里面了。」",
        "前半段让人以为是叛逆小孩和焦急父亲，最后一句口型瞬间把温和日常撕开——快递柜深处藏着遇害的真父亲，而提手电筒找人的正是凶手。",
        "全网悬疑反转精选",
    ),
    (
        "新搬来的楼上邻居", "twist", 2,
        "搬进老小区顶楼下面那层后，沈晴每晚十一点都能听见楼上传来清晰的弹珠滚落声，紧接着是拖曳重物摩擦地板的「沙沙」声，持续十分钟后准时安静。\n\n"
        "她连续忍了两周，实在崩溃，周五晚上直接上楼敲门理论。门开了，是一位慈祥的独居老奶奶，听完后连连道歉：「真对不住姑娘，我老伴腿脚不好，晚上起夜总碰倒孙子的玻璃珠。」\n\n"
        "沈晴不好意思地连说没事便下了楼。次日清晨在电梯口碰见物业大姐，她顺口提起顶楼那对老夫妻挺客气。\n\n"
        "物业大姐手里的拖把「啪」地掉在地上，结结巴巴地说：「姑娘你别吓我……顶楼那户的老两口，三年前就搬去儿子家了，现在那屋一直空着，连水电表都没走过字！」",
        "不仅空房有人，更让人毛骨悚然的是：昨晚开门客客气气跟她道歉的那位“老奶奶”，究竟是谁？",
        "全网都市怪谈精选",
    ),
    (
        "完美的眼科诊所", "twist", 3,
        "小鹿最近视力莫名退化，看世界像隔了一层厚厚毛玻璃，连镜子里的自己都只剩一团模糊轮廓。\n\n"
        "她在老巷深处找到一家评价诡异地满是五星的私家眼科诊所。医生温和地替她戴上沉重的验光架，轻轻转动镜片：「现在呢？往前看，清楚了吗？」\n\n"
        "刹那间世界亮得惊人——墙角剥落的墙皮、空气中浮动的微尘、地板缝里的旧渍纤毫毕现。她惊喜地抬头看向近在咫尺的医生，笑容却瞬间凝固。\n\n"
        "镜片清晰映出的根本不是医生，而是一具眼眶空洞、皮肤灰败的干瘪人影，正用冰凉僵硬的手指替她扶着镜框。\n\n"
        "卷帘门在身后轰然拉下，沙哑的声音贴着耳畔响起：「别摘啊……好不容易把你的眼睛换成我的，看世界是不是清楚多了？」",
        "原本视力模糊是因为旧眼正在衰竭，而清晰到反常的视野，是因为她戴上的根本不是普通镜片，而是诊所“主治医生”亲手换上的眼睛。",
        "全网高分微恐精选",
    ),
    (
        "倒计时的智能手环", "twist", 2,
        "程序员阿杰捡到一块没有品牌的黑色智能手环，屏幕不显示时间，只显示一个精准跳动的倒计时：「00:08:12」。\n\n"
        "他觉得有趣戴在手上，结果倒计时归零那一秒，窗外一声巨响，楼下一棵老槐树恰好被狂风吹断砸瘪了路边空车。紧接着，手环屏幕刷新出新的数字：「00:03:00」。\n\n"
        "三分钟后，厨房烧水壶突然短路冒烟。阿杰瞬间明白了——这手环在精准预告身边即将发生的灾祸！他兴奋地盯着屏幕，看着新倒计时跳出来：「00:00:45」。\n\n"
        "他立刻把家里煤气、电闸全关掉，裹上羽绒服躲进最结实的承重墙卫生间。倒计时走到「00:00:05」时，他长舒一口气，心想这次绝对躲过了。\n\n"
        "屏幕跳到「00:00:01」的瞬间，手环表带骤然收紧，屏幕闪过一行小字：「目标已自行进入封闭空间，执行锁门。」",
        "前两次“巧合灾祸”只是为了诱导他深信预言、主动躲进无处可逃的密闭承重墙卫生间——手环从来不是预警装置，而是执行陷阱。",
        "全网悬疑脑洞精选",
    ),
    # ── 规则怪谈 (rules) ──
    (
        "404 宿舍午夜入住守则", "rules", 3,
        "搬进老校区 404 宿舍第一天，我在门背上发现一张泛黄的打印纸，末尾盖着褪色的宿管章：\n\n"
        "1. 本楼每层只有 401–403 与 405–408，若你在走廊看到 404 门牌，请直接推门进屋，**不要**向任何人询问为什么会有 404。\n"
        "2. 晚上 23:30 熄灯后，无论谁在阳台敲玻璃说忘了带钥匙，请拉紧窗帘装作没听见——404 在四楼，没有外接连廊。\n"
        "3. 如果半夜醒来发现上铺垂下一只手在找手机，可以递给他，但**绝对不能**抬头看他的脸。\n"
        "4. 凌晨两点后若听到宿管大爷查寝喊「404 熄灯」，请立刻钻进被窝并捂住耳朵。本楼的宿管阿姨已经在这里值班十二年了。\n\n"
        "我笑着以为是学长留下的恶作剧，正准备把纸撕掉，宿舍门外忽然响起浑厚的男声：「404 的同学，把门开一下，查寝了。」",
        "规则 4 明确写着本楼宿管一直是“阿姨”，门外自称查寝的浑厚男声就是规则里最致命的伪装者；而规则 1 暗示 404 本身就不存在于正常楼层结构中。",
        "全网规则怪谈精选",
    ),
    (
        "无名便利店夜班员工手册", "rules", 3,
        "高薪应聘了城郊 24 小时便利店夜班，店长交班前塞给我一本被捏皱的蓝色手册，表情前所未有地严肃：\n\n"
        "1. 凌晨 1:00–3:00 之间，店里的冰柜会自动结霜，这是正常现象。但如果你在玻璃门反光里看见**两个自己**站在收银台后，请立刻低头整理货架，直到其中一个人走开。\n"
        "2. 若有穿雨衣的顾客只买一瓶未开封的矿泉水并递给你**三枚湿漉漉的旧硬币**，请照常找零并微笑说「慢走」，切勿在晴天追问他外面有没有下雨。\n"
        "3. 凌晨 2:15 会有一辆白色冷链货车停在门口卸货。**本店每周只在周二白天补货**，如果有人拍打玻璃门让你签收，请立刻关闭收银台顶灯并蹲在柜台下，等车灯彻底消失再起身。\n"
        "4. 天亮 6:00 接班的早班店员左眉有颗黑痣。如果来接班的人长着一张完全一样的脸，却没有那颗痣，请告诉他「店长在仓库等你」，然后头也不回地从正门跑出去。\n\n"
        "我刚读完最后一条，收银台后的墙镜里，我自己的左眉上，不知什么时候多出了一颗黑痣。",
        "最炸裂的规则反转：早班店员的特征出现在了镜子里的“我”脸上——说明此刻被污染、已经不再是原本那个人的，或许正是刚刚接班的自己。",
        "全网规则怪谈精选",
    ),
    (
        "星海海洋馆夜游游客须知", "rules", 3,
        "买到特价夜场票进了星海海洋馆，检票口发了张背面印满红字的入馆须知：\n\n"
        "1. 本馆只有蓝鲸展区、珊瑚隧道与企鹅馆，**不存在「水母镜廊」**。如果指示牌指向水母镜廊，请闭眼倒退十步再睁眼。\n"
        "2. 经过海底隧道时，如果玻璃外的潜水员朝你疯狂摆手并指着你身后，请立刻跟着人群快步离开隧道，**不要回头看玻璃上的倒影**。\n"
        "3. 穿深蓝色制服的是本馆饲养员，穿白色大褂的是馆内医护。如果遇到**穿红色外套**的工作人员主动帮你拍照，请礼貌婉拒并立刻去最近的蓝制服员工身边。\n"
        "4. 请牢记：企鹅不会直立敲玻璃，也不会对你笑。若发现展缸里有一只比同伴高出一倍的“企鹅”正盯着你，请马上离开企鹅馆。\n\n"
        "我正念给同行的朋友听，一抬头却看见海底隧道弧形玻璃外，一个穿红色外套的人没戴任何氧气瓶，正漂在深水里对着我举起相机。",
        "规则 3 的红衣人不仅违背常识出现在了没有氧气瓶的深水缸里，而且他举起相机意味着“已经锁定了你的影像”——此时回头看玻璃倒影，或许会看到另一个自己正站在水里。",
        "全网高赞规则怪谈",
    ),
    (
        "末班 13 号线乘客安全公约", "rules", 2,
        "加班错过末班车，却意外赶上一趟没在电子屏显示的 13 号线加班列车。车门合拢后，车厢广播用带着电流沙沙声的女声播报：\n\n"
        "「欢迎乘坐夜间特别列车，请遵守以下乘车公约：\n"
        "第一，车厢内共有八节，若您发现走过第八节后前方依然有第九节车厢，请立刻原路返回，不要坐下。\n"
        "第二，途经『槐树巷』站时车门会打开三十秒，但站台没有灯光。无论您看到哪位熟人在站台向您招手，**切勿下车**。\n"
        "第三，车厢连接处的电子时钟只能顺时针走字。一旦您看到时间开始倒退，请闭上双眼默数到六十，直到听见列车员的验票铃声。\n"
        "第四，本趟列车为无人驾驶，**车上没有列车员**。」\n\n"
        "广播戛然而止。车厢里的电子钟啪地从 00:14 跳回了 00:13，而我闭上眼睛的第三十秒，耳边响起了一串清脆的金属摇铃声。",
        "第三条要求你闭眼等列车员的验票铃声，第四条立刻揭穿“本车没有列车员”——两条相互矛盾的规则里，有一条是生路，另一条是故意诱导你闭眼等待猎手靠近的致命陷阱。",
        "全网规则怪谈精选",
    ),
    (
        "老小区电梯夜间乘坐须知", "rules", 2,
        "刚搬进 1998 年的老高层，电梯轿厢不锈钢板上贴着一张被透明胶反复粘过的告示：\n\n"
        "1. 本楼地上 18 层，地下 1 层。如果电梯按钮面板上突然亮起「-2」或「19」的按键，请假装没看见，**绝对不要去按取消**。\n"
        "2. 晚上十点后独自乘梯，若楼层停在无人的楼层且门自动打开，门外楼道一片漆黑时，请立刻按关门键，不要探头张望。\n"
        "3. 如果有邻居提着黑色塑料袋上梯并问你「现在几点了」，请回答一个**比实际时间晚一小时**的数字；若他继续追问，请保持沉默直到一楼。\n"
        "4. 电梯镜子只在有人的时候映出人影。如果你站在镜前发现里面空无一人，请立刻按下最近楼层走楼梯回家——**那说明进电梯的不是你**。\n\n"
        "电梯「叮」的一声停在 11 楼。门缓缓滑开，门外空无一人，可电梯超载的蜂鸣声却突然尖锐地响了起来。",
        "电梯明明只有自己一个人，门开了没人进来却触发了超载警报——意味着轿厢里早就挤满了肉眼看不见的“乘客”。",
        "全网经典规则怪谈",
    ),
    (
        "旧书店深夜借阅条例", "rules", 2,
        "雨夜躲进巷尾一家亮着暖黄灯的 24 小时旧书店，柜台玻璃压着一张手写毛笔字的条例：\n\n"
        "1. 书架第三排所有没有署名的灰皮书可以免费翻阅，但**切勿把最后一页读出声**。\n"
        "2. 如果某本书里夹着写有你本人名字的旧车票或借书卡，请立刻合上书放回原位，并在三分钟内离开书店。\n"
        "3. 店内只有老板一人值夜，且老板从不戴眼镜。若你在书架拐角遇见戴金丝眼镜的人主动帮你找书，请不要接过他递来的任何书。\n"
        "4. 凌晨两点整店门会落锁清点藏书，所有留在店里的读者都将自动成为新书的「主角」。\n\n"
        "我鬼使神差抽出一本灰皮书，翻到夹着书签的那一页，上面印着一段栩栩如生的描写：「凌晨一点五十八分，一个躲雨的年轻人正站在第三排书架前，读着关于自己的这一行字。」",
        "书里的文字正在实时记录他的现在，而时间只剩两分钟就到凌晨两点——他已经被选成了下一册藏书的「主角」。",
        "全网规则怪谈精选",
    ),
    # ── 都市传说 / 怪谈 (urban) ──
    (
        "如月车站的末班电车", "urban", 3,
        "深夜十一点四十，莲实搭上平时常坐的私铁回家。可往常七分钟就能到下一站的列车，今晚却在漆黑的隧道里狂奔了整整二十分钟仍未减速。\n\n"
        "车厢里稀稀拉拉的几位乘客全都低头沉睡，怎么叫都叫不醒。终于，列车缓缓停靠在一座极其荒凉的无人小站，斑驳的站牌上写着地图里从未存在过的名字——「如月车站」。\n\n"
        "莲实颤抖着下车在论坛发帖求救，地图定位一片空白，远处黑漆漆的山林里却传来诡异的太鼓与摇铃声。不久，一名仅有一条腿的老伯走来警告她赶紧离开铁轨，随即消失在黑暗中。\n\n"
        "好不容易走出漫长隧道，一辆路过的陌生轿车停下来表示愿意送她回市区。莲实松了口气发了最后一条帖：「终于搭上好心人的车了，只是司机一直沉默着往山里越开越深，我得想办法逃——」\n\n"
        "帖子定格在凌晨三点四十四分，此后再也没有更新过。",
        "改编自全网最著名的日本 2ch 真实直播体都市传说《如月车站》。真正的寒意不在无人车站，而在于当你以为逃离险境坐上“好心人”的车时，才发现那是真正的终点。",
        "全网都市传说经典原型",
    ),
    (
        "后室 Level 0 的潮湿地毯", "urban", 3,
        "加班回家的地下车库角落，阿凯一脚踩空在松动的消防检修口上，却没有摔在水泥地，而是莫名穿过了一堵看似实心的砖墙。\n\n"
        "起身时，手机彻底失去信号，眼前是一眼望不到尽头的泛黄墙纸房间，脚下是散发着霉味的潮湿地毯，头顶的荧光灯发出永不停歇的「嗡嗡」电流声。\n\n"
        "他沿着墙角做了记号走了整整四个小时，推开无数扇一模一样的门，拐过上百个空荡荡的转角，却始终走回原点——只是这一次，墙角原本画着十字记号的地方，被人用指甲划成了一行歪斜的字：\n\n"
        "「别走太快，灯灭的时候，它听得见你的脚步声。」\n\n"
        "话音刚落，头顶绵延数公里的荧光灯，一排接着一排，由远及近地彻底暗了下来。",
        "灵感源自全网现象级阈限空间都市传说《The Backrooms（后室）》。最窒息的不是黑暗，而是熟悉却无限重复的空旷空间里，突然响起第二个脚步声。",
        "全网都市传说精选",
    ),
    (
        "不存在的十四楼", "urban", 2,
        "老城区一栋写字楼的电梯按键面板里，按行业老习惯跳过了 13 和 14，从 12 直接标到了 15。\n\n"
        "可新来的夜班保安老赵巡楼时，发现楼梯间消防通道的铁门上，12 楼往上走一层，门牌明明白白漆着「14F」。他以为是开发商以前留的设备夹层，随手推门想记个巡检本。\n\n"
        "门后根本不是昏暗的管道间，而是一层灯火通明、铺着上世纪九十年代绿色地毯的办公室，几十台笨重的大屁股电脑前坐满了敲键盘的员工，却没有发出半点敲击声。\n\n"
        "最靠近门口的一位白衬衫员工缓缓停下手，转过头冲老赵笑笑：「赵师傅，你比排班表晚到了三十年啊。」\n\n"
        "老赵猛地摔门冲回 12 楼保安室，抖着手翻开柜子里发黄的旧值班簿——1996 年那一页的值班员签名栏里，清清楚楚写着他自己的名字。",
        "这栋楼消失的从来不是一层楼，而是一整段被折叠在楼层夹缝里的时间；而老赵自己，或许早就是旧值班簿里走不出去的那个人。",
        "全网都市怪谈精选",
    ),
    (
        "深夜自动接通的空号", "urban", 2,
        "凌晨一点半，手机屏幕突然亮起，来电显示是一串早已停机注销的旧号码——那是三年前意外去世的发小用过的号。\n\n"
        "阿明心跳如鼓，鬼使神差划开了接听。听筒里没有说话声，只有呼呼作响的雨夜风声和雨刷器来回刮玻璃的「咔哒、咔哒」声，持续了整整二十秒后自动挂断。\n\n"
        "他吓得一夜没合眼，第二天一早把这事当灵异怪谈讲给同事听，还顺手调出通话记录准备截图。可通话记录里干干净净，只有一封系统自动归档的语音信箱。\n\n"
        "点开外放的瞬间，整个办公室鸦雀无声——那段录音背景里清晰地传来他自己昨晚翻身打哈欠的声音，紧接着是一个极轻的耳语：\n\n"
        "「窗帘没拉严实，风太大了，我进来帮你拉上吧。」",
        "那通电话根本不是从远方打来的——对方就在窗外甚至屋内，录下了他的动静并留进了语音信箱。",
        "全网都市传说精选",
    ),
    (
        "雨夜末班 375 路公交", "urban", 2,
        "瓢泼大雨的深夜，刚下晚自习的小陈好不容易拦下一辆车灯昏黄的末班公交。车上除了冷着脸的司机和售票员，只在后排坐着两位穿深色长衫、低头一言不发的乘客。\n\n"
        "开了两站后，坐在前排的一位老大爷忽然起身抓住小陈的胳膊大骂他偷了自己钱包，硬拉着他吵嚷着让司机立刻停车去派出所。\n\n"
        "小陈委屈得脸都红了，被大爷生拉硬拽推下车，眼睁睁看着末班车冒着黑烟绝尘而去。小陈刚想理论，大爷却长长叹了口气松开手：\n\n"
        "「傻孩子，我哪丢什么钱包！刚才车拐弯起风吹起他们裤脚，我亲眼看见后排那两个人——根本没有脚，脚踝以下是飘着的！」\n\n"
        "小陈浑身冷汗直冒，连声向大爷道谢。可当他低头递纸巾给大爷擦雨时，路灯照在积水洼里的倒影上，大爷的脚下，同样空空荡荡。",
        "经典末班车都市传说的二次反转：前面用熟悉的“大爷救命”老套路让你放松警惕，最后一秒积水倒影瞬间把安全感彻底击碎。",
        "全网经典都市传说改编",
    ),
    (
        "电梯里的十楼游戏", "urban", 3,
        "网络上流传着一套「异世界电梯仪式」：独自在十层以上的大楼里，严格按 4—2—6—2—10—5 的顺序按楼层，到达 5 楼时若有一名陌生女子走进电梯，千万不能看她、更不能答话；随后再按 1 楼，如果电梯反而往上去了 10 楼，门开后便是另一个世界。\n\n"
        "不信邪的主播阿泽半夜两点在空无一人的写字楼里架着手机直播测试。一路照做下来风平浪静，直到 5 楼门开——果然走进来一位低着头、怀里抱着红围巾的女子。\n\n"
        "阿泽心跳加速，硬憋着没说话，按下 1 楼。直播间弹幕刷满「剧本！演的！」，可轿厢数字却真的反常地往上跳：6、7、8、9、10。\n\n"
        "门缓缓滑开，门外是一片死寂漆黑的走廊。阿泽头皮发麻想按关门，手机却突然收到后台提示——直播早在 5 楼开门那一刻就已断开，此刻屏幕里还在疯狂滚动的几百条弹幕，全都来自同一个名字：\n\n"
        "「别走呀，你还没回头看我呢。」",
        "真正的恐怖是“你以为屏幕前还有几千名观众陪着你壮胆”，其实早在第 5 楼开门的那一瞬，你就已经被彻底拖出真实世界了。",
        "全网经典都市传说精选",
    ),
    # ── 悬疑奇案 (mystery) ──
    (
        "弗兰南群岛无人灯塔", "mystery", 3,
        "1900 年 12 月，苏格兰外海荒凉的弗兰南群岛灯塔突然熄灭。补给船顶着风浪登岛排查，眼前的一幕让水手们毛骨悚然：\n\n"
        "灯塔大门紧锁，厨房餐桌上还摆着吃到一半的冷肉和土豆，一把椅子翻倒在地，墙上的挂钟停在了同一个时间；三套防水油布雨衣里两套不见了，唯独留下一套——这意味着即使在狂风暴雨里，按规矩至少该留守一人的灯塔，竟然三名经验老道的守塔人同时凭空消失。\n\n"
        "最令人费解的是值班日志的最后三页：12 月 12 日写着「前所未见的狂风暴雨，连最硬汉的同事都在哭泣祈祷」；12 月 15 日最后一行写着「风停了，海平了，上帝保佑一切安好」。\n\n"
        "可气象局核查附近海域记录后却浑身发冷——12 月 12 日到 14 日，弗兰南群岛方圆百里风平浪静，根本没有刮过任何风暴。",
        "取材自真实百年未解海洋奇案「弗兰南群岛灯塔失踪案」。最细思极恐的矛盾在于：天气晴朗风平浪静的日子里，究竟是什么让三名久经风浪的守塔人在日志里写下“前所未见的恐怖风暴”？",
        "全网真实奇案原型",
    ),
    (
        "没有脚印的雪地木屋", "mystery", 2,
        "暴雪夜，富商顾先生被发现反锁死在自家独栋木屋书房里。门窗全部从内部插死，门锁没有撬痕，屋外齐膝深的新雪上干干净净，只有管家清晨报警踩出的一排脚印。\n\n"
        "警方一度怀疑是自杀，直到老刑警蹲在壁炉前捡起半截还没完全融化的细冰针，又抬头看了一眼书房天花板上那根锈迹斑斑的旧暖气管。\n\n"
        "「凶手昨晚根本没离开过这间屋子。」刑警指了指书房墙角那台刚拆封不久、盖着防尘布的巨型实木落地座钟，\n\n"
        "「或者说，他一直躲在钟柜里等雪停。麻烦把钟门打开吧——里面刚漏出来一滩没来得及擦干的雪水。」",
        "经典本格密室反转：屋外的雪地之所以没有离开的脚印，不是凶手会飞，而是凶手此刻依然藏在案发现场里屏息听着警察破案。",
        "全网本格悬疑精选",
    ),
    (
        "监控里的双生影子", "mystery", 2,
        "博物馆深夜失窃，监控却拍到了诡异的一幕：展厅内明明只有一名戴鸭舌帽的盗贼，可高空红外摄像头在洁白大理石地面上，清晰拍下了**两个方向完全不同的人影**。\n\n"
        "保安吓得以为闹鬼，唯有侦探调出展厅平面图看了十秒，冷笑着让人封锁了正上方的中央空调检修天窗：\n\n"
        "「展厅主灯在西侧，盗贼的影子朝东；第二个影子朝北，且边缘发虚——那是因为屋顶通风格栅里一直趴着他的同伙，头顶手电筒斜照下来，把第二个影子投在了展厅地板上。」\n\n"
        "保安猛地抬头看向黑漆漆的通风口——格栅缝隙里，果然有一双惊慌失措的眼睛正死死盯着他们。",
        "看似灵异的“双生影子”，背后是严密的几何光学破绽：头顶暗格里藏着尚未撤离的接应同伙。",
        "全网悬疑推理精选",
    ),
    (
        "空房间里的湿雨伞", "mystery", 2,
        "出差提前一天回家的林先生，推开家门发现客厅空无一人，妻子电话一直关机。可玄关伞桶里，赫然插着一把正滴着雨水的黑色折叠伞——而这座城市上一次下雨，是十分钟前。\n\n"
        "林先生心头一沉，轻手轻脚检查了卧室、厨房和阳台，一个人都没有。就在他以为妻子只是刚下楼倒垃圾时，手机收到一条妻子发来的语音：「亲爱的，我刚落地外地出差酒店，信号差刚开机，明晚才回哦！」\n\n"
        "林先生握着手机的手开始发抖，缓缓低头看向脚边——那把黑伞根本不是妻子的，而沿着伞尖滴落的水渍，正一路笔直延伸向主卧那扇紧紧关着的步入式衣帽间。",
        "妻子人在外地，雨是十分钟前刚下的，湿雨伞的水渍却一路延伸进紧闭的衣帽间——说明刚进门避雨的陌生人此刻正躲在衣帽间里。",
        "全网悬疑微恐精选",
    ),
    (
        "错位时区的求救电话", "mystery", 2,
        "半夜两点，资深接线员小安接到一通杂音极大的求助电话，女孩声音颤抖地说自己被反锁在城东废弃冷库里，手机只剩 2% 电量，外面似乎有脚步声。\n\n"
        "小安立刻通知巡警火速赶往城东冷库，可警察破门搜遍整个废弃园区却空无一人，只在一个生锈铁架下找到一部早已摔碎、停在三年前日期的旧手机。\n\n"
        "警察无奈收队以为是恶作剧。小安回到工位准备注销这起报警工单时，鬼使神差回放了一遍刚才的录音——在女孩挂断前一秒，背景里清脆地响起了**城东火车站每天凌晨两点零五分才会鸣响的货车汽笛**。\n\n"
        "而刚刚进门换班的新同事，正一边擦着沾满铁锈的手套，一边笑着问小安：「听说刚才城东冷库有人报假警？」",
        "旧手机只是障眼法，真实汽笛声证明受害者此刻就在附近另一处冷库；而新同事还没看工单就脱口而出“城东冷库”，瞬间暴露了凶手身份。",
        "全网悬疑推理精选",
    ),
    # ── 三句话微恐 (micro) ──
    (
        "床底下的孩子", "micro", 3,
        "睡前帮六岁的儿子掖好被角，他拉住我的衣袖小声说：「爸爸，帮我看看床底下有没有怪物。」\n\n"
        "我笑着弯腰掀开床单往里一瞧，却瞬间僵在原地——我的儿子正浑身发抖地缩在床底最深处，指着床铺的方向带着哭腔说：「爸爸，床上躺着的那个人，长得和我一模一样。」",
        "全网最封神的欧美两句话恐怖故事经典。当你低头安抚孩子时，才惊觉刚才亲手掖好被角的，根本不是你的孩子。",
        "全网高分微恐经典",
    ),
    (
        "镜子慢了半拍", "micro", 3,
        "加班到凌晨两点洗脸提神，我抬头看着卫生间镜子里疲惫的自己，习惯性闭眼揉了揉太阳穴。\n\n"
        "揉完睁眼的刹那，我清清楚楚看见镜子里的「我」，比现实中的我慢了半秒才缓缓睁开眼睛，并且嘴角还来不及收回那抹冷笑。",
        "镜子里的倒影拥有了独立延迟与表情——当你盯着它时，它也在模仿着扮演你。",
        "全网两句话微恐精选",
    ),
    (
        "深夜自拍", "micro", 3,
        "独居的我早上醒来翻看手机相册，惊讶地发现凌晨三点半多出了十几张自己熟睡时的特写照片。\n\n"
        "最让我头皮发麻的不是门锁完好无损，而是最后一张照片里，镜头离我的脸只有十厘米，画面角落清晰映出一只正轻轻抚摸我额头的手。",
        "全网高赞两句话微恐：门锁完好说明潜入者有钥匙，或者从未离开过这个房间。",
        "全网两句话微恐精选",
    ),
    (
        "最后一个关灯的人", "micro", 2,
        "作为公司加班最晚的员工，我每天离开前都会仔细检查空无一人的办公区，顺手拍下门口的总灯开关。\n\n"
        "今天刚按下开关陷入漆黑，黑暗深处的茶水间忽然响起了一声清晰的叹气：「你怎么又这么早关灯呀，我还差两页报表呢。」",
        "你以为整层楼只剩自己一个人，其实角落里一直有人陪你加着班。",
        "全网职场微恐精选",
    ),
    (
        "敲玻璃的声音", "micro", 3,
        "半夜我被一阵「笃、笃、笃」的清脆敲击声吵醒，迷迷糊糊以为是风吹树枝拍打卧室玻璃窗。\n\n"
        "直到我彻底清醒翻身坐起，才突然意识到两件事——我家住在二十八楼没有树，而且那敲击声，是从**落地穿衣镜里面**传出来的。",
        "双重反常识击穿：28 楼没有树，声音来源根本不是窗外，而是屋内镜子的另一侧。",
        "全网经典微恐精选",
    ),
    (
        "全家福里的砂锅", "micro", 3,
        "妈妈拿着刚洗好的拍立得照片笑盈盈地递给小女儿看，小女儿数了数照片上的人，歪着头问：「妈妈，照片里怎么只有你和我，爸爸去哪啦？」\n\n"
        "妈妈温柔地摸摸女儿的头发，指了指餐桌上正咕嘟咕嘟冒着热气的砂锅：「傻孩子，爸爸不就在那里面吗？」",
        "全网流传最广的极短细思极恐微故事：最温柔的家庭口吻，说出最冰冷毛骨悚然的真相。",
        "全网经典微恐精选",
    ),
    (
        "语音里的第三个人", "micro", 2,
        "异地恋的女友睡前给我发来一条五秒的晚安语音，温柔地说：「亲爱的晚安，我关灯睡啦。」\n\n"
        "我戴着降噪耳机单曲循环准备入睡，却在第四秒的静音底噪里，听见一个粗哑的男声在极近处轻轻嘘了一声：「别出声，他还没挂。」",
        "降噪耳机放大了原本听不清的细微底噪——房间里不止女友一个人，而对方正躲在近处屏息盯着她发完这条语音。",
        "全网微恐经典精选",
    ),
    (
        "窗户上的雾气", "micro", 2,
        "寒冬深夜，我裹着毯子靠在书桌前喝热茶，看着窗玻璃上自己呼出的白雾慢慢凝成水珠。\n\n"
        "忽然，一道瘦长的指印从玻璃**外侧**缓缓划开白雾，在二十二楼的高空窗面上，工工整整写下两个字：「好冷。」",
        "雾气在室内，指痕却划在二十二楼的玻璃外侧——谁正贴在几十米高的外墙上看着暖烘烘的屋内？",
        "全网经典微恐精选",
    ),
    (
        "门缝里的眼睛", "micro", 3,
        "独自在家上厕所忘了锁门，突然发现门缝外面透进来一道微弱的影子，似乎有谁正屏息贴在门外。\n\n"
        "我强装镇定低头往门底缝隙看去——空荡荡的走廊里什么也没有，直到我缓缓抬头看向门框最上方，才对上一双倒挂在门楣上、死死盯着我的眼睛。",
        "人的视觉习惯总是先看门缝和地面，却忘了真正致命的凝视，往往来自头顶最意想不到的高处。",
        "全网高赞微恐精选",
    ),
    (
        "病床上的呼唤", "micro", 2,
        "车祸昏迷三个月后，我终于听见医生惊喜地大喊「他醒了」，紧接着母亲扑在床边泣不成声地叫着我的小名。\n\n"
        "我拼命想睁开眼睛回应她，可当我终于看清病房里的一切时，却发现自己正飘在天花板角落，冷冷地看着病床上那个缓缓睁开眼的「我」，对母亲露出一个我从未有过的诡异微笑。",
        "醒过来的并不是真正的自己——灵魂飘在天花板旁观，看着另一股意识堂而皇之地接管了自己的身体和家人。",
        "全网经典反转微恐",
    ),
)

BUILTIN_STORIES: tuple[HorrorStoryEntry, ...] = tuple(
    HorrorStoryEntry(
        story_id=f"builtin:{idx:03d}",
        title=row[0],
        category=row[1],
        chill_level=row[2],
        body=row[3],
        twist_note=row[4],
        source_label=row[5],
        from_web=False,
    )
    for idx, row in enumerate(_BUILTIN_RAW, 1)
)


# ════════════════════════════════════════════════════════════════════
# 全网多源实时搜集器（零第三方依赖 · 实测线上可用多通道）
# ════════════════════════════════════════════════════════════════════

def _build_http_opener(proxy_url: str = "") -> urllib.request.OpenerDirector:
    ctx = ssl.create_default_context()
    handlers: list = [urllib.request.HTTPSHandler(context=ctx)]
    p = str(proxy_url or "").strip()
    if p:
        handlers.insert(0, urllib.request.ProxyHandler({"http": p, "https": p}))
    else:
        handlers.insert(0, urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


def _fetch_zh_wiki_seeds(query: str, *, proxy_url: str = "", limit: int = 4) -> list[dict[str, str]]:
    """从中文维基百科公开 API 拉取真实都市传说、怪谈与悬疑奇案原型。"""
    url = (
        "https://zh.wikipedia.org/w/api.php?action=query&generator=search"
        f"&gsrsearch={urllib.parse.quote(query)}&gsrlimit={max(2, min(8, limit))}"
        "&prop=extracts|info&inprop=url&exintro=1&explaintext=1&format=json"
    )
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "ChaiChaiBot/1.0", "Accept": "application/json"},
    )
    try:
        with _build_http_opener(proxy_url).open(req, timeout=7) as resp:
            data = json.loads(resp.read(256 * 1024).decode("utf-8", errors="replace"))
    except Exception as exc:
        log.debug("story wiki fetch failed: %s", type(exc).__name__)
        return []
    pages = ((data.get("query") or {}).get("pages") or {}).values()
    out: list[dict[str, str]] = []
    for pg in pages:
        title = str(pg.get("title") or "").strip()
        extract = " ".join(str(pg.get("extract") or "").split())[:420]
        link = str(pg.get("fullurl") or "").strip()
        if title and len(extract) >= 40:
            out.append({"title": title, "snippet": extract, "url": link, "source": "中文维基百科"})
    return out


def _fetch_google_news_rss(query: str, *, proxy_url: str = "", limit: int = 6) -> list[dict[str, str]]:
    """从公开 Google News 中文 RSS 拉取全网最新悬疑/怪谈/都市传说题材线索。"""
    url = (
        "https://news.google.com/rss/search?"
        f"q={urllib.parse.quote(query)}&hl=zh-CN&gl=CN&ceid=CN:zh-Hans"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; ChaiChaiBot/1.0)"})
    try:
        with _build_http_opener(proxy_url).open(req, timeout=7) as resp:
            raw = resp.read(256 * 1024).decode("utf-8", errors="replace")
        root = ET.fromstring(raw)
    except Exception as exc:
        log.debug("story google news rss failed: %s", type(exc).__name__)
        return []
    out: list[dict[str, str]] = []
    for it in root.findall("./channel/item")[: max(3, limit * 2)]:
        title = " ".join((it.findtext("title") or "").split())[:140]
        link = (it.findtext("link") or "").strip()
        src = (it.findtext("source") or "全网资讯").strip()
        if not title or len(title) < 6:
            continue
        out.append({"title": title, "snippet": title, "url": link, "source": src})
        if len(out) >= limit:
            break
    return out


def _fetch_bing_en_rss(query: str, *, proxy_url: str = "", limit: int = 4) -> list[dict[str, str]]:
    """从国际 Bing 公开 RSS 搜集海外高分微恐/Creepypasta 故事原型。"""
    url = "https://www.bing.com/search?format=rss&q=" + urllib.parse.quote_plus(query)
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"},
    )
    try:
        with _build_http_opener(proxy_url).open(req, timeout=7) as resp:
            raw = resp.read(256 * 1024).decode("utf-8", errors="replace")
        root = ET.fromstring(raw)
    except Exception as exc:
        log.debug("story bing en rss failed: %s", type(exc).__name__)
        return []
    out: list[dict[str, str]] = []
    for it in root.findall("./channel/item")[: limit + 3]:
        title = " ".join((it.findtext("title") or "").split())[:140]
        desc = " ".join((it.findtext("description") or "").split())[:300]
        link = (it.findtext("link") or "").strip()
        if title and len(desc) >= 35:
            out.append({"title": title, "snippet": desc, "url": link, "source": "海外微恐怪谈库"})
        if len(out) >= limit:
            break
    return out


def collect_web_story_materials(
    *,
    category: str = "",
    topic: str = "",
    web_searcher: Any = None,
    proxy_url: str = "",
) -> list[dict[str, str]]:
    """聚合多路全网公开源搜集恐怖悬疑故事灵感素材（Tavily/Bocha/SearXNG + 中文维基 + Google News RSS + 海外怪谈 RSS）。"""
    cat = category if category in STORY_CATEGORIES else "twist"
    clean_topic = " ".join(str(topic or "").strip().split())[:40]
    materials: list[dict[str, str]] = []

    # 1. 若用户配置了高级搜索源（Tavily / Bocha / SearXNG），优先直连全网搜
    if web_searcher is not None and getattr(web_searcher, "active_provider", "off") in {"tavily", "bocha", "searxng"}:
        q = f"{clean_topic} 恐怖悬疑 细思极恐 短篇故事" if clean_topic else f"{STORY_CATEGORIES[cat][0]} 恐怖悬疑 经典短篇小故事"
        try:
            for r in web_searcher.search(q, max_results=5):
                if r.title and r.snippet:
                    host = urllib.parse.urlsplit(r.url).netloc or "全网检索"
                    materials.append({"title": r.title, "snippet": r.snippet, "url": r.url, "source": host})
        except Exception as exc:
            log.debug("story web_searcher failed: %s", exc)

    # 2. 中文维基百科（真实都市传说、世界各地奇案、经典怪谈详实原型）
    if len(materials) < 4:
        wiki_seeds = _WIKI_SEED_TOPICS.get(cat, _WIKI_SEED_TOPICS["urban"])
        wiki_q = f"{clean_topic} 都市传说 怪谈" if clean_topic else wiki_seeds[secrets.randbelow(len(wiki_seeds))]
        materials.extend(_fetch_zh_wiki_seeds(wiki_q, proxy_url=proxy_url, limit=3))

    # 3. Google News 公开中文 RSS（全网最新怪谈/推理/悬疑讨论热点）
    if len(materials) < 5:
        gn_pool = _GNEWS_QUERIES.get(cat, _GNEWS_QUERIES["twist"])
        gn_q = f"{clean_topic} 怪谈 OR 悬疑故事" if clean_topic else gn_pool[secrets.randbelow(len(gn_pool))]
        materials.extend(_fetch_google_news_rss(gn_q, proxy_url=proxy_url, limit=3))

    # 4. 海外微恐/怪谈公开 RSS（英文原汁原味微恐灵感）
    if len(materials) < 4 and not clean_topic:
        en_pool = _BING_EN_QUERIES.get(cat, _BING_EN_QUERIES["twist"])
        en_q = en_pool[secrets.randbelow(len(en_pool))]
        materials.extend(_fetch_bing_en_rss(en_q, proxy_url=proxy_url, limit=2))

    # 去重
    seen: set[str] = set()
    unique: list[dict[str, str]] = []
    for m in materials:
        k = m.get("title", "").lower()[:40]
        if k and k not in seen:
            seen.add(k)
            unique.append(m)
    return unique[:6]


_STORY_LLM_SYSTEM_PROMPT = """你是一位极具画面感与节奏把控力的深夜恐怖悬疑讲书人（柴柴）。
你会拿到从全网搜集来的真实怪谈/都市传说/悬疑奇案参考素材（或指定主题词），请基于素材灵感，用极具代入感的中文创作或精编一篇**高质量、后劲十足、结尾有反转的恐怖悬疑小故事**。

必须输出**严格 JSON**（不要 Markdown 代码块、不要任何多余文字）：
{
  "title": "不超过16字的吸睛故事标题（不带书名号）",
  "category": "twist | rules | urban | mystery | micro",
  "chill_level": 1到3的整数,
  "body": "完整故事正文（用 \\n\\n 分 3~5 个紧凑自然段；普通流派 260~480 字；若要求三句话微恐 micro 则严格控制在 2~4 句、120 字内；节奏层层递进、结尾一击封喉）",
  "twist_note": "35~90字的「细思极恐解析」，点破正文里最让人头皮发麻的隐蔽伏笔或反转真相",
  "source_note": "简短说明灵感来源（例如：改编自全网都市传说《xxx》 / 全网搜集整理）"
}

创作铁律（100% 遵守）：
1. **氛围取胜、严守底线**：靠心理压迫、反常识细节、时空错位、规则矛盾和精妙反转制造鸡皮疙瘩；严禁过度血腥虐杀、低俗色情、宣扬自残或真实违禁内容。
2. **绝不串台**：严禁出现群管、客服、系统指令等出戏词汇。
3. **不重复旧题**：绝对不要照抄下面给的【本群近期已讲过标题】里的故事。
4. **中文精炼流畅**：不要写成流水账或百科科普，要像深夜压低声音讲故事一样身临其境。"""


def _parse_story_json(raw: str, fallback_cat: str, default_source: str, default_url: str) -> HorrorStoryEntry | None:
    txt = str(raw or "").strip()
    if not txt:
        return None
    m_f = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", txt, re.S | re.I)
    if m_f:
        txt = m_f.group(1)
    else:
        li, ri = txt.find("{"), txt.rfind("}")
        if li != -1 and ri > li:
            txt = txt[li : ri + 1]
    try:
        d = json.loads(txt)
    except Exception:
        return None
    if not isinstance(d, dict):
        return None
    title = str(d.get("title") or "").strip("《》「」\"' ").strip()[:32]
    body = str(d.get("body") or "").strip()
    twist = str(d.get("twist_note") or "").strip()[:180]
    cat = str(d.get("category") or fallback_cat).strip().lower()
    if cat not in STORY_CATEGORIES:
        cat = fallback_cat if fallback_cat in STORY_CATEGORIES else "twist"
    try:
        chill = max(1, min(3, int(d.get("chill_level") or 2)))
    except (TypeError, ValueError):
        chill = 2
    src_note = str(d.get("source_note") or default_source or "全网实时搜集整理").strip()[:48]
    if not title or len(body) < 45 or not twist:
        return None
    return HorrorStoryEntry(
        story_id=f"web:{secrets.token_hex(4)}",
        title=title,
        category=cat,
        chill_level=chill,
        body=body[:1600],
        twist_note=twist,
        source_label=src_note,
        source_url=default_url,
        from_web=True,
    )


def generate_web_horror_story(
    llm: Any,
    *,
    category: str = "",
    topic: str = "",
    materials: list[dict[str, str]],
    recent_titles: list[str] | None = None,
    persona_tone: str = "",
) -> HorrorStoryEntry | None:
    """结合全网搜集到的素材由 LLM 现场创作/精编恐怖悬疑小故事；超时或不可用返回 None 自动兜底内置库。"""
    if not llm or not getattr(llm, "ready", False):
        return None
    cat = category if category in STORY_CATEGORIES else "twist"
    cat_name = STORY_CATEGORIES[cat][0]
    mat_lines: list[str] = []
    first_src = "全网实时搜集整理"
    first_url = ""
    for i, m in enumerate(materials[:5], 1):
        if i == 1:
            first_src = f"全网搜集 · {m.get('source') or '公开资料'}"
            first_url = str(m.get("url") or "")
        mat_lines.append(f"[{i}] ({m.get('source', '全网')}) {m.get('title', '')}\n摘要：{m.get('snippet', '')}")
    mat_block = "\n\n".join(mat_lines) if mat_lines else "（暂未拉取到外部摘要，请结合全球最经典的都市传说/规则怪谈/反转微恐原型创作一个原创感极强的新故事）"
    avoid_block = "、".join(recent_titles[-15:]) if recent_titles else "无"

    sys_p = _STORY_LLM_SYSTEM_PROMPT
    if persona_tone:
        sys_p += f"\n\n【柴柴人设参考（仅用于微调口吻张力，正文主体仍保持悬疑沉浸感）】\n{persona_tone[:180]}"

    user_p = (
        f"【目标流派】{cat_name}（category 填 {cat}）\n"
        + (f"【用户指定题材/关键词】{topic}\n" if topic else "")
        + f"【本群近期已讲过（绝对不要重复）】{avoid_block}\n\n"
        f"【全网实时搜集参考素材】\n{mat_block}\n\n"
        "请只输出严格 JSON。"
    )
    t0 = time.monotonic()
    try:
        gate_model = getattr(getattr(llm, "config", None), "effective_gate_model", None) or None
        raw = llm.chat(
            [
                {"role": "system", "content": sys_p},
                {"role": "user", "content": user_p},
            ],
            model=gate_model,
            temperature=0.85,
            max_tokens=950,
            json_mode=True,
            reasoning_effort="none",
            timeout_sec=18,
            retry_on_timeout=False,
        )
        parsed = _parse_story_json(raw, cat, first_src, first_url)
        if parsed is not None:
            log.info("horror story web+llm ok (%.2fs, cat=%s, title=%s)", time.monotonic() - t0, parsed.category, parsed.title)
            return parsed
        log.warning("horror story llm invalid json (%.2fs), fallback builtin", time.monotonic() - t0)
    except (LLMError, Exception) as exc:
        log.warning("horror story llm fallback builtin (%.2fs): %s", time.monotonic() - t0, exc)
    return None


def parse_story_arg(arg: str) -> tuple[str, str, bool]:
    """解析命令/自然语言参数，返回 (category, topic, force_web)。"""
    raw = " ".join(str(arg or "").strip().split())
    if not raw:
        return "", "", False
    low = raw.lower()
    force_web = any(w in low for w in ("全网", "搜集", "现搜", "联网", "搜个", "搜一个", "web", "online", "原创", "新编"))
    cleaned = re.sub(r"(?:全网|搜集|现搜|联网|搜个|搜一个|web|online|原创|新编)", " ", raw, flags=re.I)
    cleaned = " ".join(cleaned.split()).strip()

    cat = ""
    topic_parts: list[str] = []
    for tok in cleaned.split():
        tl = tok.lower()
        matched_cat = ""
        for alias, ck in STORY_CATEGORY_ALIASES.items():
            if tl == alias or (len(alias) >= 2 and alias in tl and len(tl) <= len(alias) + 2):
                matched_cat = ck
                break
        if matched_cat and not cat:
            cat = matched_cat
        else:
            topic_parts.append(tok)
    topic = " ".join(topic_parts).strip("的关于 ")[:32]
    if topic:
        force_web = True
    return cat, topic, force_web


def pick_builtin_story(*, category: str = "", exclude_ids: set[str] | None = None) -> HorrorStoryEntry:
    excl = exclude_ids or set()
    cat = category if category in STORY_CATEGORIES else ""
    pool = [s for s in BUILTIN_STORIES if (not cat or s.category == cat) and s.story_id not in excl]
    if not pool and cat:
        pool = [s for s in BUILTIN_STORIES if s.category == cat]
    if not pool:
        pool = [s for s in BUILTIN_STORIES if s.story_id not in excl] or list(BUILTIN_STORIES)
    return pool[secrets.randbelow(len(pool))]


# ════════════════════════════════════════════════════════════════════
# Telegram HTML 卡片渲染（支持 <tg-spoiler> 点击揭晓细思极恐解析）
# ════════════════════════════════════════════════════════════════════

def is_horror_story_bot_text(text: str) -> bool:
    """判断一条消息是否为柴柴深夜故事屋输出（兼容截断后的前缀片段），供普通问答上下文隔离。"""
    s = str(text or "")
    return "柴柴深夜故事屋" in s and ("后劲 " in s or "细思极恐解析" in s or "《" in s)


def _render_story_paragraph_html(text: str) -> str:
    escaped = html.escape(text)
    return re.sub(r"\*\*([^\*\n]{1,60})\*\*", r"<b>\1</b>", escaped)


def format_horror_story_html(entry: HorrorStoryEntry, *, user_name: str = "") -> str:
    mode_badge = "🌐 全网搜集" if entry.from_web else "📚 典藏精选"
    paragraphs = [p.strip() for p in str(entry.body or "").split("\n") if p.strip()]
    body_html = "\n\n".join(_render_story_paragraph_html(p) for p in paragraphs)
    src_tail = f"来源：{html.escape(entry.source_label)}"
    if entry.source_url and entry.source_url.startswith(("http://", "https://")):
        src_tail += f' · <a href="{html.escape(entry.source_url, quote=True)}">参考原型 ↗</a>'
    lead_user = f"  ·  <i>给 {html.escape(user_name)} 点灯开讲</i>" if user_name else ""
    return (
        f"🌒 <b>柴柴深夜故事屋</b>  <code>{entry.category_emoji} {html.escape(entry.category_label)}</code>  "
        f"<code>后劲 {entry.chill_stars}</code>  <code>{mode_badge}</code>{lead_user}\n\n"
        f"<blockquote><b>《{html.escape(entry.title)}》</b>\n\n{body_html}</blockquote>\n\n"
        f"💡 <b>细思极恐解析（点黑条查看）：</b>\n"
        f"<tg-spoiler>{_render_story_paragraph_html(entry.twist_note)}</tg-spoiler>\n\n"
        f"<i>{src_tail} · 纯属虚构娱乐，胆小慎入～</i>"
    )


def build_horror_story_markup() -> dict:
    return {
        "inline_keyboard": [
            [
                {"text": "🌒 再讲一个", "callback_data": "story:next:all"},
                {"text": "🌐 全网现搜", "callback_data": "story:web:all"},
                {"text": "⚡ 三句话微恐", "callback_data": "story:next:micro"},
            ],
            [
                {"text": "🕵️ 细思极恐", "callback_data": "story:next:twist"},
                {"text": "📜 规则怪谈", "callback_data": "story:next:rules"},
                {"text": "🌃 都市传说", "callback_data": "story:next:urban"},
            ],
        ]
    }


# ════════════════════════════════════════════════════════════════════
# ChaiChaiBot Mixin：深夜恐怖悬疑故事全链路编排
# ════════════════════════════════════════════════════════════════════

class ChaiChaiHorrorStoryMixin:
    """挂载在 ChaiChaiBot 上的恐怖悬疑故事能力（依赖 self.api/storage/runtime/llm/web/config）。"""

    def _init_horror_story_state(self) -> None:
        self._story_cooldowns: dict[int, float] = {}
        self._story_lock = threading.Lock()

    def _load_story_history(self, chat_id: int) -> tuple[list[str], list[str]]:
        ids: list[str] = []
        titles: list[str] = []
        try:
            raw = json.loads(self.storage.get_kv(f"story_hist:{int(chat_id)}", "{}") or "{}")
            if isinstance(raw, dict):
                ids = [str(x) for x in (raw.get("ids") or []) if x][-120:]
                titles = [str(x) for x in (raw.get("titles") or []) if x][-60:]
        except Exception:
            pass
        return ids, titles

    def _record_story_history(self, chat_id: int, entry: HorrorStoryEntry) -> None:
        ids, titles = self._load_story_history(chat_id)
        if entry.story_id:
            ids = [x for x in ids if x != entry.story_id]
            ids.append(entry.story_id)
        if entry.title:
            titles = [x for x in titles if x != entry.title]
            titles.append(entry.title)
        try:
            self.storage.set_kv(
                f"story_hist:{int(chat_id)}",
                json.dumps({"ids": ids[-120:], "titles": titles[-60:]}, ensure_ascii=False),
            )
        except Exception:
            pass

    def _story_enabled(self, *, chat_type: str, cs: dict, rt: dict) -> bool:
        return bool(
            self._feature_enabled("fun", chat_type=chat_type, cs=cs, rt=rt)
            and rt.get("story_enabled", True)
        )

    def _handle_horror_story_command(
        self,
        *,
        chat_id: int,
        chat_type: str,
        message_id: int,
        thread_id: int | None,
        user_id: int,
        user_name: str,
        is_owner: bool = False,
        arg: str = "",
        force_web_override: bool = False,
        cs: dict | None = None,
        rt: dict | None = None,
    ) -> None:
        rt = rt if rt is not None else self.runtime.get_all()
        cs = cs if cs is not None else (self.storage.get_chat_settings(chat_id) if chat_type != "private" else {})
        if not self._story_enabled(chat_type=chat_type, cs=cs, rt=rt):
            self.api.send_message(
                chat_id,
                "本群或全局当前已关闭恐怖悬疑故事屋哦～",
                reply_to_message_id=(message_id or None),
                thread_id=thread_id,
            )
            return

        now = time.time()
        cd_sec = max(0, int(rt["story_group_cooldown_sec"]) if rt.get("story_group_cooldown_sec") is not None else 20)
        if not is_owner and chat_type != "private" and cd_sec > 0:
            with self._story_lock:
                prev = float(self._story_cooldowns.get(chat_id, 0.0))
                if now - prev < float(cd_sec):
                    wait_s = max(1, int(cd_sec - (now - prev)) + 1)
                    self.api.send_message(
                        chat_id,
                        f"上一则故事余韵还没散呢，歇 {wait_s} 秒再听下一个哦～",
                        reply_to_message_id=(message_id or None),
                        thread_id=thread_id,
                    )
                    return
                self._story_cooldowns[chat_id] = now

        try:
            self.api.send_chat_action(chat_id, "typing", thread_id=thread_id)
        except Exception:
            pass

        cat, topic, want_web = parse_story_arg(arg)
        force_web = bool(force_web_override or want_web)
        played_ids, played_titles = self._load_story_history(chat_id)

        # 未指定时默认 60% 实时全网搜集 + AI 沉浸编讲，40% 抽取内置高分典藏库（保证又新鲜又高能）
        use_web = force_web or (
            getattr(self.llm, "ready", False)
            and (len(played_ids) >= len(BUILTIN_STORIES) or secrets.randbelow(100) < 60)
        )

        entry: HorrorStoryEntry | None = None
        if use_web and getattr(self.llm, "ready", False):
            proxy_url = str(getattr(self.config, "web_search_proxy_url", "") or getattr(self.config, "tg_proxy_url", "") or "")
            eff_cat = cat or tuple(STORY_CATEGORIES.keys())[secrets.randbelow(len(STORY_CATEGORIES))]
            materials = collect_web_story_materials(
                category=eff_cat,
                topic=topic,
                web_searcher=getattr(self, "web", None),
                proxy_url=proxy_url,
            )
            persona = self._effective_persona(chat_id)
            entry = generate_web_horror_story(
                self.llm,
                category=eff_cat,
                topic=topic,
                materials=materials,
                recent_titles=played_titles,
                persona_tone=str(persona.get("tone_prompt") or ""),
            )

        if entry is None:
            entry = pick_builtin_story(category=cat, exclude_ids=set(played_ids))

        self._record_story_history(chat_id, entry)
        card_html = format_horror_story_html(entry, user_name=(user_name if chat_type != "private" else ""))
        self.api.send_message(
            chat_id,
            card_html,
            reply_to_message_id=(message_id or None),
            thread_id=thread_id,
            reply_markup=build_horror_story_markup(),
            disable_preview=True,
        )
        self.storage.record_bot_event(
            chat_id,
            user_id,
            "horror_story",
            f"{'web' if entry.from_web else 'builtin'}:{entry.category} {entry.title[:36]}",
        )

    def _try_handle_horror_story_callback(
        self,
        *,
        data: str,
        cq_id: str,
        chat_id: int,
        msg_id: int,
        thread_id: int | None,
        user_id: int,
        user_name: str,
        is_owner: bool,
        msg: dict,
    ) -> bool:
        if not data.startswith("story:"):
            return False
        parts = data.split(":")
        act = parts[1] if len(parts) > 1 else ""
        cat_arg = parts[2] if len(parts) > 2 else ""

        chat_obj = msg.get("chat") or {}
        chat_type = str(chat_obj.get("type") or ("private" if chat_id >= 0 else "supergroup"))
        rt = self.runtime.get_all()
        cs = self.storage.get_chat_settings(chat_id) if chat_type != "private" else {}

        if not self._story_enabled(chat_type=chat_type, cs=cs, rt=rt):
            self.api.answer_callback_query(cq_id, "恐怖悬疑故事屋当前已关闭哦～", show_alert=True)
            return True

        now = time.time()
        cd_sec = max(0, int(rt["story_group_cooldown_sec"]) if rt.get("story_group_cooldown_sec") is not None else 20)
        if not is_owner and chat_type != "private" and cd_sec > 0:
            with self._story_lock:
                prev = float(self._story_cooldowns.get(chat_id, 0.0))
                if now - prev < float(cd_sec):
                    wait_s = max(1, int(cd_sec - (now - prev)) + 1)
                    self.api.answer_callback_query(cq_id, f"歇 {wait_s} 秒再听下一则故事哦～", show_alert=True)
                    return True

        is_force_web = act == "web"
        self.api.answer_callback_query(cq_id, "正在全网搜集新故事…" if is_force_web else "正在点灯开讲下一则故事…")
        arg_str = "" if cat_arg in {"", "all", "0"} else cat_arg
        self._handle_horror_story_command(
            chat_id=chat_id,
            chat_type=chat_type,
            message_id=0,
            thread_id=thread_id,
            user_id=user_id,
            user_name=user_name,
            is_owner=is_owner,
            arg=arg_str,
            force_web_override=is_force_web,
            cs=cs,
            rt=rt,
        )
        return True
