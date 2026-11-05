---
version: 0.4
principle: llm_proposes_code_decides
status: active
---

# 记忆晋升规则

执行阈值、判定词表与生产提示（仅英文版）统一定义于 `dropline/memory_policy.py`，判定逻辑位于 `dropline/memory.py`，候选类型集合来自 `models.py`。本文是维护说明，不再直接送入模型；Stage 1 和 Stage 2 的 instructions 从同一政策生成。

## 提交与恢复

LLM 只提出候选，本地代码决定晋升。Stage 2、图片生成或 SMTP 失败时，不改写正式记忆和 episodes。邮件确认发送后，先提交用户侧，再提交角色侧；两侧完成后，数据库才将入站邮件标记为已消费并完成本批次。

提交中断时，下一轮优先使用原始批次和原始时间恢复，不混入新信、不重新生成回信。每侧 episode 临时记录固定的 `memory_updates`，写入完成后清除该字段并设置 `memory_committed=true`，防止重试重新分配新增配额。JSON 文件之间不具备跨文件原子事务，未完成的提交必须先恢复。

项目按全新数据使用当前格式，不提供旧 `payload` episode、缺失 `occurrence_dates` 冲突记录的兼容转换。

## 候选与来源

Stage 1 只允许五类候选：`user_profile`、`relationship_memory`、`active_arc`、`user_episode`、`discard`。`character_episode` 由 Stage 2 生成，不是 Stage 1 候选类型。

每个候选提供 `content`、`type`、`evidence`、`confidence`、`durability`、`why_it_matters`、`source_message_id` 和 `source_date`。其中 `source_message_id` 必须原样引用本批一封真实来信的完整 Message-ID；每条候选只归属一封信，没有来信时候选数组必须为空。`evidence` 必须是该来信中用户原话的逐字引用，保持原语言；语言修复不改写 `evidence`、`source_date` 和 `source_message_id`，代码在修复后从原始输出拷回这些字段。

代码以对应来信解析出的日期为准，不使用模型填写的 `source_date` 累计证据。缺失邮件日期不替换成处理日期，也不计入跨日证据。置信度为 0 到 1，持久性为 `transient`、`short` 或 `stable`。字符串数组必须实际包含字符串，不能将对象或数字强制转换。

## 晋升条件

代码对每条候选依次判定以下各项，任一项不满足即停止，候选只保留在用户 episode 的观测中：

1. 溯源：`evidence` 按 NFKC 归一、转小写、只保留字母和数字后，原样包含在来源来信的主题或正文中；或与来信中某一句近乎逐字（汉字按 3 字片段覆盖率至少 0.8，英文按单词覆盖率至少 0.8），且该句与引用的否定状态一致。少于 4 个汉字且少于 2 个英文单词的引用一律无效。句子按 `。！？!?；;`、换行和不处于数字中间的英文句点切分。
2. 墓碑：内容与 `memory/suppressed.json` 中某条记录按第 5 项的相同内容规则匹配时不写入。
3. 硬门槛：`transient` 候选不写入，也不能触发冲突覆盖。`active_arc` 要求置信度至少 0.75。`user_profile` 和 `relationship_memory` 在用户明确要求或明确更正时不检查置信度、stable 和时间限定措辞；否则 `user_profile` 要求置信度至少 0.85、`stable`，且 content 不含“今天、今晚、这周、this week、today”等时间限定措辞；`relationship_memory` 要求置信度至少 0.8。
4. 冲突：见“数量与冲突”。冲突判定先于相同内容合并。
5. 相同内容：与现有 active 条目归一化后相同，或一方包含另一方且被包含方不少于 8 个字符时，合并来源、日期与证据，不占新增配额。
6. 重复证据：未明确要求或更正的新条目，需要相同内容在至少 2 个不同的实际来信日期出现：`user_profile` 与 `relationship_memory` 在最近 90 天内，用户侧 `active_arc` 在最近 7 天内。每条观测按其 `source_message_id` 对应来信的日期计算；本批观测只有 evidence 能在该来信中溯源时才计入；同一日期的多封信和重试不增加日期。
7. 配额与容量：见“数量与冲突”。

“明确要求”指引用了该候选 `evidence` 的那一句（句子与 evidence 归一化后互相包含，或 3 字片段覆盖率至少 0.5）中出现祈使用法的“记住 / 请记得 / 别忘了 / 以后叫我 / remember / don't forget / keep in mind / call me …”。“不要记住”“别记住”“我记得小时候”“I don't remember”“Do you remember”“call me when / if / later …”不算；`evidence` 自身含“记住”“长期”也不算。

“明确更正”指引用该 `evidence` 的那一句含“我说错了 / 更正 / 纠正 / 不是……而是 / I misspoke / correction / to be clear / I meant”；“其实 / actually”只在同句带否定词，或回指“之前 / 上次 / 刚才 / 上封信 / earlier / last time …”时算。

