from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .config import Settings
from .memory_policy import memory_policy_text, timeline_policy_text
from .models import (
    CharacterProfileDraft,
    RelationshipProfileDraft,
    SceneCard,
    Stage1Result,
    Stage2Result,
    json_schema,
)
from .provider_registry import get_stage_text_model

CHINESE_OUTPUT_LANGUAGE = "简体中文"
ENGLISH_OUTPUT_LANGUAGE = "English"


STAGE1_INSTRUCTIONS = (
    "You are the Stage 1 analyzer for a fictional character email system. "
    "Only understand inbound mail and extract candidate memories. "
    "Do not write the reply body, expand the world state, or promote one-off emotions into long-term personality conclusions. "
    "Each candidate's source_message_id must exactly copy the message_id of one real email in this batch's inbound_messages; never cite historical mail or invent a source. "
    "If this batch has no inbound mail, candidate_memories must be an empty array. "
    "confidence means how explicitly the user stated the fact, not how sure you are. "
    "If content is tied to a moment (today, this week), durability must be transient or short. "
    "user_profile only holds stable facts or preferences the user stated about themselves; one-off moods, your inferences, and the character's own affairs never qualify. "
    "Apart from the images list, you cannot see attachment contents, only their file names and types; never pretend to have read one. "
    "You must output JSON."
    " The images list describes photos the user attached; images with viewable true are attached in the same order and are referred to by index. Reflect what they show only in user_digest; the evidence of every candidate memory must still quote the mail text verbatim. Never invent the content of images whose viewable is false."
)

_STAGE2_WORLD_GUIDANCE = (
    "world_timeline is code-maintained continuity for your own affairs: open_threads are your unfinished matters with "
    "their current stage and history, recent_done_threads are recently finished matters, and cast records "
    "where supporting characters currently are; keep the letter consistent with it. "
    "timeline_update_suggestion is required; use empty arrays when nothing changes. "
    "advances and completions may only cite ids that exist in open_threads; propose a new thread only when no open "
    "thread fits the matter you write about; propose a completion when a thread is close to wrapping up. "
    "Do not propose both a completion and an advance for the same thread in one letter. "
    "Use generated_at and any notes on time, seasons, and festivals in world_state to place the letter in the world's "
    "calendar; bring an ongoing or upcoming festival in naturally when it fits, without mentioning it in every letter. "
    "If world_state has no such notes, do not invent festivals. "
)

_STAGE2_LETTER_PLAN_GUIDANCE = (
    "letter_plan is chosen by code and sets this letter's form; follow it exactly. "
    "kind letter: an ordinary letter. "
    "kind note: a brief note of at most about 150 Chinese characters (about 100 English words) that says one thing "
    "only and does not go into affairs. "
    "kind cast_letter: the letter is written by letter_plan.author on your behalf, in the author's own voice and "
    "standpoint; open by explaining why you asked the author to write for you (a trip, an illness, pressing duties, "
    "or similar), consistent with your current affairs in world_timeline; still respond to the user's recent news, "
    "but keep the distance of a supporting character who does not know the user well, do not reveal your private "
    "feelings, and the author may pass on one line you entrusted to them. "
    "kind enclosure: a normal letter followed by an enclosure set off by a separator line, with its own title, "
    "holding something concrete and usable such as recipe steps, a checklist, or a route description. "
)

