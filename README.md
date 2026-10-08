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
- **Image is a hard gate** — if image generation is enabled and fails, the run aborts and memory stays untouched.
- **Recover before new work** — an unfinished outbound batch is resumed before checking for new mail. Generation and SMTP failures leave memory unchanged; after confirmed delivery, interrupted memory writes resume from the stored batch without generating another reply.
- **Everything is archived** — inputs, Stage 1/2 outputs, and the generated image for each run are saved under `archive/YYYY-MM-DD/run-*/`.

> 📬 **See a real run:** [**examples/conversation_keqing.en.md**](examples/conversation_keqing.en.md) walks through Keqing's `init-once` opening letter and the first round of back-and-forth — with the real generated images, and a collapsible look at the Stage 1 memory candidates behind each reply. ([中文版](examples/conversation_keqing.cn.md))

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
- The CLI operates on human-readable names (character name + relationship description). Slugs are internal directory keys only.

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

`ssl` means direct `SMTP_SSL`, `starttls` means plain SMTP followed by STARTTLS, and `none` means no transport encryption.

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

```bash
# Fictional character from a work: pass --work
python3 -m dropline generate-character --character "刻晴" --work "原神"
# ("Keqing" from "Genshin Impact" — Chinese names work as slugs)

# Real-life public figure: omit --work; it falls back to "public image only" mode
python3 -m dropline generate-character --character "Some Author"

# Generate the relationship prompt
python3 -m dropline generate-relationship \
    --character "刻晴" \
    --relationship "childhood friends, reunited after years, reserved but familiar"
```

### Run the pipeline once

```bash
# Select the active profile (auto-creates the session)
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

A session's memory is split into seven kinds. Stage 1 only **proposes**; code **decides** whether to promote:

| File / Directory                  | Kind                     | Typical content                                                    |
| --------------------------------- | ------------------------ | ------------------------------------------------------------------ |
| `memory/user_profile.json`        | Stable facts             | User's long-term goals and core preferences (highest bar)          |
| `memory/relationship_memory.json` | Relationship conventions | Nicknames, shared in-jokes, the relationship definition            |
| `memory/active_arc.json`          | In-progress arc          | Recurring, unresolved themes within the last 7 days (max 1–2)      |
| `episodes/user/*.json`            | User short-term          | Daily mood, temporary worries (weight decays after 14–30 days)     |
| `episodes/character/*.json`       | Character short-term     | What the character handled this turn                               |
| `memory/conflict_notes.json`      | Conflicts                | New info contradicting old memory — parked here until re-confirmed |
| `memory/world_timeline.json`      | World timeline           | The character's own threads and supporting-cast notes (max 3 open) |

Except for `world_timeline.json`, which is a JSON object, the memory files and the episodes are plain JSON arrays of entries — UTF-8 text you can open and hand-edit. The pipeline rewrites them after each run.

Promotion is strict: one-off emotions, unverified speculation, and details the character fabricates **never** get promoted. Full rules: [docs/memory_promotion_rules.en.md](docs/memory_promotion_rules.en.md).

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
python3 -m dropline install-scheduler --config /absolute/path/config.yaml
python3 -m dropline uninstall-scheduler --config /absolute/path/config.yaml
```

Optional flags:

- `--task-name` — override the task name (default `dropline`)
- `--python` — override the Python interpreter (defaults to the current `sys.executable`)
- `--no-load` — generate install artifacts but don't register with the OS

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
| `init-state`                                | Initialize the active session's memory and `state.db`                                               |
| `run-once`                                  | Run one full pipeline immediately; `--force` ignores `schedule.silence_cadence`                     |
| `demo`                                      | Write the first letter (and, with `--reply FILE`, a reply) to `demo_output/` with in-memory mail and a throwaway session; each round calls the real models |
| `scheduler-tick`                            | One scheduling check — runs the pipeline only if it's time                                          |
| `mark-stale-runs-failed`                    | Mark stale `running` runs as `failed` for the active session                                        |
| `install-scheduler` / `uninstall-scheduler` | Install / uninstall the OS-level timer                                                              |
| `reset-dev-state`                           | Wipe all sessions / logs / DB and rebuild from the active profile; `--yes` skips confirmation       |

</details>

## 📚 More docs

- [examples/conversation_keqing.en.md](examples/conversation_keqing.en.md) — a real first exchange (init-once + first round), with images and behind-the-scenes
- [docs/run_pipeline.en.md](docs/run_pipeline.en.md) — pipeline-stage I/O contract
- [docs/memory_promotion_rules.en.md](docs/memory_promotion_rules.en.md) — full memory promotion rules

---

## 📝 License

Released under the [MIT License](LICENSE) — free to use, modify, and redistribute with attribution.
