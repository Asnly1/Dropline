from __future__ import annotations

import random
import unittest
from collections import Counter
from pathlib import Path

from dropline.letter_plan import (
    LETTER_KIND_WEIGHTS,
    LetterPlan,
    choose_letter_plan,
    parse_cast_names,
)

ELIGIBLE = {
    "mode": "initiative",
    "is_bootstrap": False,
    "days_since_first_letter": 30,
    "previous_kind": "letter",
    "cast_candidates": ["甘雨"],
}


# First seed whose roll is cast_letter, so each case below only varies the preconditions.
CAST_LETTER_SEED = next(
    seed
    for seed in (f"test:{index}" for index in range(1000))
    if choose_letter_plan(rng=random.Random(seed), **ELIGIBLE).kind == "cast_letter"
)


class LetterPlanTests(unittest.TestCase):
    def test_kind_shares_follow_weights(self) -> None:
        self.assertEqual(LETTER_KIND_WEIGHTS, {"letter": 70, "note": 15, "enclosure": 8, "cast_letter": 7})
        counts = Counter(
            choose_letter_plan(rng=random.Random(f"mail-profile-test:batch-{index}"), **ELIGIBLE).kind
            for index in range(1000)
        )
        total = sum(LETTER_KIND_WEIGHTS.values())
        for kind, weight in LETTER_KIND_WEIGHTS.items():
            with self.subTest(kind=kind):
                self.assertAlmostEqual(counts[kind] / 10, weight * 100 / total, delta=5)

    def test_cast_letter_falls_back_to_letter_when_a_precondition_fails(self) -> None:
        self.assertEqual(choose_letter_plan(rng=random.Random(CAST_LETTER_SEED), **ELIGIBLE), LetterPlan("cast_letter", "甘雨"))
        self.assertEqual(
            choose_letter_plan(rng=random.Random(CAST_LETTER_SEED), **{**ELIGIBLE, "days_since_first_letter": 7}),
            LetterPlan("cast_letter", "甘雨"),
        )
        cases = {
            "reply mode": {"mode": "reply"},
            "first-run bootstrap": {"is_bootstrap": True},
            "no first letter": {"days_since_first_letter": None},
            "first letter under 7 days ago": {"days_since_first_letter": 6},
            "previous letter was cast_letter": {"previous_kind": "cast_letter"},
            "no cast candidates": {"cast_candidates": []},
        }
        for name, change in cases.items():
            with self.subTest(case=name):
                self.assertEqual(choose_letter_plan(rng=random.Random(CAST_LETTER_SEED), **{**ELIGIBLE, **change}), LetterPlan())

    def test_first_run_bootstrap_is_always_a_plain_letter(self) -> None:
        plans = {
            choose_letter_plan(rng=random.Random(f"test:{index}"), **{**ELIGIBLE, "is_bootstrap": True})
            for index in range(100)
        }
        self.assertEqual(plans, {LetterPlan()})

    def test_parse_cast_names_reads_second_level_headings(self) -> None:
        root = Path(__file__).resolve().parents[1] / "profiles" / "characters"
        expected = {
            "刻晴": ["凝光", "甘雨", "夜兰", "胡桃", "钟离"],
            "keqing": ["Ningguang", "Ganyu", "Yelan", "Hu Tao", "Zhongli"],
        }
        for slug, names in expected.items():
            with self.subTest(slug=slug):
                markdown = (root / slug / "prompt" / "cast_relations.md").read_text(encoding="utf-8")
                self.assertEqual(parse_cast_names(markdown), names)


if __name__ == "__main__":
    unittest.main()
