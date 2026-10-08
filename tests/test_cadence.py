from __future__ import annotations

import unittest
from datetime import date, timedelta

from dropline.cadence import decide_cadence, local_date
from dropline.config import DEFAULT_SILENCE_CADENCE


TODAY = date(2026, 4, 20)


def _days_ago(days: int | None) -> date | None:
    return None if days is None else TODAY - timedelta(days=days)


def _decide(*, user: int | None, character: int | None, first_character: int | None = 30):
    return decide_cadence(
        today=TODAY,
        last_user_letter=_days_ago(user),
        first_character_letter=_days_ago(first_character),
        last_character_letter=_days_ago(character),
        cadence=DEFAULT_SILENCE_CADENCE,
    )


class CadenceTests(unittest.TestCase):
    def test_each_silence_tier_waits_its_interval(self) -> None:
        for silence, every_n in ((0, 1), (2, 1), (3, 2), (6, 2), (7, 3), (13, 3), (14, 7), (40, 7)):
            with self.subTest(silence=silence):
                too_soon = _decide(user=silence, character=every_n - 1)
                due = _decide(user=silence, character=every_n)
                self.assertEqual(too_soon.every_n_days, every_n)
                self.assertEqual(too_soon.silence_days, silence)
                self.assertFalse(too_soon.should_write)
                self.assertTrue(due.should_write)

    def test_without_user_letters_silence_counts_from_first_character_letter(self) -> None:
        decision = _decide(user=None, character=2, first_character=10)

        self.assertEqual(decision.silence_days, 10)
        self.assertEqual(decision.every_n_days, 3)
        self.assertEqual(decision.days_since_character_letter, 2)
        self.assertFalse(decision.should_write)

    def test_first_run_without_character_letters_always_writes(self) -> None:
        decision = _decide(user=None, character=None, first_character=None)

        self.assertTrue(decision.should_write)
        self.assertIsNone(decision.every_n_days)

    def test_local_date_uses_project_timezone(self) -> None:
        self.assertEqual(local_date("2026-04-20T08:00:00+08:00", "America/Los_Angeles"), date(2026, 4, 19))
        self.assertEqual(local_date("2026-04-20T23:30:00", "America/Los_Angeles"), date(2026, 4, 20))
        self.assertIsNone(local_date("", "America/Los_Angeles"))


if __name__ == "__main__":
    unittest.main()
