# SPDX-License-Identifier: Apache-2.0
"""Owner task-status tests: synthetic data, fake API, no real sends."""
import io
import json
import os
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import bridge as bridge_mod
from bridge import Bridge


class FakeAPI:
    def __init__(self):
        self.calls = []
        self.next_id = 500

    def call(self, method, payload=None, **kwargs):
        self.calls.append((method, payload or {}))
        if method == "sendMessage":
            self.next_id += 1
            return {"message_id": self.next_id}
        return {}

    def methods(self):
        return [m for m, _ in self.calls]


class TaskStatusTests(unittest.TestCase):
    def make_bridge(self, tmp):
        bridge = Bridge(Path(tmp), api=FakeAPI())
        bridge.update_config(lambda cfg: cfg.update({
            "owner_user_id": 1001, "admin_user_ids": [2002],
            "enabled": True, "ui_language": "en",
        }))
        return bridge

    def test_start_update_stop_one_message_no_duplicate(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp)
            started = bridge.task_status_start(
                "implementing <b>broker</b>", owner_app=True)
            self.assertEqual(started["status"], "active")
            self.assertFalse(started["duplicate_suppressed"])
            self.assertFalse(started["refresher_started"])  # fake API
            send = bridge.api.calls[0][1]
            self.assertEqual(send["chat_id"], 1001)
            self.assertIn("&lt;b&gt;broker&lt;/b&gt;", send["text"])
            self.assertLessEqual(started["expires_at"] - time.time(), 1800)

            again = bridge.task_status_start("still working", owner_app=True)
            self.assertTrue(again["duplicate_suppressed"])
            self.assertEqual(again["task_id"], started["task_id"])
            self.assertEqual(again["message_id"], started["message_id"])
            self.assertEqual(bridge.api.methods().count("sendMessage"), 1)
            self.assertIn("editMessageText", bridge.api.methods())

            updated = bridge.task_status_update("tests running", owner_app=True)
            self.assertEqual(updated["message_id"], started["message_id"])
            self.assertEqual(bridge.api.methods().count("sendMessage"), 1)

            stopped = bridge.task_status_stop("all done", owner_app=True)
            self.assertEqual(stopped["status"], "stopped")
            last_edit = [p for m, p in bridge.api.calls
                         if m == "editMessageText"][-1]
            self.assertIn("Done", last_edit["text"])
            self.assertIn("all done", last_edit["text"])
            state = json.loads(
                (bridge.state / "task_status.json").read_text(encoding="utf-8"))
            self.assertEqual(state["status"], "stopped")
            self.assertIsNone(state["refresher_pid"])
            # Idempotent stop; update after stop is refused.
            self.assertEqual(
                bridge.task_status_stop(owner_app=True)["status"],
                "already_stopped")
            with self.assertRaises(ValueError):
                bridge.task_status_update("late", owner_app=True)

    def test_auth_exact_owner_only_and_bounds(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp)
            bridge.queue_record({
                "id": "admin-req", "tier": "admin_private", "chat_id": 2002,
                "chat_type": "private", "from_id": 2002,
                "from_name": "Synthetic", "sender_role": "admin",
                "sender_is_bot": False, "text": "x", "queued_at": 1,
                "date": 1})
            with self.assertRaises(ValueError):  # neither route
                bridge.task_status_start("x")
            with self.assertRaises(ValueError):  # admin record
                bridge.task_status_start("x", record_id="admin-req")
            with self.assertRaises(ValueError):  # admin + owner-app flag
                bridge.task_status_start(
                    "x", record_id="admin-req", owner_app=True)
            with self.assertRaises(ValueError):
                bridge.task_status_start("", owner_app=True)
            with self.assertRaises(ValueError):
                bridge.task_status_start("x" * 1001, owner_app=True)
            with self.assertRaises(ValueError):
                bridge.task_status_start("x", owner_app=True, ttl_minutes=31)
            with self.assertRaises(ValueError):
                bridge.task_status_start("x", owner_app=True, ttl_minutes=0)
            self.assertNotIn("sendMessage", bridge.api.methods())
            self.assertNotIn("editMessageText", bridge.api.methods())

    def test_refresher_typing_until_stop_and_expiry(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp)
            started = bridge.task_status_start("long task", owner_app=True)
            sleeps = []
            result = bridge.task_status_refresher(
                started["task_id"], 1, max_iterations=2,
                sleep_fn=sleeps.append)
            self.assertEqual(result["typing_iterations"], 2)
            typing = [p for m, p in bridge.api.calls
                      if m == "sendChatAction"]
            self.assertEqual(len(typing), 2)
            self.assertTrue(all(p == {"chat_id": 1001, "action": "typing"}
                                for p in typing))
            self.assertAlmostEqual(sum(sleeps), 8.0)  # 4s cadence x2
            # After stop the refresher exits without typing.
            bridge.task_status_stop("done", owner_app=True)
            bridge.api.calls.clear()
            result = bridge.task_status_refresher(
                started["task_id"], 1, sleep_fn=lambda s: None)
            self.assertEqual(result["typing_iterations"], 0)
            self.assertEqual(bridge.api.calls, [])

            # Expiry: refresher marks expired and edits the message.
            started = bridge.task_status_start("another", owner_app=True)
            state = bridge._load_task_status()
            state["expires_at"] = time.time() - 1
            bridge._save_task_status(state)
            bridge.api.calls.clear()
            result = bridge.task_status_refresher(
                started["task_id"], state["generation"],
                sleep_fn=lambda s: None)
            self.assertEqual(result["reason"], "expired")
            self.assertEqual(bridge._load_task_status()["status"], "expired")
            edits = [p for m, p in bridge.api.calls if m == "editMessageText"]
            self.assertIn("expired", edits[-1]["text"].lower())
            self.assertNotIn("sendChatAction", bridge.api.methods())

            # Stale progress with nobody processing expires instead of
            # refreshing typing until the long TTL.
            started = bridge.task_status_start("stale", owner_app=True)
            state = bridge._load_task_status()
            state["updated_at"] = time.time() - 181
            bridge._save_task_status(state)
            bridge.api.calls.clear()
            result = bridge.task_status_refresher(
                started["task_id"], state["generation"],
                sleep_fn=lambda s: None)
            self.assertEqual(result["reason"], "expired")
            self.assertEqual(result["typing_iterations"], 0)
            self.assertNotIn("sendChatAction", bridge.api.methods())

    def test_spawn_refresher_no_duplicate(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp)
            bridge._real_api = True
            state = {"task_id": "abc123", "generation": 1,
                     "refresher_pid": None}
            bridge._save_task_status(state)
            fake_proc = type("P", (), {"pid": 424242})()
            with patch("subprocess.Popen", return_value=fake_proc) as popen:
                self.assertTrue(bridge._spawn_task_status_refresher(state))
                self.assertEqual(state["refresher_pid"], 424242)
                args = popen.call_args[0][0]
                self.assertIn("task-status-refresher", args)
                self.assertIn("abc123", args)
                with patch.object(bridge, "_task_refresher_alive",
                                  return_value=True):
                    self.assertTrue(
                        bridge._spawn_task_status_refresher(state))
                self.assertEqual(popen.call_count, 1)  # no duplicate

    def test_cli_owner_app_route(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp)  # writes config with owner
            out = io.StringIO()
            with patch.object(bridge_mod, "TelegramAPI", FakeAPI), \
                    patch.object(Bridge, "_spawn_task_status_refresher",
                                 return_value=True), \
                    patch.dict(os.environ, {"TELEGRAM_BRIDGE_ROOT": tmp}), \
                    redirect_stdout(out):
                rc = bridge_mod.main(
                    ["task-status", "start", "--owner-app",
                     "--text", "cli task"])
            self.assertEqual(rc, 0)
            payload = json.loads(out.getvalue())
            self.assertEqual(payload["status"], "active")
            out = io.StringIO()
            with patch.object(bridge_mod, "TelegramAPI", FakeAPI), \
                    patch.dict(os.environ, {"TELEGRAM_BRIDGE_ROOT": tmp}), \
                    redirect_stdout(out):
                rc = bridge_mod.main(
                    ["task-status", "stop", "--owner-app",
                     "--text", "cli done"])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out.getvalue())["status"], "stopped")
            # Without --owner-app/--record-id the CLI refuses.
            out = io.StringIO()
            with patch.object(bridge_mod, "TelegramAPI", FakeAPI), \
                    patch.dict(os.environ, {"TELEGRAM_BRIDGE_ROOT": tmp}), \
                    redirect_stdout(out):
                rc = bridge_mod.main(
                    ["task-status", "start", "--text", "nope"])
            self.assertEqual(rc, 1)
            self.assertFalse(json.loads(out.getvalue())["ok"])


