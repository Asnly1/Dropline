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
- **图片是硬门槛**:若启用图片生成且失败,本轮运行中断,memory 不受污染
- **先恢复再处理新信**：未完成的发件批次优先恢复。生成或 SMTP 失败不改记忆；邮件确认发送后的记忆提交若中断，按固定批次恢复，不重新生成回复。
- **归档留痕**:每次运行的输入、Stage 1/2 输出、生成的图片都保存在 `archive/YYYY-MM-DD/run-*/`

> 📬 **看真实运行:** [**examples/conversation_keqing.cn.md**](examples/conversation_keqing.cn.md) 完整走一遍刻晴的 `init-once` 主动来信 + 第一轮一来一回——附每轮真实生成的配图,以及每封回信背后 Stage 1 记忆候选的可折叠「幕后」。([English](examples/conversation_keqing.en.md))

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
- CLI 默认按"角色名 + 关系描述"交互,slug 只是内部目录键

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

`ssl` 表示直连 SMTP_SSL,`starttls` 表示普通 SMTP 连接后升级 STARTTLS,`none` 表示不启用传输层加密。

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

```bash
# 动漫/游戏角色:附带作品名
python3 -m dropline generate-character --character "刻晴" --work "原神"

# 现实公众人物:不填作品名,自动走"公开形象优先"模式
python3 -m dropline generate-character --character "某位作家"

# 生成关系 prompt
python3 -m dropline generate-relationship \
    --character "刻晴" \
    --relationship "青梅竹马,久别重逢,通信克制但熟悉"
```

### 运行一次 pipeline

```bash
# 选中 active profile(会自动创建 session)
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

session 的记忆分 7 类,Stage 1 只负责**提议**,代码负责**裁决**是否写入:

| 文件 / 目录                       | 类型       | 典型内容                                 |
| --------------------------------- | ---------- | ---------------------------------------- |
| `memory/user_profile.json`        | 稳定事实   | 用户长期目标、核心偏好(门槛最高)         |
| `memory/relationship_memory.json` | 关系约定   | 称呼、共同梗、关系定义                   |
| `memory/active_arc.json`          | 进行中主线 | 最近 7 天内反复出现、未解决(最多 1~2 条) |
| `episodes/user/*.json`            | 用户短期   | 日常心情、临时烦恼(14~30 天后降权)       |
| `episodes/character/*.json`       | 角色短期   | 角色本次处理的事务                       |
| `memory/conflict_notes.json`      | 冲突记录   | 新信息与旧记忆冲突,先入此处等待二次确认  |
| `memory/world_timeline.json`      | 世界时间线 | 角色自己的事务线与配角近况(最多 3 条开放线) |

除 `world_timeline.json` 是 JSON 对象外,其余记忆文件和 episode 都是纯 JSON 数组,UTF-8 纯文本,可直接打开手工编辑;pipeline 每次运行后会重写它们。

晋升门槛严格:一次性情绪、未证实的推测、角色自行补充的细节**不得**晋升。完整规则见 [docs/memory_promotion_rules.md](docs/memory_promotion_rules.md)。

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
python3 -m dropline install-scheduler --config /绝对/路径/config.yaml
python3 -m dropline uninstall-scheduler --config /绝对/路径/config.yaml
```

可选参数:

- `--task-name` 自定义任务名(默认 `dropline`)
- `--python` 指定 Python 解释器(默认跟随当前 `sys.executable`)
- `--no-load` 仅生成安装产物,不实际注册到系统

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
| `init-state`                                | 初始化当前 active session 的 memory 和 state.db                            |
| `run-once`                                  | 立即执行一次完整 pipeline;`--force` 跳过 `schedule.silence_cadence` 判定   |
| `demo`                                      | 用内存邮箱和临时会话把首封信（加 `--reply FILE` 时再加一封回信）写入 `demo_output/`；每一轮都调用真实模型 |
| `scheduler-tick`                            | 执行一次调度检查,到点才跑 pipeline                                         |
| `mark-stale-runs-failed`                    | 把当前 active session 中超过指定天数仍为 running 的 run 标为 failed        |
| `install-scheduler` / `uninstall-scheduler` | 安装 / 卸载系统定时任务                                                    |
| `reset-dev-state`                           | 清空所有 session、日志、数据库后按当前 active 重建;可用 `--yes` 跳过确认   |

</details>

## 📚 更多文档

- [examples/conversation_keqing.cn.md](examples/conversation_keqing.cn.md) — 一段真实的首轮通信(init-once + 第一轮),含配图与幕后
- [docs/run_pipeline.md](docs/run_pipeline.md) — Pipeline 每阶段的输入输出约定
- [docs/memory_promotion_rules.md](docs/memory_promotion_rules.md) — 记忆晋升的完整规则

---

## 📝 License

本项目基于 [MIT License](LICENSE) 开源 — 你可以自由使用、修改、分发,只需保留版权声明。
