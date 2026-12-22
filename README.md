<p align="center">
  <img src="chaichai/assets/logo.png" width="124" alt="柴柴 ChaiChai" />
</p>

<h1 align="center">柴柴 · ChaiChai</h1>

<p align="center">
  混在 Telegram 群里的熟人柴犬群友，不是一问一答的客服机器人。
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.9%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.9+" />
  <img src="https://img.shields.io/badge/Dependencies-0_(Pure_Stdlib)-2E7D32?style=flat-square" alt="Zero Dependencies" />
  <img src="https://img.shields.io/badge/SQLite-FTS5-003B57?style=flat-square&logo=sqlite&logoColor=white" alt="SQLite FTS5" />
  <img src="https://img.shields.io/badge/Telegram-Bot_API-26A5E4?style=flat-square&logo=telegram&logoColor=white" alt="Telegram Bot API" />
  <img src="https://img.shields.io/badge/LLM-OpenAI_Compatible-111827?style=flat-square&logo=openai&logoColor=white" alt="OpenAI Compatible" />
  <img src="https://img.shields.io/badge/Docker-Ready-2496ED?style=flat-square&logo=docker&logoColor=white" alt="Docker Ready" />
  <img src="https://img.shields.io/badge/License-MIT-D97706?style=flat-square" alt="MIT License" />
</p>

---

## 为什么要自己写一个

大多数 Telegram 群聊机器人进群之后都有一股浓重的「值班客服味」：不 `@` 它绝不吭声，一 `@` 它就端着架子回一段「这是一个很好的问题！主要有以下三点……希望对你有帮助」；群里前两天刚聊透的技术方案和老梗，过一会儿再提又得重头解释；想给它添个小功能，还得改代码、配正则、让群友背 `/xxx` 的指令格式。

柴柴是照着「真人群友」的习惯写的：

- 平时在群里安静听大家水群，把有价值的讨论结论、老梗黑话和常驻群友的说话脾气慢慢记进本地 SQLite；
- 碰到自己能答上来的问题或刚好能接一嘴的话茬就简短搭句话，刚聊起来的时候不用反复 `@` 也能顺着往下接；
- 想让它学个新活儿，不用写代码也不用规定命令词，直接在群里拿大白话交代一句就行。

整个项目只用了 Python 标准库和内置 SQLite，没有 `requirements.txt`，自带一个单文件 Web 管理后台。拷到任何装了 Python 的机器上，填好 Bot Token 和任意 OpenAI 兼容模型接口就能直接跑起来。

---

## 它在群里是怎么聊天的

### 1. 去掉大模型套话，看场合接话

输出层专门清理了常见的废话开场（「好的没问题」「很高兴为您解答」）、生硬的分点八股和客服式礼貌收尾，群聊里默认用短句说人话。

柴柴刚回过你的话后 90 秒内，你顺着追问不用再 `@` 它；但如果你这条消息是在回复其他群友或者 `@` 别人，它会自动闭嘴不抢话。嫌它话密或者太闷，在群里直接说一句 `柴柴 安静点` 或 `柴柴 活跃点`（或发 `/ccvibe`）就能随时切档位。

### 2. 不用起指令名，一句话现场教本事

不需要按死板格式填参数，也不用强行给技能编一个 `/命令名`。直接在群里跟它说：

```text
群友 A：柴柴 学个本事，用阴阳怪气不带脏字的方式吐槽损人
柴柴：学会啦！以后想用直接喊我（比如「柴柴 损他」）就行～

群友 A：（回复群友 B）柴柴 损他
柴柴：这思路真是清奇得让人舍不得打断，一般人想破头也绕不出这么漂亮的弯子。
```

除了纯对话技能，也可以教它先联网查资料再整理回答（例如 `柴柴 学个技能：搜今天最新的科技新闻挑三条用大白话聊聊`），或者设成固定口令回复。学完之后它会自动提炼简称、发散日常口语同义词并写入对话上下文，群友说 `柴柴 损他`、`柴柴 阴阳两句`、`你试试柴柴` 都能直接触发。

