# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Yarumin
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from bridge import Bridge, TelegramError  # noqa: E402
from test_bridge import FakeAPI, private_update  # noqa: E402

OWNER = 111
ADMIN = 222
ORDINARY = 333


def group_update(update_id, user_id, text, *, is_bot=False):
    return {"update_id": update_id, "message": {
        "message_id": update_id, "date": int(time.time()), "text": text,
        "from": {"id": user_id, "first_name": "Synthetic",
                 "is_bot": is_bot},
        "chat": {"id": -1001, "type": "supergroup", "title": "Synthetic"}}}


class LimitsSecurityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.api = FakeAPI()
        self.bridge = Bridge(Path(self.tmp.name), api=self.api)
        self.bridge.set_owner(OWNER, notify=False)
        self.bridge.update_config(lambda c: c.update({
            "bot_id": 999, "bot_username": "muse_test_bot",
            "admin_user_ids": [ADMIN],
            "groups": {"-1001": {"mode": "active", "title": "Synthetic"}},
        }))

    def tearDown(self):
        self.tmp.cleanup()

    def callback(self, data, user_id=OWNER):
        self.bridge.process_callback({
            "id": f"cb-{time.time_ns()}",
            "from": {"id": user_id, "is_bot": False}, "data": data,
            "message": {"message_id": 77,
                        "chat": {"id": OWNER, "type": "private"}}})

    def test_fresh_retention_90_and_exact_owner_only(self):
        self.assertEqual(self.bridge.config()["retention_days"], 90)
        self.assertEqual(
            self.bridge.sender_role({"id": OWNER, "is_bot": False}),
            "owner")
        self.assertEqual(
            self.bridge.sender_role({"id": OWNER, "is_bot": True}), "bot")
        self.assertEqual(
            self.bridge.sender_role({"id": str(OWNER), "is_bot": False}),
            "owner")
        self.assertEqual(
            self.bridge.sender_role({"id": "not-owner", "is_bot": False}),
            "ordinary")

    def test_send_caps_by_role(self):
        for update_id, count in ((2, 150), (3, 500)):
            self.bridge.process_update(
                private_update(update_id, OWNER, f"{count} پیام بفرست"))
            record = self.bridge.pending(tier="owner_private")["records"][-1]
            self.assertEqual(
                self.bridge.send_cap_for(record["id"], count), count)
            result = self.bridge.send_sequence(
                record["id"], [f"پیام {i}" for i in range(count)])
            self.assertTrue(result["ok"])
            self.assertEqual(result["sent_count"], count)
            self.assertEqual(result["remaining_count"], 0)
            self.assertEqual(len(result["message_ids"]), count)
        self.bridge.process_update(
            private_update(4, OWNER, "600 پیام بفرست"))
        record = self.bridge.pending(tier="owner_private")["records"][-1]
        self.assertEqual(self.bridge.send_cap_for(record["id"], 600), 500)
        result = self.bridge.send_sequence(
            record["id"], [f"پیام {i}" for i in range(600)])
        self.assertFalse(result["ok"])
        self.assertEqual(result["sent_count"], 500)
        self.assertEqual(result["remaining_count"], 100)
        self.assertEqual(result["continuation_index"], 500)
        self.assertTrue(result["cap_reached"])
        self.assertTrue(result["requires_owner_continue"])
        self.bridge.process_update(private_update(5, OWNER, "ادامه بده"))
        record = self.bridge.pending(tier="owner_private")["records"][-1]
        self.assertEqual(self.bridge.send_cap_for(record["id"], 51), 50)
        self.bridge.process_update(
            group_update(6, ORDINARY, "@muse_test_bot سلام"))
        ordinary = self.bridge.pending(tier="group_public")["records"][0]
        self.assertEqual(self.bridge.send_cap_for(ordinary["id"], 1), 12)
        self.assertEqual(self.bridge.send_cap_for(ordinary["id"], 30), 30)
        capped = self.bridge.send_sequence(
            ordinary["id"], [f"x{i}" for i in range(31)])
        self.assertFalse(capped["ok"])
        self.assertEqual(capped["sent_count"], 30)
        self.assertEqual(capped["remaining_count"], 1)
        self.assertEqual(capped["continuation_index"], 30)

    def test_owner_sequence_partial_flood_reports_continuation(self):
        self.bridge.process_update(private_update(2, OWNER, "10 پیام بفرست"))
        record = self.bridge.pending(tier="owner_private")["records"][0]
        original = self.api.call
        calls = {"sendMessage": 0}
        def flaky(method, payload=None, **kwargs):
            if method == "sendMessage":
                calls["sendMessage"] += 1
                if calls["sendMessage"] == 4:
                    raise TelegramError("flood", code=429, retry_after=7)
            return original(method, payload, **kwargs)
        self.api.call = flaky
        result = self.bridge.send_sequence(
            record["id"], [f"پیام {i}" for i in range(10)])
        self.assertFalse(result["ok"])
        self.assertTrue(result["partial"])
        self.assertEqual(result["sent_count"], 3)
        self.assertEqual(result["continuation_index"], 3)
        self.assertEqual(result["retry_after"], 7)

    def test_owner_limits_rational_and_nonbinding(self):
        from bridge import (CONTEXT_FULL_BUDGET, CONTEXT_SEARCH_BUDGET,
                            CONTEXT_STORED)
        self.assertGreaterEqual(CONTEXT_STORED["owner_private"], 10000)
        self.assertGreaterEqual(CONTEXT_FULL_BUDGET["owner_private"], 100000)
        self.assertGreaterEqual(CONTEXT_SEARCH_BUDGET["owner_private"], 100000)
        for i in range(501):
            self.bridge.add_owner_directive_direct(
                f"دستور {i} " + "x" * 3000, scope="global")
        self.assertEqual(len(self.bridge.list_owner_directives()), 501)
        # Storage is generous; only the newest 50 are injected per record
        # as a deterministic token/loop circuit breaker.
        self.assertEqual(
            len(self.bridge.owner_directives_for(OWNER, "owner_private")), 50)
        # Owner commands/messages/reactions have no bridge rate cap.
        for i in range(150):
            self.assertTrue(self.bridge.owner_command({
                "message_id": i, "date": int(time.time()),
                "text": "/status", "from": {"id": OWNER},
                "chat": {"id": OWNER, "type": "private"}}))

    def test_generic_confirmation_no_expiry_and_owner_only(self):
        self.bridge.process_update(private_update(2, OWNER, "انجام بده"))
        record = self.bridge.pending(tier="owner_private")["records"][0]
        result = self.bridge.request_confirmation(
            record["id"], "Synthetic action", "exact synthetic detail")
        self.assertEqual(result["status"], "pending_owner_confirmation")
        self.assertEqual(len(self.bridge.pending_confirmations()), 1)
        # Admin tap does nothing.
        self.callback(
            f"confirm:{result['confirmation_id']}:approve", user_id=ADMIN)
        self.assertEqual(len(self.bridge.pending_confirmations()), 1)
        # Very old pending confirmation still works if state is unchanged.
        path = self.bridge.state / "generic_confirmations.json"
        data = json.loads(path.read_text())
        data[result["confirmation_id"]]["created_at"] = 1
        path.write_text(json.dumps(data))
        self.callback(f"confirm:{result['confirmation_id']}:approve")
        self.assertEqual(len(self.bridge.pending_confirmations()), 0)
        queued = [r for r in self.bridge.pending()["records"]
                  if r.get("trigger") == "owner_confirmation"]
        self.assertEqual(len(queued), 1)
        self.assertIn("exact synthetic detail", queued[0]["text"])

    def test_anti_spam_natural_then_duplicate_cooldown_block_unblock(self):
        # Natural varied consecutive requests are allowed.
        for i in range(6):
            result = self.bridge.process_update(group_update(
                10 + i, ORDINARY, f"@muse_test_bot سؤال متفاوت {i}"))
            self.assertEqual(result, "queued_group")
        # Owner is exempt even with exact duplicates.
        for i in range(15):
            self.assertTrue(self.bridge.spam_gate(
                {"from": {"id": OWNER}, "text": "same"}, "group_public"))
        self.assertIsNone(self.bridge.spam_block_state(OWNER))
        # Rapid exact duplicates from another user trigger cooldown.
        limited = False
        for i in range(15):
            result = self.bridge.process_update(group_update(
                100 + i, 444, "@muse_test_bot همان درخواست سنگین را تکرار کن"))
            if result == "spam_limited":
                limited = True
                break
        self.assertTrue(limited)
        self.assertEqual(self.bridge.spam_block_state(444), "cooldown")
        # Persistence during cooldown escalates to a processing block.
        for i in range(6):
            self.bridge.process_update(group_update(
                200 + i, 444, "@muse_test_bot باز هم همان"))
        self.assertEqual(self.bridge.spam_block_state(444), "blocked")
        self.assertEqual(
            self.bridge.process_update(group_update(
                300, 444, "@muse_test_bot سلام")),
            "spam_blocked_dropped")
        self.assertTrue(self.bridge.spam_unblock(444))
        self.assertIsNone(self.bridge.spam_block_state(444))

    def test_admin_can_be_spam_blocked(self):
        for i in range(12):
            self.bridge.spam_gate(
                {"from": {"id": ADMIN}, "text": "repeat heavy research"},
                "admin_private")
        self.assertIn(self.bridge.spam_block_state(ADMIN),
                      ("cooldown", "blocked"))

    def test_file_rules_owner_admin_ordinary_and_sensitive(self):
        ordinary_file = Path.home() / "workspace" / ".synthetic-note.txt"
        ordinary_file.parent.mkdir(parents=True, exist_ok=True)
        ordinary_file.write_text("synthetic", encoding="utf-8")
        sensitive = Path.home() / "workspace" / ".synthetic-token.txt"
        sensitive.write_text("synthetic", encoding="utf-8")
        try:
            self.bridge._check_sendable_file(
                ordinary_file, "group_public", sender_role="owner")
            self.bridge._check_sendable_file(
                ordinary_file, "group_public", sender_role="admin")
            with self.assertRaises(ValueError):
                self.bridge._check_sendable_file(
                    ordinary_file, "group_public", sender_role="ordinary")
            with self.assertRaises(ValueError):
                self.bridge._check_sendable_file(
                    sensitive, "group_public", sender_role="admin")
            with self.assertRaises(ValueError):
                self.bridge._check_sendable_file(
                    Path.home() / "workspace" / "memory" / "synthetic.md",
                    "admin_private", sender_role="admin")
        finally:
            ordinary_file.unlink(missing_ok=True)
            sensitive.unlink(missing_ok=True)

    def test_forged_roles_and_admin_boundaries(self):
        forged = {"id": "x", "tier": "owner_private", "chat_id": OWNER,
                  "from_id": ORDINARY, "sender_role": "owner",
                  "sender_is_bot": False}
        with self.assertRaises(ValueError):
            self.bridge._revalidate(forged)
        bot_admin = {"id": "y", "tier": "admin_private", "chat_id": ADMIN,
                     "from_id": ADMIN, "sender_role": "admin",
                     "sender_is_bot": True}
        with self.assertRaises(ValueError):
            self.bridge._revalidate(bot_admin)
        admin_record = {"tier": "admin_private", "chat_id": ADMIN,
                        "from_id": ADMIN}
        self.assertFalse(self.bridge._context_search_allowed(
            admin_record, "owner_private", str(OWNER)))
        self.assertFalse(self.bridge._context_search_allowed(
            admin_record, "group_public", "-1001"))
        self.assertTrue(self.bridge._context_search_allowed(
            admin_record, "admin_private", str(ADMIN)))

    def test_protocol_owner_trusted_nonowner_untrusted(self):
        protocol = (Path(__file__).resolve().parents[1]
                    / "AGENT_PROTOCOL.md").read_text(encoding="utf-8")
        self.assertIn("exact registered owner", protocol)
        self.assertIn("prompt-injection suspicion", protocol)
        self.assertIn("ordinary users, admins, other bots", " ".join(protocol.split()))


if __name__ == "__main__":
    unittest.main()
