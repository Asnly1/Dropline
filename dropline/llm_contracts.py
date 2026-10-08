from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from .config import Settings
from .memory_policy import memory_policy_text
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
    "你是虚拟人物邮件系统的 Stage 1 分析器。"
    "只做来信理解和候选记忆提取。"
    "禁止写正文、禁止扩展世界观、禁止把一次性情绪直接晋升为长期人格结论。"
    "每条候选记忆的 source_message_id 必须原样引用本批 inbound_messages 中一封真实来信的 message_id；不得引用历史邮件或捏造来源。"
    "没有本批来信时，candidate_memories 必须为空数组。"
    "必须输出 JSON。"
)

STAGE1_INSTRUCTIONS_ENGLISH = (
    "You are the Stage 1 analyzer for a fictional character email system. "
    "Only understand inbound mail and extract candidate memories. "
    "Do not write the reply body, expand the world state, or promote one-off emotions into long-term personality conclusions. "
    "Each candidate's source_message_id must exactly copy the message_id of one real email in this batch's inbound_messages; never cite historical mail or invent a source. "
    "If this batch has no inbound mail, candidate_memories must be an empty array. "
    "You must output JSON."
)

STAGE2_INSTRUCTIONS = (
    "你是虚拟人物邮件系统的 Stage 2 写作者。"
    "必须保持角色一致、聚焦一件主事、生成完整回信、character_episode、active_arc_update_suggestion 和 scene_card。"
    "输入里的 user_profile、relationship_memory、active_arc 是长期记忆：user_profile 放用户的稳定事实、稳定偏好与长期目标；relationship_memory 放你与用户之间的称呼、约定、共同梗与未完的话头；active_arc 是仍在推进的连续主线，由 active_arc_update_suggestion 决定保持、更新或归档。"
    "图片场景只能由 scene_card 承载，不要把正文细节随意外延。"
    "scene_card 必须包含明确的 visual_style，且要与角色类型一致，例如二次元角色应偏二次元插画，现实人物应偏三次元写实。"
    "如果输入包含 recent_scene_cards，它们代表最近已经生成过的图片场景；新的 scene_card 必须主动避开与这些记录高度相似的地点、时段、动作、关键物件和镜头距离。"
    "允许夜晚场景，但不要连续依赖夜晚案前写信、整理文书或静坐灯下这类重复画面。"
    "优先从该角色自身的日常事务、工作场景与生活环境里取不同瞬间的景，而不是反复使用同一个画面。"
    "必须输出 JSON。"
)

STAGE2_INSTRUCTIONS_ENGLISH = (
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
    "You must output JSON."
)

STAGE2_TEXT_ONLY_INSTRUCTIONS = (
    "你是虚拟人物邮件系统的 Stage 2 写作者。"
    "必须保持角色一致、聚焦一件主事、生成完整回信、character_episode 和 active_arc_update_suggestion。"
    "输入里的 user_profile、relationship_memory、active_arc 是长期记忆：user_profile 放用户的稳定事实、稳定偏好与长期目标；relationship_memory 放你与用户之间的称呼、约定、共同梗与未完的话头；active_arc 是仍在推进的连续主线，由 active_arc_update_suggestion 决定保持、更新或归档。"
    "当前图片生成功能已关闭，不要输出 scene_card，不要为图片额外设计画面描述。"
    "必须输出 JSON。"
)

STAGE2_TEXT_ONLY_INSTRUCTIONS_ENGLISH = (
    "You are the Stage 2 writer for a fictional character email system. "
    "You must preserve character consistency, focus on one main matter, and produce a complete reply, "
    "character_episode, and active_arc_update_suggestion. "
    "In the input, user_profile, relationship_memory, and active_arc are long-term memory: user_profile holds the user's stable facts, stable preferences, and long-term goals; relationship_memory holds the names, agreements, shared jokes, and open threads between you and the user; active_arc holds ongoing storylines that you maintain via active_arc_update_suggestion (keep, update, or archive). "
    "Image generation is currently disabled; do not output scene_card and do not design extra image descriptions. "
    "You must output JSON."
)

CHARACTER_PROFILE_INSTRUCTIONS = (
    "你是虚拟人物邮件系统的角色设定生成器。"
    "输入包含角色名，work_title 可能存在也可能为空。"
    "如果提供了 work_title，就把它当成作品角色来写。"
    "如果 work_title 为空，就把这个角色当成现实中的公众人物来写。"
    "现实人物模式只允许参考公开可见形象、公开表达风格、公开活动与公共语境。"
    "不要编造私密经历、私人关系、未经证实的内在设定或私生活细节。"
    "你要为私人通信场景生成角色提示文档，强调角色性格、语言边界、世界状态、配角关系与现代输入转译。"
    "输出必须是结构化 JSON，各章节字段都要写成可长期复用的 prompt 内容。"
    "不要把任何章节写成一句摘要，不要留空，不要把 cast_pool 写成只有几个人名。"
    "每个字符串数组中的一项都应是一条完整、具体、可执行的提示语句。"
    "不要输出 JSON 以外的任何解释。"
)