### 3. 活人情感灵魂 2.0：情绪共鸣、羁绊记忆、贴纸斗图与暖场破冰

- **懂情绪、有生物钟与心境波动**：能分辨群友是真的开心、委屈、焦躁还是在排查技术报错（技术语境零误判），先接情绪再聊事，彻底清理「我理解你的感受」类塑料共情；结合昼夜作息与群内实时氛围动态波动心境（`/ccmood`），日常闲聊支持自然拆分 2–3 条短气泡连发，并可静默点 Telegram 原生 Emoji 表态。
- **跨群 6 阶羁绊与「未完牵挂」**：随着互动自然成长（刚认识 → 灵魂挚友，`/ccbond`），支持专属称呼（喊 `柴柴以后叫我XX`），还会默默记下群友提到的面试、考试、生病、出差等节点，过一阵自然顺口问一句近况。
- **情绪贴纸库自由增删与花式斗图**：自带默认公开贴纸包，也**不限死套数**——群里回复任意喜欢的贴纸发 `/ccsticker addpack` 或喊「柴柴 导入这套贴纸包」，或直接贴 `t.me/addstickers/xxx` 链接、在管理后台一键增删任意贴纸包；支持回复带贴图、纯贴图斗图和主动发应景贴图。
- **每日随机暖场与冷场破冰**：清醒时段每天自然冒泡找大家闲聊，或群里长时间冷场时自动抛个轻话题破冰（`/ccwarmup`）；严守无人搭理绝不连环自言自语的底线，单群可独立开关。
- **多语言自动同语回复 + 主人私聊翻译建议**：遇到英/日/韩/俄/法/德/西/泰/越等 14+ 外语群友时（中文混英文技术词绝不误触发），柴柴自动用对方母语保持当前人设回复，同时私聊主人推送中文翻译、柴柴回复对照与 2–3 条可直接复制的同语言回复建议。

### 4. 跨全历史蒸馏记忆与深度群友印象 2.0

很多群聊记忆方案只把最近百来条消息塞进上下文，群里一热闹，早期的技术排障结论和建群老梗很快就被冲没了；还有些机器人把最近几句流水账拼进群友画像，把「本批追问了什么」「叫机器人换人设」当成了性格与口头禅。柴柴把记忆与人物侧写彻底拆成多层跑在后台：

- **增量提炼与全历史回溯**：从第一条群消息开始按游标正向追赶，同时对存量老群做跨纪元回溯（`social_backfill_cursor`），筛掉日常水词，把有前因后果的事实结论（`fact`）、实操攻略（`playbook`）、群内老梗（`lore`）、群共识（`consensus`）落盘，并按时间轴分桶合成「本群灵魂总纲」（`/ccdistill`）。存储层对长期干货与高价值记忆加了硬护栏，不会被淘汰逻辑误删。
- **深度群友印象 2.0 + 主人强识别 + 自动获取头像**：跨越早/中/近全历史分层抽样，先用代码客观算出活跃天数、平均字数、高峰出没时段、真实高频回复搭档与重复 ≥3 次的真口头禅候选，再做深度侧写——彻底剥离「人格底色 / 说话节奏」与「长期记忆锚点」，自动过滤调教机器人的命令句、技术缩写与流水账；全链路认清 `👑 唯一主人` 身份并在后台置顶高亮；后台自动拉取并本地缓存群友真实 Telegram 头像（无头像平滑回退首字头像，点击可手动刷新）。
- **印象透明可重析可纠偏**：群友发 `/ccme` 即可查看深度印象与原话依据，发 `/ccme refresh` 立即按全历史重析；哪条记偏了直接发 `/ccfixme ...` 当场抹掉并永久锁进纠偏黑名单。不同群之间的记忆严格隔离，绝不串群泄密。

### 5. 多轮联网查证与链接直读

问实时资讯、开源项目或拿不准的细节时，会自动换关键词补搜交叉核对；群里丢进来的网页或 GitHub 仓库链接，能直接抓取正文和 `README` 参与讨论。

