from __future__ import annotations

import tempfile
import unittest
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
                batch_id="batch-1",
                now=now,
                source_message_dates={'<msg-1@example.com>': '2026-03-31'},
            )
            manager.write_user_side(
                stage1_result=stage1,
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
                batch_id="batch-1",
                now=datetime(2026, 3, 31, 22, 0, tzinfo=ZoneInfo("America/Los_Angeles")),
                source_message_dates={'<msg-1@example.com>': '2026-03-31'},
            )
            entries_after_first = load_entries(settings.documents.active_arc)
            self.assertEqual(len(entries_after_first), 0)

            manager.write_user_side(
                stage1_result=second,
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
                batch_id="batch-old",
                now=now,
                source_message_dates={'<msg-old@example.com>': '2026-03-31'},
            )
            manager.write_user_side(
                stage1_result=new_observation,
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
                batch_id="batch-old",
                now=now,
                source_message_dates={'<msg-old@example.com>': '2026-03-31'},
            )
            manager.write_user_side(
                stage1_result=negated,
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
                batch_id="batch-old",
                now=now,
                source_message_dates={'<msg-old@example.com>': '2026-03-31'},
            )

            # Fires the conflict once on 2026-04-01.
            manager.write_user_side(
                stage1_result=self._negated_night_run_stage1("2026-04-01", source_message_id='<msg-day1@example.com>'),
                batch_id="batch-day1",
                now=now,
                source_message_dates={'<msg-day1@example.com>': '2026-04-01'},
            )
            # Repeats on the SAME date -> must not count as a second distinct occurrence.
            manager.write_user_side(
                stage1_result=self._negated_night_run_stage1("2026-04-01", source_message_id='<msg-day1-dup@example.com>'),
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
                batch_id="batch-old",
                now=now,
                source_message_dates={'<msg-old@example.com>': '2026-03-31'},
            )

            manager.write_user_side(
                stage1_result=self._negated_night_run_stage1("2026-04-01", source_message_id='<msg-day1@example.com>'),
                batch_id="batch-day1",
                now=now,
                source_message_dates={'<msg-day1@example.com>': '2026-04-01'},
            )
            profile_after_day1 = load_entries(settings.documents.user_profile)
            self.assertEqual([item["content"] for item in profile_after_day1], ["用户喜欢夜跑"])

            # Second DISTINCT date -> the repeated-occurrence override path fires.
            manager.write_user_side(
                stage1_result=self._negated_night_run_stage1("2026-04-02", source_message_id='<msg-day2@example.com>'),
                batch_id="batch-day2",
                now=now,
                source_message_dates={'<msg-day2@example.com>': '2026-04-02'},
            )

            profile_after_override = load_entries(settings.documents.user_profile)
            conflict_entries_after_override = load_entries(settings.documents.conflict_notes)
            self.assertEqual([item["content"] for item in profile_after_override], ["用户不再喜欢夜跑"])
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
                self.assertEqual([item["content"] for item in load_entries(path)], ["用户不喜欢夜跑"])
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
        self.assertEqual([item["content"] for item in load_entries(self.settings.documents.user_profile)], [candidate.content])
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


if __name__ == "__main__":
    unittest.main()
