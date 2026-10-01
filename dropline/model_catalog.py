"""Read-only model discovery. Listing never starts an inference request."""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from threading import Timer
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .config import _is_placeholder_value, _load_config_payload
from .provider_registry import ensure_provider_support, get_provider_spec


DOC_SOURCES = {
    "glm": "https://docs.bigmodel.cn/cn/guide/start/model-overview.md",
    "doubao": "https://www.volcengine.com/docs/82379/1593703",
}
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/\[\]-]*")


@dataclass(frozen=True)
class ModelCatalog:
    models: tuple[str, ...]
    source: str
    note: str = "Candidates only; listing does not verify structured output, image parameters, or account access."


def _read_url(url: str, headers: dict[str, str] | None = None) -> str:
    try:
        request = Request(url, headers={"User-Agent": "dropline-model-catalog", **(headers or {})})
        with urlopen(request, timeout=20) as response:
            data = response.read(4_000_001)
        if len(data) > 4_000_000:
            raise RuntimeError("Model catalog response is too large.")
        return data.decode("utf-8")
    except HTTPError as exc:
        # Never print bodies, request headers, API keys, or key-bearing URLs.
        raise RuntimeError(f"Model catalog HTTP {exc.code}; check credentials and service availability.") from None
    except (URLError, TimeoutError, UnicodeError) as exc:
        raise RuntimeError(f"Could not read model catalog ({type(exc).__name__}).") from None


def _json_url(url: str, headers: dict[str, str]) -> dict:
    try:
        payload = json.loads(_read_url(url, headers))
    except json.JSONDecodeError:
        raise RuntimeError("Model catalog returned invalid JSON.") from None
    if not isinstance(payload, dict):
        raise RuntimeError("Model catalog returned an invalid object.")
    return payload


def _rows(payload: dict, field: str) -> list[dict]:
    if not isinstance(payload, dict):
        raise RuntimeError("Model catalog returned an invalid object.")
    rows = payload.get(field)
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise RuntimeError("Model catalog returned an invalid model list.")
    return rows


def _model_id(row: dict, field: str) -> str:
    value = row.get(field)
    if not isinstance(value, str) or not MODEL_ID.fullmatch(value):
        raise RuntimeError("Model catalog contained invalid model IDs.")
    return value


def _codex_models(block: dict) -> list[str]:
    env = os.environ.copy()
    for key in ("CODEX_API_KEY", "OPENAI_API_KEY", "OPENAI_BASE_URL"):
        env.pop(key, None)
    if block.get("codex_home"):
        env["CODEX_HOME"] = str(Path(block["codex_home"]).expanduser().resolve())
    args = [block.get("executable", "codex"), "app-server", "--listen", "stdio://",
            "-c", 'forced_login_method="chatgpt"', "-c", 'model_provider="openai"']
    with tempfile.TemporaryDirectory(prefix="dropline-models-") as cwd:
        with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              text=True, encoding="utf-8", env=env, cwd=cwd) as process:
            timer = Timer(30, process.kill)
            timer.start()
            try:
                def request(method: str, params: dict, request_id: int) -> dict:
                    process.stdin.write(json.dumps({"id": request_id, "method": method, "params": params}) + "\n")
                    process.stdin.flush()
                    for line in process.stdout:
                        message = json.loads(line)
                        if message.get("id") == request_id:
                            if "error" in message:
                                raise RuntimeError("Codex model listing failed; check the saved ChatGPT login and CLI version.")
                            return message["result"]
                    raise RuntimeError("Codex model listing stopped or timed out.")

                request("initialize", {"clientInfo": {"name": "dropline", "version": "0.1.0"}}, 1)
                process.stdin.write('{"method":"initialized"}\n')
                process.stdin.flush()
                models = []
                cursor = None
                for request_id in range(2, 102):
                    result = request("model/list", {"limit": 100, "cursor": cursor}, request_id)
                    models.extend(_model_id(row, "model") for row in _rows(result, "data"))
                    next_cursor = result.get("nextCursor")
                    if not next_cursor:
                        return models
                    if next_cursor == cursor:
                        break
                    cursor = next_cursor
                raise RuntimeError("Codex model catalog pagination did not finish.")
            except (ValueError, KeyError, TypeError):
                raise RuntimeError("Codex returned an invalid model catalog.") from None
            finally:
                timer.cancel()
                if process.poll() is None:
                    process.kill()
                process.wait()


