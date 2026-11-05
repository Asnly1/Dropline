---
version: 0.2
status: active
pipeline_mode: profile_first
---

# run_pipeline.md

## 1. 目标

系统每次运行都只基于当前 active profile：

- 角色 prompt 来自 `profiles/characters/<character_slug>/prompt/`
- 关系 prompt 来自 `profiles/characters/<character_slug>/relationships/<relationship_slug>/prompt/`
- 运行记忆与归档来自 `profiles/characters/<character_slug>/sessions/<relationship_slug>/`

核心原则：

1. 静态 prompt 文档只读
2. LLM 只提候选记忆，代码决定写入
3. Stage 2、图片或 SMTP 失败时不修改 memory 和 episodes；确认发信后按固定批次提交。图片失败默认中断本次 run 且不发信（`llm.image.on_failure=text_only` 时降级为纯文本发信）
4. 所有输入输出必须可归档、可追溯

## 2. 文档来源

### 角色 prompt

- `persona.md`
- `world_state.md`
- `cast_relations.md`
- `cast_pool.md`
- `translation_layer.md`

### 关系 prompt

- `relationship.md`

### 全局规则

- `dropline/memory_policy.py`：晋升常量和生产提示（仅英文版）的唯一落点
- `docs/memory_promotion_rules.md`：供人阅读的规则说明，不再作为静态提示输入

### Session memory

- `memory/user_profile.json`
- `memory/relationship_memory.json`
- `memory/active_arc.json`
- `memory/conflict_notes.json`
- `memory/world_timeline.json`
- `episodes/user/*.json`
- `episodes/character/*.json`

## 3. Pipeline

```text
scheduler / run_once
  -> 加载 active profile
  -> 优先恢复未完成发件批次（不拉新信、不重新生成回复）
  -> 拉取未处理入站邮件
  -> 标准化并归档
  -> 节奏判定：仅主动信且运行遵守节奏时（scheduler-tick 与不带 --force 的 run-once），按 schedule.silence_cadence 判断是否到期；未到期则 run 记为 skipped 并结束
  -> Stage 1：来信理解 + candidate memories
  -> 校验候选 source_message_id 属于本批来信，归档候选（不提交记忆）
  -> Stage 2：角色化回信 + character_episode（图片开启时额外产出 scene_card）
  -> 图片生成
  -> 持久化固定来信集合、Stage 1/2 路径与 pending 发件检查点
  -> SMTP 发信
  -> 标记 sent，按原批次时间幂等提交用户和角色记忆及 episodes
  -> SQLite 事务完成消费游标、原 run 与恢复 run
```

节奏判定与 Stage 2 的间隔天数都按 `project.timezone` 下的日历日期计算。跨午夜窗口在次日凌晨发出的信，按发送时刻所在日期计入次日，不做特殊处理。

## 4. Stage 1 输入

- 由 `memory_policy.py` 生成的规则文本（英文），输出语言由 `llm.language` 指定
- 当前 `relationship.md`
- 当前 session memory
- 最近几天的 `episodes/user`
- 最近几天的 `episodes/character`
- 本批 inbound messages
- `images`：本批来信中的图片清单（`message_id`、`index`、`filename`、`viewable`、`note`）；Stage 1 提供方支持图片输入时，`viewable` 为 true 的图片按同一顺序随请求发送

## 5. Stage 2 输入

- 当前角色 prompt
- 当前 `relationship.md`
- 当前 session memory
- 最近几天的 `episodes/user`
- 最近几天的 `episodes/character`
- `stage1_result`
- `days_since_last_user_letter`：今天距上一封用户来信的天数；回信模式下不计本批来信；没有来信时为 null
- `days_since_last_character_letter`：今天距上一封已发角色信的天数；没有时为 null
- `world_timeline`：开放事务线、90 天内完成的事务线与配角近况（由代码维护的只读视图）
- `images`：与 Stage 1 相同的图片清单；`viewable` 按 Stage 2 提供方是否支持图片输入判定
- `letter_plan`：代码选定的信件形式 `{"kind": "letter" | "note" | "enclosure" | "cast_letter", "author": ""}`，`cast_letter` 时 `author` 为代笔配角名；同时随 `stage2.json` 归档，供恢复时使用

