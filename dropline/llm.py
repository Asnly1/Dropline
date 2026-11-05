from __future__ import annotations

import base64
import json
import logging
import re
from collections.abc import Sequence
from typing import Any
from urllib.request import Request, urlopen

from .config import Settings, current_character_name
from .images import PreparedImage
from .llm_contracts import (
    CHARACTER_PROFILE_TASK,
    CHINESE_OUTPUT_LANGUAGE,
    ENGLISH_OUTPUT_LANGUAGE,
    RELATIONSHIP_PROFILE_TASK,
    STAGE1_TASK,
    StructuredTaskSpec,
    build_stage2_task,
)
from .models import (
    CharacterProfileDraft,
    GeneratedImage,
    RelationshipProfileDraft,
    SceneCard,
    Stage1Result,
    Stage2Result,
)
from .provider_registry import (
    IMAGE_CAPABILITY,
    TEXT_CAPABILITY,
    build_provider_client,
    ensure_provider_support,
    get_provider_api_key,
    get_provider_image_model,
)
from .utils import retry_call

LOGGER = logging.getLogger(__name__)


HAN_PATTERN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")

IMAGE_INSTRUCTIONS = "Generate exactly one image that matches the prompt. Do not output any extra explanation."
MAX_IMAGE_BYTES = 20 * 1024 * 1024
IMAGE_DOWNLOAD_CHUNK_BYTES = 64 * 1024

LANGUAGE_REPAIR_INSTRUCTIONS = (
    "You are a structured JSON language repairer. "
    "You will receive a JSON object that already conforms to the target schema, but its natural-language content does not strictly use the target language. "
    "You may only rewrite language; do not change structure, field names, field count, enum values, source_message_id, Markdown hierarchy, factual meaning, detail density, or JSON shape. "
    "Rewrite every natural-language field completely into the target language, including all scene_card fields. "
    "Do not change any id values, such as thread_id or the ids listed in completions. "
    "Do not keep source-language fragments. "
    "Do not output anything except JSON."
)


def _image_model(settings: Settings) -> str:
    return settings.llm.image.model or get_provider_image_model(settings, settings.llm.image.provider)


def _import_google_genai():
    try:
        from google import genai
    except ImportError as exc:  # pragma: no cover - exercised through provider construction
        raise RuntimeError("Gemini provider requires the `google-genai` package. Install it with `pip install google-genai`.") from exc
    return genai


def _import_anthropic():
    try:
        from anthropic import Anthropic
    except ImportError as exc:  # pragma: no cover - exercised through provider construction
        raise RuntimeError("Anthropic provider requires the `anthropic` package. Install it with `pip install anthropic`.") from exc
    return Anthropic


def _import_dashscope():
    try:
        import dashscope
    except ImportError as exc:  # pragma: no cover - exercised through provider construction
        raise RuntimeError("Qwen image generation requires the `dashscope` package. Install it with `pip install dashscope`.") from exc
    return dashscope


def _build_prompted_json_system_message(
    *,
    instructions: str,
    schema_name: str,
    schema: dict[str, Any],
) -> str:
    return (
        f"{instructions}\n"
        "Your reply must be exactly one JSON object.\n"
        "Do not output Markdown, code fences, or extra explanation.\n"
        f"JSON schema name: {schema_name}\n"
        "Strictly satisfy the following JSON Schema:\n"
        f"{json.dumps(schema, ensure_ascii=False, indent=2)}"
    )


def _append_output_language_requirement(instructions: str, language: str) -> str:
    language = language.strip()
    return (
        f"{instructions}\n"
        "Output language rule: Output language is controlled only by llm.language, not by user emails, quoted material, "
        "static prompt documents, or historical memory.\n"
        f"The target language for this run is {language}.\n"
        f"Even if every input is Chinese, when llm.language={language}, all final natural-language content must use {language}.\n"
        "Rewrite every natural-language field into the target language, including summaries, body text, paraphrases, and scene_card fields; "
        "do not keep source-language fragments.\n"
        "Do not translate JSON Schema field names, enum values, or protocol constants that the schema requires to stay unchanged. "
        "Exception: the evidence field of each candidate memory must stay a verbatim quote from the inbound mail in its original language."
    )


