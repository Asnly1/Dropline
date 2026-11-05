from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import yaml

from dropline import cli
from dropline.config import load_settings, validate_live_settings
from dropline.llm import OpenAIBackedClient, _image_model
from dropline.llm_contracts import CHARACTER_PROFILE_TASK, RELATIONSHIP_PROFILE_TASK
from dropline.model_catalog import ModelCatalog, list_models
from tests.helpers import create_test_repo
from tests.test_llm import _stage1_payload_json, _stage2_payload_json


class ModelSelectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        create_test_repo(self.root)
        self.path = self.root / "config.yaml"
        self.output = io.StringIO()

    def command(self, *args):
        return cli.main([*args, "--config", str(self.path)], output=self.output)

    def test_stage_choices_reach_generation_and_preserve_other_settings(self):
        original = yaml.safe_load(self.path.read_text())
        self.path.chmod(0o600)
        for stage, model in (("stage1", "gpt-fast"), ("stage2", "gpt-careful"), ("image", "gpt-image-new")):
            self.assertEqual(self.command("set-model", "--stage", stage, "--provider", "openai", "--model", model), 0)
        updated = yaml.safe_load(self.path.read_text())
        self.assertEqual(updated["mail"], original["mail"])
        self.assertEqual(updated["openai"], original["openai"])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        settings = load_settings(self.path, require_active_profile=False)
        with patch("openai.OpenAI"):
            client = OpenAIBackedClient(settings)
        with patch.object(client, "_complete_json", side_effect=[
            json.loads(_stage1_payload_json()), json.loads(_stage2_payload_json()),
        ]) as complete:
            client.generate_stage1({})
            client.generate_stage2({})
        self.assertEqual([call.kwargs["model"] for call in complete.call_args_list], ["gpt-fast", "gpt-careful"])
        self.assertEqual(CHARACTER_PROFILE_TASK.model_for(settings), "gpt-careful")
        self.assertEqual(RELATIONSHIP_PROFILE_TASK.model_for(settings), "gpt-careful")
        self.assertEqual(_image_model(settings), "gpt-image-new")
        self.assertNotIn("test-openai-key", self.output.getvalue())

    def test_interactive_catalog_numbers_resolve_to_ids(self):
        answers = iter([f"set-model --config {self.path}", "stage1", "claude_cli", "2", "exit"])
        with patch("dropline.model_selection.list_models", return_value=ModelCatalog(("sonnet", "opus"), "test")):
            self.assertEqual(cli.main([], input_fn=lambda _: next(answers), output=self.output), 0)
        settings = load_settings(self.path, require_active_profile=False)
        self.assertEqual(settings.llm.stage1.model, "opus")
        self.assertEqual(settings.llm.stage1.provider, "claude_cli")
        self.assertEqual(settings.llm.stage2.provider, "openai")

    def test_invalid_changes_and_failed_validation_leave_original_bytes(self):
        original = self.path.read_bytes()
        cases = (
            ("--stage", "image", "--provider", "anthropic", "--model", "claude-new"),
            ("--stage", "stage1", "--provider", "openai", "--model", "1"),
            ("--stage", "stage1", "--provider", "openai", "--model", "bad\nmodel"),
            ("--stage", "stage1", "--disable"),
        )
        for args in cases:
            with self.subTest(args=args):
                self.assertEqual(self.command("set-model", *args), 1)
                self.assertEqual(self.path.read_bytes(), original)
        with patch("dropline.model_selection.load_settings", side_effect=ValueError("invalid config")):
            self.assertEqual(self.command("set-model", "--stage", "stage1", "--provider", "openai", "--model", "gpt-new"), 1)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertFalse(list(self.root.glob(".config.yaml.*.tmp")))

    def test_cancelled_or_failed_discovery_does_not_write(self):
        original = self.path.read_bytes()
        with patch("dropline.model_selection.list_models", side_effect=RuntimeError("offline")):
            self.assertEqual(cli.execute_command(
                ["set-model", "--config", str(self.path), "--stage", "stage1", "--provider", "openai"],
                interactive=True, input_fn=lambda _: "1", output=self.output,
            ), 1)
        self.assertEqual(cli.execute_command(
            ["set-model", "--config", str(self.path)], interactive=True,
            input_fn=lambda _: (_ for _ in ()).throw(EOFError()), output=self.output,
        ), 1)
        self.assertEqual(self.path.read_bytes(), original)

    def test_yaml_aliases_do_not_change_other_stage_or_unrelated_values(self):
        payload = yaml.safe_load(self.path.read_text())
        payload["llm"]["stage2"] = payload["llm"]["stage1"]
        payload["saved_llm"] = payload["llm"]
        self.path.write_text(yaml.safe_dump(payload))
        self.assertEqual(self.command("set-model", "--stage", "stage1", "--provider", "openai", "--model", "gpt-new"), 0)
        updated = yaml.safe_load(self.path.read_text())
        self.assertNotIn("model", updated["llm"]["stage2"])
        self.assertNotIn("model", updated["saved_llm"]["stage1"])

    def test_concurrent_edit_is_not_overwritten(self):
        replacement = self.path.read_text() + "\n# another process changed this\n"
        with patch("dropline.model_selection.load_settings", side_effect=lambda *a, **k: self.path.write_text(replacement)):
            self.assertEqual(self.command("set-model", "--stage", "stage1", "--provider", "openai", "--model", "gpt-new"), 1)
        self.assertEqual(self.path.read_text(), replacement)

    def test_overrides_work_without_provider_defaults_and_images_can_be_disabled(self):
        payload = yaml.safe_load(self.path.read_text())
        payload["openai"].pop("text_model")
        payload["openai"].pop("image_model")
        for stage in ("stage1", "stage2", "image"):
            payload["llm"][stage]["model"] = "custom-model"
        self.path.write_text(yaml.safe_dump(payload))
        settings = load_settings(self.path, require_active_profile=False)
        validate_live_settings(settings)
        self.assertEqual(self.command("set-model", "--stage", "image", "--disable"), 0)
        self.assertFalse(load_settings(self.path, require_active_profile=False).llm.image.enabled)
        self.assertEqual(self.command("models"), 0)
        self.assertIn("(disabled)", self.output.getvalue())

    def test_api_catalog_pagination_and_auth_headers(self):
        cases = (
            ("anthropic", [{"data": [{"id": "claude-a"}], "has_more": True, "last_id": "claude-a"},
                           {"data": [{"id": "claude-b"}], "has_more": False}],
             ("claude-a", "claude-b"), "after_id=claude-a", "x-api-key"),
            ("gemini", [{"models": [{"name": "models/gemini-a", "supportedGenerationMethods": ["generateContent"]}],
                         "nextPageToken": "next"},
                        {"models": [{"name": "models/gemini-b", "supportedGenerationMethods": ["generateContent"]},
                                    {"name": "models/embedding", "supportedGenerationMethods": ["embedContent"]}]}],
             ("gemini-a", "gemini-b"), "pageToken=next", "x-goog-api-key"),
            ("qwen", [{"output": {"models": [{"model": "qwen-a"}], "total": 2}},
                      {"output": {"models": [{"model": "qwen-b"}], "total": 2}}],
             ("qwen-a", "qwen-b"), "page_no=2", "Authorization"),
        )
        for provider, pages, expected, query, header in cases:
            with self.subTest(provider=provider), patch("dropline.model_catalog._json_url", side_effect=pages) as fetch:
                self.assertEqual(list_models(str(self.path), provider).models, expected)
                self.assertIn(query, fetch.call_args.args[0])
                self.assertIn(header, fetch.call_args.args[1])
                self.assertNotIn("key", fetch.call_args.args[0])

    def test_image_catalog_excludes_known_incompatible_endpoints(self):
        cases = (
            ("openai", {"data": [{"id": name} for name in ("gpt-text", "gpt-image-new", "dall-e-3")]}, ("gpt-image-new",)),
            ("gemini", {"models": [
                {"name": "models/gemini-image-new", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/imagen-new", "supportedGenerationMethods": ["predict"]},
            ]}, ("gemini-image-new",)),
            ("qwen", {"output": {"models": [{"model": name} for name in
                      ("qwen-image-new", "wan-image", "qwen-image-edit")], "total": 3}}, ("qwen-image-new",)),
            ("grok", {"models": [{"id": "grok-image-new"}]}, ("grok-image-new",)),
        )
        for provider, response, expected in cases:
            with self.subTest(provider=provider), patch("dropline.model_catalog._json_url", return_value=response):
                self.assertEqual(list_models(str(self.path), provider, "image").models, expected)

    def test_catalog_search_dedup_and_invalid_responses(self):
        with patch("dropline.model_catalog._json_url", return_value={"data": [{"id": x} for x in ("deepseek-b", "deepseek-a", "deepseek-b")]}):
            self.assertEqual(list_models(str(self.path), "deepseek", search="B").models, ("deepseek-b",))
        for payload in ({"data": None}, {"data": [{"id": None}]}, {"data": [{"id": "bad\x1b[31m"}]}):
            with self.subTest(payload=payload), patch("dropline.model_catalog._json_url", return_value=payload):
                with self.assertRaises(RuntimeError):
                    list_models(str(self.path), "openai")
        error = HTTPError("https://secret", 401, "secret-key", {}, None)
        with patch("dropline.model_catalog.urlopen", side_effect=error):
            self.assertEqual(self.command("models", "--provider", "openai"), 1)
        self.assertNotIn("secret", self.output.getvalue())
        self.assertIn("HTTP 401", self.output.getvalue())

    def test_official_pages_are_candidates_and_empty_pages_fail(self):
        for provider, content, expected in (
            ("glm", "[GLM-9](/cn/guide/models/text/glm-9) [GLM-OCR](/cn/guide/models/vlm/glm-ocr)", ("GLM-9",)),
            ("doubao", "doubao-seed-9-0-pro-260930 doubao-seedance-9-0-260930", ("doubao-seed-9-0-pro-260930",)),
        ):
            with patch("dropline.model_catalog._read_url", return_value=content):
                catalog = list_models(str(self.path), provider)
                self.assertEqual(catalog.models, expected)
                self.assertIn("not an account", catalog.note)
        with patch("dropline.model_catalog._read_url", return_value="<html>unavailable</html>"):
            with self.assertRaisesRegex(RuntimeError, "No text model IDs"):
                list_models(str(self.path), "doubao")

    def test_local_cli_discovery_uses_only_listing(self):
        with patch("dropline.model_catalog.subprocess.run", return_value=subprocess.CompletedProcess(
            ["agy", "models"], 0, "gemini-new-high    Gemini New\nclaude-new    Claude New\n", "",
        )) as run:
            self.assertEqual(list_models(str(self.path), "antigravity_cli").models, ("claude-new", "gemini-new-high"))
            self.assertEqual(run.call_args.args[0], ["agy", "models"])
        with patch("dropline.model_catalog._codex_models", return_value=["gpt-new"]):
            self.assertIn("not an image model", list_models(str(self.path), "codex_cli", "image").note)
        with patch("dropline.model_catalog._read_url", side_effect=AssertionError("no network")):
            self.assertEqual(list_models(str(self.path), "claude_cli").models, ("haiku", "opus", "sonnet"))

    def test_codex_protocol_paginates_and_cleans_up_without_inference(self):
        from unittest.mock import MagicMock

        from dropline.model_catalog import _codex_models
        process = MagicMock()
        process.stdin = io.StringIO()
        process.stdout = iter(json.dumps(message) + "\n" for message in (
            {"id": 1, "result": {}},
            {"method": "notification"},
            {"id": 2, "result": {"data": [{"model": "gpt-a"}], "nextCursor": "next"}},
            {"id": 3, "result": {"data": [{"model": "gpt-b"}], "nextCursor": None}},
        ))
        process.poll.return_value = None
        process.__enter__.return_value = process
        with patch("dropline.model_catalog.subprocess.Popen", return_value=process) as popen, patch.dict(os.environ, {"OPENAI_API_KEY": "secret"}):
            self.assertEqual(_codex_models({"codex_home": str(self.root)}), ["gpt-a", "gpt-b"])
        messages = [json.loads(line) for line in process.stdin.getvalue().splitlines()]
        self.assertEqual([m["method"] for m in messages], ["initialize", "initialized", "model/list", "model/list"])
        self.assertEqual(messages[-1]["params"]["cursor"], "next")
        self.assertNotIn("OPENAI_API_KEY", popen.call_args.kwargs["env"])
        process.kill.assert_called_once()
        process.wait.assert_called_once()


if __name__ == "__main__":
    unittest.main()