## 6. 输出约束

Stage 2 必须输出：

- `subject`
- `body`
- `character_episode`
- `active_arc_update_suggestion`
- `scene_card`（仅 `llm.image.enabled=true` 时要求；关闭图片时可省略）
- `timeline_update_suggestion`（必填；没有变化时四个数组为空，由代码裁定后随角色侧记忆提交）

`character_episode` 只代表当前角色本次通信留下的短期连续性，不反向改写静态角色 prompt。提交到 `episodes/character` 时，代码在 `episode` 中追加 `letter_kind` 与 `author`（非代笔时为空字符串），下一轮据此判断上一封信是否为代笔。

候选记忆必须提供一封实际来信的 `source_message_id`，新增配额按该信单独计算；日期取实际来信日期，不信任模型填写的 `source_date`。角色新主线需连续 2 个自然日的证据。

每侧 episode 在提交时暂存固定的 `memory_updates`，各 JSON 写入完成后清除待提交内容并标记 `memory_committed`。恢复在任何新批次之前完成，避免重复晋升或重试绕过配额。JSON 单文件原子替换与最终 SQLite 事务之间可恢复，但不构成跨文件系统的原子事务。SMTP 接收结果不确定时重试仍可能重复投递同一 Message-ID。

## 7. 失败处理

- 失败的 run 在 `runs` 表记录 `error_stage` / `error_message`，并把 kv 里的 `consecutive_failures` 加一、更新 `last_failed_at`；任何一次成功后归零，被沉默节奏跳过的 run 不归零。拿不到 run 锁的 run 记为 `error_stage=lock`，只写 `runs` 表，不做任何失败簿记（不计连续失败、不退避、不告警），调度器也不为它计 `runs_today`、不消耗昨日补发的那一次尝试。
- IMAP 拉信结束后 `current_stage` 归位为 `pipeline`；邮件发出后的失败（如记忆写入失败）记为 `pipeline` 阶段，不记为 `imap`，也不计入来信的尝试次数。来信只在 `complete_outbound_run` 中与 run 完成一起标记为已消费，下一次 run 先按存储的发件记录恢复该批次、补完记忆提交，不重新生成，也不重发。
- reply 模式下在 stage1 / stage2 / validation 阶段失败（image 阶段失败不计入），本批来信的 `attempt_count` +1 并记录 `last_error` / `last_attempt_at`，按 `(uidvalidity, imap_uid)` 行定位，不波及其他 epoch 的同号来信；达到 `schedule.max_batch_attempts`（validation 失败时上限为 `min(max_batch_attempts, 2)`）即写 `quarantined_at`，之后不再进入批次，run 回到 initiative 模式（仍受 `schedule.silence_cadence` 约束）。`requeue-inbound --uid N` 只清除已隔离行的隔离与计数（已消费 / 未隔离的 uid 给出相应提示）；uid 存在于多个 epoch 时优先当前 epoch，否则取最新 epoch。
- 同一 `batch_id` 重试时复用上次失败 run 记录的归档产物（仅限写出这些产物的 run 的 `started_at` 在 24 小时内）：`stage1.json` 和 `stage2.json` 都可用时跳过 Stage 1 / Stage 2；只有 `stage1.json` 可用时只重跑 Stage 2；`stage1.json` 不可用时两个阶段都重跑。
- 调度器：失败后退避 `schedule.retry_after_minutes` 分钟（必须小于 1440），每天最多 `schedule.max_runs_per_day` 次调度 run，昨日补发只尝试 1 次；每次 tick 开始时把超过 6 小时仍为 `running` 的 run 标为 `failed`。
- 连续失败达到 `mail.alerts.after_failures` 或有来信被隔离时，向 `mail.alerts.recipient` 发送主题以 `[dropline] ` 开头的纯文本系统告警（按种类分别节流：`failures` / `quarantine` 各自每天最多一封，kv 键为 `last_alert_at:<kind>`）。
