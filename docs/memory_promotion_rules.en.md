---
version: 0.4
principle: llm_proposes_code_decides
status: active
---

# Memory promotion rules

`dropline/memory_policy.py` defines execution thresholds, detection word lists, and the English-only runtime instructions; `dropline/memory.py` applies them; `models.py` defines candidate types. This document is for maintainers, not a static model input. Stage 1 and Stage 2 instructions are generated from the same policy.

## Commit and recovery

The LLM proposes candidates; code decides promotion. Stage 2, image, and SMTP failures leave memory and episodes unchanged. After confirmed delivery, commit user memory, then character memory, then atomically mark consumption and run completion in SQLite.

An interrupted commit resumes before new mail, using the original batch and date without generating another reply. Each side's episode temporarily saves fixed `memory_updates`; successful writes clear them and set `memory_committed=true`. Retries cannot reopen quotas. Separate JSON files do not form a cross-file atomic transaction, so pending commits must finish before new work.

The project uses the current format with fresh data. Old episode `payload` fields and conflict notes without `occurrence_dates` are not converted.

## Candidates and sources

Stage 1 accepts five types: `user_profile`, `relationship_memory`, `active_arc`, `user_episode`, and `discard`. Stage 2 produces `character_episode`; it is not a Stage 1 candidate type.

Every candidate provides `content`, `type`, `evidence`, `confidence`, `durability`, `why_it_matters`, `source_message_id`, and `source_date`. Copy the full Message-ID of one actual email in this batch into source_message_id. With no inbound emails, emit no candidates. `evidence` must be a verbatim quote of the user's own words from that email, in its original language; language repair leaves `evidence`, `source_date`, and `source_message_id` untouched, and code copies them back from the original output after a repair.

The model's source_date is advisory. Code uses the referenced email's parsed date. A missing date contributes no independent date evidence and is not replaced with the processing date. Confidence is between 0 and 1; durability is transient, short, or stable. String arrays must contain strings, not coerced objects or numbers.

## Promotion conditions

Code checks each candidate in this order and stops at the first failed step; the candidate then stays in the user episode observations only:

1. Grounding: after NFKC folding, lowercasing, and keeping only letters and digits, `evidence` is contained in the source email's subject or body; or it matches one sentence of that email near-verbatim (CJK 3-character fragment coverage of at least 0.8, English word coverage of at least 0.8) with the same negation state. Quotes shorter than 4 CJK characters and 2 English words never count. Sentences split on `。！？!?；;`, line breaks, and ASCII periods that are not inside a number.
2. Tombstones: content that matches a record in `memory/suppressed.json` under the same-content rule of step 5 is not written.
3. Hard gates: a `transient` candidate is never written and can never trigger a conflict override. `active_arc` needs confidence of at least 0.75. `user_profile` and `relationship_memory` skip the confidence, stable, and moment-wording checks when the user explicitly asked or corrected; otherwise `user_profile` needs confidence of at least 0.85, `stable`, and content without wording tied to the moment ("today", "tonight", "this week", "今天", "这周" ...), and `relationship_memory` needs confidence of at least 0.8.
4. Conflicts: see "Quotas and conflicts". The conflict check runs before the same-content merge.
5. Same content: an active entry that is identical after normalization, or where one contains the other and the contained one is at least 8 characters long, absorbs the sources, dates, and evidence; this uses no new-entry quota.
6. Repeated evidence: a new entry without an explicit request or correction needs the same content on at least 2 distinct actual email dates: within 90 days for `user_profile` and `relationship_memory`, within 7 days for a user-side `active_arc`. Each observation is dated by the email its `source_message_id` names; an observation from the current batch counts only when its evidence is found in that email; several emails on one date and retries add no dates.
7. Quotas and capacity: see "Quotas and conflicts".

An explicit request is an imperative "记住 / 请记得 / 别忘了 / 以后叫我 / remember / don't forget / keep in mind / call me …" in the sentence that quotes the candidate's `evidence` (the sentence and the evidence contain each other after normalization, or share at least 0.5 of their 3-character fragments). "不要记住", "别记住", "我记得小时候", "I don't remember", "Do you remember", and "call me when / if / later …" do not count, and neither does "remember" or "long-term" inside the `evidence` itself.