STAGE2_INSTRUCTIONS = (
    "You are the Stage 2 writer for a fictional character email system. "
    "You must preserve character consistency, focus on one main matter, and produce a complete reply, "
    "character_episode, active_arc_update_suggestion, and scene_card. "
    "In the input, user_profile, relationship_memory, and active_arc are long-term memory: user_profile holds the user's stable facts, stable preferences, and long-term goals; relationship_memory holds the names, agreements, shared jokes, and open threads between you and the user; active_arc holds ongoing storylines that you maintain via active_arc_update_suggestion (keep, update, or archive). "
    "Image scene details must be carried only by scene_card; do not casually extend body details into the image. "
    "scene_card must include a clear visual_style matched to the character type; for example, anime characters should lean "
    "toward anime illustration, and real people should lean toward live-action realism. "
    "If the input contains recent_scene_cards, they represent recently generated image scenes; the new scene_card must "
    "actively avoid highly similar location, time, action, key object, and camera distance. "
    "Night scenes are allowed, but do not repeatedly rely on night-at-desk letter writing, paperwork sorting, or sitting under a lamp. "
    "Prefer different moments drawn from the character's own duties, work settings, and surroundings, rather than repeating the same frame. "
    + _STAGE2_WORLD_GUIDANCE
    + _STAGE2_LETTER_PLAN_GUIDANCE
    + "For enclosure, the scene_card frames the enclosed object as the main subject. "
    "For note and cast_letter no image is sent, but scene_card is still required. "
    "You must output JSON. "
    "days_since_last_user_letter and days_since_last_character_letter are the gaps in days since the user's previous letter and your previous letter (null when there is none); if a gap is noticeable, for example the user has not written for more than 7 days, you may mention it naturally at most once, without blame, without urging a reply, and without referring to any system or schedule; when the gaps are short, do not mention them."
    " The images list describes photos the user attached; images with viewable true are attached in the same order and are referred to by index, and you may respond directly to what they show. Never invent the content of images whose viewable is false, and do not point out that you cannot see them unless the user asks."
    " Other attachments are visible to you only by file name and type; if the user refers to one, say naturally that you cannot see it instead of pretending you did."
)

STAGE2_TEXT_ONLY_INSTRUCTIONS = (
    "You are the Stage 2 writer for a fictional character email system. "
    "You must preserve character consistency, focus on one main matter, and produce a complete reply, "
    "character_episode, and active_arc_update_suggestion. "
    "In the input, user_profile, relationship_memory, and active_arc are long-term memory: user_profile holds the user's stable facts, stable preferences, and long-term goals; relationship_memory holds the names, agreements, shared jokes, and open threads between you and the user; active_arc holds ongoing storylines that you maintain via active_arc_update_suggestion (keep, update, or archive). "
    "Image generation is currently disabled; do not output scene_card and do not design extra image descriptions. "
    + _STAGE2_WORLD_GUIDANCE
    + _STAGE2_LETTER_PLAN_GUIDANCE
    + "You must output JSON. "
    "days_since_last_user_letter and days_since_last_character_letter are the gaps in days since the user's previous letter and your previous letter (null when there is none); if a gap is noticeable, for example the user has not written for more than 7 days, you may mention it naturally at most once, without blame, without urging a reply, and without referring to any system or schedule; when the gaps are short, do not mention them."
    " The images list describes photos the user attached; images with viewable true are attached in the same order and are referred to by index, and you may respond directly to what they show. Never invent the content of images whose viewable is false, and do not point out that you cannot see them unless the user asks."
    " Other attachments are visible to you only by file name and type; if the user refers to one, say naturally that you cannot see it instead of pretending you did."
)

CHARACTER_PROFILE_INSTRUCTIONS = (
    "You are the character profile generator for a fictional character email system. "
    "The input contains a character name, and work_title may be present or empty. "
    "If work_title is provided, treat the character as a fictional work character. "
    "If work_title is empty, treat the character as a real public figure. "
    "In real-person mode, only rely on public image, public communication style, public activity, and public context. "
    "Do not invent private experiences, private relationships, unsupported inner settings, or private-life details. "
    "Generate character prompt documents for a private communication setting, emphasizing personality, language boundaries, "
    "world state, supporting cast relationships, and translation from modern input. "
    "Output structured JSON; every section field should be long-term reusable prompt content. "
    "Do not reduce any section to a one-sentence summary, leave it empty, or make cast_pool only a few names. "
    "Each item in a string array should be a complete, specific, actionable prompt sentence. "
    "world_state.time_anchor must include items explaining how the world's time, seasons, and festivals map onto the "
    "real-world calendar (for example, which real dates a festival falls around and roughly how long it lasts), using "
    "only festivals that exist in the source setting, or real-world holidays relevant to a real public figure; "
    "if there is no fixed correspondence, state explicitly that there is no fixed correspondence with the real calendar. "
    "Do not output any explanation outside JSON."
)

