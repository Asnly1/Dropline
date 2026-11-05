from __future__ import annotations

from dataclasses import Field, asdict, dataclass, field, fields, is_dataclass
from types import NoneType, UnionType
from typing import Any, get_args, get_origin, get_type_hints


class ModelValidationError(ValueError):
    """Raised when model payloads do not match expected shapes."""


CANDIDATE_MEMORY_TYPES = {"user_profile", "relationship_memory", "active_arc", "user_episode", "discard"}
CANDIDATE_MEMORY_DURABILITIES = {"transient", "short", "stable"}
ACTIVE_ARC_ACTIONS = {"none", "keep", "update", "archive"}


def _expect_object(value: Any, field_name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ModelValidationError(f"Expected object field '{field_name}'")
    return value


def _expect_string(payload: dict[str, Any], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str):
        raise ModelValidationError(f"Expected string field '{key}'")
    return value


def _normalize_literal_newlines(value: str) -> str:
    return value.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\r", "\n")


def _expect_list(payload: dict[str, Any], key: str) -> list[Any]:
    value = payload.get(key)
    if not isinstance(value, list):
        raise ModelValidationError(f"Expected list field '{key}'")
    return value


def _expect_string_list(payload: dict[str, Any], key: str) -> list[str]:
    items = _expect_list(payload, key)
    values: list[str] = []
    for item in items:
        if not isinstance(item, str):
            raise ModelValidationError(f"Expected string items in field '{key}'")
        values.append(item)
    return values


@dataclass(slots=True)
class AttachmentMeta:
    filename: str
    content_type: str
    size: int
    inline: bool = False

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> AttachmentMeta:
        payload = _expect_object(payload, "attachments[]")
        size = payload.get("size", 0)
        return cls(
            filename=str(payload.get("filename", "")),
            content_type=str(payload.get("content_type", "")),
            size=int(size) if isinstance(size, (int, float)) and not isinstance(size, bool) else 0,
            inline=bool(payload.get("inline", False)),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class RawInboundMessage:
    imap_uid: int
    raw_bytes: bytes


@dataclass(slots=True)
class NormalizedInboundMessage:
    message_id: str
    imap_uid: int
    from_email: str
    subject: str
    received_at: str
    body_text: str
    body_html_present: bool
    attachments: list[AttachmentMeta]
    thread_message_id: str | None = None
    uidvalidity: int = 0

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["from"] = payload.pop("from_email")
        return payload


class LLMOutput:
    """Mixin for dataclasses parsed from LLM JSON output; see json_schema for the matching schema."""

    __slots__ = ()

    @classmethod
    def from_dict(cls, payload: Any, name: str = ""):
        return _load(cls, payload, name or cls.__name__)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _load(cls: Any, payload: Any, name: str) -> Any:
    payload = _expect_object(payload, name)
    hints = get_type_hints(cls)
    return cls(**{item.name: _load_field(hints[item.name], item, payload) for item in fields(cls)})


def _load_field(hint: Any, item: Field[Any], payload: dict[str, Any]) -> Any:
    key = item.name
    origin, args = get_origin(hint), get_args(hint)
    if hint is str:
        value = _expect_string(payload, key)
        if "enum" in item.metadata and value not in item.metadata["enum"]:
            raise ModelValidationError(f"Invalid value '{value}' for field '{key}'")
        return value
    if hint is float:
        value = payload.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ModelValidationError(f"Expected numeric field '{key}'")
        return float(value)
    if origin is list and args[0] is str:
        return _expect_string_list(payload, key)
    if origin is list and is_dataclass(args[0]):
        return [args[0].from_dict(value, f"{key}[]") for value in _expect_list(payload, key)]
    if is_dataclass(hint):
        return hint.from_dict(payload.get(key), key)
    if origin is UnionType and len(args) == 2 and args[1] is NoneType and is_dataclass(args[0]):
        value = payload.get(key)
        return None if value is None else args[0].from_dict(value, key)
    raise TypeError(f"Unsupported field type {hint!r} for '{key}'")


def json_schema(cls: Any) -> dict[str, Any]:
    hints = get_type_hints(cls)
    return {
        "type": "object",
        "additionalProperties": False,
        "required": [item.name for item in fields(cls)],
        "properties": {item.name: _field_schema(hints[item.name], item.metadata) for item in fields(cls)},
    }


def _field_schema(hint: Any, metadata: Any) -> dict[str, Any]:
    origin, args = get_origin(hint), get_args(hint)
    if hint is str:
        schema: dict[str, Any] = {"type": "string"}
        if "enum" in metadata:
            schema["enum"] = sorted(metadata["enum"])
        if "min_length" in metadata:
            schema["minLength"] = metadata["min_length"]
        return schema
    if hint is float:
        return {"type": "number"}
    if origin is list and (args[0] is str or is_dataclass(args[0])):
        return {"type": "array", "items": _field_schema(args[0], {})}
    if origin is UnionType and len(args) == 2 and args[1] is NoneType:
        hint = args[0]
    if is_dataclass(hint):
        return json_schema(hint)
    raise TypeError(f"Unsupported field type {hint!r}")


@dataclass(slots=True)
class UserDigest(LLMOutput):
    main_event: str
    state: str
    possible_needs: list[str]


@dataclass(slots=True)
class CandidateMemory(LLMOutput):
    content: str
    type: str = field(metadata={"enum": CANDIDATE_MEMORY_TYPES})
    confidence: float
    durability: str = field(metadata={"enum": CANDIDATE_MEMORY_DURABILITIES})
    evidence: str
    source_message_id: str = field(metadata={"min_length": 1})
    why_it_matters: str = ""
    source_date: str = ""

    @classmethod
    def from_dict(cls, payload: Any, name: str = "candidate_memories[]") -> "CandidateMemory":
        memory = _load(cls, payload, name)
        if not 0 <= memory.confidence <= 1:
            raise ModelValidationError("Candidate memory confidence must be between 0 and 1")
        if not memory.source_message_id.strip():
            raise ModelValidationError("Candidate memory requires non-empty source_message_id")
        return memory


@dataclass(slots=True)
class Stage1Result(LLMOutput):
    user_digest: UserDigest
    candidate_memories: list[CandidateMemory]
    emotional_priority: str
    open_loops: list[str]

    @classmethod
    def from_dict(cls, payload: Any, name: str = "stage1") -> "Stage1Result":
        return _load(cls, payload, name)


@dataclass(slots=True)
class CharacterEpisode(LLMOutput):
    summary: str
    continuity_value: str


@dataclass(slots=True)
class ActiveArcUpdateSuggestion(LLMOutput):
    action: str = field(metadata={"enum": ACTIVE_ARC_ACTIONS})
    content: str


@dataclass(slots=True)
class SceneCard(LLMOutput):
    visual_style: str
    location: str
    action: str
    key_object: str
    time: str
    mood: str
    camera_distance: str


@dataclass(slots=True)
class TimelineAdvance(LLMOutput):
    thread_id: str
    stage: str


@dataclass(slots=True)
class TimelineNewThread(LLMOutput):
    title: str
    stage: str


@dataclass(slots=True)
class CastUpdate(LLMOutput):
    name: str
    note: str


@dataclass(slots=True)
class TimelineUpdateSuggestion(LLMOutput):
    advances: list[TimelineAdvance]
    completions: list[str]
    new_threads: list[TimelineNewThread]
    cast_updates: list[CastUpdate]


@dataclass(slots=True)
class Stage2Result(LLMOutput):
    subject: str
    body: str
    character_episode: CharacterEpisode
    active_arc_update_suggestion: ActiveArcUpdateSuggestion
    scene_card: SceneCard | None
    # Required in the schema; archived stage2.json files without it load as None (no timeline change).
    timeline_update_suggestion: TimelineUpdateSuggestion | None = None

    @classmethod
    def from_dict(cls, payload: Any, name: str = "stage2") -> "Stage2Result":
        result = _load(cls, payload, name)
        result.body = _normalize_literal_newlines(result.body)
        return result


@dataclass(slots=True)
class PersonaProfileDraft(LLMOutput):
    identity_and_role: list[str]
    core_values: list[str]
    personality_traits: list[str]
    language_style: list[str]
    repeatable_life_details: list[str]
    ooc_boundaries: list[str]


@dataclass(slots=True)
class WorldStateProfileDraft(LLMOutput):
    worldview_type: list[str]
    time_anchor: list[str]
    overall_atmosphere: list[str]
    character_work_domain: list[str]
    sustainable_storylines: list[str]
    appearance_boundaries: list[str]
    letter_scale: list[str]
    image_principles: list[str]


@dataclass(slots=True)
class FocusRelationshipDraft(LLMOutput):
    name: str
    relationship_tone: list[str]
    writing_points: list[str]
    forbidden_patterns: list[str]


@dataclass(slots=True)
class CastRelationsProfileDraft(LLMOutput):
    focus_relationships: list[FocusRelationshipDraft]


@dataclass(slots=True)
class CastPoolProfileDraft(LLMOutput):
    usage_principles: list[str]
    tier_1_high_frequency: list[str]
    tier_2_task_support: list[str]
    tier_3_daily_life: list[str]
    tier_4_heavyweight_low_frequency: list[str]
    tier_5_background_flavor: list[str]
    frequency_rules: list[str]


@dataclass(slots=True)
class TranslationProcessingModeDraft(LLMOutput):
    name: str
    guidance: list[str]
    examples: list[str]


@dataclass(slots=True)
class TranslationMappingGroupDraft(LLMOutput):
    category: str
    mappings: list[str]


@dataclass(slots=True)
class TranslationReplyPatternDraft(LLMOutput):
    scenario: str
    preferred: list[str]
    avoid: list[str]


@dataclass(slots=True)
class TranslationLayerProfileDraft(LLMOutput):
    purpose: list[str]
    general_principles: list[str]
    processing_modes: list[TranslationProcessingModeDraft]
    semantic_mappings: list[TranslationMappingGroupDraft]
    emotion_fidelity_rules: list[str]
    replying_patterns: list[TranslationReplyPatternDraft]
    forbidden_patterns: list[str]


@dataclass(slots=True)
class CharacterProfileDraft(LLMOutput):
    persona: PersonaProfileDraft
    world_state: WorldStateProfileDraft
    cast_relations: CastRelationsProfileDraft
    cast_pool: CastPoolProfileDraft
    translation_layer: TranslationLayerProfileDraft


@dataclass(slots=True)
class RelationshipProfileDraft(LLMOutput):
    setup_statement: list[str]
    relationship_definition: list[str]
    shared_past: list[str]
    relationship_tone: list[str]
    attitude_toward_user: list[str]
    how_it_affects_letters: list[str]
    intimacy_threshold: list[str]
    explicit_boundaries: list[str]
    warming_up_path: list[str]


@dataclass(slots=True)
class StoredInboundMessage:
    imap_uid: int
    message_id: str
    received_at: str
    from_email: str
    subject: str
    raw_path: str
    normalized_text_path: str
    body_text: str
    character_slug: str
    relationship_slug: str
    consumed_batch_id: str | None = None
    thread_message_id: str | None = None
    uidvalidity: int = 0
    body_html_present: bool = False
    attachments: list[AttachmentMeta] = field(default_factory=list)
    attempt_count: int = 0
    last_error: str | None = None
    last_attempt_at: str | None = None
    quarantined_at: str | None = None


@dataclass(slots=True)
class StoredOutboundMessage:
    message_id: str
    sent_at: str
    to_email: str
    subject: str
    raw_path: str
    image_path: str | None
    run_id: str
    batch_id: str
    character_slug: str
    relationship_slug: str
    delivery_status: str


@dataclass(slots=True)
class StoredRun:
    run_id: str
    batch_id: str
    started_at: str
    finished_at: str | None
    mode: str
    status: str
    error_stage: str | None
    stage1_path: str | None
    stage2_path: str | None
    character_slug: str
    relationship_slug: str
    error_message: str | None = None


@dataclass(slots=True)
class StoredAsset:
    asset_id: str
    run_id: str
    image_path: str
    scene_card: dict[str, Any]
    prompt_text: str
    created_at: str
    character_slug: str
    relationship_slug: str


@dataclass(slots=True)
class ManagedMemoryEntry:
    key: str
    content: str
    memory_type: str
    confidence: float
    durability: str
    evidence: list[str]
    source_dates: list[str]
    source_message_ids: list[str]
    created_at: str
    updated_at: str
    why_it_matters: str = ""
    status: str = "active"
    superseded_by: str = ""

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "ManagedMemoryEntry":
        return cls(
            key=_expect_string(payload, "key"),
            content=_expect_string(payload, "content"),
            memory_type=_expect_string(payload, "memory_type"),
            confidence=float(payload.get("confidence", 0.0)),
            durability=str(payload.get("durability", "")),
            evidence=[str(item) for item in payload.get("evidence", [])],
            source_dates=[str(item) for item in payload.get("source_dates", [])],
            source_message_ids=[str(item) for item in payload.get("source_message_ids", [])],
            created_at=str(payload.get("created_at", "")),
            updated_at=str(payload.get("updated_at", "")),
            why_it_matters=str(payload.get("why_it_matters", "")),
            status=str(payload.get("status", "active")) or "active",
            superseded_by=str(payload.get("superseded_by", "")),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ConflictNote:
    key: str
    memory_type: str
    existing_content: str
    new_content: str
    reason: str
    source_date: str
    source_message_ids: list[str]
    created_at: str
    occurrence_dates: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "ConflictNote":
        return cls(
            key=_expect_string(payload, "key"),
            memory_type=_expect_string(payload, "memory_type"),
            existing_content=_expect_string(payload, "existing_content"),
            new_content=_expect_string(payload, "new_content"),
            reason=_expect_string(payload, "reason"),
            source_date=_expect_string(payload, "source_date"),
            source_message_ids=[str(item) for item in payload.get("source_message_ids", [])],
            created_at=_expect_string(payload, "created_at"),
            occurrence_dates=_expect_string_list(payload, "occurrence_dates"),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class GeneratedImage:
    prompt_text: str
    image_bytes: bytes
    file_extension: str = "png"


@dataclass(slots=True)
class RunOutcome:
    success: bool
    run_id: str
    mode: str
    batch_id: str
    error_stage: str | None = None
    message: str = ""
    outbound_message_id: str | None = None
    image_generated: bool = False
    skipped: bool = False
