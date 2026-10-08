"""Opt-in acceptance: DROPLINE_CODEX_LIVE=1; uses synthetic mail and never sends it."""
from __future__ import annotations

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
from tests.test_codex_cli import codex_settings


@unittest.skipUnless(os.environ.get("DROPLINE_CODEX_LIVE") == "1", "set DROPLINE_CODEX_LIVE=1 to use real Codex quota")
class CodexCLILiveTests(unittest.TestCase):
    def test_two_stages_and_image_with_minimal_path_and_fake_mail(self) -> None:
        explicit = os.environ.get("DROPLINE_CODEX_EXECUTABLE")
        if explicit:
            self.assertTrue(Path(explicit).is_absolute(), "DROPLINE_CODEX_EXECUTABLE must be an absolute path")
        executable = explicit or shutil.which("codex")
        self.assertIsNotNone(executable, "install Codex CLI or set DROPLINE_CODEX_EXECUTABLE")
        executable = str(Path(executable).resolve())
        with tempfile.TemporaryDirectory(prefix="dropline-codex-live-") as temp:
            root = Path(temp)
            create_test_repo(root)
            pipeline, store, outbound = pipeline_fixtures.PipelineTests()._build_pipeline(root)
            settings = codex_settings(pipeline.settings, replace(
                CLI_DEFAULTS["codex_cli"], executable=executable, codex_home=os.environ.get("DROPLINE_CODEX_HOME"),
            ))
            pipeline.settings = settings
            self.assertIsInstance(pipeline.dependencies.inbound_client, pipeline_fixtures.FakeInboundClient)
            self.assertIsInstance(outbound, pipeline_fixtures.FakeOutboundClient)
            minimal_path = os.defpath if os.name == "nt" else "/usr/bin:/bin"
            with patch.dict(os.environ, {"PATH": minimal_path}), \
                 patch("dropline.pipeline.now_in_timezone", return_value=pipeline_fixtures.PipelineTests.fixed_now):
                pipeline.dependencies.ai_client = build_ai_client(settings)
                outcome = pipeline.run_once()
            self.assertTrue(outcome.success, str(outcome))
            run_dir = settings.documents.session_archive_dir / "2026-03-31" / outcome.run_id
            self.assertTrue((run_dir / "stage1.json").is_file())
            self.assertTrue((run_dir / "stage2.json").is_file())
            png = (run_dir / "scene.png").read_bytes()
            self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertEqual(len(outbound.sent_messages), 1)
            image_parts = [part for part in outbound.sent_messages[0].walk() if part.get_content_type() == "image/png"]
            self.assertEqual(len(image_parts), 1)
            self.assertEqual(image_parts[0].get_payload(decode=True), png)
            self.assertEqual(store.get_last_consumed_imap_uid(), 1)