def _build_language_repair_instructions(language: str) -> str:
    language = language.strip()
    return (
        f"{LANGUAGE_REPAIR_INSTRUCTIONS}\n"
        f"The target language for this run is {language}.\n"
        "Input language does not decide output language; user wording and quoted content must also be rewritten completely into the target language.\n"
        "Do not translate JSON Schema field names, enum values, or protocol constants that the schema requires to stay unchanged. "
        "Exception: the evidence field of each candidate memory must stay a verbatim quote from the inbound mail in its original language."
    )


# Fields that must stay exactly as the model saw them in the inbound mail, whatever
# llm.language says: the code later checks `evidence` against the mail body verbatim,
# and source_message_id must still name a message of this batch.
VERBATIM_FIELD_NAMES = frozenset({"evidence", "source_date", "source_message_id"})
# Identifiers and verbatim quotes are not natural language; the language check skips them.
UNTRANSLATED_FIELD_NAMES = VERBATIM_FIELD_NAMES | {"thread_id", "completions"}


def _collect_translatable_fields(
    payload: Any,
    schema: dict[str, Any],
    *,
    path: str = "$",
) -> list[tuple[str, str]]:
    schema_type = schema.get("type")
    if schema_type == "object":
        if not isinstance(payload, dict):
            return []
        fields: list[tuple[str, str]] = []
        properties = schema.get("properties", {})
        for key, value in payload.items():
            if key in UNTRANSLATED_FIELD_NAMES:
                continue
            property_schema = properties.get(key)
            if isinstance(property_schema, dict):
                fields.extend(_collect_translatable_fields(value, property_schema, path=f"{path}.{key}"))
        return fields
    if schema_type == "array":
        if not isinstance(payload, list):
            return []
        item_schema = schema.get("items")
        if not isinstance(item_schema, dict):
            return []
        fields: list[tuple[str, str]] = []
        for index, item in enumerate(payload):
            fields.extend(_collect_translatable_fields(item, item_schema, path=f"{path}[{index}]"))
        return fields
    if schema_type == "string":
        if "enum" in schema or not isinstance(payload, str):
            return []
        return [(path, payload)]
    return []


def _language_mismatch(payload: dict[str, Any], schema: dict[str, Any], *, language: str) -> str | None:
    text = "".join(value for _, value in _collect_translatable_fields(payload, schema))
    letters = [char for char in text if char.isalpha()]
    # ponytail: tolerances are empirical; one Han character carries roughly the content of 2-3 Latin letters.
    if language == ENGLISH_OUTPUT_LANGUAGE:
        target = sum(1 for char in letters if char.isascii())
        tolerance = 0.05
    elif language == CHINESE_OUTPUT_LANGUAGE:
        target = len(HAN_PATTERN.findall(text))
        tolerance = 0.5
    else:
        return None
    other = len(letters) - target
    if other <= target * tolerance:
        return None
    return f"{other} letters outside the target script vs {target} target-script letters"


def _restore_verbatim_fields(original: dict[str, Any], repaired: dict[str, Any]) -> dict[str, Any]:
    """Copy the verbatim fields of each candidate memory back after a language repair pass.

    The repair prompt is told to leave `evidence` alone, but a model may still translate it;
    a translated quote would later fail the grounding check against the inbound mail.
    """
    source = original.get("candidate_memories")
    target = repaired.get("candidate_memories")
    if not isinstance(source, list) or not isinstance(target, list):
        return repaired
    if len(source) != len(target):
        LOGGER.warning(
            "Language repair changed the number of candidate memories (%s -> %s); verbatim fields were not restored.",
            len(source),
            len(target),
        )
        return repaired
    for original_item, repaired_item in zip(source, target, strict=True):
        if not isinstance(original_item, dict) or not isinstance(repaired_item, dict):
            continue
        for key in VERBATIM_FIELD_NAMES:
            if key in original_item:
                repaired_item[key] = original_item[key]
    return repaired


def _language_repair_payload(
    *,
    language: str,
    task: StructuredTaskSpec,
    output: dict[str, Any],
) -> dict[str, Any]:
    return {
        "target_language": language,
        "schema_name": task.schema_name,
        "rewrite_mode": "language_only",
        "current_output": output,
    }


