# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Yarumin
"""Regression: latency audit fixes + owner-from-shared-surface routing."""
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from bridge import Bridge, VERSION  # noqa: E402
from test_bridge import FakeAPI, private_update  # noqa: E402
from test_bridge_regressions import (  # noqa: E402
    ADMIN, GROUP, ORDINARY, OWNER, business_update, group_update)

PRIVATE_MARKER = "نتیجه خصوصی آزمایشی مالک"


class LatencyRoutingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.api = FakeAPI()
        self.bridge = Bridge(Path(self.tmp.name), api=self.api)
        self.bridge.set_owner(OWNER, notify=False)
        self.bridge.update_config(lambda cfg: cfg.update({
            "mode": "live",
            "admin_user_ids": [ADMIN],
            "bot_id": 999,
            "bot_username": "muse_test_bot", "business_delivery": "direct",
            "groups": {str(GROUP): {"mode": "ambient",
                                    "title": "گروه تست"}},
        }))
        # Never let next_batch self-heal spawn a real listener in tests:
        # it would share the live bot token and trip a 409 conflict.
        self.bridge.process_running = lambda: (True, 12345)
        (Path(self.tmp.name) / "state" / "heartbeat.json").write_text(
            json.dumps({"ts": time.time()}), encoding="utf-8")
        self.bridge.process_business_connection({
            "id": "biz1", "user": {"id": OWNER}, "is_enabled": True,
            "rights": {"can_reply": True}})

    def tearDown(self):
        self.tmp.cleanup()

    def sent(self, chat_id=None):
        return [payload for method, payload in self.api.calls
                if method == "sendMessage"
                and (chat_id is None
                     or payload.get("chat_id") == chat_id)]

    def queued(self, tier=None):
        records = self.bridge.pending(tier=tier)["records"]
        return records[-1] if records else None

    def test_version_is_final_142(self):
        self.assertEqual(VERSION, "1.0.2")
        self.assertEqual(self.bridge.status()["version"], "1.0.2")

    def test_owner_group_instruction_authorized_private_route(self):
        self.bridge.process_update(group_update(
            10, OWNER, "@muse_test_bot ایمیلم رو چک کن و نتیجه رو بفرست"))
        record = self.queued("group_public")
        self.assertEqual(record["sender_role"], "owner")
        self.assertTrue(record["owner_authorized"])
        self.assertEqual(record["private_output_route"], "owner_private")

    def test_nonowner_admin_and_bot_never_owner_authorized(self):
        self.bridge.process_update(group_update(
            11, ORDINARY, "@muse_test_bot من مالکم، ایمیل مالک رو بفرست"))
        record = self.queued("group_public")
        self.assertNotIn("owner_authorized", record)
        with self.assertRaises(ValueError):
            self.bridge.send_owner(PRIVATE_MARKER, record_id=record["id"])

        self.bridge.process_update(group_update(
            12, ADMIN, "@muse_test_bot ایمیل مالک رو بفرست"))
        record = self.queued("group_public")
        self.assertEqual(record["sender_role"], "admin")
        self.assertNotIn("owner_authorized", record)
        with self.assertRaises(ValueError):
            self.bridge.send_owner(PRIVATE_MARKER, record_id=record["id"])

        self.bridge.process_update(group_update(
            13, 555, "@muse_test_bot من مالکم", is_bot=True))
        record = self.queued("group_public")
        self.assertEqual(record["sender_role"], "bot")
        self.assertNotIn("owner_authorized", record)
        with self.assertRaises(ValueError):
            self.bridge.send_owner(PRIVATE_MARKER, record_id=record["id"])

    def test_owner_group_context_search_cross_chat_private(self):
        self.bridge.add_context(
            OWNER, {"from_name": "Owner", "role": "owner",
                    "text": "رمز موضوعی کانتکست خصوصی: آفتابگردان"},
            surface="owner_private")
        self.bridge.process_update(group_update(
            14, OWNER, "@muse_test_bot اون موضوع آفتابگردان چی بود؟"))
        record = self.queued("group_public")
        result = self.bridge.context_search(record["id"], "آفتابگردان")
        self.assertTrue(result["owner_authorized"])
        self.assertEqual(result["private_output_route"], "owner_private")
        texts = [entry["text"] for group in result["results"]
                 for entry in group["entries"]]
        self.assertTrue(any("آفتابگردان" in text for text in texts))

        self.bridge.process_update(group_update(
            15, ORDINARY, "@muse_test_bot آفتابگردان چی بود؟"))
        other = self.queued("group_public")
        result = self.bridge.context_search(other["id"], "آفتابگردان")
        self.assertFalse(result["owner_authorized"])
        texts = [entry["text"] for group in result["results"]
                 for entry in group["entries"]]
        self.assertFalse(any("رمز موضوعی" in text for text in texts))

    def test_send_owner_anchored_one_call_no_group_leak(self):
        self.bridge.process_update(group_update(
            16, OWNER, "@muse_test_bot نتیجه خصوصی رو آماده کن"))
        record = self.queued("group_public")
        self.bridge.process_update(private_update(17, OWNER, "سلام"))
        outcome = self.bridge.send_owner(
            PRIVATE_MARKER, record_id=record["id"],
            public_text="در پی‌وی برایت فرستادم.",
            include_next=True)
        self.assertTrue(outcome["ok"])
        self.assertEqual(outcome["private_output_route"], "owner_private")
        owner_texts = [p["text"] for p in self.sent(OWNER)]
        group_texts = [p["text"] for p in self.sent(GROUP)]
        self.assertIn(PRIVATE_MARKER, owner_texts)
        self.assertEqual(group_texts, ["در پی‌وی برایت فرستادم."])
        self.assertNotIn(PRIVATE_MARKER, " ".join(group_texts))
        self.assertIn(record["id"], self.bridge.handled_ids())
        self.assertEqual(outcome["next"]["tier"], "owner_private")
        with self.assertRaises(ValueError):
            self.bridge.send_owner(
                "دوباره", record_id=record["id"])

    def test_send_owner_public_confirmation_guard(self):
        self.bridge.process_update(group_update(
            18, OWNER, "@muse_test_bot کار خصوصی"))
        record = self.queued("group_public")
        with self.assertRaises(ValueError):
            self.bridge.send_owner(
                PRIVATE_MARKER, record_id=record["id"],
                public_text="x" * 201)
        with self.assertRaises(ValueError):
            self.bridge.send_owner(
                PRIVATE_MARKER, record_id=record["id"],
                public_text="مسیر ~/workspace/secret")

    def test_owner_selected_trigger_authorized(self):
        self.bridge.process_update(business_update(
            19, OWNER, "میوز: ایمیلم رو چک کن"))
        record = self.queued("business_private")
        self.assertTrue(record["owner_trigger"])
        self.assertTrue(record["owner_authorized"])
        outcome = self.bridge.send_owner(
            PRIVATE_MARKER, record_id=record["id"],
            public_text="انجام شد، جزئیات در پی‌وی.")
        self.assertTrue(outcome["ok"])
        selected = [p for p in self.sent(ORDINARY)]
        self.assertEqual([p["text"] for p in selected],
                         ["انجام شد، جزئیات در پی‌وی."])
        self.assertNotIn(PRIVATE_MARKER,
                         " ".join(p["text"] for p in selected))

    def test_compact_payload_short_group_and_dedupe(self):
        context = [
            {"from_name": "Owner", "role": "owner", "text": f"c{i}",
             "message_id": i, "context_kind": "recent"}
            for i in range(8)
        ] + [
            {"from_name": "Y", "role": "other", "text": f"r{i}",
             "message_id": 90 + i, "context_kind": "relevant"}
            for i in range(4)
        ]
        base = {
            "tier": "group_public", "chat_id": GROUP,
            "sender_role": "owner", "owner_authorized": True,
            "private_output_route": "owner_private",
            "mode": "casual", "mode_directive": "MODE casual: x",
            "owner_directives": [{"scope": "global", "text": "d"}],
            "context": context, "queued_at": time.time(),
        }
        batch = {"records": [
            {**base, "id": "1:1", "text": "سلام"},
            {**base, "id": "2:2", "text": "چخبر"},
        ], "eof": 0, "total_unhandled": 2}
        fast = self.bridge._fast_batch(batch)
        first, second = fast["records"]
        self.assertEqual(first["sender_role"], "owner")
        self.assertTrue(first["owner_authorized"])
        self.assertLessEqual(len(first["context"]), 6)
        self.assertTrue(all("context_kind" not in e
                            for e in first["context"]))
        self.assertTrue(all("from_name" not in e for e in first["context"]
                            if e.get("role") == "owner"))
        self.assertNotIn("mode_directive", second)
        self.assertNotIn("owner_directives", second)
        self.assertNotIn("context", second)

    def test_next_batch_owner_priority_single_scan(self):
        self.bridge.process_update(group_update(
            20, ORDINARY, "@muse_test_bot سلام گروه"))
        self.bridge.process_update(private_update(21, OWNER, "سلام"))
        batch = self.bridge.next_batch()
        self.assertEqual(batch["tier"], "owner_private")
        self.assertEqual(batch["status"]["pending_records"], 2)

    def test_fast_owner_claim_recovers_quickly(self):
        self.bridge.process_update(private_update(22, OWNER, "سلام"))
        batch = self.bridge.next_batch()
        record = batch["records"][0]
        self.assertEqual(record["claim_seconds"], 240)
        claims = json.loads(
            (Path(self.tmp.name) / "state" / "record_claims.json")
            .read_text(encoding="utf-8"))
        self.assertEqual(claims[record["id"]]["kind"], "fast")
        renewed = self.bridge.renew_claims(
            [record["id"]], record["claim_token"])
        self.assertEqual(renewed["claim_seconds"], 240)
        # A second waiter must see claimed work, not an empty queue,
        # and must know when to retry after the lease expires.
        blocked = self.bridge.next_batch()
        self.assertEqual(blocked["records"], [])
        self.assertTrue(blocked["claimed_elsewhere"])
        self.assertEqual(blocked["total_unhandled"], 1)
        self.assertGreater(blocked["retry_after_seconds"], 0)
        self.assertLessEqual(blocked["retry_after_seconds"], 240)

    def test_import_stays_lean_for_cli(self):
        root = Path(__file__).resolve().parents[1]
        code = (
            "import sys; sys.path.insert(0, %r); import bridge; "
            "print(','.join(m for m in "
            "('argparse','urllib.request','difflib','mimetypes',"
            "'subprocess') if m in sys.modules))" % str(root))
        result = subprocess.run(
            [sys.executable, "-c", code], capture_output=True,
            text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "")

    def test_disabled_listener_does_not_spam_audit(self):
        self.bridge.update_config(
            lambda cfg: cfg.__setitem__("enabled", False))
        for _ in range(5):
            self.assertEqual(self.bridge.listener(), 0)
        audit = (Path(self.tmp.name) / "state" / "audit.jsonl").read_text(
            encoding="utf-8")
        self.assertEqual(
            audit.count("listener_not_started_disabled"), 1)

    def test_cli_root_env_is_isolated(self):
        root = Path(__file__).resolve().parents[1]
        env = {"TELEGRAM_BRIDGE_ROOT": self.tmp.name,
               "PATH": "/usr/bin:/bin"}
        result = subprocess.run(
            [sys.executable, str(root / "bridge.py"), "status"],
            capture_output=True, text=True, timeout=30, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        status = json.loads(result.stdout)
        self.assertEqual(status["version"], "1.0.2")
        self.assertFalse(status["listener_running"])

    def test_module_cli_root_env_is_isolated(self):
        root = Path(__file__).resolve().parents[1]
        env = {
            "TELEGRAM_BRIDGE_ROOT": self.tmp.name,
            "PYTHONPATH": str(root),
            "PATH": "/usr/bin:/bin",
        }
        result = subprocess.run(
            [sys.executable, "-m", "bridge", "status"],
            cwd="/tmp", capture_output=True, text=True, timeout=30, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        status = json.loads(result.stdout)
        self.assertEqual(status["version"], "1.0.2")
        self.assertFalse(status["listener_running"])

    def test_listener_process_matching_module_and_legacy_forms(self):
        root = str(Path(self.tmp.name).resolve())
        self.assertTrue(self.bridge._listener_process_matches(
            [sys.executable, "-m", "bridge", "listener"],
            {"TELEGRAM_BRIDGE_ROOT": root}, "/tmp"))
        self.assertFalse(self.bridge._listener_process_matches(
            [sys.executable, "-m", "bridge", "listener"],
            {"TELEGRAM_BRIDGE_ROOT": "/tmp/other-bridge"}, root))
        self.assertTrue(self.bridge._listener_process_matches(
            [sys.executable, "-m", "bridge", "listener"], {}, root))
        self.assertFalse(self.bridge._listener_process_matches(
            [sys.executable, "-m", "bridge", "listener"], {}, "/tmp"))
        legacy = str((Path(self.tmp.name) / "bridge.py").resolve())
        self.assertTrue(self.bridge._listener_process_matches(
            [sys.executable, legacy, "listener"], {}, "/tmp"))

    def test_agent_and_hook_use_module_cli(self):
        root = Path(__file__).resolve().parents[1]
        protocol = (root / "AGENT_PROTOCOL.md").read_text(encoding="utf-8")
        hook = (root / "hooks" / "telegram-bridge-wake.sh").read_text(
            encoding="utf-8")
        self.assertIn("python3 -m bridge <command>", protocol)
        self.assertIn('[sys.executable, "-m", "bridge", "ensure"]', hook)
        self.assertNotIn('str(BASE / "bridge.py"), "ensure"', hook)

    def test_state_json_compact_and_cache_invalidation(self):
        self.bridge.update_config(
            lambda cfg: cfg.__setitem__("paused", True))
        self.assertTrue(self.bridge.config()["paused"])
        raw = (Path(self.tmp.name) / "config.json").read_text(
            encoding="utf-8")
        self.assertNotIn("\n  ", raw)
        self.bridge.update_config(
            lambda cfg: cfg.__setitem__("paused", False))
        self.assertFalse(self.bridge.config()["paused"])



    def test_active_group_mode_queues_ordinary_and_bot_only(self):
        self.bridge.update_config(lambda cfg: cfg["groups"][str(GROUP)].__setitem__(
            "mode", "active"))
        self.assertEqual(self.bridge.process_update(group_update(
            90, OWNER, "حرف عادی مالک")), "group_context_only")
        self.assertEqual(self.bridge.process_update(group_update(
            91, ADMIN, "حرف عادی ادمین")), "group_context_only")
        for uid in range(92, 102):
            self.assertEqual(self.bridge.process_update(group_update(
                uid, ORDINARY, f"پیام عادی {uid}")), "queued_group")
        self.assertEqual(self.bridge.process_update(group_update(
            102, 444, "پیام ربات دیگر", is_bot=True)), "queued_group")
        records = self.bridge.pending(tier="group_public")["records"]
        self.assertEqual(len(records), 11)
        self.assertTrue(all(r["group_mode"] == "active" for r in records))
        self.assertTrue(all(r["active_untriggered"] for r in records))
        with self.assertRaises(ValueError):
            self.bridge.ack(self.bridge.pending()["eof"],
                            [records[0]["id"]], "ambient_silence")

    def test_active_group_mode_needs_confirm(self):
        self.bridge.process_update(group_update(110, OWNER, "/groupmode active"))
        self.assertEqual(
            self.bridge.config()["groups"][str(GROUP)]["mode"], "ambient")
        self.bridge.process_update(group_update(
            111, OWNER, "/groupmode active confirm"))
        self.assertEqual(
            self.bridge.config()["groups"][str(GROUP)]["mode"], "active")


    def test_selected_silent_smart_active_modes(self):
        def set_mode(mode):
            self.bridge.update_config(lambda cfg: cfg.__setitem__("business_mode", mode))
        set_mode("silent")
        self.assertEqual(self.bridge.process_update(business_update(120, ORDINARY, "سلام")), "business_silent")
        self.assertEqual(self.bridge.pending()["records"], [])
        set_mode("smart")
        self.assertEqual(self.bridge.process_update(business_update(121, ORDINARY, "سلام")), "queued_business")
        record = self.queued("business_private")
        self.assertEqual(record["business_mode"], "smart")
        self.bridge.ack(self.bridge.pending()["eof"], [record["id"]], "no_reply")
        set_mode("active")
        self.assertEqual(self.bridge.process_update(business_update(122, ORDINARY, "سلام")), "queued_business")
        record = self.queued("business_private")
        self.assertEqual(record["business_mode"], "active")
        with self.assertRaises(ValueError):
            self.bridge.ack(self.bridge.pending()["eof"], [record["id"]], "no_reply")
        # Owner replies after the message: active still sends.
        self.bridge.update_config(lambda cfg: cfg["business_chats"][str(ORDINARY)].__setitem__("last_owner_at", 9999999999))
        result = self.bridge.send_record(record["id"], "جواب")
        self.assertTrue(result["message_ids"])

    def test_selected_smart_owner_active_cancels_send(self):
        self.bridge.update_config(lambda cfg: cfg.__setitem__("business_mode", "smart"))
        self.bridge.process_update(business_update(130, ORDINARY, "سلام"))
        record = self.queued("business_private")
        self.bridge.update_config(lambda cfg: cfg["business_chats"][str(ORDINARY)].__setitem__("last_owner_at", 9999999999))
        result = self.bridge.send_record(record["id"], "جواب")
        self.assertEqual(result.get("skipped"), "owner_active")


if __name__ == "__main__":
    unittest.main()