if __name__ == "__main__":
    unittest.main()


class TaskStatusAdoptAndChecklistTests(unittest.TestCase):
    make_bridge = TaskStatusTests.make_bridge
    def test_adopt_existing_message_no_new_send(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp)
            started = bridge.task_status_start(
                "broker + task-status", owner_app=True, message_id=5071,
                steps=["done:broker actions", "doing:tests", "todo:restart"])
            self.assertTrue(started["adopted"])
            self.assertEqual(started["message_id"], 5071)
            self.assertNotIn("sendMessage", bridge.api.methods())
            edit = [p for m,p in bridge.api.calls if m=="editMessageText"][-1]
            self.assertEqual(edit["message_id"], 5071)
            self.assertEqual(edit["chat_id"], 1001)
            self.assertIn("✅ broker actions", edit["text"])
            self.assertIn("🔄 tests", edit["text"])
            self.assertNotIn("Elapsed:", edit["text"])  # not while running
            self.assertIn("⬜ restart", edit["text"])
            # Update keeps checklist when no steps given, edits same msg.
            bridge.task_status_update("tests passing", owner_app=True,
                                      message_id=5071)
            edit = [p for m,p in bridge.api.calls if m=="editMessageText"][-1]
            self.assertEqual(edit["message_id"], 5071)
            self.assertIn("🔄 tests", edit["text"])
            self.assertNotIn("Elapsed:", edit["text"])  # stage edit
            # Mismatched message-id is refused, not silently switched.
            with self.assertRaises(ValueError):
                bridge.task_status_update("x", owner_app=True, message_id=9999)
            stopped = bridge.task_status_stop(
                "completed", owner_app=True,
                steps=["done:broker actions", "done:tests", "done:restart"])
            self.assertEqual(stopped["status"], "stopped")
            edit = [p for m,p in bridge.api.calls if m=="editMessageText"][-1]
            self.assertEqual(edit["message_id"], 5071)
            self.assertIn("✅ restart", edit["text"])
            self.assertIn("Elapsed:", edit["text"])  # final only
            self.assertNotIn("sendMessage", bridge.api.methods())

    def test_update_adopts_when_none_active_and_failed_final(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp)
            started = bridge.task_status_update(
                "adopted via update", owner_app=True, message_id=5071)
            self.assertTrue(started["adopted"])
            self.assertEqual(started["message_id"], 5071)
            stopped = bridge.task_status_stop(
                "tests failed", owner_app=True, failed=True)
            self.assertEqual(stopped["status"], "failed")
            self.assertIn("Failed", [p for m,p in bridge.api.calls if m=="editMessageText"][-1]["text"])

    def test_step_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp)
            for steps in (["done:"], ["x" * 201], ["todo:a"] * 13):
                with self.assertRaises(ValueError):
                    bridge.task_status_start("x", owner_app=True, steps=steps)
            with self.assertRaises(ValueError):
                bridge.task_status_start("x", owner_app=True, message_id=0)
            self.assertEqual(bridge.api.calls, [])


