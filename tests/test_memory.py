from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime
from unittest.mock import patch
from pathlib import Path
from zoneinfo import ZoneInfo

from dropline.documents import load_entries, load_json_file, write_json_file
from dropline.letter_plan import LetterPlan
from dropline.memory import MemoryManager
from dropline.models import (
    ActiveArcUpdateSuggestion,
    CandidateMemory,
    CastUpdate,
    CharacterEpisode,
    ModelValidationError,
    Stage1Result,
    Stage2Result,
    TimelineAdvance,
    TimelineNewThread,
    TimelineUpdateSuggestion,
    UserDigest,
)

from tests.helpers import create_test_repo, load_test_settings


def _texts_for(stage1: Stage1Result) -> dict[str, str]:
    """Pretend each letter consisted of exactly the evidence quoted from it."""
    texts: dict[str, list[str]] = {}
    for candidate in stage1.candidate_memories:
        texts.setdefault(candidate.source_message_id, []).append(candidate.evidence)
    return {message_id: "\n".join(quotes) for message_id, quotes in texts.items()}


def _active_contents(entries: list[dict]) -> list[str]:
    return [item["content"] for item in entries if item.get("status", "active") == "active"]


class MemoryManagerTests(unittest.TestCase):
    def _stage2_with_arc_suggestion(self, *, action: str, content: str) -> Stage2Result:
        return Stage2Result(
            subject="今夜先缓一缓",
            body="我会记得这件还在推进的事。",
            character_episode=CharacterEpisode(
                summary="继续留意用户正在推进的事。",
                continuity_value="保持后续连贯。",
            ),
            active_arc_update_suggestion=ActiveArcUpdateSuggestion(action=action, content=content),
            scene_card=None,
        )

    def test_user_profile_write_is_idempotent_for_same_batch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)
            now = datetime(2026, 3, 31, 22, 0, tzinfo=ZoneInfo("America/Los_Angeles"))
            stage1 = Stage1Result(
                user_digest=UserDigest(main_event="你说自己在准备长期考试。", state="认真", possible_needs=["回应"]),
                candidate_memories=[
                    CandidateMemory(
                        content="用户长期目标是准备重要考试",
                        type="user_profile",
                        confidence=0.95,
                        durability="stable",
                        source_message_id='<msg-1@example.com>',
                        evidence="记住，我最近一直在准备这场考试。",
                        why_it_matters="会影响后续安慰和建议方式。",
                        source_date="2026-03-31",
                    )
                ],
                emotional_priority="advice",
                open_loops=[],
            )

            manager.write_user_side(
                stage1_result=stage1,
                inbound_texts=_texts_for(stage1),
                batch_id="batch-1",
                now=now,
                source_message_dates={'<msg-1@example.com>': '2026-03-31'},
            )
            manager.write_user_side(
                stage1_result=stage1,
                inbound_texts=_texts_for(stage1),
                batch_id="batch-1",
                now=now,
                source_message_dates={'<msg-1@example.com>': '2026-03-31'},
            )

            profile_entries = load_entries(settings.documents.user_profile)
            episode_entries = load_json_file(settings.documents.user_episode_dir / "2026-03-31.json", default=[])
            self.assertEqual(len(profile_entries), 1)
            self.assertEqual(len(episode_entries), 1)
            self.assertEqual(
                episode_entries[0]["episode"],
                {
                    "main_event": "你说自己在准备长期考试。",
                    "state": "认真",
                    "possible_needs": ["回应"],
                },
            )
            self.assertIn("memory_observations", episode_entries[0])

    def test_active_arc_requires_repeat_observation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)

            first = Stage1Result(
                user_digest=UserDigest(main_event="课业很忙。", state="疲惫", possible_needs=["陪伴"]),
                candidate_memories=[
                    CandidateMemory(
                        content="用户最近持续被课业压着走",
                        type="active_arc",
                        confidence=0.9,
                        durability="short",
                        source_message_id='<msg-1@example.com>',
                        evidence="这周作业一直很多。",
                        why_it_matters="未来几天可能还会继续提到。",
                        source_date="2026-03-31",
                    )
                ],
                emotional_priority="comfort",
                open_loops=[],
            )
            second = Stage1Result(
                user_digest=UserDigest(main_event="课业仍然很忙。", state="疲惫", possible_needs=["陪伴"]),
                candidate_memories=[
                    CandidateMemory(
                        content="用户最近持续被课业压着走",
                        type="active_arc",
                        confidence=0.92,
                        durability="short",
                        source_message_id='<msg-2@example.com>',
                        evidence="今天还是被作业压着。",
                        why_it_matters="未来几天可能还会继续提到。",
                        source_date="2026-04-01",
                    )
                ],
                emotional_priority="comfort",
                open_loops=[],
            )

            manager.write_user_side(
                stage1_result=first,
                inbound_texts=_texts_for(first),
                batch_id="batch-1",
                now=datetime(2026, 3, 31, 22, 0, tzinfo=ZoneInfo("America/Los_Angeles")),
                source_message_dates={'<msg-1@example.com>': '2026-03-31'},
            )
            entries_after_first = load_entries(settings.documents.active_arc)
            self.assertEqual(len(entries_after_first), 0)

            manager.write_user_side(
                stage1_result=second,
                inbound_texts=_texts_for(second),
                batch_id="batch-2",
                now=datetime(2026, 4, 1, 22, 0, tzinfo=ZoneInfo("America/Los_Angeles")),
                source_message_dates={'<msg-2@example.com>': '2026-04-01'},
            )
            entries_after_second = load_entries(settings.documents.active_arc)
            self.assertEqual(len(entries_after_second), 1)

    def test_active_arc_update_replaces_content_and_merges_sources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)
            write_json_file(
                settings.documents.active_arc,
                [
                    {
                        "key": "active-exam",
                        "content": "用户仍在准备考试",
                        "memory_type": "active_arc",
                        "confidence": 0.75,
                        "durability": "short",
                        "evidence": ["initial evidence"],
                        "source_dates": ["2026-03-31"],
                        "source_message_ids": ["batch-old"],
                        "created_at": "2026-03-31T22:00:00-07:00",
                        "updated_at": "2026-03-31T22:00:00-07:00",
                        "why_it_matters": "持续主线。",
                    }
                ],
            )
            now = datetime(2026, 4, 1, 22, 0, tzinfo=ZoneInfo("America/Los_Angeles"))

            manager.write_character_side(
                stage2_result=self._stage2_with_arc_suggestion(
                    action="update",
                    content="用户仍在准备考试，需要把复习节奏拆小",
                ),
                batch_id="batch-new",
                now=now,
            )

            entries = load_entries(settings.documents.active_arc)
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["key"], "active-exam")
            self.assertEqual(entries[0]["content"], "用户仍在准备考试，需要把复习节奏拆小")
            self.assertEqual(entries[0]["source_message_ids"], ["batch-old", "batch-new"])
            self.assertEqual(entries[0]["source_dates"], ["2026-03-31", "2026-04-01"])
            self.assertEqual(entries[0]["evidence"], ["initial evidence", "stage2 active arc suggestion"])
            self.assertEqual(entries[0]["updated_at"], now.isoformat())

    def test_active_arc_keep_only_touches_matching_entry_and_merges_sources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)
            write_json_file(
                settings.documents.active_arc,
                [
                    {
                        "key": "active-exam",
                        "content": "用户仍在准备考试",
                        "memory_type": "active_arc",
                        "confidence": 0.75,
                        "durability": "short",
                        "evidence": ["initial evidence"],
                        "source_dates": ["2026-03-31"],
                        "source_message_ids": ["batch-old"],
                        "created_at": "2026-03-31T22:00:00-07:00",
                        "updated_at": "2026-03-31T22:00:00-07:00",
                        "why_it_matters": "持续主线。",
                    }
                ],
            )
            now = datetime(2026, 4, 1, 22, 0, tzinfo=ZoneInfo("America/Los_Angeles"))

            manager.write_character_side(
                stage2_result=self._stage2_with_arc_suggestion(action="keep", content="用户仍在准备考试"),
                batch_id="batch-new",
                now=now,
            )

            entries = load_entries(settings.documents.active_arc)
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["content"], "用户仍在准备考试")
            self.assertEqual(entries[0]["source_message_ids"], ["batch-old", "batch-new"])
            self.assertEqual(entries[0]["source_dates"], ["2026-03-31", "2026-04-01"])
            self.assertEqual(entries[0]["evidence"], ["initial evidence"])
            self.assertEqual(entries[0]["updated_at"], now.isoformat())

    def test_last_letter_kind_reads_last_entry_of_latest_episode_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            manager = MemoryManager(load_test_settings(root))
            self.assertIsNone(manager.last_letter_kind())

            def write(batch_id: str, day: int, plan: LetterPlan) -> str | None:
                manager.write_character_side(
                    stage2_result=self._stage2_with_arc_suggestion(action="none", content=""), batch_id=batch_id,
                    now=datetime(2026, 4, day, 22, 0, tzinfo=ZoneInfo("America/Los_Angeles")), letter_plan=plan,
                )
                return manager.last_letter_kind()

            self.assertEqual(write("batch-1", 1, LetterPlan("cast_letter", "甘雨")), "cast_letter")
            self.assertEqual(write("batch-2", 2, LetterPlan("note")), "note")
            self.assertEqual(write("batch-3", 2, LetterPlan("cast_letter", "凝光")), "cast_letter")

    def test_active_arc_archive_removes_match_and_none_does_not_change_entries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)
            original_entry = {
                "key": "active-exam",
                "content": "用户仍在准备考试",
                "memory_type": "active_arc",
                "confidence": 0.75,
                "durability": "short",
                "evidence": ["initial evidence"],
                "source_dates": ["2026-03-31"],
                "source_message_ids": ["batch-old"],
                "created_at": "2026-03-31T22:00:00-07:00",
                "updated_at": "2026-03-31T22:00:00-07:00",
                "why_it_matters": "持续主线。",
            }
            write_json_file(settings.documents.active_arc, [original_entry])

            manager.write_character_side(
                stage2_result=self._stage2_with_arc_suggestion(action="none", content=""),
                batch_id="batch-none",
                now=datetime(2026, 4, 1, 22, 0, tzinfo=ZoneInfo("America/Los_Angeles")),
            )
            entries_after_none = load_entries(settings.documents.active_arc)
            self.assertEqual(entries_after_none, [original_entry])

            manager.write_character_side(
                stage2_result=self._stage2_with_arc_suggestion(action="archive", content="用户仍在准备考试"),
                batch_id="batch-archive",
                now=datetime(2026, 4, 2, 22, 0, tzinfo=ZoneInfo("America/Los_Angeles")),
            )
            entries_after_archive = load_entries(settings.documents.active_arc)
            self.assertEqual(entries_after_archive, [])

    def test_active_arc_trim_uses_actual_chronological_order_across_dst(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)

            # "2026-11-01T01:30:00-07:00" (08:30 UTC) is lexically larger than
            # "2026-11-01T01:15:00-08:00" (09:15 UTC) but is actually the earlier instant
            # (US DST fall-back repeats the 1am hour). arc-z (09:05 UTC) is actually more
            # recent than arc-y (08:30 UTC) despite sorting lower as a plain string.
            write_json_file(
                settings.documents.active_arc,
                [
                    {
                        "key": "arc-x",
                        "content": "用户在推进考试复习(X)",
                        "memory_type": "active_arc",
                        "confidence": 0.8,
                        "durability": "short",
                        "evidence": ["evidence-x"],
                        "source_dates": ["2026-11-01"],
                        "source_message_ids": ["batch-x"],
                        "created_at": "2026-11-01T01:15:00-08:00",
                        "updated_at": "2026-11-01T01:15:00-08:00",
                        "why_it_matters": "",
                    },
                    {
                        "key": "arc-y",
                        "content": "用户在推进考试复习(Y)",
                        "memory_type": "active_arc",
                        "confidence": 0.8,
                        "durability": "short",
                        "evidence": ["evidence-y"],
                        "source_dates": ["2026-11-01"],
                        "source_message_ids": ["batch-y"],
                        "created_at": "2026-11-01T01:30:00-07:00",
                        "updated_at": "2026-11-01T01:30:00-07:00",
                        "why_it_matters": "",
                    },
                    {
                        "key": "arc-z",
                        "content": "用户在推进考试复习(Z)",
                        "memory_type": "active_arc",
                        "confidence": 0.8,
                        "durability": "short",
                        "evidence": ["evidence-z"],
                        "source_dates": ["2026-11-01"],
                        "source_message_ids": ["batch-z"],
                        "created_at": "2026-11-01T01:05:00-08:00",
                        "updated_at": "2026-11-01T01:05:00-08:00",
                        "why_it_matters": "",
                    },
                ],
            )

            manager.write_character_side(
                stage2_result=self._stage2_with_arc_suggestion(action="update", content="用户开始新的连续主线(NEW)"),
                batch_id="batch-previous-day",
                now=datetime(2026, 11, 1, 12, 0, tzinfo=ZoneInfo("UTC")),
            )

            manager.write_character_side(
                stage2_result=self._stage2_with_arc_suggestion(
                    action="update",
                    content="用户开始新的连续主线(NEW)",
                ),
                batch_id="batch-new",
                now=datetime(2026, 11, 2, 12, 0, tzinfo=ZoneInfo("UTC")),
            )

            entries = load_entries(settings.documents.active_arc)
            keys = {item["key"] for item in entries}
            self.assertEqual(len(entries), 2)
            # arc-x (09:15 UTC) is the actual second-most-recent entry and must survive;
            # arc-y (08:30 UTC) is actually the oldest of the three and must be evicted,
            # even though its timestamp string sorts highest lexically.
            self.assertIn("arc-x", keys)
            self.assertNotIn("arc-y", keys)

    def test_conflict_detection_does_not_treat_broad_bu_as_negation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)
            now = datetime(2026, 3, 31, 22, 0, tzinfo=ZoneInfo("America/Los_Angeles"))
            existing = Stage1Result(
                user_digest=UserDigest(main_event="用户提到计划。", state="平稳", possible_needs=[]),
                candidate_memories=[
                    CandidateMemory(
                        content="用户最近状态确定",
                        type="user_profile",
                        confidence=0.95,
                        durability="stable",
                        source_message_id='<msg-old@example.com>',
                        evidence="记住，我最近状态确定。",
                        why_it_matters="后续可参考计划稳定性。",
                        source_date="2026-03-31",
                    )
                ],
                emotional_priority="comfort",
                open_loops=[],
            )
            new_observation = Stage1Result(
                user_digest=UserDigest(main_event="用户补充计划细节。", state="平稳", possible_needs=[]),
                candidate_memories=[
                    CandidateMemory(
                        content="用户最近状态不确定",
                        type="user_profile",
                        confidence=0.95,
                        durability="stable",
                        source_message_id='<msg-new@example.com>',
                        evidence="记住，最近状态不确定。",
                        why_it_matters="后续可参考计划稳定性。",
                        source_date="2026-04-01",
                    )
                ],
                emotional_priority="comfort",
                open_loops=[],
            )

            manager.write_user_side(
                stage1_result=existing,
                inbound_texts=_texts_for(existing),
                batch_id="batch-old",
                now=now,
                source_message_dates={'<msg-old@example.com>': '2026-03-31'},
            )
            manager.write_user_side(
                stage1_result=new_observation,
                inbound_texts=_texts_for(new_observation),
                batch_id="batch-new",
                now=now,
                source_message_dates={'<msg-new@example.com>': '2026-04-01'},
            )

            profile_entries = load_entries(settings.documents.user_profile)
            conflict_entries = load_entries(settings.documents.conflict_notes)
            self.assertEqual([item["content"] for item in profile_entries], ["用户最近状态确定", "用户最近状态不确定"])
            self.assertEqual(conflict_entries, [])

    def test_conflict_detection_still_blocks_clear_negation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)
            now = datetime(2026, 3, 31, 22, 0, tzinfo=ZoneInfo("America/Los_Angeles"))
            existing = Stage1Result(
                user_digest=UserDigest(main_event="用户提到夜跑。", state="平稳", possible_needs=[]),
                candidate_memories=[
                    CandidateMemory(
                        content="用户喜欢夜跑",
                        type="user_profile",
                        confidence=0.95,
                        durability="stable",
                        source_message_id='<msg-old@example.com>',
                        evidence="记住，我喜欢夜跑。",
                        why_it_matters="后续可参考运动习惯。",
                        source_date="2026-03-31",
                    )
                ],
                emotional_priority="comfort",
                open_loops=[],
            )
            negated = Stage1Result(
                user_digest=UserDigest(main_event="用户更新夜跑偏好。", state="平稳", possible_needs=[]),
                candidate_memories=[
                    CandidateMemory(
                        content="用户不再喜欢夜跑",
                        type="user_profile",
                        confidence=0.95,
                        durability="stable",
                        source_message_id='<msg-new@example.com>',
                        evidence="记住，我不再喜欢夜跑。",
                        why_it_matters="后续可参考运动习惯。",
                        source_date="2026-04-01",
                    )
                ],
                emotional_priority="comfort",
                open_loops=[],
            )

            manager.write_user_side(
                stage1_result=existing,
                inbound_texts=_texts_for(existing),
                batch_id="batch-old",
                now=now,
                source_message_dates={'<msg-old@example.com>': '2026-03-31'},
            )
            manager.write_user_side(
                stage1_result=negated,
                inbound_texts=_texts_for(negated),
                batch_id="batch-new",
                now=now,
                source_message_dates={'<msg-new@example.com>': '2026-04-01'},
            )

            profile_entries = load_entries(settings.documents.user_profile)
            conflict_entries = load_entries(settings.documents.conflict_notes)
            self.assertEqual([item["content"] for item in profile_entries], ["用户喜欢夜跑"])
            self.assertEqual(len(conflict_entries), 1)
            self.assertEqual(conflict_entries[0]["existing_content"], "用户喜欢夜跑")
            self.assertEqual(conflict_entries[0]["new_content"], "用户不再喜欢夜跑")
            self.assertEqual(conflict_entries[0]["source_message_ids"], ["<msg-new@example.com>"])

    def _negated_night_run_stage1(self, source_date: str, *, source_message_id: str) -> Stage1Result:
        return Stage1Result(
            user_digest=UserDigest(main_event="用户更新夜跑偏好。", state="平稳", possible_needs=[]),
            candidate_memories=[
                CandidateMemory(
                    content="用户不再喜欢夜跑",
                    type="user_profile",
                    confidence=0.95,
                    durability="stable",
                    source_message_id=source_message_id,
                    evidence="记住，我不再喜欢夜跑。",
                    why_it_matters="后续可参考运动习惯。",
                    source_date=source_date,
                )
            ],
            emotional_priority="comfort",
            open_loops=[],
        )

    def test_conflict_note_same_day_repeat_does_not_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)
            now = datetime(2026, 3, 31, 22, 0, tzinfo=ZoneInfo("America/Los_Angeles"))
            existing = Stage1Result(
                user_digest=UserDigest(main_event="用户提到夜跑。", state="平稳", possible_needs=[]),
                candidate_memories=[
                    CandidateMemory(
                        content="用户喜欢夜跑",
                        type="user_profile",
                        confidence=0.95,
                        durability="stable",
                        source_message_id='<msg-old@example.com>',
                        evidence="记住，我喜欢夜跑。",
                        why_it_matters="后续可参考运动习惯。",
                        source_date="2026-03-31",
                    )
                ],
                emotional_priority="comfort",
                open_loops=[],
            )
            manager.write_user_side(
                stage1_result=existing,
                inbound_texts=_texts_for(existing),
                batch_id="batch-old",
                now=now,
                source_message_dates={'<msg-old@example.com>': '2026-03-31'},
            )

            # Fires the conflict once on 2026-04-01.
            manager.write_user_side(
                stage1_result=self._negated_night_run_stage1("2026-04-01", source_message_id='<msg-day1@example.com>'),
                inbound_texts=_texts_for(self._negated_night_run_stage1("2026-04-01", source_message_id='<msg-day1@example.com>')),
                batch_id="batch-day1",
                now=now,
                source_message_dates={'<msg-day1@example.com>': '2026-04-01'},
            )
            # Repeats on the SAME date -> must not count as a second distinct occurrence.
            manager.write_user_side(
                stage1_result=self._negated_night_run_stage1("2026-04-01", source_message_id='<msg-day1-dup@example.com>'),
                inbound_texts=_texts_for(self._negated_night_run_stage1("2026-04-01", source_message_id='<msg-day1-dup@example.com>')),
                batch_id="batch-day1-dup",
                now=now,
                source_message_dates={'<msg-day1-dup@example.com>': '2026-04-01'},
            )

            profile_entries = load_entries(settings.documents.user_profile)
            conflict_entries = load_entries(settings.documents.conflict_notes)
            self.assertEqual([item["content"] for item in profile_entries], ["用户喜欢夜跑"])
            self.assertEqual(len(conflict_entries), 1)
            self.assertEqual(conflict_entries[0]["occurrence_dates"], ["2026-04-01"])

    def test_conflict_note_overwrites_after_two_distinct_occurrence_dates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)
            now = datetime(2026, 3, 31, 22, 0, tzinfo=ZoneInfo("America/Los_Angeles"))
            existing = Stage1Result(
                user_digest=UserDigest(main_event="用户提到夜跑。", state="平稳", possible_needs=[]),
                candidate_memories=[
                    CandidateMemory(
                        content="用户喜欢夜跑",
                        type="user_profile",
                        confidence=0.95,
                        durability="stable",
                        source_message_id='<msg-old@example.com>',
                        evidence="记住，我喜欢夜跑。",
                        why_it_matters="后续可参考运动习惯。",
                        source_date="2026-03-31",
                    )
                ],
                emotional_priority="comfort",
                open_loops=[],
            )
            manager.write_user_side(
                stage1_result=existing,
                inbound_texts=_texts_for(existing),
                batch_id="batch-old",
                now=now,
                source_message_dates={'<msg-old@example.com>': '2026-03-31'},
            )

            manager.write_user_side(
                stage1_result=self._negated_night_run_stage1("2026-04-01", source_message_id='<msg-day1@example.com>'),
                inbound_texts=_texts_for(self._negated_night_run_stage1("2026-04-01", source_message_id='<msg-day1@example.com>')),
                batch_id="batch-day1",
                now=now,
                source_message_dates={'<msg-day1@example.com>': '2026-04-01'},
            )
            profile_after_day1 = load_entries(settings.documents.user_profile)
            self.assertEqual([item["content"] for item in profile_after_day1], ["用户喜欢夜跑"])

            # Second DISTINCT date -> the repeated-occurrence override path fires.
            manager.write_user_side(
                stage1_result=self._negated_night_run_stage1("2026-04-02", source_message_id='<msg-day2@example.com>'),
                inbound_texts=_texts_for(self._negated_night_run_stage1("2026-04-02", source_message_id='<msg-day2@example.com>')),
                batch_id="batch-day2",
                now=now,
                source_message_dates={'<msg-day2@example.com>': '2026-04-02'},
            )

            profile_after_override = load_entries(settings.documents.user_profile)
            conflict_entries_after_override = load_entries(settings.documents.conflict_notes)
            self.assertEqual(_active_contents(profile_after_override), ["用户不再喜欢夜跑"])
            self.assertEqual(conflict_entries_after_override, [])



