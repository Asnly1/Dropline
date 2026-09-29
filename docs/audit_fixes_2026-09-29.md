# 代码审查整改记录

日期：2026-09-29。依据：[2026-09-25 审查报告](code_audit_2026-09-25.md)。

14 项主要问题及 `CONFIG_OPTION` 均已实施。按用户确认，正式记忆在生成与 SMTP 成功后提交；晋升执行跨实际来信日期和单封数量限制；角色新主线要求连续 2 天。项目没有旧数据，因此删除相应兼容分支，不增加迁移流程。

## 改动与验证对应

| 项目 | 已完成行为 | 回归测试 |
| --- | --- | --- |
| F1 | 新运行先恢复未完成的固定批次，再拉新信；同 Message-ID 的新 UID 可消费但不重复回复 | `test_pipeline.py`：新信加入、pending/sent 恢复、重复投递 |
| F2 | pending 发件与 Stage 1/2 路径在同一数据库事务保存；恢复先校验归档 | `test_pipeline.py`：pending、SMTP 接收、sent 标记后三处硬中断及缺失归档 |
| F3 | From FETCH 失败向上传播，保留游标等待下次处理 | `test_mail.py`、`test_pipeline.py`：头读取失败、重试、游标不变 |
| F4 | 生成/SMTP 失败不改 memory/episodes；成功发送后的提交保存固定结果以支持幂等恢复 | `test_pipeline.py`：失败前后文件一致、部分记忆写入中断、SQLite 完成事务回滚 |
| F5 | 中文否定归一化保留谓词；冲突不生成重复事实，普通措辞也从第一次冲突开始累计日期 | `test_memory.py`：否定对、非显式记住的两日确认、冲突提交中断 |
| F6 | 单 part 与 multipart 共用 MIME 正文判定，二进制内容不进入文本连接 | `test_mail.py`：图片/PDF/正文提取 |
| F7 | 解释器路径只展开和绝对化，不解引用 venv 符号链接 | `test_scheduler_install.py`：临时 venv、plist 路径与 sys.prefix、Windows wrapper |
| F8 | 随机目标预留一个检查周期；窗口短于检查周期时明确拒绝 | `test_scheduler.py`、`test_config.py`：跨午夜目标与 tick 相位组合、短窗口 |
| F9 | Windows REPL 保留反斜杠并处理成对引号，POSIX 行为保留 | `test_cli.py`：普通/带空格路径、引号 |
| S1 | `memory_policy.py` 定义阈值和生成提示；每条候选必需真实来源 ID，执行每封 2/1/1 配额和跨日证据 | `test_memory.py`、`test_pipeline.py`：独立日期、来源约束、配额、连续两天、政策语言 |
| S2 | 字符串数组严格校验，语言修复前后解析；来源 ID 不参与翻译检测 | `test_llm.py`：非法类型、缺失来源、修复输入输出 |
| R1 | 正常与恢复路径共用记忆提交和数据库收尾；已确认 sent 不重发 | `test_pipeline.py`：失败阶段、恢复与断点一致性 |
| R2 | 标准库 raw_decode 替代手写括号/转义扫描，保留候选优先级 | `test_llm.py`：嵌套、围栏、无效和非对象 JSON |
| R3 | 删除 EpisodeRecord、build_pipeline、未用日志函数、旧 episode/冲突日期兼容，以及本次产生的无用路径和消费入口 | 全套导入、CLI、pipeline、memory 测试 |
| CONFIG_OPTION | 同一不可变选项定义供 17 个命令复用 | `test_cli.py` |

候选日期以邮件解析结果为准，不用模型日期；缺失日期不算独立证据。新增配额按 `source_message_id` 计算，更新不占新增配额。原缺陷复现脚本的情形已进入上述测试，旧脚本从当前版本删除，审查提交仍保留原始证据。

## 最终检查

| 环境 | 检查 | 结果 |
| --- | --- | --- |
| Python 3.12.13 | `python -m pytest -q` | 275 passed，88 subtests passed |
| Python 3.13.5 | `python -m pytest -q` | 275 passed，88 subtests passed |
| 两个环境，Ruff 0.16.9 | `python -m ruff check dropline tests` | 通过 |
| Git diff | `git diff --check` | 通过 |

开发依赖固定 Ruff 0.16.9，项目显式采用 E4/E7/E9/F 规则集，消除默认规则随环境变化的问题，没有批量改写既存风格。全量测试包含真实临时 SQLite、JSON 文件及临时 venv 验证；邮件和模型请求使用替身，没有连接真实邮箱、调用付费服务或安装系统任务。

## 保留的边界

- JSON 单文件原子替换与 SQLite 不是跨文件事务。部分提交依赖固定结果重放，所有恢复优先于新批次。
- SMTP 接收与本地 sent 标记之间仍存在确认不确定性；这种情况下重试可能重复投递同一 Message-ID。不能承诺 SMTP 恰好一次投递。
- Windows 参数和任务产物已离线验证，未在 Windows 主机实际注册任务。系统休眠或延迟唤醒仍可能错过调度窗口。
- 否定检测和明确记住的识别是有限文本规则；没有增加语义分类服务、后台每周去重或自动衰减任务。中英文规则文档已明确这些边界。
