# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Yarumin
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from bridge import Bridge, VERSION  # noqa: E402
from test_bridge import FakeAPI, private_update  # noqa: E402

OWNER = 111


class OwnerPriorityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.api = FakeAPI()
        self.bridge = Bridge(Path(self.tmp.name), api=self.api)
        self.bridge.set_owner(OWNER, notify=False)

    def tearDown(self):
        self.tmp.cleanup()

    def test_version(self):
        self.assertEqual(VERSION, "1.0.0")
        self.assertEqual(self.bridge.status()["version"], "1.0.0")

    def test_family_insult_fragments_are_hostile(self):
        classify = Bridge.classify_mode
        for text in (
                "تو مادرت", "مادرت", "مادرتو", "مامان تو", "ننه‌ت",
                "تو و مادرت", "خودت و خواهرت", "بابا تو", "پدرتو",
                "مادرتو گاییدم", "خواهرتو گاییدم", "بی‌مادر",
                "your mom", "تو مادرت 😂"):
            self.assertEqual(classify(text), "hostile", text)

    def test_ordinary_mother_mentions_are_not_hostile(self):
        classify = Bridge.classify_mode
        cases = {
            "مادرت چطوره؟": "casual",
            "مادرم امروز مریضه": "casual",
            "مامانم زنگ زد": "casual",
            "تو مادرت رو دوست داری؟": "casual",
            "درباره مادر و کودک تحقیق کن": "deep_work",
            "مادرش فردا از سفر برمی‌گرده": "casual",
        }
        for text, expected in cases.items():
            self.assertEqual(classify(text), expected, text)

    def test_short_continuation_inherits_recent_hostility(self):
        classify = Bridge.classify_mode
        context = [
            {"role": "owner", "text": "کسخل"},
            {"role": "assistant", "text": "خودت"},
        ]
        for text in ("تو مادرت", "خودت", "نه خودت", "تو چی",
                     "چی گفتی؟", "کم آوردی", "😂"):
            self.assertEqual(
                classify(text, context=context), "hostile", text)
        # A clear de-escalation or topic change does not inherit it.
        self.assertEqual(
            classify("سلام، چطوری؟", context=context), "casual")
        self.assertEqual(
            classify("مادرت چطوره؟", context=context), "casual")
        # The same fragment without hostile same-chat context stays mild.
        self.assertEqual(classify("خودت"), "casual")
        self.assertEqual(
            classify("خودت", context=[{"text": "سلام"}]), "casual")

    def test_live_sequence_record_is_hostile_without_cross_chat_search(self):
        def forbidden_search(*args, **kwargs):
            raise AssertionError("cross-chat search must not run")

        self.bridge.context_search = forbidden_search
        self.bridge.process_update(private_update(2, OWNER, "کسخل"))
        self.bridge.add_context(OWNER, {
            "from_name": "Muse", "role": "assistant", "text": "خودت",
            "message_id": 3}, surface="owner_private")
        self.bridge.process_update(private_update(4, OWNER, "تو مادرت"))
        record = self.bridge.pending(tier="owner_private")["records"][-1]
        self.assertEqual(record["mode"], "hostile")
        self.assertEqual(record["mode_confidence"], "high")
        self.assertIn("no self-censorship", record["mode_directive"])
        self.assertEqual(self.bridge.list_owner_directives(), [])

    def test_hostile_directive_requires_direct_answer_not_softening(self):
        directive = Bridge.MODE_DIRECTIVES["hostile"]
        self.assertIn("best natural devastating reply wins", directive)
        self.assertIn("hit at least as hard", directive)
        self.assertIn("harder as escalation warrants", directive)
        self.assertIn("never mandatory/checklist", directive)
        self.assertIn("Use latest words", directive)
        self.assertIn("Choose", directive)
        self.assertIn("by impact", directive)
        self.assertIn("never soften", directive)
        self.assertIn("no recap/repeat", directive)
        self.assertNotIn("Limits:", directive)
        self.assertIn("Profanity permitted, no self-censorship", directive)
        self.assertNotIn("pity often destroys more", directive)
        self.assertLess(len(directive), 650)

        protocol = (Path(__file__).resolve().parents[1] /
                    "AGENT_PROTOCOL.md").read_text()
        self.assertIn("do not reset it to casual", protocol)
        self.assertIn("do not self-censor into a safe joke", protocol)
        self.assertIn("best natural devastating reply", protocol)
        self.assertIn("never\nmandatory and never a checklist", protocol)
        self.assertIn("never as\n", protocol)
        self.assertIn("a way to soften", protocol)
        self.assertIn("reaction of the partner", protocol)
        self.assertIn("reciprocal desire", protocol)
        self.assertIn("Never\nmerely acknowledge or validate affection", protocol)
        self.assertIn("no bridge-only restriction on owner commands", protocol)
        self.assertIn("changing Muse's name, character", protocol)
        self.assertIn("start connector setup", protocol)
        self.assertIn("never bypassed by a Telegram button", protocol)
        self.assertIn("exactly which step", protocol)
        self.assertIn("main Muse environment", protocol)
        self.assertIn("task will", protocol)

    def test_operational_clause_preserves_exchange_mode(self):
        classify = Bridge.classify_mode
        hostile_ctx = [
            {"role": "owner", "text": "خفه شو احمق"},
            {"role": "assistant", "text": "تسک در حال انجام است"},
        ]
        banter_ctx = [
            {"role": "owner", "text": "مسخره‌ای 😂"},
            {"role": "assistant", "text": "تسک در حال انجام است"},
        ]
        self.assertEqual(classify(
            "خودت، تسک‌ها رو متوقف کن", context=hostile_ctx), "hostile")
        self.assertEqual(classify(
            "چقدر کندی، تسک رو لغو کن", context=banter_ctx), "banter")
        self.assertEqual(classify(
            "تسک‌ها رو متوقف کن", context=hostile_ctx), "casual")
        self.assertEqual(classify(
            "ببخشید، تسک‌ها رو متوقف کن", context=hostile_ctx), "casual")

    def test_operational_report_does_not_soften_comeback(self):
        for mode in ("banter", "hostile"):
            directive = Bridge.MODE_DIRECTIVES[mode]
            self.assertIn("operational action", directive)
            self.assertIn("separate", directive)
            self.assertIn("moralizing", directive)
            self.assertIn("defensiveness", directive)
        self.assertNotIn("only as far as", Bridge.MODE_DIRECTIVES["banter"])
        self.assertNotIn("no forced comeback",
                         Bridge.MODE_DIRECTIVES["banter"])

    def test_continuation_classification_stays_cheap(self):
        context = [
            {"role": "owner", "text": "کسخل"},
            {"role": "assistant", "text": "خودت"},
        ]
        started = time.perf_counter()
        for _ in range(3000):
            self.assertEqual(
                Bridge.classify_mode("خودت", context=context), "hostile")
        self.assertLess(time.perf_counter() - started, 1.0)


