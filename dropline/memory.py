from __future__ import annotations

import json
import logging
import re
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from copy import deepcopy
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path

from .config import Settings
from .documents import (
    ensure_entries_file,
    list_json_files,
    load_entries,
    load_json_file,
    read_optional_text,
    write_json_file,
)
from .letter_plan import DEFAULT_LETTER_PLAN, LetterPlan
from .memory_policy import (
    ACTIVE_ARC_LOOKBACK_DAYS,
    ACTIVE_ARC_MIN_CONFIDENCE,
    BACK_REFERENCE_PATTERN,
    CHARACTER_ARC_CONSECUTIVE_DAYS,
    CORRECTION_PATTERN,
    DONE_THREAD_RETENTION_DAYS,
    EXPLICIT_REQUEST_PATTERN,
    GROUNDING_COVERAGE_THRESHOLD,
    GROUNDING_NGRAM,
    MAX_ACTIVE_ARCS,
    MAX_OPEN_TIMELINE_THREADS,
    MIN_EVIDENCE_CJK_CHARS,
    MIN_EVIDENCE_LATIN_WORDS,
    NEW_MEMORY_LIMITS,
    RELATIONSHIP_MIN_CONFIDENCE,
    REQUEST_OVERLAP_THRESHOLD,
    REQUIRED_USER_DATES,
    SAME_MEMORY_MIN_CONTAINMENT_LENGTH,
    TIMELINE_ADVANCE_MIN_GAP_DAYS,
    TIMELINE_ITEMS_PER_LETTER,
    TRANSIENT_PATTERN,
    USER_PROFILE_LOOKBACK_DAYS,
    USER_PROFILE_MIN_CONFIDENCE,
    WEAK_CORRECTION_PATTERN,
)
from .models import (
    CandidateMemory,
    ConflictNote,
    ManagedMemoryEntry,
    ModelValidationError,
    Stage1Result,
    Stage2Result,
    TimelineUpdateSuggestion,
)
from .profile_manager import slugify
from .utils import hash_text

LOGGER = logging.getLogger(__name__)

MEMORY_STATUS_ACTIVE = "active"
MEMORY_STATUS_SUPERSEDED = "superseded"
SUPPRESSED_FILENAME = "suppressed.json"
MEMORY_FILE_KEYS = ("user_profile", "relationship_memory", "active_arc")
# Sentence boundaries: CJK and ASCII terminators, plus an ASCII period that is not inside a number.
SENTENCE_SPLIT_PATTERN = re.compile(r"[。！？!?；;\n\r]+|(?<!\d)\.(?!\d)")
LATIN_WORD_PATTERN = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")
CJK_CHAR_PATTERN = re.compile(r"[㐀-鿿]")
# "watches" -> "watch", then "likes" -> "like" / "cats" -> "cat"; stems shorter than 3 letters are left alone.
LATIN_ES_PATTERN = re.compile(r"\b([a-z]+(?:s|x|z|ch|sh))es\b")
LATIN_S_PATTERN = re.compile(r"\b([a-z]{3,})s\b")


def bootstrap_session_memory(settings: Settings) -> None:
    ensure_entries_file(settings.documents.user_profile)
    ensure_entries_file(settings.documents.relationship_memory)
    ensure_entries_file(settings.documents.active_arc)
    ensure_entries_file(settings.documents.conflict_notes)
    ensure_entries_file(suppressed_memory_path(settings))
    if not settings.documents.world_timeline.exists():
        write_json_file(settings.documents.world_timeline, {"threads": [], "cast": []})
    settings.documents.user_episode_dir.mkdir(parents=True, exist_ok=True)
    settings.documents.character_episode_dir.mkdir(parents=True, exist_ok=True)


def suppressed_memory_path(settings: Settings) -> Path:
    return settings.documents.user_profile.parent / SUPPRESSED_FILENAME


def evidence_is_grounded(evidence: str, texts: Sequence[str]) -> bool:
    """Return True when the quoted evidence can be found in the user's own text.

    Exact containment after normalization counts anywhere in the text. A near-verbatim quote is
    accepted only against a single sentence whose negation state matches the quote, so a
    paraphrase that drops a "不" or a "don't" is rejected. Very short quotes never count.
    """
    if not _evidence_long_enough(evidence):
        return False
    needle = _normalize_for_grounding(evidence)
    for text in texts:
        haystack = _normalize_for_grounding(text)
        if needle and needle in haystack:
            return True
        for sentence in _sentences(text):
            if _fuzzy_sentence_match(evidence, sentence):
                return True
    return False


def user_explicitly_requested(candidate: CandidateMemory, texts: Sequence[str]) -> bool:
    """True when a sentence the user wrote asks to remember this and quotes the candidate's evidence."""
    return any(_marked_sentence_matches(candidate, sentence) for sentence in _request_sentences(texts))


def user_corrected(candidate: CandidateMemory, texts: Sequence[str]) -> bool:
    """True when a sentence the user wrote corrects something and quotes the candidate's evidence."""
    return any(_marked_sentence_matches(candidate, sentence) for sentence in _correction_sentences(texts))


