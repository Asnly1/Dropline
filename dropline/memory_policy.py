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
MAX_OPEN_TIMELINE_THREADS = 3
TIMELINE_ADVANCE_MIN_GAP_DAYS = 2
DONE_THREAD_RETENTION_DAYS = 90
TIMELINE_ITEMS_PER_LETTER = 1


def memory_policy_text() -> str:
    types = ", ".join(sorted(CANDIDATE_MEMORY_TYPES))
    limits = ", ".join(f"{name}={limit}" for name, limit in NEW_MEMORY_LIMITS.items())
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


def timeline_policy_text() -> str:
    return (
        f"World timeline policy: code keeps at most {MAX_OPEN_TIMELINE_THREADS} open threads. "
        f"Per letter, code considers only the first {TIMELINE_ITEMS_PER_LETTER} item of each list and applies "
        "completions, advances, new_threads, and cast_updates in that order, so a completion can free a slot for a new "
        "thread in the same letter. "
        "A thread can be advanced or completed only if it is open and its last_update is at least "
        f"{TIMELINE_ADVANCE_MIN_GAP_DAYS} days before today. "
        "A cast_updates name must appear in cast_relations or cast_pool. "
        f"Completed threads stay visible in recent_done_threads for {DONE_THREAD_RETENTION_DAYS} days. "
        "Suggestions that break these rules are dropped without error; the timeline is committed only after email delivery succeeds."
    )
