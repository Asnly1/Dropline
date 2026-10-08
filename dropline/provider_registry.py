from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module
from typing import TYPE_CHECKING, Any


TEXT_CAPABILITY = "text"
IMAGE_CAPABILITY = "image"


@dataclass(frozen=True, slots=True)
class ProviderSpec:
    name: str
    label: str
    client_builder_path: str
    capabilities: frozenset[str]
    common_required_paths: tuple[str, ...] = ()
    image_required_paths: tuple[str, ...] = ()
    supports_image_input: bool = False  # Text stages can read inbound photos; unrelated to IMAGE_CAPABILITY.

    def supports(self, capability: str) -> bool:
        return capability in self.capabilities

    def required_paths(self, capability: str) -> tuple[str, ...]:
        if capability == IMAGE_CAPABILITY:
            return self.common_required_paths + self.image_required_paths
        return self.common_required_paths


TEXT = frozenset({TEXT_CAPABILITY})
TEXT_IMAGE = frozenset({TEXT_CAPABILITY, IMAGE_CAPABILITY})

PROVIDER_SPECS: dict[str, ProviderSpec] = {
    "antigravity_cli": ProviderSpec("antigravity_cli", "Antigravity CLI", "dropline.antigravity_cli:AntigravityCLIClient", TEXT, ("text_model", "executable")),
    "claude_cli": ProviderSpec("claude_cli", "Claude CLI", "dropline.claude_cli:ClaudeCLIClient", TEXT, ("text_model", "executable")),
    "codex_cli": ProviderSpec("codex_cli", "Codex CLI", "dropline.codex_cli:CodexCLIClient", TEXT_IMAGE, ("text_model", "executable"), supports_image_input=True),
    "openai": ProviderSpec("openai", "OpenAI", "dropline.llm:OpenAIBackedClient", TEXT_IMAGE, ("text_model",), ("image_model",), supports_image_input=True),
    "gemini": ProviderSpec("gemini", "Gemini", "dropline.llm:GeminiBackedClient", TEXT_IMAGE, ("text_model",), ("image_model",), supports_image_input=True),
    "anthropic": ProviderSpec("anthropic", "Anthropic", "dropline.llm:AnthropicBackedClient", TEXT, ("text_model",), supports_image_input=True),
    "grok": ProviderSpec("grok", "Grok", "dropline.llm:GrokBackedClient", TEXT_IMAGE, ("text_model",), ("image_model",), supports_image_input=True),
    "qwen": ProviderSpec("qwen", "Qwen", "dropline.llm:QwenBackedClient", TEXT_IMAGE, ("text_model",), ("image_model",)),
    "deepseek": ProviderSpec("deepseek", "DeepSeek", "dropline.llm:DeepSeekBackedClient", TEXT, ("text_model",)),
    "glm": ProviderSpec("glm", "GLM", "dropline.llm:GLMBackedClient", TEXT, ("text_model",)),
    "doubao": ProviderSpec("doubao", "Doubao", "dropline.llm:DoubaoBackedClient", TEXT_IMAGE, ("text_model",), ("image_model",)),
}


if TYPE_CHECKING:
    from .config import Settings


def normalize_provider_name(provider: str) -> str:
    return provider.strip().lower()


def get_provider_spec(provider: str) -> ProviderSpec:
    normalized = normalize_provider_name(provider)
    spec = PROVIDER_SPECS.get(normalized)
    if spec is None:
        raise ValueError(f"Unsupported provider: {provider}")
    return spec


def ensure_provider_support(*, stage_name: str, provider: str, capability: str) -> None:
    normalized = normalize_provider_name(provider)
    spec = PROVIDER_SPECS.get(normalized)
    if spec is None:
        raise ValueError(f"Unsupported provider for {stage_name}: {provider}")
    if spec.supports(capability):
        return
    if capability == IMAGE_CAPABILITY:
        raise ValueError(f"Unsupported image provider for {stage_name}: {provider}")
    raise ValueError(f"Unsupported provider for {stage_name}: {provider}")


def get_provider_api_key(settings: Settings, provider: str) -> str:
    spec = get_provider_spec(provider)
    if spec.name.endswith("_cli"):
        raise ValueError(f"{spec.label} uses local login instead of an API key")
    provider_settings = settings.providers[spec.name]
    return provider_settings.api_key


def get_provider_text_model(settings: Settings, provider: str) -> str:
    spec = get_provider_spec(provider)
    provider_settings = settings.providers[spec.name]
    return provider_settings.text_model


def get_stage_text_model(settings: Settings, stage_name: str) -> str:
    stage = getattr(settings.llm, stage_name)
    return stage.model or get_provider_text_model(settings, stage.provider)


def get_provider_image_model(settings: Settings, provider: str) -> str:
    spec = get_provider_spec(provider)
    if not spec.supports(IMAGE_CAPABILITY):
        raise ValueError(f"Unsupported image provider: {provider}")
    if spec.name == "codex_cli":
        raise ValueError("Codex CLI uses its image generation tool instead of an image model")
    provider_settings = settings.providers[spec.name]
    if not provider_settings.image_model:
        raise ValueError(f"Missing image model for provider: {provider}")
    return provider_settings.image_model


def build_provider_client(settings: Settings, provider: str) -> Any:
    spec = get_provider_spec(provider)
    module_name, _, attr_name = spec.client_builder_path.partition(":")
    if not module_name or not attr_name:
        raise ValueError(f"Invalid provider builder path for {spec.name}: {spec.client_builder_path}")
    module = import_module(module_name)
    builder = getattr(module, attr_name)
    return builder(settings)
