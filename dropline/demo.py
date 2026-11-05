"""Run the pipeline once (or twice with a reply) against in-memory mail and a throwaway session."""

from __future__ import annotations

import html
import json
import shutil
import sys
import tempfile
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from pathlib import Path
from typing import Any, TextIO

from .config import (
    Settings,
    _build_document_paths,
    load_settings,
    validate_llm_settings,
)
from .export_letters import GENERATOR_MARKER, PAGE_CSS, Letter, render_letter_html
from .llm import build_ai_client
from .memory import MemoryManager
from .models import RawInboundMessage
from .pipeline import PipelineDependencies, PipelineService
from .profile_manager import (
    ActiveProfileContext,
    ActiveProfileSelection,
    SessionProfileMeta,
    load_character_profile_meta,
    load_relationship_profile_meta,
)
from .storage import StateStore

DEMO_USER_ADDRESS = "you@demo.invalid"
DEMO_CHARACTER_ADDRESS = "character@demo.invalid"
DEFAULT_REPLY_SUBJECT = "Reply"
DEFAULT_PROFILES = {"简体中文": ("刻晴", "青梅竹马"), "English": ("keqing", "childhood-friends")}
PROMPT_FIELDS = ("persona", "world_state", "cast_relations", "cast_pool", "relationship", "translation_layer")


class MemoryInboundClient:
    """Mirrors IMAPInboundClient.fetch_since over a list the demo appends to."""

    def __init__(self) -> None:
        self.messages: list[RawInboundMessage] = []

    def fetch_since(
        self, since_uid: int, limit: int, allowlist_senders: tuple[str, ...] = (), received_since=None,
    ) -> tuple[list[RawInboundMessage], int, int]:
        fresh = [item for item in self.messages if item.imap_uid > since_uid]
        # UIDVALIDITY 0 means unknown, so the pipeline records no epoch for this throwaway mailbox.
        return (fresh[:limit] if limit > 0 else fresh), max((item.imap_uid for item in fresh), default=0), 0


class MemoryOutboundClient:
    """Mirrors SMTPOutboundClient.send; keeps the messages instead of sending them."""

    def __init__(self) -> None:
        self.sent: list[EmailMessage] = []

    def send(self, message: EmailMessage) -> str:
        self.sent.append(message)
        return message["Message-ID"]


def run_demo(
    config_path: str,
    *,
    reply_path: str | None = None,
    out_dir: str | None = None,
    output: TextIO | None = None,
    ai_client_factory: Callable[[Settings], Any] = build_ai_client,
) -> int:
    output = output or sys.stdout
    settings = load_settings(config_path, require_active_profile=False)
    reply = _read_reply(Path(reply_path)) if reply_path else None
    profile = settings.active_profile or _default_profile(settings.repo_root, settings.llm.language)
    validate_llm_settings(settings)
    target = Path(out_dir) if out_dir else settings.repo_root / "demo_output" / datetime.now().strftime("%Y%m%d-%H%M%S")
    index_path = target / "index.html"
    if (
        target.exists()
        and any(target.iterdir())
        and (not index_path.is_file() or GENERATOR_MARKER not in index_path.read_text(encoding="utf-8", errors="replace"))
    ):
        print(f"Argument error: --out {target} is not empty; choose an empty or new directory.", file=output)
        return 1

    with tempfile.TemporaryDirectory(prefix="dropline-demo-") as temp:
        demo_settings = _demo_settings(settings, profile, Path(temp))
        inbound = MemoryInboundClient()
        store = StateStore(demo_settings)
        service = PipelineService(
            demo_settings,
            PipelineDependencies(
                inbound_client=inbound,
                outbound_client=MemoryOutboundClient(),
                ai_client=ai_client_factory(demo_settings),
                state_store=store,
                memory_manager=MemoryManager(demo_settings),
            ),
        )
        if not _run_round(service, "initiative", output):
            return 1
        user_letter = None
        if reply is not None:
            subject, body = reply
            first_sent_at = store.get_first_outbound_sent_at()
            # Inbound mail dated at or before the first outbound letter is skipped as backlog.
            sent_date = max(
                datetime.now(first_sent_at.tzinfo).replace(microsecond=0),
                first_sent_at.replace(microsecond=0) + timedelta(seconds=1),
            )
            message = EmailMessage()
            message["From"] = DEMO_USER_ADDRESS
            message["To"] = demo_settings.mail.character_mailbox.address
            message["Subject"] = subject
            message["Date"] = format_datetime(sent_date)
            message["Message-ID"] = make_msgid(domain="demo.invalid")
            message.set_content(body)
            inbound.messages.append(RawInboundMessage(imap_uid=1, raw_bytes=message.as_bytes()))
            user_letter = Letter(role="user", date=sent_date.strftime("%Y-%m-%d %H:%M"), subject=subject, body_text=body)
            if not _run_round(service, "reply", output):
                return 1

        archive_root = demo_settings.documents.session_archive_dir
        images: dict[str, Path] = {}
        sections: list[list[Letter]] = []
        rounds = sorted(store.list_sent_outbound_with_run_started_at(), key=lambda item: item[1])
        for index, (outbound, started_at) in enumerate(rounds):
            started = datetime.fromisoformat(started_at)
            run_dir = archive_root / started.date().isoformat() / outbound.run_id
            stage1 = _load_json(run_dir / "stage1.json")
            stage2 = _load_json(run_dir / "stage2.json")
            scene_paths = sorted(run_dir.glob("scene.*"))
            if scene_paths:
                images[f"{outbound.run_id}-{scene_paths[0].name}"] = scene_paths[0]
            sections.append([user_letter] if index == 1 and user_letter is not None else [])
            sections[-1].append(Letter(
                role="character",
                date=started.strftime("%Y-%m-%d %H:%M"),
                subject=outbound.subject,
                body_text=str(stage2.get("body", "")),
                images=tuple(f"img/{outbound.run_id}-{path.name}" for path in scene_paths[:1]),
                behind_the_scenes={
                    "candidate_memories": stage1.get("candidate_memories") or [],
                    # note and cast_letter send no image, so their scene_card was never rendered.
                    "scene_card": None
                    if stage2.get("letter_plan", {}).get("kind") in {"note", "cast_letter"}
                    else stage2.get("scene_card"),
                },
            ))

        for path in (target / "img", target / "archive"):
            shutil.rmtree(path, ignore_errors=True)
        (target / "img").mkdir(parents=True)
        for name, source in images.items():
            shutil.copyfile(source, target / "img" / name)
        shutil.copytree(archive_root, target / "archive")

    title = html.escape(f"{profile.character.character_name} × {profile.relationship.name} (demo)")
    index_path.write_text(
        f'<!doctype html>\n<html><head><meta charset="utf-8">{GENERATOR_MARKER}'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{title}</title><style>{PAGE_CSS}</style></head><body><h1>{title}</h1>"
        + "\n".join(
            '<section class="round">' + "".join(render_letter_html(letter) for letter in section) + "</section>"
            for section in sections
        )
        + "</body></html>\n",
        encoding="utf-8",
    )
    for letter in (letter for section in sections for letter in section):
        print(f"\n[{letter.date}] {letter.subject}\n\n{letter.body_text}", file=output)
        for src in letter.images:
            print(f"\nImage: {target / src}", file=output)
    print(f"\nDemo output: {index_path}", file=output)
    return 0


