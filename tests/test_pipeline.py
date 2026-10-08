from __future__ import annotations

import base64
import random
import io
import sqlite3
import tempfile
import unittest
from datetime import timedelta
from email.message import EmailMessage
from email.utils import parseaddr
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from PIL import Image

from dropline.config import current_character_name
from dropline.documents import load_entries, load_json_file, write_json_file
from dropline.letter_plan import LetterPlan, choose_letter_plan
from dropline.memory import MemoryManager
from dropline.memory_policy import memory_policy_text, timeline_policy_text
from dropline.llm_contracts import STAGE1_TASK, build_stage2_task
from dropline.models import CandidateMemory, GeneratedImage, ModelValidationError, NormalizedInboundMessage, RawInboundMessage, Stage1Result, Stage2Result, TimelineAdvance, TimelineUpdateSuggestion
from dropline.pipeline import PipelineDependencies, PipelineService, RunContext, _prepare_batch_images
from dropline.storage import StateStore

from tests.helpers import create_test_repo, load_test_settings


PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9lJawAAAAASUVORK5CYII="
)
LONG_BODY = (
    "见字如晤。今晚的风并不急，我把你写来的那几句话在灯下又看了一遍。"
    "你提到的疲惫并不是一句轻巧的安慰就能化开的东西，所以我不打算用太空泛的话来敷衍。"
    "人会因为连续的用力而觉得发沉，这很常见，也并不羞于承认。真正要紧的，是别把一时的吃力误认成永久的无能。"
    "若今日的事情已经压得你心里发闷，就先拆成最小的一步去做，先处理最靠前、最具体、最能落手的那一点。"
    "其余尚且搁着，不代表逃避，只是给自己留出重新整顿气息的余地。"
    "我会记得你这阵子的节奏，也会在你下一封信里继续追问那些今天尚未说完的话。"
    "夜深之前，先让自己缓一缓，再回去面对那些还没完成的事。"
    "若你实在觉得一切都堆在眼前，不妨先离开案前片刻，喝一点热的，等呼吸稳下来再回来。"
    "你不必为了显得镇定，就把真正困住你的部分都压下去；能够坦白说出疲惫，本身就已经是一种清醒。"
    "我今夜会把这份近况安稳记下，等你下回再来信时，我们便从今天没有说完的地方继续。"
)


class FakeInboundClient:
    def __init__(self, messages: list[RawInboundMessage]) -> None:
        self.messages = messages
        self.calls: list[dict] = []

    def fetch_since(
        self,
        since_uid: int,
        limit: int,
        allowlist_senders: tuple[str, ...] = (),
        received_since=None,
    ) -> tuple[list[RawInboundMessage], int]:
        self.calls.append(
            {
                "since_uid": since_uid,
                "limit": limit,
                "allowlist_senders": allowlist_senders,
                "received_since": received_since,
            }
        )
        filtered = [item for item in self.messages if item.imap_uid > since_uid]
        selected = filtered[:limit] if limit > 0 else filtered
        highest_seen_uid = max((item.imap_uid for item in filtered), default=0)
        return selected, highest_seen_uid


class FakeOutboundClient:
    def __init__(self, should_fail: bool = False) -> None:
        self.should_fail = should_fail
        self.sent_messages: list[EmailMessage] = []

    def send(self, message: EmailMessage) -> str:
        if self.should_fail:
            raise RuntimeError("SMTP send failed")
        self.sent_messages.append(message)
        return message["Message-ID"] or "<fake-message-id@example.com>"


class FakeAIClient:
    def __init__(
        self,
        *,
        stage1: Stage1Result,
        stage2: Stage2Result,
        stage1_should_fail: bool = False,
        stage2_should_fail: bool = False,
        image_should_fail: bool = False,
    ) -> None:
        self.stage1 = stage1
        self.stage2 = stage2
        self.stage1_should_fail = stage1_should_fail
        self.stage2_should_fail = stage2_should_fail
        self.image_should_fail = image_should_fail
        self.stage1_calls = 0
        self.stage2_calls = 0
        self.image_calls = 0
        self.stage1_payloads: list[dict] = []
        self.stage2_payloads: list[dict] = []
        self.stage1_images: list[list] = []
        self.stage2_images: list[list] = []

    def generate_stage1(self, payload: dict, images=()) -> Stage1Result:
        self.stage1_calls += 1
        self.stage1_payloads.append(payload)
        self.stage1_images.append(list(images))
        if self.stage1_should_fail:
            raise RuntimeError("stage1 network failure")
        return self.stage1

    def generate_stage2(self, payload: dict, images=()) -> Stage2Result:
        self.stage2_calls += 1
        self.stage2_payloads.append(payload)
        self.stage2_images.append(list(images))
        if self.stage2_should_fail:
            raise RuntimeError("stage2 network failure")
        return self.stage2

    def generate_image(self, scene_card) -> GeneratedImage:
        self.image_calls += 1
        if self.image_should_fail:
            raise RuntimeError("image failure")
        return GeneratedImage(prompt_text="scene prompt", image_bytes=PNG_BYTES)


class FailingCharacterMemoryManager(MemoryManager):
    def write_character_side(
        self, *, stage2_result: Stage2Result, batch_id: str, now: datetime, letter_plan: LetterPlan = LetterPlan(),
    ) -> None:
        raise RuntimeError("character memory write failed")


class FailingOutboundRecordStore(StateStore):
    def __init__(self, settings) -> None:
        super().__init__(settings)
        self.fail_pending_records = False
        self.fail_sent_marks = False

    def record_pending_outbound_message(self, **kwargs) -> None:
        if self.fail_pending_records:
            raise RuntimeError("pending outbound record failed")
        return super().record_pending_outbound_message(**kwargs)

    def mark_outbound_message_sent(self, **kwargs) -> None:
        if self.fail_sent_marks:
            raise RuntimeError("outbound sent mark failed")
        return super().mark_outbound_message_sent(**kwargs)


class FailingInitializeStateStore(StateStore):
    def initialize(self) -> None:
        raise RuntimeError("initialize failed")


RAW_EMAIL = """From: User <user@example.com>
To: keqing@example.com
Subject: =?utf-8?b?5LuK5aSp5pyJ54K557Sv?=
Date: Tue, 31 Mar 2026 21:42:10 +0800
Message-ID: <msg-1@example.com>
Content-Type: text/plain; charset="utf-8"

今天写了一天作业，有点累。
""".encode("utf-8")


def build_raw_email(
    *,
    uid: int,
    from_email: str,
    message_id: str,
    date_header: str = "Tue, 31 Mar 2026 21:42:10 +0800",
) -> RawInboundMessage:
    raw = f"""From: Sender <{from_email}>
To: keqing@example.com
Subject: test-{uid}
Date: {date_header}
Message-ID: <{message_id}>
Content-Type: text/plain; charset="utf-8"

测试邮件 {uid}
""".encode("utf-8")
    return RawInboundMessage(imap_uid=uid, raw_bytes=raw)


def _jpeg(size: tuple[int, int] = (300, 200)) -> bytes:
    photo = io.BytesIO()
    Image.new("RGB", size, "orange").save(photo, "JPEG")
    return photo.getvalue()


def build_photo_email(uid: int = 1, parts: list[tuple[bytes, str, str]] | None = None) -> RawInboundMessage:
    """parts are (data, image subtype, filename); the default is one 300x200 JPEG named sunset.jpg."""
    message = EmailMessage()
    message["From"] = "User <user@example.com>"
    message["To"] = "keqing@example.com"
    message["Subject"] = "photo"
    message["Date"] = "Tue, 31 Mar 2026 21:42:10 +0800"
    message["Message-ID"] = "<photo@example.com>"
    message.set_content("看看今天的晚霞。")
    for data, subtype, filename in parts or [(_jpeg(), "jpeg", "sunset.jpg")]:
        message.add_attachment(data, maintype="image", subtype=subtype, filename=filename)
    return RawInboundMessage(imap_uid=uid, raw_bytes=message.as_bytes())


def _set_text_providers(root: Path, stage1: str, stage2: str) -> None:
    config_path = root / "config.yaml"
    config_path.write_text(
        config_path.read_text(encoding="utf-8").replace(
            '  stage1:\n    provider: "openai"\n  stage2:\n    provider: "openai"',
            f'  stage1:\n    provider: "{stage1}"\n  stage2:\n    provider: "{stage2}"',
        ),
        encoding="utf-8",
    )


def _set_config_language(root: Path, language: str) -> None:
    config_path = root / "config.yaml"
    config_text = config_path.read_text(encoding="utf-8")
    config_path.write_text(config_text.replace('language: "简体中文"', f'language: "{language}"'), encoding="utf-8")