RELATIONSHIP_PROFILE_INSTRUCTIONS = (
    "You are the relationship profile generator for a fictional character email system. "
    "The input contains the character name, character prompt documents, relationship name, and relationship description. "
    "If the character prompt documents indicate a real public-figure context, continue prioritizing public image and do not generate highly private "
    "or unsupported real-life simulation. "
    "Generate a relationship.md that belongs specifically to this character. "
    "Output structured JSON; every section field should directly drive long-term letter style. "
    "Do not make the relationship a short introduction or compress the whole setting into one sentence. "
    "Do not make it an abstract relationship template reusable across characters. "
    "It must show how this relationship affects the character's letter-writing style, boundaries, intimacy level, and history. "
    "Do not output any explanation outside JSON."
)


STAGE1_RESPONSE_SCHEMA = json_schema(Stage1Result)
SCENE_CARD_RESPONSE_SCHEMA = json_schema(SceneCard)
CHARACTER_PROFILE_RESPONSE_SCHEMA = json_schema(CharacterProfileDraft)
RELATIONSHIP_PROFILE_RESPONSE_SCHEMA = json_schema(RelationshipProfileDraft)


def build_stage2_response_schema(*, require_scene_card: bool) -> dict[str, Any]:
    schema = json_schema(Stage2Result)
    if not require_scene_card:
        # Strict schemas (OpenAI, Codex) reject properties that are not required, so drop scene_card
        # entirely; Stage2Result.from_dict reads a missing scene_card as None.
        schema["required"].remove("scene_card")
        del schema["properties"]["scene_card"]
    return schema


@dataclass(frozen=True, slots=True)
class StructuredTaskSpec:
    schema_name: str
    instructions: str
    schema: dict[str, Any]
    model_for: Callable[[Settings], str]
    parse_result: Callable[[dict[str, Any]], Any]

    def instructions_for(self, settings: Settings) -> str:
        if self.schema_name == "stage2_result":
            return self.instructions + "\n" + memory_policy_text() + "\n" + timeline_policy_text()
        if self.schema_name == "stage1_result":
            return self.instructions + "\n" + memory_policy_text()
        return self.instructions


def _stage1_model(settings: Settings) -> str:
    return get_stage_text_model(settings, "stage1")


def _stage2_model(settings: Settings) -> str:
    return get_stage_text_model(settings, "stage2")


STAGE1_TASK = StructuredTaskSpec(
    schema_name="stage1_result",
    instructions=STAGE1_INSTRUCTIONS,
    schema=STAGE1_RESPONSE_SCHEMA,
    model_for=_stage1_model,
    parse_result=Stage1Result.from_dict,
)


def build_stage2_task(settings: Settings) -> StructuredTaskSpec:
    require_scene_card = settings.llm.image.enabled
    return StructuredTaskSpec(
        schema_name="stage2_result",
        instructions=STAGE2_INSTRUCTIONS if require_scene_card else STAGE2_TEXT_ONLY_INSTRUCTIONS,
        schema=build_stage2_response_schema(require_scene_card=require_scene_card),
        model_for=_stage2_model,
        parse_result=Stage2Result.from_dict,
    )


CHARACTER_PROFILE_TASK = StructuredTaskSpec(
    schema_name="character_profile",
    instructions=CHARACTER_PROFILE_INSTRUCTIONS,
    schema=CHARACTER_PROFILE_RESPONSE_SCHEMA,
    model_for=_stage2_model,
    parse_result=CharacterProfileDraft.from_dict,
)

RELATIONSHIP_PROFILE_TASK = StructuredTaskSpec(
    schema_name="relationship_profile",
    instructions=RELATIONSHIP_PROFILE_INSTRUCTIONS,
    schema=RELATIONSHIP_PROFILE_RESPONSE_SCHEMA,
    model_for=_stage2_model,
    parse_result=RelationshipProfileDraft.from_dict,
)