默认使用免 Key 的 DuckDuckGo 搜索，也支持在后台切换到自建 SearXNG、Tavily 或 Brave Search。网页抓取器在 DNS 解析和 Socket 连接阶段都做了严格校验，自动拦截本机回环、局域网段、云厂商元数据地址与不安全重定向，防止 SSRF 内网探测。

---

## 群聊工具与日常玩法

| 场景 | 群里怎么用 | 说明 |
| :--- | :--- | :--- |
| 爬楼总结 | `/ccrecap` 或 `帮我爬楼` / `群里刚聊啥了` | 按话题梳理争论脉络与结论，带高光原话与原消息跳转链接，支持每日定时群报 |
| 活跃统计 | `/ccstats` 或 `今日龙王` | 当天群聊水王排行、发言时段分布与热议词统计 |
| 四视图天气 | `/ccweather 杭州` 或 `杭州明天冷不冷` | 内置全国省市区县离线字典，支持实况 / 逐小时 / 7 天预报 / 生活指数原地切换 |
| 海龟汤主持 | `/ccsoup` 或 `来碗海龟汤` | 内置大体量离线题库 + AI 裁判主持，群友直接回复汤面提问（是 / 否 / 无关），破案奖励骨头 |
| 怪谈故事 | `/ccstory [主题]` 或 `讲个鬼故事` | 悬疑微恐短篇生成，模型超时自动回退内置故事集 |
| 看图与生图 | 回复图片发 `/ccdiag` / `柴柴 画一只宇航员柴犬` | 多模态截图排障识图、基于参考形象的一致性生图（需对应模型接口支持） |
| 骨头与群活动 | `签到` / `/ccshop` / `/ccraffle` / `/ccpoll` / `/ccquote` | 骨头积分跨群互通；支持本地卡密自动发码与人工奖品小卖部、群抽奖、投票与群友金句墙 |
| Skill 大脑中枢 | `/ccskill presets` / `/ccskill install <链接或slug>` / `/ccskill upgrade all` | 内置 24 套 4 大类精选 Skill 商店，支持标准 `SKILL.md`/GitHub/Markdown 安装、版本检查与一键升级重蒸馏、全脑总纲融合与按需智能唤醒 |
| 联网搜索 3.0 | 直接提问或 `搜一下 <软件/问题>` | 免 Key 多源并发聚合（Bing + 360 + Apple App Store 双区 + GitHub + Homebrew + 维基百科 + Google News），带蜜罐硬过滤与网页正文自动深读 |
| 情感羁绊与心情 | `/ccbond` / `/ccmood` / `柴柴以后叫我XX` | 查看 6 阶亲密度羁绊、未完生活牵挂、当前昼夜生物钟与心境，支持跨群专属称呼 |
| 情绪贴纸与斗图 | `/ccsticker add <包名或链接>` / 回复贴纸 `/ccsticker addpack` | 自由增删任意 Telegram 贴纸包，支持回复带贴图、斗图与主动发应景贴纸 |
| 暖场与破冰 | `/ccwarmup [idle]` | 每日清醒时段随机暖场热场与长时间冷场破冰找话题（可按群独立开关） |
| 多语言翻译助手 | 群友发外语消息自动触发 | 自动同语保持人设回复，并私聊主人推送中文翻译 + 2–3 条可复制同语回复建议 |
| 深度印象与纠偏 | `/ccme [refresh]` / `/ccfixme 纠偏说明` | 查看全历史深度印象档案（灵魂印象/性格/真口头禅/记忆锚点/行为指纹）并支持一键重析与纠偏锁死 |
| 聊天换人设 | `柴柴 换个人设` / `柴柴 切到东北老铁` / `/ccpersona` | 内置 20 款精调人设（含 4 款方言人设），聊天直切或按钮点选 |
| 动态权限授权 | `柴柴 给 @小明 开通换人设和监视权限` / `给老王开通权限` | 仅主人可用；自然口语或按钮实时给指定群友开通/收回 6 项细分权限（绝不可转授权或改全局配置） |
| 跨群群友监视 | `柴柴帮我监视 @张三 @李四` / `柴柴 看看 老王 最近在别的群说了啥` | 跨柴柴所在全部群追踪发言、改名、进退群与潜水冒泡，支持暗中私聊报信、群内整活与跨群查水表 |
| 自定义知识库 | 放入 `chaichai/knowledge/*.md` 或后台在线编辑 | 基于 SQLite FTS5 分块全文检索，群内也可用 `/cclearn` 随时补充问答条目 |