class MemoryManager:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def bootstrap(self) -> None:
        bootstrap_session_memory(self.settings)

    def recent_user_episodes(self, *, days: int, now: datetime) -> list[dict]:
        return self._recent_episode_payloads(self.settings.documents.user_episode_dir, days=days, now=now)

    def recent_character_episodes(self, *, days: int, now: datetime) -> list[dict]:
        return self._recent_episode_payloads(self.settings.documents.character_episode_dir, days=days, now=now)

    def world_timeline_view(self, *, now: datetime) -> dict:
        timeline = self._load_world_timeline() or {"threads": [], "cast": []}
        threads = [item for item in timeline["threads"] if _valid_thread(item)]
        cutoff = now.date() - timedelta(days=DONE_THREAD_RETENTION_DAYS)
        return {
            "open_threads": [item for item in threads if item["status"] == "open"],
            "recent_done_threads": [
                {key: item[key] for key in ("id", "title", "stage", "last_update")}
                for item in threads
                if item["status"] == "done" and date.fromisoformat(item["last_update"]) >= cutoff
            ],
            "cast": [item for item in timeline["cast"] if _valid_cast(item)],
        }

    def last_letter_kind(self) -> str | None:
        files = list_json_files(self.settings.documents.character_episode_dir)
        entries = load_json_file(files[-1], default=[]) if files else []
        return entries[-1]["episode"].get("letter_kind") if entries else None

    def active_entries_text(self, path: Path) -> str:
        """Render a memory file for a prompt, leaving superseded entries out."""
        if not path.exists():
            return ""
        entries = [item for item in load_entries(path) if _entry_status(item) == MEMORY_STATUS_ACTIVE]
        return json.dumps(entries, ensure_ascii=False, indent=2) + "\n"

    def write_user_side(
        self,
        *,
        stage1_result: Stage1Result,
        batch_id: str,
        now: datetime,
        source_message_dates: dict[str, str],
        inbound_texts: Mapping[str, str],
    ) -> None:
        """Record the batch as an episode and promote qualifying candidates.

        ``inbound_texts`` maps each message_id to that letter's subject and body; a candidate's
        evidence is checked against the text of its own source message only.
        """
        for message_id, received_date in source_message_dates.items():
            if not message_id or (received_date and date.fromisoformat(received_date).isoformat() != received_date):
                raise ModelValidationError("Memory sources require a message ID and YYYY-MM-DD received date.")
        for candidate in stage1_result.candidate_memories:
            if candidate.source_message_id not in source_message_dates:
                raise ModelValidationError("Candidate memory source_message_id must belong to this inbound batch.")
        candidates = [
            replace(item, source_date=source_message_dates[item.source_message_id])
            for item in stage1_result.candidate_memories
        ]
        observations = [
            {"content": item.content, "type": item.type, "source_message_id": item.source_message_id,
             "source_date": item.source_date}
            for item in candidates
        ]
        # The episode keeps every observation, but this batch only adds the dates of letters
        # that actually contain the quoted evidence.
        grounded_observations = [
            observed
            for observed, item in zip(observations, candidates, strict=True)
            if evidence_is_grounded(item.evidence, [inbound_texts.get(item.source_message_id, "")])
        ]
        self._commit_episode(
            directory=self.settings.documents.user_episode_dir,
            batch_id=batch_id,
            now=now,
            episode=stage1_result.user_digest.to_dict(),
            metadata={"memory_observations": observations, "open_loops": list(stage1_result.open_loops)},
            source_message_ids=list(source_message_dates),
            source_dates=list(dict.fromkeys(value for value in source_message_dates.values() if value)),
            prepare_updates=lambda: self._user_memory_updates(
                candidates, observations=grounded_observations, inbound_texts=inbound_texts, now=now,
            ),
        )

    def write_character_side(
        self, *, stage2_result: Stage2Result, batch_id: str, now: datetime, letter_plan: LetterPlan = DEFAULT_LETTER_PLAN,
    ) -> None:
        self._commit_episode(
            directory=self.settings.documents.character_episode_dir,
            batch_id=batch_id,
            now=now,
            episode={
                **stage2_result.character_episode.to_dict(),
                "letter_kind": letter_plan.kind,
                "author": letter_plan.author,
            },
            metadata={"active_arc_suggestion": stage2_result.active_arc_update_suggestion.to_dict()},
            source_message_ids=[batch_id],
            source_dates=[now.date().isoformat()],
            prepare_updates=lambda: self._character_memory_updates(stage2_result, batch_id=batch_id, now=now),
        )

    def _commit_episode(
        self,
        *,
        directory: Path,
        batch_id: str,
        now: datetime,
        episode: dict,
        metadata: dict,
        source_message_ids: list[str],
        source_dates: list[str],
        prepare_updates: Callable[[], dict],
    ) -> None:
        self.bootstrap()
        path = directory / f"{now.date().isoformat()}.json"
        entries = load_json_file(path, default=[])
        if not isinstance(entries, list):
            raise ValueError(f"Episode file must contain a JSON array: {path}")
        entry = next((item for item in entries if item["batch_id"] == batch_id), None)
        if entry is None:
            entry = {
                "entry_id": f"episode:{batch_id}",
                "batch_id": batch_id,
                "created_at": now.isoformat(),
                "source_message_ids": source_message_ids,
                "source_dates": source_dates,
                "episode": episode,
                **metadata,
                # Save the fixed result before any memory write: retries cannot reopen a quota
                # or lose conflict evidence after a partial multi-file commit.
                "memory_updates": prepare_updates(),
                "memory_committed": False,
            }
            entries.append(entry)
            write_json_file(path, entries)
        if entry["memory_committed"]:
            return
        for name, payload in entry["memory_updates"].items():
            write_json_file(getattr(self.settings.documents, name), payload)
        del entry["memory_updates"]
        entry["memory_committed"] = True
        write_json_file(path, entries)

    # ------------------------------------------------------------------ manual management
    def memory_path(self, file_key: str) -> Path:
        if file_key not in MEMORY_FILE_KEYS:
            raise ValueError(f"Unknown memory file: {file_key}")
        return getattr(self.settings.documents, file_key)

    def list_entries(self, file_key: str) -> list[dict]:
        path = self.memory_path(file_key)
        return [dict(item) for item in load_entries(path) if isinstance(item, dict)] if path.exists() else []

    def add_manual_entry(self, file_key: str, *, content: str, why_it_matters: str = "", now: datetime) -> dict:
        path = self.memory_path(file_key)
        content = content.strip()
        if not content:
            raise ValueError("Memory content must not be empty.")
        self.bootstrap()
        entries = self._load_memory_entries(path)
        for entry in entries:
            if entry.status == MEMORY_STATUS_ACTIVE and self._same_memory(entry.content, content):
                return entry.to_dict()
        if file_key == "active_arc" and sum(1 for item in entries if item.status == MEMORY_STATUS_ACTIVE) >= MAX_ACTIVE_ARCS:
            raise ValueError(f"active_arc holds at most {MAX_ACTIVE_ARCS} entries; archive one first.")
        self._remove_suppression_for(content)
        candidate = CandidateMemory(
            content=content,
            type=file_key,
            confidence=1.0,
            durability="stable" if file_key != "active_arc" else "short",
            evidence="manual entry",
            source_message_id="manual",
            why_it_matters=why_it_matters.strip(),
            source_date=now.date().isoformat(),
        )
        entry = self._append_or_revive(
            entries,
            candidate,
            source_message_ids=["manual"],
            source_dates=[now.date().isoformat()],
            now=now,
        )
        if why_it_matters.strip():
            entry.why_it_matters = why_it_matters.strip()
        # A statement the user adds by hand wins over any active memory that contradicts it.
        for other in entries:
            if other is entry or other.status != MEMORY_STATUS_ACTIVE:
                continue
            if self._is_conflict(other.content, entry.content):
                other.status = MEMORY_STATUS_SUPERSEDED
                other.superseded_by = entry.key
                other.updated_at = now.isoformat()
        write_json_file(path, [item.to_dict() for item in entries])
        return entry.to_dict()

    def update_entry(
        self,
        file_key: str,
        key: str,
        *,
        content: str | None = None,
        why_it_matters: str | None = None,
        now: datetime,
    ) -> dict | None:
        path = self.memory_path(file_key)
        entries = self._load_memory_entries(path)
        for entry in entries:
            if entry.key != key:
                continue
            if content is not None:
                stripped = content.strip()
                if not stripped:
                    raise ValueError("Memory content must not be empty.")
                entry.content = stripped
                entry.evidence = _merged_unique(entry.evidence, ["manual edit"])
            if why_it_matters is not None:
                entry.why_it_matters = why_it_matters.strip()
            entry.updated_at = now.isoformat()
            write_json_file(path, [item.to_dict() for item in entries])
            return entry.to_dict()
        return None

    def delete_entry(self, file_key: str, key: str, *, suppress: bool = True, now: datetime) -> bool:
        """Remove an entry; by default also leave a tombstone so Stage 1 cannot write it back.

        Clearing out an already superseded entry never leaves a tombstone: the statement is not
        something the user rejected, only history they no longer want to see.
        """
        path = self.memory_path(file_key)
        entries = self._load_memory_entries(path)
        remaining = [entry for entry in entries if entry.key != key]
        if len(remaining) == len(entries):
            return False
        removed = next(entry for entry in entries if entry.key == key)
        write_json_file(path, [item.to_dict() for item in remaining])
        if suppress and removed.status == MEMORY_STATUS_ACTIVE:
            self.suppress(removed.content, reason=f"deleted from {file_key}", now=now)
        return True

    def suppress(self, content: str, *, reason: str, now: datetime) -> dict:
        path = suppressed_memory_path(self.settings)
        entries = self.list_suppressed()
        normalized = _normalize_memory(content)
        for item in entries:
            if str(item.get("normalized", "")) == normalized:
                return dict(item)
        record = {
            "key": hash_text(f"suppressed:{normalized}", prefix="suppressed-"),
            "content": content.strip(),
            "normalized": normalized,
            "reason": reason,
            "created_at": now.isoformat(),
        }
        entries.append(record)
        write_json_file(path, entries)
        return record

    def list_suppressed(self) -> list[dict]:
        path = suppressed_memory_path(self.settings)
        return [dict(item) for item in load_entries(path) if isinstance(item, dict)] if path.exists() else []

    def unsuppress(self, key: str) -> bool:
        path = suppressed_memory_path(self.settings)
        entries = self.list_suppressed()
        remaining = [item for item in entries if str(item.get("key", "")) != key]
        if len(remaining) == len(entries):
            return False
        write_json_file(path, remaining)
        return True

    def is_suppressed(self, content: str) -> bool:
        for item in self.list_suppressed():
            if self._same_memory(str(item.get("content", "")), content):
                return True
        return False

    def list_conflicts(self) -> list[dict]:
        path = self.settings.documents.conflict_notes
        return [dict(item) for item in load_entries(path) if isinstance(item, dict)] if path.exists() else []

    def resolve_conflict(self, key: str, *, choice: str, now: datetime) -> bool:
        """Settle a conflict note by hand: keep the existing memory or take the new one."""
        if choice not in {"keep_existing", "take_new"}:
            raise ValueError("choice must be 'keep_existing' or 'take_new'")
        notes_path = self.settings.documents.conflict_notes
        notes = [ConflictNote.from_dict(item) for item in self.list_conflicts()]
        note = next((item for item in notes if item.key == key), None)
        if note is None:
            return False
        if choice == "take_new":
            path = self.memory_path(note.memory_type)
            entries = self._load_memory_entries(path)
            existing = next(
                (
                    entry
                    for entry in entries
                    if entry.status == MEMORY_STATUS_ACTIVE and self._same_memory(entry.content, note.existing_content)
                ),
                None,
            )
            candidate = CandidateMemory(
                content=note.new_content,
                type=note.memory_type,
                confidence=1.0,
                durability="stable",
                evidence="resolved by user",
                source_message_id="manual",
                why_it_matters=existing.why_it_matters if existing else "",
                source_date=now.date().isoformat(),
            )
            if existing is not None:
                self._supersede(
                    entries,
                    existing,
                    candidate,
                    source_message_ids=note.source_message_ids,
                    source_dates=[now.date().isoformat()],
                    now=now,
                )
            else:
                self._append_or_revive(
                    entries,
                    candidate,
                    source_message_ids=note.source_message_ids,
                    source_dates=[now.date().isoformat()],
                    now=now,
                )
            write_json_file(path, [item.to_dict() for item in entries])
        write_json_file(notes_path, [item.to_dict() for item in notes if item.key != key])
        return True

    # ------------------------------------------------------------------ promotion
    def _user_memory_updates(
        self,
        candidates: list[CandidateMemory],
        *,
        observations: list[dict],
        inbound_texts: Mapping[str, str],
        now: datetime,
    ) -> dict:
        memory = {
            name: load_entries(getattr(self.settings.documents, name))
            for name in (*NEW_MEMORY_LIMITS, "conflict_notes")
        }
        before = deepcopy(memory)
        added = Counter()
        # Highest confidence first, so a per-message limit keeps the strongest candidates.
        for candidate in sorted(candidates, key=lambda item: item.confidence, reverse=True):
            limit = NEW_MEMORY_LIMITS.get(candidate.type)
            if limit is None:
                continue
            quota = (candidate.source_message_id, candidate.type)
            if self._promote_candidate(
                memory,
                candidate,
                text=inbound_texts.get(candidate.source_message_id, ""),
                observations=observations,
                now=now,
                allow_new=added[quota] < limit,
            ):
                added[quota] += 1
        return {name: entries for name, entries in memory.items() if entries != before[name]}

    def _promote_candidate(
        self,
        memory: dict[str, list[dict]],
        candidate: CandidateMemory,
        *,
        text: str,
        observations: list[dict],
        now: datetime,
        allow_new: bool,
    ) -> bool:
        """Decide whether one Stage 1 candidate reaches long-term memory. Returns True on a new entry."""
        if not evidence_is_grounded(candidate.evidence, [text]):
            LOGGER.info(
                "Rejecting %s candidate whose evidence is not found in its source message: %s",
                candidate.type,
                candidate.content,
            )
            return False
        if self.is_suppressed(candidate.content):
            LOGGER.info("Rejecting %s candidate the user chose to forget: %s", candidate.type, candidate.content)
            return False
        is_arc = candidate.type == "active_arc"
        explicit = not is_arc and user_explicitly_requested(candidate, [text])
        corrected = not is_arc and user_corrected(candidate, [text])
        if not self._passes_hard_gate(candidate, explicit=explicit, corrected=corrected):
            return False
        entries = [ManagedMemoryEntry.from_dict(item) for item in memory[candidate.type]]
        active = [entry for entry in entries if entry.status == MEMORY_STATUS_ACTIVE]
        source_message_ids = [candidate.source_message_id]
        source_dates = [candidate.source_date] if candidate.source_date else []
        conflicting = next((entry for entry in active if self._is_conflict(entry.content, candidate.content)), None)
        if conflicting is not None:
            if self._append_conflict(memory, entry=conflicting, candidate=candidate, now=now, force=corrected):
                self._supersede(
                    entries, conflicting, candidate,
                    source_message_ids=source_message_ids, source_dates=source_dates, now=now,
                )
                memory[candidate.type] = [item.to_dict() for item in entries]
            return False
        same = next((entry for entry in active if self._same_memory(entry.content, candidate.content)), None)
        if same is not None:
            same.source_message_ids = _merged_unique(same.source_message_ids, source_message_ids)
            same.source_dates = _merged_unique(same.source_dates, source_dates)
            same.evidence = _merged_unique(same.evidence, [candidate.evidence])
            same.updated_at = now.isoformat()
            memory[candidate.type] = [item.to_dict() for item in entries]
            return False
        days = ACTIVE_ARC_LOOKBACK_DAYS if is_arc else USER_PROFILE_LOOKBACK_DAYS
        if not (explicit or corrected) and self._count_user_observations(
            candidate, observations=observations, days=days, now=now,
        ) < REQUIRED_USER_DATES:
            return False
        if not allow_new or (is_arc and len(active) >= MAX_ACTIVE_ARCS):
            return False
        self._append_or_revive(
            entries, candidate, source_message_ids=source_message_ids, source_dates=source_dates, now=now,
        )
        memory[candidate.type] = [item.to_dict() for item in entries]
        return True

    def _passes_hard_gate(self, candidate: CandidateMemory, *, explicit: bool, corrected: bool) -> bool:
        """Model-reported fields are necessary, never sufficient.

        A transient or low-confidence candidate cannot enter long-term memory, and cannot
        override an existing entry either, whatever the letter says around it.
        """
        if candidate.durability == "transient":
            return False
        if candidate.type == "active_arc":
            return candidate.confidence >= ACTIVE_ARC_MIN_CONFIDENCE
        if explicit or corrected:
            return True
        if candidate.type == "user_profile":
            if candidate.confidence < USER_PROFILE_MIN_CONFIDENCE or candidate.durability != "stable":
                return False
            return not TRANSIENT_PATTERN.search(candidate.content)
        return candidate.confidence >= RELATIONSHIP_MIN_CONFIDENCE

    def _count_user_observations(
        self, candidate: CandidateMemory, *, observations: list[dict], days: int, now: datetime,
    ) -> int:
        cutoff = now.date() - timedelta(days=days - 1)
        previous = [
            observed
            for entry in self._recent_episode_entries(self.settings.documents.user_episode_dir, days=days, now=now)
            for observed in entry["memory_observations"]
        ]
        return len({
            observed["source_date"]
            for observed in [*previous, *observations]
            if observed["type"] == candidate.type
            and self._same_memory(observed["content"], candidate.content)
            and observed["source_date"]
            and cutoff <= date.fromisoformat(observed["source_date"]) <= now.date()
        })

    def _new_entry(
        self,
        candidate: CandidateMemory,
        *,
        source_message_ids: list[str],
        source_dates: list[str],
        now: datetime,
    ) -> ManagedMemoryEntry:
        return ManagedMemoryEntry(
            key=hash_text(f"{candidate.type}:{candidate.content}", prefix=f"{candidate.type}-"),
            content=candidate.content,
            memory_type=candidate.type,
            confidence=candidate.confidence,
            durability=candidate.durability,
            evidence=[candidate.evidence],
            source_dates=[date for date in source_dates if date],
            source_message_ids=source_message_ids,
            created_at=now.isoformat(),
            updated_at=now.isoformat(),
            why_it_matters=candidate.why_it_matters,
        )

    def _append_or_revive(
        self,
        entries: list[ManagedMemoryEntry],
        candidate: CandidateMemory,
        *,
        source_message_ids: list[str],
        source_dates: list[str],
        now: datetime,
    ) -> ManagedMemoryEntry:
        """Add the candidate, reviving a retired entry with the same key instead of duplicating it."""
        key = hash_text(f"{candidate.type}:{candidate.content}", prefix=f"{candidate.type}-")
        existing = next((entry for entry in entries if entry.key == key), None)
        if existing is None:
            # Hand-written files may carry arbitrary keys: a retired entry with the same statement
            # is still the one to bring back rather than a second copy of it.
            normalized = _normalize_memory(candidate.content)
            existing = next(
                (
                    entry
                    for entry in entries
                    if entry.status != MEMORY_STATUS_ACTIVE and _normalize_memory(entry.content) == normalized
                ),
                None,
            )
        if existing is None:
            entry = self._new_entry(candidate, source_message_ids=source_message_ids, source_dates=source_dates, now=now)
            entries.append(entry)
            return entry
        existing.status = MEMORY_STATUS_ACTIVE
        existing.superseded_by = ""
        existing.source_message_ids = _merged_unique(existing.source_message_ids, source_message_ids)
        existing.source_dates = _merged_unique(existing.source_dates, source_dates)
        existing.evidence = _merged_unique(existing.evidence, [candidate.evidence])
        existing.updated_at = now.isoformat()
        return existing

    def _supersede(
        self,
        entries: list[ManagedMemoryEntry],
        old: ManagedMemoryEntry,
        candidate: CandidateMemory,
        *,
        source_message_ids: list[str],
        source_dates: list[str],
        now: datetime,
    ) -> ManagedMemoryEntry:
        """Retire `old` in favour of the candidate, keeping the old entry for audit."""
        new_entry = self._append_or_revive(
            entries, candidate, source_message_ids=source_message_ids, source_dates=source_dates, now=now
        )
        if new_entry is old:
            return old
        old.status = MEMORY_STATUS_SUPERSEDED
        old.superseded_by = new_entry.key
        old.updated_at = now.isoformat()
        return new_entry


    def _character_memory_updates(self, stage2_result: Stage2Result, *, batch_id: str, now: datetime) -> dict:
        entries = [ManagedMemoryEntry.from_dict(item) for item in load_entries(self.settings.documents.active_arc)]
        # Compare normalized forms: entries without status fields must not count as a change.
        before = [item.to_dict() for item in entries]
        self._apply_active_arc_suggestion(entries, stage2_result, batch_id=batch_id, now=now)
        after = [item.to_dict() for item in entries]
        updates: dict = {"active_arc": after} if after != before else {}
        timeline = self._world_timeline_update(stage2_result.timeline_update_suggestion, now=now)
        if timeline is not None:
            updates["world_timeline"] = timeline
        return updates

    def _load_world_timeline(self) -> dict | None:
        """Load the hand-editable timeline; None means unusable, so callers treat it as empty and never write it."""
        path = self.settings.documents.world_timeline
        try:
            timeline = load_json_file(path, default={"threads": [], "cast": []})
        except ValueError as exc:
            LOGGER.warning("Ignoring unreadable world timeline %s: %s", path, exc)
            return None
        if not isinstance(timeline, dict):
            LOGGER.warning("Ignoring world timeline %s: top level must be an object.", path)
            return None
        for key in ("threads", "cast"):
            if key not in timeline:
                LOGGER.warning("World timeline %s has no %r list; treating it as empty.", path, key)
            if not isinstance(timeline.setdefault(key, []), list):
                LOGGER.warning("Ignoring world timeline %s: %r must be a list.", path, key)
                return None
        # Malformed entries are skipped by readers but kept in the file, so hand edits are never dropped.
        for item in timeline["threads"]:
            if not _valid_thread(item):
                LOGGER.warning("Skipping malformed world timeline thread in %s: %r", path, item)
        for item in timeline["cast"]:
            if not _valid_cast(item):
                LOGGER.warning("Skipping malformed world timeline cast entry in %s: %r", path, item)
        return timeline

    def _world_timeline_update(self, suggestion: TimelineUpdateSuggestion | None, *, now: datetime) -> dict | None:
        """Apply one letter's timeline suggestion; return the new timeline only when it changed."""
        if suggestion is None:
            return None
        before = self._load_world_timeline()
        if before is None:
            return None
        timeline = deepcopy(before)
        threads = [item for item in timeline["threads"] if _valid_thread(item)]
        today = now.date().isoformat()

        def ready(thread_id: str) -> dict | None:
            thread = next((item for item in threads if item["id"] == thread_id), None)
            if thread is None or thread["status"] != "open":
                LOGGER.info("Ignoring timeline suggestion for unknown or closed thread %r.", thread_id)
                return None
            if (now.date() - date.fromisoformat(thread["last_update"])).days < TIMELINE_ADVANCE_MIN_GAP_DAYS:
                LOGGER.info("Ignoring timeline suggestion for thread %r: last update is too recent.", thread_id)
                return None
            return thread

        for thread_id in suggestion.completions[:TIMELINE_ITEMS_PER_LETTER]:
            if thread := ready(thread_id):
                thread["status"] = "done"
                thread["last_update"] = today
        for advance in suggestion.advances[:TIMELINE_ITEMS_PER_LETTER]:
            stage = advance.stage.strip()
            if stage and (thread := ready(advance.thread_id)):
                thread["stage"] = stage
                thread["last_update"] = today
                thread["history"].append({"date": today, "stage": stage})
        for new_thread in suggestion.new_threads[:TIMELINE_ITEMS_PER_LETTER]:
            title, stage = new_thread.title.strip(), new_thread.stage.strip()
            if not title or not stage:
                continue
            if sum(item["status"] == "open" for item in threads) >= MAX_OPEN_TIMELINE_THREADS:
                LOGGER.info("Ignoring new timeline thread %r: %s threads already open.", title, MAX_OPEN_TIMELINE_THREADS)
                continue
            ids = {item.get("id") for item in timeline["threads"] if isinstance(item, dict)}
            slug = slugify(title, fallback_prefix="thread")
            thread_id = f"{today}-{slug}" if slug.isascii() else ""
            n = len(timeline["threads"])
            while not thread_id or thread_id in ids:
                n += 1
                thread_id = f"{today}-thread-{n}"
            timeline["threads"].append({
                "id": thread_id, "title": title, "stage": stage, "status": "open",
                "started": today, "last_update": today, "history": [{"date": today, "stage": stage}],
            })
        for cast_update in suggestion.cast_updates[:TIMELINE_ITEMS_PER_LETTER]:
            name, note = cast_update.name.strip(), cast_update.note.strip()
            docs = self.settings.documents
            cast_text = read_optional_text(docs.cast_relations) + read_optional_text(docs.cast_pool)
            if not name or not note or name not in cast_text:
                LOGGER.info("Ignoring cast update for %r: name not found in cast documents.", name)
                continue
            entry = next((item for item in timeline["cast"] if _valid_cast(item) and item["name"] == name), None)
            if entry is None:
                timeline["cast"].append({"name": name, "note": note, "since": today})
            else:
                entry.update(note=note, since=today)
        return timeline if timeline != before else None

    def _apply_active_arc_suggestion(
        self, entries: list[ManagedMemoryEntry], stage2_result: Stage2Result, *, batch_id: str, now: datetime,
    ) -> None:
        suggestion = stage2_result.active_arc_update_suggestion
        if suggestion.action == "none":
            return
        content = suggestion.content.strip()
        active = [entry for entry in entries if entry.status == MEMORY_STATUS_ACTIVE]
        retired = [entry for entry in entries if entry.status != MEMORY_STATUS_ACTIVE]
        match = next((item for item in active if content and self._same_memory(item.content, content)), None)
        if suggestion.action == "archive":
            if match is not None:
                entries.remove(match)
            return
        if suggestion.action == "keep":
            if match is not None:
                match.source_message_ids = _merged_unique(match.source_message_ids, [batch_id])
                match.source_dates = _merged_unique(match.source_dates, [now.date().isoformat()])
                match.updated_at = now.isoformat()
            return

        if suggestion.action != "update" or not content:
            return
        if self.is_suppressed(content):
            LOGGER.info("Ignoring active_arc update the user chose to forget: %s", content)
            return

        if match is not None:
            match.content = content
            match.source_message_ids = _merged_unique(match.source_message_ids, [batch_id])
            match.source_dates = _merged_unique(match.source_dates, [now.date().isoformat()])
            match.evidence = _merged_unique(match.evidence, ["stage2 active arc suggestion"])
            match.updated_at = now.isoformat()
        else:
            observed_dates = {now.date()}
            for episode in self._recent_episode_entries(
                self.settings.documents.character_episode_dir, days=CHARACTER_ARC_CONSECUTIVE_DAYS, now=now,
            ):
                earlier = episode["active_arc_suggestion"]
                if earlier["action"] == "update" and self._same_memory(earlier["content"], content):
                    observed_dates.add(datetime.fromisoformat(episode["created_at"]).date())
            if not all(
                now.date() - timedelta(days=offset) in observed_dates
                for offset in range(CHARACTER_ARC_CONSECUTIVE_DAYS)
            ):
                return
            active.append(
                ManagedMemoryEntry(
                    key=hash_text(f"active_arc:{content}", prefix="active-"),
                    content=content,
                    memory_type="active_arc",
                    confidence=ACTIVE_ARC_MIN_CONFIDENCE,
                    durability="short",
                    evidence=["stage2 active arc suggestion"],
                    source_dates=[now.date().isoformat()],
                    source_message_ids=[batch_id],
                    created_at=now.isoformat(),
                    updated_at=now.isoformat(),
                    why_it_matters="Stage 2 continuity suggestion.",
                )
            )
        active = sorted(active, key=lambda item: datetime.fromisoformat(item.updated_at), reverse=True)[:MAX_ACTIVE_ARCS]
        entries[:] = active + retired

    def _append_conflict(
        self,
        memory: dict[str, list[dict]],
        *,
        entry: ManagedMemoryEntry,
        candidate: CandidateMemory,
        now: datetime,
        force: bool = False,
    ) -> bool:
        """Record a conflict; return True once the new value may replace the old one.

        Replacement happens when the user explicitly corrected themselves (`force`) or when
        the same conflict has been observed on REQUIRED_USER_DATES distinct received dates.
        """
        notes = [ConflictNote.from_dict(item) for item in memory["conflict_notes"]]
        source_message_ids = [candidate.source_message_id]
        key = hash_text(f"{entry.content}:{candidate.content}", prefix="conflict-")
        occurrence_date = candidate.source_date
        if force:
            LOGGER.info("User corrected a long-term memory; replacing: %s -> %s", entry.content, candidate.content)
            memory["conflict_notes"] = [note.to_dict() for note in notes if note.key != key]
            return True
        existing_note = next((note for note in notes if note.key == key), None)
        if existing_note is None:
            notes.append(
                ConflictNote(
                    key=key,
                    memory_type=entry.memory_type,
                    existing_content=entry.content,
                    new_content=candidate.content,
                    reason="Detected negation-style conflict between existing and new long-term memory.",
                    source_date=occurrence_date,
                    source_message_ids=source_message_ids,
                    created_at=now.isoformat(),
                    occurrence_dates=[occurrence_date] if occurrence_date else [],
                )
            )
            memory["conflict_notes"] = [note.to_dict() for note in notes]
            return False

        if occurrence_date and occurrence_date not in existing_note.occurrence_dates:
            existing_note.occurrence_dates.append(occurrence_date)
        existing_note.source_message_ids = _merged_unique(existing_note.source_message_ids, source_message_ids)

        resolved = len(existing_note.occurrence_dates) >= REQUIRED_USER_DATES
        if resolved:
            notes = [note for note in notes if note.key != key]
        memory["conflict_notes"] = [note.to_dict() for note in notes]
        return resolved

    def _recent_episode_payloads(self, directory: Path, *, days: int, now: datetime) -> list[dict]:
        payloads: list[dict] = []
        for item in self._recent_episode_entries(directory, days=days, now=now):
            if "episode" in item:
                payloads.append(dict(item.get("episode", {})))
        return payloads

    def _recent_episode_entries(self, directory: Path, *, days: int, now: datetime) -> list[dict]:
        cutoff = now.date() - timedelta(days=days)
        entries_in_range: list[dict] = []
        seen_batch_ids: set[str] = set()
        for path in list_json_files(directory):
            try:
                file_date = datetime.strptime(path.stem, "%Y-%m-%d").date()
            except ValueError:
                continue
            if file_date < cutoff or file_date > now.date():
                continue
            entries = load_json_file(path, default=[])
            if not isinstance(entries, list):
                continue
            for item in entries:
                if not isinstance(item, dict):
                    continue
                batch_id = str(item.get("batch_id", ""))
                if batch_id and batch_id in seen_batch_ids:
                    continue
                if batch_id:
                    seen_batch_ids.add(batch_id)
                entries_in_range.append(dict(item))
        return entries_in_range

    def _remove_suppression_for(self, content: str) -> None:
        path = suppressed_memory_path(self.settings)
        if not path.exists():
            return
        entries = self.list_suppressed()
        remaining = [item for item in entries if not self._same_memory(str(item.get("content", "")), content)]
        if len(remaining) != len(entries):
            write_json_file(path, remaining)

    def _load_memory_entries(self, path: Path) -> list[ManagedMemoryEntry]:
        raw_entries = load_entries(path) if path.exists() else []
        return [ManagedMemoryEntry.from_dict(item) for item in raw_entries if isinstance(item, dict)]

    def _same_memory(self, left: str, right: str) -> bool:
        if self._is_conflict(left, right):
            return False
        normalized_left = _normalize_memory(left)
        normalized_right = _normalize_memory(right)
        if normalized_left == normalized_right:
            return True
        if len(normalized_left) >= SAME_MEMORY_MIN_CONTAINMENT_LENGTH and normalized_left in normalized_right:
            return True
        return bool(len(normalized_right) >= SAME_MEMORY_MIN_CONTAINMENT_LENGTH and normalized_right in normalized_left)

    def _is_conflict(self, existing_content: str, new_content: str) -> bool:
        if _has_negation(existing_content) == _has_negation(new_content):
            return False
        existing_norm = _conflict_form(existing_content)
        new_norm = _conflict_form(new_content)
        if not existing_norm or not new_norm:
            return False
        if existing_norm == new_norm:
            return True
        shorter, longer = sorted((existing_norm, new_norm), key=len)
        return len(shorter) >= SAME_MEMORY_MIN_CONTAINMENT_LENGTH and shorter in longer