class MemoryPolicyTests(unittest.TestCase):
    _stage2_with_arc_suggestion = MemoryManagerTests._stage2_with_arc_suggestion

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        create_test_repo(root)
        self.settings = load_test_settings(root)
        self.manager = MemoryManager(self.settings)

    def _candidate(self, content: str, message_id: str, *, kind: str = "user_profile", explicit: bool = True) -> CandidateMemory:
        return CandidateMemory(
            content=content, type=kind, confidence=0.95, durability="stable", source_message_id=message_id,
            evidence="Please remember this long-term fact." if explicit else "An observed fact.",
            source_date="1900-01-01",
        )

    def _write(self, candidates: list[CandidateMemory], sources: dict[str, str], *, batch: str, day: int = 3) -> None:
        self.manager.write_user_side(
            stage1_result=Stage1Result(UserDigest("Daily events", "calm", []), candidates, "calm", []),
            batch_id=batch, now=datetime(2026, 4, day, 12, tzinfo=ZoneInfo("UTC")),
            source_message_dates=sources,
            inbound_texts={
                source: "\n".join(item.evidence for item in candidates if item.source_message_id == source)
                for source in sources
            },
        )

    def test_repeat_evidence_uses_distinct_actual_message_dates(self) -> None:
        candidate = self._candidate("A stable preference", "one", explicit=False)
        self._write([candidate, candidate], {"one": "2026-04-01"}, batch="one")
        self._write([self._candidate(candidate.content, "two", explicit=False)], {"two": "2026-04-01"}, batch="two")
        self.assertEqual(load_entries(self.settings.documents.user_profile), [])
        self._write([self._candidate(candidate.content, "three", explicit=False)], {"three": "2026-04-02"}, batch="three")
        entries = load_entries(self.settings.documents.user_profile)
        self.assertEqual([item["content"] for item in entries], [candidate.content])
        self.assertEqual(entries[0]["source_dates"], ["2026-04-02"])

    def test_multiple_inbound_dates_in_one_batch_are_independent_evidence(self) -> None:
        self._write(
            [self._candidate("A stable preference", source, explicit=False) for source in ("one", "two")],
            {"one": "2026-04-01", "two": "2026-04-02"}, batch="combined",
        )
        self.assertEqual(len(load_entries(self.settings.documents.user_profile)), 1)

    def test_missing_dates_do_not_become_processing_date_evidence(self) -> None:
        for day in (1, 2):
            source = f"missing-{day}"
            self._write([self._candidate("A stable preference", source, explicit=False)], {source: ""}, batch=source, day=day)
        self.assertEqual(load_entries(self.settings.documents.user_profile), [])
        self._write([self._candidate("An explicit stable preference", "explicit")], {"explicit": ""}, batch="explicit")
        self.assertEqual(load_entries(self.settings.documents.user_profile)[0]["source_dates"], [])

    def test_unrelated_and_out_of_window_observations_do_not_promote(self) -> None:
        self._write([self._candidate("An old preference", "old", explicit=False)], {"old": "2025-01-01"}, batch="old")
        self._write([self._candidate("An old preference", "new", explicit=False)], {"new": "2026-04-02"}, batch="new")
        self.assertEqual(load_entries(self.settings.documents.user_profile), [])

    def test_source_id_must_belong_to_batch_before_any_write(self) -> None:
        before = self.settings.documents.user_profile.read_bytes()
        with self.assertRaises(ModelValidationError):
            self._write([self._candidate("A stable preference", "invented")], {"actual": "2026-04-01"}, batch="bad")
        self.assertEqual(self.settings.documents.user_profile.read_bytes(), before)
        self.assertEqual(list(self.settings.documents.user_episode_dir.iterdir()), [])

    def test_new_entry_limits_apply_per_message_and_type(self) -> None:
        candidates = []
        for source in ("one", "two"):
            candidates.extend(self._candidate(f"Preference {source} {index}", source) for index in range(3))
            candidates.extend(self._candidate(f"Agreement {source} {index}", source, kind="relationship_memory") for index in range(2))
        self._write(candidates, {"one": "2026-04-01", "two": "2026-04-02"}, batch="combined")
        profiles = load_entries(self.settings.documents.user_profile)
        relationships = load_entries(self.settings.documents.relationship_memory)
        self.assertEqual(len(profiles), 4)
        self.assertEqual(len(relationships), 2)
        for source in ("one", "two"):
            self.assertEqual(sum(item["source_message_ids"] == [source] for item in profiles), 2)
            self.assertEqual(sum(item["source_message_ids"] == [source] for item in relationships), 1)

    def test_updates_do_not_consume_new_entry_quota(self) -> None:
        self._write([self._candidate(f"Preference {index}", "old") for index in range(2)], {"old": "2026-04-01"}, batch="old")
        self._write([self._candidate(f"Preference {index}", "new") for index in range(5)], {"new": "2026-04-02"}, batch="new")
        profiles = load_entries(self.settings.documents.user_profile)
        self.assertEqual(len(profiles), 4)
        self.assertEqual(profiles[0]["source_message_ids"], ["old", "new"])
        self.assertEqual(profiles[1]["source_message_ids"], ["old", "new"])

    def test_active_arc_per_message_limit_and_total_limit(self) -> None:
        for day in (1, 2):
            self._write(
                [self._candidate(f"Study topic {index}", f"source-{day}", kind="active_arc") for index in range(3)],
                {f"source-{day}": f"2026-04-0{day}"}, batch=f"batch-{day}", day=day,
            )
        self.assertEqual(len(load_entries(self.settings.documents.active_arc)), 1)
        self._write(
            [self._candidate(f"Study topic {index}", "third", kind="active_arc") for index in range(3)],
            {"third": "2026-04-03"}, batch="third",
        )
        self.assertEqual(len(load_entries(self.settings.documents.active_arc)), 2)

    def test_partial_commit_replays_fixed_result_without_reopening_quota(self) -> None:
        candidates = [self._candidate(f"Preference {index}", "one") for index in range(3)]
        candidates += [self._candidate(f"Agreement {index}", "one", kind="relationship_memory") for index in range(2)]
        failed = False

        def interrupted_write(path, payload):
            nonlocal failed
            write_json_file(path, payload)
            if path == self.settings.documents.user_profile and not failed:
                failed = True
                raise OSError("interrupted after replacing one memory file")

        with patch("dropline.memory.write_json_file", side_effect=interrupted_write):
            with self.assertRaises(OSError):
                self._write(candidates, {"one": "2026-04-03"}, batch="retry")
        self._write(candidates, {"one": "2026-04-03"}, batch="retry")
        self._write(candidates, {"one": "2026-04-03"}, batch="retry")
        self.assertEqual(len(load_entries(self.settings.documents.user_profile)), 2)
        self.assertEqual(len(load_entries(self.settings.documents.relationship_memory)), 1)
        episodes = load_entries(self.settings.documents.user_episode_dir / "2026-04-03.json")
        self.assertEqual(len(episodes), 1)
        self.assertTrue(episodes[0]["memory_committed"])
        self.assertNotIn("memory_updates", episodes[0])

    def test_character_arc_requires_consecutive_days_not_duplicate_calls(self) -> None:
        stage2 = self._stage2_with_arc_suggestion(action="update", content="An ongoing character task")
        for day, batch in ((1, "first"), (1, "first"), (1, "same-day"), (3, "gap")):
            self.manager.write_character_side(stage2_result=stage2, batch_id=batch, now=datetime(2026, 4, day, tzinfo=ZoneInfo("UTC")))
            self.assertEqual(load_entries(self.settings.documents.active_arc), [])
        now = datetime(2026, 4, 4, tzinfo=ZoneInfo("UTC"))
        self.manager.write_character_side(stage2_result=stage2, batch_id="next", now=now)
        snapshot = self.settings.documents.active_arc.read_bytes()
        self.manager.write_character_side(stage2_result=stage2, batch_id="next", now=now)
        self.assertEqual(len(load_entries(self.settings.documents.active_arc)), 1)
        self.assertEqual(self.settings.documents.active_arc.read_bytes(), snapshot)

    def test_character_arc_resumes_after_episode_was_saved(self) -> None:
        stage2 = self._stage2_with_arc_suggestion(action="update", content="An ongoing character task")
        self.manager.write_character_side(stage2_result=stage2, batch_id="first", now=datetime(2026, 4, 1, tzinfo=ZoneInfo("UTC")))
        now = datetime(2026, 4, 2, tzinfo=ZoneInfo("UTC"))

        def interrupted_write(path, payload):
            if path == self.settings.documents.active_arc:
                raise OSError("interrupted before arc write")
            write_json_file(path, payload)

        with patch("dropline.memory.write_json_file", side_effect=interrupted_write):
            with self.assertRaises(OSError):
                self.manager.write_character_side(stage2_result=stage2, batch_id="second", now=now)
        self.manager.write_character_side(stage2_result=stage2, batch_id="second", now=now)
        self.assertEqual(len(load_entries(self.settings.documents.active_arc)), 1)

    def test_clear_negations_do_not_create_duplicate_facts(self) -> None:
        for positive, negative in (
            ("用户喜欢夜跑", "用户不喜欢夜跑"),
            ("用户需要休息", "用户不需要休息"),
            ("用户是学生", "用户不是学生"),
            ("喜欢每周晚上独自在公园夜跑", "不再喜欢每周晚上独自在公园夜跑"),
        ):
            with self.subTest(negative=negative):
                write_json_file(self.settings.documents.user_profile, [])
                write_json_file(self.settings.documents.conflict_notes, [])
                self._write([self._candidate(positive, "old")], {"old": "2026-04-01"}, batch=f"old-{positive}")
                self._write([self._candidate(negative, "new")], {"new": "2026-04-02"}, batch=f"new-{positive}")
                self.assertEqual([item["content"] for item in load_entries(self.settings.documents.user_profile)], [positive])
                self.assertEqual(len(load_entries(self.settings.documents.conflict_notes)), 1)

    def test_conflicts_without_explicit_remember_use_first_two_received_dates(self) -> None:
        for kind in ("user_profile", "active_arc"):
            with self.subTest(kind=kind):
                for day in (1, 2):
                    source = f"{kind}-old-{day}"
                    self._write(
                        [self._candidate("用户喜欢夜跑", source, kind=kind)],
                        {source: f"2026-04-0{day}"}, batch=source, day=day,
                    )
                path = getattr(self.settings.documents, kind)
                self.assertEqual([item["content"] for item in load_entries(path)], ["用户喜欢夜跑"])
                for day in (3, 4):
                    source = f"{kind}-new-{day}"
                    self._write(
                        [self._candidate("用户不喜欢夜跑", source, kind=kind, explicit=False)],
                        {source: f"2026-04-0{day}"}, batch=source, day=day,
                    )
                    if day == 3:
                        self.assertEqual([item["content"] for item in load_entries(path)], ["用户喜欢夜跑"])
                        self.assertEqual(load_entries(self.settings.documents.conflict_notes)[0]["occurrence_dates"], ["2026-04-03"])
                self.assertEqual(_active_contents(load_entries(path)), ["用户不喜欢夜跑"])
                self.assertEqual(load_entries(self.settings.documents.conflict_notes), [])

    def test_conflict_recovery_keeps_confirmed_override_and_actual_dates(self) -> None:
        self._write([self._candidate("用户喜欢夜跑", "old")], {"old": "2026-04-01"}, batch="old")
        self._write([self._candidate("用户不喜欢夜跑", "first")], {"first": "2026-04-02"}, batch="first")
        candidate = self._candidate("用户不喜欢夜跑", "second")

        def interrupted_write(path, payload):
            write_json_file(path, payload)
            if path == self.settings.documents.user_profile:
                raise OSError("interrupted between fact and conflict writes")

        with patch("dropline.memory.write_json_file", side_effect=interrupted_write):
            with self.assertRaises(OSError):
                self._write([candidate], {"second": "2026-04-03"}, batch="second")
        self._write([candidate], {"second": "2026-04-03"}, batch="second")
        self.assertEqual(_active_contents(load_entries(self.settings.documents.user_profile)), [candidate.content])
        self.assertEqual(load_entries(self.settings.documents.conflict_notes), [])