---

## 内置 Web 管理后台

项目内置了一个单文件 Web 控制台（默认监听 `127.0.0.1:8096`），不需要安装 Node.js 或编译前端资源：

- 在线切换或自定义多套人设提示词，热修改大模型、联网搜索源与生图参数（保存即生效，无需重启进程）；
- 按群独立配置发言活跃度、日报开关、欢迎词和各项娱乐功能开关；
- 独立「🧠 Skill 大脑」控制台：内置 24 套 4 大类精选 Skill 商店（带分类筛选、搜索与新手一键 4 件套），支持 GitHub / `SKILL.md` / Markdown 安装、版本红点提示与一键单个/批量升级重蒸馏、查看全脑融合思维总纲、在线试跑测试与开关管理；
- 联网搜索 3.0 在线实测工具：零 Key 默认启用多源并发 + 软件垂直检索（含 Apple App Store / GitHub / Homebrew），并在设置页内置一键实时测搜验证框；
- 全新设计的「群友画像与记忆」控制台：自动拉取并本地缓存群友真实 Telegram 头像、主人卡片置顶金徽高亮、展示一句话灵魂印象/抽象性格/真口头禅/长期记忆锚点/量化行为指纹，支持单人一键深度重析与全群异步重塑；金句墙内置自动金句 2.0 毒舌主编终审与一键「🧹 净化假金句」；
- 可视化自由增删 Telegram 贴纸包、热开关活人情感/暖场破冰/多语言同语回复与主人翻译助手；
- 独立「群友监视」与「权限授权」面板：跨全群配置暗中报信或群内整活规则、查水表档案，以及细粒度给指定群友开通或收回 6 项管理权限；
- 在线编辑 Markdown 知识库文档、上架骨头商店卡密商品、配置定时群播报，以及一键导出 SQLite 完整快照备份。

首次打开后台页面时会引导设置管理员密码（PBKDF2-HMAC-SHA256 哈希落库）。如果还没申请好 Bot Token，也可以先用 `python3 -m chaichai --admin-only` 单独拉起后台网页，在界面里慢慢填配置。

---

## 快速部署

### 方式一：直接用 Python 运行（零依赖，无需 `pip install`）

环境要求：Python 3.9 及以上（推荐 Python 3.11+，内置 `sqlite3` 支持 FTS5）。

```bash
cp .env.example .env
# 编辑 .env，至少填入 TELEGRAM_BOT_TOKEN、OWNER_TG_IDS 和 LLM_* 三项模型配置

# 自检配置与知识库索引状态
python3 -m chaichai --check

# 正式启动（同时拉起 Telegram 轮询与 Web 管理后台）
python3 -m chaichai
```

### 方式二：Docker Compose 部署

```bash
cp .env.example .env
# 编辑 .env 填入配置后一键后台启动，SQLite 数据持久化在 ./data 目录
docker compose up -d
```

### 方式三：Systemd 常驻服务

仓库内提供了现成的单元文件模板 `systemd/chaichai.service`：

```bash
sudo cp systemd/chaichai.service /etc/systemd/system/chaichai.service
sudo systemctl daemon-reload
sudo systemctl enable --now chaichai
sudo journalctl -u chaichai -f
```

### 核心环境变量一览

完整字段见 `.env.example`，最常用的几项如下：

