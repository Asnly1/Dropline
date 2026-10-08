from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from dropline.config import CLI_DEFAULTS
from dropline.provider_registry import (
    IMAGE_CAPABILITY,
    PROVIDER_SPECS,
    TEXT_CAPABILITY,
    build_provider_client,
    ensure_provider_support,
    get_provider_api_key,
    get_provider_image_model,
    get_provider_spec,
    get_provider_text_model,
)

from tests.helpers import create_test_repo, load_test_settings


class ProviderRegistryTests(unittest.TestCase):
    def test_claude_cli_supports_only_text_with_local_client_builder(self) -> None:
        spec = get_provider_spec(" CLAUDE_CLI ")
        self.assertTrue(spec.supports(TEXT_CAPABILITY))
        self.assertFalse(spec.supports(IMAGE_CAPABILITY))
        self.assertEqual(spec.required_paths(TEXT_CAPABILITY), ("text_model", "executable"))
        self.assertEqual(spec.client_builder_path, "dropline.claude_cli:ClaudeCLIClient")
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir).resolve()
            create_test_repo(root)
            settings = load_test_settings(root)
            settings.providers["claude_cli"] = replace(CLI_DEFAULTS["claude_cli"], text_model="opus")
            self.assertEqual(get_provider_text_model(settings, "claude_cli"), "opus")
            with self.assertRaisesRegex(ValueError, "local login"):
                get_provider_api_key(settings, "claude_cli")
            with self.assertRaisesRegex(ValueError, "Unsupported image provider"):
                get_provider_image_model(settings, "claude_cli")
            module = Mock()
            with patch("dropline.provider_registry.import_module", return_value=module) as import_module:
                self.assertIs(build_provider_client(settings, "claude_cli"), module.ClaudeCLIClient.return_value)
            import_module.assert_called_once_with("dropline.claude_cli")
            module.ClaudeCLIClient.assert_called_once_with(settings)

    def test_antigravity_cli_supports_only_text_with_local_client_builder(self) -> None:
        spec = get_provider_spec(" ANTIGRAVITY_CLI ")
        self.assertTrue(spec.supports(TEXT_CAPABILITY))
        self.assertFalse(spec.supports(IMAGE_CAPABILITY))
        self.assertEqual(spec.required_paths(TEXT_CAPABILITY), ("text_model", "executable"))
        self.assertEqual(spec.client_builder_path, "dropline.antigravity_cli:AntigravityCLIClient")
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir).resolve()
            create_test_repo(root)
            settings = load_test_settings(root)
            settings.providers["antigravity_cli"] = replace(CLI_DEFAULTS["antigravity_cli"], text_model="custom-model")
            self.assertEqual(get_provider_text_model(settings, "antigravity_cli"), "custom-model")
            with self.assertRaisesRegex(ValueError, "local login"):
                get_provider_api_key(settings, "antigravity_cli")
            with self.assertRaisesRegex(ValueError, "Unsupported image provider"):
                get_provider_image_model(settings, "antigravity_cli")
            module = Mock()
            with patch("dropline.provider_registry.import_module", return_value=module) as import_module:
                self.assertIs(build_provider_client(settings, "antigravity_cli"), module.AntigravityCLIClient.return_value)
            import_module.assert_called_once_with("dropline.antigravity_cli")
            module.AntigravityCLIClient.assert_called_once_with(settings)

    def test_codex_cli_supports_both_capabilities_with_local_client_builder(self) -> None:
        spec = get_provider_spec(" CODEX_CLI ")
        for capability in (TEXT_CAPABILITY, IMAGE_CAPABILITY):
            self.assertTrue(spec.supports(capability))
            self.assertEqual(spec.required_paths(capability), ("text_model", "executable"))
        self.assertEqual(spec.client_builder_path, "dropline.codex_cli:CodexCLIClient")
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir).resolve()
            create_test_repo(root)
            settings = load_test_settings(root)
            settings.providers["codex_cli"] = replace(CLI_DEFAULTS["codex_cli"], text_model="custom-model")
            self.assertEqual(get_provider_text_model(settings, "codex_cli"), "custom-model")
            with self.assertRaisesRegex(ValueError, "local login"):
                get_provider_api_key(settings, "codex_cli")
            with self.assertRaisesRegex(ValueError, "image generation tool"):
                get_provider_image_model(settings, "codex_cli")
            module = Mock()
            with patch("dropline.provider_registry.import_module", return_value=module) as import_module:
                self.assertIs(build_provider_client(settings, "codex_cli"), module.CodexCLIClient.return_value)
            import_module.assert_called_once_with("dropline.codex_cli")
            module.CodexCLIClient.assert_called_once_with(settings)

    def test_get_provider_spec_exposes_capabilities_and_required_paths(self) -> None:
        openai = get_provider_spec("openai")
        anthropic = get_provider_spec("anthropic")
        qwen = get_provider_spec("qwen")
        doubao = get_provider_spec("doubao")

        self.assertTrue(openai.supports(TEXT_CAPABILITY))
        self.assertTrue(openai.supports(IMAGE_CAPABILITY))
        self.assertEqual(openai.required_paths(IMAGE_CAPABILITY), ("text_model", "image_model"))
        self.assertTrue(anthropic.supports(TEXT_CAPABILITY))
        self.assertFalse(anthropic.supports(IMAGE_CAPABILITY))
        self.assertTrue(qwen.supports(IMAGE_CAPABILITY))
        self.assertTrue(doubao.supports(IMAGE_CAPABILITY))

    def test_supports_image_input_marks_only_vision_text_providers(self) -> None:
        self.assertEqual(
            {name for name, spec in PROVIDER_SPECS.items() if spec.supports_image_input},
            {"openai", "gemini", "anthropic", "grok", "codex_cli"},
        )

    def test_get_provider_api_key_reads_provider_specific_settings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir).resolve()
            create_test_repo(root)
            settings = load_test_settings(root)

            self.assertEqual(get_provider_api_key(settings, "openai"), "test-openai-key")
            self.assertEqual(get_provider_api_key(settings, "grok"), "test-xai-key")
            self.assertEqual(get_provider_api_key(settings, "deepseek"), "test-deepseek-key")

    def test_ensure_provider_support_rejects_text_only_image_provider(self) -> None:
        with self.assertRaisesRegex(ValueError, "Unsupported image provider for llm.image"):
            ensure_provider_support(stage_name="llm.image", provider="deepseek", capability=IMAGE_CAPABILITY)


if __name__ == "__main__":
    unittest.main()