def _entry_status(item: dict) -> str:
    return str(item.get("status", MEMORY_STATUS_ACTIVE)) or MEMORY_STATUS_ACTIVE



def _valid_thread(item: object) -> bool:
    if not (
        isinstance(item, dict)
        and all(isinstance(item.get(key), str) for key in ("id", "title", "stage", "last_update"))
        and item.get("status") in {"open", "done"}
        and isinstance(item.get("history"), list)
    ):
        return False
    try:
        date.fromisoformat(item["last_update"])
    except ValueError:
        return False
    return True


def _valid_cast(item: object) -> bool:
    return isinstance(item, dict) and isinstance(item.get("name"), str) and isinstance(item.get("note"), str)



def _normalize_memory(value: str) -> str:
    return "".join(value.lower().split())


def _conflict_form(value: str) -> str:
    """Normalize a statement for conflict comparison: drop negation, fold plurals, drop spaces."""
    return _normalize_memory(_stem_latin(_strip_negation(value)))


def _normalize_for_grounding(value: str) -> str:
    folded = unicodedata.normalize("NFKC", value).lower()
    return "".join(char for char in folded if char.isalnum())


def _latin_words(value: str) -> list[str]:
    folded = unicodedata.normalize("NFKC", value).lower()
    return LATIN_WORD_PATTERN.findall(folded)


