"""Export a session's letters as a printable single-page HTML collection."""

from __future__ import annotations

import html
import json
import shutil
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from email import policy
from email.parser import BytesParser
from io import BytesIO
from pathlib import Path
from typing import Any, TextIO
from zoneinfo import ZoneInfo

from PIL import Image, ImageOps

from .mail import plain_text_to_html
from .models import StoredInboundMessage, StoredOutboundMessage
from .profile_manager import session_archive_dir
from .profiles import _resolve_scoped_store

MAX_IMAGE_EDGE = 1200
JPEG_QUALITY = 80
GENERATOR_MARKER = '<meta name="generator" content="dropline export">'

PAGE_CSS = """
body { font-family: Georgia, "Songti SC", serif; line-height: 1.7; max-width: 720px; margin: 0 auto;
       padding: 24px 16px; color: #222; background: #fff; }
h1 { text-align: center; }
.round { border-top: 1px solid #ddd; padding-top: 16px; margin-top: 32px; }
.letter { margin-bottom: 24px; break-inside: avoid-page; }
.letter header time { color: #777; font-size: 0.9em; }
.letter h2 { font-size: 1.15em; margin: 4px 0 12px; }
.letter.user { padding-left: 12px; border-left: 3px solid #ccc; }
.letter.user figure img { max-width: 240px; }
figure { margin: 12px 0; }
img { max-width: 100%; height: auto; display: block; margin: 8px 0; }
details { background: #f6f6f6; padding: 8px 12px; font-size: 0.9em; }
.print-options { text-align: center; color: #777; font-size: 0.85em; }
body:has(#page-break:checked) .round + .round { break-before: page; }
@media print {
  .print-options { display: none; }
  body { max-width: none; padding: 0; }
  details::details-content { content-visibility: visible; height: auto; }
  img, .letter.user figure img { max-width: 100%; }
}
"""

PRINT_SCRIPT = (
    "window.addEventListener('beforeprint',function(){"
    "document.querySelectorAll('details').forEach(function(d){d.open=true;});});"
)


@dataclass(frozen=True, slots=True)
class Letter:
    """Input of render_letter_html; all text is plain and gets escaped by the renderer.

    role: "user" for an inbound letter, "character" for an outbound one; used as a CSS class.
    date: display string, already formatted by the caller.
    subject: subject line.
    body_text: plain-text body; blank lines separate paragraphs (see mail.plain_text_to_html).
    images: image src values, relative to the page.
    behind_the_scenes: None to omit the <details> block, otherwise
        {"candidate_memories": [{"content": str, "type": str, "confidence": float}, ...],
         "scene_card": dict[str, str] | None}.
    """

    role: str
    date: str
    subject: str
    body_text: str
    images: tuple[str, ...] = ()
    behind_the_scenes: dict[str, Any] | None = None


def render_letter_html(letter: Letter) -> str:
    """Render one letter as an <article> fragment with no language-specific labels."""
    esc = html.escape
    parts = [
        f'<article class="letter {esc(letter.role)}">',
        f"<header><time>{esc(letter.date)}</time><h2>{esc(letter.subject)}</h2></header>",
        plain_text_to_html(letter.body_text),
    ]
    if letter.images:
        parts.append("<figure>" + "".join(f'<img src="{esc(src)}" alt="">' for src in letter.images) + "</figure>")
    if letter.behind_the_scenes is not None:
        parts.append(_render_behind_the_scenes(letter.behind_the_scenes))
    parts.append("</article>")
    return "".join(parts)


def _render_behind_the_scenes(data: dict[str, Any]) -> str:
    esc = html.escape
    parts = ["<details><summary>stage1 / stage2</summary>"]
    memories = data.get("candidate_memories")
    memories = [memory for memory in memories if isinstance(memory, dict)] if isinstance(memories, list) else []
    if memories:
        parts.append("<h3>candidate_memories</h3><ul>")
        for memory in memories:
            parts.append(
                f"<li><code>{esc(str(memory.get('type', '')))}</code> {esc(str(memory.get('content', '')))}"
                f" <small>({esc(str(memory.get('confidence', '')))})</small></li>"
            )
        parts.append("</ul>")
    scene_card = data.get("scene_card")
    if isinstance(scene_card, dict) and scene_card:
        parts.append("<h3>scene_card</h3><dl>")
        parts.extend(f"<dt>{esc(str(key))}</dt><dd>{esc(str(value))}</dd>" for key, value in scene_card.items())
        parts.append("</dl>")
    parts.append("</details>")
    return "".join(parts)


