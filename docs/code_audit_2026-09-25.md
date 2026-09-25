# dropline 代码审查报告

审查日期：2026-09-25。代码基线：`b3b9840`（审查开始时工作区干净）。

本次派遣四个 **GPT-6 Astra、reasoning effort=high** 子代理，分别审查核心流水线、外围入口、唯一真源、精简重构。主线程核查关键调用链、重跑功能复现、执行全量测试并合并重复发现。范围包括 `dropline/`、`tests/`、README、中英文规则文档、示例配置、打包配置及 CI。

本次只交付审查报告和离线复现脚本，未修复生产代码。没有连接真实 IMAP/SMTP、调用真实 LLM/图片服务、安装系统调度任务或操作用户现有会话。Windows 项检查了生成代码与解析行为，未在 Windows 主机运行；外部供应商当前接口兼容性不在已验证结论内。

## 1. 结论与优先级

合并后共 **14 项主要发现：9 项功能缺陷、2 项唯一真源问题、3 项精简重构建议**。跨类别问题只计一次。P1 表示优先处理的漏信、重复回复、恢复失败或核心契约失效；P2 表示有条件触发的功能错误和实际规则漂移；P3 表示不紧急的维护改进。

| 编号 | 优先级 | 问题 | 建议处理方式 |
| --- | --- | --- | --- |
| F1 | P1 | 新来信改变批次，绕过旧发件恢复 | 先恢复固定的未完成批次，再接纳新批次 |
| F2 | P1 | 硬中断后丢失 Stage 2 数据库路径，无法恢复 | 发信前持久化恢复检查点，恢复前先验证归档 |
| F3 | P1 | IMAP 头读取失败后仍推进游标，永久漏信 | 读取失败向上传播，游标保持不变 |
| F4 | P1 | 图片失败前已经提交用户记忆 | 暂存记忆变化，发送成功后可恢复地提交 |
| F5 | P2 | 中文否定冲突识别错误 | 否定归一化保留谓词，先记录冲突 |
| F6 | P2 | 单 part 二进制邮件阻塞收信 | 统一按 MIME 类型提取正文 |
| F7 | P1 | 调度安装解引用 venv 的 Python 路径 | 保留解释器符号链接，统一路径处理 |
| F8 | P2 | 跨午夜窗口正常周期检查也可能漏发 | 随机目标给检查周期留出时间 |
| F9 | P2 | REPL 破坏 Windows 路径 | 按平台处理参数转义和引号 |
| S1 | P2 | 生产提示规则与记忆晋升代码不一致 | 统一政策、候选类型、数量和证据标准 |
| S2 | P2 | Schema 与解析器类型不一致，可绕过语言检查 | 复用已有严格字符串数组校验 |
| R1 | P2 | 两套成功收尾逻辑已出现错误分类漂移 | 恢复与正常运行复用成功收尾 |
| R2 | P3 | 手写 JSON 括号和转义扫描器 | 使用标准库 `JSONDecoder.raw_decode` |
| R3 | P3 | 无消费者的旧模型和入口 | 删除确认无用的定义，保留历史数据兼容 |

**用户已确认两项验收口径：整轮成功后才提交记忆；记忆晋升按文档收紧代码，跨日证据、角色主线持续性及单封新增数量上限由代码执行。** F4、S1 的方案据此编写；归档输入和模型输出用于故障追溯，不等于提交会话记忆。

## 2. 验证结果与边界

在 `/tmp` 创建 Python **3.12.13** 隔离环境，安装项目已有依赖，未向系统 Python 或项目配置写入依赖变更。

| 检查 | 结果 | 说明 |
| --- | --- | --- |
| `python -m pytest -q` | **243 passed，24 subtests passed** | 既有测试全部通过，耗时 5.30 秒 |
| `python -m ruff check dropline tests` | **113 条诊断** | 本次安装 Ruff 0.16.9；包含环境配置影响 |
| `python -m ruff check --isolated dropline tests` | **111 条诊断** | 排除环境配置后仍未通过，主要是导入、注解和风格规则 |
| `python -m ruff check --isolated --select E4,E7,E9,F dropline tests` | **通过** | 仅证明这一显式规则集通过，不能表述为 CI 全绿 |
| 新增离线故障复现 | 见各项证据 | 使用临时仓库、现有 fake client、内存替身和模拟异常 |

