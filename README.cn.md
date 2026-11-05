# dropline

> 一个本地运行的 AI 虚拟人物邮件系统 — 让 AI 角色通过**真实邮箱**与你保持长期通信。

🌏 English: [README.md](README.md)

[![CI](https://github.com/Asnly1/dropline/actions/workflows/ci.yml/badge.svg)](https://github.com/Asnly1/dropline/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-%E2%89%A5%203.12-blue)
![Platform](https://img.shields.io/badge/Platform-macOS%20%7C%20Windows-lightgrey)
![Storage](https://img.shields.io/badge/Storage-SQLite%20%2B%20JSON%2FMarkdown-green)
![License](https://img.shields.io/badge/License-MIT-yellow)

---

## ✨ 项目亮点

- 📬 **真实邮箱通信** — IMAP/SMTP 拉取和发送,不是临时聊天窗口,随时可翻阅邮件记录
- 👥 **Profile-First 结构** — 每个"角色 × 关系"组合拥有独立的 prompt、记忆、归档
- 🧠 **双阶段 LLM pipeline** — Stage 1 理解来信并提炼候选记忆,Stage 2 以角色口吻写回信
- **Antigravity CLI 支持** — 使用已保存的 Google 登录态完成两阶段文本及角色、关系生成，无需模型 API key。[配置与图片限制](#使用-antigravity-cli)
- **Claude 订阅支持** — 通过 Claude CLI 使用已有 Claude 订阅完成两阶段文本及角色、关系生成，无需模型 API key。[配置说明](#使用-claude-订阅)
- **Codex 订阅支持** — 通过 Codex CLI 使用已有 ChatGPT 订阅生成文本，并调用 Image Gen 内置工具生成配图，无需模型 API key。[配置说明](#使用-codex-订阅)
- 🖼️ **可选图片生成** — Stage 2 产出 `scene_card`,由独立图片 provider 渲染,失败则整次运行中断
- ⏰ **跨平台定时调度** — macOS `launchd` / Windows Task Scheduler 一键安装
- 🔒 **本地存储、可审计** — 运行状态用 SQLite;长期记忆和 episode 都是纯 JSON 文件,人类可读、可手工修改

> ⚠️ **隐私提示 ——「本地」指存储,不指处理。** dropline **不是**本地模型方案:每次运行都会把**来信正文、你的记忆文件、角色 prompt** 发送给你所配置的外部 LLM / 图片 provider(OpenAI、Gemini、Anthropic 等)。只有存储留在你本机,请选用你信任的 provider 来处理这些内容。来信中的图片(JPEG / PNG / WebP;跳过过小或无法解码的图片后,每封最多 5 张)也会发送给支持图片输入的文本 provider;每张图片在 Stage 1 和 Stage 2 各发送一次,会增加请求费用。

---

## 🏗️ 工作原理

每一次 pipeline 的完整生命周期:

```mermaid
flowchart TD
    A[Scheduler 或 run-once] --> B[加载 Active Profile<br/>角色 + 关系]
    B --> C[IMAP 拉取新邮件]
    C --> D[标准化入站内容]
    D --> E[Stage 1 LLM<br/>理解 + 候选记忆]
    E --> F[归档候选记忆]
    F --> G[Stage 2 LLM<br/>生成角色回信]
    G -->|image.enabled=true| H[图片生成]
    G -->|false| I[跳过图片]
    H --> J[SMTP 发送]
    I --> J
    J --> K[提交 memory 和 episodes<br/>在 state.db 完成批次]
```

设计要点:

- **LLM 提议,代码决策**:Stage 1 只输出候选记忆,真正写入哪个文件由本地代码按 [docs/memory_promotion_rules.md](docs/memory_promotion_rules.md) 决定
- **图片是硬门槛**:若启用图片生成且失败,本轮运行中断、不发信,memory 不受影响(设 `llm.image.on_failure=text_only` 可改为降级成纯文本发信)
- **先恢复再处理新信**：未完成的发件批次优先恢复。生成或 SMTP 失败不改记忆；邮件确认发送后的记忆提交若中断，按固定批次恢复，不重新生成回复。
- **归档留痕**:每次运行的输入、Stage 1/2 输出、生成的图片都保存在 `archive/YYYY-MM-DD/run-*/`

> 📬 **看真实运行:** [**examples/conversation_keqing.cn.md**](examples/conversation_keqing.cn.md) 完整走一遍刻晴在首次 `run-once` 时发出的主动来信 + 第一轮一来一回——附每轮真实生成的配图,以及每封回信背后 Stage 1 记忆候选的可折叠「幕后」。([English](examples/conversation_keqing.en.md))

---

## 📂 Profile 结构

角色、关系、会话三层目录,彼此独立:

```mermaid
flowchart LR
    P[profiles/] --> A[active.json]
    P --> C[characters/]
    C --> CN["&lt;character&gt;/"]
    CN --> M[meta.json]
    CN --> PR["prompt/<br/>persona · world_state<br/>cast_relations · cast_pool<br/>translation_layer"]
    CN --> R["relationships/&lt;rel&gt;/<br/>prompt/relationship.md"]
    CN --> S["sessions/&lt;rel&gt;/"]
    S --> MEM["memory/<br/>user_profile · relationship_memory<br/>active_arc · conflict_notes · world_timeline"]
    S --> EP["episodes/<br/>user/ + character/"]
    S --> AR["archive/YYYY-MM-DD/run-*"]
```

- `profiles/active.json` 指向当前生效的角色 + 关系
- 每个 **session = 角色 × 关系**,切换不同关系就是一个全新记忆空间
- CLI 按名字、`名字 / 作品名`(如 `刻晴 / 原神`)或 slug 匹配角色,按名字或 slug 匹配关系;关系描述不参与匹配

---

## 🚀 快速开始

### 环境要求

- Python `>= 3.12`
- 一个可开启 IMAP/SMTP 授权码的邮箱(QQ / Gmail / 163 等)作为**角色邮箱**
- 一家 LLM provider 的 API key，或已使用对应订阅登录的 Codex CLI / Claude CLI，或已保存 Google 登录态的 Antigravity CLI

### 安装

```bash
git clone <this-repo>
cd dropline
python3 -m pip install -e ".[dev]"
```

如果你已经在使用 `uv`,也可以等价执行:

```bash
uv pip install -e ".[dev]"
```

安装后可以直接运行 `dropline ...`,也可以继续使用 `python3 -m dropline ...`。
开发验证命令:

```bash
python3 -m pytest
```

### 配置

可以选择 API provider，或按 [Codex 订阅配置](#使用-codex-订阅)、[Claude 订阅配置](#使用-claude-订阅)、[Antigravity CLI 配置](#使用-antigravity-cli)接入。各方式都需要配置角色邮箱的 IMAP/SMTP 凭据。

仓库根目录自带一份占位符 `config.example.yaml`,复制并编辑它即可。

```bash
cp config.example.yaml config.yaml   # 可选:保留一份私有配置副本
# 然后手动修改 config.yaml
```

#### 核心配置

dropline 会用到**两个**邮箱,首次运行前都要配好:

- **角色邮箱** — 一个真实、专用的邮箱账号,AI 用它登录来读取你的来信、发送回信。请给角色单独开一个账号,不要复用你的私人邮箱。
- **你的收件箱**(`primary_user_recipient`)— 角色的来信投递到这里。你写信 _发给_ 角色邮箱,角色 _回信_ 给你。

`allowlist_senders` 是一道硬门槛:任何不在列表中的发件人来信都会被忽略,因此只有你能联系到角色。

```yaml
mail:
  allowlist_senders:
    - "you@example.com" # 只处理这些发件人的来信
  primary_user_recipient: "you@example.com" # 回信投递到这里(你自己的收件箱)
  character_mailbox:
    address: "character@example.com"
    imap:
      host: "imap.example.com"
      port: 993
      ssl: true
      username: "character@example.com"
      password: "APP_PASSWORD" # 邮箱授权码,不是登录密码
      folder: "INBOX"
    smtp:
      host: "smtp.example.com"
      port: 465
      security: "ssl"
      username: "character@example.com"
      password: "APP_PASSWORD"

project:
  timezone: "America/Los_Angeles" # IANA 时区名;锚定下方的调度时间窗
```

如果你想把真实配置留在本地而不进入公开仓,可以继续维护 `config.yaml`,并在运行时显式传 `--config /绝对/路径/config.yaml`。
如果这份私有配置文件不在仓库根目录下,必须在 `project` 里显式指定真实仓库根目录:

```yaml
project:
  repo_root: "/absolute/path/to/dropline-repo"
```

未配置 `project.repo_root` 时,兼容旧行为:配置文件所在目录会被当作仓库根目录。

SMTP 加密方式使用明确枚举:

```yaml
mail:
  character_mailbox:
    smtp:
      security: "ssl" # ssl | starttls | none
```

`ssl` 表示直连 SMTP_SSL,`starttls` 表示普通 SMTP 连接后升级 STARTTLS,`none` 表示不启用传输层加密。`ssl` 与 `starttls` 都会按系统信任库校验服务器证书;`none` 会把授权码明文发送,每次发信都会在日志里打出警告。IMAP 侧由 `imap.ssl` 控制,同样校验证书。所有邮件连接都有 60 秒超时。

如果日志里出现 `CERTIFICATE_VERIFY_FAILED`:dropline 按系统信任库校验证书,当 Python 自身没有系统 CA 时(macOS 上 python.org 安装包常见)会退回到 `certifi` 自带的证书包。自建邮件服务器用自签名证书时,需要把它的 CA 加进系统信任库;`host` 必须填证书上的域名,不能填 IP。

#### 收件箱游标、引用链与附件

这几项没有配置开关,是拉信阶段的固定行为:

- **UIDVALIDITY 变化**:每次拉信都会读取 IMAP 文件夹的 `UIDVALIDITY` 并记在 `state.db`。邮箱重建索引或迁移后 UID 会重新编号,此时 dropline 会打一条 ERROR 日志,把 `last_seen_imap_uid` 游标归零,并从首封出站邮件的日期起重新扫描收件箱。已入库的来信按 `Message-ID` 去重,不会被再回一次;同理,把一封信移出 INBOX 再移回来(UID 变了)也不会触发第二封回信。没有 `Message-ID` 头的来信会合成一个带 UIDVALIDITY 的 ID(`<imap-<uidvalidity>-<uid>@dropline.invalid>`),邮箱重建后在同一个 UID 上出现的另一封信仍会被回复。
- **引用链剥离**:来信正文在送入 Stage 1 前会剥掉被引用的上一封信,只保留用户自己写的部分。纯文本识别 `>` 引用行、`On … wrote:`、`-----Original Message-----`、`From:`,以及 QQ 邮箱 / Foxmail 的 `------------------ 原始邮件 ------------------`、中文 Outlook / QQ 邮箱的 `发件人:`、163 / Apple Mail / Thunderbird 的 `在 … 写道:`(行内须含 HH:MM 时间或邮箱地址)、中文 Gmail 的 `… 于 … 写道:`(行内须含 `<地址>`)、Outlook 的 `________________` 分隔线(只有后面紧跟 `发件人:` / `From:` 之类的引用头才截断,用户自己画的分隔线只是被丢弃),因此像 `在 2026-03-31 写道：` 这样用户自己的叙述句会被保留;HTML 正文会先删掉注释,再整块删掉 `<blockquote>`、`gmail_quote` 以及 id/class 含 `quote` 的元素。此外,来信中与角色最近两封信逐段相同且长度不少于 20 字的段落也会被删掉,避免角色自己写过的话被当成用户说的话写进记忆;如果读不到角色的最近来信,拉信照常进行,只是跳过这一步并记一条警告。
- **附件**:只记录元数据(文件名、类型、大小、是否内嵌)。所有图片部件无论 disposition 都算附件,带文件名的内嵌部件(例如以 inline 方式附上的 `.txt` / `.ics`)也算附件且不会并入正文;附件内容不会被解析、不会进入提示词或发给模型,角色只知道"收到了一个什么文件"。原始邮件(含附件)会作为 `.eml` 完整归档到 `archive/YYYY-MM-DD/run-*/inbox_raw/` 以便追溯。

如果你想统一控制模型输出的文本语言,可以在 `llm` 下增加 `language`:

```yaml
llm:
  language: "简体中文"
  stage1:
    provider: "openai"
  stage2:
    provider: "openai"
  image:
    enabled: true
    provider: "openai"
```

`llm.language` 会固定 Stage 1、Stage 2、`generate-character`、`generate-relationship`、`scene_card` 的文本输出语言,并让最终图片 prompt 跟随目标语言。当前只接受精确值 `简体中文` 和 `English`。

如果只想发送文字邮件,把 `llm.image.enabled=false`:

```yaml
llm:
  image:
    enabled: false
```

关闭后会完全跳过图片生成,Stage 2 不再要求输出 `scene_card`,邮件只发送正文,也不会调用图片 provider。

邮件正文按纯文本发送。Stage 2 使用 `body` 字段输出正文;不会渲染 Markdown。HTML alternative 只做转义、换行和段落包装。

### 先不配邮箱试一下

`llm` 段与模型提供方凭据配置好之后，不配邮箱也能看到一封信。`mail` 段可以保留占位值，也不需要先选择 profile（未选择时按 `llm.language` 使用仓库自带的刻晴或 Keqing profile）。

```bash
python3 -m dropline demo                    # 角色的首封信
python3 -m dropline demo --reply reply.txt  # 再以 reply.txt 作为来信，得到角色的回信
```

demo 不读取邮箱、不发送邮件，也不修改现有会话与 `state.db`；信件、配图和归档写入 `demo_output/<时间戳>/index.html`。每一轮都调用真实模型，`--reply` 的费用约为单轮的两倍。`reply.txt` 第一行可写 `Subject: ...` 作为主题，其余内容为正文。

### 生成第一个角色 + 关系

仓库自带两套可直接使用的 profile:`刻晴`(原神)+ 关系 `青梅竹马`,以及 `keqing`(Genshin Impact)+ 关系 `childhood-friends`,可以直接跳到[运行一次 pipeline](#运行一次-pipeline)。要生成自己的角色:

```bash
# 动漫/游戏角色:附带作品名
python3 -m dropline generate-character --character "胡桃" --work "原神"

# 现实公众人物:不填作品名,自动走"公开形象优先"模式
python3 -m dropline generate-character --character "某位作家"

# 生成关系 prompt。--name 是之后传给 select 的关系名;不填则取描述的前 24 个字符
python3 -m dropline generate-relationship \
    --character "胡桃" \
    --relationship "诗社认识的笔友,爱开玩笑但真诚" \
    --name "笔友"
```

两个生成命令都不会覆盖已存在的角色或关系。

### 运行一次 pipeline

```bash
# 选中 active profile(会自动创建 session);这里用的是仓库自带的示例 profile
python3 -m dropline select --character "刻晴" --relationship "青梅竹马"

# 初始化 session 的 memory 和 state.db
python3 -m dropline init-state

# 立即跑一次完整流程(拉信 → 理解 → 写回信 → 发送 → 归档)
python3 -m dropline run-once
```

> ⚠️ 首次运行语义:第一次 `run-once` 不会处理历史来信,只会建立首封主动邮件;首封主动邮件之前已经收到的来信可能不会进入对话。

> 💡 如果不想记命令参数,直接 `python3 -m dropline` 进入交互式 CLI,输命令名后会自动追问所需参数。

---

## 🧠 记忆系统

session 的记忆分 8 类,Stage 1 只负责**提议**,代码负责**裁决**是否写入:

| 文件 / 目录                       | 类型       | 典型内容                                 |
| --------------------------------- | ---------- | ---------------------------------------- |
| `memory/user_profile.json`        | 稳定事实   | 用户长期目标、核心偏好(门槛最高)         |
| `memory/relationship_memory.json` | 关系约定   | 称呼、共同梗、关系定义                   |
| `memory/active_arc.json`          | 进行中主线 | 最近 7 天内反复出现、未解决(最多 1~2 条) |
| `episodes/user/*.json`            | 用户短期   | 日常心情、临时烦恼(只有最近 7 天会进入提示词,没有自动降权) |
| `episodes/character/*.json`       | 角色短期   | 角色本次处理的事务                       |
| `memory/conflict_notes.json`      | 冲突记录   | 新信息与旧记忆冲突,先入此处等待二次确认  |
| `memory/world_timeline.json`      | 世界时间线 | 角色自己的事务线与配角近况(最多 3 条开放线) |
| `memory/suppressed.json`          | 删除记录   | 你手动删除过的记忆,模型不得再写回        |

除 `world_timeline.json` 是 JSON 对象外,其余记忆文件(含 `suppressed.json`)和 episode 都是纯 JSON 数组,UTF-8 纯文本,可直接打开手工编辑;pipeline 每次运行后会重写它们。

晋升门槛由代码执行,模型自报的 confidence / durability 只是必要条件,不是充分条件:

- 候选记忆的 `evidence` 必须能在其 `source_message_id` 指向的那封来信(主题或正文)里找到:归一化后原样包含,或与某一句近乎逐字(字符 3-gram 覆盖率 ≥ 0.8 且否定状态一致,所以漏掉"不"的改写不算);少于 4 个汉字或 2 个英文单词的引用不算。找不到的候选只留在 episode,不进长期记忆。
- 用户在信里明确要求("记住……"、"别忘了……"、"以后叫我……"、"remember …")或明确更正(更正说法见下文)且该句引用了这条内容,当封即可写入 user_profile 或 relationship_memory;"不要记住"、"我记得小时候"这类不算。其余内容以及所有新的 active_arc,必须在至少 2 个不同的来信日期被提到(按候选所引那封信的 Date 头算,同一天多封只算一次;没有 Date 头的信不计日期,也不用处理日期代替)。
- transient 的候选永远不写,active_arc 要求 confidence ≥ 0.75;除非用户明确要求或更正,user_profile 要求 confidence ≥ 0.85、durability 为 stable 且 content 不带"今天、这周"之类措辞,relationship_memory 要求 confidence ≥ 0.8。每封信最多新增 2 条 user_profile、1 条 relationship_memory、1 条 active_arc,同一封信内按 confidence 从高到低取;更新已有条目和冲突覆盖不占这个配额。
- 与旧记忆相反的说法(含 active_arc)先进 conflict_notes(否定词映射覆盖 喜欢/不喜欢、是/不是、有/没有、希望/不希望、会/不会、不再、从不 以及英文 not / never / no longer / doesn't 等)。用户在信里明确更正("我说错了"、"更正一下"、"不是……而是……";"其实"只在同句带否定或回指"之前/上次"时算)会立即覆盖(不适用于 active_arc);否则要在第 2 个不同日期再次出现才覆盖。被覆盖的旧条目保留在文件里并标记 `status: superseded`,不再进入提示词。
- 你手动删除的记忆会记入 `memory/suppressed.json`,模型之后再提出同样内容也不会写回。

完整规则见 [docs/memory_promotion_rules.md](docs/memory_promotion_rules.md)。

---

## 🗂️ 记忆管理界面

想看看角色到底记住了你什么,或者改掉记错的内容,可以打开本地网页:

```bash
python3 -m dropline memory-ui
# 可选:--host 127.0.0.1  --port 8765(0 表示随机端口)  --no-browser(不自动打开浏览器)
```

命令会在本机启动一个默认只监听 `127.0.0.1` 的小服务,打印访问地址并自动打开浏览器,Ctrl+C 退出;没有 active profile 时会报错退出。页面是单个 HTML 文件,不引用任何外部资源,离线可用,适配手机宽度和系统深色模式,界面文案跟随 `llm.language`(简体中文 / English)。

页面按当前 active session 分区显示:

| 分区                             | 内容                                                                     | 能做什么                                                                      |
| -------------------------------- | ------------------------------------------------------------------------ | ----------------------------------------------------------------------------- |
| 用户画像 / 关系记忆 / 进行中主线 | 每条记忆的内容、为什么重要、依据、来源日期,以及状态徽标(生效中 / 已被替代) | 新增、编辑、删除                                                              |
| 待确认的冲突                     | 来信里与旧记忆相反、还在等第二次确认的说法                               | 「保留旧值」丢弃新说法;「采用新值」写入新说法,旧条目标记 `status: superseded` |
| 已删除的记忆(墓碑)               | 你删除过的内容                                                           | 「恢复」移除墓碑                                                              |
| 最近 7 天 episode                | 用户侧与角色侧的短期记录                                                 | 只读                                                                          |

`world_timeline.json` 不在页面中显示,需要时手工编辑。

手动新增的条目 `confidence` 为 1.0、`evidence` 记为 `manual entry`,不经过晋升门槛;手动修改会在 `evidence` 里追加 `manual edit`。手动新增会立即覆盖与之矛盾的旧条目(旧条目标记 `superseded`),与已被替代条目内容相同的新增会把它恢复为生效,而不是再建一条。

**删除的语义**:在页面上删除一条记忆,会把它从记忆文件里移除,并在 `memory/suppressed.json` 写一条墓碑;之后模型再提出同样的内容也不会写回。「恢复」只是移除墓碑,记忆本身不会自动回来,需要的话再手动新增(新增与墓碑相同的内容时,墓碑会自动移除)。

**pipeline 运行期间**:pipeline 运行时持有 `pipeline.lock`,此时页面上的修改会被拒绝并提示"a pipeline run is in progress, retry later",避免两边同时改写记忆文件;查看不受影响。有未完成的发信批次时(信已发出但记忆尚未提交,或 SMTP 发送失败、等待重发),修改同样会被拒绝并提示"a sent letter is still being committed, retry later",因为下一次 run 会先恢复该批次并覆盖页面上的修改。

**安全**:服务默认只绑定 `127.0.0.1`;所有修改请求都必须带上启动时随机生成、注入在页面里的令牌,并且 `Origin` / `Host` 头必须指向这个服务本身,所以其他网页无法借你的浏览器改动记忆;响应一律 `Cache-Control: no-store`。如果用 `--host` 绑定到别的地址,请直接用那个地址打开页面(绑定 `0.0.0.0` / `::` 时打印的是回环地址,且 `Host` 头必须是 IP 字面量或 `localhost`,不接受域名)。**`--host` 不是 `127.0.0.1` 时,任何能连到该端口的人都可以读取并修改记忆**——页面和令牌都是无需登录就下发的——只应在可信网络内配合防火墙或 SSH 隧道使用;以这种方式启动时命令会打印一条 WARNING。

---

## ✉️ 信件形式

每封信的形式由代码在 Stage 2 之前选定(以项目名和批次为种子,同一批次重试结果不变),模型只负责写:

| 形式          | 权重 | 用户收到的内容                                                     |
| ------------- | ---- | ------------------------------------------------------------------ |
| `letter`      | 70   | 普通信件                                                           |
| `note`        | 15   | 短笺,约 150 字(英文约 100 词),只说一件事,不配图                    |
| `enclosure`   | 8    | 正信末尾用分隔线附一段附件(食谱、清单、路线),配图以附件物件为主     |
| `cast_letter` | 7    | 由 `cast_relations.md` 中的配角代笔,发件人显示为该配角,不配图      |

首封信固定为 `letter`。`cast_letter` 还需同时满足:主动信模式、距首封角色信满 7 天、上一封信不是 `cast_letter`、`cast_relations.md` 中至少有一个 `##` 配角名;任一条件不满足时退化为 `letter`。

---

## ⏰ 定时调度

推荐模式:**定时拉起一次 `scheduler-tick`,由它自己判断是否到点**,而非常驻进程。

### 一键安装

```bash
python3 -m dropline install-scheduler --config /绝对/路径/config.yaml --yes
python3 -m dropline uninstall-scheduler --config /绝对/路径/config.yaml --yes
```

两个命令都会要求确认,加 `--yes` 跳过;无人值守时不加会停在确认提示并以退出码 1 取消。

可选参数:

- `--task-name` 自定义任务名(默认 `dropline`)
- `--python` 指定 Python 解释器(默认跟随当前 `sys.executable`)
- `--no-load` 只写出安装产物,不调用 `launchctl` / `schtasks`。注意 macOS 上 plist 仍会被复制到 `~/Library/LaunchAgents/`,launchd 会在下次登录时自动加载;不想这样就手动删掉它

日志统一输出到:

- `runtime_logs/dropline.out.log`
- `runtime_logs/dropline.err.log`

触发逻辑:每 `schedule.check_every_minutes` 分钟唤起一次;不在时间窗口或未到每日目标发送时间则快速退出,到点则跑一次完整 pipeline。

完整调度配置项:

```yaml
schedule:
  enabled: true # 调度总开关
  window_start: "20:00" # 每天最早发送时间
  window_end: "23:59" # 每天最晚发送时间(设为小于 start 即跨午夜)
  daily_target_pick_time: "00:05" # 过了这个时间,dropline 才锁定当天的发送时刻
  check_every_minutes: 30 # OS 定时器多久唤起一次 scheduler-tick
  silence_cadence: [[0, 1], [3, 2], [7, 3], [14, 7]] # [min_silence_days, every_n_days];可省略,省略时即为此默认值
```

故障处理相关的键(`retry_after_minutes`、`max_runs_per_day`、`max_batch_attempts`)见下文「故障处理与告警」。

`silence_cadence` 在用户未来信期间降低主动信的频率。沉默天数从用户上一封来信算起;用户从未来信时从首封角色信算起。取 `min_silence_days` 不超过沉默天数的最后一项,得到 `every_n_days`;距上一封已发角色信满 `every_n_days` 天才写主动信。默认表的含义:用户 3 天内来过信时每天写,沉默 3 天起每 2 天写一封,7 天起每 3 天,14 天起每 7 天。回复新来信的时机不受影响。当天不写时,run 记为 `skipped`,调度器视当天已执行。配置要求首项为 `0`、`min_silence_days` 严格递增、`every_n_days >= 1`。天数按 `project.timezone` 下的日历日期计算,跨午夜窗口在次日凌晨发出的信计入次日。`run-once` 同样遵守节奏,`run-once --force` 跳过节奏判定。

每天的实际发送时刻会在时间窗口内**随机选取**(按日期固定),角色不会每天卡在同一分钟写信。

调度窗口支持跨午夜。例如:

```yaml
schedule:
  window_start: "22:00"
  window_end: "01:00"
```

这表示从目标日期当天 22:00 到次日 01:00。次日 01:00 之后不会继续补发这个窗口内的任务。

窗口长度必须至少等于一个 `check_every_minutes` 周期。随机目标会在截止时间前预留一个检查周期，避免正常定时检查也错过目标；系统休眠或延迟唤醒仍可能错过窗口。

### macOS (launchd)

```bash
# 查看任务状态
launchctl print gui/$(id -u)/dropline

# 手动立即触发
launchctl kickstart -k gui/$(id -u)/dropline

# 手动卸载
launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/dropline.plist
rm ~/Library/LaunchAgents/dropline.plist
```

### Windows (Task Scheduler)

```powershell
# 查看任务状态
schtasks /Query /TN "dropline" /V /FO LIST

# 手动立即触发
schtasks /Run /TN "dropline"

# 手动卸载
schtasks /Delete /TN "dropline" /F
```

---

## 🛠️ 故障处理与告警

无人值守运行时,dropline 会自己收住常见故障,并在需要人介入时发邮件告诉你。

### 失败后怎么重试

- **先退避,再重试**:一次 run 失败后,调度器至少等 `schedule.retry_after_minutes` 分钟才会再试(tick 日志事件 `skipped_backoff`);每天由调度器触发的 run 不超过 `schedule.max_runs_per_day` 次(`skipped_daily_limit`),手动 `run-once` 不受此限制;"昨日漏发补发"只会尝试 1 次(`catch_up_succeeded` / `catch_up_skipped` / `catch_up_failed`)。被沉默节奏跳过的 run 记为 `run_skipped`(补发路径记为 `catch_up_skipped`),占用每日次数,并视为当天已执行。成功一次后连续失败计数归零;节奏跳过不归零,因为这次没有生成也没有发信。拿不到 run 锁的 run(例如手动 `run-once` 与 tick 撞上)只记为 `error_stage=lock`:不算失败(不退避、不告警),也不占用每日次数和那一次补发机会。
- **重试复用归档产物**:同一批次(同一 `batch_id`)重试时,若上次失败的 run 记录的归档产物由 24 小时内开始的 run 写出,则复用这些产物:`stage1.json` 和 `stage2.json` 都可用时,直接跳过 Stage 1 / Stage 2 进入配图和发信;只有 `stage1.json` 可用时,只重跑 Stage 2;`stage1.json` 不可用时,两个阶段都重跑。更早的草稿会被丢弃,两个阶段重新执行。日志会写明这些产物取自哪个失败 run(`reused_run_id=...`)。
- **来信隔离**:reply 模式的 run 在 stage1 / stage2 / validation 阶段失败时(配图供应商故障不是来信的问题,不计入),本批来信的 `attempt_count` +1 并记录 `last_error`,按来信所在的 `(UIDVALIDITY, UID)` 行计数,旧 epoch 里同号的来信不会被一起计数;达到 `schedule.max_batch_attempts` 次(Stage 2 校验失败时上限为 `min(max_batch_attempts, 2)`)就被**隔离**(`quarantined_at`)。被隔离的来信不再进入批次,下一次 run 会恢复为主动来信模式(仍受 `schedule.silence_cadence` 约束),不会让一封坏信卡住整个角色。`show-inbox` 会标出 `QUARANTINED` 和 `last_error`,并打印每行的 `uidvalidity`;修好问题后用 `requeue-inbound --uid N` 把已隔离的来信放回队列(已回复或仍在排队的 uid 会给出相应提示,不会被改动),`delete-inbound --uid N` 也可以直接删掉它。两条命令都只接受 uid:同号来信存在于多个 UIDVALIDITY epoch 时优先当前 epoch,否则取最新的 epoch,所以迁移前保留的旧行(epoch 0)仍然能被删掉。
- **发出的信不会重发**:邮件已发出但收尾失败(例如记忆写入失败)时,下一次 run 会先按存储的发件记录恢复该批次,再检查新信;恢复时不重新生成,也不重发。这类失败记为 `pipeline` 阶段,不会被误记为 `imap`,也不计入来信的尝试次数。
- **配图降级**:`llm.image.on_failure` 默认 `abort`(保持"图片是硬门槛");设为 `text_only` 时图片生成失败只记 WARNING,并在归档目录写 `image_failure.json`,邮件改为纯文本发送。
- **僵尸 run 自动收尾**:每次 `scheduler-tick` 开始时,`started_at` 早于 6 小时前且仍为 `running` 的 run 会被自动标为 `failed`(`error_stage=stale_running`);`mark-stale-runs-failed` 仍可手动处理更久远的记录。

### 查看状态

```bash
python3 -m dropline status --config /绝对/路径/config.yaml
```

输出当前 session 的最近一次成功 / 失败 run(run_id、阶段、错误信息)、连续失败次数、未消费与已隔离的来信数、pending 出站数、IMAP 游标(`last_seen_uid` / `last_consumed_uid`,以及 kv 里若存在的 `uidvalidity`)、今日调度状态(`scheduled_for_date` / `target_send_time` / `sent_time` / `runs_today`)和每类告警(`failures` / `quarantine`)最近一次的发送时间。

### 告警邮件

连续失败次数达到 `mail.alerts.after_failures`,或有来信被隔离时,dropline 会用角色邮箱给 `mail.alerts.recipient` 发一封**纯文本系统通知**:发件人显示名固定为 `dropline`(不是角色名),主题以 `[dropline] ` 开头,正文写明这是系统通知而非角色来信,包含失败阶段、错误信息和建议的下一步(看 `runtime_logs/`、`dropline status`、`requeue-inbound`)。每类告警同一天最多发一封——`failures` 对应连续失败阈值,`quarantine` 对应来信被隔离——所以同一天早些时候发过的失败告警不会把隔离告警吞掉;告警本身发送失败只记日志,不影响主流程。

相关配置项(都有默认值,可省略):

```yaml
schedule:
  retry_after_minutes: 120 # 失败后至少等多久再试(必须小于 1440)
  max_runs_per_day: 3 # 调度器每天最多触发几次 run(run-once 不计)
  max_batch_attempts: 3 # 同一批来信最多尝试几次,之后隔离(validation 失败时上限为 min(max_batch_attempts, 2))

mail:
  alerts:
    enabled: true # 告警邮件总开关
    recipient: "you@example.com" # 默认等于 primary_user_recipient
    after_failures: 2 # 连续失败几次后告警

llm:
  image:
    on_failure: "abort" # abort | text_only
```

---

## 🔌 支持的 LLM Provider

| Provider        | 默认文本模型                   | 默认图片模型                 | 图片输入 |
| --------------- | ------------------------------ | ---------------------------- | -------- |
| OpenAI          | `gpt-5.5`                      | `gpt-image-2-2026-04-21`     | ✓ |
| Codex CLI       | `gpt-6-astra`                  | Image Gen 内置工具          | ✓ |
| Claude CLI      | `sonnet`                      | —                            | — |
| Antigravity CLI | `gemini-3.8-flash-high`        | dropline 暂未启用，见下文     | — |
| Gemini          | `gemini-3.1-pro-preview`       | `gemini-3-pro-image-preview` | ✓ |
| Anthropic       | `claude-opus-4-8`              | —                            | ✓ |
| Grok            | `grok-4.20-0309-non-reasoning` | `grok-imagine-image-pro`     | ✓ |
| Qwen (通义千问) | `qwen3-max-2026-01-23`         | `qwen-image-2.0-pro`         | — |
| Doubao (豆包)   | `doubao-seed-2-0-pro-260215`   | `doubao-seedream-5-0-260128` | — |
| DeepSeek        | `deepseek-v4-pro`              | —                            | — |
| GLM (智谱)      | `GLM-5.2`                      | —                            | — |

> 以上是预填默认值，不是实时模型目录。可以用下方的 `models` 和 `set-model` 命令查询并选择模型。

配置原则:

- `llm.stage1.provider` / `llm.stage2.provider` 决定**文本** provider
- `llm.image.provider` 决定**图片** provider
- 只需要配置当前 `llm.stage1.provider`、`llm.stage2.provider`,以及启用图片时的 `llm.image.provider`
- API provider 需要 `api_key`。两阶段文本分别使用 `llm.stage1.model` / `llm.stage2.model`，未指定时使用 `<provider>.text_model`；图片使用 `llm.image.model`，未指定时使用 `<provider>.image_model`。Codex CLI 和 Claude CLI 分别使用已保存的 ChatGPT、Claude 订阅登录态；Antigravity CLI 使用已保存的 Google 登录态。
- 未使用 provider 块可以删除,也可以保留占位;缺 `api_key` / 模型字段不会阻塞启动,等切换 provider 时再补齐
- `llm.image.enabled=false` 时完全跳过图片生成,Stage 2 也不再要求输出 `scene_card`

---

### 在 CLI 中查询和选择模型

```bash
# 查看当前选择和可用 provider，不联网
python3 -m dropline models
# 查询厂商模型列表，并按名称筛选
python3 -m dropline models --provider openai --search gpt
python3 -m dropline models --provider gemini --kind image
python3 -m dropline models --provider codex_cli

# 交互选择：进入后输入 set-model，依次按编号选择阶段、provider 和模型
python3 -m dropline
# dropline> set-model

# 直接指定模型；示例使用自动跟随推荐版本的 Claude CLI 别名
python3 -m dropline set-model --stage stage1 --provider claude_cli --model haiku
python3 -m dropline set-model --stage stage2 --provider claude_cli --model sonnet
# 图片选择使用 --stage image --provider NAME --model ID，并同时启用图片
# 关闭图片：
python3 -m dropline set-model --stage image --disable
```

两个命令均支持 `--config PATH`。选择结果写入 `llm.<stage>.provider` 和 `llm.<stage>.model`，同一家 provider 的 Stage 1、Stage 2 可以使用不同模型；角色与关系生成跟随 Stage 2。旧配置继续使用 provider 块中的默认模型。图片选择 `codex_cli` 时，所选模型负责调用内置 Image Gen 工具，不是独立的图片模型 ID。

| Provider | 查询来源 |
| --- | --- |
| OpenAI、Gemini、Anthropic、Grok、Qwen、DeepSeek | 使用配置中的 API key 查询官方模型接口，自动遍历分页 |
| Codex CLI | 本机 `app-server model/list`，沿用已保存登录态和配置的 `codex_home`；Codex 可能使用自身的目录缓存 |
| Antigravity CLI | 本机 `agy models` |
| Claude CLI | `haiku`、`sonnet`、`opus` 自动跟随推荐版本的别名，不是实时账号模型列表 |
| GLM、豆包 | 从官方目录页提取模型 ID；页面结构变化或访问限制可能导致查询失败 |

查询不会调用文本或图片生成接口，也不会发送邮件。结果会显示来源，但不代表账号一定有权限，也不保证支持结构化输出及 dropline 当前使用的全部参数。图片候选限定在现有适配器范围内，例如 Gemini 的 `generateContent`、OpenAI 的 GPT Image，不包含 Imagen 或 DALL-E。程序不会自动升级模型；未列出的模型和豆包私有 `ep-...` 接入点可通过 `--model ID` 直接设置。

**查询限制：** 2026-09-30 验证时，豆包公开目录未返回可提取的模型 ID；遇到此情况可直接指定 `--model ID`。Claude CLI 别名可以避免固定版本的维护，但不会列出具体版本 ID。官方来源：[OpenAI](https://platform.openai.com/docs/api-reference/models/list)、[Gemini](https://ai.google.dev/api/models)、[Anthropic](https://docs.anthropic.com/en/api/models-list)、[xAI](https://docs.x.ai/developers/rest-api-reference/inference/models)、[千问](https://help.aliyun.com/zh/model-studio/list-models)、[DeepSeek](https://api-docs.deepseek.com/api/list-models)、[Claude 别名](https://code.claude.com/docs/en/model-config)、[GLM](https://docs.bigmodel.cn/cn/guide/start/model-overview)、[豆包](https://www.volcengine.com/docs/82379/1593703)。

API key 和 CLI 登录态仍需单独配置。保存时检查配置结构和 provider 能力，不验证认证，也不发起收费的生成请求。配置以原子替换方式写入，保留无关配置值和文件权限；YAML 注释和排版会被重新格式化。取消、查询失败或配置校验失败时不修改文件。已启动的常驻进程需要重启才能加载新选择。

### 使用 Antigravity CLI

任一或两个文本阶段都可以选择 `antigravity_cli`；角色与关系生成也使用 Stage 2 的 provider。以下纯文本配置无需模型 API key，但仍需配置邮箱的 IMAP/SMTP 凭据。现有配置不会自动切换。

```yaml
llm:
  language: "简体中文"
  stage1:
    provider: "antigravity_cli"
  stage2:
    provider: "antigravity_cli"
  image:
    enabled: false
antigravity_cli:
  executable: "agy"
  text_model: "gemini-3.8-flash-high"
  timeout_seconds: 600
```

[安装 Antigravity CLI](https://antigravity.google/docs/cli/install/) 后，手动运行交互式 `agy` 并登录 Google 账号，再用 `agy models` 查看可用模型标识。适配器要求 **1.2.13 或更新版本**；验证基线为 **1.2.13**，角色、关系生成及两阶段文本均已通过下述合成验收。定时任务应使用 CLI 的绝对路径，并能访问同一个登录态。

每次调用在临时工作目录中运行专用 agent，仅提供 `finish` 工具。`inheritCustomizations: false`、`excludeDefaultComponents: true` 和 `--disable-slash-commands` 分别关闭自定义配置继承、默认 agent 组件及 slash/skill 展开。适配器传入系统提示词和 JSON schema，拒绝非预期工具活动，移除 API key 和其他认证方式的环境变量覆盖，不自动登录或回退到 API provider。详见官方[无界面运行指南](https://antigravity.google/docs/cli/headless/)与[自定义 agent 隔离发布说明](https://github.com/google-antigravity/antigravity-cli/releases/tag/1.2.1)。

调用会消耗账号额度，来信、记忆和角色 prompt 仍会发送给 Google。Antigravity CLI 自身会保存会话与日志；删除 dropline 的临时工作目录不会删除这些记录。认证失效、额度不足、超时或无效结果都会使运行失败。

**图片状态。** Antigravity CLI 确有原生 `generate_image` 工具，使用 [Nano Banana 2](https://antigravity.google/docs/models/)。**2026-09-29** 对 `agy 1.2.13` 的实测中，默认及隔离 agent、Flash 及 Pro 推理模型、带 schema 的 streaming JSON、无 schema 的普通 `--print` 均返回 **500 INTERNAL**，未生成图片，原因未查明。因此 dropline 当前仅接入 `antigravity_cli` 的文本能力，并拒绝将其作为已启用的图片 provider。需要配图时，可设置 `llm.image.enabled: true`、`llm.image.provider: "codex_cli"`，并单独完成 [Codex 图片配置](#使用-codex-订阅)。

**可选的合成验收。** 以下测试会消耗账号额度，使用合成邮件和假的邮件客户端，覆盖角色、关系生成及两阶段文本，**不会读取或发送真实邮件**；此适配器尚未完成真实邮箱验收。升级 CLI 后可运行：

```bash
DROPLINE_ANTIGRAVITY_LIVE=1 \
DROPLINE_ANTIGRAVITY_EXECUTABLE=/absolute/path/to/agy \
python -m pytest -q tests/test_antigravity_cli_live.py
```

### 使用 Claude 订阅

任一或两个文本阶段都可以选择 `claude_cli`；角色与关系生成也使用 Stage 2 的 provider。以下纯文本配置无需模型 API key，但仍需配置邮箱的 IMAP/SMTP 凭据。现有配置不会自动切换。

```yaml
llm:
  language: "简体中文"
  stage1:
    provider: "claude_cli"
  stage2:
    provider: "claude_cli"
  image:
    enabled: false
claude_cli:
  executable: "/absolute/path/to/claude"
  text_model: "sonnet"
  timeout_seconds: 600
```

安装 Claude CLI 后，手动使用 Claude 订阅登录并检查已保存的登录态：

```bash
/absolute/path/to/claude auth login
/absolute/path/to/claude auth status
```

适配器使用已保存的订阅登录态，移除 API key 环境变量覆盖，不自动登录或回退到 API provider。认证失效、额度不足、超时或无效模型结果都会使运行失败。文本生成消耗订阅额度，来信、记忆和角色 prompt 仍会发送给 Claude。定时任务应使用 CLI 的绝对路径，并能访问同一个登录态。

`claude_cli` 不支持图片生成，不能作为已启用的图片 provider。纯文本邮件保持关闭图片即可；需要图片时，可选择其他已支持的图片 provider 并单独配置其凭据。

已验证的 CLI 基线为 **2.1.284**：角色、关系生成和两阶段文本均通过下方合成验收。调用在临时工作目录运行，禁用工具，传入系统提示词和 JSON schema，不持久化会话。安全模式、空设置来源和严格 MCP 配置禁用自定义 hooks、skills、记忆和 MCP 集成；管理员策略仍可能适用。详见官方 [CLI 参考](https://code.claude.com/docs/en/cli-reference)和[无界面运行指南](https://code.claude.com/docs/en/headless)。

**可选的合成验收。** 升级 CLI 后可运行以下测试。它会消耗订阅额度，使用合成邮件和假的邮件客户端，**不会读取或发送真实邮件**：

```bash
DROPLINE_CLAUDE_LIVE=1 \
DROPLINE_CLAUDE_EXECUTABLE=/absolute/path/to/claude \
python -m pytest -q tests/test_claude_cli_live.py
```

### 使用 Codex 订阅

两阶段文本和图片都可以选择 `codex_cli`；角色与关系生成也使用 Stage 2 的 provider。三者均选 Codex 时，无需文本或图片 API key，现有 API provider 仍可单独选择或混用。来信和记忆仍会发送给外部模型处理。

以下示例使用独立登录目录，隔离 dropline 与个人 Codex 指令。请把两个绝对路径替换为本机路径：

```yaml
llm:
  language: "简体中文"
  stage1:
    provider: "codex_cli"
  stage2:
    provider: "codex_cli"
  image:
    enabled: true
    provider: "codex_cli"
codex_cli:
  executable: "/absolute/path/to/codex"
  text_model: "gpt-6-astra"
  reasoning_effort: "high"
  timeout_seconds: 600
  codex_home: "/absolute/path/to/dropline/runtime/codex"
```

安装 Codex CLI 和 Image Gen 技能后，使用 ChatGPT 账号登录，目录与 `codex_home` 保持一致。macOS/Linux 终端命令如下：

```bash
mkdir -p /absolute/path/to/dropline/runtime/codex
CODEX_HOME=/absolute/path/to/dropline/runtime/codex /absolute/path/to/codex login
CODEX_HOME=/absolute/path/to/dropline/runtime/codex /absolute/path/to/codex login status
```

确认状态显示 `Logged in using ChatGPT`。Windows 用户可在单独的终端中将 `CODEX_HOME` 设置为该目录，执行 `codex login` 和 `codex login status` 后关闭该终端。定时任务中的可执行文件路径应使用绝对路径。

仅为登录和状态检查命令设置 `CODEX_HOME`；正常运行 dropline 时，由 `codex_home` 选择认证目录。Image Gen 技能从进程默认 Codex 目录的 `skills/.system/imagegen/SKILL.md` 读取，不随专用认证目录改变。省略 `codex_home` 时，认证使用进程的 `CODEX_HOME` 或 `~/.codex`。程序不会复制凭据或自动发起登录。

适配器强制使用 ChatGPT 认证，移除 API key 环境变量覆盖，关闭无关工具、自动技能指令和 Codex 记忆，并传入本次任务指令和数据。**Codex 0.157.1 仍会读取所选 Codex 目录中的全局 `AGENTS.md`／`AGENTS.override.md`。** 如需隔离个人指令，应使用不含这些文件的专用目录，并在该目录下单独登录一次；仍可使用同一订阅。

图片通过 Image Gen 技能的内置工具生成，不调用技能附带的 API 脚本。Python 根据本次会话 ID 读取唯一 PNG，校验位置、大小和文件头后交给现有流程归档。缺图、多图、文件异常、认证失效、额度不足、超时或无效模型结果都会使对应阶段失败，不自动回退到 API。文本和图片均消耗订阅额度；启用图片时，图片失败仍会阻止发信和记忆提交。

**使用真实邮箱运行。** 先完成邮箱配置并选中角色与关系，再从仓库根目录执行：

```bash
python3 -m dropline run-once --config /absolute/path/to/dropline/config.yaml
```

该命令会真实读取符合条件的邮件、生成回信与配图、发送到 `primary_user_recipient`，并在发送成功后提交记忆。新会话应先运行一次，发送首封主动来信；之后再从白名单地址向角色邮箱发送测试邮件，并再次运行以验证回信。已有会话可以直接发送测试邮件后运行。没有待处理来信时使用主动来信模式；若存在未完成的发信记录，则优先恢复该记录。

QQ 邮箱需要开启 IMAP/SMTP，并在 `mail.character_mailbox.imap.password` 和 `mail.character_mailbox.smtp.password` 中填写邮箱授权码。更换授权码时同时更新这两处；邮箱认证与 Codex 登录分别配置。

**可选的合成验收。** 以下测试与上面的真实收发命令分开使用。

首个 CLI 验证基线为 **0.157.1**。该版本的 `exec --json` 不返回图片产物事件，因此适配器依赖源码中的 [`generated_images/<thread-id>/*.png` 落盘约定](https://github.com/openai/codex/blob/rust-v0.157.1/codex-rs/ext/image-generation/src/artifact.rs)。升级 CLI 后应重跑以下验收。它会消耗合成文本和一张图片的订阅额度，使用临时角色和假的邮件客户端，**不会读取或发送真实邮件**：

```bash
DROPLINE_CODEX_LIVE=1 \
DROPLINE_CODEX_EXECUTABLE=/absolute/path/to/codex \
DROPLINE_CODEX_HOME=/absolute/path/to/dropline/runtime/codex \
python -m pytest -q tests/test_codex_cli_live.py
```

省略 `DROPLINE_CODEX_HOME` 可测试当前默认登录目录。定时任务应使用 CLI 的绝对路径，并能访问同一个登录目录；交互终端调用成功不代表其他系统用户也能使用该登录态。

## 📘 CLI 参考

进入交互式 CLI:

```bash
python3 -m dropline
```

<details>
<summary><b>完整命令清单</b></summary>

| 命令                                        | 说明                                                                       |
| ------------------------------------------- | -------------------------------------------------------------------------- |
| `models` / `set-model` | 查询模型目录，分别选择各阶段的 provider 和模型 |
| `list`                                      | 列出所有角色与关系                                                         |
| `show-active`                               | 显示当前 active profile                                                    |
| `show-inbox` / `show-outbox`                | 查看当前 session 的收/发件箱                                               |
| `export`                                    | 把 session 的往来信件导出为可打印的 HTML 页面(`export_output/`);`--behind-the-scenes` 附带两阶段细节 |
| `generate-character`                        | LLM 生成角色 prompt(persona/world_state/…)                                 |
| `generate-relationship`                     | LLM 生成关系 prompt                                                        |
| `select`                                    | 选中角色 + 关系为 active,并创建 session                                    |
| `delete-session`                            | 删除目标 session 的 memory/episodes/archive;可用 `--yes` 跳过确认          |
| `delete-inbound`                            | 删除单条 inbound(`--uid`)或整箱清空(`--all`);可用 `--yes` 跳过确认         |
| `delete-outbound`                           | 删除单条 outbound(`--message-id`)或整箱清空(`--all`);可用 `--yes` 跳过确认 |
| `requeue-inbound`                           | 清除一封来信的隔离标记与失败计数(`--uid`),让它重新进入队列                 |
| `init-state`                                | 初始化当前 active session 的 memory 和 state.db                            |
| `run-once`                                  | 立即执行一次完整 pipeline;`--force` 跳过 `schedule.silence_cadence` 判定   |
| `demo`                                      | 用内存邮箱和临时会话把首封信（加 `--reply FILE` 时再加一封回信）写入 `demo_output/`；每一轮都调用真实模型 |
| `scheduler-tick`                            | 执行一次调度检查,到点才跑 pipeline                                         |
| `mark-stale-runs-failed`                    | 把当前 active session 中超过指定天数仍为 running 的 run 标为 failed        |
| `status`                                    | 查看当前 session 的最近 run、失败计数、收/发件箱状态与今日调度              |
| `install-scheduler` / `uninstall-scheduler` | 安装 / 卸载系统定时任务                                                    |
| `reset-dev-state`                           | 清空所有 session、日志、数据库,再为当前 active 重建一个空 session;可用 `--yes` 跳过确认 |
| `memory-ui`                                 | 打开本地网页查看、新增、修改、删除记忆,处理冲突,恢复已删除的记忆;删除会写入墓碑 |

</details>

## 📚 更多文档

- [examples/conversation_keqing.cn.md](examples/conversation_keqing.cn.md) — 一段真实的首轮通信(首封主动信 + 第一轮),含配图与幕后
- [docs/run_pipeline.md](docs/run_pipeline.md) — Pipeline 每阶段的输入输出约定
- [docs/memory_promotion_rules.md](docs/memory_promotion_rules.md) — 记忆晋升的完整规则

---

## 📝 License

本项目基于 [MIT License](LICENSE) 开源 — 你可以自由使用、修改、分发,只需保留版权声明。
