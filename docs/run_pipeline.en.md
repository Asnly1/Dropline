---
version: 0.2
status: active
pipeline_mode: profile_first
---

# run_pipeline.en.md

## 1. Goal

Each system run is based only on the current active profile:

- Character prompts come from `profiles/characters/<character_slug>/prompt/`.
- Relationship prompts come from `profiles/characters/<character_slug>/relationships/<relationship_slug>/prompt/`.
- Runtime memory and archives come from `profiles/characters/<character_slug>/sessions/<relationship_slug>/`.

Core principles:

1. Static prompt documents are read-only.
2. The LLM only proposes candidate memories; code decides what to write.
3. Stage 2, image, or SMTP failure leaves memory and episodes unchanged; commit only after confirmed delivery.
4. All inputs and outputs must be archived and traceable.

## 2. Document Sources

### Character Prompt

- `persona.md`
- `world_state.md`
- `cast_relations.md`
- `cast_pool.md`
- `translation_layer.md`

### Relationship Prompt

- `relationship.md`

### Global Rules

- `dropline/memory_policy.py` is the source of promotion constants and bilingual runtime instructions.
- The Markdown memory rules are human-readable documentation, no longer static prompt inputs.

### Session Memory

- `memory/user_profile.json`
- `memory/relationship_memory.json`
- `memory/active_arc.json`
- `memory/conflict_notes.json`
- `episodes/user/*.json`
- `episodes/character/*.json`

## 3. Pipeline

```text
scheduler / run_once
  -> load active profile
  -> resume any unfinished outbound batch before fetching new mail
  -> fetch unprocessed inbound mail
  -> normalize and archive
  -> Stage 1: inbound understanding + candidate memories
  -> validate candidate source_message_id and archive candidates without committing memory
  -> Stage 2: character reply + character_episode, plus scene_card when image generation is enabled
  -> image generation
  -> persist the fixed inbound set, Stage 1/2 paths, and pending outbound checkpoint
  -> SMTP send
  -> mark sent, commit user/character memory and episodes idempotently using the original batch date
  -> complete consumption and original/recovery runs in one SQLite transaction
```

## 4. Stage 1 Input

- Rules generated from `memory_policy.py` in the configured output language
- Current `relationship.md`
- Current session memory
- Recent `episodes/user`
- Recent `episodes/character`
- This batch of inbound messages

## 5. Stage 2 Input

- Current character prompt
- Current `relationship.md`
- Current session memory
- Recent `episodes/user`
- Recent `episodes/character`
- `stage1_result`

## 6. Output Constraints

Stage 2 must output:

- `subject`
- `body`
- `character_episode`
- `active_arc_update_suggestion`
- `scene_card`, only when `llm.image.enabled=true`; it may be omitted when image generation is disabled

`character_episode` only represents short-term continuity left by this character in the current communication. It must not rewrite static character prompts.

Every candidate requires the `source_message_id` of one real inbound email. New-entry quotas are counted per source email, and dates come from that email rather than the model's `source_date`. New character arcs require evidence on 2 consecutive calendar days.

Each side's episode temporarily stores its fixed `memory_updates`; successful file writes remove that pending content and set `memory_committed`. Recovery precedes new batches, preventing duplicate promotion or renewed quotas. Individual JSON replacement and final SQLite completion are recoverable, not one cross-filesystem atomic transaction. An uncertain SMTP acceptance can still cause duplicate delivery of the same Message-ID on retry.