def _base64(image: PreparedImage) -> str:
    return base64.b64encode(image.data).decode("ascii")


def _load_best_effort_json_object(content: str, *, provider_label: str, schema_name: str) -> dict[str, Any]:
    raw = content.strip()
    text = re.sub(r"^```[^\n]*\n(.*)\n```$", r"\1", raw, flags=re.S)
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        try:
            parsed = json.JSONDecoder().raw_decode(text, text.index("{"))[0]
        except ValueError as exc:  # no "{" (str.index) or JSONDecodeError
            snippet = raw[:200].replace("\n", "\\n")
            raise RuntimeError(
                f"{provider_label} API returned invalid JSON for schema '{schema_name}'. First 200 chars: {snippet}"
            ) from exc
    if not isinstance(parsed, dict):
        raise RuntimeError(f"{provider_label} API returned non-object JSON for schema '{schema_name}'.")
    return parsed


class TextOnlyBackedClient:
    provider_label = "Provider"

    def generate_image(self, scene_card: SceneCard) -> GeneratedImage:
        raise NotImplementedError(f"{self.provider_label} provider does not support image generation.")


class StructuredJSONClient(TextOnlyBackedClient):
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def generate_stage1(self, payload: dict[str, Any], images: Sequence[PreparedImage] = ()) -> Stage1Result:
        return self._run_structured_task(STAGE1_TASK, payload, images)

    def generate_stage2(self, payload: dict[str, Any], images: Sequence[PreparedImage] = ()) -> Stage2Result:
        return self._run_structured_task(build_stage2_task(self.settings), payload, images)

    def generate_character_profile(self, *, work_title: str | None, character_name: str) -> CharacterProfileDraft:
        return self._run_structured_task(CHARACTER_PROFILE_TASK, {"work_title": work_title, "character_name": character_name})

    def generate_relationship_profile(self, *, character_name: str, character_prompt_docs: dict[str, str], relationship_name: str, relationship_description: str) -> RelationshipProfileDraft:
        return self._run_structured_task(
            RELATIONSHIP_PROFILE_TASK,
            {
                "character_name": character_name,
                "character_prompt_docs": character_prompt_docs,
                "relationship_name": relationship_name,
                "relationship_description": relationship_description,
            },
        )

    def _run_structured_task(
        self, task: StructuredTaskSpec, payload: dict[str, Any], images: Sequence[PreparedImage] = (),
    ) -> Any:
        instructions = _append_output_language_requirement(task.instructions_for(self.settings), self.settings.llm.language)
        raw = self._complete_json(
            model=task.model_for(self.settings),
            instructions=instructions,
            payload=payload,
            schema_name=task.schema_name,
            schema=task.schema,
            images=images,
        )
        task.parse_result(raw)
        raw = self._repair_language_mismatch(
            task=task,
            model=task.model_for(self.settings),
            output=raw,
        )
        return task.parse_result(raw)

    def _repair_language_mismatch(
        self,
        *,
        task: StructuredTaskSpec,
        model: str,
        output: dict[str, Any],
    ) -> dict[str, Any]:
        mismatch = _language_mismatch(output, task.schema, language=self.settings.llm.language)
        if mismatch is None:
            return output
        LOGGER.warning(
            "Structured output for %s did not match target language %s; attempting one repair pass. Mismatch: %s",
            task.schema_name,
            self.settings.llm.language,
            mismatch,
        )
        repaired = self._complete_json(
            model=model,
            instructions=_build_language_repair_instructions(self.settings.llm.language),
            payload=_language_repair_payload(
                language=self.settings.llm.language,
                task=task,
                output=output,
            ),
            schema_name=task.schema_name,
            schema=task.schema,
        )
        remaining = _language_mismatch(repaired, task.schema, language=self.settings.llm.language)
        if remaining is not None:
            raise RuntimeError(
                f"Structured output for schema '{task.schema_name}' could not be repaired to target language "
                f"'{self.settings.llm.language}'. Mismatch: {remaining}"
            )
        return _restore_verbatim_fields(output, repaired)

    def _complete_json(
        self, *, model: str, instructions: str, payload: dict[str, Any], schema_name: str, schema: dict[str, Any],
        images: Sequence[PreparedImage] = (),
    ) -> dict[str, Any]:
        raise NotImplementedError