`pyproject.toml` 未固定 Ruff 版本，也未声明项目 lint 规则集，CI 直接安装开发依赖后运行默认规则。建议显式声明项目采用的规则集，并记录或约束开发检查工具版本。不要在修功能时批量修复全部风格诊断。未运行 Python 3.13 矩阵，也未查询或触发远端 CI。

## 3. 功能缺陷

### F1 · P1：恢复入口依赖重新聚合的批次，新增邮件会造成重复回复

**位置：** [pipeline.py:83](/Users/hovsco/Documents/Personal_Project/dropline/dropline/pipeline.py:83)、[pipeline.py:439](/Users/hovsco/Documents/Personal_Project/dropline/dropline/pipeline.py:439)、[pipeline.py:555](/Users/hovsco/Documents/Personal_Project/dropline/dropline/pipeline.py:555)。

程序先拉取全部未消费来信、按发件人聚合并计算新 `batch_id`，之后才查询该批次的历史发件。若上次 SMTP 已成功，但角色记忆写入失败，旧来信仍未消费。此时同一发件人新增一封邮件，新旧邮件组合得到不同 `batch_id`，原发件记录无法命中，系统重新生成回复并再次回复旧内容。

**复现证据：** 使用现有 `FailingCharacterMemoryManager` 制造发信后的失败，再追加 UID 2。第二轮成功，但 `sent_count=2`、`stage1_calls=2`，第二轮输入仍包含旧 `<msg-1@example.com>` 和新 `<msg-2@example.com>`。原 pending 发件失败后遇到新邮件也存在相同的查找缺口；主动信跨日改变日期批次同样需要覆盖。

**解决方法：** 在创建新批次前优先恢复当前 session 的未完成批次，使用已经归档的原始批次成员、固定 `batch_id` 和发件记录。`sent` 状态只完成记忆及消费收尾；`pending` 按既有内容处理重试。给原批次持久化明确的完成状态，新 UID 保留到下一批，避免恢复任务无限重复。

**验收：** 分别在 pending、sent 但记忆未完成状态下加入同发件人新信，旧信不重新调用 LLM、不重新生成第二封回复；新信不被误消费。补跨日主动信恢复用例。

### F2 · P1：Stage 2 文件存在，但硬中断后数据库没有恢复路径

**位置：** [pipeline.py:240](/Users/hovsco/Documents/Personal_Project/dropline/dropline/pipeline.py:240)、[pipeline.py:289](/Users/hovsco/Documents/Personal_Project/dropline/dropline/pipeline.py:289)、[pipeline.py:466](/Users/hovsco/Documents/Personal_Project/dropline/dropline/pipeline.py:466)。

`stage2.json` 在发信前已经写入文件，但 `runs.stage2_path` 仅在成功或普通异常收尾时保存。进程终止没有经过 `except Exception`，就会遗留 pending/sent 发件记录和空的 Stage 2 数据库路径。恢复流程依赖该路径，并且 pending 路径在验证归档前就重发。

**复现证据：** fake SMTP 记录成功发送后抛出 `KeyboardInterrupt`，模拟不经过正常收尾的终止。实际 `stage2_file_exists=true`、`stored_stage2_path=null`。重试后 `sent_count=2`，报 `Recorded outbound message is missing archived stage2 metadata.`，入站仍未消费。

**解决方法：** 在记录 pending、调用 SMTP 之前持久化 Stage 1/2 路径、固定批次成员等恢复必需信息；将相关数据库写入放在同一事务中。恢复时先读取并校验归档，再执行任何发件。已有缺路径记录可在校验归档所属 run/session 后，从确定的原归档位置修复索引，不能仅清除 pending 然后重新生成。

**验收：** 在 pending 已写、SMTP 返回、sent 标记已写三个时点分别中断，重启后都能恢复完成。SMTP 接收与本地状态写入之间仍存在确认不确定性，不能用 Message-ID 或本地事务声称保证 SMTP 恰好发送一次；本项要修的是可确定的本地恢复信息缺失。

### F3 · P1：IMAP 头读取失败被吞掉，游标越过未识别的邮件

**位置：** [mail.py:93](/Users/hovsco/Documents/Personal_Project/dropline/dropline/mail.py:93)、[mail.py:123](/Users/hovsco/Documents/Personal_Project/dropline/dropline/mail.py:123)、[pipeline.py:416](/Users/hovsco/Documents/Personal_Project/dropline/dropline/pipeline.py:416)。

