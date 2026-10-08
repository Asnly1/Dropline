from __future__ import annotations

import io
from dataclasses import dataclass

from PIL import Image, ImageOps


MAX_LONG_EDGE = 1568
MIN_SHORT_EDGE = 128
JPEG_QUALITY = 85


@dataclass(frozen=True, slots=True)
class PreparedImage:
    """One inbound image in model order; empty data means its format cannot be viewed."""

    message_id: str
    index: int
    filename: str
    content_type: str
    data: bytes


def prepare_image(data: bytes) -> bytes | None:
    """Return an upright RGB JPEG for the model, or None for undecodable or tiny images (logos, tracking pixels)."""
    try:
        with Image.open(io.BytesIO(data)) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")
    except Exception:  # noqa: BLE001 - untrusted mail data; any decoder failure only skips this image
        return None
    if min(image.size) < MIN_SHORT_EDGE:
        return None
    image.thumbnail((MAX_LONG_EDGE, MAX_LONG_EDGE))
    output = io.BytesIO()
    image.save(output, "JPEG", quality=JPEG_QUALITY)
    return output.getvalue()