def export_letters(
    config_path: str,
    *,
    character_slug_value: str | None = None,
    relationship_slug_value: str | None = None,
    out_dir: str | None = None,
    since: date | None = None,
    until: date | None = None,
    behind_the_scenes: bool = False,
    output: TextIO | None = None,
) -> int:
    output = output or sys.stdout
    character, relationship, _session, store = _resolve_scoped_store(
        config_path,
        character_slug_value=character_slug_value,
        relationship_slug_value=relationship_slug_value,
    )
    settings = store.settings
    timezone = ZoneInfo(settings.project.timezone)
    archive_root = session_archive_dir(settings.repo_root, character.slug, relationship.slug)
    target = Path(out_dir) if out_dir else settings.repo_root / "export_output" / f"{character.slug}-{relationship.slug}"
    index_path = target / "index.html"
    if (
        target.exists()
        and any(target.iterdir())
        and (not index_path.is_file() or GENERATOR_MARKER not in index_path.read_text(encoding="utf-8", errors="replace"))
    ):
        print(
            f"Argument error: --out {target} is not empty and was not created by dropline export; "
            "choose an empty or new directory.",
            file=output,
        )
        return 1
    images_out: dict[str, bytes] = {}

    def to_local(value: str) -> datetime | None:
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        return parsed.replace(tzinfo=timezone) if parsed.tzinfo is None else parsed.astimezone(timezone)

    inbound_by_batch: dict[str | None, list[StoredInboundMessage]] = defaultdict(list)
    for message in store.list_unconsumed_inbound(include_consumed=True, include_quarantined=True):
        inbound_by_batch[message.consumed_batch_id].append(message)

    # Each round: (local date of the round, inbound letters, (outbound, run started_at) or None).
    rounds: list[tuple[datetime | None, list[StoredInboundMessage], tuple[StoredOutboundMessage, str] | None]] = []
    for outbound, started_at in store.list_sent_outbound_with_run_started_at():
        rounds.append((to_local(started_at), inbound_by_batch.pop(outbound.batch_id, []), (outbound, started_at)))
    # Inbound not answered by a sent letter (yet) stands as its own round.
    for leftovers in inbound_by_batch.values():
        rounds.extend((to_local(message.received_at), [message], None) for message in leftovers)

    if since or until:
        rounds = [
            item for item in rounds
            if item[0] is not None
            and (since is None or item[0].date() >= since)
            and (until is None or item[0].date() <= until)
        ]
    rounds.sort(key=lambda item: (item[0] is None, item[0] or datetime.min.replace(tzinfo=timezone)))

    stats: Counter[str] = Counter()
    eml_paths = {path.name: path for path in archive_root.glob("*/*/inbox_raw/uid-*.eml")}

    def format_date(value: str) -> str:
        local = to_local(value)
        return local.strftime("%Y-%m-%d %H:%M") if local else ""

    def save_image(data: bytes, name: str) -> str | None:
        buffer = BytesIO()
        try:
            # Restrict decoders: content sniffing would otherwise route e.g. EPS to Ghostscript.
            with Image.open(BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as image:
                image = ImageOps.exif_transpose(image)
                image.thumbnail((MAX_IMAGE_EDGE, MAX_IMAGE_EDGE))
                image.convert("RGB").save(buffer, "JPEG", quality=JPEG_QUALITY)
        # UnidentifiedImageError is an OSError; DecompressionBombError is not.
        except (OSError, ValueError, Image.DecompressionBombError):
            stats["skipped"] += 1
            return None
        images_out[name] = buffer.getvalue()
        stats["images"] += 1
        return f"img/{name}"

    def inbound_letter(message: StoredInboundMessage) -> Letter:
        images: list[str] = []
        eml_path = eml_paths.get(f"uid-{message.imap_uid}.eml")
        if eml_path is None:
            stats["skipped"] += 1
        else:
            parsed = BytesParser(policy=policy.default).parsebytes(eml_path.read_bytes())
            parts = [part for part in parsed.walk() if part.get_content_maintype() == "image"]
            for index, part in enumerate(parts, start=1):
                src = save_image(part.get_payload(decode=True) or b"", f"{message.imap_uid}-{index}.jpg")
                if src:
                    images.append(src)
        stats["inbound"] += 1
        return Letter(
            role="user",
            date=format_date(message.received_at),
            subject=message.subject,
            body_text=message.body_text,
            images=tuple(images),
        )

    def outbound_letter(outbound: StoredOutboundMessage, started_at: str) -> Letter | None:
        run_dir = archive_root / datetime.fromisoformat(started_at).date().isoformat() / outbound.run_id
        stage2 = _load_json_dict(run_dir / "stage2.json")
        body_text = str(stage2.get("body", "")) if stage2 else _eml_plain_body(run_dir / "outbox_raw.eml")
        if body_text is None:
            stats["skipped"] += 1
            return None
        images: list[str] = []
        scene_paths = sorted(run_dir.glob("scene.*"))
        if scene_paths:
            src = save_image(scene_paths[0].read_bytes(), f"{outbound.run_id}-scene.jpg")
            if src:
                images.append(src)
        elif outbound.image_path:
            stats["skipped"] += 1
        letter_plan = (stage2 or {}).get("letter_plan", {})
        author = letter_plan.get("author")
        extra = None
        if behind_the_scenes:
            stage1 = _load_json_dict(run_dir / "stage1.json") or {}
            extra = {
                "candidate_memories": stage1.get("candidate_memories") or [],
                # note and cast_letter send no image, so their scene_card was never rendered.
                "scene_card": None
                if letter_plan.get("kind") in {"note", "cast_letter"}
                else (stage2 or {}).get("scene_card"),
            }
        stats["outbound"] += 1
        return Letter(
            role="character",
            date=format_date(started_at),
            subject=f"{author} · {outbound.subject}" if author else outbound.subject,
            body_text=body_text,
            images=tuple(images),
            behind_the_scenes=extra,
        )

    sections: list[str] = []
    for _when, inbound, outbound in rounds:
        letters = [inbound_letter(message) for message in sorted(inbound, key=lambda item: (item.uidvalidity, item.imap_uid))]
        if outbound is not None:
            letters.append(outbound_letter(*outbound))
        fragments = [render_letter_html(letter) for letter in letters if letter is not None]
        if fragments:
            sections.append('<section class="round">' + "".join(fragments) + "</section>")

    title = html.escape(f"{character.character_name} × {relationship.name}")
    page = (
        f'<!doctype html>\n<html><head><meta charset="utf-8">{GENERATOR_MARKER}'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{title}</title><style>{PAGE_CSS}</style><script>{PRINT_SCRIPT}</script></head>"
        f"<body><h1>{title}</h1>"
        '<p class="print-options"><label><input type="checkbox" id="page-break"> page break between rounds</label></p>'
        + "\n".join(sections)
        + "</body></html>\n"
    )
    image_dir = target / "img"
    shutil.rmtree(image_dir, ignore_errors=True)
    image_dir.mkdir(parents=True)
    for name, data in images_out.items():
        (image_dir / name).write_bytes(data)
    index_path.write_text(page, encoding="utf-8")
    print(
        f"Exported {stats['inbound']} inbound, {stats['outbound']} outbound, {stats['images']} images; "
        f"skipped {stats['skipped']} items. Output: {index_path}",
        file=output,
    )
    return 0


def _load_json_dict(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _eml_plain_body(path: Path) -> str | None:
    try:
        message = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
    except OSError:
        return None
    body = message.get_body(preferencelist=("plain",))
    return body.get_content() if body is not None else None