白名单扫描遇到 From 头 FETCH 失败时记录日志并继续；最高已见 UID 却按原搜索结果计算。无法读取与确定不在白名单被混为一类，最终把读取失败的来信永久排除在后续查询之外。

**复现证据：** 搜索返回 UID 1、2。UID 1 是用户来信，但头读取返回 `NO`；UID 2 正常读取且不在白名单。整轮竟然 `success=true`、`mode=initiative`、`seen_cursor=2`，没有保存用户来信。

**解决方法：** 无法读取头时让本轮失败，保持游标供下次运行重试，不转为主动发信。只有能判定为暂态的网络错误沿用现有即时重试机制；当前 FETCH 失败产生的普通 `RuntimeError` 并不自动满足即时重试条件。若以后要跳过已删除 UID，应另行确认服务器端确实不存在，不能吞掉所有 FETCH 异常。

**验收：** 首次头读取失败、下次成功，第一次游标不变，第二次仍能取到原 UID 并正常回复。

### F4 · P1：图片失败时用户记忆已经改变，违反确认后的提交契约

**位置：** [pipeline.py:211](/Users/hovsco/Documents/Personal_Project/dropline/dropline/pipeline.py:211)、[pipeline.py:248](/Users/hovsco/Documents/Personal_Project/dropline/dropline/pipeline.py:248)、[memory.py:41](/Users/hovsco/Documents/Personal_Project/dropline/dropline/memory.py:41)。

Stage 1 成功后立刻调用 `write_user_side`，先写用户 episode，再晋升长期记忆；之后才执行 Stage 2、图片生成、SMTP。因此这些后续阶段失败，都可能已经改变会话记忆。现有图片失败测试只断言未发信和未消费，没有检查记忆文件。

**复现证据：** 注入满足现有晋升条件的候选“用户喜欢夜跑”，evidence 为“请记住我喜欢夜跑”，并让图片生成失败。实际 `success=false`、`error_stage=image`、`sent_count=0`，但 `user_profile_changed=true`，另新增 1 个用户 episode 文件。

**解决方法：** Stage 1 只形成待提交变化。Stage 2 已收到 `stage1_result`，最小方案可以使用旧的已提交记忆加本轮结果；若确实需要看到晋升后的视图，在内存中构造该视图，不提前改正式 JSON。发送成功后，以固定批次幂等提交用户侧和角色侧变化，再标记消费与完成；提交失败可沿 F1/F2 的检查点继续恢复。不要通过失败时把旧文件盲目覆盖回去实现回滚。

**一致性边界：** [documents.py:29](/Users/hovsco/Documents/Personal_Project/dropline/dropline/documents.py:29) 已实现单个 JSON 文件的原子替换，但多个文件与 SQLite 不是一个事务。应在发信前持久化待提交内容和批次状态，明确提交中状态及恢复顺序；正式完成只在全部写入成功后标记。无需仅为本次整改迁移所有存储。

**验收：** Stage 2、图片、SMTP 分别失败时，`memory/` 和两侧 `episodes/` 与运行前逐字节一致；成功时每个批次只提交一次；提交中断可恢复且不重发已确认 sent 的邮件。

### F5 · P2：删除整个否定短语，导致互斥长期事实并存

**位置：** [memory.py:198](/Users/hovsco/Documents/Personal_Project/dropline/dropline/memory.py:198)、[memory.py:406](/Users/hovsco/Documents/Personal_Project/dropline/dropline/memory.py:406)、[memory.py:420](/Users/hovsco/Documents/Personal_Project/dropline/dropline/memory.py:420)。

`_strip_negation` 把“不喜欢”整个删除。“用户喜欢夜跑”保持原句，“用户不喜欢夜跑”则变成“用户夜跑”，两者无法被判断为同一命题的冲突。

**复现证据：** 先后写入以上两个满足晋升条件的候选，`user_profile` 同时保存两条，`conflict_notes=[]`。现有“不再喜欢”测试恰好只删除“不再”，没有覆盖这个问题。

**解决方法：** 对已支持的否定形式采用保留谓词的映射，例如“不喜欢→喜欢”“不需要→需要”，而不是整段删除。保持词序和否定状态的判断，避免把普通字词中含“不”的情况都当作否定。修复这些确定模式，不扩张为无边界的语义判断器。

