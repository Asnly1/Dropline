"""Offline audit evidence for b3b9840; these scenarios demonstrate known defects.

Run from the repository root with PYTHONPATH=. and installed test dependencies.
All mail and AI clients are fakes and all state is created in temporary folders.
"""

import json
import logging
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from dropline.documents import load_entries
from dropline.mail import IMAPInboundClient
from dropline.memory import MemoryManager
from dropline.models import CandidateMemory, Stage1Result, UserDigest
from tests.helpers import create_test_repo, load_test_settings
from tests.test_mail import _FakeIMAPClient
from tests.test_pipeline import (
    FailingCharacterMemoryManager,
    PipelineTests,
    build_raw_email,
)

logging.disable(logging.CRITICAL)
test = PipelineTests()
now = test.fixed_now


def scenario_batch_changed():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        create_test_repo(root)
        p, s, out = test._build_pipeline(root, image_enabled=False)
        p.dependencies.memory_manager = FailingCharacterMemoryManager(p.settings)
        with patch("dropline.pipeline.now_in_timezone", return_value=now):
            first = p.run_once()
        p.dependencies.memory_manager = MemoryManager(p.settings)
        p.dependencies.inbound_client.messages.append(
            build_raw_email(
                uid=2, from_email="user@example.com", message_id="msg-2@example.com"
            )
        )
        with patch(
            "dropline.pipeline.now_in_timezone",
            return_value=now + timedelta(minutes=10),
        ):
            second = p.run_once()
        assert not first.success and second.success
        assert first.batch_id != second.batch_id and len(out.sent_messages) == 2
        print(
            "BATCH_CHANGED",
            json.dumps(
                dict(
                    first_success=first.success,
                    second_success=second.success,
                    batch_changed=first.batch_id != second.batch_id,
                    sent_count=len(out.sent_messages),
                    stage1_calls=p.dependencies.ai_client.stage1_calls,
                    second_input_ids=[
                        m["message_id"]
                        for m in p.dependencies.ai_client.stage1_payloads[-1][
                            "inbound_messages"
                        ]
                    ],
                ),
                ensure_ascii=False,
            ),
        )


def scenario_crash():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        create_test_repo(root)
        p, s, out = test._build_pipeline(root, image_enabled=False)
        original = out.send

        def crash_send(msg):
            original(msg)
            raise KeyboardInterrupt("simulate termination after SMTP accepted")

        out.send = crash_send
        try:
            with patch("dropline.pipeline.now_in_timezone", return_value=now):
                p.run_once()
        except KeyboardInterrupt:
            pass
        stored = s.list_recent_outbound_messages()[0]
        original_run = s.get_run(stored.run_id)
        out.send = original
        with patch(
            "dropline.pipeline.now_in_timezone",
            return_value=now + timedelta(minutes=10),
        ):
            second = p.run_once()
        assert original_run.stage2_path is None
        assert (
            not second.success and "missing archived stage2 metadata" in second.message
        )
        print(
            "CRASH",
            json.dumps(
                dict(
                    stage2_file_exists=any(
                        p.settings.documents.session_archive_dir.rglob("stage2.json")
                    ),
                    stored_stage2_path=original_run.stage2_path,
                    retry_success=second.success,
                    retry_error=second.message,
                    sent_count=len(out.sent_messages),
                    unconsumed=s.count_unconsumed_inbound(),
                )
            ),
        )


def scenario_header_failure():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        create_test_repo(root)
        p, s, out = test._build_pipeline(root, image_enabled=False)
        fake = _FakeIMAPClient()
        fake.search_results = {("SINCE", "30-Mar-2026"): b"1 2", ("UID", "3:*"): b""}
        fake.header_payloads = {
            1: b"From: User <user@example.com>\r\n\r\n",
            2: b"From: Other <other@example.com>\r\n\r\n",
        }
        original = fake.uid

        def uid(command, *args):
            if command == "fetch" and args[0] == "1":
                return "NO", [b"temporary fetch error"]
            return original(command, *args)

        fake.uid = uid
        p.dependencies.inbound_client = IMAPInboundClient(
            p.settings.mail.character_mailbox.imap
        )
        with (
            patch("dropline.mail.imaplib.IMAP4_SSL", return_value=fake),
            patch("dropline.pipeline.now_in_timezone", return_value=now),
        ):
            result = p.run_once()
        assert result.success and result.mode == "initiative"
        assert s.get_last_seen_imap_uid() == 2 and s.count_unconsumed_inbound() == 0
        print(
            "HEADER_FAILURE",
            json.dumps(
                dict(
                    success=result.success,
                    mode=result.mode,
                    seen_cursor=s.get_last_seen_imap_uid(),
                    unconsumed=s.count_unconsumed_inbound(),
                    header_fetches=fake.header_fetch_uids,
                )
            ),
        )


def candidate(content, evidence="我喜欢在夜里慢慢散步。"):
    return CandidateMemory(
        content=content,
        type="user_profile",
        confidence=0.95,
        durability="stable",
        evidence=evidence,
        why_it_matters="影响后续建议",
        source_date="2026-03-31",
    )


def stage(candidates):
    return Stage1Result(
        user_digest=UserDigest(main_event="聊偏好", state="平静", possible_needs=[]),
        candidate_memories=candidates,
        emotional_priority="none",
        open_loops=[],
    )


def scenario_memory():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        create_test_repo(root)
        settings = load_test_settings(root)
        m = MemoryManager(settings)
        c = candidate("用户喜欢在夜里慢慢散步")
        for i in range(2):
            m.write_user_side(
                stage1_result=stage([c]),
                batch_id=f"batch-{i}",
                now=now,
                source_message_ids=[f"<msg-{i}>"],
                source_dates=["2026-03-31"],
            )
        assert len(load_entries(settings.documents.user_profile)) == 1
        print(
            "SAME_DAY_PROMOTION",
            json.dumps(
                load_entries(settings.documents.user_profile), ensure_ascii=False
            ),
        )
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        create_test_repo(root)
        settings = load_test_settings(root)
        m = MemoryManager(settings)
        for i, content in enumerate(["用户喜欢夜跑", "用户不喜欢夜跑"]):
            m.write_user_side(
                stage1_result=stage([candidate(content, "记住这个偏好")]),
                batch_id=f"batch-{i}",
                now=now,
                source_message_ids=[f"<msg-{i}>"],
                source_dates=["2026-03-31"],
            )
        assert len(load_entries(settings.documents.user_profile)) == 2
        assert not load_entries(settings.documents.conflict_notes)
        print(
            "NEGATION",
            json.dumps(
                dict(
                    profiles=[
                        x["content"]
                        for x in load_entries(settings.documents.user_profile)
                    ],
                    conflicts=load_entries(settings.documents.conflict_notes),
                ),
                ensure_ascii=False,
            ),
        )


if __name__ == "__main__":
    scenario_batch_changed()
    scenario_crash()
    scenario_header_failure()
    scenario_memory()
