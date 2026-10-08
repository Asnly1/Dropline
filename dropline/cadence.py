from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo


@dataclass(frozen=True, slots=True)
class CadenceDecision:
    should_write: bool
    reason: str
    silence_days: int | None = None
    every_n_days: int | None = None
    days_since_character_letter: int | None = None


def decide_cadence(
    *,
    today: date,
    last_user_letter: date | None,
    first_character_letter: date | None,
    last_character_letter: date | None,
    cadence: tuple[tuple[int, int], ...],
) -> CadenceDecision:
    """Decide whether an initiative letter is due, slowing down as the user stays silent."""
    if last_character_letter is None:
        return CadenceDecision(True, "no character letter sent yet")
    anchor = last_user_letter or first_character_letter or last_character_letter
    silence_days = max((today - anchor).days, 0)
    every_n_days = [n for min_days, n in cadence if silence_days >= min_days][-1]
    days_since = (today - last_character_letter).days
    return CadenceDecision(
        days_since >= every_n_days,
        "due" if days_since >= every_n_days else "too soon for current silence",
        silence_days,
        every_n_days,
        days_since,
    )


def local_date(value: str | datetime, timezone: str) -> date | None:
    """Date of a stored timestamp in the project timezone; naive values are taken as already local."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if value.tzinfo is None:
        return value.date()
    return value.astimezone(ZoneInfo(timezone)).date()