class ProgressPatternScopeTests(unittest.TestCase):
    def test_progress_pattern_generalized_beyond_stored_account(self):
        root = Path(__file__).resolve().parent.parent
        protocol = (root / "AGENT_PROTOCOL.md").read_text(encoding="utf-8")
        for phrase in ("multi-step or heavy owner task", "research",
                       "file creation", "media download/processing",
                       "Ordinary chat and small instant requests",
                       "never get a progress"):
            self.assertIn(phrase, protocol)
        for name in ("README.md", "GUIDE.md"):
            text = (root / name).read_text(encoding="utf-8")
            self.assertIn("rdinary chat and small instant requests", text)
        for name in ("README-fa.md", "GUIDE-fa.md"):
            text = (root / name).read_text(encoding="utf-8")
            self.assertIn("چت عادی", text)
            self.assertIn("پیام پیشرفت ندارد", text)


class TaskStatusPinTests(unittest.TestCase):
    make_bridge = TaskStatusTests.make_bridge
    def test_pin_silent_and_unpin_on_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp)
            started = bridge.task_status_start("long", owner_app=True)
            self.assertTrue(started["pinned"])
            pin = [p for m,p in bridge.api.calls if m=="pinChatMessage"]
            self.assertEqual(len(pin), 1)
            self.assertTrue(pin[0]["disable_notification"])
            bridge.task_status_start("still", owner_app=True)
            self.assertEqual(bridge.api.methods().count("pinChatMessage"), 1)
            stopped = bridge.task_status_stop("done", owner_app=True)
            self.assertFalse(stopped["pinned"])
            self.assertEqual(bridge.api.methods().count("unpinChatMessage"), 1)
    def test_no_pin_permission_continues_silently(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp)
            orig = bridge.api.call
            def call(method, payload=None, **kw):
                if method in ("pinChatMessage", "unpinChatMessage"):
                    raise RuntimeError("no rights")
                return orig(method, payload, **kw)
            bridge.api.call = call
            started = bridge.task_status_start("long", owner_app=True)
            self.assertEqual(started["status"], "active")
            self.assertFalse(started["pinned"])
            self.assertEqual(bridge.task_status_stop("done", owner_app=True)["status"], "stopped")