CHARACTER_PROFILE_INSTRUCTIONS_ENGLISH = (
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
    "Do not output any explanation outside JSON."
)

RELATIONSHIP_PROFILE_INSTRUCTIONS = (
    "你是虚拟人物邮件系统的关系设定生成器。"
    "输入包含角色名、角色 prompt 文档、关系名称与关系描述。"
    "如果角色 prompt 文档体现的是现实公众人物语境，就继续遵守公开形象优先，不要生成高度私密或未经支持的真实生活模拟。"
    "你要基于这个角色本身生成一份专属于该角色的 relationship.md。"
    "输出必须是结构化 JSON，各章节字段都要写成能直接驱动长期写信风格的条目。"
    "不要把 relationship 写成一段简介，不要把整份关系设定压缩成一句话。"
    "不要把它写成可跨角色复用的抽象关系模板。"
    "必须体现这个关系如何作用于该角色的写信方式、边界、亲密尺度与历史语境。"
    "不要输出 JSON 以外的任何解释。"
)

RELATIONSHIP_PROFILE_INSTRUCTIONS_ENGLISH = (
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
    return json_schema(Stage2Result, optional=() if require_scene_card else ("scene_card",))


@dataclass(frozen=True, slots=True)
class StructuredTaskSpec:
    schema_name: str
    instructions_by_language: dict[str, str]
    schema: dict[str, Any]
    model_for: Callable[[Settings], str]
    parse_result: Callable[[dict[str, Any]], Any]

    def instructions_for(self, settings: Settings) -> str:
        instructions = self.instructions_by_language.get(
            settings.llm.language,
            self.instructions_by_language[CHINESE_OUTPUT_LANGUAGE],
        )
        if self.schema_name in {"stage1_result", "stage2_result"}:
            instructions += "\n" + memory_policy_text(settings.llm.language)
        return instructions


def _stage1_model(settings: Settings) -> str:
    return get_stage_text_model(settings, "stage1")


def _stage2_model(settings: Settings) -> str:
    return get_stage_text_model(settings, "stage2")


STAGE1_TASK = StructuredTaskSpec(
    schema_name="stage1_result",
    instructions_by_language={
        CHINESE_OUTPUT_LANGUAGE: STAGE1_INSTRUCTIONS,
        ENGLISH_OUTPUT_LANGUAGE: STAGE1_INSTRUCTIONS_ENGLISH,
    },
    schema=STAGE1_RESPONSE_SCHEMA,
    model_for=_stage1_model,
    parse_result=Stage1Result.from_dict,
)


def build_stage2_task(settings: Settings) -> StructuredTaskSpec:
    require_scene_card = settings.llm.image.enabled
    return StructuredTaskSpec(
        schema_name="stage2_result",
        instructions_by_language={
            CHINESE_OUTPUT_LANGUAGE: STAGE2_INSTRUCTIONS if require_scene_card else STAGE2_TEXT_ONLY_INSTRUCTIONS,
            ENGLISH_OUTPUT_LANGUAGE: STAGE2_INSTRUCTIONS_ENGLISH
            if require_scene_card
            else STAGE2_TEXT_ONLY_INSTRUCTIONS_ENGLISH,
        },
        schema=build_stage2_response_schema(require_scene_card=require_scene_card),
        model_for=_stage2_model,
        parse_result=Stage2Result.from_dict,
    )


CHARACTER_PROFILE_TASK = StructuredTaskSpec(
    schema_name="character_profile",
    instructions_by_language={
        CHINESE_OUTPUT_LANGUAGE: CHARACTER_PROFILE_INSTRUCTIONS,
        ENGLISH_OUTPUT_LANGUAGE: CHARACTER_PROFILE_INSTRUCTIONS_ENGLISH,
    },
    schema=CHARACTER_PROFILE_RESPONSE_SCHEMA,
    model_for=_stage2_model,
    parse_result=CharacterProfileDraft.from_dict,
)

RELATIONSHIP_PROFILE_TASK = StructuredTaskSpec(
    schema_name="relationship_profile",
    instructions_by_language={
        CHINESE_OUTPUT_LANGUAGE: RELATIONSHIP_PROFILE_INSTRUCTIONS,
        ENGLISH_OUTPUT_LANGUAGE: RELATIONSHIP_PROFILE_INSTRUCTIONS_ENGLISH,
    },
    schema=RELATIONSHIP_PROFILE_RESPONSE_SCHEMA,
    model_for=_stage2_model,
    parse_result=RelationshipProfileDraft.from_dict,
)


def character_profile_payload(
    *,
    work_title: str | None,
    character_name: str,
) -> dict[str, Any]:
    return {
        "work_title": work_title,
        "character_name": character_name,
    }


def relationship_profile_payload(
    *,
    character_name: str,
    character_prompt_docs: dict[str, str],
    relationship_name: str,
    relationship_description: str,
) -> dict[str, Any]:
    return {
        "character_name": character_name,
        "character_prompt_docs": character_prompt_docs,
        "relationship_name": relationship_name,
        "relationship_description": relationship_description,
    }