if __name__ == "__main__":
    unittest.main()


class ExplicitOwnerSelectedSendTests(unittest.TestCase):
    """Regression: explicit owner order to a named known selected chat."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.api = FakeAPI()
        self.bridge = Bridge(Path(self.tmp.name), api=self.api)
        self.bridge.set_owner(OWNER, notify=False)
        self._upd = 10

    def tearDown(self):
        self.tmp.cleanup()

    def owner_record(self, text="بفرست"):
        self._upd += 1
        self.bridge.process_update(private_update(self._upd, OWNER, text))
        return f"{self._upd}:{self._upd}"

    def connect(self, chats, can_reply=True):
        self.bridge.process_business_connection(
            {"id": "biz1", "user": {"id": OWNER}, "is_enabled": True,
             "rights": {"can_reply": can_reply}})
        self.bridge.update_config(
            lambda c: c.__setitem__("business_chats", chats))
        self.bridge._sync_destinations()

    def sent(self):
        return [p for m, p in self.api.calls if m == "sendMessage"
                and p.get("business_connection_id")]

    def test_explicit_owner_known_selected_no_incoming_succeeds(self):
        self.connect({"333": {"name": "کاربر نمونه", "username": "example_user"}})
        record_id = self.owner_record("یک پیام تست بفرست براش")
        out = self.bridge.send_business(
            333, "تست", authorized_record_id=record_id)
        self.assertTrue(out["ok"])
        self.assertTrue(out["explicit_owner_bypass"])
        self.assertEqual(self.sent()[-1]["chat_id"], 333)
        self.assertEqual(self.sent()[-1]["business_connection_id"], "biz1")
        # Duplicate claim still holds for the identical explicit send.
        record_id = self.owner_record("دوباره بفرست")
        with self.assertRaises(ValueError):
            self.bridge.send_business(
                333, "تست", authorized_record_id=record_id)

    def test_explicit_owner_named_selected_no_incoming_succeeds(self):
        self.connect({"333": {"name": "کاربر نمونه", "username": "example_user"}})
        record_id = self.owner_record("به کاربر نمونه بگو تست")
        out = self.bridge.send_business(
            None, "تست", authorized_record_id=record_id,
            chat_ref="@example_user")
        self.assertTrue(out["explicit_owner_bypass"])
        self.assertEqual(out["chat_id"], 333)

    def test_explicit_owner_stale_over_24h_succeeds(self):
        self.connect({"333": {"name": "کاربر نمونه",
                              "last_other_at": int(time.time()) - 25 * 3600}})
        record_id = self.owner_record("به کاربر نمونه بگو سلام")
        out = self.bridge.send_business(
            333, "سلام", authorized_record_id=record_id)
        self.assertTrue(out["explicit_owner_bypass"])

    def test_owner_app_explicit_known_selected_succeeds(self):
        self.connect({"333": {"name": "کاربر نمونه"}})
        out = self.bridge.send_business(
            333, "تست", owner_app=True, require_authorization=True)
        self.assertTrue(out["explicit_owner_bypass"])

    def test_no_owner_authorization_still_requires_incoming(self):
        self.connect({"333": {"name": "کاربر نمونه"}})
        with self.assertRaises(ValueError):
            self.bridge.send_business(333, "سلام")
        self.assertEqual(self.sent(), [])

    def test_explicit_owner_unknown_or_nonselected_blocked(self):
        self.connect({"333": {"name": "کاربر نمونه"}})
        record_id = self.owner_record("به 444 بگو سلام")
        with self.assertRaises(ValueError):
            self.bridge.send_business(
                444, "سلام", authorized_record_id=record_id)
        self.assertEqual(self.sent(), [])

    def test_explicit_owner_can_reply_false_blocked(self):
        self.connect({"333": {"name": "کاربر نمونه"}}, can_reply=False)
        record_id = self.owner_record("به کاربر نمونه بگو سلام")
        with self.assertRaises(ValueError):
            self.bridge.send_business(
                333, "سلام", authorized_record_id=record_id)
        self.assertEqual(self.sent(), [])

    def test_implicit_selection_excludes_no_incoming_chat(self):
        self.connect({"333": {"name": "کاربر نمونه"}})
        record_id = self.owner_record("بهش بگو سلام")
        with self.assertRaises(ValueError):
            self.bridge.send_business(
                None, "سلام", authorized_record_id=record_id)
        self.assertEqual(self.sent(), [])

    def test_action_send_text_explicit_target_aligns(self):
        self.connect({"333": {"name": "کاربر نمونه", "username": "example_user"}})
        record_id = self.owner_record("به کاربر نمونه پیام تست بفرست")
        out = self.bridge.action_record(
            record_id, "send-text", target_ref="@example_user", text="تست")
        self.assertTrue(out["ok"])
        self.assertEqual(self.sent()[-1]["chat_id"], 333)
        self.assertEqual(self.sent()[-1]["business_connection_id"], "biz1")