**验收：** 喜欢/不喜欢、需要/不需要、是/不是、现有“不再”情形均先生成冲突记录；按既有跨日确认规则更新旧条目，不直接新增互斥事实。

### F6 · P2：单 part 二进制邮件造成持续收信失败

**位置：** [mail.py:294](/Users/hovsco/Documents/Personal_Project/dropline/dropline/mail.py:294)、[mail.py:306](/Users/hovsco/Documents/Personal_Project/dropline/dropline/mail.py:306)。

multipart 分支只读取 `text/plain` 和 `text/html`，单 part 分支却把所有非 HTML 内容当作文本。`image/png` 的 `get_content()` 返回 bytes，后续字符串连接报类型错误。标准化发生在游标推进之前，同一封信会持续阻塞后续轮次和正常新信。

**复现证据：** 标准库 `EmailMessage.set_content(bytes, maintype="image", subtype="png", disposition="attachment", filename="photo.png")` 创建合法单 part 邮件，传入 `normalize_inbound_message` 报 `TypeError: sequence item 0: expected str instance, bytes found`。

**解决方法：** 两种分支使用相同的 MIME 正文判定，只有文本类型进入正文；图片/PDF 保留附件元数据，允许正文为空。无需增加图片识别功能。

**验收：** 单 part 图片/PDF、普通纯文本、HTML 和 multipart 均可规范化；二进制邮件与后一封正常来信一起处理时不阻塞。

### F7 · P1：安装调度时把虚拟环境解释器替换成基础解释器

**位置：** [scheduler_support.py:82](/Users/hovsco/Documents/Personal_Project/dropline/dropline/scheduler_support.py:82)、[launchd.py:89](/Users/hovsco/Documents/Personal_Project/dropline/dropline/launchd.py:89)、[windows_task.py:49](/Users/hovsco/Documents/Personal_Project/dropline/dropline/windows_task.py:49)。

这些位置重复调用 `Path.resolve()`。常见 venv 的 Python 是符号链接，解引用后失去虚拟环境身份，定时任务运行基础 Python，无法使用只安装在 venv 中的依赖。默认 `sys.executable` 与显式 `--python` 都会经过这一处理。

**复现证据：** 在临时目录创建带符号链接的 venv，直接执行时 `sys.prefix` 是 venv；经 `resolve_python_executable` 处理后执行时，`sys.prefix` 变成基础 Python 安装目录。macOS 环境已实测；Windows 仅确认相同解引用代码存在，影响取决于解释器是否通过符号链接部署。

**解决方法：** 只展开用户目录并绝对化路径，保留解释器符号链接。由公共路径处理函数承担这一规则，两个平台安装器不要再次解引用。

**验收：** 最终 plist/wrapper 中仍是 venv 路径，用产物中的解释器执行后 `sys.prefix` 正确；覆盖 PATH 名称与绝对路径入口，不需要真的注册系统任务。

### F8 · P2：随机目标与检查周期不协调，正常运行也会错过跨午夜窗口

**位置：** [scheduler.py:139](/Users/hovsco/Documents/Personal_Project/dropline/dropline/scheduler.py:139)、[scheduler.py:162](/Users/hovsco/Documents/Personal_Project/dropline/dropline/scheduler.py:162)、[scheduler.py:201](/Users/hovsco/Documents/Personal_Project/dropline/dropline/scheduler.py:201)。

随机目标可以落在整个窗口末尾，但只有周期 tick 会执行。跨午夜窗口过期后直接清理，所以最后一个 tick 之后抽到的目标可能永久错过，即使系统从未休眠。

**复现证据：** `22:00–01:00`、30 分钟间隔、`:15/:45` 相位。测试项目在 2026-04-19 抽到次日 `00:48`：`00:45` 尚未到点，`01:15` 已过窗口。全程 `run_count=0`，目标被下一天 `23:33` 替换。

**解决方法：** 保留 README 的硬截止语义，目标抽样上界至少预留一个检查周期；窗口短于周期时拒绝该配置或要求更短周期。这样只保证正常按期检查时存在执行机会，不能保证休眠、延迟唤醒或长期任务也不漏发。不要静默延长跨午夜补发范围。

