"""CLI model selection and atomic YAML updates."""
from __future__ import annotations

import os
import stat
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

import yaml

from .config import _load_config_payload, _require_mapping, load_settings
from .model_catalog import MODEL_ID, list_models
from .provider_registry import (
    PROVIDER_SPECS,
    ensure_provider_support,
    get_provider_spec,
)

STAGES = ("stage1", "stage2", "image")


def show_models(config_path: str, *, provider: str | None, kind: str, search: str, output: TextIO) -> int:
    if kind not in {"text", "image"}:
        raise ValueError("--kind must be text or image")
    if not provider:
        payload = _load_config_payload(Path(config_path))
        llm = _require_mapping(payload, "llm")
        for stage in STAGES:
            block = _require_mapping(llm, stage, f"llm.{stage}")
            selected = block.get("provider", "")
            defaults = payload.get(selected, {})
            if not isinstance(defaults, dict):
                raise ValueError(f"{selected} must be a mapping")
            field = "image_model" if stage == "image" and selected != "codex_cli" else "text_model"
            model = block.get("model") or defaults.get(field, "(provider default)")
            disabled = " (disabled)" if stage == "image" and not block.get("enabled") else ""
            print(f"{stage}: {selected} / {model}{disabled}", file=output)
        print(f"Available {kind} providers: " + ", ".join(
            name for name, spec in PROVIDER_SPECS.items() if spec.supports(kind)
        ), file=output)
        print("Use models --provider NAME [--kind image] [--search TEXT] to query a catalog.", file=output)
        return 0
    catalog = list_models(config_path, provider, kind, search)
    print(f"Source: {catalog.source}\n{catalog.note}", file=output)
    for index, model in enumerate(catalog.models, 1):
        print(f"{index}. {model}", file=output)
    if not catalog.models:
        print("No models match the search.", file=output)
    return 0


def _choose(label: str, choices: tuple[str, ...], input_fn: Callable[[str], str], output: TextIO) -> str:
    for index, value in enumerate(choices, 1):
        print(f"{index}. {value}", file=output)
    answer = input_fn(f"{label} (number or name): ").strip()
    if answer.isdecimal() and 1 <= int(answer) <= len(choices):
        return choices[int(answer) - 1]
    if answer in choices:
        return answer
    raise ValueError(f"Invalid {label}; choose one of: {', '.join(choices)}")


def set_model(
    config_path: str, *, stage: str | None, provider: str | None, model: str | None,
    disable: bool, input_fn: Callable[[str], str] | None, output: TextIO,
) -> int:
    if not stage and input_fn:
        stage = _choose("Stage", STAGES, input_fn, output)
    if stage not in STAGES:
        raise ValueError("--stage must be stage1, stage2, or image")
    if disable:
        if stage != "image" or provider or model:
            raise ValueError("--disable requires --stage image and no --provider or --model")
    else:
        kind = "image" if stage == "image" else "text"
        if not provider and input_fn:
            choices = tuple(name for name, spec in PROVIDER_SPECS.items() if spec.supports(kind))
            provider = _choose("Provider", choices, input_fn, output)
        if not provider:
            raise ValueError("--provider is required")
        provider = get_provider_spec(provider).name
        ensure_provider_support(stage_name=stage, provider=provider, capability=kind)
        if not model and input_fn:
            catalog = list_models(config_path, provider, kind)
            print(f"Source: {catalog.source}\n{catalog.note}", file=output)
            model = _choose("Model", catalog.models, input_fn, output)
        if not model or not MODEL_ID.fullmatch(model) or model.isdecimal():
            raise ValueError("--model must be a model ID (not a catalog row number)")

    path = Path(config_path).expanduser().resolve()
    original = path.read_bytes()
    payload = _load_config_payload(path)
    llm = dict(_require_mapping(payload, "llm"))
    payload["llm"] = llm
    # Copy the selected mapping so YAML aliases cannot change another stage.
    block = dict(_require_mapping(llm, stage, f"llm.{stage}"))
    if disable:
        block["enabled"] = False
    else:
        block.update(provider=provider, model=model)
        if stage == "image":
            block["enabled"] = True
        if provider.endswith("_cli"):
            payload.setdefault(provider, {})
    llm[stage] = block

    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            yaml.safe_dump(payload, handle, allow_unicode=True, sort_keys=False)
        # Same directory preserves all relative paths; no profile or mailbox login is needed.
        load_settings(temporary, require_active_profile=False)
        os.chmod(temporary, stat.S_IMODE(path.stat().st_mode))
        if path.read_bytes() != original:
            raise RuntimeError("Config changed during selection; retry without overwriting it.")
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    if disable:
        print(f"Saved {path}: image generation disabled.", file=output)
    else:
        print(f"Saved {path}: {stage} = {provider} / {model}", file=output)
        print("Model saved without an inference call; credentials and model compatibility are checked when used.", file=output)
    return 0