def _cjk_chars(value: str) -> str:
    return "".join(CJK_CHAR_PATTERN.findall(unicodedata.normalize("NFKC", value)))


def _evidence_long_enough(evidence: str) -> bool:
    if len(_latin_words(evidence)) >= MIN_EVIDENCE_LATIN_WORDS:
        return True
    return len(_cjk_chars(evidence)) >= MIN_EVIDENCE_CJK_CHARS


def _ngrams(value: str, size: int) -> set[str]:
    if not value:
        return set()
    if len(value) < size:
        return {value}
    return {value[index : index + size] for index in range(len(value) - size + 1)}


def _ngram_coverage(needle: str, haystack: str) -> float:
    needle_grams = _ngrams(needle, GROUNDING_NGRAM)
    if not needle_grams:
        return 0.0
    haystack_grams = _ngrams(haystack, GROUNDING_NGRAM)
    return sum(1 for gram in needle_grams if gram in haystack_grams) / len(needle_grams)


def _fuzzy_sentence_match(evidence: str, sentence: str) -> bool:
    """Near-verbatim match of a quote against one sentence, with matching negation state."""
    if _has_negation(evidence) != _has_negation(sentence):
        return False
    evidence_words = _latin_words(evidence)
    matched_something = False
    if len(evidence_words) >= MIN_EVIDENCE_LATIN_WORDS:
        sentence_words = set(_latin_words(sentence))
        covered = sum(1 for word in evidence_words if word in sentence_words) / len(evidence_words)
        if covered < GROUNDING_COVERAGE_THRESHOLD:
            return False
        matched_something = True
    evidence_cjk = _cjk_chars(evidence)
    if evidence_cjk:
        sentence_cjk = _cjk_chars(sentence)
        if len(evidence_cjk) < GROUNDING_NGRAM:
            if evidence_cjk not in sentence_cjk:
                return False
        elif _ngram_coverage(evidence_cjk, sentence_cjk) < GROUNDING_COVERAGE_THRESHOLD:
            return False
        matched_something = True
    return matched_something