**验收：** 将随机目标、检查间隔、非整点相位组合验证，包括短窗口与边界目标；不能只各自测试“到点执行”和“过期清理”。

### F9 · P2：交互 CLI 对 Windows 路径使用 POSIX 转义

**位置：** [cli.py:884](/Users/hovsco/Documents/Personal_Project/dropline/dropline/cli.py:884)。

REPL 无条件 `shlex.split(line)`。输入 `run-once --config C:\Users\alice\dropline\config.yaml` 时，反斜杠被当作转义符，handler 收到 `C:Usersalicedroplineconfig.yaml`。直接通过操作系统命令行传 argv 不受这一问题影响。

**解决方法：** 把 REPL 的命令行解析限制在一个按平台处理的函数中，Windows 分支保留路径分隔符并正确去除成对参数引号。不能只设置 `posix=False` 而忽略引号残留。

**验收：** 覆盖 Windows 无空格路径、带空格引号路径和 POSIX 既有引号行为。此次已运行真实 `run_repl` 并仅替换最终 handler，确认了错误传参；尚未在 Windows 终端端到端验证修复。

## 4. 唯一真源问题

### S1 · P2：实际送入模型的记忆政策与执行规则有多处冲突

**关键调用：** [pipeline.py:490](/Users/hovsco/Documents/Personal_Project/dropline/dropline/pipeline.py:490) 将规则文档全文传给 Stage 1，英文模式另读英文版本。这些文档是生产提示输入，口径差异会影响运行结果。

| 语义 | 文档/提示 | 代码行为 | 影响 |
| --- | --- | --- | --- |
| 候选类型 | `memory_promotion_rules.md:18–32` 指六类，含 `character_episode` | `llm_contracts.py:165`、`models.py:126` 只允许五类 | 遵循文档生成的候选可能被拒绝 |
| 重复证据晋升路径 | 文档第 46 行要求不同日期独立出现 | `memory.py:139–146` 累计候选条数 | 同日两批甚至单信重复候选都能满足次数 |
| 角色侧新主线 | 文档第 109–111 行要求连续 2–3 天 | `memory.py:288–315` 首次 `update` 就能新增 | 角色第一次提出的话题就成为主线 |
| 关系记忆写入目标 | 文档第 50 行写 `relationship.md` | `memory.py:108–117` 写 `relationship_memory.json` | 静态提示与运行记忆职责说明冲突 |
| 单信新增上限 | 文档第 102–104 行规定 2/1/1 上限 | `memory.py:68–69` 遍历全部候选，未按单封执行新增配额；`active_arc` 另有总量最多 2 条限制 | 单封新增上限未由本地代码执行 |

**复现证据：** 同一天两批相同稳定事实即晋升，最终 `source_dates` 只有一天；单信两个相同候选也可触发晋升。首封角色信提出新 `active_arc update` 可立即写入。这里不把一般的中英文翻译重复算作问题。

**解决方法：** 明确晋升政策后，让类型集合、阈值和计数规则各有一个生产定义点。Schema 引用现有候选类型集合；提示只引用或从同一政策常量形成可执行条件，保留双语解释文字。区分“系统全部记忆类型”和“Stage 1 可输出候选”，更正关系记忆的文件目标。不要引入通用规则引擎。

按用户已确认的文档口径收紧：重复证据按来自实际来信的独立日期去重，而不是按候选条数；角色新主线满足明确的跨日阈值再晋升；代码对每封信的新增条目执行上限。显式要求记住等其他已批准路径可以保留，不能把所有晋升都机械改成必须两天。已有长期记忆不自动批量删除，先输出可疑条目供审阅。

**实施前仍需明确的细节：** “连续 2–3 天”到底采用 2 天还是 3 天；当前流水线会合并多封信，而文档上限按单封计算，应保留候选来源到具体邮件的归属，或经确认后采用每批上限，不能暗中替换口径。

**验收：** 单信重复、同日两批、跨日两批、显式记住、角色首次/连续多日、新增与更新的数量边界。F4 的记忆提交时机另计，不在本项重复统计。

### S2 · P2：同一字符串数组在 Schema、语言检查和 parser 中含义不同