def _run_round(service: PipelineService, expected_mode: str, output: TextIO) -> bool:
    outcome = service.run_once(respect_cadence=False)
    if not outcome.success:
        print(f"Run failed: {outcome.run_id} [{outcome.error_stage}] {outcome.message}", file=output)
        return False
    if outcome.mode != expected_mode:
        print(f"Run failed: expected a {expected_mode} run, got {outcome.mode}.", file=output)
        return False
    return True


def _read_reply(path: Path) -> tuple[str, str]:
    text = path.read_text(encoding="utf-8-sig")
    first_line, _, rest = text.partition("\n")
    subject, body = DEFAULT_REPLY_SUBJECT, text
    if first_line.startswith("Subject:"):
        subject, body = first_line.removeprefix("Subject:").strip() or DEFAULT_REPLY_SUBJECT, rest
    if not body.strip():
        raise ValueError(f"--reply file has no letter body: {path}")
    return subject, body.strip()


def _default_profile(repo_root: Path, language: str) -> ActiveProfileContext:
    character_slug, relationship_slug = DEFAULT_PROFILES[language]
    character = load_character_profile_meta(repo_root, character_slug)
    relationship = load_relationship_profile_meta(repo_root, character_slug, relationship_slug) if character else None
    if character is None or relationship is None:
        raise ValueError(f"Demo profile not found: profiles/characters/{character_slug}/relationships/{relationship_slug}")
    session = SessionProfileMeta(
        slug=relationship.slug,
        character_slug=character.slug,
        relationship_slug=relationship.slug,
        character_name=character.character_name,
        relationship_name=relationship.name,
        created_at=datetime.now().isoformat(),
    )
    selection = ActiveProfileSelection(character_slug=character.slug, relationship_slug=relationship.slug)
    return ActiveProfileContext(selection=selection, character=character, relationship=relationship, session=session)


def _demo_settings(settings: Settings, profile: ActiveProfileContext, temp_root: Path) -> Settings:
    """Session files, database and run lock live under temp_root; prompts stay in the real repo; mail addresses are placeholders."""
    real_docs = _build_document_paths(settings.repo_root, profile)
    documents = replace(
        _build_document_paths(temp_root, profile), **{name: getattr(real_docs, name) for name in PROMPT_FIELDS}
    )
    return replace(
        settings,
        repo_root=temp_root,
        storage=replace(settings.storage, sqlite_path=temp_root / "state.db"),
        documents=documents,
        active_profile=profile,
        mail=replace(
            settings.mail,
            allowlist_senders=(DEMO_USER_ADDRESS,),
            primary_user_recipient=DEMO_USER_ADDRESS,
            character_mailbox=replace(settings.mail.character_mailbox, address=DEMO_CHARACTER_ADDRESS),
        ),
    )


def _load_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    return payload if isinstance(payload, dict) else {}
