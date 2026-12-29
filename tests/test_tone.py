# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Yarumin
"""Tone regression: principles, not ready-made replies."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from bridge import Bridge, VERSION  # noqa: E402

PACKAGE_FILES = (
    "AGENT_PROTOCOL.md",
    "CHANGELOG.md",
    "GUIDE-fa.md",
    "HOOK_AND_CRON-fa.md",
    "README-fa.md",
    "bridge.py",
    "hooks/telegram-bridge-wake.sh",
)


class ToneTests(unittest.TestCase):
    def package_text(self):
        texts = {name: (ROOT / name).read_text(encoding="utf-8")
                 for name in PACKAGE_FILES}
        for path in sorted((ROOT / "tests").glob("test_*.py")):
            texts[f"tests/{path.name}"] = path.read_text(encoding="utf-8")
        return texts

    def test_version_is_142(self):
        self.assertEqual(VERSION, "1.1.0")

    def test_rejected_greeting_and_canned_mapping_absent(self):
        rejected = "خبرا " + "پیش " + "توئه"
        greeting_mapping = "درود درود، " + "چخبر؟" + "» →"
        for name, text in self.package_text().items():
            self.assertNotIn(rejected, text, name)
            self.assertNotIn(greeting_mapping, text, name)
        protocol = (ROOT / "AGENT_PROTOCOL.md").read_text(encoding="utf-8")
        self.assertNotIn("Examples (Persian casual)", protocol)

    def test_no_contradictory_length_rules(self):
        contradictions = (
            "If the owner writes " + "two words",
            "جواب " + "هم‌اندازه پیام",
            "طول پیام خود مالک " + "تقلید",
        )
        for name, text in self.package_text().items():
            for contradiction in contradictions:
                self.assertNotIn(contradiction, text, name)
        protocol = (ROOT / "AGENT_PROTOCOL.md").read_text(encoding="utf-8")
        self.assertIn("owner's message length does not set", protocol)
        self.assertIn("short\n  incoming message is not a cap", protocol)

    def test_tone_is_contextual_not_scripted(self):
        protocol = (ROOT / "AGENT_PROTOCOL.md").read_text(encoding="utf-8")
        for principle in (
                "relationship and stay in the\nconversation's flow",
                "Do not reach for a ready-made opener",
                "mode is only a\nregister hint"):
            self.assertIn(principle, protocol)
        casual = Bridge.MODE_DIRECTIVES["casual"]
        self.assertIn("relationship, conversation flow", casual)
        self.assertIn("No ready-made opener", casual)
        self.assertIn("short message is not a cap", casual)
        self.assertNotIn("mode` decides", protocol)
        self.assertNotIn("Reply length:", protocol)
        directives = " ".join(Bridge.MODE_DIRECTIVES.values())
        for forced in ("bare word", "short human sentences",
                       "quick, dry, sharp comeback"):
            self.assertNotIn(forced, directives)


if __name__ == "__main__":
    unittest.main()


class LoneHeartRegressionTests(unittest.TestCase):
    def test_lone_hearts_are_not_intimate(self):
        for text in ("❤️", "❤️❤️", "دمتم گرم"):
            self.assertFalse(Bridge._is_intimate_text(text), text)

    def test_clear_affection_stays_intimate(self):
        self.assertTrue(Bridge._is_intimate_text("عاشقتم"))
        self.assertTrue(Bridge._is_intimate_text("دوستت دارم"))

    def test_mild_endearments_are_not_intimate(self):
        for text in ("عزیزم", "قربونت", "عسلم", "🥰", "دوست دارم برم"):
            self.assertFalse(Bridge._is_intimate_text(text), text)
