from __future__ import annotations

from .models import CANDIDATE_MEMORY_TYPES


USER_PROFILE_MIN_CONFIDENCE = 0.85
RELATIONSHIP_MIN_CONFIDENCE = 0.8
ACTIVE_ARC_MIN_CONFIDENCE = 0.75
USER_PROFILE_LOOKBACK_DAYS = 90
ACTIVE_ARC_LOOKBACK_DAYS = 7
REQUIRED_USER_DATES = 2
CHARACTER_ARC_CONSECUTIVE_DAYS = 2
MAX_ACTIVE_ARCS = 2
NEW_MEMORY_LIMITS = {"user_profile": 2, "relationship_memory": 1, "active_arc": 1}
EXPLICIT_MEMORY_PHRASES = ("记住", "长期", "remember", "long-term", "long term")


def memory_policy_text(language: str) -> str:
    types = ", ".join(sorted(CANDIDATE_MEMORY_TYPES))
    limits = ", ".join(f"{name}={limit}" for name, limit in NEW_MEMORY_LIMITS.items())
    if language == "English":
        return (
            f"Memory policy: Stage 1 candidate types are {types}. "
            "Every candidate must carry source_message_id matching one actual inbound message in this batch; "
            "source_date is advisory, and code uses that message's actual received date. "
            f"user_profile requires confidence >= {USER_PROFILE_MIN_CONFIDENCE} and stable durability, plus an explicit "
            f"remember/long-term statement or matching observations on {REQUIRED_USER_DATES} distinct received dates "
            f"within {USER_PROFILE_LOOKBACK_DAYS} days. "
            f"relationship_memory requires confidence >= {RELATIONSHIP_MIN_CONFIDENCE} and non-transient durability; "
            "it is written to relationship_memory.json, never relationship.md. "
            f"A new user active_arc requires confidence >= {ACTIVE_ARC_MIN_CONFIDENCE}, non-transient durability, "
            f"and matching observations on {REQUIRED_USER_DATES} distinct received dates within {ACTIVE_ARC_LOOKBACK_DAYS} days. "
            f"Per inbound message, new entries are limited to {limits}; updates do not consume these limits. "
            f"A new character active_arc requires matching update suggestions on {CHARACTER_ARC_CONSECUTIVE_DAYS} "
            f"consecutive calendar days. Keep at most {MAX_ACTIVE_ARCS} active arcs. "
            f"Conflicting user facts are parked in conflict_notes.json and replace the old fact only after "
            f"{REQUIRED_USER_DATES} distinct received dates confirm the new value. "
            "Duplicates within a message or day and retries are not independent evidence. "
            "Keep speculative or temporary content in episodes; never change character prompt files. "
            "Memory is committed only after the full generation and email delivery succeeds."
        )
    return (
        f"记忆政策：Stage 1 候选类型仅限 {types}。"
        "每个候选必须携带本批一封真实来信的 source_message_id；source_date 仅作提示，代码以该信真实收件日期为准。"
        f"user_profile 要求置信度至少 {USER_PROFILE_MIN_CONFIDENCE}、stable，且明确要求记住/说明长期事实，"
        f"或在最近 {USER_PROFILE_LOOKBACK_DAYS} 天内至少 {REQUIRED_USER_DATES} 个独立收件日期重复出现。"
        f"relationship_memory 要求置信度至少 {RELATIONSHIP_MIN_CONFIDENCE}、非 transient，"
        "写入 relationship_memory.json，不改 relationship.md。"
        f"用户新 active_arc 要求置信度至少 {ACTIVE_ARC_MIN_CONFIDENCE}、非 transient，"
        f"且最近 {ACTIVE_ARC_LOOKBACK_DAYS} 天内至少 {REQUIRED_USER_DATES} 个独立收件日期重复出现。"
        f"每封来信的新增上限为 {limits}，更新已有条目不占新增配额。"
        f"角色新主线须连续 {CHARACTER_ARC_CONSECUTIVE_DAYS} 个自然日提出相符的 update 建议；"
        f"active_arc 总量最多 {MAX_ACTIVE_ARCS} 条。"
        f"用户事实冲突先进入 conflict_notes.json；新值经 {REQUIRED_USER_DATES} 个独立收件日期确认才覆盖旧值。"
        "单信重复、同日多次和重试不算独立证据。临时情绪和推测留在 episode，不修改角色提示文件。"
        "整轮生成及邮件发送成功后才提交记忆。"
    )