class DisabledImageClient:
    def generate_image(self, scene_card: SceneCard) -> GeneratedImage:
        raise NotImplementedError("Image generation is disabled in config.")


def _scene_card_prompt(settings: Settings, scene_card: SceneCard) -> str:
    return render_scene_card_prompt(
        current_character_name(settings),
        scene_card,
        language=settings.llm.language,
    )


def _download_image_bytes(image_url: str, *, provider_label: str) -> bytes:
    def fetch() -> bytes:
        request = Request(image_url, headers={"User-Agent": "dropline/0.1"})
        with urlopen(request, timeout=30) as response:
            content_type = (response.headers.get("Content-Type", "") or "").split(";", 1)[0].strip().lower()
            if not content_type:
                raise RuntimeError(f"{provider_label} image download returned missing Content-Type.")
            if not content_type.startswith("image/"):
                raise RuntimeError(
                    f"{provider_label} image download returned non-image Content-Type: {content_type}."
                )

            content_length = response.headers.get("Content-Length")
            if content_length:
                try:
                    expected_size = int(content_length)
                except ValueError as exc:
                    raise RuntimeError(
                        f"{provider_label} image download returned invalid Content-Length: {content_length}."
                    ) from exc
                if expected_size > MAX_IMAGE_BYTES:
                    raise RuntimeError(
                        f"{provider_label} image download exceeds maximum size of {MAX_IMAGE_BYTES} bytes."
                    )

            chunks: list[bytes] = []
            total_bytes = 0
            while True:
                chunk = response.read(IMAGE_DOWNLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > MAX_IMAGE_BYTES:
                    raise RuntimeError(
                        f"{provider_label} image download exceeds maximum size of {MAX_IMAGE_BYTES} bytes."
                    )
                chunks.append(chunk)

        image_bytes = b"".join(chunks)
        if not image_bytes:
            raise RuntimeError(f"{provider_label} image download returned empty bytes.")
        return image_bytes

    return retry_call(
        fetch,
        operation_name=f"{provider_label} image download",
        logger=LOGGER,
    )


class OpenAIBackedClient(StructuredJSONClient):
    provider_name = "openai"
    base_url: str | None = None

    def __init__(self, settings: Settings) -> None:
        from openai import OpenAI

        super().__init__(settings)
        self.client = OpenAI(api_key=get_provider_api_key(settings, self.provider_name) or None, base_url=self.base_url)

    def generate_image(self, scene_card: SceneCard) -> GeneratedImage:
        prompt_text = _scene_card_prompt(self.settings, scene_card)
        response = retry_call(
            lambda: self.client.images.generate(
                model=_image_model(self.settings),
                prompt=prompt_text,
                size="1536x1024",
                output_format="png",
            ),
            operation_name="OpenAI image generation",
            logger=LOGGER,
        )
        image_payload = response.data[0].b64_json if response.data else None
        if not image_payload:
            raise RuntimeError("OpenAI image generation returned no base64 payload.")
        return GeneratedImage(prompt_text=prompt_text, image_bytes=base64.b64decode(image_payload))

    def _complete_json(
        self, *, model: str, instructions: str, payload: dict[str, Any], schema_name: str, schema: dict[str, Any],
        images: Sequence[PreparedImage] = (),
    ) -> dict[str, Any]:
        request_input: Any = json.dumps(payload, ensure_ascii=False, indent=2)
        if images:
            request_input = [{"role": "user", "content": [
                {"type": "input_text", "text": request_input},
                *({"type": "input_image", "image_url": f"data:{image.content_type};base64,{_base64(image)}", "detail": "auto"}
                  for image in images),
            ]}]
        response = retry_call(
            lambda: self.client.responses.create(
                model=model,
                instructions=instructions,
                input=request_input,
                text={
                    "format": {
                        "type": "json_schema",
                        "name": schema_name,
                        "schema": schema,
                        "strict": True,
                    }
                },
            ),
            operation_name=f"OpenAI structured response ({schema_name})",
            logger=LOGGER,
        )
        content = (response.output_text or "").strip()
        if not content:
            raise RuntimeError(f"Responses API returned empty output for schema '{schema_name}'.")
        return json.loads(content)


class GeminiBackedClient(StructuredJSONClient):
    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        genai = _import_google_genai()
        self.client = genai.Client(api_key=get_provider_api_key(settings, "gemini") or None)

    def generate_image(self, scene_card: SceneCard) -> GeneratedImage:
        prompt_text = _scene_card_prompt(self.settings, scene_card)
        response = retry_call(
            lambda: self.client.models.generate_content(
                model=_image_model(self.settings),
                contents=prompt_text,
                config={
                    "response_modalities": ["IMAGE"],
                    "image_config": {
                        "aspect_ratio": "3:2",
                        "image_size": "2K",
                    },
                    "system_instruction": IMAGE_INSTRUCTIONS,
                },
            ),
            operation_name="Gemini image generation",
            logger=LOGGER,
        )
        image_bytes = _extract_gemini_image_bytes(response)
        if not image_bytes:
            raise RuntimeError("Gemini image generation returned no image bytes.")
        return GeneratedImage(prompt_text=prompt_text, image_bytes=image_bytes)

    def _complete_json(
        self, *, model: str, instructions: str, payload: dict[str, Any], schema_name: str, schema: dict[str, Any],
        images: Sequence[PreparedImage] = (),
    ) -> dict[str, Any]:
        contents: Any = json.dumps(payload, ensure_ascii=False, indent=2)
        if images:
            from google.genai import types

            contents = [contents, *(types.Part.from_bytes(data=image.data, mime_type=image.content_type) for image in images)]
        response = retry_call(
            lambda: self.client.models.generate_content(
                model=model,
                contents=contents,
                config={
                    "system_instruction": instructions,
                    "response_mime_type": "application/json",
                    "response_json_schema": schema,
                },
            ),
            operation_name=f"Gemini structured response ({schema_name})",
            logger=LOGGER,
        )
        content = (response.text or "").strip()
        if not content:
            raise RuntimeError(f"Gemini API returned empty output for schema '{schema_name}'.")
        return json.loads(content)


class AnthropicBackedClient(StructuredJSONClient):
    provider_label = "Anthropic"

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        anthropic_cls = _import_anthropic()
        self.client = anthropic_cls(api_key=get_provider_api_key(settings, "anthropic") or None)

    def _complete_json(
        self, *, model: str, instructions: str, payload: dict[str, Any], schema_name: str, schema: dict[str, Any],
        images: Sequence[PreparedImage] = (),
    ) -> dict[str, Any]:
        content: Any = json.dumps(payload, ensure_ascii=False, indent=2)
        if images:
            content = [
                *({"type": "image", "source": {"type": "base64", "media_type": image.content_type, "data": _base64(image)}}
                  for image in images),
                {"type": "text", "text": content},
            ]
        response = retry_call(
            lambda: self.client.messages.create(
                model=model,
                max_tokens=4096,
                system=instructions,
                messages=[
                    {
                        "role": "user",
                        "content": content,
                    }
                ],
                output_config={
                    "format": {
                        "type": "json_schema",
                        "schema": schema,
                    }
                },
            ),
            operation_name=f"Anthropic structured response ({schema_name})",
            logger=LOGGER,
        )
        content = "".join(block.text for block in response.content if block.type == "text").strip()
        if not content:
            raise RuntimeError(f"Anthropic API returned empty output for schema '{schema_name}'.")
        return json.loads(content)


class PromptedOpenAICompatibleTextClient(StructuredJSONClient):
    provider_label = "Provider"
    provider_name = ""
    base_url = ""

    def __init__(self, settings: Settings) -> None:
        from openai import OpenAI

        super().__init__(settings)
        self.client = OpenAI(api_key=get_provider_api_key(settings, self.provider_name) or None, base_url=self.base_url)

    def _structured_json_kwargs(self) -> dict[str, Any]:
        return {}

    def _complete_json(
        self, *, model: str, instructions: str, payload: dict[str, Any], schema_name: str, schema: dict[str, Any],
        images: Sequence[PreparedImage] = (),
    ) -> dict[str, Any]:
        response = retry_call(
            lambda: self.client.chat.completions.create(
                model=model,
                messages=[
                    {
                        "role": "system",
                        "content": _build_prompted_json_system_message(
                            instructions=instructions,
                            schema_name=schema_name,
                            schema=schema,
                        ),
                    },
                    {
                        "role": "user",
                        "content": json.dumps(payload, ensure_ascii=False, indent=2),
                    },
                ],
                **self._structured_json_kwargs(),
            ),
            operation_name=f"{self.provider_label} structured response ({schema_name})",
            logger=LOGGER,
        )
        content = (response.choices[0].message.content or "").strip()
        if not content:
            raise RuntimeError(f"{self.provider_label} API returned empty output for schema '{schema_name}'.")
        return _load_best_effort_json_object(content, provider_label=self.provider_label, schema_name=schema_name)


class QwenBackedClient(PromptedOpenAICompatibleTextClient):
    provider_label = "Qwen"
    provider_name = "qwen"
    base_url = "https://dashscope.aliyuncs.com/compatible-mode/v1"

    def generate_image(self, scene_card: SceneCard) -> GeneratedImage:
        dashscope = _import_dashscope()
        dashscope.base_http_api_url = "https://dashscope.aliyuncs.com/api/v1"
        prompt_text = _scene_card_prompt(self.settings, scene_card)
        response = retry_call(
            lambda: dashscope.MultiModalConversation.call(
                api_key=get_provider_api_key(self.settings, self.provider_name) or None,
                model=_image_model(self.settings),
                messages=[
                    {
                        "role": "user",
                        "content": [{"text": prompt_text}],
                    }
                ],
                result_format="message",
                stream=False,
                watermark=False,
                prompt_extend=True,
                size="2048*2048",
            ),
            operation_name="Qwen image generation",
            logger=LOGGER,
        )
        if response.status_code != 200:
            message = str(response.message).strip()
            details = f"{response.code}: {message}" if message else str(response.code)
            raise RuntimeError(f"Qwen image generation failed with status {response.status_code}: {details}")
        try:
            image_url = response.output.choices[0].message.content[0]["image"]
        except (IndexError, KeyError, AttributeError, TypeError) as exc:
            raise RuntimeError("Qwen image generation returned no image URL.") from exc
        return GeneratedImage(
            prompt_text=prompt_text,
            image_bytes=_download_image_bytes(image_url, provider_label="Qwen"),
        )


class DeepSeekBackedClient(PromptedOpenAICompatibleTextClient):
    provider_label = "DeepSeek"
    provider_name = "deepseek"
    base_url = "https://api.deepseek.com"

    def _structured_json_kwargs(self) -> dict[str, Any]:
        return {"response_format": {"type": "json_object"}}


class GLMBackedClient(PromptedOpenAICompatibleTextClient):
    provider_label = "GLM"
    provider_name = "glm"
    base_url = "https://open.bigmodel.cn/api/paas/v4"


class DoubaoBackedClient(PromptedOpenAICompatibleTextClient):
    provider_label = "Doubao"
    provider_name = "doubao"
    base_url = "https://ark.cn-beijing.volces.com/api/v3"

    def generate_image(self, scene_card: SceneCard) -> GeneratedImage:
        prompt_text = _scene_card_prompt(self.settings, scene_card)
        response = retry_call(
            lambda: self.client.images.generate(
                model=_image_model(self.settings),
                prompt=prompt_text,
                size="2K",
                output_format="png",
                response_format="url",
                extra_body={"watermark": False},
            ),
            operation_name="Doubao image generation",
            logger=LOGGER,
        )
        image_url = response.data[0].url if response.data else None
        if not image_url:
            raise RuntimeError("Doubao image generation returned no image URL.")
        return GeneratedImage(
            prompt_text=prompt_text,
            image_bytes=_download_image_bytes(image_url, provider_label="Doubao"),
        )


class GrokBackedClient(OpenAIBackedClient):
    provider_name = "grok"
    base_url = "https://api.x.ai/v1"

    def generate_image(self, scene_card: SceneCard) -> GeneratedImage:
        prompt_text = _scene_card_prompt(self.settings, scene_card)
        response = retry_call(
            lambda: self.client.images.generate(
                model=_image_model(self.settings),
                prompt=prompt_text,
                response_format="b64_json",
            ),
            operation_name="Grok image generation",
            logger=LOGGER,
        )
        image_payload = response.data[0].b64_json if response.data else None
        if not image_payload:
            raise RuntimeError("Grok image generation returned no base64 payload.")
        return GeneratedImage(prompt_text=prompt_text, image_bytes=base64.b64decode(image_payload))


class RoutedAIClient:
    def __init__(self, *, stage1_client: Any, stage2_client: Any, image_client: Any) -> None:
        self.stage1_client = stage1_client
        self.stage2_client = stage2_client
        self.image_client = image_client
        self.generate_stage1 = stage1_client.generate_stage1
        self.generate_stage2 = stage2_client.generate_stage2
        self.generate_character_profile = stage2_client.generate_character_profile
        self.generate_relationship_profile = stage2_client.generate_relationship_profile
        self.generate_image = image_client.generate_image


def build_ai_client(settings: Settings) -> RoutedAIClient:
    stage_bindings = [
        ("llm.stage1", settings.llm.stage1.provider, TEXT_CAPABILITY),
        ("llm.stage2", settings.llm.stage2.provider, TEXT_CAPABILITY),
    ]
    if settings.llm.image.enabled:
        stage_bindings.append(("llm.image", settings.llm.image.provider, IMAGE_CAPABILITY))

    for stage_name, provider, capability in stage_bindings:
        ensure_provider_support(stage_name=stage_name, provider=provider, capability=capability)

    provider_clients: dict[str, Any] = {}

    def get_client(provider: str) -> Any:
        normalized = provider.strip().lower()
        if normalized not in provider_clients:
            provider_clients[normalized] = build_provider_client(settings, normalized)
        return provider_clients[normalized]

    return RoutedAIClient(
        stage1_client=get_client(settings.llm.stage1.provider),
        stage2_client=get_client(settings.llm.stage2.provider),
        image_client=get_client(settings.llm.image.provider) if settings.llm.image.enabled else DisabledImageClient(),
    )


def build_profile_generation_client(settings: Settings) -> Any:
    ensure_provider_support(
        stage_name="llm.stage2",
        provider=settings.llm.stage2.provider,
        capability=TEXT_CAPABILITY,
    )
    return build_provider_client(settings, settings.llm.stage2.provider.strip().lower())


def _extract_gemini_image_bytes(response: Any) -> bytes:
    return next((part.inline_data.data for part in response.parts or [] if part.inline_data is not None), b"")


def render_scene_card_prompt(character_name: str, scene_card: SceneCard, *, language: str = "简体中文") -> str:
    if language == ENGLISH_OUTPUT_LANGUAGE:
        return (
            f"Character: {character_name}. "
            f"Visual style: {scene_card.visual_style}. "
            f"Location: {scene_card.location}. "
            f"Action: {scene_card.action}. "
            f"Key object: {scene_card.key_object}. "
            f"Time: {scene_card.time}. "
            f"Mood: {scene_card.mood}. "
            f"Camera distance: {scene_card.camera_distance}. "
            "Do not include any visible text in the image. Use a cinematic composition and keep the scene coherent; "
            "for example, do not place modern machines in an ancient setting. "
            "Avoid making this image highly similar to recent generated images in location, time, action, key object, "
            "and camera distance."
        )
    return (
        f"{character_name}，画面风格：{scene_card.visual_style}，场景地点：{scene_card.location}，"
        f"人物动作：{scene_card.action}，关键物件：{scene_card.key_object}，"
        f"时间：{scene_card.time}，氛围：{scene_card.mood}，镜头距离：{scene_card.camera_distance}，"
        "画面中不要出现文字，构图具有电影感，注意画面的合理性，比如不要在古代场景中出现现代机器，"
        "同时避免与最近生成的图像在地点、时段、动作、关键物件和镜头距离上高度相似"
    )