class WorldTimelineTests(unittest.TestCase):
    _stage2_with_arc_suggestion = MemoryManagerTests._stage2_with_arc_suggestion

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        create_test_repo(root)
        self.settings = load_test_settings(root)
        self.manager = MemoryManager(self.settings)

    def _write(self, day: int, *, batch: str = "", advances=(), completions=(), new_threads=(), cast_updates=()) -> None:
        stage2 = self._stage2_with_arc_suggestion(action="none", content="")
        stage2.timeline_update_suggestion = TimelineUpdateSuggestion(
            advances=[TimelineAdvance(*item) for item in advances],
            completions=list(completions),
            new_threads=[TimelineNewThread(*item) for item in new_threads],
            cast_updates=[CastUpdate(*item) for item in cast_updates],
        )
        self.manager.write_character_side(
            stage2_result=stage2, batch_id=batch or f"day-{day}", now=datetime(2026, 6, day, 12, tzinfo=ZoneInfo("UTC")),
        )

    def _timeline(self) -> dict:
        return load_json_file(self.settings.documents.world_timeline, default=None)

    def _open_ids(self) -> list[str]:
        return [item["id"] for item in self._timeline()["threads"] if item["status"] == "open"]

    def test_new_threads_stop_at_open_limit(self) -> None:
        self._write(1, new_threads=[("Road repair", "survey")])
        self._write(2, new_threads=[("归离原商道修缮", "实地复勘")])
        self._write(3, new_threads=[("Harbor audit", "ledger check")])
        self._write(4, new_threads=[("Fourth matter", "start")])
        self.assertEqual(self._open_ids(), ["2026-06-01-road-repair", "2026-06-02-thread-2", "2026-06-03-harbor-audit"])

    def test_one_letter_applies_at_most_one_item_per_kind(self) -> None:
        self.settings.documents.cast_pool.write_text("甘雨、凝光", encoding="utf-8")
        self._write(1, new_threads=[("Road repair", "survey"), ("Harbor audit", "ledger check")])
        self.assertEqual(self._open_ids(), ["2026-06-01-road-repair"])
        self._write(2, new_threads=[("Harbor audit", "ledger check")])
        self._write(5, advances=[("2026-06-01-road-repair", "paving"), ("2026-06-02-harbor-audit", "report")],
                    cast_updates=[("甘雨", "休假"), ("凝光", "出海")])
        threads = self._timeline()["threads"]
        self.assertEqual([item["stage"] for item in threads], ["paving", "ledger check"])
        self.assertEqual(self._timeline()["cast"], [{"name": "甘雨", "note": "休假", "since": "2026-06-05"}])

    def test_advance_and_completion_within_gap_are_ignored(self) -> None:
        self._write(1, new_threads=[("Road repair", "survey")])
        before = self.settings.documents.world_timeline.read_bytes()
        self._write(2, completions=["2026-06-01-road-repair"], advances=[("2026-06-01-road-repair", "paving")])
        self.assertEqual(self.settings.documents.world_timeline.read_bytes(), before)
        self._write(3, advances=[("2026-06-01-road-repair", "paving")])
        thread = self._timeline()["threads"][0]
        self.assertEqual((thread["stage"], thread["last_update"]), ("paving", "2026-06-03"))
        self.assertEqual(thread["history"], [{"date": "2026-06-01", "stage": "survey"}, {"date": "2026-06-03", "stage": "paving"}])

    def test_completion_frees_slot_for_new_thread_in_same_letter(self) -> None:
        for day, title in ((1, "Road repair"), (2, "Harbor audit"), (3, "Granary check")):
            self._write(day, new_threads=[(title, "start")])
        self._write(5, completions=["2026-06-01-road-repair"], new_threads=[("Lantern prep", "start")])
        self.assertEqual(self._timeline()["threads"][0]["status"], "done")
        self.assertEqual(self._open_ids(), ["2026-06-02-harbor-audit", "2026-06-03-granary-check", "2026-06-05-lantern-prep"])

    def test_done_threads_outside_retention_are_left_out_of_payload(self) -> None:
        def thread(thread_id: str, status: str, last_update: str) -> dict:
            return {"id": thread_id, "title": thread_id, "stage": "s", "status": status, "started": "2026-01-01",
                    "last_update": last_update, "history": []}

        write_json_file(self.settings.documents.world_timeline, {
            "threads": [thread("old", "done", "2026-03-02"), thread("edge", "done", "2026-03-03"),
                        thread("recent", "done", "2026-05-01"), thread("open", "open", "2026-01-01")],
            "cast": [],
        })
        view = self.manager.world_timeline_view(now=datetime(2026, 6, 1, tzinfo=ZoneInfo("UTC")))
        self.assertEqual([item["id"] for item in view["open_threads"]], ["open"])
        self.assertEqual(view["recent_done_threads"], [
            {"id": "edge", "title": "edge", "stage": "s", "last_update": "2026-03-03"},
            {"id": "recent", "title": "recent", "stage": "s", "last_update": "2026-05-01"},
        ])

    def test_fallback_thread_id_skips_existing_ids(self) -> None:
        self._write(1, new_threads=[("Road repair", "survey")])
        timeline = self._timeline()
        timeline["threads"][0]["id"] = "2026-06-01-thread-2"
        write_json_file(self.settings.documents.world_timeline, timeline)
        self._write(1, batch="second", new_threads=[("归离原商道修缮", "实地复勘")])
        self.assertEqual(self._open_ids(), ["2026-06-01-thread-2", "2026-06-01-thread-3"])

    def test_cast_update_requires_name_in_cast_documents(self) -> None:
        self.settings.documents.cast_pool.write_text("甘雨：月海亭秘书", encoding="utf-8")
        self._write(1, cast_updates=[("夜兰", "外出")])
        self.assertEqual(self._timeline()["cast"], [])
        self._write(2, cast_updates=[("甘雨", "休假")])
        self._write(3, cast_updates=[("甘雨", "回到月海亭")])
        self.assertEqual(self._timeline()["cast"], [{"name": "甘雨", "note": "回到月海亭", "since": "2026-06-03"}])

    def test_interrupted_timeline_commit_replays_without_repeating(self) -> None:
        def interrupted_write(path, payload):
            write_json_file(path, payload)
            if path == self.settings.documents.world_timeline:
                raise OSError("interrupted after timeline write")

        with patch("dropline.memory.write_json_file", side_effect=interrupted_write):
            with self.assertRaises(OSError):
                self._write(1, new_threads=[("Road repair", "survey")])
        self._write(1, new_threads=[("Road repair", "survey")])
        self._write(1, new_threads=[("Road repair", "survey")])
        self.assertEqual(self._open_ids(), ["2026-06-01-road-repair"])
        episodes = load_entries(self.settings.documents.character_episode_dir / "2026-06-01.json")
        self.assertTrue(episodes[0]["memory_committed"])

    def test_legacy_stage2_without_timeline_suggestion_commits_nothing(self) -> None:
        payload = self._stage2_with_arc_suggestion(action="none", content="").to_dict()
        del payload["timeline_update_suggestion"]
        stage2 = Stage2Result.from_dict(payload)
        self.assertIsNone(stage2.timeline_update_suggestion)
        before = self.settings.documents.world_timeline.read_bytes()
        self.manager.write_character_side(stage2_result=stage2, batch_id="legacy", now=datetime(2026, 6, 1, tzinfo=ZoneInfo("UTC")))
        self.assertEqual(self.settings.documents.world_timeline.read_bytes(), before)