def _api_models(provider: str, key: str, kind: str) -> tuple[list[str], str]:
    headers = {"Authorization": f"Bearer {key}"}
    if provider in {"openai", "deepseek"}:
        url = "https://api.openai.com/v1/models" if provider == "openai" else "https://api.deepseek.com/models"
        rows = _rows(_json_url(url, headers), "data")
        ids = [_model_id(row, "id") for row in rows]
        if provider == "openai":
            # ponytail: name-based modality filtering; use explicit output metadata when this endpoint exposes it.
            if kind == "image":
                ids = [name for name in ids if name.startswith("gpt-image-")]
            else:
                ids = [name for name in ids if re.match(r"^(gpt-|chatgpt-|o\d)", name)
                       and not any(part in name for part in ("image", "audio", "realtime", "transcribe", "tts"))]
        return ids, url
    if provider == "grok":
        endpoint = "image-generation-models" if kind == "image" else "language-models"
        url = f"https://api.x.ai/v1/{endpoint}"
        return [_model_id(row, "id") for row in _rows(_json_url(url, headers), "models")], url

    urls = {"anthropic": "https://api.anthropic.com/v1/models",
            "gemini": "https://generativelanguage.googleapis.com/v1beta/models",
            "qwen": "https://dashscope.aliyuncs.com/api/v1/models"}
    url = urls[provider]
    if provider == "anthropic":
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    elif provider == "gemini":
        headers = {"x-goog-api-key": key}
    models = []
    cursor = None
    for page in range(1, 101):
        if provider == "anthropic":
            params = {"limit": 1000, **({"after_id": cursor} if cursor else {})}
        elif provider == "gemini":
            params = {"pageSize": 1000, **({"pageToken": cursor} if cursor else {})}
        else:
            params = {"page_no": page, "page_size": 100, "providers": "qwen",
                      "capabilities": "IG" if kind == "image" else "TG"}
        payload = _json_url(url + "?" + urlencode(params), headers)
        if provider == "anthropic":
            models.extend(_model_id(row, "id") for row in _rows(payload, "data"))
            if not payload.get("has_more"):
                return models, url
            next_cursor = payload.get("last_id")
        elif provider == "gemini":
            for row in _rows(payload, "models"):
                name = _model_id(row, "name").removeprefix("models/")
                # Image adapter uses generateContent, not Imagen's predict endpoint.
                if "generateContent" in row.get("supportedGenerationMethods", []):
                    # ponytail: Gemini list lacks output modalities; keep image-name candidates until metadata is available.
                    if ("image" in name) == (kind == "image"):
                        models.append(name)
            next_cursor = payload.get("nextPageToken")
            if not next_cursor:
                return models, url
        else:
            output = payload.get("output", {})
            rows = _rows(output, "models")
            models.extend(_model_id(row, "model") for row in rows)
            if len(models) >= output.get("total", len(models)):
                return models, url
            next_cursor = str(page)
            if not rows:
                raise RuntimeError("Model catalog pagination returned an empty page.")
        if not next_cursor or next_cursor == cursor:
            break
        cursor = next_cursor
    raise RuntimeError("Model catalog pagination did not finish.")


def list_models(config_path: str, provider: str, kind: str = "text", search: str = "") -> ModelCatalog:
    provider = get_provider_spec(provider).name
    if kind not in {"text", "image"}:
        raise ValueError("--kind must be text or image")
    ensure_provider_support(stage_name="models", provider=provider, capability=kind)
    payload = _load_config_payload(Path(config_path).expanduser())
    block = payload.get(provider, {})
    if not isinstance(block, dict):
        raise ValueError(f"{provider} must be a mapping")
    note = ModelCatalog.note
    if provider == "claude_cli":
        models = ["sonnet", "opus", "haiku"]
        source = "https://code.claude.com/docs/en/model-config"
        note = "Rolling Claude CLI aliases, not a live account catalog; aliases follow Claude's recommended versions."
    elif provider == "codex_cli":
        models = _codex_models(block)
        source = "Codex app-server model/list (CLI-managed catalog; may use its own cache)"
        if kind == "image":
            note = "Select the Codex model that invokes Image Gen; this is not an image model ID."
    elif provider == "antigravity_cli":
        try:
            with tempfile.TemporaryDirectory(prefix="dropline-models-") as cwd:
                result = subprocess.run([block.get("executable", "agy"), "models"], capture_output=True,
                                        text=True, encoding="utf-8", timeout=30, cwd=cwd)
        except subprocess.TimeoutExpired:
            raise RuntimeError("Antigravity model listing timed out.") from None
        if result.returncode:
            raise RuntimeError("Antigravity model listing failed; check the saved Google login.")
        models = [line.split()[0] for line in result.stdout.splitlines()
                  if re.match(r"^[a-z0-9]+-[a-z0-9]", line)]
        source = "agy models"
    elif provider in DOC_SOURCES:
        source = DOC_SOURCES[provider]
        content = _read_url(source)
        # ponytail: official-page extraction is best effort; replace with a public catalog API when available.
        if provider == "glm":
            models = re.findall(r"\[(GLM-\d[A-Za-z0-9.-]*)\]\(/cn/guide/models/(?:text|vlm)/", content)
        else:
            models = re.findall(r"\bdoubao-[a-z0-9]+(?:-[a-z0-9]+)*-\d{6}\b", content)
            models = [name for name in models if ("seedream" in name) == (kind == "image")
                      and not any(part in name for part in ("seedance", "seededit", "embedding", "speech"))]
        note = "Official documentation candidates; not an account availability check. Page format changes may break discovery."
    else:
        key = block.get("api_key")
        if not isinstance(key, str) or not key.strip() or _is_placeholder_value(key):
            raise ValueError(f"Set {provider}.api_key in {config_path} before listing models.")
        models, source = _api_models(provider, key.strip(), kind)
        if provider == "qwen" and kind == "image":
            models = [name for name in models if name.startswith("qwen-image") and "edit" not in name]
    if not models:
        raise RuntimeError(f"No {kind} model IDs found for {provider}. Source: {source}. Use set-model --model ID manually.")
    if any(not isinstance(model, str) or not MODEL_ID.fullmatch(model) for model in models):
        raise RuntimeError("Model catalog contained invalid model IDs.")
    return ModelCatalog(tuple(sorted({model for model in models if search.lower() in model.lower()})), source, note)
