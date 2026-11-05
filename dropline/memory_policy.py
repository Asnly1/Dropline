from __future__ import annotations

import re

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
MAX_OPEN_TIMELINE_THREADS = 3
TIMELINE_ADVANCE_MIN_GAP_DAYS = 2
DONE_THREAD_RETENTION_DAYS = 90
TIMELINE_ITEMS_PER_LETTER = 1

# Evidence grounding: a quote must be at least this long, and a near-verbatim quote must share
# this share of character trigrams (CJK) or words (Latin) with one sentence of the letter.
MIN_EVIDENCE_CJK_CHARS = 4
MIN_EVIDENCE_LATIN_WORDS = 2
GROUNDING_NGRAM = 3
GROUNDING_COVERAGE_THRESHOLD = 0.8
# A request or correction sentence must share this share of trigrams with the quoted evidence.
REQUEST_OVERLAP_THRESHOLD = 0.5
# Substring merge and substring conflicts need the shorter statement to be at least this long.
SAME_MEMORY_MIN_CONTAINMENT_LENGTH = 8

# The user asking, in their own words, to have something remembered. Negated forms
# ("不要记住", "I don't remember") and plain recollection ("我记得小时候", "Do you remember")
# are excluded; only imperative uses count.
EXPLICIT_REQUEST_PATTERN = re.compile(
    r"(?<!不要)(?<!别)(?<!別)(?<!不)(?:记住|記住)"
    r"|(?:请|請|要|一定要)(?:记得|記得)|(?:记得|記得)(?:我|以后|以後)"
    r"|(?:别|別)忘(?:了|记|記)"
    r"|以[后後](?:都|就)?(?:叫|称呼|稱呼)我"
    r"|(?<!i )(?<!you )(?<!don't )(?<!do not )(?<!can't )(?<!cannot )(?<!not )remember\b"
    r"|don'?t forget|do not forget|keep in mind"
    r"|call me (?!when\b|if\b|back\b|later\b|at\b|on\b|after\b|once\b|whenever\b|tomorrow\b|tonight\b|now\b)\S",
    re.IGNORECASE,
)
# The user correcting something said earlier. Strong markers count on their own; weak ones
# ("其实", "actually") only together with a negation or a back-reference.
CORRECTION_PATTERN = re.compile(
    r"我说错了|说错了|我說錯了|更正|纠正|糾正|不是.{0,12}而是|i misspoke|correction|to be clear|i meant",
    re.IGNORECASE,
)
WEAK_CORRECTION_PATTERN = re.compile(r"其实|其實|actually", re.IGNORECASE)
BACK_REFERENCE_PATTERN = re.compile(
    r"之前|上次|刚才|剛才|以前|上封信|上一封|earlier|before|last time|previously|last letter",
    re.IGNORECASE,
)
# Wording that marks a statement as about right now rather than a stable fact.
TRANSIENT_PATTERN = re.compile(
    r"今天|今晚|今早|今儿|刚才|刚刚|这几天|这两天|这周|本周|这个星期|好累|好烦|累死|烦死|崩溃"
    r"|today|tonight|this morning|just now|this week|these days|exhausted",
    re.IGNORECASE,
)


def memory_policy_text() -> str:
    types = ", ".join(sorted(CANDIDATE_MEMORY_TYPES))
    limits = ", ".join(f"{name}={limit}" for name, limit in NEW_MEMORY_LIMITS.items())
    return (
        f"Memory policy: Stage 1 candidate types are {types}. "
        "Every candidate must carry source_message_id matching one actual inbound message in this batch; "
        "source_date is advisory, and code uses that message's actual received date. "
        "evidence must quote the user's own words from that message verbatim, in the original language; code drops a "
        "candidate whose evidence is not in that message's subject or body, either contained as-is or near-verbatim "
        "within one sentence with the same negation, and quotes shorter than "
        f"{MIN_EVIDENCE_CJK_CHARS} CJK characters or {MIN_EVIDENCE_LATIN_WORDS} words never count. "
        "An explicit request counts only when a sentence of that message asks in the imperative to remember the quoted "
        "content (记住, 别忘了, 以后叫我, remember, don't forget, call me ...); negated or narrative uses do not. "
        "A correction counts only when a sentence of that message quoting the content says 我说错了, 更正, 不是…而是, "
        "I misspoke, I meant ...; 其实 or actually counts only with a negation or a reference to an earlier letter. "
        "Transient candidates never enter long-term memory and never override it. "
        "user_profile requires an explicit request or correction, or else confidence >= "
        f"{USER_PROFILE_MIN_CONFIDENCE}, stable durability, no wording about today or this week, and matching "
        f"observations on {REQUIRED_USER_DATES} distinct received dates within {USER_PROFILE_LOOKBACK_DAYS} days. "
        "relationship_memory requires an explicit request or correction, or else confidence >= "
        f"{RELATIONSHIP_MIN_CONFIDENCE} and matching observations on {REQUIRED_USER_DATES} distinct received dates "
        f"within {USER_PROFILE_LOOKBACK_DAYS} days; it is written to relationship_memory.json, never relationship.md. "
        f"A new user active_arc requires confidence >= {ACTIVE_ARC_MIN_CONFIDENCE}, non-transient durability, "
        f"and matching observations on {REQUIRED_USER_DATES} distinct received dates within {ACTIVE_ARC_LOOKBACK_DAYS} days. "
        f"Per inbound message, new entries are limited to {limits}, highest confidence first; "
        "updates do not consume these limits. "
        f"A new character active_arc requires matching update suggestions on {CHARACTER_ARC_CONSECUTIVE_DAYS} "
        f"consecutive calendar days. Keep at most {MAX_ACTIVE_ARCS} active arcs. "
        "A candidate that negates an existing fact is parked in conflict_notes.json; it replaces the old fact at once "
        f"when the user corrected it (not for active_arc), otherwise after {REQUIRED_USER_DATES} distinct received dates "
        "confirm it. "
        "A replaced fact is kept with status superseded and left out of the prompts. "
        "Memories the user deleted are never written back. "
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
