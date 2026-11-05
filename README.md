# dropline

> A locally-run AI virtual character mail system — let AI characters stay in touch with you through **real email inboxes**, long-term.

🌏 中文: [README.cn.md](README.cn.md)

[![CI](https://github.com/Asnly1/dropline/actions/workflows/ci.yml/badge.svg)](https://github.com/Asnly1/dropline/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-%E2%89%A5%203.12-blue)
![Platform](https://img.shields.io/badge/Platform-macOS%20%7C%20Windows-lightgrey)
![Storage](https://img.shields.io/badge/Storage-SQLite%20%2B%20JSON%2FMarkdown-green)
![License](https://img.shields.io/badge/License-MIT-yellow)

---

## ✨ Highlights

- 📬 **Real email communication** — IMAP/SMTP driven, not a chat window. All correspondence lives in your mailbox forever.
- 👥 **Profile-first structure** — each `character × relationship` pair has its own prompts, memory, and archive.
- 🧠 **Two-stage LLM pipeline** — Stage 1 understands the incoming letter and extracts candidate memories; Stage 2 writes the reply in character.
- **Antigravity CLI support** — use your saved Google login for both text stages and character/relationship generation, without a model API key. See [setup and image limitations](#antigravity-cli-provider).
- **Claude subscription support** — use Claude CLI for both text stages and character/relationship generation, without a model API key. See [setup](#claude-subscription-provider).
- **Codex subscription support** — use your ChatGPT subscription through Codex CLI for text and the built-in Image Gen tool for pictures, without a model API key. See [setup](#codex-subscription-provider).
- 🖼️ **Optional image generation** — Stage 2 produces a `scene_card` rendered by a separate image provider. Failures halt the run cleanly.
- ⏰ **Cross-platform scheduling** — one-command install for macOS `launchd` and Windows Task Scheduler.
- 🔒 **Local, auditable storage** — run state in SQLite; long-term memory and episodes are plain JSON files you can read and hand-edit.

> ⚠️ **Privacy — "local" means storage, not processing.** dropline is **not** a local-model setup. Every run sends the incoming mail body, your memory files, and the character prompts to whichever external LLM / image provider you configure (OpenAI, Gemini, Anthropic, …). Only storage stays on your machine — pick a provider you trust with that content. Images in incoming mail (JPEG / PNG / WebP; up to 5 per message, counted after skipping tiny or undecodable images) are also sent to the text provider when it supports image input; each image is sent once to Stage 1 and once to Stage 2, which adds to the request cost.

---

## 🏗️ How it works

One full pipeline run, end to end:

```mermaid
flowchart TD
    A[Scheduler or run-once] --> B[Load Active Profile<br/>character + relationship]
    B --> C[IMAP: fetch new mail]
    C --> D[Normalize inbound content]
    D --> E[Stage 1 LLM<br/>understand + candidate memories]
    E --> F[Archive candidate memories]
    F --> G[Stage 2 LLM<br/>compose in-character reply]
    G -->|image.enabled=true| H[Image generation]
    G -->|false| I[Skip image]
    H --> J[SMTP: send]
    I --> J
    J --> K[Commit memory + episodes<br/>Complete batch in state.db]
```

Key design choices:

- **LLM proposes, code decides** — Stage 1 only emits _candidate_ memories. The decision of what gets written, and to which file, is made by local code following [docs/memory_promotion_rules.en.md](docs/memory_promotion_rules.en.md).
- **Image is a hard gate** — if image generation is enabled and fails, the run aborts, no email is sent and memory stays untouched (set `llm.image.on_failure=text_only` to send a text-only email instead).
- **Recover before new work** — an unfinished outbound batch is resumed before checking for new mail. Generation and SMTP failures leave memory unchanged; after confirmed delivery, interrupted memory writes resume from the stored batch without generating another reply.
- **Everything is archived** — inputs, Stage 1/2 outputs, and the generated image for each run are saved under `archive/YYYY-MM-DD/run-*/`.

> 📬 **See a real run:** [**examples/conversation_keqing.en.md**](examples/conversation_keqing.en.md) walks through the opening letter Keqing sends on the first `run-once` and the first round of back-and-forth — with the real generated images, and a collapsible look at the Stage 1 memory candidates behind each reply. ([中文版](examples/conversation_keqing.cn.md))

---

## 📂 Profile layout

Three-tier directory — character, relationship, session — each independent:

```mermaid
flowchart LR
    P[profiles/] --> A[active.json]
    P --> C[characters/]
    C --> CN["&lt;character&gt;/"]
    CN --> M[meta.json]
    CN --> PR["prompt/<br/>persona · world_state<br/>cast_relations · cast_pool<br/>translation_layer"]
    CN --> R["relationships/&lt;rel&gt;/<br/>prompt/relationship.md"]
    CN --> S["sessions/&lt;rel&gt;/"]
    S --> MEM["memory/<br/>user_profile · relationship_memory<br/>active_arc · conflict_notes · world_timeline"]
    S --> EP["episodes/<br/>user/ + character/"]
    S --> AR["archive/YYYY-MM-DD/run-*"]
```

- `profiles/active.json` points to the currently active character + relationship.
- A **session** is uniquely identified by `character × relationship` — switching relationship gives you a brand-new memory space.
- The CLI matches a character by name, by `name / work title` (for example `刻晴 / 原神`) or by slug, and a relationship by name or slug. The relationship description is not used for matching.

---

## 🚀 Quickstart

### Requirements

- Python `>= 3.12`
- A mailbox (QQ / Gmail / 163 / etc.) with IMAP/SMTP app-password enabled — this becomes the **character's mailbox**
- An API key for an LLM provider, Codex CLI with a ChatGPT subscription login, Claude CLI with a Claude subscription login, or Antigravity CLI with a saved Google login

### Install

```bash
git clone <this-repo>
cd dropline
python3 -m pip install -e ".[dev]"
```

If you already use `uv`, this is also fine:

```bash
uv pip install -e ".[dev]"
```

After installation, you can run `dropline ...` directly or keep using `python3 -m dropline ...`.
For development checks:

```bash
python3 -m pytest
```

### Configure

Choose an API provider or follow the [Codex](#codex-subscription-provider), [Claude](#claude-subscription-provider), or [Antigravity CLI](#antigravity-cli-provider) setup. All options still require the character mailbox's IMAP/SMTP credentials.

The repo ships with a placeholder `config.example.yaml` at the root. Copy and edit that file directly.

```bash
cp config.example.yaml config.yaml   # optional private backup
# then edit config.yaml by hand
```

#### Core configuration

dropline talks to **two** mailboxes, so set both before the first run:

- **The character mailbox** — a real, dedicated email account the AI logs into to read your letters and send its replies. Give the character its own account; don't reuse your personal inbox.
- **Your inbox** (`primary_user_recipient`) — where the character's letters are delivered. You write _to_ the character mailbox; the character writes _back_ to you.

`allowlist_senders` is a hard gate: any inbound message from an address not on the list is ignored, so only you can reach the character.

```yaml
mail:
  allowlist_senders:
    - "you@example.com" # only mail from these senders is ever processed
  primary_user_recipient: "you@example.com" # replies land here (your own inbox)
  character_mailbox:
    address: "character@example.com"
    imap:
      host: "imap.example.com"
      port: 993
      ssl: true
      username: "character@example.com"
      password: "APP_PASSWORD" # a mail app-password, not your login password
      folder: "INBOX"
    smtp:
      host: "smtp.example.com"
      port: 465
      security: "ssl"
      username: "character@example.com"
      password: "APP_PASSWORD"

project:
  timezone: "America/Los_Angeles" # IANA name; anchors the schedule window
```

If you want to keep your real credentials only in your local dev copy, maintain `config.yaml` and pass `--config /absolute/path/config.yaml` when running commands.
If that private config file lives outside the repo root, explicitly set the real repo root under `project`:

```yaml
project:
  repo_root: "/absolute/path/to/dropline-repo"
```

When `project.repo_root` is omitted, dropline keeps the old behavior: the config file's parent directory is treated as the repo root.

SMTP transport security uses an explicit enum:

```yaml
mail:
  character_mailbox:
    smtp:
      security: "ssl" # ssl | starttls | none
```

`ssl` means direct `SMTP_SSL`, `starttls` means plain SMTP followed by STARTTLS, and `none` means no transport encryption. Both `ssl` and `starttls` verify the server certificate against the system trust store; `none` sends the password in cleartext and logs a warning on every send. IMAP is controlled by `imap.ssl` and verifies certificates the same way. Every mail socket has a 60-second timeout.

If you see `CERTIFICATE_VERIFY_FAILED`: dropline checks certificates against the system trust store and falls back to the `certifi` bundle when the Python build has no system CAs (common with python.org installers on macOS). A self-signed mail server needs its CA added to the system trust store, and `host` must be the name on the certificate, not an IP address.

#### Inbox cursor, quoted replies, and attachments

None of this is configurable; it is how the inbox pull always behaves:

- **UIDVALIDITY changes**: every inbox scan reads the IMAP folder's `UIDVALIDITY` and stores it in `state.db`. When the mailbox is rebuilt or migrated its UIDs are renumbered; dropline then logs an ERROR, resets the `last_seen_imap_uid` cursor to 0, and rescans the inbox from the date of the first outbound letter. Letters already stored are deduplicated by `Message-ID`, so none of them is answered twice; likewise, moving a letter out of INBOX and back (which assigns a new UID) never triggers a second reply. A letter without a `Message-ID` header gets a synthesized one that includes the UIDVALIDITY (`<imap-<uidvalidity>-<uid>@dropline.invalid>`), so a different letter arriving under a reused UID after a rebuild is still answered.
- **Quote stripping**: before a letter reaches Stage 1, the quoted previous letter is removed so only what the user wrote remains. Plain text recognizes `>` quote lines, `On … wrote:`, `-----Original Message-----`, `From:`, plus QQ Mail / Foxmail's `------------------ 原始邮件 ------------------`, Chinese Outlook / QQ Mail's `发件人:`, 163 / Apple Mail / Thunderbird's `在 … 写道:` (only when the line carries a clock time or an e-mail address), Chinese Gmail's `… 于 … 写道:` (only when the line names the author as `<address>`), and Outlook's `________________` separator (only when a quote header such as `发件人:` / `From:` follows it; a divider the user drew is simply dropped), so a sentence of the user's own such as `在 2026-03-31 写道：` is kept. HTML bodies first drop comments, then `<blockquote>`, `gmail_quote`, and any element whose id/class contains `quote` as a whole. On top of that, any paragraph of 20 characters or more that repeats a paragraph of the character's two most recent letters verbatim is removed, so the character's own words are never attributed to the user; if those letters cannot be read, the pull continues without this step and logs a warning.
- **Attachments**: only metadata is recorded (file name, type, size, inline flag). Every image part counts, whatever its disposition, and so does any inline part that carries a file name (a `.txt` or `.ics` shown inline is an attachment and is kept out of the letter's text); attachment contents are never parsed, never enter the prompts and are never sent to the model, so the character only knows that "a file of this kind arrived". The raw letter (attachments included) is archived in full as an `.eml` file under `archive/YYYY-MM-DD/run-*/inbox_raw/` so it can be traced later.

To pin the language used by model outputs, add `language` under `llm`:

```yaml
llm:
  language: "English"
  stage1:
    provider: "openai"
  stage2:
    provider: "openai"
  image:
    enabled: true
    provider: "openai"
```

`llm.language` controls Stage 1, Stage 2, `generate-character`, `generate-relationship`, `scene_card`, and the final image prompt language. The accepted exact values are `简体中文` and `English`.

For text-only email, set `llm.image.enabled=false`:

```yaml
llm:
  image:
    enabled: false
```

When disabled, image generation is skipped entirely, Stage 2 no longer needs to emit a `scene_card`, and the email sends body text only without calling an image provider.

Email bodies are sent as plain text. Stage 2 emits the reply in the `body` field; Markdown is not rendered. The HTML alternative only escapes text and wraps line breaks / paragraphs.

### Try it before setting up mail

With the `llm` section and provider credentials in place, you can see a letter without any mailbox. The `mail` section can keep its placeholder values, and no profile needs to be selected (without one, the bundled Keqing profile matching `llm.language` is used).

```bash
python3 -m dropline demo                    # the character's first letter
python3 -m dropline demo --reply reply.txt  # also answer it with reply.txt and get a reply
```

The demo reads no mail, sends nothing, and leaves existing sessions and `state.db` untouched; letters, images, and the archive go to `demo_output/<timestamp>/index.html`. Every round calls the real models, so `--reply` costs about twice a single run. In `reply.txt`, an optional first line `Subject: ...` sets the subject and the rest is the body.

### Create your first character + relationship

The repo ships two ready-made profiles — `刻晴` (原神) with the relationship `青梅竹马`, and `keqing` (Genshin Impact) with `childhood-friends` — so you can skip straight to [Run the pipeline once](#run-the-pipeline-once). To create your own:

```bash
# Fictional character from a work: pass --work (Chinese names work as slugs)
python3 -m dropline generate-character --character "胡桃" --work "原神"

# Real-life public figure: omit --work; it falls back to "public image only" mode
python3 -m dropline generate-character --character "Some Author"

# Generate the relationship prompt. --name is the short name you will later pass to `select`; without it the name defaults to the first 24 characters of the description.
python3 -m dropline generate-relationship \
    --character "胡桃" \
    --relationship "pen pals who met at a poetry club, playful but sincere" \
    --name "pen pals"
```

Neither command overwrites an existing character or relationship.

### Run the pipeline once

```bash
# Select the active profile (auto-creates the session) — here the bundled example profile
python3 -m dropline select --character "刻晴" --relationship "青梅竹马"

# Initialize the session's memory and state.db
python3 -m dropline init-state

# Kick off a full run (fetch → understand → reply → send → archive)
python3 -m dropline run-once
```

> ⚠️ First-run semantics: the first `run-once` does not process historical inbound mail; it only creates the initial proactive email. Messages received before that first proactive email may not enter the conversation.

> 💡 Don't want to memorize flags? Just run `python3 -m dropline` to drop into the interactive CLI — it prompts for any missing arguments.

---

## 🧠 Memory system

A session's memory is split into eight kinds. Stage 1 only **proposes**; code **decides** whether to promote:

| File / Directory                  | Kind                     | Typical content                                                    |
| --------------------------------- | ------------------------ | ------------------------------------------------------------------ |
| `memory/user_profile.json`        | Stable facts             | User's long-term goals and core preferences (highest bar)          |
| `memory/relationship_memory.json` | Relationship conventions | Nicknames, shared in-jokes, the relationship definition            |
| `memory/active_arc.json`          | In-progress arc          | Recurring, unresolved themes within the last 7 days (max 1–2)      |
| `episodes/user/*.json`            | User short-term          | Daily mood, temporary worries (only the last 7 days are fed to the prompts; no automatic decay) |
| `episodes/character/*.json`       | Character short-term     | What the character handled this turn                               |
| `memory/conflict_notes.json`      | Conflicts                | New info contradicting old memory — parked here until re-confirmed |
| `memory/world_timeline.json`      | World timeline           | The character's own threads and supporting-cast notes (max 3 open) |
| `memory/suppressed.json`          | Deletions                | Memories you deleted by hand; the model may not write them back    |

Except for `world_timeline.json`, which is a JSON object, the memory files (including `suppressed.json`) and the episodes are plain JSON arrays of entries — UTF-8 text you can open and hand-edit. The pipeline rewrites them after each run.

Promotion is enforced by code; the model's self-reported confidence and durability are necessary, never sufficient:

- A candidate's `evidence` must be found in the letter its `source_message_id` names (subject or body): contained as-is after normalization, or near-verbatim within one sentence (character 3-gram coverage ≥ 0.8 with the same negation state, so a paraphrase that drops a "not" does not count); quotes shorter than 4 CJK characters or 2 words never count. Candidates that fail this stay in the episode and never reach long-term memory.
- Something the user explicitly asks to be remembered ("remember …", "don't forget …", "call me …", "记住……") or explicitly corrects (with the correction phrases listed below) in a sentence that quotes the candidate is written to user_profile or relationship_memory from that letter; "don't remember", "I remember when …" do not count. Everything else, and every new active_arc, must have been mentioned on at least 2 distinct mail dates (by the `Date` header of the letter the candidate cites; several letters on one day count once, and a letter without a `Date` header adds no date — the processing date is never used instead).
- Transient candidates are never written and active_arc needs confidence ≥ 0.75; unless the user explicitly asked or corrected, user_profile needs confidence ≥ 0.85, durability stable and no wording tied to the moment ("today", "this week"), and relationship_memory needs confidence ≥ 0.8. Each letter adds at most 2 user_profile, 1 relationship_memory and 1 active_arc entries, taken in descending confidence; updates to existing entries and conflict overrides do not use this quota.
- A statement that contradicts an existing memory, active_arc included, goes to conflict_notes first (the negation map covers like/dislike, is/is not, has/has no, hope/do not hope, can/cannot, no longer, never, and the English not / never / no longer / doesn't forms). An explicit correction in the letter ("I misspoke", "correction", "not … but …"; "actually" only together with a negation or a reference to an earlier letter) replaces the old value at once (not for active_arc); otherwise it must recur on a second distinct date. The replaced entry stays in the file marked `status: superseded` and is left out of the prompts.
- Memories you delete by hand are recorded in `memory/suppressed.json`, and the model cannot write the same content back.

Full rules: [docs/memory_promotion_rules.en.md](docs/memory_promotion_rules.en.md).

---

## 🗂️ Memory manager UI

To see what the character actually remembers about you, or to fix something it got wrong, open the local web page:

```bash
python3 -m dropline memory-ui
# optional: --host 127.0.0.1  --port 8765 (0 picks a free port)  --no-browser (do not open a browser)
```

The command starts a small server bound to `127.0.0.1` by default, prints the address and opens your browser; Ctrl+C stops it. It exits with an error when no profile is active. The page is a single HTML file with no external resources, so it works offline, fits a phone screen and follows the system dark mode; its labels follow `llm.language` (简体中文 / English).

The page is split into sections for the active session:

| Section                                         | Shows                                                                                                | Actions                                                                                                  |
| ----------------------------------------------- | ---------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------- |
| User profile / Relationship memory / Active arc | Each entry's content, why it matters, evidence, source dates and a status badge (active / superseded) | Add, edit, delete                                                                                        |
| Pending conflicts                               | Statements from letters that contradict an existing memory and still await a second confirmation     | "Keep existing" drops the new statement; "Take new" writes it and marks the old entry `status: superseded` |
| Deleted memories (tombstones)                   | Everything you deleted                                                                               | "Restore" removes the tombstone                                                                          |
| Episodes from the last 7 days                   | User-side and character-side short-term notes                                                        | Read-only                                                                                                |

`world_timeline.json` is not shown on the page; edit it by hand if needed.

Entries you add by hand get `confidence` 1.0 and `evidence` `manual entry`, bypassing the promotion rules; hand edits append `manual edit` to `evidence`. Adding an entry by hand immediately supersedes any existing entry that contradicts it (the old entry is marked `superseded`); adding content identical to a superseded entry revives that entry as active instead of creating a duplicate.

**What delete means**: deleting an entry on the page removes it from the memory file and writes a tombstone to `memory/suppressed.json`; from then on the model cannot write the same content back. "Restore" only removes the tombstone — the memory itself does not come back; add it again by hand if you want it (adding content that matches a tombstone removes that tombstone).

**While the pipeline runs**: a pipeline run holds `pipeline.lock`, and while it does the page refuses changes with "a pipeline run is in progress, retry later", so the two never rewrite the memory files at the same time; reading is unaffected. Changes are also refused with "a sent letter is still being committed, retry later" while an outbound batch is unfinished (the letter was sent but its memory commit is not done, or SMTP failed and the letter awaits a resend), because the next run resumes that batch first and would overwrite the edit.

**Security**: the server binds to `127.0.0.1` by default; every modifying request must carry the random token generated at start-up and injected into the page, and its `Origin` / `Host` headers must point at this server, so another web page cannot use your browser to change memories; every response is sent with `Cache-Control: no-store`. If you bind to another address with `--host`, open the page through that exact address (for `0.0.0.0` / `::` the printed address is the loopback one, and the `Host` header must be an IP literal or `localhost`, never a domain name). **When `--host` is not `127.0.0.1`, anyone who can connect to that port can read and modify the memories** — the page and its token are served without any login — so only use it inside a trusted network, behind a firewall or through an SSH tunnel; the command prints a WARNING when started that way.

---

## ✉️ Letter forms

Code picks each letter's form before Stage 2 (seeded by project name and batch, so retries of the same batch get the same form); the model only writes it:

| Form          | Weight | What the user receives                                                                 |
| ------------- | ------ | -------------------------------------------------------------------------------------- |
| `letter`      | 70     | An ordinary letter                                                                     |
| `note`        | 15     | A short note (about 150 Chinese characters / 100 English words) about one thing; no image |
| `enclosure`   | 8      | A letter with an enclosure after a separator line (recipe, checklist, route); the image centers on the enclosure |
| `cast_letter` | 7      | A supporting character from `cast_relations.md` writes on the character's behalf; sent under that name, no image |

The first letter is always `letter`. `cast_letter` additionally needs an initiative run, at least 7 days since the first character letter, a previous letter that was not `cast_letter`, and at least one `##` name in `cast_relations.md`; otherwise it falls back to `letter`.

---

## ⏰ Scheduling

Recommended pattern: **fire `scheduler-tick` on a cron-like interval**, let it decide whether it's actually time to run — no long-lived process.

### One-shot install

```bash
python3 -m dropline install-scheduler --config /absolute/path/config.yaml --yes
python3 -m dropline uninstall-scheduler --config /absolute/path/config.yaml --yes
```

Both commands ask for confirmation unless `--yes` is given; without it, an unattended run stops at the prompt and exits with code 1.

Optional flags:

- `--task-name` — override the task name (default `dropline`)
- `--python` — override the Python interpreter (defaults to the current `sys.executable`)
- `--no-load` — write the install artifacts without calling `launchctl` / `schtasks`. On macOS the plist is still copied to `~/Library/LaunchAgents/`, which launchd loads at your next login; delete it if you don't want that.

Logs land in:

- `runtime_logs/dropline.out.log`
- `runtime_logs/dropline.err.log`

Trigger logic: the scheduler wakes every `schedule.check_every_minutes` minutes. If outside the window or before the daily target time, it exits fast. If on target, it runs a full pipeline.

All schedule keys:

```yaml
schedule:
  enabled: true # master switch for scheduled runs
  window_start: "20:00" # earliest send time of day
  window_end: "23:59" # latest send time (set earlier than start to cross midnight)
  daily_target_pick_time: "00:05" # after this time, dropline locks in the day's send slot
  check_every_minutes: 30 # how often the OS timer fires scheduler-tick
  silence_cadence: [[0, 1], [3, 2], [7, 3], [14, 7]] # [min_silence_days, every_n_days]; optional, this is the default
```

The failure-handling keys (`retry_after_minutes`, `max_runs_per_day`, `max_batch_attempts`) are described under Failure handling & alerts below.

`silence_cadence` slows down initiative letters while the user is silent. Silence is counted in days from the user's last letter, or from the first character letter if the user has never written. The entry with the largest `min_silence_days` not above that count gives `every_n_days`, and an initiative letter is written only when at least that many days have passed since the last sent character letter. With the default table the character writes daily while the user wrote within the last 3 days, every 2 days after 3 days of silence, every 3 days after 7, and weekly after 14. Replies to new mail keep the normal timing. A day without a due letter is recorded as a `skipped` run and counts as done for that day. Entries must start at `0`, increase strictly, and use `every_n_days >= 1`. Days are calendar dates in `project.timezone`, so a letter sent after midnight in a cross-midnight window counts for the next day. `run-once` follows the cadence too; `run-once --force` ignores it.

Each day the actual send time is **randomized within the window** (stable per date), so the character doesn't always write at the same minute.

The window must be at least one `check_every_minutes` interval long. Random targets leave one interval before the deadline so a normally running periodic check can reach them. Sleep or delayed OS wakeups can still miss a window.

Schedule windows may cross midnight. Example:

```yaml
schedule:
  window_start: "22:00"
  window_end: "01:00"
```

This means 22:00 on the scheduled date through 01:00 the next day. After 01:00, dropline will not keep catching up that window.

### macOS (launchd)

```bash
# Check status
launchctl print gui/$(id -u)/dropline

# Manually trigger now
launchctl kickstart -k gui/$(id -u)/dropline

# Uninstall by hand
launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/dropline.plist
rm ~/Library/LaunchAgents/dropline.plist
```

### Windows (Task Scheduler)

```powershell
# Check status
schtasks /Query /TN "dropline" /V /FO LIST

# Manually trigger now
schtasks /Run /TN "dropline"

# Uninstall by hand
schtasks /Delete /TN "dropline" /F
```

---

## 🛠️ Failure handling & alerts

When nobody is watching, dropline contains the common failures by itself and emails you when a human is needed.

### How retries work

- **Back off, then retry** — after a failed run the scheduler waits at least `schedule.retry_after_minutes` before trying again (tick log event `skipped_backoff`); scheduler-triggered runs are capped at `schedule.max_runs_per_day` per day (`skipped_daily_limit`), while a manual `run-once` is never limited; the "catch up yesterday's missed send" path is attempted only once (`catch_up_succeeded` / `catch_up_skipped` / `catch_up_failed`). A run the silence cadence skips is logged as `run_skipped` (`catch_up_skipped` on the catch-up path), counts against the daily budget and marks the day as done. One success resets the consecutive-failure counter; a cadence skip does not, because nothing was generated or sent. A run that finds another run holding the lock (a manual `run-once` overlapping with a tick) is recorded as `error_stage=lock` but counts neither as a failure (no back-off, no alert) nor against the daily budget or the single catch-up attempt.
- **Retries reuse archived output** — when the same batch (same `batch_id`) is retried, the archived output of the latest failed run is reused if the run that wrote it started less than 24 hours earlier: with both `stage1.json` and `stage2.json` usable, Stage 1 and Stage 2 are skipped and the run goes straight to image generation and sending; with only `stage1.json` usable, just Stage 2 runs again; without a usable `stage1.json`, both stages run again. An older draft is discarded and both stages run again. The log names the failed run the artifacts were taken from (`reused_run_id=...`).
- **Inbound quarantine** — when a reply-mode run fails in the stage1 / stage2 / validation stage (an image provider failure is not the letter's fault and never counts), every inbound message in that batch gets `attempt_count` +1 and its `last_error` recorded, keyed by the message's `(UIDVALIDITY, UID)` row so a letter kept from an older mailbox epoch under the same UID is left alone; after `schedule.max_batch_attempts` attempts (for Stage 2 validation failures the limit is `min(max_batch_attempts, 2)`) the message is **quarantined** (`quarantined_at`). Quarantined mail leaves the batch, so the next run falls back to an initiative letter (still subject to `schedule.silence_cadence`) instead of letting one bad message block the character. `show-inbox` marks them as `QUARANTINED` with their `last_error` and shows every row's `uidvalidity`; once the cause is fixed, `requeue-inbound --uid N` puts a quarantined message back in the queue (a UID that was already answered or is still waiting is reported as such instead), and `delete-inbound --uid N` can delete it outright. Both commands take a bare UID: when it exists in several UIDVALIDITY epochs the current epoch is used, otherwise the newest one, so rows kept from before the UIDVALIDITY migration (epoch 0) stay reachable.
- **A sent letter is never sent twice** — when the email went out but finalization failed (for example a memory write), the next run first resumes that batch from its stored outbound record — no new generation, no second send — before checking for new mail; such a failure is recorded as stage `pipeline`, never as `imap`, and adds no inbound attempt.
- **Image fallback** — `llm.image.on_failure` defaults to `abort` (image stays a hard gate); with `text_only`, an image generation error is logged as a WARNING, `image_failure.json` is written to the run archive, and the email goes out as plain text.
- **Zombie runs get closed** — at the start of every `scheduler-tick`, runs still `running` with a `started_at` older than 6 hours are marked `failed` (`error_stage=stale_running`); `mark-stale-runs-failed` remains available for older records.

### Inspect the state

```bash
python3 -m dropline status --config /absolute/path/config.yaml
```

Prints, for the active session: the most recent successful and failed run (run_id, stage, error message), the consecutive-failure count, unconsumed and quarantined inbound counts, pending outbound count, the IMAP cursors (`last_seen_uid` / `last_consumed_uid`, plus `uidvalidity` when the kv store has it), today's schedule (`scheduled_for_date` / `target_send_time` / `sent_time` / `runs_today`) and the time of the last alert of each kind (`failures` / `quarantine`).

### Alert emails

When the consecutive-failure count reaches `mail.alerts.after_failures`, or inbound mail gets quarantined, dropline sends a **plain-text system notification** from the character mailbox to `mail.alerts.recipient`: the sender display name is always `dropline` (never the character name), the subject starts with `[dropline] `, and the body states that it is a system notice rather than a letter, with the failed stage, the error message and the suggested next steps (`runtime_logs/`, `dropline status`, `requeue-inbound`). At most one alert per day is sent **per kind** — `failures` for the consecutive-failure threshold and `quarantine` for quarantined mail — so a quarantine notice is never swallowed by the failure notice sent earlier the same day; a failure to send the alert itself is only logged and never affects the run.

Related keys (all optional, defaults shown):

```yaml
schedule:
  retry_after_minutes: 120 # minimum wait after a failed run before retrying (must be below 1440)
  max_runs_per_day: 3 # max scheduler-triggered runs per day (run-once does not count)
  max_batch_attempts: 3 # attempts per inbound batch before quarantine (validation failures: min(max_batch_attempts, 2))

mail:
  alerts:
    enabled: true # master switch for alert emails
    recipient: "you@example.com" # defaults to primary_user_recipient
    after_failures: 2 # alert after this many consecutive failures

llm:
  image:
    on_failure: "abort" # abort | text_only
```

---

## 🔌 Supported LLM providers

| Provider  | Default text model             | Default image model          | Image input |
| --------- | ------------------------------ | ---------------------------- | ----------- |
| OpenAI    | `gpt-5.5`                      | `gpt-image-2-2026-04-21`     | ✓ |
| Codex CLI | `gpt-6-astra`                  | Image Gen built-in tool     | ✓ |
| Claude CLI | `sonnet`                     | —                            | — |
| Antigravity CLI | `gemini-3.8-flash-high`    | Not enabled in dropline; see below | — |
| Gemini    | `gemini-3.1-pro-preview`       | `gemini-3-pro-image-preview` | ✓ |
| Anthropic | `claude-opus-4-8`              | —                            | ✓ |
| Grok      | `grok-4.20-0309-non-reasoning` | `grok-imagine-image-pro`     | ✓ |
| Qwen      | `qwen3-max-2026-01-23`         | `qwen-image-2.0-pro`         | — |
| Doubao    | `doubao-seed-2-0-pro-260215`   | `doubao-seedream-5-0-260128` | — |
| DeepSeek  | `deepseek-v4-pro`              | —                            | — |
| GLM       | `GLM-5.2`                      | —                            | — |

> These are pre-filled defaults, not a live model catalog. Use `models` and `set-model` below to discover and select models from the CLI.

Config rules:

- `llm.stage1.provider` / `llm.stage2.provider` choose the **text** provider
- `llm.image.provider` chooses the **image** provider
- You only need to configure the active `llm.stage1.provider`, `llm.stage2.provider`, and, when images are enabled, `llm.image.provider`
- API providers need `api_key`. Each text stage uses its own `llm.stage1.model` / `llm.stage2.model`, falling back to `<provider>.text_model` when omitted. Images use `llm.image.model`, falling back to `<provider>.image_model`. Codex CLI and Claude CLI use their saved ChatGPT and Claude subscription logins; Antigravity CLI uses its saved Google login.
- Unused provider blocks may be deleted or left as placeholders. Missing `api_key` / model fields there will not block startup; fill them in when switching providers
- When `llm.image.enabled=false`, image generation is skipped entirely and Stage 2 no longer needs to emit a `scene_card`

### Discover and select models from the CLI

```bash
# Show current choices and supported providers (no network request)
python3 -m dropline models
# Query a provider and optionally filter the returned IDs
python3 -m dropline models --provider openai --search gpt
python3 -m dropline models --provider gemini --kind image
python3 -m dropline models --provider codex_cli

# Interactive selection: enter set-model, then choose stage, provider, and model by number
python3 -m dropline
# dropline> set-model

# Direct selection using rolling Claude CLI aliases; no catalog or inference request
python3 -m dropline set-model --stage stage1 --provider claude_cli --model haiku
python3 -m dropline set-model --stage stage2 --provider claude_cli --model sonnet
# To select an image provider, use --stage image --provider NAME --model ID
# This also enables images. Disable them separately:
python3 -m dropline set-model --stage image --disable
```

Both commands accept `--config PATH`. Selection writes `llm.<stage>.provider` and `llm.<stage>.model`, so Stage 1 and Stage 2 can use different models from the same provider. Role and relationship generation follow Stage 2's model. Existing configurations continue to use provider defaults. With `codex_cli` images, the selected model runs the Image Gen tool; it is not a separate image model ID.

| Provider | Model discovery source |
| --- | --- |
| OpenAI, Gemini, Anthropic, Grok, Qwen, DeepSeek | Official model-list API, using the configured provider API key; paginated APIs are traversed |
| Codex CLI | Local `app-server model/list`, using its saved login and configured `codex_home`; Codex may use its own catalog cache |
| Antigravity CLI | Local `agy models` |
| Claude CLI | `haiku`, `sonnet`, `opus` rolling aliases; these follow Claude's recommended versions and are not a live account catalog |
| GLM, Doubao | Model ID extraction from official catalog pages; page changes or access restrictions can prevent discovery |

Catalog commands do not call a text/image generation endpoint or send mail. Results include their source and remain candidates: account access, structured output support, and compatibility with dropline's generation parameters are not tested by listing. Image candidates are restricted to the existing adapters (for example, Gemini `generateContent`, not Imagen; OpenAI GPT Image, not DALL-E). No model is automatically upgraded. Use `--model ID` for an unlisted model or a private Doubao `ep-...` endpoint.

**Discovery limits:** Doubao's public catalog returned no extractable IDs during verification on 2026-09-30; use direct `--model ID` selection if this persists. Claude CLI aliases avoid pinned version maintenance but do not enumerate exact version IDs. Official sources: [OpenAI](https://platform.openai.com/docs/api-reference/models/list), [Gemini](https://ai.google.dev/api/models), [Anthropic](https://docs.anthropic.com/en/api/models-list), [xAI](https://docs.x.ai/developers/rest-api-reference/inference/models), [Qwen](https://help.aliyun.com/zh/model-studio/list-models), [DeepSeek](https://api-docs.deepseek.com/api/list-models), [Claude aliases](https://code.claude.com/docs/en/model-config), [GLM](https://docs.bigmodel.cn/cn/guide/start/model-overview), [Doubao](https://www.volcengine.com/docs/82379/1593703).

Configure API keys or saved CLI logins separately. Saving validates configuration structure and provider capabilities, but does not test authentication or charge for a generation call. It atomically replaces the YAML file, preserving unrelated values and file permissions; YAML comments and formatting are normalized. Cancellation, failed discovery, or validation failure leaves the file unchanged. Restart any running long-lived process to load the new choices.

### Antigravity CLI provider

Use `antigravity_cli` for either or both text stages. Character and relationship generation also use Stage 2. This text-only configuration needs no model API key; mailbox IMAP/SMTP credentials are still required. Existing configurations are not switched automatically.

```yaml
llm:
  language: "English"
  stage1:
    provider: "antigravity_cli"
  stage2:
    provider: "antigravity_cli"
  image:
    enabled: false
antigravity_cli:
  executable: "agy"
  text_model: "gemini-3.8-flash-high"
  timeout_seconds: 600
```

[Install Antigravity CLI](https://antigravity.google/docs/cli/install/), then run `agy` interactively and sign in with your Google account. Run `agy models` to list available model slugs. The adapter requires **1.2.13 or newer**; the verified baseline is **1.2.13**, with character/relationship generation and both text stages passing the synthetic acceptance check below. Use an absolute executable path for scheduled jobs, with access to the same saved login.

Each call runs in a temporary workspace with a dedicated agent exposing only `finish`. `inheritCustomizations: false`, `excludeDefaultComponents: true`, and `--disable-slash-commands` prevent inherited customizations, default agent components, and slash/skill expansion. The adapter supplies the system prompt and JSON schema, rejects unexpected tool activity, removes API-key and alternate authentication environment overrides, and never starts login or falls back to an API provider. See the official [headless guide](https://antigravity.google/docs/cli/headless/) and [custom-agent isolation release notes](https://github.com/google-antigravity/antigravity-cli/releases/tag/1.2.1).

Calls consume account quota and send mail, memory and character prompts to Google. Antigravity CLI itself saves conversations and logs; deleting dropline's temporary workspace does not delete those records. Authentication errors, quota limits, timeouts and invalid results fail the run.

**Image status.** Antigravity CLI has a native `generate_image` tool backed by [Nano Banana 2](https://antigravity.google/docs/models/). On **2026-09-29**, tests with `agy 1.2.13` returned **500 INTERNAL** without an image across default and isolated agents, Flash and Pro reasoning models, streaming JSON with a schema, and plain `--print` without a schema. The cause remains unknown. Therefore dropline currently exposes `antigravity_cli` for text only and rejects it as an enabled image provider. To combine Antigravity text with pictures, set `llm.image.enabled: true` and `llm.image.provider: "codex_cli"`, then configure [Codex image generation](#codex-subscription-provider) separately.

**Optional synthetic acceptance check.** This consumes account quota and covers character/relationship generation plus both text stages with synthetic mail and fake mail clients. It **never reads or sends real email**; real-mailbox validation has not been performed for this adapter. Run it after CLI upgrades:

```bash
DROPLINE_ANTIGRAVITY_LIVE=1 \
DROPLINE_ANTIGRAVITY_EXECUTABLE=/absolute/path/to/agy \
python -m pytest -q tests/test_antigravity_cli_live.py
```

### Claude subscription provider

Use `claude_cli` for either or both text stages. Character and relationship generation use the Stage 2 provider too. The following text-only setup needs no model API key; mailbox IMAP/SMTP credentials are still required. Existing configurations are not switched automatically.

```yaml
llm:
  language: "English"
  stage1:
    provider: "claude_cli"
  stage2:
    provider: "claude_cli"
  image:
    enabled: false
claude_cli:
  executable: "/absolute/path/to/claude"
  text_model: "sonnet"
  timeout_seconds: 600
```

Install Claude CLI and manually sign in with your Claude subscription, then check the saved login:

```bash
/absolute/path/to/claude auth login
/absolute/path/to/claude auth status
```

The adapter uses the saved subscription login, removes API-key environment overrides, and never starts login or falls back to an API provider. Authentication errors, quota limits, timeouts and malformed responses fail the run. Text generation consumes subscription quota and sends mail, memory and character prompts to Claude. Use an absolute executable path for scheduled jobs, with access to the same saved login.

`claude_cli` does not support image generation and is rejected as an enabled image provider. Keep images disabled for text-only mail, or select another supported image provider and configure its credentials separately.

The verified CLI baseline is **2.1.284**: character/relationship generation and both text stages passed the synthetic acceptance check below. Calls run in a temporary working directory with tools disabled, a supplied system prompt and JSON schema, and no session persistence. Safe mode, empty setting sources and strict MCP configuration disable custom hooks, skills, memory and MCP integrations; administrator policy may still apply. See the official [CLI reference](https://code.claude.com/docs/en/cli-reference) and [headless usage guide](https://code.claude.com/docs/en/headless).

**Optional synthetic acceptance check.** Run this after CLI upgrades. It consumes subscription quota, uses synthetic mail and fake mail clients, and **never reads or sends real email**:

```bash
DROPLINE_CLAUDE_LIVE=1 \
DROPLINE_CLAUDE_EXECUTABLE=/absolute/path/to/claude \
python -m pytest -q tests/test_claude_cli_live.py
```

### Codex subscription provider

Use `codex_cli` for either text stage, images, or all three. Character and relationship generation also use the Stage 2 provider. Selecting Codex for all three removes the need for text and image API keys; existing API providers remain available and can be mixed with it. Mail and memory are still processed by an external model.

The following setup uses a dedicated login directory to keep dropline separate from your personal Codex instructions. Replace both absolute paths with paths on your machine:

```yaml
llm:
  language: "English"
  stage1:
    provider: "codex_cli"
  stage2:
    provider: "codex_cli"
  image:
    enabled: true
    provider: "codex_cli"
codex_cli:
  executable: "/absolute/path/to/codex"
  text_model: "gpt-6-astra"
  reasoning_effort: "high"
  timeout_seconds: 600
  codex_home: "/absolute/path/to/dropline/runtime/codex"
```

Install Codex CLI and its Image Gen skill, then log in with your ChatGPT account using the same directory as `codex_home`. For macOS/Linux shells:

```bash
mkdir -p /absolute/path/to/dropline/runtime/codex
CODEX_HOME=/absolute/path/to/dropline/runtime/codex /absolute/path/to/codex login
CODEX_HOME=/absolute/path/to/dropline/runtime/codex /absolute/path/to/codex login status
```

Confirm that the status is `Logged in using ChatGPT`. On Windows, set `CODEX_HOME` to that directory in a separate terminal, run `codex login` and `codex login status`, then close that terminal. Use the executable's absolute path in scheduled jobs.

Set `CODEX_HOME` only for login/status commands; let `codex_home` select the authentication directory when running dropline. The installed skill is read from the process's default Codex home under `skills/.system/imagegen/SKILL.md`, even when authentication uses a dedicated directory. Without `codex_home`, dropline uses the process's `CODEX_HOME` or `~/.codex`. It does not copy credentials or start login automatically.

The adapter forces ChatGPT authentication and removes API-key environment overrides. It disables unrelated tools, automatic skill instructions and Codex memory, and supplies the task payload and explicit task instructions. **Codex 0.157.1 still reads the selected Codex home's global `AGENTS.md`/`AGENTS.override.md`.** Use a dedicated home without those files to keep personal instructions out of the model context. A dedicated home requires its own manual login; the same subscription can be used.

Images use the installed Image Gen skill's built-in tool, not its API script. Python reads the single PNG belonging to the returned thread ID, checks its location, size and PNG header, and archives it through the existing pipeline. Missing, multiple or invalid images fail the image stage. Authentication errors, quota limits, timeouts and malformed responses also fail the run; there is no automatic API fallback. Subscription limits apply to both text and images. Images remain a required gate when enabled.

**Run with your real mailbox.** Complete the mailbox configuration and select a character and relationship first. Then run from the repository root:

```bash
python3 -m dropline run-once --config /absolute/path/to/dropline/config.yaml
```

This command really reads eligible mail, generates text and an image when enabled, sends to `primary_user_recipient`, and commits memory after successful delivery. For a new session, run it once to send the initial proactive letter; then send a test message from an allowlisted address to the character mailbox and run it again to test a reply. Existing sessions can start with the test message. With no pending mail, a run uses proactive mode; unfinished outbound work is recovered first.

For QQ Mail, enable IMAP/SMTP and use the mailbox authorization code in both `mail.character_mailbox.imap.password` and `mail.character_mailbox.smtp.password`. Update both fields when replacing the code; these credentials are separate from the Codex login.

**Optional synthetic acceptance check.** This is separate from the real-mail command above.

The verified CLI baseline is **0.157.1**. Image retrieval depends on that version's [`generated_images/<thread-id>/*.png` implementation](https://github.com/openai/codex/blob/rust-v0.157.1/codex-rs/ext/image-generation/src/artifact.rs), because `exec --json` does not expose image artifact events. Re-run the following opt-in acceptance check after CLI upgrades. It consumes subscription quota for synthetic text and one image, uses a temporary profile and fake mail clients, and **never reads or sends real email**:

```bash
DROPLINE_CODEX_LIVE=1 \
DROPLINE_CODEX_EXECUTABLE=/absolute/path/to/codex \
DROPLINE_CODEX_HOME=/absolute/path/to/dropline/runtime/codex \
python -m pytest -q tests/test_codex_cli_live.py
```

Omit `DROPLINE_CODEX_HOME` to test the current default login directory. Scheduled jobs need an absolute executable path and access to the same login directory. A successful terminal call alone does not establish that a different OS user can use that login.

---

## 📘 CLI reference

Enter the interactive CLI:

```bash
python3 -m dropline
```

<details>
<summary><b>Full command list</b></summary>

| Command                                     | Description                                                                                         |
| ------------------------------------------- | --------------------------------------------------------------------------------------------------- |
| `models` / `set-model` | Query model catalogs and select the provider/model independently for each stage |
| `list`                                      | List all characters and relationships                                                               |
| `show-active`                               | Print the current active profile                                                                    |
| `show-inbox` / `show-outbox`                | Show current session's inbox / outbox                                                               |
| `export`                                    | Export a session's letters as a printable HTML page under `export_output/`; `--behind-the-scenes` adds stage details |
| `generate-character`                        | LLM-generate character prompts (persona / world_state / …)                                          |
| `generate-relationship`                     | LLM-generate the relationship prompt                                                                |
| `select`                                    | Activate a character + relationship and create its session                                          |
| `delete-session`                            | Delete the target session's memory / episodes / archive; `--yes` skips confirmation                 |
| `delete-inbound`                            | Delete a single inbound (`--uid`) or clear the inbox (`--all`); `--yes` skips confirmation          |
| `delete-outbound`                           | Delete a single outbound (`--message-id`) or clear the outbox (`--all`); `--yes` skips confirmation |
| `requeue-inbound`                           | Clear the quarantine flag and failed-attempt count of one inbound message (`--uid`)                 |
| `init-state`                                | Initialize the active session's memory and `state.db`                                               |
| `run-once`                                  | Run one full pipeline immediately; `--force` ignores `schedule.silence_cadence`                     |
| `demo`                                      | Write the first letter (and, with `--reply FILE`, a reply) to `demo_output/` with in-memory mail and a throwaway session; each round calls the real models |
| `scheduler-tick`                            | One scheduling check — runs the pipeline only if it's time                                          |
| `mark-stale-runs-failed`                    | Mark stale `running` runs as `failed` for the active session                                        |
| `status`                                    | Show recent runs, failure counters, inbox / outbox state and today's schedule for the session       |
| `install-scheduler` / `uninstall-scheduler` | Install / uninstall the OS-level timer                                                              |
| `reset-dev-state`                           | Wipe all sessions / logs / DB, then recreate an empty session for the active profile; `--yes` skips confirmation |
| `memory-ui`                                 | Open a local web page to view, add, edit and delete memories, settle conflicts and restore deleted ones; deleting writes a tombstone |

</details>

## 📚 More docs

- [examples/conversation_keqing.en.md](examples/conversation_keqing.en.md) — a real first exchange (opening letter + first round), with images and behind-the-scenes
- [docs/run_pipeline.en.md](docs/run_pipeline.en.md) — pipeline-stage I/O contract
- [docs/memory_promotion_rules.en.md](docs/memory_promotion_rules.en.md) — full memory promotion rules

---

## 📝 License

Released under the [MIT License](LICENSE) — free to use, modify, and redistribute with attribution.
