from __future__ import annotations

import base64
import io
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from dropline.demo import _run_round, run_demo
from dropline.letter_plan import LetterPlan
from dropline.models import GeneratedImage, RunOutcome, Stage1Result, Stage2Result

from tests.helpers import create_test_repo


PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9lJawAAAAASUVORK5CYII="
)
STAGE1 = {
    "user_digest": {"main_event": "近况", "state": "平静", "possible_needs": ["回应"]},
    "candidate_memories": [],
    "emotional_priority": "companionship",
    "open_loops": [],
}
STAGE2 = {
    "subject": "见字如晤",
    "body": "今夜整理完文书，想起许久未与你通信。",
    "character_episode": {"summary": "夜里写信。", "continuity_value": "重新开始通信。"},
    "active_arc_update_suggestion": {"action": "none", "content": ""},
    "scene_card": {
        "visual_style": "二次元插画",
        "location": "璃月港临水长阶",
        "action": "夜里整理文书",
        "key_object": "折起的公文",
        "time": "入夜后",
        "mood": "安静",
        "camera_distance": "medium",
    },
}


class FakeAIClient:
    def __init__(self) -> None:
        self.settings = []
        self.stage1_payloads: list[dict] = []

    def __call__(self, settings):
        self.settings.append(settings)
        return self

    def generate_stage1(self, payload: dict, images=()) -> Stage1Result:
        self.stage1_payloads.append(payload)
        return Stage1Result.from_dict(STAGE1)

    def generate_stage2(self, payload: dict, images=()) -> Stage2Result:
        return Stage2Result.from_dict(STAGE2)

    def generate_image(self, scene_card) -> GeneratedImage:
        return GeneratedImage(prompt_text="scene prompt", image_bytes=PNG_BYTES)


class DemoTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        create_test_repo(self.root)
        self.ai = FakeAIClient()
        self.output = io.StringIO()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run(self, **kwargs) -> int:
        # The reply round's batch id comes from a random Message-ID; pin the form so it always draws a scene image.
        with patch("dropline.pipeline.choose_letter_plan", return_value=LetterPlan()):
            return run_demo(str(self.root / "config.yaml"), output=self.output, ai_client_factory=self.ai, **kwargs)

    def _write_reply(self) -> str:
        path = self.root / "reply.txt"
        path.write_text("Subject: 回信\n\n收到你的信了，最近一切都好。\n", encoding="utf-8")
        return str(path)

    def test_initiative_only_writes_page_images_and_archive(self) -> None:
        self.assertEqual(self._run(), 0)

        (out,) = (self.root / "demo_output").iterdir()
        page = (out / "index.html").read_text(encoding="utf-8")
        self.assertIn(STAGE2["body"], page)
        self.assertIn("scene_card", page)
        self.assertEqual(len(self.ai.stage1_payloads), 1)
        self.assertEqual(self.ai.stage1_payloads[0]["mode"], "initiative")
        (image,) = (out / "img").iterdir()
        self.assertEqual(image.read_bytes(), PNG_BYTES)
        self.assertTrue(list((out / "archive").glob("*/*/stage2.json")))
        self.assertTrue(self.output.getvalue().rstrip().endswith(f"{out.name}/index.html"))

    def test_reply_runs_second_round_in_reply_mode_after_first_letter(self) -> None:
        self.assertEqual(self._run(reply_path=self._write_reply()), 0)

        first, second = self.ai.stage1_payloads
        self.assertEqual([first["mode"], second["mode"]], ["initiative", "reply"])
        (inbound,) = second["inbound_messages"]
        self.assertEqual(inbound["subject"], "回信")
        self.assertGreater(
            datetime.fromisoformat(inbound["received_at"]), datetime.fromisoformat(first["generated_at"])
        )
        (out,) = (self.root / "demo_output").iterdir()
        page = (out / "index.html").read_text(encoding="utf-8")
        self.assertEqual(page.count('class="letter character"'), 2)
        self.assertIn("收到你的信了", page)
        self.assertIn(f"Re: {STAGE2['subject']}", page)
        self.assertEqual(len(list((out / "img").iterdir())), 2)
        for path in out.rglob("*"):
            if path.is_file():
                self.assertNotIn(b"character@example.com", path.read_bytes(), path)

    def test_leaves_repo_state_untouched_and_removes_temp_session(self) -> None:
        reply_path = self._write_reply()
        before = {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()}

        self.assertEqual(self._run(reply_path=reply_path), 0)

        after = {
            path: path.read_bytes()
            for path in self.root.rglob("*")
            if path.is_file() and "demo_output" not in path.relative_to(self.root).parts
        }
        self.assertEqual(after, before)
        self.assertFalse((self.root / "state.db").exists())
        (demo_settings,) = self.ai.settings
        self.assertFalse(demo_settings.repo_root.exists())

    def test_without_active_profile_picks_default_character_by_language(self) -> None:
        (self.root / "profiles" / "active.json").unlink()
        with self.assertRaisesRegex(ValueError, "刻晴"):
            self._run()

        config_path = self.root / "config.yaml"
        config_path.write_text(
            config_path.read_text(encoding="utf-8").replace('language: "简体中文"', 'language: "English"'),
            encoding="utf-8",
        )
        self.assertEqual(self._run(), 0)
        (demo_settings,) = self.ai.settings
        self.assertEqual(demo_settings.active_profile.character.slug, "keqing")
        self.assertEqual(demo_settings.active_profile.relationship.slug, "childhood-friends")


    def test_out_refuses_unrelated_directory_and_reuses_demo_directory(self) -> None:
        unrelated = self.root / "notes"
        unrelated.mkdir()
        (unrelated / "todo.txt").write_text("keep me", encoding="utf-8")
        self.assertEqual(self._run(out_dir=str(unrelated)), 1)
        self.assertEqual([path.name for path in unrelated.iterdir()], ["todo.txt"])
        self.assertEqual((unrelated / "todo.txt").read_text(encoding="utf-8"), "keep me")
        self.assertEqual(self.ai.settings, [])

        reused = self.root / "demo"
        self.assertEqual(self._run(out_dir=str(reused)), 0)
        self.assertEqual(self._run(out_dir=str(reused)), 0)
        self.assertEqual(len(self.ai.settings), 2)

    def test_run_round_rejects_unexpected_mode(self) -> None:
        class InitiativeService:
            def run_once(self, *, respect_cadence: bool = True) -> RunOutcome:
                return RunOutcome(success=True, run_id="run-1", mode="initiative", batch_id="initiative-1")

        self.assertFalse(_run_round(InitiativeService(), "reply", self.output))
        self.assertIn("expected a reply run", self.output.getvalue())

    def test_missing_llm_settings_stop_before_any_model_call(self) -> None:
        config_path = self.root / "config.yaml"
        config_path.write_text(
            config_path.read_text(encoding="utf-8").replace(
                'api_key: "test-openai-key"', 'api_key: "REPLACE_ME_OPENAI_API_KEY"'
            ),
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "Missing required LLM settings: openai.api_key"):
            self._run()
        self.assertEqual(self.ai.settings, [])
        self.assertFalse((self.root / "demo_output").exists())

if __name__ == "__main__":
    unittest.main()
