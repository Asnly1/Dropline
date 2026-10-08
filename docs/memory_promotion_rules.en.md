---
version: 0.3
principle: llm_proposes_code_decides
status: active
---

# Memory promotion rules

`dropline/memory_policy.py` defines execution thresholds and the English-only runtime instructions; `models.py` defines candidate types. This document is for maintainers, not a static model input. Stage 1 and Stage 2 instructions are generated from the same policy.

## Commit and recovery

The LLM proposes candidates; code decides promotion. Stage 2, image, and SMTP failures leave memory and episodes unchanged. After confirmed delivery, commit user memory, then character memory, then atomically mark consumption and run completion in SQLite.

An interrupted commit resumes before new mail, using the original batch and date without generating another reply. Each side's episode temporarily saves fixed `memory_updates`; successful writes clear them and set `memory_committed=true`. Retries cannot reopen quotas. Separate JSON files do not form a cross-file atomic transaction, so pending commits must finish before new work.

The project uses the current format with fresh data. Old episode `payload` fields and conflict notes without `occurrence_dates` are not converted.

## Candidates and sources

Stage 1 accepts five types: `user_profile`, `relationship_memory`, `active_arc`, `user_episode`, and `discard`. Stage 2 produces `character_episode`; it is not a Stage 1 candidate type.

Every candidate provides `content`, `type`, `evidence`, `confidence`, `durability`, `why_it_matters`, `source_message_id`, and `source_date`. Copy the full Message-ID of one actual email in this batch into source_message_id. With no inbound emails, emit no candidates.

The model's source_date is advisory. Code uses the referenced email's parsed date. A missing date contributes no independent date evidence and is not replaced with the processing date. Confidence is between 0 and 1; durability is transient, short, or stable. String arrays must contain strings, not coerced objects or numbers.

## Promotion conditions

| Type | Enforced conditions |
| --- | --- |
| user_profile | Confidence >= 0.85 and stable; explicit remember/long-term evidence, or matching observations on 2 distinct email dates within 90 days |
| relationship_memory | Confidence >= 0.8 and non-transient durability |
| New user active_arc | Confidence >= 0.75, non-transient, matching observations on 2 distinct email dates within 7 days; matching existing arcs can be updated |
| New character active_arc | Matching update suggestions on 2 consecutive calendar days; same-day sends and retries do not add days |
| Episode | Store summaries and observations for continuity and later evidence checks |

Explicit remember/long-term detection uses bounded Chinese and English phrases defined in policy, not arbitrary language understanding. Models should not classify temporary emotions, speculation, or invented user facts as stable facts. Code enforces structure, confidence, dates, and quotas; it does not independently establish factual truth.

Relationship facts go to `memory/relationship_memory.json`; static relationship.md and other character prompts remain read-only.

## Quotas and conflicts

Each inbound email can add at most 2 user_profile entries, 1 relationship_memory entry, and 1 user active_arc. Quotas are counted separately by source_message_id. Updates do not consume new-entry quotas. Over-quota candidates remain in user episode observations without immediate promotion. Keep at most 2 active arcs overall.

Supported Chinese negation forms, including like/dislike, need/do-not-need, is/is-not, and no-longer, create a conflict note while retaining the old fact. The new value replaces it only after confirmation on 2 distinct actual email dates; the resolved conflict is then removed. Missing dates do not count.

Negation normalization retains the predicate. This is bounded matching, not general semantic contradiction detection. A single explicit correction or a more specific statement does not automatically overwrite a fact.

## World timeline

`memory/world_timeline.json` records the character's own threads and supporting-cast notes and is maintained by code. Stage 2 proposes changes through `timeline_update_suggestion`; code adjudicates them as below and commits them with character-side memory after delivery.

| Rule | Enforced conditions |
| --- | --- |
| Order | Each letter applies completions, advances, new_threads, then cast_updates, taking only the first item of each |
| Advance and completion | The thread is open and its last_update is at least 2 days old; advances append to history |
| New thread | Fewer than 3 open threads after completions; id is `{start date}-{title slug}`, or `{start date}-thread-{n}` when the title has no ASCII slug |
| Cast | The name must appear in `cast_relations.md` or `cast_pool.md`; an existing entry has its note and since replaced |
| Input view | Stage 2 sees open threads and threads finished within 90 days |

Suggestions that break these rules are logged at INFO and ignored. Archived Stage 2 results without this field mean no change.

## Runtime limits

Recent episodes supply context; historical files remain available for audit. No background weekly deduplication, automatic decay, 30-day deletion, or immediate superseded marking is implemented. Stage 2 can archive a resolved active arc; prior episodes and archives remain.

SMTP acceptance and the local sent flag are not one transaction. Uncertain acceptance can cause duplicate delivery of the same Message-ID on retry. Batches already marked sent resume local commits without another send.