An explicit correction is "我说错了 / 更正 / 纠正 / 不是……而是 / I misspoke / correction / to be clear / I meant" in the sentence that quotes the `evidence`; "其实 / actually" counts only with a negation in the same sentence or a reference to an earlier letter ("之前 / 上次 / 刚才 / 上封信 / earlier / last time …").

| Type | Enforced conditions |
| --- | --- |
| user_profile | Grounded; non-transient; an explicit request or correction, or else confidence >= 0.85, stable, no wording tied to the moment, and matching observations on 2 distinct email dates within 90 days |
| relationship_memory | Grounded; non-transient; an explicit request or correction, or else confidence >= 0.8 and matching observations on 2 distinct email dates within 90 days |
| New user active_arc | Grounded; confidence >= 0.75, non-transient, matching observations on 2 distinct email dates within 7 days; matching existing arcs can be updated |
| New character active_arc | Matching update suggestions on 2 consecutive calendar days; same-day sends and retries do not add days; deleted (tombstoned) content is not written back |
| Episode | Store summaries, observations, and Stage 1 open_loops for continuity and later evidence checks |

These checks are bounded text rules, not arbitrary language understanding. Models should not classify temporary emotions, speculation, or invented user facts as stable facts. Code enforces structure, grounding, confidence, dates, and quotas; it does not independently establish factual truth.

Relationship facts go to `memory/relationship_memory.json`; static relationship.md and other character prompts remain read-only.

## Quotas and conflicts

Each inbound email can add at most 2 user_profile entries, 1 relationship_memory entry, and 1 user active_arc. Quotas are counted separately by source_message_id and filled in descending confidence within one email; updates and conflict overrides do not consume new-entry quotas. Over-quota candidates remain in user episode observations without immediate promotion. Keep at most 2 active arcs with status active; superseded entries count toward neither capacity nor matching.

Conflict detection: exactly one of the two statements contains a negation, and after mapping negated wording to its affirmative form and folding English plurals and third-person -s, the two are identical or one contains the other with the contained one at least 8 characters long. The map rewrites 不喜欢, 不需要, 不愿意, 不希望, 不打算, 不习惯, 不想, 不是, 没有, 不爱, 不会, 不能, 不吃, 不敢 to their affirmative forms, removes 再也不, 不再, 并非, 从不, 从未, 没, and handles English not, never, no longer, stopped, do not / does not, don't / doesn't, is not / isn't. A bare 不 is not treated as a negation.

On a conflict the old entry stays and `conflict_notes.json` records the old value, the new value, and the email dates. The new value replaces the old one either at once, when the user explicitly corrected it in a sentence quoting the new content and the new content passes the hard gates (not for `active_arc`), or after the same conflict note collects 2 distinct actual email dates. Missing dates do not count. The replaced entry is kept with `status: superseded` and `superseded_by` pointing at the new entry, the conflict note is removed, and superseded entries are left out of the Stage 1 and Stage 2 prompts. The "more specific statement wins" path is not automated, and the negation map is not general semantic contradiction detection.

Content that is learned again or added by hand and matches a retired entry by key or after normalization revives that entry as active and merges its sources instead of creating a duplicate key.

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

Episodes from the last 7 days are read into the prompts as context; historical files remain available for audit. No background weekly deduplication, automatic decay, or 30-day deletion is implemented. Stage 2 can archive a resolved active arc, which deletes it from active_arc without a separate archive; prior episodes and run archives remain.

The local `dropline memory-ui` page adds, edits, and deletes entries, settles conflicts (keep the existing value or take the new one), and restores deleted memories; page writes share the pipeline run lock and are refused while an outbound batch is unfinished (sent but its memory not yet committed, or awaiting a resend after an SMTP failure), because the next run resumes that batch first. Deleting an active entry leaves a tombstone in `memory/suppressed.json`, so neither Stage 1 candidates nor Stage 2 active_arc updates can write that content back; deleting a superseded entry leaves no tombstone; adding the same content by hand removes the tombstone. A hand-added entry counts as the user's own statement, and active entries in the same file that conflict with it become superseded. Adding an active arc by hand is refused while 2 active arcs exist.

SMTP acceptance and the local sent flag are not one transaction. Uncertain acceptance can cause duplicate delivery of the same Message-ID on retry. Batches already marked sent resume local commits without another send.