| 变量名 | 必填 | 说明 |
| :--- | :--- | :--- |
| `TELEGRAM_BOT_TOKEN` | 是 | 从 `@BotFather` 获取的机器人 Token（记得在 BotFather 里关闭 Group Privacy 才能让柴柴旁听群聊与爬楼） |
| `OWNER_TG_IDS` | 建议 | 主人的 Telegram 数字 ID（逗号分隔），拥有群管理、核销奖品与最高纠偏权限 |
| `LLM_BASE_URL` | 是 | OpenAI 兼容接口地址，例如 `https://api.openai.com/v1`、DeepSeek、OpenRouter 或本地 Ollama |
| `LLM_API_KEY` | 是 | 模型 API Key |
| `LLM_MODEL` | 是 | 主对话与蒸馏模型名称（如 `gpt-4o-mini`、`deepseek-chat` 等） |
| `LLM_GATE_MODEL` | 否 | 可选轻量门控模型，专门负责主动搭腔判定以节省开销；留空则复用 `LLM_MODEL` |
| `WEB_SEARCH_PROVIDER` | 否 | 默认 `auto`（免 Key 自动启用 `multi` 多源并发 + 软件垂直引擎），可选 `tavily` / `bocha` / `searxng` / `multi` / `off` |
| `CAIYUN_API_TOKEN` | 否 | 可选彩云天气 Token（补充分钟级降水提示）；留空默认走免 Key 的 Open-Meteo |
| `CHAICHAI_ADMIN_PORT` | 否 | Web 管理后台监听端口，默认 `8096`（建议配合 Nginx / Caddy 反代并开启 HTTPS） |

---

## 目录结构与测试

```text
.
├── chaichai/
│   ├── __main__.py          # CLI 入口（支持 --check / --search / --admin-only / --digest-now）
│   ├── bot.py               # 消息主循环、对话上下文组装与管理命令
│   ├── gate.py              # 发言门控、90s 免 @ 续聊窗口与主动搭腔限频
│   ├── human_soul.py        # 去 AI 2.0 清洗器与真人群友表达准则
│   ├── emotion_engine.py    # 10 类情绪识别、昼夜生物钟、动态心境、6 阶羁绊与多气泡拆分
│   ├── sticker_warmup.py    # 情绪贴纸库自由增删管理、贴图斗图与每日暖场/冷场破冰引擎
│   ├── multilingual.py      # 14+ 语种自动识别、同语回复与主人私聊翻译建议助手
│   ├── social_memory.py     # 双阶段全历史记忆蒸馏、深度群友印象 2.0、自动金句终审官与灵魂总纲
│   ├── skill_brain.py       # SKILL.md / GitHub 技能包安装、高密度学习蒸馏、大脑融合与自动唤醒调用
│   ├── member_watch.py      # 跨全群群友监视、改名/进退群追踪与动态档案查水表
│   ├── permissions.py       # 自然语言动态用户授权、细分 6 项权限校验与按钮面板
│   ├── skill_learner.py     # 免定义指令名的自然语言学本事、口语同义词扩展与执行器
│   ├── web_search.py        # 多轮联网搜索、网页/GitHub 正文直读与 SSRF 防护
│   ├── recap_engine.py      # 群聊爬楼总结、活跃度统计与每日定时群报
│   ├── storage.py           # SQLite 存储层（WAL 模式、迁移与长期记忆保护护栏）
│   ├── kb.py                # Markdown 分块索引与 SQLite FTS5 全文检索
│   ├── admin_web.py         # 内置 HTTP 管理服务与鉴权接口
│   ├── admin_ui.html        # 单文件原生 Web 管理控制台前端
│   ├── bot_extensions.py    # 多模态看图、每日签到、骨头榜、金句墙与定时播报
│   ├── bot_extensions_v2.py # 四视图天气、骨头小卖部、群抽奖、投票与打赏
│   ├── turtle_soup*.py      # AI 海龟汤主持人与内置离线题库
│   ├── horror_story.py      # 悬疑微恐故事生成与离线回退集
│   └── assets/              # 柴柴头像与全国离线省市区县字典
├── systemd/chaichai.service # Systemd 守护进程配置模板
├── tests/                   # 独立端到端单元测试套件
├── Dockerfile
├── docker-compose.yml
└── .env.example
```

运行内置单元测试：

```bash
python3 -m unittest discover -s tests -p "test_*.py" -v
```

---

## 更新日志与开源协议

- 完整版本变更记录见 [CHANGELOG.md](CHANGELOG.md)。
- 本项目基于 [MIT License](LICENSE) 开源。