**位置：** [llm_contracts.py:128](/Users/hovsco/Documents/Personal_Project/dropline/dropline/llm_contracts.py:128)、[models.py:100](/Users/hovsco/Documents/Personal_Project/dropline/dropline/models.py:100)、[models.py:159](/Users/hovsco/Documents/Personal_Project/dropline/dropline/models.py:159)、[llm.py:219](/Users/hovsco/Documents/Personal_Project/dropline/dropline/llm.py:219)、[llm.py:438](/Users/hovsco/Documents/Personal_Project/dropline/dropline/llm.py:438)。

Schema 声明 `possible_needs`、`open_loops` 为字符串数组，但 parser 用 `str(item)` 接受字典和数字。语言扫描又会跳过非字符串。只依赖提示词提供 Schema 的 provider 可以返回错误结构，绕过语言检查后再被强转为字符串。

**复现证据：** 离线替换网络返回，调用真实 `StructuredJSONClient.generate_stage1`。English 模式返回 `possible_needs=[{"need":"希望被理解"}]`，结果成功解析为 `["{'need': '希望被理解'}"]`。结构错误和中文内容都没有被拒绝或修复，后续可写入用户 episode。

**解决方法：** 两个数组字段统一复用已有 [models.py:44](/Users/hovsco/Documents/Personal_Project/dropline/dropline/models.py:44) 的 `_expect_string_list`；语言修复前检查必要的结构约束，修复后再次通过解析器。枚举定义引用同一集合。不必新增 Schema 库，也不必把历史档案的兼容解析一并改严。

**验收：** 对象/数字元素明确失败，合法字符串正常处理；不能用对象包装绕过 English 检查。缺省历史字段和额外字段的容忍应单独记录为兼容策略，不能据此否定所有宽松解析。

## 5. 精简与重构

### R1 · P2：正常与恢复路径复用成功收尾，消除已经出现的阶段漂移

**位置：** [pipeline.py:145](/Users/hovsco/Documents/Personal_Project/dropline/dropline/pipeline.py:145)、[pipeline.py:190](/Users/hovsco/Documents/Personal_Project/dropline/dropline/pipeline.py:190)、[pipeline.py:306](/Users/hovsco/Documents/Personal_Project/dropline/dropline/pipeline.py:306)。

两处分别执行角色记忆写入、入站消费、run 完成和 `RunOutcome` 构造。正常路径先设 `current_stage="pipeline"`，pending 重发路径仍停留在 `smtp`。同样的 `write_character_side` 抛 `RuntimeError("disk full")`，正常路径分类为 pipeline，恢复路径却分类为 smtp；子代理已离线验证。

**方案：** 恢复时先填齐 context 的发件 ID、图片状态和归档信息，再复用成功收尾；读取恢复归档前也明确阶段。结合 F1/F2/F4 一起整理，避免同时维护两套提交与恢复规则。阶段来源属于旧 run，新恢复 run 如何记录引用应明确，不能无意改变审计语义。

**验收：** 已 sent 邮件不重发；pending 只发送既有 raw email；恢复期间记忆失败归类正确；正常与恢复写入结果一致。

### R2 · P3：用标准库替换 JSON 对象扫描状态机

**位置：** [llm.py:329](/Users/hovsco/Documents/Personal_Project/dropline/dropline/llm.py:329)、[llm.py:359](/Users/hovsco/Documents/Personal_Project/dropline/dropline/llm.py:359)。

当前使用 `depth/in_string/escaped` 手写括号和转义扫描，然后再次 `json.loads`。可以保留首个 `{` 的定位，用 `json.JSONDecoder().raw_decode(text, start)` 返回的终止位置截取对象，删除约 20 行自行维护的解析状态机。

子代理对 3,010 个输入比较了现实现与替换方案的顶层结果，包括嵌套、转义、说明文字、代码围栏、非对象及损坏 JSON，返回值和顶层 `RuntimeError` 文案一致。该结果是本次候选验证，不代表已提交修复。

**边界：** 保留现有候选顺序、代码围栏处理和“先解析出非对象就拒绝”的行为；不能顺手把原本拒绝的 fenced `[{}]` 改为接受。保留现有 JSON 容错测试，增加少量边界输入即可。

### R3 · P3：删除无消费者的定义，不删除历史数据兼容