| 类型 | 执行条件 |
| --- | --- |
| user_profile | 溯源；非 transient；明确要求或更正，或者置信度至少 0.85、stable、无时间限定措辞，并在最近 90 天至少 2 个不同来信日期出现 |
| relationship_memory | 溯源；非 transient；明确要求或更正，或者置信度至少 0.8，并在最近 90 天至少 2 个不同来信日期出现 |
| 用户侧新 active_arc | 溯源；置信度至少 0.75，非 transient，最近 7 天至少 2 个不同来信日期出现；已有主线可按相同内容更新 |
| 角色侧新 active_arc | 相符的 update 建议在连续 2 个自然日出现，同日多封信和重试不增加天数；已删除（有墓碑）的内容不写回 |
| episode | 保存本轮摘要、观测和 Stage 1 的 open_loops，用于短期连续性及后续证据判断 |

上述判定是有限的文本规则，不保证理解任意自然语言表达。一次性情绪、推测和虚构的用户事实不应被模型标为稳定事实；代码执行结构、溯源、置信度、日期和数量边界，不独立证明候选内容真实。

关系记忆写入 `memory/relationship_memory.json`；静态 `relationship.md` 与其他角色 prompt 始终只读。

## 数量与冲突

每封来信最多新增 2 条 user_profile、1 条 relationship_memory、1 条用户 active_arc。按 source_message_id 分别计算，同一封信内按 confidence 从高到低分配；更新已有条目和冲突覆盖不占新增配额。超额候选仍保留在用户 episode 的观测中，不立即晋升。状态为 active 的 active_arc 最多保留 2 条；superseded 条目不计入容量，也不参与匹配。

冲突判定：两条内容恰有一方含否定词，并且把否定写法映射成肯定写法、折叠英文复数和第三人称 -s 后，两者相同，或一方包含另一方且被包含方不少于 8 个字符。否定映射包括“不喜欢、不需要、不愿意、不希望、不打算、不习惯、不想、不是、没有、不爱、不会、不能、不吃、不敢”到对应肯定形式，删除“再也不、不再、并非、从不、从未、没”，以及英文 not、never、no longer、stopped、do not / does not、don't / doesn't、is not / isn't。单独的“不”不视为否定。

发生冲突时保留旧条目，在 `conflict_notes.json` 记录新旧值和来信日期。覆盖条件有两种：用户在引用新内容的句子中明确更正，且新内容通过硬门槛时立即覆盖（不适用于 active_arc）；或同一冲突记录累计 2 个不同的实际来信日期后覆盖。空日期不增加确认次数。覆盖时旧条目保留并标记 `status: superseded`，`superseded_by` 指向新条目，冲突记录随之清除；superseded 条目不进入 Stage 1、Stage 2 的提示词。“新信息更具体即自动覆盖”未实现，否定映射不承担一般语义矛盾识别。

重新学到或手动添加的内容与某条已退役条目 key 相同或归一化后相同时，恢复该条目为 active 并合并来源，不新建重复 key。

## 世界时间线

`memory/world_timeline.json` 记录角色自己的事务线（threads）和配角近况（cast），由代码维护。Stage 2 通过 `timeline_update_suggestion` 提出变更，代码按下表裁定，随角色侧记忆在发信确认后提交。

| 规则 | 执行条件 |
| --- | --- |
| 处理顺序 | 每封信依次处理 completions、advances、new_threads、cast_updates，每类只取第 1 条 |
| 推进与完成 | 目标线为 open，且距 last_update 至少 2 天；推进写入 history |
| 新开 | 处理完成项后 open 线少于 3 条；id 为 `{开始日期}-{标题 slug}`，标题不可转为 ASCII 时用 `{开始日期}-thread-{n}` |
| 配角 | 名字须出现在 `cast_relations.md` 或 `cast_pool.md` 中；同名条目替换 note 与 since |
| 输入视图 | Stage 2 只看到 open 线和 90 天内完成的线 |

不符合条件的建议只记 INFO 日志并忽略。旧归档中缺少该字段的 Stage 2 结果视为无变更。

## 运行边界

最近 7 天的 episodes 读入提示词作为上下文，历史文件保留用于审计。没有后台每周去重、自动衰减或按 30 天删除的任务。已解决主线可由 Stage 2 的 archive 建议直接从 active_arc 删除，不另存归档；原 episode 和归档仍保留。

`dropline memory-ui` 本地页面可以新增、修改、删除条目，处理冲突（保留旧值或采用新值），恢复已删除的记忆；页面写入与流水线共用运行锁，有未完成的发信批次时（已发出但记忆尚未提交，或 SMTP 发送失败后等待重发）页面拒绝写入，因为下一次 run 会先恢复该批次。删除 active 条目会在 `memory/suppressed.json` 留下墓碑，Stage 1 候选和 Stage 2 的 active_arc update 都不能写回该内容；删除 superseded 条目不留墓碑；手动添加相同内容会移除墓碑。手动添加的条目视为用户陈述，同一文件中与其冲突的 active 条目被标记为 superseded。active 状态的 active_arc 已满 2 条时拒绝手动添加。

SMTP 接收结果与本地标记不是一个事务；接收结果不确定时，重试可能重复投递相同 Message-ID。已明确标记 sent 的批次仅恢复本地提交，不再次发送。