class PipelineTests(unittest.TestCase):
    fixed_now = datetime(2026, 3, 31, 22, 0, tzinfo=ZoneInfo("America/Los_Angeles"))

    def _prime_non_first_run(self, root: Path, store: StateStore) -> None:
        store.initialize()
        bootstrap_raw = root / "archive" / "bootstrap.eml"
        bootstrap_raw.parent.mkdir(parents=True, exist_ok=True)
        bootstrap_raw.write_bytes(b"bootstrap")
        store.record_outbound_message(
            message_id="<bootstrap@example.com>",
            sent_at=(self.fixed_now - timedelta(days=1)).isoformat(),
            to_email="user@example.com",
            subject="bootstrap",
            raw_path=bootstrap_raw,
            image_path=None,
            run_id="bootstrap-run",
            batch_id="initiative-2026-03-30",
        )

    def _build_pipeline(
        self,
        root: Path,
        *,
        stage2_body: str = LONG_BODY,
        scene_card_location: str = "璃月港临水长阶",
        include_scene_card: bool = True,
        stage1_should_fail: bool = False,
        stage2_should_fail: bool = False,
        image_should_fail: bool = False,
        image_enabled: bool = True,
        letter_plan: LetterPlan | None = LetterPlan(),
    ) -> tuple[PipelineService, StateStore, FakeOutboundClient]:
        if not image_enabled:
            config_path = root / "config.yaml"
            config_text = config_path.read_text(encoding="utf-8")
            config_text = config_text.replace("    enabled: true\n", "    enabled: false\n", 1)
            config_path.write_text(config_text, encoding="utf-8")
        settings = load_test_settings(root)
        store = StateStore(settings)
        memory_manager = MemoryManager(settings)
        self._prime_non_first_run(root, store)
        stage1 = Stage1Result.from_dict(
            {
                "user_digest": {
                    "main_event": "今天写了一天作业，有点累。",
                    "state": "疲惫",
                    "possible_needs": ["陪伴"],
                },
                "candidate_memories": [],
                "emotional_priority": "comfort",
                "open_loops": [],
            }
        )
        stage2_payload = {
            "subject": "今夜先缓一缓",
            "body": stage2_body,
            "character_episode": {
                "summary": "夜里仍记挂着你的近况。",
                "continuity_value": "记得你这阵子的疲惫。",
            },
            "active_arc_update_suggestion": {
                "action": "none",
                "content": "",
            },
        }
        if include_scene_card:
            stage2_payload["scene_card"] = {
                "visual_style": "二次元插画",
                "location": scene_card_location,
                "action": "夜里整理文书",
                "key_object": "折起的公文",
                "time": "入夜后",
                "mood": "克制而安静的挂念",
                "camera_distance": "medium",
            }
        stage2 = Stage2Result.from_dict(stage2_payload)
        outbound_client = FakeOutboundClient()
        pipeline = PipelineService(
            settings,
            dependencies=PipelineDependencies(
                inbound_client=FakeInboundClient([RawInboundMessage(imap_uid=1, raw_bytes=RAW_EMAIL)]),
                outbound_client=outbound_client,
                ai_client=FakeAIClient(
                    stage1=stage1,
                    stage2=stage2,
                    stage1_should_fail=stage1_should_fail,
                    stage2_should_fail=stage2_should_fail,
                    image_should_fail=image_should_fail,
                ),
                state_store=store,
                memory_manager=memory_manager,
            ),
        )
        if letter_plan is not None:
            # An instance attribute, not patch().start(): other test modules call this on PipelineTests() without cleanup.
            pipeline._choose_letter_plan = lambda context: letter_plan
        return pipeline, store, outbound_client

    def test_reply_run_success_persists_state_and_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            pipeline, store, outbound_client = self._build_pipeline(root)
            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                outcome = pipeline.run_once()

            self.assertTrue(outcome.success)
            self.assertEqual(outcome.mode, "reply")
            self.assertEqual(store.get_last_consumed_imap_uid(), 1)
            self.assertEqual(len(store.list_unconsumed_inbound()), 0)
            self.assertEqual(len(outbound_client.sent_messages), 1)

            user_episode_entries = load_json_file(
                pipeline.settings.documents.user_episode_dir / "2026-03-31.json",
                default=[],
            )
            character_episode_entries = load_json_file(
                pipeline.settings.documents.character_episode_dir / "2026-03-31.json",
                default=[],
            )
            self.assertEqual(len(user_episode_entries), 1)
            self.assertEqual(len(character_episode_entries), 1)
            self.assertEqual(
                user_episode_entries[0]["episode"],
                {
                    "main_event": "今天写了一天作业，有点累。",
                    "state": "疲惫",
                    "possible_needs": ["陪伴"],
                },
            )
            self.assertEqual(
                character_episode_entries[0]["episode"],
                {
                    "summary": "夜里仍记挂着你的近况。",
                    "continuity_value": "记得你这阵子的疲惫。",
                    "letter_kind": "letter",
                    "author": "",
                },
            )
            run_dir = pipeline.settings.documents.session_archive_dir / "2026-03-31" / outcome.run_id
            self.assertTrue((run_dir / "inbox_raw" / "uid-1.eml").exists())
            normalized_inbound_messages = load_json_file(run_dir / "normalized_inbound_messages.json", default=[])
            self.assertEqual(len(normalized_inbound_messages), 1)
            self.assertEqual(normalized_inbound_messages[0]["message_id"], "<msg-1@example.com>")
            self.assertEqual(normalized_inbound_messages[0]["from"], "user@example.com")
            self.assertEqual(normalized_inbound_messages[0]["body_text"], "今天写了一天作业，有点累。")
            self.assertTrue((run_dir / "outbox_raw.eml").exists())
            self.assertTrue((run_dir / "stage1.json").exists())
            self.assertTrue((run_dir / "stage2.json").exists())
            self.assertTrue((run_dir / "scene.png").exists())

    def test_image_capable_provider_receives_inbound_photo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            pipeline, _, _ = self._build_pipeline(root)
            pipeline.dependencies.inbound_client = FakeInboundClient([build_photo_email()])
            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                outcome = pipeline.run_once()

            self.assertTrue(outcome.success)
            ai_client = pipeline.dependencies.ai_client
            for payloads, images in ((ai_client.stage1_payloads, ai_client.stage1_images),
                                     (ai_client.stage2_payloads, ai_client.stage2_images)):
                self.assertEqual(
                    payloads[0]["images"],
                    [{"message_id": "<photo@example.com>", "index": 1, "filename": "sunset.jpg", "viewable": True, "note": ""}],
                )
                self.assertEqual(len(images[0]), 1)
                self.assertEqual(images[0][0].content_type, "image/jpeg")
                self.assertEqual(Image.open(io.BytesIO(images[0][0].data)).size, (300, 200))

    def test_text_only_provider_gets_no_images_and_logs_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            _set_text_providers(root, "deepseek", "deepseek")
            pipeline, _, _ = self._build_pipeline(root)
            pipeline.dependencies.inbound_client = FakeInboundClient([build_photo_email()])
            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now), \
                    self.assertLogs("dropline.pipeline", "WARNING") as logs:
                outcome = pipeline.run_once()

            self.assertTrue(outcome.success)
            ai_client = pipeline.dependencies.ai_client
            self.assertEqual(ai_client.stage1_images, [[]])
            self.assertEqual(ai_client.stage2_images, [[]])
            self.assertEqual(ai_client.stage1_payloads[0]["images"][0]["viewable"], False)
            self.assertEqual(ai_client.stage1_payloads[0]["images"][0]["note"], "not supported by this model")
            self.assertTrue(any("1 image(s)" in line and "deepseek" in line for line in logs.output))

    def test_each_stage_gates_images_by_its_own_provider(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            _set_text_providers(root, "openai", "deepseek")
            pipeline, _, _ = self._build_pipeline(root)
            pipeline.dependencies.inbound_client = FakeInboundClient([build_photo_email()])
            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now), \
                    self.assertLogs("dropline.pipeline", "WARNING") as logs:
                self.assertTrue(pipeline.run_once().success)

            ai_client = pipeline.dependencies.ai_client
            self.assertEqual(len(ai_client.stage1_images[0]), 1)
            self.assertEqual(ai_client.stage1_payloads[0]["images"][0]["viewable"], True)
            self.assertEqual(ai_client.stage2_images, [[]])
            self.assertEqual(ai_client.stage2_payloads[0]["images"][0]["note"], "not supported by this model")
            image_warnings = [line for line in logs.output if "image(s)" in line]
            self.assertEqual(len(image_warnings), 1)
            self.assertIn("stage2 provider deepseek", image_warnings[0])

    def test_only_unviewable_images_do_not_log_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            _set_text_providers(root, "deepseek", "deepseek")
            pipeline, _, _ = self._build_pipeline(root)
            pipeline.dependencies.inbound_client = FakeInboundClient(
                [build_photo_email(parts=[(b"heic", "heic", "IMG_1.HEIC")])]
            )
            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now), \
                    self.assertNoLogs("dropline.pipeline", "WARNING"):
                self.assertTrue(pipeline.run_once().success)

            entry = pipeline.dependencies.ai_client.stage1_payloads[0]["images"][0]
            self.assertEqual((entry["viewable"], entry["note"]), (False, "unsupported format"))

    def test_unviewable_image_between_photos_keeps_index_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            pipeline, _, _ = self._build_pipeline(root)
            parts = [(_jpeg(), "jpeg", "a.jpg"), (b"heic", "heic", "b.heic"), (_jpeg(), "jpeg", "c.jpg")]
            pipeline.dependencies.inbound_client = FakeInboundClient([build_photo_email(parts=parts)])
            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                self.assertTrue(pipeline.run_once().success)

            ai_client = pipeline.dependencies.ai_client
            entries = ai_client.stage1_payloads[0]["images"]
            self.assertEqual([(item["index"], item["filename"], item["viewable"]) for item in entries],
                             [(1, "a.jpg", True), (2, "b.heic", False), (3, "c.jpg", True)])
            self.assertEqual([(image.index, image.filename) for image in ai_client.stage1_images[0]],
                             [(item["index"], item["filename"]) for item in entries if item["viewable"]])

    def test_per_message_cap_counts_only_images_that_survive_filtering(self) -> None:
        tiny = io.BytesIO()
        Image.new("RGB", (40, 40), "white").save(tiny, "PNG")
        parts = [(tiny.getvalue(), "png", "logo.png"), (b"heic", "heic", "x.heic")]
        parts += [(_jpeg(), "jpeg", f"{index}.jpg") for index in range(7)]
        raw = build_photo_email(parts=parts)
        message = NormalizedInboundMessage(
            message_id="<photo@example.com>", imap_uid=raw.imap_uid, from_email="user@example.com", subject="photo",
            received_at="", body_text="", body_html_present=False, attachments=[],
        )

        images = _prepare_batch_images([message], {raw.imap_uid: raw.raw_bytes})

        self.assertEqual([image.filename for image in images], ["x.heic", "0.jpg", "1.jpg", "2.jpg", "3.jpg", "4.jpg"])
        self.assertEqual([image.index for image in images], [1, 2, 3, 4, 5, 6])

    def test_retry_rebuilds_images_and_attachments_from_raw_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            pipeline, store, _ = self._build_pipeline(root, stage1_should_fail=True)
            pipeline.dependencies.inbound_client = FakeInboundClient([build_photo_email()])
            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                self.assertFalse(pipeline.run_once().success)
            self.assertEqual(store.get_last_seen_imap_uid(), 1)

            ai_client = pipeline.dependencies.ai_client
            ai_client.stage1_should_fail = False
            pipeline.dependencies.inbound_client = FakeInboundClient([])
            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now + timedelta(minutes=5)):
                self.assertTrue(pipeline.run_once().success)

            self.assertEqual(len(ai_client.stage1_images[1]), 1)
            self.assertTrue(ai_client.stage1_payloads[1]["images"][0]["viewable"])
            attachments = ai_client.stage1_payloads[1]["inbound_messages"][0]["attachments"]
            self.assertEqual([(item["filename"], item["content_type"]) for item in attachments], [("sunset.jpg", "image/jpeg")])

    def test_memory_policy_is_generated_in_instructions_not_loaded_from_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            _set_config_language(root, "English")
            pipeline, _, _ = self._build_pipeline(root)
            for path in (root / "docs").glob("memory_promotion_rules*.md"):
                path.unlink()

            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                outcome = pipeline.run_once()

            self.assertTrue(outcome.success)
            ai_client = pipeline.dependencies.ai_client
            self.assertNotIn("memory_promotion_rules", ai_client.stage1_payloads[0]["docs"])
            for task in (STAGE1_TASK, build_stage2_task(pipeline.settings)):
                instructions = task.instructions_for(pipeline.settings)
                self.assertIn(memory_policy_text(), instructions)

    def test_world_timeline_reaches_stage2_payload_and_instructions_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            pipeline, _, _ = self._build_pipeline(root)
            thread = {"id": "2026-03-20-road", "title": "road", "stage": "survey", "status": "open",
                      "started": "2026-03-20", "last_update": "2026-03-20", "history": []}
            write_json_file(pipeline.settings.documents.world_timeline, {"threads": [thread], "cast": []})

            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                outcome = pipeline.run_once()

            self.assertTrue(outcome.success)
            ai_client = pipeline.dependencies.ai_client
            self.assertEqual(ai_client.stage2_payloads[0]["world_timeline"],
                             {"open_threads": [thread], "recent_done_threads": [], "cast": []})
            self.assertNotIn("world_timeline", ai_client.stage1_payloads[0])
            self.assertIn(timeline_policy_text(), build_stage2_task(pipeline.settings).instructions_for(pipeline.settings))
            self.assertNotIn(timeline_policy_text(), STAGE1_TASK.instructions_for(pipeline.settings))

    def test_malformed_world_timeline_is_skipped_and_kept(self) -> None:
        def thread(**changes) -> dict:
            item = {"id": "t1", "title": "road", "stage": "survey", "status": "open",
                    "started": "2026-03-01", "last_update": "2026-03-01", "history": []}
            item.update(changes)
            return {key: value for key, value in item.items() if value is not None}

        cases = {
            "top-level array": [],
            "open thread without last_update": {"threads": [thread(last_update=None)], "cast": []},
            "done thread with non-ISO last_update": {"threads": [thread(status="done", last_update="3月1日")], "cast": []},
            "unknown status": {"threads": [thread(status="paused")], "cast": []},
            "missing cast": {"threads": [thread()]},
        }
        for name, content in cases.items():
            with self.subTest(case=name), tempfile.TemporaryDirectory() as tmp_dir:
                root = Path(tmp_dir)
                create_test_repo(root)
                pipeline, _, outbound = self._build_pipeline(root)
                pipeline.dependencies.ai_client.stage2.timeline_update_suggestion = TimelineUpdateSuggestion(
                    advances=[TimelineAdvance("t1", "paving")], completions=[], new_threads=[], cast_updates=[],
                )
                path = pipeline.settings.documents.world_timeline
                write_json_file(path, content)

                with self.assertLogs("dropline.memory", level="WARNING"):
                    with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                        outcome = pipeline.run_once()

                self.assertTrue(outcome.success, outcome.message)
                self.assertEqual(len(outbound.sent_messages), 1)
                if name == "missing cast":
                    timeline = load_json_file(path, default=None)
                    self.assertEqual((timeline["threads"][0]["stage"], timeline["cast"]), ("paving", []))
                else:
                    self.assertEqual(load_json_file(path, default=None), content)

    def test_note_letter_skips_image_generation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            pipeline, _, outbound = self._build_pipeline(root, letter_plan=LetterPlan("note"))
            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                outcome = pipeline.run_once()

            self.assertTrue(outcome.success, outcome.message)
            self.assertFalse(outcome.image_generated)
            self.assertEqual(pipeline.dependencies.ai_client.image_calls, 0)
            self.assertEqual(pipeline.dependencies.ai_client.stage2_payloads[0]["letter_plan"], {"kind": "note", "author": ""})
            self.assertEqual(list(outbound.sent_messages[0].iter_attachments()), [])

    def test_cast_letter_is_sent_by_author_and_remembered_for_next_plan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            pipeline, _, outbound = self._build_pipeline(root, letter_plan=None)
            cast_relations = Path(__file__).resolve().parents[1] / "profiles/characters/刻晴/prompt/cast_relations.md"
            pipeline.settings.documents.cast_relations.write_text(cast_relations.read_text(encoding="utf-8"), encoding="utf-8")
            with patch("dropline.pipeline.choose_letter_plan", return_value=LetterPlan("cast_letter", "甘雨")):
                with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                    outcome = pipeline.run_once()

            self.assertTrue(outcome.success, outcome.message)
            self.assertEqual(parseaddr(outbound.sent_messages[0]["From"])[0], "甘雨")
            self.assertEqual(pipeline.dependencies.ai_client.image_calls, 0)
            episode = load_json_file(
                pipeline.settings.documents.character_episode_dir / "2026-03-31.json", default=[],
            )[0]["episode"]
            self.assertEqual((episode["letter_kind"], episode["author"]), ("cast_letter", "甘雨"))

            with patch("dropline.pipeline.choose_letter_plan", return_value=LetterPlan()) as chooser, \
                    patch("dropline.pipeline.random.Random", wraps=random.Random) as seeded_rng, \
                    patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now + timedelta(days=1)):
                next_outcome = pipeline.run_once(respect_cadence=False)

            self.assertTrue(next_outcome.success, next_outcome.message)
            seeded_rng.assert_called_once_with(f"mail-profile-test:{next_outcome.batch_id}")
            plan_inputs = chooser.call_args.kwargs
            self.assertEqual(
                (plan_inputs["mode"], plan_inputs["previous_kind"], plan_inputs["days_since_first_letter"]),
                ("initiative", "cast_letter", 2),
            )
            self.assertEqual(plan_inputs["cast_candidates"], ["凝光", "甘雨", "夜兰", "胡桃", "钟离"])
            self.assertEqual(parseaddr(outbound.sent_messages[1]["From"])[0], current_character_name(pipeline.settings))

    def test_recovery_restores_letter_plan_from_archived_stage2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            pipeline, _, outbound = self._build_pipeline(root, letter_plan=LetterPlan("cast_letter", "甘雨"))
            pipeline.dependencies.memory_manager = FailingCharacterMemoryManager(pipeline.settings)
            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                first = pipeline.run_once()
            self.assertFalse(first.success)

            pipeline.dependencies.memory_manager = MemoryManager(pipeline.settings)
            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now + timedelta(minutes=1)):
                recovered = pipeline.run_once()

            self.assertTrue(recovered.success, recovered.message)
            self.assertEqual(len(outbound.sent_messages), 1)
            episode = load_json_file(
                pipeline.settings.documents.character_episode_dir / "2026-03-31.json", default=[],
            )[0]["episode"]
            self.assertEqual((episode["letter_kind"], episode["author"]), ("cast_letter", "甘雨"))

    def test_stage2_payload_includes_recent_scene_cards_for_image_diversity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            pipeline, store, _ = self._build_pipeline(root)
            older_card = {
                "visual_style": "二次元插画",
                "location": "玉京台案桌",
                "action": "夜里写信",
                "key_object": "信纸",
                "time": "入夜后",
                "mood": "安静",
                "camera_distance": "medium",
            }
            newer_card = {
                "visual_style": "二次元插画",
                "location": "璃月港码头",
                "action": "查看货运记录",
                "key_object": "货运清单",
                "time": "傍晚",
                "mood": "专注",
                "camera_distance": "wide",
            }
            store.record_asset(
                asset_id="asset-old",
                run_id="run-old",
                image_path=root / "old.png",
                scene_card=older_card,
                prompt_text="old prompt",
                created_at="2026-03-29T20:00:00-07:00",
            )
            store.record_asset(
                asset_id="asset-new",
                run_id="run-new",
                image_path=root / "new.png",
                scene_card=newer_card,
                prompt_text="new prompt",
                created_at="2026-03-30T20:00:00-07:00",
            )

            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                outcome = pipeline.run_once()

            self.assertTrue(outcome.success)
            ai_client = pipeline.dependencies.ai_client
            self.assertEqual(
                ai_client.stage2_payloads[0]["recent_scene_cards"],
                [
                    {"created_at": "2026-03-30T20:00:00-07:00", "scene_card": newer_card},
                    {"created_at": "2026-03-29T20:00:00-07:00", "scene_card": older_card},
                ],
            )

    def test_stage2_validation_failure_keeps_inbound_unconsumed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            pipeline, store, _ = self._build_pipeline(root, scene_card_location="")
            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                outcome = pipeline.run_once()

            self.assertFalse(outcome.success)
            self.assertEqual(outcome.error_stage, "validation")
            self.assertEqual(len(store.list_unconsumed_inbound()), 1)
            self.assertEqual(store.get_last_consumed_imap_uid(), 0)
            run_dir = pipeline.settings.documents.session_archive_dir / "2026-03-31" / outcome.run_id
            self.assertTrue((run_dir / "normalized_inbound_messages.json").exists())

    def test_image_generation_failure_fails_pipeline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            pipeline, store, outbound_client = self._build_pipeline(root, image_should_fail=True)
            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                outcome = pipeline.run_once()

            self.assertFalse(outcome.success)
            self.assertEqual(outcome.error_stage, "image")
            self.assertFalse(outcome.image_generated)
            self.assertEqual(len(outbound_client.sent_messages), 0)
            self.assertEqual(len(store.list_unconsumed_inbound()), 1)

    def test_disabled_image_generation_sends_text_only_email_without_scene_card(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            pipeline, store, outbound_client = self._build_pipeline(
                root,
                image_enabled=False,
                include_scene_card=False,
                image_should_fail=True,
            )
            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                outcome = pipeline.run_once()

            self.assertTrue(outcome.success)
            self.assertFalse(outcome.image_generated)
            self.assertEqual(len(outbound_client.sent_messages), 1)
            self.assertEqual(len(store.list_unconsumed_inbound()), 0)
            run_dir = pipeline.settings.documents.session_archive_dir / "2026-03-31" / outcome.run_id
            self.assertFalse((run_dir / "scene.png").exists())
            stage2_payload = load_json_file(run_dir / "stage2.json", default={})
            self.assertIsNone(stage2_payload["scene_card"])

    def test_disabled_image_generation_accepts_legacy_scene_card_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            pipeline, store, outbound_client = self._build_pipeline(root, image_enabled=False, image_should_fail=True)
            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                outcome = pipeline.run_once()

            self.assertTrue(outcome.success)
            self.assertFalse(outcome.image_generated)
            self.assertEqual(len(outbound_client.sent_messages), 1)
            self.assertEqual(len(store.list_unconsumed_inbound()), 0)
            run_dir = pipeline.settings.documents.session_archive_dir / "2026-03-31" / outcome.run_id
            self.assertFalse((run_dir / "scene.png").exists())

    def test_image_generation_enabled_requires_scene_card(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            pipeline, store, outbound_client = self._build_pipeline(root, include_scene_card=False)
            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                outcome = pipeline.run_once()

            self.assertFalse(outcome.success)
            self.assertEqual(outcome.error_stage, "validation")
            self.assertFalse(outcome.image_generated)
            self.assertEqual(len(outbound_client.sent_messages), 0)
            self.assertEqual(len(store.list_unconsumed_inbound()), 1)

    def test_stage2_generation_failure_is_classified_as_stage2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            pipeline, store, outbound_client = self._build_pipeline(root, stage2_should_fail=True)
            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                outcome = pipeline.run_once()

            self.assertFalse(outcome.success)
            self.assertEqual(outcome.error_stage, "stage2")
            self.assertEqual(len(outbound_client.sent_messages), 0)
            self.assertEqual(len(store.list_unconsumed_inbound()), 1)

    def test_reply_run_does_not_advance_cursor_past_consumed_inbound(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            store = StateStore(settings)
            memory_manager = MemoryManager(settings)
            self._prime_non_first_run(root, store)
            inbound_messages = [build_raw_email(uid=21, from_email="user@example.com", message_id="msg-21@example.com")]
            inbound_messages.extend(
                build_raw_email(uid=uid, from_email=f"bulk-{uid}@example.net", message_id=f"msg-{uid}@example.net")
                for uid in range(22, 42)
            )
            stage1 = Stage1Result.from_dict(
                {
                    "user_digest": {
                        "main_event": "测试邮件 21",
                        "state": "平静",
                        "possible_needs": ["回应"],
                    },
                    "candidate_memories": [],
                    "emotional_priority": "companionship",
                    "open_loops": [],
                }
            )
            stage2 = Stage2Result.from_dict(
                {
                    "subject": "今夜先缓一缓",
                    "body": LONG_BODY,
                    "character_episode": {
                        "summary": "夜里仍记挂着你的近况。",
                        "continuity_value": "记得你这阵子的疲惫。",
                    },
                    "active_arc_update_suggestion": {
                        "action": "none",
                        "content": "",
                    },
                    "scene_card": {
                        "visual_style": "二次元插画",
                        "location": "璃月港临水长阶",
                        "action": "夜里整理文书",
                        "key_object": "折起的公文",
                        "time": "入夜后",
                        "mood": "克制而安静的挂念",
                        "camera_distance": "medium",
                    },
                }
            )
            pipeline = PipelineService(
                settings,
                dependencies=PipelineDependencies(
                    inbound_client=FakeInboundClient(inbound_messages),
                    outbound_client=FakeOutboundClient(),
                    ai_client=FakeAIClient(stage1=stage1, stage2=stage2),
                    state_store=store,
                    memory_manager=memory_manager,
                ),
            )

            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                outcome = pipeline.run_once()

            self.assertTrue(outcome.success)
            self.assertEqual(outcome.mode, "reply")
            self.assertEqual(store.get_last_consumed_imap_uid(), 21)

    def test_empty_inbound_scan_does_not_advance_imap_cursor(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            pipeline, store, _ = self._build_pipeline(root)
            pipeline.dependencies.inbound_client = FakeInboundClient(
                [build_raw_email(uid=22, from_email="bulk@example.net", message_id="msg-22@example.net")]
            )

            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                outcome = pipeline.run_once()

            self.assertTrue(outcome.success)
            self.assertEqual(outcome.mode, "initiative")
            self.assertEqual(store.get_last_consumed_imap_uid(), 0)
            self.assertEqual(len(store.list_unconsumed_inbound()), 0)

    def test_first_run_skips_inbox_and_forces_initiative_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            store = StateStore(settings)
            memory_manager = MemoryManager(settings)
            inbound_client = FakeInboundClient([RawInboundMessage(imap_uid=1, raw_bytes=RAW_EMAIL)])
            stage1 = Stage1Result.from_dict(
                {
                    "user_digest": {
                        "main_event": "今天没有收到新的来信。",
                        "state": "适合主动维系联系",
                        "possible_needs": ["陪伴"],
                    },
                    "candidate_memories": [],
                    "emotional_priority": "companionship",
                    "open_loops": [],
                }
            )
            stage2 = Stage2Result.from_dict(
                {
                    "subject": "今夜先缓一缓",
                    "body": LONG_BODY,
                    "character_episode": {
                        "summary": "夜里仍记挂着你的近况。",
                        "continuity_value": "记得你这阵子的疲惫。",
                    },
                    "active_arc_update_suggestion": {
                        "action": "none",
                        "content": "",
                    },
                    "scene_card": {
                        "visual_style": "二次元插画",
                        "location": "璃月港临水长阶",
                        "action": "夜里整理文书",
                        "key_object": "折起的公文",
                        "time": "入夜后",
                        "mood": "克制而安静的挂念",
                        "camera_distance": "medium",
                    },
                }
            )
            pipeline = PipelineService(
                settings,
                dependencies=PipelineDependencies(
                    inbound_client=inbound_client,
                    outbound_client=FakeOutboundClient(),
                    ai_client=FakeAIClient(stage1=stage1, stage2=stage2),
                    state_store=store,
                    memory_manager=memory_manager,
                ),
            )

            with patch("dropline.pipeline.choose_letter_plan", wraps=choose_letter_plan) as chooser:
                with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                    outcome = pipeline.run_once()

            self.assertTrue(outcome.success)
            self.assertEqual(outcome.mode, "initiative")
            self.assertEqual(inbound_client.calls, [])
            self.assertEqual(store.get_last_consumed_imap_uid(), 0)
            self.assertIs(chooser.call_args.kwargs["is_bootstrap"], True)
            self.assertEqual(pipeline.dependencies.ai_client.stage2_payloads[0]["letter_plan"], {"kind": "letter", "author": ""})

    def test_non_first_run_uses_first_outbound_date_as_mail_cutoff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            store = StateStore(settings)
            self._prime_non_first_run(root, store)
            memory_manager = MemoryManager(settings)
            inbound_client = FakeInboundClient([RawInboundMessage(imap_uid=2, raw_bytes=RAW_EMAIL)])
            stage1 = Stage1Result.from_dict(
                {
                    "user_digest": {
                        "main_event": "今天写了一天作业，有点累。",
                        "state": "疲惫",
                        "possible_needs": ["陪伴"],
                    },
                    "candidate_memories": [],
                    "emotional_priority": "comfort",
                    "open_loops": [],
                }
            )
            stage2 = Stage2Result.from_dict(
                {
                    "subject": "今夜先缓一缓",
                    "body": LONG_BODY,
                    "character_episode": {
                        "summary": "夜里仍记挂着你的近况。",
                        "continuity_value": "记得你这阵子的疲惫。",
                    },
                    "active_arc_update_suggestion": {
                        "action": "none",
                        "content": "",
                    },
                    "scene_card": {
                        "visual_style": "二次元插画",
                        "location": "璃月港临水长阶",
                        "action": "夜里整理文书",
                        "key_object": "折起的公文",
                        "time": "入夜后",
                        "mood": "克制而安静的挂念",
                        "camera_distance": "medium",
                    },
                }
            )
            pipeline = PipelineService(
                settings,
                dependencies=PipelineDependencies(
                    inbound_client=inbound_client,
                    outbound_client=FakeOutboundClient(),
                    ai_client=FakeAIClient(stage1=stage1, stage2=stage2),
                    state_store=store,
                    memory_manager=memory_manager,
                ),
            )

            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                outcome = pipeline.run_once()

            self.assertTrue(outcome.success)
            self.assertEqual(inbound_client.calls[0]["since_uid"], 0)
            self.assertEqual(inbound_client.calls[0]["received_since"], (self.fixed_now - timedelta(days=1)).date())

    def test_non_allowlist_scan_advances_seen_cursor_without_consuming(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            pipeline, store, _outbound_client = self._build_pipeline(root)
            inbound_client = FakeInboundClient(
                [build_raw_email(uid=4, from_email="spam@example.com", message_id="spam-4@example.com")]
            )
            pipeline.dependencies.inbound_client = inbound_client

            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                outcome = pipeline.run_once()

            self.assertTrue(outcome.success)
            self.assertEqual(inbound_client.calls[0]["since_uid"], 0)
            self.assertEqual(store.get_last_seen_imap_uid(), 4)
            self.assertEqual(store.get_last_consumed_imap_uid(), 0)
            self.assertEqual(store.list_unconsumed_inbound(), [])

            next_client = FakeInboundClient([])
            pipeline.dependencies.inbound_client = next_client
            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now + timedelta(minutes=5)):
                pipeline.run_once()

            self.assertEqual(next_client.calls[0]["since_uid"], 4)

    def test_allowlist_message_in_middle_of_seen_range_is_processed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            pipeline, store, outbound_client = self._build_pipeline(root)
            pipeline.dependencies.inbound_client = FakeInboundClient(
                [
                    build_raw_email(uid=120, from_email="user@example.com", message_id="user-120@example.com"),
                    build_raw_email(uid=200, from_email="spam@example.com", message_id="spam-200@example.com"),
                ]
            )

            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                outcome = pipeline.run_once()

            self.assertTrue(outcome.success)
            self.assertEqual(store.get_last_seen_imap_uid(), 200)
            self.assertEqual(store.get_last_consumed_imap_uid(), 120)
            self.assertEqual(store.list_unconsumed_inbound(), [])
            self.assertEqual(len(outbound_client.sent_messages), 1)

    def test_first_run_cutoff_skips_backlog_and_advances_seen_cursor(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            pipeline, store, _outbound_client = self._build_pipeline(root)
            pipeline.dependencies.inbound_client = FakeInboundClient(
                [
                    build_raw_email(
                        uid=7,
                        from_email="user@example.com",
                        message_id="old-user@example.com",
                        date_header="Mon, 30 Mar 2026 20:00:00 -0700",
                    )
                ]
            )

            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                outcome = pipeline.run_once()

            self.assertTrue(outcome.success)
            self.assertEqual(store.get_last_seen_imap_uid(), 7)
            self.assertEqual(store.get_last_consumed_imap_uid(), 0)
            self.assertEqual(store.list_unconsumed_inbound(), [])

    def test_unconsumed_local_inbound_is_processed_after_seen_cursor_advances(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            config_path = root / "config.yaml"
            config_text = config_path.read_text(encoding="utf-8")
            config_path.write_text(
                config_text.replace(
                    '  allowlist_senders:\n    - "user@example.com"',
                    '  allowlist_senders:\n    - "user@example.com"\n    - "friend@example.com"',
                ),
                encoding="utf-8",
            )
            pipeline, store, outbound_client = self._build_pipeline(root)
            first_client = FakeInboundClient(
                [
                    build_raw_email(uid=1, from_email="user@example.com", message_id="msg-user@example.com"),
                    build_raw_email(uid=2, from_email="friend@example.com", message_id="msg-friend@example.com"),
                ]
            )
            pipeline.dependencies.inbound_client = first_client

            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                first_outcome = pipeline.run_once()

            self.assertTrue(first_outcome.success)
            self.assertEqual(store.get_last_seen_imap_uid(), 2)
            self.assertEqual(store.get_last_consumed_imap_uid(), 1)
            self.assertEqual([item.imap_uid for item in store.list_unconsumed_inbound()], [2])

            second_client = FakeInboundClient([])
            pipeline.dependencies.inbound_client = second_client
            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now + timedelta(minutes=5)):
                second_outcome = pipeline.run_once()

            self.assertTrue(second_outcome.success)
            self.assertEqual(second_client.calls[0]["since_uid"], 2)
            self.assertEqual(len(outbound_client.sent_messages), 2)
            self.assertEqual(store.get_last_seen_imap_uid(), 2)
            self.assertEqual(store.get_last_consumed_imap_uid(), 2)
            self.assertEqual(store.list_unconsumed_inbound(), [])

    def test_missing_stage1_required_document_fails_before_ai_call(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            (root / "profiles" / "characters" / "keqing" / "relationships" / "childhood-friends" / "prompt" / "relationship.md").unlink()
            pipeline, _store, _outbound_client = self._build_pipeline(root)

            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                outcome = pipeline.run_once()

            self.assertFalse(outcome.success)
            self.assertEqual(outcome.error_stage, "stage1")
            self.assertIn("Required text document is missing", outcome.message)
            self.assertIn("relationship.md", outcome.message)
            self.assertEqual(pipeline.dependencies.ai_client.stage1_calls, 0)

    def test_missing_stage2_required_document_fails_before_stage2_ai_call(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            (root / "profiles" / "characters" / "keqing" / "prompt" / "persona.md").unlink()
            pipeline, _store, _outbound_client = self._build_pipeline(root)

            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                outcome = pipeline.run_once()

            self.assertFalse(outcome.success)
            self.assertEqual(outcome.error_stage, "stage2")
            self.assertIn("Required text document is missing", outcome.message)
            self.assertIn("persona.md", outcome.message)
            self.assertEqual(pipeline.dependencies.ai_client.stage1_calls, 1)
            self.assertEqual(pipeline.dependencies.ai_client.stage2_calls, 0)

    def test_recorded_outbound_prevents_duplicate_send_after_later_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            failing_pipeline, store, outbound_client = self._build_pipeline(root)
            failing_pipeline.dependencies.ai_client.stage2.active_arc_update_suggestion.action = "update"
            failing_pipeline.dependencies.ai_client.stage2.active_arc_update_suggestion.content = "用户仍在准备考试"
            failing_pipeline.dependencies.memory_manager = FailingCharacterMemoryManager(failing_pipeline.settings)

            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                first_outcome = failing_pipeline.run_once()

            self.assertFalse(first_outcome.success)
            self.assertEqual(first_outcome.error_stage, "pipeline")
            self.assertEqual(len(outbound_client.sent_messages), 1)
            self.assertEqual(len(store.list_unconsumed_inbound()), 1)

            retry_pipeline, _, _ = self._build_pipeline(root, stage1_should_fail=True, stage2_should_fail=True)
            retry_ai_client = retry_pipeline.dependencies.ai_client
            retry_pipeline.dependencies.state_store = store
            retry_pipeline.dependencies.outbound_client = outbound_client

            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                retry_outcome = retry_pipeline.run_once()

            self.assertTrue(retry_outcome.success)
            self.assertEqual(retry_outcome.outbound_message_id, first_outcome.outbound_message_id)
            self.assertEqual(len(outbound_client.sent_messages), 1)
            self.assertEqual(retry_ai_client.stage1_calls, 0)
            self.assertEqual(len(store.list_unconsumed_inbound()), 0)
            self.assertEqual(store.get_last_consumed_imap_uid(), 1)
            character_episode_entries = load_json_file(
                retry_pipeline.settings.documents.character_episode_dir / "2026-03-31.json",
                default=[],
            )
            active_arc_entries = load_entries(retry_pipeline.settings.documents.active_arc)
            self.assertEqual(len(character_episode_entries), 1)
            # The first character observation cannot become an arc before two consecutive days.
            self.assertEqual(active_arc_entries, [])

    def test_reply_run_processes_only_earliest_sender_batch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            config_path = root / "config.yaml"
            config_text = config_path.read_text(encoding="utf-8")
            config_path.write_text(
                config_text.replace(
                    '  allowlist_senders:\n    - "user@example.com"',
                    '  allowlist_senders:\n    - "user@example.com"\n    - "friend@example.com"',
                ),
                encoding="utf-8",
            )
            pipeline, store, outbound_client = self._build_pipeline(root)
            pipeline.dependencies.inbound_client = FakeInboundClient(
                [
                    build_raw_email(uid=1, from_email="user@example.com", message_id="msg-user@example.com"),
                    build_raw_email(uid=2, from_email="friend@example.com", message_id="msg-friend@example.com"),
                ]
            )

            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                outcome = pipeline.run_once()

            self.assertTrue(outcome.success)
            self.assertEqual(len(outbound_client.sent_messages), 1)
            self.assertEqual(pipeline.dependencies.ai_client.stage1_calls, 1)
            inbound_payload = pipeline.dependencies.ai_client.stage1_payloads[0]["inbound_messages"]
            self.assertEqual([item["from"] for item in inbound_payload], ["user@example.com"])
            self.assertEqual([item.imap_uid for item in store.list_unconsumed_inbound()], [2])
            self.assertEqual(store.get_last_consumed_imap_uid(), 1)

    def test_inbound_sender_batch_does_not_rewind_cursor_for_later_uid_group(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            config_path = root / "config.yaml"
            config_text = config_path.read_text(encoding="utf-8")
            config_path.write_text(
                config_text.replace(
                    '  allowlist_senders:\n    - "user@example.com"',
                    '  allowlist_senders:\n    - "user@example.com"\n    - "friend@example.com"',
                ),
                encoding="utf-8",
            )
            pipeline, store, outbound_client = self._build_pipeline(root)
            pipeline.dependencies.inbound_client = FakeInboundClient(
                [
                    build_raw_email(uid=1, from_email="user@example.com", message_id="msg-user-1@example.com"),
                    build_raw_email(uid=2, from_email="friend@example.com", message_id="msg-friend@example.com"),
                    build_raw_email(uid=3, from_email="user@example.com", message_id="msg-user-3@example.com"),
                ]
            )

            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                first_outcome = pipeline.run_once()

            self.assertTrue(first_outcome.success)
            self.assertEqual([item.imap_uid for item in store.list_unconsumed_inbound()], [2])
            self.assertEqual(store.get_last_consumed_imap_uid(), 3)

            pipeline.dependencies.inbound_client = FakeInboundClient([])
            next_now = self.fixed_now + timedelta(minutes=5)
            with patch("dropline.pipeline.now_in_timezone", return_value=next_now):
                second_outcome = pipeline.run_once()

            self.assertTrue(second_outcome.success)
            self.assertEqual(len(outbound_client.sent_messages), 2)
            self.assertEqual([item.imap_uid for item in store.list_unconsumed_inbound()], [])
            self.assertEqual(store.get_last_consumed_imap_uid(), 3)

    def test_validate_inbound_batch_rejects_multiple_senders_defensively(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            pipeline, _, _ = self._build_pipeline(root)
            context = RunContext(
                now=self.fixed_now,
                run_id="run-defensive-validation",
                mode="reply",
                batch_id="batch-defensive-validation",
                inbound_messages=[
                    NormalizedInboundMessage(
                        message_id="<msg-user@example.com>",
                        imap_uid=1,
                        from_email="user@example.com",
                        subject="user",
                        received_at="2026-03-31T21:42:10+08:00",
                        body_text="user",
                        body_html_present=False,
                        attachments=[],
                    ),
                    NormalizedInboundMessage(
                        message_id="<msg-friend@example.com>",
                        imap_uid=2,
                        from_email="friend@example.com",
                        subject="friend",
                        received_at="2026-03-31T21:43:10+08:00",
                        body_text="friend",
                        body_html_present=False,
                        attachments=[],
                    ),
                ],
            )

            with self.assertRaisesRegex(ModelValidationError, "multiple senders"):
                pipeline._validate_inbound_batch(context)

    def test_second_run_filters_same_day_backlog_before_first_outbound(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            store = StateStore(settings)
            memory_manager = MemoryManager(settings)
            first_inbound_client = FakeInboundClient(
                [build_raw_email(uid=1, from_email="user@example.com", message_id="old@example.com")]
            )
            stage1 = Stage1Result.from_dict(
                {
                    "user_digest": {
                        "main_event": "今天没有收到新的来信。",
                        "state": "适合主动维系联系",
                        "possible_needs": ["陪伴"],
                    },
                    "candidate_memories": [],
                    "emotional_priority": "companionship",
                    "open_loops": [],
                }
            )
            stage2 = Stage2Result.from_dict(
                {
                    "subject": "今夜先缓一缓",
                    "body": LONG_BODY,
                    "character_episode": {
                        "summary": "夜里仍记挂着你的近况。",
                        "continuity_value": "记得你这阵子的疲惫。",
                    },
                    "active_arc_update_suggestion": {
                        "action": "none",
                        "content": "",
                    },
                    "scene_card": {
                        "visual_style": "二次元插画",
                        "location": "璃月港临水长阶",
                        "action": "夜里整理文书",
                        "key_object": "折起的公文",
                        "time": "入夜后",
                        "mood": "克制而安静的挂念",
                        "camera_distance": "medium",
                    },
                }
            )
            pipeline = PipelineService(
                settings,
                dependencies=PipelineDependencies(
                    inbound_client=first_inbound_client,
                    outbound_client=FakeOutboundClient(),
                    ai_client=FakeAIClient(stage1=stage1, stage2=stage2),
                    state_store=store,
                    memory_manager=memory_manager,
                ),
            )

            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                first_outcome = pipeline.run_once()

            self.assertTrue(first_outcome.success)
            self.assertEqual(first_inbound_client.calls, [])

            pipeline.dependencies.inbound_client = FakeInboundClient(
                [
                    build_raw_email(
                        uid=1,
                        from_email="user@example.com",
                        message_id="old@example.com",
                        date_header="Tue, 31 Mar 2026 21:30:00 -0700",
                    ),
                    build_raw_email(
                        uid=2,
                        from_email="user@example.com",
                        message_id="new@example.com",
                        date_header="Tue, 31 Mar 2026 22:30:00 -0700",
                    ),
                ]
            )
            second_now = self.fixed_now + timedelta(hours=1)
            with patch("dropline.pipeline.now_in_timezone", return_value=second_now):
                second_outcome = pipeline.run_once()

            self.assertTrue(second_outcome.success)
            self.assertEqual(pipeline.dependencies.ai_client.stage1_payloads[-1]["inbound_messages"][0]["message_id"], "<new@example.com>")
            self.assertEqual(store.get_last_consumed_imap_uid(), 2)

    def test_pending_outbound_reuses_raw_message_after_sent_mark_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            store = FailingOutboundRecordStore(settings)
            self._prime_non_first_run(root, store)
            store.fail_sent_marks = True
            outbound_client = FakeOutboundClient()
            pipeline, _, _ = self._build_pipeline(root)
            pipeline.dependencies.state_store = store
            pipeline.dependencies.outbound_client = outbound_client

            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                first_outcome = pipeline.run_once()

            self.assertFalse(first_outcome.success)
            self.assertEqual(first_outcome.error_stage, "smtp")
            self.assertEqual(len(outbound_client.sent_messages), 1)
            first_sent_message_id = outbound_client.sent_messages[0]["Message-ID"]
            self.assertEqual(first_outcome.outbound_message_id, first_sent_message_id)
            pending_outbound = store.get_outbound_message_for_batch(first_outcome.batch_id)
            self.assertIsNotNone(pending_outbound)
            self.assertEqual(pending_outbound.delivery_status, "pending")
            self.assertEqual(len(store.list_unconsumed_inbound()), 1)

            store.fail_sent_marks = False
            retry_pipeline, _, _ = self._build_pipeline(root)
            retry_pipeline.dependencies.state_store = store
            retry_pipeline.dependencies.outbound_client = outbound_client
            retry_pipeline.dependencies.ai_client.stage1_should_fail = True
            retry_pipeline.dependencies.ai_client.stage2_should_fail = True

            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                retry_outcome = retry_pipeline.run_once()

            self.assertTrue(retry_outcome.success)
            self.assertEqual(len(outbound_client.sent_messages), 2)
            self.assertEqual(outbound_client.sent_messages[1]["Message-ID"], first_sent_message_id)
            self.assertEqual(retry_pipeline.dependencies.ai_client.stage1_calls, 0)
            self.assertEqual(retry_pipeline.dependencies.ai_client.stage2_calls, 0)
            sent_outbound = store.get_outbound_message_for_batch(retry_outcome.batch_id)
            self.assertIsNotNone(sent_outbound)
            self.assertEqual(sent_outbound.delivery_status, "sent")
            self.assertEqual(len(store.list_unconsumed_inbound()), 0)

    def test_pending_outbound_record_failure_does_not_send_or_consume(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            store = FailingOutboundRecordStore(settings)
            self._prime_non_first_run(root, store)
            store.fail_pending_records = True
            outbound_client = FakeOutboundClient()
            pipeline, _, _ = self._build_pipeline(root)
            pipeline.dependencies.state_store = store
            pipeline.dependencies.outbound_client = outbound_client

            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                outcome = pipeline.run_once()

            self.assertFalse(outcome.success)
            self.assertEqual(outcome.error_stage, "smtp")
            self.assertEqual(len(outbound_client.sent_messages), 0)
            self.assertIsNone(store.get_outbound_message_for_batch(outcome.batch_id))
            self.assertEqual(len(store.list_unconsumed_inbound()), 1)

    def test_prepare_run_failure_returns_failed_outcome_without_crashing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            store = FailingInitializeStateStore(settings)
            memory_manager = MemoryManager(settings)
            stage1 = Stage1Result.from_dict(
                {
                    "user_digest": {"main_event": "", "state": "", "possible_needs": []},
                    "candidate_memories": [],
                    "emotional_priority": "comfort",
                    "open_loops": [],
                }
            )
            stage2 = Stage2Result.from_dict(
                {
                    "subject": "今夜先缓一缓",
                    "body": LONG_BODY,
                    "character_episode": {
                        "summary": "夜里仍记挂着你的近况。",
                        "continuity_value": "记得你这阵子的疲惫。",
                    },
                    "active_arc_update_suggestion": {
                        "action": "none",
                        "content": "",
                    },
                    "scene_card": {
                        "visual_style": "二次元插画",
                        "location": "璃月港临水长阶",
                        "action": "夜里整理文书",
                        "key_object": "折起的公文",
                        "time": "入夜后",
                        "mood": "克制而安静的挂念",
                        "camera_distance": "medium",
                    },
                }
            )
            pipeline = PipelineService(
                settings,
                dependencies=PipelineDependencies(
                    inbound_client=FakeInboundClient([]),
                    outbound_client=FakeOutboundClient(),
                    ai_client=FakeAIClient(stage1=stage1, stage2=stage2),
                    state_store=store,
                    memory_manager=memory_manager,
                ),
            )

            outcome = pipeline.run_once()

            self.assertFalse(outcome.success)
            self.assertEqual(outcome.error_stage, "prepare")
            self.assertIn("initialize failed", outcome.message)
            self.assertEqual(pipeline.dependencies.ai_client.stage1_calls, 0)

    def test_redelivered_message_id_consumes_new_uid_without_resending(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            pipeline, store, outbound = self._build_pipeline(root, image_enabled=False)
            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                first = pipeline.run_once()
            self.assertTrue(first.success)
            pipeline.dependencies.inbound_client.messages.append(build_raw_email(
                uid=2, from_email="user@example.com", message_id="msg-1@example.com",
            ))
            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now + timedelta(minutes=1)):
                second = pipeline.run_once()
            self.assertTrue(second.success, second.message)
            self.assertEqual(len(outbound.sent_messages), 1)
            self.assertEqual(pipeline.dependencies.ai_client.stage1_calls, 1)
            self.assertEqual(store.get_last_consumed_imap_uid(), 2)
            self.assertEqual(store.count_unconsumed_inbound(), 0)

    def test_generation_or_send_failure_leaves_all_memory_unchanged(self) -> None:
        for failure in ("stage2", "image", "smtp"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as tmp_dir:
                root = Path(tmp_dir)
                create_test_repo(root)
                pipeline, _, outbound = self._build_pipeline(
                    root, stage2_should_fail=failure == "stage2", image_should_fail=failure == "image",
                )
                outbound.should_fail = failure == "smtp"
                pipeline.dependencies.ai_client.stage1.candidate_memories = [CandidateMemory(
                    content="用户喜欢夜跑", type="user_profile", confidence=.95, durability="stable",
                    evidence="请记住我喜欢夜跑", source_message_id="<msg-1@example.com>",
                    source_date="2026-03-31",
                )]
                docs = pipeline.settings.documents
                def snapshot():
                    return {
                        str(path): path.read_bytes()
                        for directory in (docs.user_profile.parent, docs.user_episode_dir, docs.character_episode_dir)
                        for path in directory.glob("*.json")
                    }
                before = snapshot()
                with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                    outcome = pipeline.run_once()
                self.assertFalse(outcome.success)
                self.assertEqual(outcome.error_stage, failure)
                self.assertEqual(snapshot(), before)

    def test_recovery_finishes_original_batch_before_fetching_new_mail(self) -> None:
        for pending in (False, True):
            with self.subTest(pending=pending), tempfile.TemporaryDirectory() as tmp_dir:
                root = Path(tmp_dir)
                create_test_repo(root)
                pipeline, store, outbound = self._build_pipeline(root, image_enabled=False)
                if pending:
                    outbound.should_fail = True
                else:
                    pipeline.dependencies.memory_manager = FailingCharacterMemoryManager(pipeline.settings)
                with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                    first = pipeline.run_once()
                self.assertFalse(first.success)
                pipeline.dependencies.inbound_client.messages.append(build_raw_email(
                    uid=2, from_email="user@example.com", message_id="msg-2@example.com",
                ))
                pipeline.dependencies.memory_manager = MemoryManager(pipeline.settings)
                outbound.should_fail = False
                pipeline.dependencies.ai_client.stage1_should_fail = True
                with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now + timedelta(days=1)):
                    recovered = pipeline.run_once()
                self.assertTrue(recovered.success, recovered.message)
                self.assertEqual(recovered.batch_id, first.batch_id)
                self.assertEqual(len(outbound.sent_messages), 1)
                self.assertEqual(len(pipeline.dependencies.inbound_client.calls), 1)
                self.assertEqual(store.get_last_consumed_imap_uid(), 1)
                self.assertIsNone(store.get_unfinished_outbound_message())
                self.assertEqual(store.get_run(first.run_id).status, "success")
                self.assertEqual(len(load_json_file(
                    pipeline.settings.documents.character_episode_dir / "2026-03-31.json", default=[],
                )), 1)
                pipeline.dependencies.ai_client.stage1_should_fail = False
                with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now + timedelta(days=1, minutes=1)):
                    next_run = pipeline.run_once()
                self.assertTrue(next_run.success, next_run.message)
                self.assertEqual(store.get_last_consumed_imap_uid(), 2)
                self.assertEqual(
                    [item["message_id"] for item in pipeline.dependencies.ai_client.stage1_payloads[-1]["inbound_messages"]],
                    ["<msg-2@example.com>"],
                )

    def test_hard_interrupt_at_delivery_checkpoints_is_recoverable(self) -> None:
        for point in ("pending", "smtp", "sent"):
            with self.subTest(point=point), tempfile.TemporaryDirectory() as tmp_dir:
                root = Path(tmp_dir)
                create_test_repo(root)
                pipeline, store, outbound = self._build_pipeline(root, image_enabled=False)
                target = outbound if point == "smtp" else store
                method = {"pending": "record_pending_outbound_message", "smtp": "send", "sent": "mark_outbound_message_sent"}[point]
                original = getattr(target, method)
                def interrupted(*args, **kwargs):
                    original(*args, **kwargs)
                    raise KeyboardInterrupt("simulated process termination")
                with patch.object(target, method, side_effect=interrupted):
                    with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                        with self.assertRaises(KeyboardInterrupt):
                            pipeline.run_once()
                unfinished = store.get_unfinished_outbound_message()
                checkpoint = store.get_run(unfinished.run_id)
                self.assertTrue(Path(checkpoint.stage1_path).is_file())
                self.assertTrue(Path(checkpoint.stage2_path).is_file())
                with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now + timedelta(minutes=1)):
                    recovered = pipeline.run_once()
                self.assertTrue(recovered.success, recovered.message)
                self.assertEqual(len(outbound.sent_messages), 2 if point == "smtp" else 1)
                self.assertEqual(len({message["Message-ID"] for message in outbound.sent_messages}), 1)
                self.assertEqual(store.count_unconsumed_inbound(), 0)
                self.assertIsNone(store.get_unfinished_outbound_message())

    def test_pending_recovery_validates_archive_before_resending(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            pipeline, store, outbound = self._build_pipeline(root, image_enabled=False)
            outbound.should_fail = True
            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                first = pipeline.run_once()
            Path(store.get_run(first.run_id).stage2_path).unlink()
            outbound.should_fail = False
            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                recovered = pipeline.run_once()
            self.assertFalse(recovered.success)
            self.assertEqual(len(outbound.sent_messages), 0)

    def test_partial_memory_or_database_completion_recovers_without_resending(self) -> None:
        def build(root):
            create_test_repo(root)
            pipeline, store, outbound = self._build_pipeline(root, image_enabled=False)
            pipeline.dependencies.ai_client.stage1.candidate_memories = [CandidateMemory(
                content="用户喜欢夜跑", type="user_profile", confidence=.95, durability="stable",
                evidence="请记住我喜欢夜跑", source_message_id="<msg-1@example.com>",
                source_date="2026-03-31",
            )]
            return pipeline, store, outbound

        def snapshot(pipeline):
            docs = pipeline.settings.documents
            return {
                str(path.relative_to(docs.session_root)): path.read_bytes()
                for directory in (docs.user_profile.parent, docs.user_episode_dir, docs.character_episode_dir)
                for path in directory.glob("*.json")
            }

        with tempfile.TemporaryDirectory() as tmp_dir:
            baseline, _, _ = build(Path(tmp_dir))
            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                self.assertTrue(baseline.run_once().success)
            expected = snapshot(baseline)

        for point in ("memory", "sqlite"):
            with self.subTest(point=point), tempfile.TemporaryDirectory() as tmp_dir:
                pipeline, store, outbound = build(Path(tmp_dir))
                if point == "memory":
                    def interrupted_write(path, payload):
                        write_json_file(path, payload)
                        if path == pipeline.settings.documents.user_profile:
                            raise KeyboardInterrupt("stopped after one memory file")
                    with patch("dropline.memory.write_json_file", side_effect=interrupted_write):
                        with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                            with self.assertRaises(KeyboardInterrupt):
                                pipeline.run_once()
                else:
                    with sqlite3.connect(pipeline.settings.storage.sqlite_path) as conn:
                        conn.execute("CREATE TRIGGER fail_completion BEFORE UPDATE OF status ON runs "
                                     "WHEN NEW.status = 'success' BEGIN SELECT RAISE(ABORT, 'commit fault'); END")
                    with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                        self.assertFalse(pipeline.run_once().success)
                    with sqlite3.connect(pipeline.settings.storage.sqlite_path) as conn:
                        conn.execute("DROP TRIGGER fail_completion")
                self.assertEqual(store.count_unconsumed_inbound(), 1)
                self.assertEqual(store.get_last_consumed_imap_uid(), 0)
                with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now + timedelta(days=1)):
                    recovered = pipeline.run_once()
                self.assertTrue(recovered.success, recovered.message)
                self.assertEqual(len(outbound.sent_messages), 1)
                self.assertEqual(store.count_unconsumed_inbound(), 0)
                self.assertEqual(snapshot(pipeline), expected)

    def test_unknown_candidate_source_is_rejected_before_delivery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            pipeline, _, outbound = self._build_pipeline(root, image_enabled=False)
            pipeline.dependencies.ai_client.stage1.candidate_memories = [CandidateMemory(
                content="invented", type="user_profile", confidence=.95, durability="stable",
                evidence="remember", source_message_id="<not-in-batch>",
            )]
            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                outcome = pipeline.run_once()
            self.assertFalse(outcome.success)
            self.assertEqual(outcome.error_stage, "validation")
            self.assertEqual(len(outbound.sent_messages), 0)

    def test_imap_failure_does_not_advance_cursor_or_send(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            pipeline, store, outbound = self._build_pipeline(root)
            store.set_last_seen_imap_uid(20)
            with patch.object(pipeline.dependencies.inbound_client, "fetch_since", side_effect=RuntimeError("Failed to fetch UID 21")):
                with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                    outcome = pipeline.run_once()
            self.assertFalse(outcome.success)
            self.assertEqual(outcome.error_stage, "imap")
            self.assertEqual(store.get_last_seen_imap_uid(), 20)
            self.assertEqual(len(outbound.sent_messages), 0)

    def _record_consumed_user_letter(self, root: Path, store: StateStore, received_at: str) -> None:
        store.upsert_inbound_message(
            NormalizedInboundMessage(
                message_id="<old-letter@example.com>", imap_uid=900, from_email="user@example.com",
                subject="old", received_at=received_at, body_text="很久以前的信", body_html_present=False,
                attachments=[], thread_message_id=None,
            ),
            raw_path=root / "old-letter.eml",
        )
        with sqlite3.connect(store.settings.storage.sqlite_path) as conn:
            conn.execute("UPDATE inbound_messages SET consumed_batch_id = 'batch-old' WHERE imap_uid = 900")

    def _build_silent_user_pipeline(self, root: Path, *, new_mail: bool):
        pipeline, store, outbound = self._build_pipeline(root)
        # 2026-03-21 in America/Los_Angeles: ten days of silence; the bootstrap letter went out yesterday.
        self._record_consumed_user_letter(root, store, "2026-03-21T21:00:00+08:00")
        if not new_mail:
            pipeline.dependencies.inbound_client = FakeInboundClient([])
        return pipeline, store, outbound

    def test_silence_cadence_skips_initiative_without_side_effects(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            pipeline, store, outbound = self._build_silent_user_pipeline(root, new_mail=False)
            docs = pipeline.settings.documents

            def snapshot():
                return {
                    str(path): path.read_bytes()
                    for directory in (docs.user_profile.parent, docs.user_episode_dir, docs.character_episode_dir)
                    for path in directory.glob("*.json")
                }

            before = snapshot()
            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                outcome = pipeline.run_once()

            self.assertTrue(outcome.success)
            self.assertTrue(outcome.skipped)
            self.assertEqual(outcome.mode, "initiative")
            self.assertEqual(store.get_run(outcome.run_id).status, "skipped")
            self.assertEqual(pipeline.dependencies.ai_client.stage1_calls, 0)
            self.assertEqual(outbound.sent_messages, [])
            self.assertEqual([item.message_id for item in store.list_recent_outbound_messages()], ["<bootstrap@example.com>"])
            self.assertEqual(snapshot(), before)

    def test_silence_cadence_does_not_delay_replies(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            pipeline, _, outbound = self._build_silent_user_pipeline(root, new_mail=True)
            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                outcome = pipeline.run_once()

            self.assertTrue(outcome.success)
            self.assertFalse(outcome.skipped)
            self.assertEqual(outcome.mode, "reply")
            self.assertEqual(len(outbound.sent_messages), 1)

    def test_stage2_payload_reports_letter_gaps_excluding_current_batch(self) -> None:
        for new_mail, mode in ((True, "reply"), (False, "initiative")):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp_dir:
                root = Path(tmp_dir)
                create_test_repo(root)
                pipeline, _, _ = self._build_silent_user_pipeline(root, new_mail=new_mail)
                with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                    outcome = pipeline.run_once(respect_cadence=False)

                self.assertEqual(outcome.mode, mode)
                payload = pipeline.dependencies.ai_client.stage2_payloads[0]
                self.assertEqual(list(payload)[:3], ["mode", "days_since_last_user_letter", "days_since_last_character_letter"])
                self.assertEqual(payload["days_since_last_user_letter"], 10)
                self.assertEqual(payload["days_since_last_character_letter"], 1)

    def test_stage2_payload_letter_gaps_are_null_without_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            pipeline, _, _ = self._build_pipeline(root)
            with sqlite3.connect(pipeline.settings.storage.sqlite_path) as conn:
                conn.execute("DELETE FROM outbound_messages")
            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                pipeline.run_once()

            payload = pipeline.dependencies.ai_client.stage2_payloads[0]
            self.assertIsNone(payload["days_since_last_user_letter"])
            self.assertIsNone(payload["days_since_last_character_letter"])

    def test_run_without_cadence_writes_initiative_despite_silence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            pipeline, store, outbound = self._build_silent_user_pipeline(root, new_mail=False)
            with patch("dropline.pipeline.now_in_timezone", return_value=self.fixed_now):
                outcome = pipeline.run_once(respect_cadence=False)

            self.assertTrue(outcome.success)
            self.assertFalse(outcome.skipped)
            self.assertEqual(outcome.mode, "initiative")
            self.assertEqual(store.get_run(outcome.run_id).status, "success")
            self.assertEqual(len(outbound.sent_messages), 1)


if __name__ == "__main__":
    unittest.main()