def _sentences(text: str) -> list[str]:
    return [segment.strip() for segment in SENTENCE_SPLIT_PATTERN.split(text) if segment.strip()]


def _request_sentences(texts: Sequence[str]) -> list[str]:
    return [sentence for text in texts for sentence in _sentences(text) if EXPLICIT_REQUEST_PATTERN.search(sentence)]


def _correction_sentences(texts: Sequence[str]) -> list[str]:
    return [sentence for text in texts for sentence in _sentences(text) if _is_correction_sentence(sentence)]


def _is_correction_sentence(sentence: str) -> bool:
    if CORRECTION_PATTERN.search(sentence):
        return True
    if not WEAK_CORRECTION_PATTERN.search(sentence):
        return False
    return bool(BACK_REFERENCE_PATTERN.search(sentence)) or _has_negation(sentence)


def _marked_sentence_matches(candidate: CandidateMemory, sentence: str) -> bool:
    """The marked sentence must carry the candidate's quoted evidence, not just any topic."""
    probe = _normalize_for_grounding(candidate.evidence)
    normalized_sentence = _normalize_for_grounding(sentence)
    if not probe or not normalized_sentence:
        return False
    if probe in normalized_sentence or normalized_sentence in probe:
        return True
    return (
        _ngram_coverage(probe, normalized_sentence) >= REQUEST_OVERLAP_THRESHOLD
        or _ngram_coverage(normalized_sentence, probe) >= REQUEST_OVERLAP_THRESHOLD
    )



