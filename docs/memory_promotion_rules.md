---
version: 0.3
principle: llm_proposes_code_decides
status: active
---

# 记忆晋升规则

执行阈值与生产提示（仅英文版）统一定义于 `dropline/memory_policy.py`，候选类型集合来自 `models.py`。本文是维护说明，不再直接送入模型；Stage 1 和 Stage 2 的 instructions 从同一政策生成。

## 提交与恢复

LLM 只提出候选，本地代码决定晋升。Stage 2、图片生成或 SMTP 失败时，不改写正式记忆和 episodes。邮件确认发送后，先提交用户侧，再提交角色侧；两侧完成后，数据库才将入站邮件标记为已消费并完成本批次。

提交中断时，下一轮优先使用原始批次和原始时间恢复，不混入新信、不重新生成回信。每侧 episode 临时记录固定的 `memory_updates`，写入完成后清除该字段并设置 `memory_committed=true`，防止重试重新分配新增配额。JSON 文件之间不具备跨文件原子事务，未完成的提交必须先恢复。

项目按全新数据使用当前格式，不提供旧 `payload` episode、缺失 `occurrence_dates` 冲突记录的兼容转换。

## 候选与来源

Stage 1 只允许五类候选：`user_profile`、`relationship_memory`、`active_arc`、`user_episode`、`discard`。`character_episode` 由 Stage 2 生成，不是 Stage 1 候选类型。

每个候选提供 `content`、`type`、`evidence`、`confidence`、`durability`、`why_it_matters`、`source_message_id` 和 `source_date`。其中 `source_message_id` 必须原样引用本批一封真实来信的完整 Message-ID；每条候选只归属一封信，没有来信时候选数组必须为空。

代码以对应来信解析出的日期为准，不使用模型填写的 `source_date` 累计证据。缺失邮件日期不替换成处理日期，也不计入跨日证据。置信度为 0 到 1，持久性为 `transient`、`short` 或 `stable`。字符串数组必须实际包含字符串，不能将对象或数字强制转换。

## 晋升条件

| 类型 | 执行条件 |
| --- | --- |
| user_profile | 置信度至少 0.85，stable；明确记住/长期表达，或最近 90 天至少 2 个不同来信日期出现相同事实 |
| relationship_memory | 置信度至少 0.8，非 transient，保存称呼、约定和关系事实 |
| 用户侧新 active_arc | 置信度至少 0.75，非 transient，最近 7 天至少 2 个不同来信日期出现；已有主线可按相同内容更新 |
| 角色侧新 active_arc | 相符的 update 建议在连续 2 个自然日出现，同日多封信和重试不增加天数 |
| episode | 保存本轮摘要和观测，用于短期连续性及后续证据判断 |

“明确记住/长期”采用政策中定义的中英文短语判断，是有限的文本规则，不保证理解任意自然语言表达。一次性情绪、推测和虚构的用户事实不应被模型标为稳定事实；代码执行结构、置信度、日期和数量边界，不独立证明候选内容真实。

关系记忆写入 `memory/relationship_memory.json`；静态 `relationship.md` 与其他角色 prompt 始终只读。

## 数量与冲突

每封来信最多新增 2 条 user_profile、1 条 relationship_memory、1 条用户 active_arc。按 source_message_id 分别计算，更新已有条目不占新增配额。超额候选仍保留在用户 episode 的观测中，不立即晋升。全部 active_arc 最多保留 2 条。

已支持的中文否定形式，例如“喜欢/不喜欢”“需要/不需要”“是/不是”“不再”，发生冲突时先写 `conflict_notes.json` 并保留旧事实。新值在 2 个不同的实际来信日期确认后，才覆盖旧值并清除冲突记录；空日期不增加确认次数。

否定归一化保留谓词，不将“不喜欢”整个删除。该规则不承担一般语义矛盾识别，没有实现“只凭一次明确更正立即覆盖”或“更具体即自动覆盖”。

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

近期 episodes 用作上下文，历史文件保留用于审计。没有后台每周去重、自动衰减、按 30 天删除或立即标记 superseded 的任务。已解决主线可由 Stage 2 的 archive 建议移出 active_arc，原 episode 和归档仍保留。

SMTP 接收结果与本地标记不是一个事务；接收结果不确定时，重试可能重复投递相同 Message-ID。已明确标记 sent 的批次仅恢复本地提交，不再次发送。
