# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Yarumin
"""Tests for the token-conscious, single-flight Telegram queue watcher."""
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "hooks" / "telegram-bridge-wake.sh"


class WakeHookTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.base = root / "bridge"
        self.state = root / "hook-state"
        (self.base / "state").mkdir(parents=True)
        self.state.mkdir()
        self.runtime = root / "runtime.sh"
        self.runtime.write_text(
            "silent(){ printf 'silent\\t%s\\t%s\\n' \"$1\" \"$2\"; }\n"
            "wake(){ printf 'wake\\t%s\\t%s\\n' \"$1\" \"$2\"; }\n",
            encoding="utf-8",
        )
        self.write_config()
        (self.base / "state" / "cursor.txt").write_text("0")
        (self.base / "state" / "handled.json").write_text("[]")
        (self.base / "state" / "heartbeat.json").write_text(
            json.dumps({"ts": time.time()}))
        (self.base / "state" / "queue.jsonl").write_text("")

    def tearDown(self):
        self.tmp.cleanup()

    def write_config(self, **overrides):
        cfg = {
            "mode": "live",
            "enabled": True,
            "paused": False,
            "groups": {
                "-1001": {"mode": "mention", "title": "G1"},
                "-1002": {"mode": "mention", "title": "G2"},
            },
        }
        cfg.update(overrides)
        (self.base / "config.json").write_text(json.dumps(cfg))

    def write_queue(self, records):
        (self.base / "state" / "queue.jsonl").write_text(
            "".join(json.dumps(record, ensure_ascii=False) + "\n"
                    for record in records),
            encoding="utf-8",
        )

    def env(self, dry=True, **extra):
        env = {
            **os.environ,
            "HATCH_HOOK_RUNTIME": str(self.runtime),
            "HATCH_HOOK_STATE_DIR": str(self.state),
            "HATCH_HOOK_DRY_RUN": "1" if dry else "0",
            "TELEGRAM_BRIDGE_BASE": str(self.base),
        }
        env.update(extra)
        return env

    def run_hook(self, dry=True, **extra):
        result = subprocess.run(
            ["bash", str(SCRIPT)], env=self.env(dry, **extra),
            text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        decision, reason, payload = result.stdout.strip().split("\t", 2)
        return decision, reason, json.loads(payload)

    @staticmethod
    def group_record(uid, chat_id=-1001, text="تست", queued_at=None,
                     **extra):
        record = {
            "id": f"{uid}:{uid}",
            "tier": "group_public",
            "chat_id": chat_id,
            "chat_title": "G",
            "message_id": uid,
            "from_id": 222,
            "from_name": "A",
            "text": text,
            "trigger": "mention",
            "group_mode": "mention",
            "queued_at": queued_at if queued_at is not None
            else time.time() - 2,
        }
        record.update(extra)
        return record

    def test_idle_and_off_are_silent(self):
        self.assertEqual(self.run_hook()[:2], ("silent", "idle"))
        self.write_config(enabled=False)
        self.write_queue([self.group_record(1)])
        self.assertEqual(self.run_hook()[:2], ("silent", "off"))

    def test_urgent_batch_is_compact_and_same_chat_only(self):
        context = [
            {"from_name": "X", "role": "other", "text": f"c{i}",
             "from_id": 1, "message_id": i, "context_kind": "recent"}
            for i in range(6)
        ] + [{
            "from_name": "Y", "role": "other", "text": "relevant",
            "from_id": 2, "message_id": 99, "context_kind": "relevant",
        }]
        self.write_queue([
            self.group_record(
                1, text="تست", context=context,
                business_connection_id="must-not-leak"),
            self.group_record(2, text="ادامه", context=context),
            self.group_record(3, chat_id=-1002, text="گروه دیگر"),
        ])
        decision, _, payload = self.run_hook()
        self.assertEqual(decision, "wake")
        self.assertEqual(payload["pending_count"], 3)
        self.assertEqual(payload["embedded_count"], 2)
        self.assertNotIn("record", payload)  # no duplicated single record
        first, second = payload["records"]
        self.assertEqual([first["text"], second["text"]], ["تست", "ادامه"])
        for record in payload["records"]:
            self.assertNotIn("chat_id", record)
            self.assertNotIn("from_id", record)
            self.assertNotIn("business_connection_id", record)
        self.assertEqual(
            [item["text"] for item in first["context"]],
            ["c2", "c3", "c4", "c5", "relevant"])
        self.assertNotIn("context", second)

    def test_ambient_coalesces_but_does_not_starve(self):
        self.write_config(groups={"-1001": {"mode": "ambient"}})
        fresh = self.group_record(
            1, text="حرف عادی", queued_at=time.time(),
            trigger="ambient", group_mode="ambient",
            ambient_untriggered=True)
        self.write_queue([fresh])
        self.assertEqual(
            self.run_hook()[:2], ("silent", "ambient-coalesce"))

        fresh["queued_at"] = time.time() - 9
        self.write_queue([fresh])
        decision, _, payload = self.run_hook()
        self.assertEqual(decision, "wake")
        self.assertEqual(payload["records"][0]["id"], "1:1")

    def test_active_batch_suppresses_duplicate_then_next_wakes(self):
        self.write_queue([
            self.group_record(1),
            self.group_record(2, chat_id=-1002),
        ])
        (self.state / "active_batch_ids.json").write_text('["1:1"]')
        (self.state / "last_wake").write_text(str(time.time()))
        (self.state / "wake_attempts").write_text("1")
        self.assertEqual(self.run_hook()[:2], ("silent", "handling"))

        (self.base / "state" / "handled.json").write_text('["1:1"]')
        decision, _, payload = self.run_hook()
        self.assertEqual(decision, "wake")
        self.assertEqual(payload["records"][0]["id"], "2:2")

    def test_same_chat_fragment_waits_for_completion_next(self):
        self.write_queue([self.group_record(1), self.group_record(2)])
        (self.state / "active_batch_ids.json").write_text(
            '{"ids": ["1:1"], "tier": "group_public", '
            '"chat_id": "-1001"}')
        (self.state / "last_wake").write_text(str(time.time()))
        (self.state / "wake_attempts").write_text("1")
        (self.base / "state" / "fast_agent_all.json").write_text(
            json.dumps({"ts": time.time() - 20, "state": "handling"}))
        # The already-working agent receives record 2 through --next;
        # do not spawn a duplicate agent for it immediately.
        self.assertEqual(
            self.run_hook()[:2], ("silent", "handling"))

        # Once the active record is handled, the fragment wakes at once.
        (self.base / "state" / "handled.json").write_text('["1:1"]')
        decision, _, payload = self.run_hook()
        self.assertEqual(decision, "wake")
        self.assertEqual(payload["records"][0]["id"], "2:2")

    def test_superseded_wake_retries_after_15_seconds(self):
        self.write_queue([self.group_record(1)])
        (self.state / "active_batch_ids.json").write_text(
            '{"ids": ["1:1"], "tier": "group_public", '
            '"chat_id": "-1001"}')
        (self.state / "last_wake").write_text(str(time.time() - 16))
        (self.state / "wake_attempts").write_text("1")
        decision, _, payload = self.run_hook()
        self.assertEqual(decision, "wake")
        self.assertEqual(payload["records"][0]["id"], "1:1")

    def test_stale_warm_new_owner_record_breaks_retry_backoff(self):
        now = time.time()
        records = [
            {"id": "1:1", "tier": "owner_private", "chat_id": 1001,
             "from_id": 1001, "sender_role": "owner", "text": "first",
             "queued_at": now - 120},
            {"id": "2:2", "tier": "owner_private", "chat_id": 1001,
             "from_id": 1001, "sender_role": "owner", "text": "second",
             "queued_at": now - 2},
        ]
        self.write_queue(records)
        (self.state / "active_batch_ids.json").write_text(
            '{"ids": ["1:1"], "tier": "owner_private", '
            '"chat_id": "1001"}')
        (self.state / "last_wake").write_text(str(now - 5))
        (self.state / "wake_attempts").write_text("3")
        (self.base / "state" / "fast_agent_all.json").write_text(
            json.dumps({"ts": now - 2500, "state": "handling"}))
        decision, _, payload = self.run_hook()
        self.assertEqual(decision, "wake")
        self.assertEqual(
            [record["id"] for record in payload["records"]],
            ["1:1", "2:2"])

    def test_owner_superseded_wake_retries_within_30_seconds(self):
        now = time.time()
        self.write_queue([{
            "id": "1:1", "tier": "owner_private", "chat_id": 1001,
            "from_id": 1001, "sender_role": "owner", "text": "hello",
            "queued_at": now - 120,
        }])
        (self.state / "active_batch_ids.json").write_text(
            '{"ids": ["1:1"], "tier": "owner_private", '
            '"chat_id": "1001"}')
        (self.state / "last_wake").write_text(str(now - 31))
        (self.state / "wake_attempts").write_text("3")
        decision, _, payload = self.run_hook()
        self.assertEqual(decision, "wake")
        self.assertEqual(payload["records"][0]["id"], "1:1")

    def test_fresh_warm_agent_suppresses_hook_fallback(self):
        self.write_queue([self.group_record(1)])
        (self.base / "state" / "fast_agent.json").write_text(
            json.dumps({"ts": time.time(), "state": "waiting"}))
        self.assertEqual(self.run_hook()[:2], ("silent", "fast-agent"))

        # A record waiting over 8s falls back to the hook worker.
        old = self.group_record(1, queued_at=time.time() - 9)
        self.write_queue([old])
        decision, _, payload = self.run_hook()
        self.assertEqual(decision, "wake")
        self.assertEqual(payload["records"][0]["id"], "1:1")

    def test_setup_confirmation_wakes_despite_busy_same_chat(self):
        now = time.time()
        self.write_queue([
            {"id": "older:1", "tier": "owner_private",
             "chat_id": 1001, "from_id": 1001, "text": "older",
             "queued_at": now - 30},
            {"id": "account-setup-confirmation:req1",
             "tier": "owner_private", "chat_id": 1001,
             "from_id": 1001, "sender_role": "owner",
             "trigger": "account_setup_confirmation",
             "confirmation_required": True,
             "text": "ask visibly", "queued_at": now - 1},
        ])
        (self.state / "active_batch_ids.json").write_text(
            '{"ids": ["older:1"], "tier": "owner_private", '
            '"chat_id": "1001"}')
        (self.state / "last_wake").write_text(str(now))
        (self.state / "wake_attempts").write_text("1")
        (self.base / "state" / "fast_agent_all.json").write_text(
            json.dumps({"ts": now, "state": "handling"}))
        decision, _, payload = self.run_hook()
        self.assertEqual(decision, "wake")
        self.assertTrue(payload["confirmation_required"])
        # Not embedded: the agent claims it through next-batch, so a
        # warm/hook race cannot ask the question twice.
        self.assertEqual(payload["embedded_count"], 0)
        self.assertNotIn("records", payload)

    def test_dict_claim_suppresses_until_expiry_then_retries(self):
        now = time.time()
        record = {
            "id": "account-setup-confirmation:req1",
            "tier": "owner_private", "chat_id": 1001,
            "from_id": 1001, "sender_role": "owner",
            "trigger": "account_setup_confirmation",
            "confirmation_required": True,
            "text": "ask visibly", "queued_at": now - 70,
        }
        self.write_queue([record])
        claims_path = self.base / "state" / "record_claims.json"
        claims_path.write_text(json.dumps({
            record["id"]: {
                "expires": now + 60, "token": "abc",
                "claimed_at": now, "kind": "account_setup_confirmation",
            }}))
        self.assertEqual(self.run_hook()[:2], ("silent", "idle"))

        claims_path.write_text(json.dumps({
            record["id"]: {
                "expires": now - 1, "token": "abc",
                "claimed_at": now - 61,
                "kind": "account_setup_confirmation",
            }}))
        decision, _, payload = self.run_hook()
        self.assertEqual(decision, "wake")
        self.assertTrue(payload["confirmation_required"])
        self.assertEqual(payload["embedded_count"], 0)

    def test_long_poll_is_single_flight_and_wakes_subsecond(self):
        env = self.env(dry=False, TELEGRAM_BRIDGE_WAKE_SECONDS="3")
        proc = subprocess.Popen(
            ["bash", str(SCRIPT)], env=env, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            time.sleep(0.25)
            second = subprocess.run(
                ["bash", str(SCRIPT)], env=env, text=True,
                capture_output=True, timeout=5)
            self.assertIn("silent\twatcher-active", second.stdout)

            appended_at = time.time()
            self.write_queue([
                self.group_record(1, queued_at=appended_at)])
            stdout, stderr = proc.communicate(timeout=5)
            elapsed = time.time() - appended_at
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=5)
        self.assertEqual(stderr, "")
        self.assertTrue(stdout.startswith("wake\t"), stdout)
        # 50ms detection + 200ms micro-batch, with generous CI headroom.
        self.assertLess(elapsed, 1.0)

    def write_heartbeat(self, age, pid):
        (self.base / "state" / "heartbeat.json").write_text(
            json.dumps({"ts": time.time() - age, "pid": pid}))

    def test_dead_listener_recovers_immediately_not_after_minutes(self):
        # Fresh heartbeat but the pid is gone: proof the listener died.
        # Dry-run surfaces the watchdog decision as a wake; live mode
        # runs ensure() at once instead of waiting 180s + 300s.
        self.write_heartbeat(age=10, pid=999999)
        decision, reason, _ = self.run_hook()
        self.assertEqual((decision, reason),
                         ("wake", "telegram listener is down"))

    def test_hung_listener_stale_heartbeat_triggers_watchdog(self):
        self.write_heartbeat(age=100, pid=os.getpid())
        decision, reason, _ = self.run_hook()
        self.assertEqual((decision, reason),
                         ("wake", "telegram listener is down"))

    def test_healthy_listener_within_poll_cycle_is_idle(self):
        self.write_heartbeat(age=60, pid=os.getpid())
        self.assertEqual(self.run_hook()[:2], ("silent", "idle"))

    def test_watchdog_throttle_only_breaks_crash_loop(self):
        self.write_heartbeat(age=10, pid=999999)
        (self.state / "last_watchdog").write_text(str(time.time()))
        self.assertEqual(self.run_hook()[:2],
                         ("silent", "watchdog-wait"))
        # After the short anti-loop window, recovery is attempted.
        (self.state / "last_watchdog").write_text(
            str(time.time() - 31))
        decision, reason, _ = self.run_hook()
        self.assertEqual((decision, reason),
                         ("wake", "telegram listener is down"))

    def test_dead_listener_never_revives_off_or_setup(self):
        self.write_heartbeat(age=600, pid=999999)
        self.write_config(enabled=False)
        self.assertEqual(self.run_hook()[:2], ("silent", "off"))
        self.write_config(mode="setup")
        self.assertEqual(self.run_hook()[:2], ("silent", "not-live"))

    def test_crash_loop_backoff_grows_and_caps_ensure_rate(self):
        self.write_heartbeat(age=600, pid=999999)
        (self.state / "watchdog_attempts").write_text("3")
        (self.state / "last_watchdog").write_text(
            str(time.time() - 60))
        # 4th retry waits 240s, not 30s: no ensure storm.
        self.assertEqual(self.run_hook()[:2],
                         ("silent", "watchdog-wait"))

    def test_permanent_failure_wakes_model_once_not_every_cycle(self):
        # Live mode against a base with no bridge module: ensure
        # fails, heartbeat stays stale. First cycle may wake once;
        # the next must stay silent (15-minute wake cap).
        self.write_heartbeat(age=600, pid=999999)
        first = self.run_hook(
            dry=False, TELEGRAM_BRIDGE_WAKE_SECONDS="0.2")
        self.assertEqual(first[:2],
                         ("wake", "telegram listener is down"))
        second = self.run_hook(
            dry=False, TELEGRAM_BRIDGE_WAKE_SECONDS="0.2")
        self.assertEqual(second[0], "silent")
        attempts = int((self.state / "watchdog_attempts").read_text())
        self.assertEqual(attempts, 1)

    def test_missing_heartbeat_in_live_mode_is_down_not_healthy(self):
        (self.base / "state" / "heartbeat.json").unlink()
        decision, reason, _ = self.run_hook()
        self.assertEqual((decision, reason),
                         ("wake", "telegram listener is down"))
        self.write_config(enabled=False)
        self.assertEqual(self.run_hook()[:2], ("silent", "off"))

    def test_future_heartbeat_clock_skew_dead_pid_still_recovers(self):
        self.write_heartbeat(age=-3600, pid=999999)
        decision, reason, _ = self.run_hook()
        self.assertEqual((decision, reason),
                         ("wake", "telegram listener is down"))
        self.write_heartbeat(age=-3600, pid=os.getpid())
        self.assertEqual(self.run_hook()[:2], ("silent", "idle"))

    def test_malformed_heartbeat_and_state_do_not_wake_or_crash(self):
        (self.base / "state" / "heartbeat.json").write_text("{broken")
        (self.state / "watchdog_attempts").write_text("garbage")
        (self.state / "last_watchdog").write_text("garbage")
        decision, reason, _ = self.run_hook()
        self.assertEqual((decision, reason),
                         ("wake", "telegram listener is down"))


if __name__ == "__main__":
    unittest.main()