class BatchProgressTickTests(unittest.TestCase):
    make_bridge = TaskStatusTests.make_bridge
    def test_batch_ticks_extra_step_then_final_elapsed_unpin(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge=self.make_bridge(tmp)
            bridge.task_status_start("task",owner_app=True,steps=["todo:info","todo:videos","todo:send result"])
            bridge._progress_account_batch("batch1",["r1","r2"],action="pending")
            bridge._progress_account_batch("batch1",["r1","r2"],[{"request_id":"r1","status":"executed"},{"request_id":"r2","status":"executed"}])
            edit=[p for m,p in bridge.api.calls if m=="editMessageText"][-1]
            self.assertIn("✅ info",edit["text"]); self.assertIn("✅ videos",edit["text"])
            self.assertIn("🔄 send result",edit["text"]); self.assertNotIn("Elapsed:",edit["text"])
            self.assertEqual(bridge._load_task_status()["status"],"active")
            bridge.task_status_stop("done",owner_app=True,steps=["done:info","done:videos","done:send result"])
            edit=[p for m,p in bridge.api.calls if m=="editMessageText"][-1]
            self.assertIn("Elapsed:",edit["text"]); self.assertIn("unpinChatMessage",bridge.api.methods())
    def test_batch_final_without_extra_and_rate_limited_not_ticked(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge=self.make_bridge(tmp)
            bridge.task_status_start("task",owner_app=True,steps=["todo:one","todo:two"])
            bridge._progress_account_batch("b",["r1","r2"],[{"request_id":"r1","status":"executed"},{"request_id":"r2","status":"rate_limited"}])
            edit=[p for m,p in bridge.api.calls if m=="editMessageText"][-1]
            self.assertIn("✅ one",edit["text"]); self.assertIn("🔄 two",edit["text"])
            bridge._progress_account_batch("b",["r1","r2"],[{"request_id":"r1","status":"executed"},{"request_id":"r2","status":"executed"}])
            self.assertEqual(bridge._load_task_status()["status"],"stopped")
            edit=[p for m,p in bridge.api.calls if m=="editMessageText"][-1]
            self.assertIn("✅ two",edit["text"]); self.assertIn("Elapsed:",edit["text"])