def _has_negation(value: str) -> bool:
    lowered = value.lower()
    return any(token in lowered for token in NEGATION_TOKENS)


def _strip_negation(value: str) -> str:
    stripped = value.lower()
    for token, replacement in NEGATION_MAP:
        stripped = stripped.replace(token, replacement)
    return stripped


def _stem_latin(value: str) -> str:
    """Fold simple plurals and third-person -s so "likes cats" and "like cats" compare equal."""
    return LATIN_S_PATTERN.sub(r"\1", LATIN_ES_PATTERN.sub(r"\1", value))


# ponytail: bounded negation matching; use a semantic classifier if free-form contradictions must be resolved.
# Negated phrasing -> affirmative phrasing. Longer tokens come first so that "不喜欢" is rewritten as a
# unit before any shorter token could split it. A bare "不" is intentionally absent: it sits inside too
# many ordinary words ("不确定", "不错").
NEGATION_MAP: tuple[tuple[str, str], ...] = (
    ("再也不", ""),
    ("不喜欢", "喜欢"),
    ("不需要", "需要"),
    ("不愿意", "愿意"),
    ("不希望", "希望"),
    ("不打算", "打算"),
    ("不习惯", "习惯"),
    ("不想", "想"),
    ("不是", "是"),
    ("没有", "有"),
    ("不再", ""),
    ("并非", ""),
    ("从不", ""),
    ("从未", ""),
    ("不爱", "爱"),
    ("不会", "会"),
    ("不能", "能"),
    ("不吃", "吃"),
    ("不敢", "敢"),
    ("没", ""),
    ("no longer ", ""),
    ("does not ", ""),
    ("do not ", ""),
    ("doesn't ", ""),
    ("don't ", ""),
    ("is not ", "is "),
    ("isn't ", "is "),
    ("never ", ""),
    ("stopped ", ""),
    ("not ", ""),
)
NEGATION_TOKENS = tuple(token for token, _ in NEGATION_MAP)


def _merged_unique(existing: Iterable[str], new_values: Iterable[str]) -> list[str]:
    seen: list[str] = []
    for item in [*existing, *new_values]:
        if item and item not in seen:
            seen.append(item)
    return seen
