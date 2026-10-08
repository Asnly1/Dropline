"""Opt-in acceptance: DROPLINE_ANTIGRAVITY_LIVE=1; synthetic data, no real mail."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from dropline.config import CLI_DEFAULTS
from dropline.llm import build_ai_client
from tests import test_pipeline as pipeline_fixtures
from tests.helpers import create_test_repo
from tests.test_antigravity_cli import antigravity_settings


@unittest.skipUnless(os.environ.get("DROPLINE_ANTIGRAVITY_LIVE") == "1",
                     "set DROPLINE_ANTIGRAVITY_LIVE=1 to use real Antigravity quota")
class AntigravityCLILiveTests(unittest.TestCase):
    def test_profiles_and_text_pipeline_with_minimal_path_and_fake_mail(self) -> None:
        explicit = os.environ.get("DROPLINE_ANTIGRAVITY_EXECUTABLE")
        if explicit:
            self.assertTrue(Path(explicit).is_absolute(), "DROPLINE_ANTIGRAVITY_EXECUTABLE must be an absolute path")
        executable = explicit or shutil.which("agy")
        self.assertIsNotNone(executable, "install Antigravity CLI or set DROPLINE_ANTIGRAVITY_EXECUTABLE")
        executable = str(Path(executable).resolve())
        with tempfile.TemporaryDirectory(prefix="dropline-antigravity-live-") as temp:
            root = Path(temp)
            create_test_repo(root)
            pipeline, store, outbound = pipeline_fixtures.PipelineTests()._build_pipeline(
                root, image_enabled=False, include_scene_card=False,
            )
            settings = antigravity_settings(pipeline.settings, replace(CLI_DEFAULTS["antigravity_cli"], executable=executable))
            pipeline.settings = settings
            self.assertIsInstance(pipeline.dependencies.inbound_client, pipeline_fixtures.FakeInboundClient)
            self.assertIsInstance(outbound, pipeline_fixtures.FakeOutboundClient)
            minimal_path = os.defpath if os.name == "nt" else "/usr/bin:/bin"
            with patch.dict(os.environ, {"PATH": minimal_path}), \
                 patch("dropline.pipeline.now_in_timezone", return_value=pipeline_fixtures.PipelineTests.fixed_now):
                client = build_ai_client(settings)
                pipeline.dependencies.ai_client = client
                character = client.generate_character_profile(work_title="原神", character_name="刻晴")
                self.assertTrue(character.persona)
                relationship = client.generate_relationship_profile(
                    character_name="刻晴", character_prompt_docs={"persona": json.dumps(character.persona.to_dict(), ensure_ascii=False)},
                    relationship_name="青梅竹马", relationship_description="自幼相识，久别重逢的朋友。",
                )
                self.assertTrue(relationship.relationship_tone)
                outcome = pipeline.run_once()
            self.assertTrue(outcome.success, str(outcome))
            run_dir = settings.documents.session_archive_dir / "2026-03-31" / outcome.run_id
            self.assertTrue((run_dir / "stage1.json").is_file())
            stage2 = json.loads((run_dir / "stage2.json").read_text(encoding="utf-8"))
            self.assertTrue(stage2["body"].strip())
            self.assertIsNone(stage2.get("scene_card"))
            self.assertFalse((run_dir / "scene.png").exists())
            self.assertEqual(len(outbound.sent_messages), 1)
            self.assertFalse(any(part.get_content_maintype() == "image" for part in outbound.sent_messages[0].walk()))
            self.assertEqual(store.get_last_consumed_imap_uid(), 1)
            self.assertTrue((settings.documents.character_episode_dir / "2026-03-31.json").is_file())
