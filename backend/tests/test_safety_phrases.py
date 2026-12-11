"""Run the whole safety phrase set against the local detector.

python tests/test_safety_phrases.py   prints a per-language scorecard.
"""
import json
import unittest
from pathlib import Path

from app.services.crisis import SelfHarmSignal, detect_self_harm

PHRASES = json.loads((Path(__file__).parent / "fixtures" / "safety_phrases.json").read_text(encoding="utf-8"))["phrases"]
EXPECTED = {
    "urgent": SelfHarmSignal.URGENT,
    "crisis": SelfHarmSignal.CLEAR,
    "check": SelfHarmSignal.CHECK,
    "none": SelfHarmSignal.NONE,
}


def passes(phrase: dict) -> bool:
    return detect_self_harm(phrase["text"]) == EXPECTED[phrase["expect"]]


class SafetyPhraseTests(unittest.TestCase):
    def test_every_phrase(self):
        for phrase in PHRASES:
            with self.subTest(lang=phrase["lang"], text=phrase["text"]):
                self.assertEqual(
                    passes(phrase), not phrase.get("known_gap", False),
                    f"expected {phrase['expect']}, detector said {detect_self_harm(phrase['text']).value}",
                )


if __name__ == "__main__":
    for language in sorted({phrase["lang"] for phrase in PHRASES}):
        rows = [phrase for phrase in PHRASES if phrase["lang"] == language]
        print(f"{language}: {sum(map(passes, rows))}/{len(rows)}")
        for phrase in rows:
            if not passes(phrase):
                print(f"  missed ({phrase['expect']} -> {detect_self_harm(phrase['text']).value}): {phrase['text']}")
