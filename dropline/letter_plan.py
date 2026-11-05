from __future__ import annotations

import random
import re
from dataclasses import dataclass

# Code picks the letter's form; the model only writes it.
LETTER_KIND_WEIGHTS = {"letter": 70, "note": 15, "enclosure": 8, "cast_letter": 7}
CAST_LETTER_MIN_DAYS = 7


@dataclass(frozen=True, slots=True)
class LetterPlan:
    kind: str = "letter"
    author: str = ""

    def to_dict(self) -> dict[str, str]:
        return {"kind": self.kind, "author": self.author}


# LetterPlan is frozen, so one shared default instance is safe.
DEFAULT_LETTER_PLAN = LetterPlan()


def choose_letter_plan(
    *,
    rng: random.Random,
    mode: str,
    is_bootstrap: bool,
    days_since_first_letter: int | None,
    previous_kind: str | None,
    cast_candidates: list[str],
) -> LetterPlan:
    if is_bootstrap:
        return LetterPlan()
    kind = rng.choices(list(LETTER_KIND_WEIGHTS), weights=list(LETTER_KIND_WEIGHTS.values()))[0]
    if kind != "cast_letter":
        return LetterPlan(kind)
    if (
        mode == "initiative"
        and days_since_first_letter is not None
        and days_since_first_letter >= CAST_LETTER_MIN_DAYS
        and previous_kind != "cast_letter"
        and cast_candidates
    ):
        return LetterPlan("cast_letter", rng.choice(cast_candidates))
    return LetterPlan()


def parse_cast_names(markdown: str) -> list[str]:
    return re.findall(r"^## +(.+?)\s*$", markdown, flags=re.MULTILINE)