class MemoryGroundingTests(unittest.TestCase):
    _stage2_with_arc_suggestion = MemoryManagerTests._stage2_with_arc_suggestion

    def _stage1_with(self, *candidates: CandidateMemory) -> Stage1Result:
        return Stage1Result(
            user_digest=UserDigest(main_event="来信。", state="平稳", possible_needs=[]),
            candidate_memories=list(candidates),
            emotional_priority="comfort",
            open_loops=[],
        )

    def _candidate(
        self,
        content: str,
        evidence: str,
        *,
        memory_type: str = "user_profile",
        confidence: float = 0.95,
        durability: str = "stable",
        source_date: str = "2026-03-31",
    ) -> CandidateMemory:
        return CandidateMemory(
            content=content,
            type=memory_type,
            confidence=confidence,
            durability=durability,
            evidence=evidence,
            source_message_id="<letter@example.com>",
            why_it_matters="",
            source_date=source_date,
        )

    def _write(self, manager: MemoryManager, stage1: Stage1Result, *, batch_id: str, date: str, texts: list[str]) -> None:
        message_id = f"<{batch_id}@example.com>"
        stage1 = replace(
            stage1, candidate_memories=[replace(item, source_message_id=message_id) for item in stage1.candidate_memories],
        )
        manager.write_user_side(
            stage1_result=stage1,
            batch_id=batch_id,
            now=datetime.fromisoformat(f"{date}T22:00:00-07:00"),
            source_message_dates={message_id: date},
            inbound_texts={message_id: "\n".join(texts)},
        )

    def test_candidate_whose_evidence_is_not_in_the_letter_is_not_promoted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)
            stage1 = self._stage1_with(self._candidate("用户讨厌自己的工作", "记住，用户表示长期不满意工作"))

            self._write(manager, stage1, batch_id="batch-1", date="2026-03-31", texts=["今天被加班气到了。"])

            self.assertEqual(load_entries(settings.documents.user_profile), [])
            episode = load_json_file(settings.documents.user_episode_dir / "2026-03-31.json", default=[])
            self.assertEqual(len(episode), 1)
            self.assertEqual(episode[0]["memory_observations"][0]["content"], "用户讨厌自己的工作")

    def test_explicit_request_in_the_letter_promotes_on_first_letter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)
            stage1 = self._stage1_with(self._candidate("用户对花生过敏", "我对花生过敏", confidence=0.8))

            self._write(manager, stage1, batch_id="batch-1", date="2026-03-31", texts=["记住，我对花生过敏，以后别推荐含花生的点心。"])

            self.assertEqual(_active_contents(load_entries(settings.documents.user_profile)), ["用户对花生过敏"])

    def test_explicit_correction_promotes_on_first_letter_without_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)
            stage1 = self._stage1_with(self._candidate("用户住在杭州", "我住在杭州"))

            self._write(manager, stage1, batch_id="batch-1", date="2026-03-31", texts=["我住在杭州。"])
            self.assertEqual(load_entries(settings.documents.user_profile), [])

            self._write(manager, stage1, batch_id="batch-2", date="2026-03-31", texts=["更正一下，我住在杭州。"])
            self.assertEqual(_active_contents(load_entries(settings.documents.user_profile)), ["用户住在杭州"])

    def test_long_term_wording_in_evidence_alone_does_not_promote(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)
            stage1 = self._stage1_with(self._candidate("用户长期在准备考试", "我长期在准备考试"))

            self._write(manager, stage1, batch_id="batch-1", date="2026-03-31", texts=["我长期在准备考试。"])

            self.assertEqual(load_entries(settings.documents.user_profile), [])

    def test_repeat_observation_must_come_from_distinct_mail_dates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)
            stage1 = self._stage1_with(self._candidate("用户容易疲劳", "我容易疲劳"))

            self._write(manager, stage1, batch_id="batch-1", date="2026-03-31", texts=["我容易疲劳。"])
            self._write(manager, stage1, batch_id="batch-2", date="2026-03-31", texts=["我容易疲劳。"])
            self.assertEqual(load_entries(settings.documents.user_profile), [])

            self._write(manager, stage1, batch_id="batch-3", date="2026-04-02", texts=["我容易疲劳。"])
            entries = load_entries(settings.documents.user_profile)
            self.assertEqual(_active_contents(entries), ["用户容易疲劳"])
            self.assertEqual(entries[0]["source_dates"], ["2026-04-02"])

    def test_per_letter_limit_keeps_the_two_most_confident_user_profile_entries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)
            stage1 = self._stage1_with(
                self._candidate("用户是左撇子", "我是左撇子", confidence=0.85),
                self._candidate("用户对花生过敏", "我对花生过敏", confidence=0.95),
                self._candidate("用户住在上海", "我住在上海", confidence=0.9),
            )

            self._write(
                manager,
                stage1,
                batch_id="batch-1",
                date="2026-03-31",
                texts=["记住，我对花生过敏。记住，我住在上海。记住，我是左撇子。"],
            )

            self.assertEqual(_active_contents(load_entries(settings.documents.user_profile)), ["用户对花生过敏", "用户住在上海"])

    def test_transient_wording_in_content_blocks_user_profile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)
            transient = self._stage1_with(self._candidate("用户今天很累", "今天好累"))
            stable = self._stage1_with(self._candidate("用户容易疲劳", "我容易疲劳"))

            self._write(manager, transient, batch_id="batch-1", date="2026-03-31", texts=["今天好累。"])
            self._write(manager, transient, batch_id="batch-2", date="2026-04-01", texts=["今天好累。"])
            self._write(manager, stable, batch_id="batch-3", date="2026-03-31", texts=["我容易疲劳。"])
            self._write(manager, stable, batch_id="batch-4", date="2026-04-01", texts=["我容易疲劳。"])

            self.assertEqual(_active_contents(load_entries(settings.documents.user_profile)), ["用户容易疲劳"])

    def test_english_remember_request_promotes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)
            stage1 = self._stage1_with(self._candidate("The user is allergic to peanuts", "I'm allergic to peanuts"))

            self._write(manager, stage1, batch_id="batch-1", date="2026-03-31", texts=["Please remember that I'm allergic to peanuts."])

            self.assertEqual(_active_contents(load_entries(settings.documents.user_profile)), ["The user is allergic to peanuts"])

    def test_verb_negation_is_detected_as_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)

            self._write(manager, self._stage1_with(self._candidate("用户喜欢猫", "我喜欢猫")), batch_id="batch-1", date="2026-03-31", texts=["记住，我喜欢猫。"])
            self._write(
                manager,
                self._stage1_with(self._candidate("用户不喜欢猫", "我不喜欢猫", source_date="2026-04-01")),
                batch_id="batch-2",
                date="2026-04-01",
                texts=["记住，我不喜欢猫。"],
            )

            self.assertEqual(_active_contents(load_entries(settings.documents.user_profile)), ["用户喜欢猫"])
            conflicts = load_entries(settings.documents.conflict_notes)
            self.assertEqual(len(conflicts), 1)
            self.assertEqual(conflicts[0]["new_content"], "用户不喜欢猫")
            self.assertEqual(conflicts[0]["occurrence_dates"], ["2026-04-01"])

    def test_conflict_is_checked_before_substring_merge(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)

            self._write(
                manager,
                self._stage1_with(self._candidate("用户每周三次去健身房", "我每周三次去健身房")),
                batch_id="batch-1",
                date="2026-03-31",
                texts=["记住，我每周三次去健身房。"],
            )
            self._write(
                manager,
                self._stage1_with(self._candidate("用户不再每周三次去健身房", "我不再去健身房了", source_date="2026-04-01")),
                batch_id="batch-2",
                date="2026-04-01",
                texts=["记住，我不再去健身房了。"],
            )

            entries = load_entries(settings.documents.user_profile)
            self.assertEqual(_active_contents(entries), ["用户每周三次去健身房"])
            self.assertEqual(entries[0]["evidence"], ["我每周三次去健身房"])
            self.assertEqual(len(load_entries(settings.documents.conflict_notes)), 1)

    def test_user_correction_overrides_immediately_and_keeps_superseded_entry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)

            self._write(manager, self._stage1_with(self._candidate("用户喜欢猫", "我喜欢猫")), batch_id="batch-1", date="2026-03-31", texts=["记住，我喜欢猫。"])
            self._write(
                manager,
                self._stage1_with(self._candidate("用户不喜欢猫", "其实我不喜欢猫", source_date="2026-04-01")),
                batch_id="batch-2",
                date="2026-04-01",
                texts=["我说错了，其实我不喜欢猫。"],
            )

            entries = load_entries(settings.documents.user_profile)
            self.assertEqual(_active_contents(entries), ["用户不喜欢猫"])
            superseded = [item for item in entries if item["status"] == "superseded"]
            self.assertEqual(len(superseded), 1)
            self.assertEqual(superseded[0]["content"], "用户喜欢猫")
            active = next(item for item in entries if item["status"] == "active")
            self.assertEqual(superseded[0]["superseded_by"], active["key"])
            self.assertEqual(load_entries(settings.documents.conflict_notes), [])
            prompt_entries = json.loads(manager.active_entries_text(settings.documents.user_profile))
            self.assertEqual([item["content"] for item in prompt_entries], ["用户不喜欢猫"])

    def test_deleted_memory_is_not_written_back_by_stage1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)
            stage1 = self._stage1_with(self._candidate("用户对花生过敏", "我对花生过敏"))
            now = datetime(2026, 4, 1, 12, 0, tzinfo=ZoneInfo("UTC"))

            self._write(manager, stage1, batch_id="batch-1", date="2026-03-31", texts=["记住，我对花生过敏。"])
            key = load_entries(settings.documents.user_profile)[0]["key"]
            self.assertTrue(manager.delete_entry("user_profile", key, now=now))
            self.assertEqual(load_entries(settings.documents.user_profile), [])
            self.assertEqual(len(manager.list_suppressed()), 1)

            self._write(manager, stage1, batch_id="batch-2", date="2026-04-02", texts=["记住，我对花生过敏。"])
            self.assertEqual(load_entries(settings.documents.user_profile), [])

            self.assertTrue(manager.unsuppress(manager.list_suppressed()[0]["key"]))
            self._write(manager, stage1, batch_id="batch-3", date="2026-04-03", texts=["记住，我对花生过敏。"])
            self.assertEqual(_active_contents(load_entries(settings.documents.user_profile)), ["用户对花生过敏"])

    def test_relationship_memory_requires_explicit_request_or_repeat(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)
            nickname = self._stage1_with(
                self._candidate("用户希望被称呼为小鱼", "以后就叫我小鱼吧", memory_type="relationship_memory", confidence=0.8)
            )
            plan = self._stage1_with(
                self._candidate("用户和角色约好一起看海灯节", "我们一起看海灯节吧", memory_type="relationship_memory", confidence=0.9)
            )

            self._write(manager, nickname, batch_id="batch-1", date="2026-03-31", texts=["以后就叫我小鱼吧。"])
            self._write(manager, plan, batch_id="batch-2", date="2026-03-31", texts=["我们一起看海灯节吧。"])

            self.assertEqual(_active_contents(load_entries(settings.documents.relationship_memory)), ["用户希望被称呼为小鱼"])

    def test_manual_add_update_delete_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)
            now = datetime(2026, 4, 1, 12, 0, tzinfo=ZoneInfo("UTC"))

            added = manager.add_manual_entry("user_profile", content="用户养了一只叫团子的猫", why_it_matters="写信时可以问候", now=now)
            self.assertEqual(manager.list_entries("user_profile")[0]["content"], "用户养了一只叫团子的猫")
            self.assertEqual(added["evidence"], ["manual entry"])

            updated = manager.update_entry("user_profile", added["key"], content="用户养了一只叫团子的橘猫", now=now)
            self.assertEqual(updated["content"], "用户养了一只叫团子的橘猫")
            self.assertIsNone(manager.update_entry("user_profile", "missing-key", content="x", now=now))

            self.assertTrue(manager.delete_entry("user_profile", added["key"], now=now))
            self.assertEqual(manager.list_entries("user_profile"), [])
            self.assertEqual(manager.list_suppressed()[0]["content"], "用户养了一只叫团子的橘猫")
            with self.assertRaises(ValueError):
                manager.add_manual_entry("unknown_file", content="x", now=now)

    def test_resolve_conflict_take_new_supersedes_existing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)
            now = datetime(2026, 4, 2, 12, 0, tzinfo=ZoneInfo("UTC"))

            self._write(manager, self._stage1_with(self._candidate("用户喜欢猫", "我喜欢猫")), batch_id="batch-1", date="2026-03-31", texts=["记住，我喜欢猫。"])
            self._write(
                manager,
                self._stage1_with(self._candidate("用户不喜欢猫", "我不喜欢猫", source_date="2026-04-01")),
                batch_id="batch-2",
                date="2026-04-01",
                texts=["记住，我不喜欢猫。"],
            )
            key = manager.list_conflicts()[0]["key"]

            self.assertTrue(manager.resolve_conflict(key, choice="take_new", now=now))

            self.assertEqual(_active_contents(load_entries(settings.documents.user_profile)), ["用户不喜欢猫"])
            self.assertEqual(manager.list_conflicts(), [])
            self.assertFalse(manager.resolve_conflict(key, choice="keep_existing", now=now))


    def test_manual_add_revives_a_superseded_entry_instead_of_duplicating_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)
            now = datetime(2026, 4, 3, 12, 0, tzinfo=ZoneInfo("UTC"))

            self._write(manager, self._stage1_with(self._candidate("用户喜欢猫", "我喜欢猫")), batch_id="batch-1", date="2026-03-31", texts=["记住，我喜欢猫。"])
            self._write(
                manager,
                self._stage1_with(self._candidate("用户不喜欢猫", "其实我不喜欢猫", source_date="2026-04-01")),
                batch_id="batch-2",
                date="2026-04-01",
                texts=["我说错了，其实我不喜欢猫。"],
            )
            revived = manager.add_manual_entry("user_profile", content="用户喜欢猫", now=now)

            entries = load_entries(settings.documents.user_profile)
            self.assertEqual(len(entries), 2)
            self.assertEqual(len({item["key"] for item in entries}), 2)
            self.assertEqual(revived["status"], "active")
            self.assertEqual(revived["superseded_by"], "")
            self.assertIn("manual entry", revived["evidence"])
            # The hand-written statement wins: the contradicting entry is retired, not kept alongside.
            self.assertEqual(_active_contents(entries), ["用户喜欢猫"])
            retired = next(item for item in entries if item["content"] == "用户不喜欢猫")
            self.assertEqual(retired["status"], "superseded")
            self.assertEqual(retired["superseded_by"], revived["key"])


    def test_transient_or_low_confidence_candidate_cannot_override_stable_memory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)

            self._write(manager, self._stage1_with(self._candidate("用户喜欢吃辣的东西", "我喜欢吃辣的东西")), batch_id="batch-1", date="2026-03-31", texts=["记住，我喜欢吃辣的东西。"])
            weak = self._candidate("用户不喜欢吃辣的东西", "我今天不想吃辣的东西", confidence=0.3, durability="transient", source_date="2026-04-01")
            self._write(manager, self._stage1_with(weak), batch_id="batch-2", date="2026-04-01", texts=["其实我今天不想吃辣的东西。"])

            entries = load_entries(settings.documents.user_profile)
            self.assertEqual(_active_contents(entries), ["用户喜欢吃辣的东西"])
            self.assertEqual([item["status"] for item in entries], ["active"])
            self.assertEqual(load_entries(settings.documents.conflict_notes), [])

    def test_batch_spanning_several_dates_counts_only_the_letter_holding_the_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)
            stage1 = self._stage1_with(self._candidate("用户容易疲劳", "我容易疲劳"))

            stage1 = replace(stage1, candidate_memories=[replace(stage1.candidate_memories[0], source_message_id="<a@example.com>")])
            manager.write_user_side(
                stage1_result=stage1,
                batch_id="batch-1",
                now=datetime(2026, 4, 1, 22, 0, tzinfo=ZoneInfo("America/Los_Angeles")),
                source_message_dates={"<a@example.com>": "2026-03-31", "<b@example.com>": "2026-04-01"},
                inbound_texts={"<a@example.com>": "我容易疲劳。", "<b@example.com>": "今天天气不错。"},
            )

            self.assertEqual(load_entries(settings.documents.user_profile), [])

    def test_duplicate_candidate_from_a_letter_without_the_evidence_adds_no_date(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)
            candidate = self._candidate("用户容易疲劳", "我容易疲劳")
            stage1 = self._stage1_with(
                replace(candidate, source_message_id="<a@example.com>"),
                replace(candidate, source_message_id="<b@example.com>"),
            )

            manager.write_user_side(
                stage1_result=stage1,
                batch_id="batch-1",
                now=datetime(2026, 4, 1, 22, 0, tzinfo=ZoneInfo("America/Los_Angeles")),
                source_message_dates={"<a@example.com>": "2026-03-31", "<b@example.com>": "2026-04-01"},
                inbound_texts={"<a@example.com>": "我容易疲劳。", "<b@example.com>": "今天天气不错。"},
            )

            self.assertEqual(load_entries(settings.documents.user_profile), [])
            episode = load_json_file(settings.documents.user_episode_dir / "2026-04-01.json", default=[])
            self.assertEqual(len(episode[0]["memory_observations"]), 2)

    def test_evidence_found_only_in_another_letter_of_the_batch_is_not_grounded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)
            stage1 = self._stage1_with(
                replace(self._candidate("用户容易疲劳", "我容易疲劳"), source_message_id="<a@example.com>"),
            )

            manager.write_user_side(
                stage1_result=stage1,
                batch_id="batch-1",
                now=datetime(2026, 3, 31, 22, 0, tzinfo=ZoneInfo("America/Los_Angeles")),
                source_message_dates={"<a@example.com>": "2026-03-31", "<b@example.com>": "2026-03-31"},
                inbound_texts={"<a@example.com>": "今天天气不错。", "<b@example.com>": "请记住我容易疲劳。"},
            )

            self.assertEqual(load_entries(settings.documents.user_profile), [])

    def test_correction_parks_an_active_arc_conflict_instead_of_replacing_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)
            manager.add_manual_entry("active_arc", content="用户想搬去上海住", now=datetime(2026, 3, 31, 12, 0, tzinfo=ZoneInfo("UTC")))
            stage1 = self._stage1_with(
                self._candidate("用户不想搬去上海住", "我不想搬去上海住", memory_type="active_arc", durability="short", source_date="2026-04-01"),
            )

            self._write(manager, stage1, batch_id="batch-1", date="2026-04-01", texts=["我说错了，我不想搬去上海住。"])

            entries = load_entries(settings.documents.active_arc)
            self.assertEqual([(item["content"], item["status"]) for item in entries], [("用户想搬去上海住", "active")])
            self.assertEqual(len(load_entries(settings.documents.conflict_notes)), 1)

    def test_english_request_detection_splits_sentences_on_periods(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)
            stage1 = self._stage1_with(
                self._candidate("The user is allergic to peanuts", "I'm allergic to peanuts"),
                self._candidate("The user lives in Boston", "I moved to Boston last year", confidence=0.9),
            )

            self._write(manager, stage1, batch_id="batch-1", date="2026-03-31", texts=["Remember that I'm allergic to peanuts. By the way, I moved to Boston last year."])

            self.assertEqual(_active_contents(load_entries(settings.documents.user_profile)), ["The user is allergic to peanuts"])

    def test_paraphrase_that_drops_a_negation_is_not_grounded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)

            self._write(manager, self._stage1_with(self._candidate("用户喜欢猫和狗还有兔子", "我喜欢猫和狗还有兔子")), batch_id="batch-1", date="2026-03-31", texts=["记住，我不喜欢猫和狗还有兔子。"])
            self._write(manager, self._stage1_with(self._candidate("The user likes cats", "I like cats")), batch_id="batch-2", date="2026-03-31", texts=["Remember, I don't like cats."])

            self.assertEqual(load_entries(settings.documents.user_profile), [])

    def test_negated_or_narrative_remember_is_not_an_explicit_request(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)

            self._write(manager, self._stage1_with(self._candidate("用户是左撇子", "我是左撇子")), batch_id="batch-1", date="2026-03-31", texts=["不要记住我是左撇子这件事。"])
            self._write(manager, self._stage1_with(self._candidate("用户住在上海", "我现在住在上海")), batch_id="batch-2", date="2026-03-31", texts=["我记得小时候我们常去河边玩，我现在住在上海。"])
            self._write(manager, self._stage1_with(self._candidate("The user works at a bank", "I work at a bank")), batch_id="batch-3", date="2026-03-31", texts=["I don't remember if I told you, but I work at a bank."])
            self._write(manager, self._stage1_with(self._candidate("The user got promoted to manager", "I just got promoted to manager")), batch_id="batch-4", date="2026-03-31", texts=["Call me when you are free, I just got promoted to manager!"])

            self.assertEqual(load_entries(settings.documents.user_profile), [])

    def test_very_short_evidence_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)

            self._write(manager, self._stage1_with(self._candidate("用户是亿万富翁", "猫")), batch_id="batch-1", date="2026-03-31", texts=["记住，我家的猫叫团子。"])

            self.assertEqual(load_entries(settings.documents.user_profile), [])

    def test_english_do_support_negation_is_a_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)

            self._write(manager, self._stage1_with(self._candidate("The user likes cats", "I like cats")), batch_id="batch-1", date="2026-03-31", texts=["Remember, I like cats."])
            self._write(manager, self._stage1_with(self._candidate("The user doesn't like cats", "I don't like cats", source_date="2026-04-01")), batch_id="batch-2", date="2026-04-01", texts=["Remember, I don't like cats."])

            self.assertEqual(_active_contents(load_entries(settings.documents.user_profile)), ["The user likes cats"])
            self.assertEqual(len(load_entries(settings.documents.conflict_notes)), 1)

    def test_chinese_hope_negation_is_a_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)
            wanted = self._candidate("用户希望被称呼为小鱼", "以后就叫我小鱼吧", memory_type="relationship_memory", confidence=0.9)
            unwanted = self._candidate("用户不希望被称呼为小鱼", "以后别叫我小鱼了", memory_type="relationship_memory", confidence=0.9, source_date="2026-04-01")

            self._write(manager, self._stage1_with(wanted), batch_id="batch-1", date="2026-03-31", texts=["以后就叫我小鱼吧。"])
            self._write(manager, self._stage1_with(unwanted), batch_id="batch-2", date="2026-04-01", texts=["以后别叫我小鱼了。"])

            self.assertEqual(_active_contents(load_entries(settings.documents.relationship_memory)), ["用户希望被称呼为小鱼"])
            self.assertEqual(len(load_entries(settings.documents.conflict_notes)), 1)

    def test_superseded_active_arc_entries_neither_block_nor_absorb_new_arcs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)
            now = datetime(2026, 4, 1, 12, 0, tzinfo=ZoneInfo("UTC"))

            manager.add_manual_entry("active_arc", content="用户每天去健身房打卡", now=now)
            manager.add_manual_entry("active_arc", content="用户不再每天去健身房打卡", now=now)
            self.assertEqual(_active_contents(load_entries(settings.documents.active_arc)), ["用户不再每天去健身房打卡"])

            exam = self._stage1_with(self._candidate("用户最近在准备研究生考试", "我最近在准备研究生考试", memory_type="active_arc", durability="short"))
            self._write(manager, exam, batch_id="batch-1", date="2026-04-01", texts=["我最近在准备研究生考试。"])
            self._write(manager, exam, batch_id="batch-2", date="2026-04-02", texts=["我最近在准备研究生考试。"])

            entries = load_entries(settings.documents.active_arc)
            self.assertEqual(_active_contents(entries), ["用户不再每天去健身房打卡", "用户最近在准备研究生考试"])
            self.assertEqual(len(entries), 3)

            for day in (2, 3):
                manager.write_character_side(
                    stage2_result=self._stage2_with_arc_suggestion(action="update", content="用户开始筹备毕业旅行"),
                    batch_id=f"batch-stage2-{day}",
                    now=datetime(2026, 4, day, 23, 0, tzinfo=ZoneInfo("UTC")),
                )
            trimmed = load_entries(settings.documents.active_arc)
            self.assertEqual(len(_active_contents(trimmed)), 2)
            self.assertIn("用户开始筹备毕业旅行", _active_contents(trimmed))
            self.assertEqual([item["content"] for item in trimmed if item["status"] == "superseded"], ["用户每天去健身房打卡"])

    def test_relearned_statement_revives_the_retired_entry_instead_of_duplicating_its_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            manager = MemoryManager(settings)
            now = datetime(2026, 4, 2, 12, 0, tzinfo=ZoneInfo("UTC"))

            self._write(manager, self._stage1_with(self._candidate("用户喜欢猫", "我喜欢猫")), batch_id="batch-1", date="2026-03-31", texts=["记住，我喜欢猫。"])
            self._write(manager, self._stage1_with(self._candidate("用户不喜欢猫", "其实我不喜欢猫", source_date="2026-04-01")), batch_id="batch-2", date="2026-04-01", texts=["我说错了，其实我不喜欢猫。"])
            active_key = next(item["key"] for item in load_entries(settings.documents.user_profile) if item["status"] == "active")
            manager.delete_entry("user_profile", active_key, now=now)

            self._write(manager, self._stage1_with(self._candidate("用户喜欢猫", "我喜欢猫")), batch_id="batch-3", date="2026-04-03", texts=["记住，我喜欢猫。"])

            entries = load_entries(settings.documents.user_profile)
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["status"], "active")
            self.assertEqual(entries[0]["content"], "用户喜欢猫")
            self.assertEqual(entries[0]["superseded_by"], "")


if __name__ == "__main__":
    unittest.main()