| 位置 | 已确认现状 | 建议 |
| --- | --- | --- |
| [models.py:660](/Users/hovsco/Documents/Personal_Project/dropline/dropline/models.py:660) | `EpisodeRecord` 无仓内消费者，建模 `payload`；实际写入使用 `episode` | 删除旧类，减少误导性的模型定义 |
| [profiles.py:208](/Users/hovsco/Documents/Personal_Project/dropline/dropline/profiles.py:208) | `_configure_logging` 无调用者 | 删除，保留 CLI 当前日志入口 |
| [pipeline.py:593](/Users/hovsco/Documents/Personal_Project/dropline/dropline/pipeline.py:593) | `build_pipeline` 无生产、测试、文档消费者；实际入口直接构造服务 | 删除；若有仓外脚本使用，先做弃用或迁移 |

全仓引用检索支持上述结论，但不能证明用户仓外没有直接导入。删除时仅清理因此无用的导入，运行现有 pipeline/profile/memory 测试及 lint。

**必须保留：** [memory.py:362](/Users/hovsco/Documents/Personal_Project/dropline/dropline/memory.py:362) 对旧 `payload` 文件的读取兼容。旧类未被调用，不等于旧数据不存在。

可顺手处理、未另计主要问题：`cli.py` 中同一个 `--config` 选项约 17 处重复，可仿照已有 `YES_OPTION` 定义一个不可变 `CONFIG_OPTION`。保持各命令选项顺序，不增加工厂或新命令框架。

## 6. 建议实施顺序

1. **收信与运行环境：F3、F6、F7、F9。** 边界明确、改动小，先防止漏信、阻塞和定时任务启动失败。按邮件与 CLI/安装器的既有测试验证。
2. **固定批次与恢复检查点：F1、F2，合并 R1。** 先补新邮件加入、硬中断、sent 未收尾的回归，再调整恢复入口。SMTP 已确认发送和本地收尾未完成必须分开。
3. **记忆提交与晋升：F4、F5、S1、S2。** F4、S1 已获业务口径确认；细化文档中的阈值和单封来源归属后修改代码、提示与文档，保留历史记忆和文件兼容。
4. **调度节拍：F8。** 测试窗口、随机目标和 tick 相位组合，保留跨午夜截止语义。
5. **纯维护整理：R2、R3。** 与功能修复分开提交，控制变更范围，避免增加定位回归的难度。

无需为当前项目引入消息队列、通用规则引擎、依赖注入框架，或仅因文件较大拆分模块。现有 SQLite、文件锁、JSON 原子替换和服务边界足以承载上述修复，关键是明确批次与状态转换。

## 7. 可重跑证据

下面两个脚本保留了此次核心故障复现。它们**验证当前缺陷存在，不是修复后的正确性测试**；后续修复时应把对应情形迁入测试并反转预期。全部使用临时目录与假客户端，入口脚本会创建临时 venv，但不安装系统定时任务。

- [repro_pipeline.py](/Users/hovsco/Documents/Personal_Project/dropline/docs/audit-2026-09-25/repro_pipeline.py)：F1、F2、F3、F5、S1 的日期计数证据。
- [repro_entrypoints.py](/Users/hovsco/Documents/Personal_Project/dropline/docs/audit-2026-09-25/repro_entrypoints.py)：F7、F8、F9；venv 复现使用 macOS/POSIX 的 `bin/python` 路径。

在仓库根目录、已安装项目测试依赖的 Python 3.12+ 环境执行：

```sh
PYTHONPATH=. python docs/audit-2026-09-25/repro_pipeline.py
PYTHONPATH=. python docs/audit-2026-09-25/repro_entrypoints.py
python -m pytest -q
python -m ruff check --isolated --select E4,E7,E9,F dropline tests
```

F4、F6、S2 的最小输入和预期结果已在各项正文给出；R1/R2 的候选方案由精简审查子代理离线验证。未把没有复现或调用链支撑的并发猜测、外部 API 猜测列为确认缺陷。

## 8. 没有判定为唯一真源违规的内容

- IMAP 的 `last_seen` 与 `last_consumed` 表示不同生命周期，不应合成一个游标。
- raw email、规范化归档和 SQLite 索引字段有不同职责，多份存储本身不构成违规。
- 用户侧与角色侧主线来自不同事实来源和写入权限，只统一确实相同的政策，不机械合并整个处理流程。
- 多 provider 客户端、平台安装器、双语提示和测试 oracle 有真实差异，不为减少文件或代码行数而强行统一。
- 现有 `provider_registry`、任务名称常量和 CLI command specs 已承担集中定义职责，应继续复用。
