from __future__ import annotations

import logging
from collections import Counter
from copy import deepcopy
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable, Iterable

from .config import Settings
from .documents import (
    ensure_entries_file,
    list_json_files,
    load_entries,
    load_json_file,
    read_optional_text,
    write_json_file,
)
from .letter_plan import LetterPlan
from .memory_policy import (
    ACTIVE_ARC_LOOKBACK_DAYS,
    ACTIVE_ARC_MIN_CONFIDENCE,
    CHARACTER_ARC_CONSECUTIVE_DAYS,
    DONE_THREAD_RETENTION_DAYS,
    EXPLICIT_MEMORY_PHRASES,
    MAX_ACTIVE_ARCS,
    MAX_OPEN_TIMELINE_THREADS,
    NEW_MEMORY_LIMITS,
    RELATIONSHIP_MIN_CONFIDENCE,
    REQUIRED_USER_DATES,
    TIMELINE_ADVANCE_MIN_GAP_DAYS,
    TIMELINE_ITEMS_PER_LETTER,
    USER_PROFILE_LOOKBACK_DAYS,
    USER_PROFILE_MIN_CONFIDENCE,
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


def bootstrap_session_memory(settings: Settings) -> None:
    ensure_entries_file(settings.documents.user_profile)
    ensure_entries_file(settings.documents.relationship_memory)
    ensure_entries_file(settings.documents.active_arc)
    ensure_entries_file(settings.documents.conflict_notes)
    if not settings.documents.world_timeline.exists():
        write_json_file(settings.documents.world_timeline, {"threads": [], "cast": []})
    settings.documents.user_episode_dir.mkdir(parents=True, exist_ok=True)
    settings.documents.character_episode_dir.mkdir(parents=True, exist_ok=True)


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

    def write_user_side(
        self,
        *,
        stage1_result: Stage1Result,
        batch_id: str,
        now: datetime,
        source_message_dates: dict[str, str],
    ) -> None:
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
        self._commit_episode(
            directory=self.settings.documents.user_episode_dir,
            batch_id=batch_id,
            now=now,
            episode=stage1_result.user_digest.to_dict(),
            metadata={"memory_observations": observations},
            source_message_ids=list(source_message_dates),
            source_dates=list(dict.fromkeys(value for value in source_message_dates.values() if value)),
            prepare_updates=lambda: self._user_memory_updates(candidates, observations=observations, now=now),
        )

    def write_character_side(
        self, *, stage2_result: Stage2Result, batch_id: str, now: datetime, letter_plan: LetterPlan = LetterPlan(),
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

    def _user_memory_updates(self, candidates: list[CandidateMemory], *, observations: list[dict], now: datetime) -> dict:
        memory = {
            name: load_entries(getattr(self.settings.documents, name))
            for name in (*NEW_MEMORY_LIMITS, "conflict_notes")
        }
        before = deepcopy(memory)
        added = Counter()
        for candidate in candidates:
            limit = NEW_MEMORY_LIMITS.get(candidate.type)
            if limit is None:
                continue
            quota = (candidate.source_message_id, candidate.type)
            if self._promote_candidate(
                memory, candidate, observations=observations, now=now, allow_new=added[quota] < limit,
            ):
                added[quota] += 1
        return {name: entries for name, entries in memory.items() if entries != before[name]}

    def _promote_candidate(
        self,
        memory: dict[str, list[dict]],
        candidate: CandidateMemory,
        *,
        observations: list[dict],
        now: datetime,
        allow_new: bool,
    ) -> bool:
        conflicts_with_existing = any(
            self._is_conflict(entry["content"], candidate.content)
            for entry in memory[candidate.type]
        )
        if candidate.type == "user_profile":
            if candidate.confidence < USER_PROFILE_MIN_CONFIDENCE or candidate.durability != "stable":
                return False
            explicit = any(phrase in candidate.evidence.casefold() for phrase in EXPLICIT_MEMORY_PHRASES)
            if not explicit and not conflicts_with_existing and self._count_user_observations(
                candidate, observations=observations, days=USER_PROFILE_LOOKBACK_DAYS, now=now,
            ) < REQUIRED_USER_DATES:
                return False
        elif candidate.type == "relationship_memory":
            if candidate.confidence < RELATIONSHIP_MIN_CONFIDENCE or candidate.durability == "transient":
                return False
        elif candidate.type == "active_arc":
            if candidate.confidence < ACTIVE_ARC_MIN_CONFIDENCE or candidate.durability == "transient":
                return False
            if not conflicts_with_existing and not any(
                self._same_memory(item["content"], candidate.content) for item in memory["active_arc"]
            ):
                if self._count_user_observations(
                    candidate, observations=observations, days=ACTIVE_ARC_LOOKBACK_DAYS, now=now,
                ) < REQUIRED_USER_DATES:
                    return False
                allow_new = allow_new and len(memory["active_arc"]) < MAX_ACTIVE_ARCS
        return self._upsert_memory_entry(memory, candidate=candidate, now=now, allow_new=allow_new)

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

    def _upsert_memory_entry(
        self,
        memory: dict[str, list[dict]],
        *,
        candidate: CandidateMemory,
        now: datetime,
        allow_new: bool,
    ) -> bool:
        entries = [ManagedMemoryEntry.from_dict(item) for item in memory[candidate.type]]
        source_message_ids = [candidate.source_message_id]
        source_dates = [candidate.source_date] if candidate.source_date else []
        for entry in entries:
            if self._same_memory(entry.content, candidate.content):
                entry.source_message_ids = _merged_unique(entry.source_message_ids, source_message_ids)
                entry.source_dates = _merged_unique(entry.source_dates, source_dates)
                entry.evidence = _merged_unique(entry.evidence, [candidate.evidence])
                entry.updated_at = now.isoformat()
                memory[candidate.type] = [item.to_dict() for item in entries]
                return False
            if self._is_conflict(entry.content, candidate.content):
                resolved = self._append_conflict(memory, entry=entry, candidate=candidate, now=now)
                if resolved:
                    entry.content = candidate.content
                    entry.source_message_ids = _merged_unique(entry.source_message_ids, source_message_ids)
                    entry.source_dates = _merged_unique(entry.source_dates, source_dates)
                    entry.evidence = _merged_unique(entry.evidence, [candidate.evidence])
                    entry.updated_at = now.isoformat()
                    memory[candidate.type] = [item.to_dict() for item in entries]
                return False
        if not allow_new:
            return False
        entries.append(
            ManagedMemoryEntry(
                key=hash_text(f"{candidate.type}:{candidate.content}", prefix=f"{candidate.type}-"),
                content=candidate.content,
                memory_type=candidate.type,
                confidence=candidate.confidence,
                durability=candidate.durability,
                evidence=[candidate.evidence],
                source_dates=source_dates,
                source_message_ids=source_message_ids,
                created_at=now.isoformat(),
                updated_at=now.isoformat(),
                why_it_matters=candidate.why_it_matters,
            )
        )
        memory[candidate.type] = [item.to_dict() for item in entries]
        return True

    def _character_memory_updates(self, stage2_result: Stage2Result, *, batch_id: str, now: datetime) -> dict:
        before = load_entries(self.settings.documents.active_arc)
        entries = [ManagedMemoryEntry.from_dict(item) for item in before]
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
        matching_index = next(
            (index for index, item in enumerate(entries) if content and self._same_memory(item.content, content)),
            None,
        )
        if suggestion.action == "archive":
            if matching_index is not None:
                entries.pop(matching_index)
            return
        if suggestion.action == "keep":
            if matching_index is not None:
                entry = entries[matching_index]
                entry.source_message_ids = _merged_unique(entry.source_message_ids, [batch_id])
                entry.source_dates = _merged_unique(entry.source_dates, [now.date().isoformat()])
                entry.updated_at = now.isoformat()
            return

        if suggestion.action != "update" or not content:
            return

        if matching_index is not None:
            entry = entries[matching_index]
            entry.content = content
            entry.source_message_ids = _merged_unique(entry.source_message_ids, [batch_id])
            entry.source_dates = _merged_unique(entry.source_dates, [now.date().isoformat()])
            entry.evidence = _merged_unique(entry.evidence, ["stage2 active arc suggestion"])
            entry.updated_at = now.isoformat()
        else:
            observed_dates = {now.date()}
            for episode in self._recent_episode_entries(
                self.settings.documents.character_episode_dir, days=CHARACTER_ARC_CONSECUTIVE_DAYS, now=now,
            ):
                suggestion = episode["active_arc_suggestion"]
                if suggestion["action"] == "update" and self._same_memory(suggestion["content"], content):
                    observed_dates.add(datetime.fromisoformat(episode["created_at"]).date())
            if not all(
                now.date() - timedelta(days=offset) in observed_dates
                for offset in range(CHARACTER_ARC_CONSECUTIVE_DAYS)
            ):
                return
            entries.append(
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
        entries[:] = sorted(entries, key=lambda item: datetime.fromisoformat(item.updated_at), reverse=True)[:MAX_ACTIVE_ARCS]

    def _append_conflict(
        self,
        memory: dict[str, list[dict]],
        *,
        entry: ManagedMemoryEntry,
        candidate: CandidateMemory,
        now: datetime,
    ) -> bool:
        notes = [ConflictNote.from_dict(item) for item in memory["conflict_notes"]]
        source_message_ids = [candidate.source_message_id]
        key = hash_text(f"{entry.content}:{candidate.content}", prefix="conflict-")
        occurrence_date = candidate.source_date
        existing_note = next((note for note in notes if note.key == key), None)
        if existing_note is None:
            notes.append(
                ConflictNote(
                    key=key,
                    memory_type=entry.memory_type,
                    existing_content=entry.content,
                    new_content=candidate.content,
                    reason="Detected negation-style conflict between existing and new long-term memory.",
                    source_date=candidate.source_date,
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

    def _same_memory(self, left: str, right: str) -> bool:
        if self._is_conflict(left, right):
            return False
        normalized_left = _normalize_memory(left)
        normalized_right = _normalize_memory(right)
        if normalized_left == normalized_right:
            return True
        if len(normalized_left) >= 8 and normalized_left in normalized_right:
            return True
        if len(normalized_right) >= 8 and normalized_right in normalized_left:
            return True
        return False

    def _is_conflict(self, existing_content: str, new_content: str) -> bool:
        existing_norm = _normalize_memory(_strip_negation(existing_content))
        new_norm = _normalize_memory(_strip_negation(new_content))
        return existing_norm == new_norm and _has_negation(existing_content) != _has_negation(new_content)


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


def _has_negation(value: str) -> bool:
    return any(token in value for token in NEGATION_TOKENS)


def _strip_negation(value: str) -> str:
    stripped = value
    for token, affirmative in NEGATION_REPLACEMENTS:
        stripped = stripped.replace(token, affirmative)
    return stripped


# ponytail: bounded Chinese negation matching; use a semantic classifier if free-form contradictions must be resolved.
NEGATION_REPLACEMENTS = (
    ("不喜欢", "喜欢"), ("不需要", "需要"), ("不愿意", "愿意"), ("不是", "是"),
    ("不再", ""), ("不想", "想"), ("并非", ""), ("没有", "有"), ("从不", ""), ("没", ""),
)
NEGATION_TOKENS = tuple(token for token, _ in NEGATION_REPLACEMENTS)


def _merged_unique(existing: Iterable[str], new_values: Iterable[str]) -> list[str]:
    seen: list[str] = []
    for item in [*existing, *new_values]:
        if item and item not in seen:
            seen.append(item)
    return seen
