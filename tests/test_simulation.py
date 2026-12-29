# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Yarumin
"""Realistic-environment simulation: a fake Telegram with real error shapes."""
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge import Bridge, TelegramError  # noqa: E402

OWNER, ADMIN, STRANGER, GROUP = 111, 222, 333, -1001


class FakeTelegram:
    """Mimics Bot API behaviour incl. parse errors, 429, 403, deleted reply."""

    def __init__(self):
        self.calls = []
        self.sent = []
        self.next_id = 1000
        self.fail_next = {}  # method -> TelegramError (once)
        self.blocked_chats = set()
        self.deleted_messages = set()
        self.lock = threading.Lock()

    def call(self, method, payload=None, timeout=35):
        payload = payload or {}
        with self.lock:
            self.calls.append((method, payload))
            if method in self.fail_next:
                raise self.fail_next.pop(method)
            if method == "getMe":
                return {"id": 999, "username": "muse_test_bot",
                        "can_read_all_group_messages": False,
                        "can_connect_to_business": True}
            if method == "sendMessage":
                if payload.get("chat_id") in self.blocked_chats:
                    raise TelegramError("Forbidden: bot was blocked by the user", code=403)
                text = payload.get("text", "")
                if payload.get("parse_mode") == "HTML" and "<bad" in text:
                    raise TelegramError("Bad Request: can't parse entities", code=400)
                self.next_id += 1
                self.sent.append(payload)
                return {"message_id": self.next_id}
            if method == "getFile":
                return {"file_path": "voice/file_1.ogg"}
            return {"message_id": 1}

    def call_multipart(self, method, fields, file_field, file_path, timeout=120):
        self.calls.append((method, fields))
        self.next_id += 1
        return {"message_id": self.next_id}

    def download(self, telegram_file_path, destination, max_bytes):
        destination.write_bytes(b"fake-media")
        return 10


def msg(uid, user, chat, text=None, chat_type="private", **extra):
    m = {"message_id": uid, "date": 1700000000,
         "from": {"id": user, "first_name": f"U{user}"},
         "chat": {"id": chat, "type": chat_type}}
    if text is not None:
        m["text"] = text
    m.update(extra)
    return {"update_id": uid, "message": m}


class SimulationMixin:
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tg = FakeTelegram()
        self.b = Bridge(Path(self.tmp.name), api=self.tg)
        self.b.set_owner(OWNER, notify=False)
        self.b.update_config(lambda c: c.__setitem__("bot_username", "muse_test_bot"))

    def tearDown(self):
        self.tmp.cleanup()

    def approve_group(self, mode="mention"):
        self.b.update_config(lambda c: c["groups"].__setitem__(
            str(GROUP), {"mode": mode, "title": "دوستان"}))

    def connect_business(self):
        self.b.process_business_connection(
            {"id": "biz1", "user": {"id": OWNER}, "is_enabled": True,
             "rights": {"can_reply": True}})



class Simulation(SimulationMixin, unittest.TestCase):
    # --- everyday flows ---
    def test_owner_conversation_and_reply(self):
        self.assertEqual(self.b.process_update(msg(1, OWNER, OWNER, "سؤال دارم")), "queued_owner")
        rec = self.b.pending(tier="owner_private")["records"][0]
        self.b.send_record(rec["id"], "سلام! چطور می‌تونم کمک کنم؟")
        self.assertEqual(self.tg.sent[-1]["chat_id"], OWNER)
        self.assertEqual(self.b.pending()["records"], [])

    def test_stranger_and_admin(self):
        self.assertEqual(self.b.process_update(msg(2, STRANGER, STRANGER, "hi")), "stranger_dropped")
        self.b.update_config(lambda c: c.__setitem__("admin_user_ids", [ADMIN]))
        self.assertEqual(self.b.process_update(msg(3, ADMIN, ADMIN, "سؤال")), "queued_admin")
        # admin removed -> queued record no longer sendable
        rec = self.b.pending(tier="admin_private")["records"][0]
        self.b.update_config(lambda c: c.__setitem__("admin_user_ids", []))
        with self.assertRaises(ValueError):
            self.b.send_record(rec["id"], "پاسخ")

    def test_group_lifecycle(self):
        # unknown group: default deny + approval prompt to owner
        r = self.b.process_update(msg(4, STRANGER, GROUP, "@muse_test_bot سلام", "supergroup"))
        self.assertEqual(r, "group_default_deny")
        self.assertIn(str(GROUP), self.b.config()["pending_groups"])
        self.approve_group()
        # no mention -> context only; mention -> queued; /ask other bot -> no
        self.assertEqual(self.b.process_update(msg(5, STRANGER, GROUP, "حرف عادی", "supergroup")),
                         "group_context_only")
        self.assertEqual(self.b.process_update(msg(6, STRANGER, GROUP, "/ask@other_bot سؤال", "supergroup")),
                         "group_context_only")
        self.assertEqual(self.b.process_update(msg(7, STRANGER, GROUP, "/ask سؤال؟", "supergroup")),
                         "queued_group")
        # Bare triggers and trivial words queue for Muse; the script must
        # not answer them itself, because they are used to test Muse.
        sent_before = len(self.tg.sent)
        self.assertEqual(self.b.process_update(msg(11, STRANGER, GROUP, "/ask@muse_test_bot", "supergroup")),
                         "queued_group")
        self.assertEqual(self.b.process_update(msg(12, STRANGER, GROUP, "/start@muse_test_bot", "supergroup")),
                         "queued_group")
        self.assertEqual(self.b.process_update(msg(13, STRANGER, GROUP, "/ask تست", "supergroup")),
                         "queued_group")
        self.assertEqual(len(self.tg.sent), sent_before)
        queued_texts = [r["text"] for r in self.b.pending(tier="group_public")["records"]]
        self.assertEqual(queued_texts[-3:], ["", "", "تست"])
        # non-owner cannot set rules
        self.assertEqual(self.b.process_update(msg(8, STRANGER, GROUP, "/setrules x", "supergroup")),
                         "group_owner_command_denied")
        # owner sets rules with @suffix; stored cleanly
        self.b.process_update(msg(9, OWNER, GROUP, "/setrules@muse_test_bot فقط پارسی", "supergroup"))
        self.assertEqual(self.b.config()["groups"][str(GROUP)]["rules"], "فقط پارسی")
        # kicked -> group removed
        self.b.process_update({"update_id": 10, "my_chat_member": {
            "chat": {"id": GROUP, "type": "supergroup"},
            "new_chat_member": {"status": "kicked"}}})
        self.assertNotIn(str(GROUP), self.b.config()["groups"])

    def test_owner_group_instruction_replies_to_other_bot(self):
        self.approve_group(mode="ambient")
        other = msg(40, 444, GROUP, "به مالک میخندم", "supergroup")
        other["message"]["from"]["is_bot"] = True
        self.b.process_update(other)
        self.assertEqual(self.b.process_update(msg(
            41, OWNER, GROUP, "/ask اینو به فحش بگیرش", "supergroup")),
            "queued_group")
        rec = self.b.pending(tier="group_public")["records"][-1]
        self.assertEqual(rec["preferred_reply_to_message_id"], 40)
        self.b.send_record(rec["id"], "جواب")
        self.assertEqual(
            self.tg.sent[-1]["reply_parameters"]["message_id"], 40)
        self.assertEqual(self.b.process_update(msg(
            42, OWNER, GROUP, "روی من رپلای نزن رو ربات رپلای کن",
            "supergroup")), "queued_group")

    def test_business_draft_then_auto(self):
        self.b.update_config(lambda c: c.__setitem__("business_delivery", "draft"))
        self.connect_business()
        upd = {"update_id": 20, "business_message": {
            "message_id": 20, "date": 1, "text": "قیمت چنده؟",
            "business_connection_id": "biz1",
            "from": {"id": STRANGER, "first_name": "C"},
            "chat": {"id": STRANGER, "type": "private"}}}
        self.assertEqual(self.b.process_update(upd), "queued_business")
        rec = self.b.pending(tier="business_private")["records"][0]
        with self.assertRaises(ValueError):  # draft: no direct send
            self.b.send_record(rec["id"], "پاسخ")
        self.b.update_config(lambda c: c.__setitem__("business_delivery", "direct"))
        # Even a trivial incoming selected-chat message in auto mode queues
        # for Muse; auto means Muse may send directly, not that the script
        # may invent a canned greeting.
        upd2 = {"update_id": 22, "business_message": {
            "message_id": 22, "date": 1, "text": "سلام",
            "business_connection_id": "biz1",
            "from": {"id": STRANGER, "first_name": "C"},
            "chat": {"id": STRANGER, "type": "private"}}}
        sent_before = len(self.tg.sent)
        self.assertEqual(self.b.process_update(upd2), "queued_business")
        self.assertEqual(len(self.tg.sent), sent_before)
        self.b.send_record(rec["id"], "پاسخ")
        self.assertEqual(self.tg.sent[-1]["business_connection_id"], "biz1")
        # disconnect -> old records unsendable
        self.b.process_business_connection(
            {"id": "biz1", "user": {"id": OWNER}, "is_enabled": False, "rights": {}})
        upd["update_id"] = 21
        upd["business_message"]["message_id"] = 21
        self.assertEqual(self.b.process_update(upd), "business_unverified")

    def test_business_file_needs_owner_button_approval(self):
        self.connect_business()
        self.b.update_config(lambda c: c.__setitem__("business_delivery", "direct"))
        upd = {"update_id": 30, "business_message": {
            "message_id": 30, "date": 1, "text": "فایل رو بفرست",
            "business_connection_id": "biz1",
            "from": {"id": STRANGER, "first_name": "C"},
            "chat": {"id": STRANGER, "type": "private"}}}
        self.b.process_update(upd)
        rec = self.b.pending(tier="business_private")["records"][0]
        target = Path.home() / "workspace" / ".bridge-file-approval-test.txt"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("hello")
        try:
            result = self.b.send_record(rec["id"], file_path=target)
            self.assertEqual(result["status"], "pending_owner_file_approval")
            self.assertFalse(any(m != "sendMessage" for m, _ in self.tg.calls))
            prompt = self.tg.sent[-1]
            self.assertEqual(prompt["chat_id"], OWNER)
            button = prompt["reply_markup"]["inline_keyboard"][0][0]
            self.assertTrue(button["callback_data"].startswith("file:"))
            notice = self.b.decide_file_request(result["approval_id"], "approve")
            self.assertIn("ارسال شد", notice)
            method, fields = self.tg.calls[-1]
            self.assertEqual(method, "sendDocument")
            self.assertEqual(fields["business_connection_id"], "biz1")
        finally:
            target.unlink(missing_ok=True)

    def test_album_and_voice_and_forward(self):
        self.approve_group("ambient")
        for i in range(3):
            self.b.process_update(msg(30 + i, STRANGER, GROUP, None, "supergroup",
                                      media_group_id="alb1",
                                      photo=[{"file_id": f"p{i}", "file_size": 10}]))
        recs = self.b.pending(tier="group_public")["records"]
        self.assertEqual(len(recs), 1)  # ambient album is one event
        self.assertTrue(all(r["media_group_id"] == "alb1" for r in recs))
        self.b.process_update(msg(40, OWNER, OWNER, None,
                                  voice={"file_id": "v1", "file_size": 100, "duration": 5}))
        rec = self.b.pending(tier="owner_private")["records"][0]
        out = self.b.download_record_media(rec["id"])
        self.assertTrue(Path(out["path"]).exists())
        # Prefetch + cache: a second download of the same record must be
        # a cache hit, not another Telegram download.
        again = self.b.download_record_media(rec["id"])
        self.assertTrue(again["cached"])
        self.assertEqual(again["path"], out["path"])

    # --- failure shapes ---
    def test_html_parse_error_falls_back_plain(self):
        self.b.process_update(msg(50, OWNER, OWNER, "سؤال"))
        rec = self.b.pending()["records"][0]
        self.b.send_record(rec["id"], "<b>پاسخ</b> <bad")
        self.assertNotIn("<b>", self.tg.sent[-1]["text"])
        self.assertNotIn("parse_mode", self.tg.sent[-1])

    def test_429_does_not_duplicate(self):
        self.b.process_update(msg(51, OWNER, OWNER, "سؤال"))
        rec = self.b.pending()["records"][0]
        self.tg.fail_next["sendMessage"] = TelegramError(
            "Too Many Requests", code=429, retry_after=5)
        with self.assertRaises(TelegramError):
            self.b.send_record(rec["id"], "<b>پاسخ</b>")
        sends = [c for c in self.tg.calls if c[0] == "sendMessage"]
        self.assertEqual(len(sends), 1)  # no plain-text retry on 429

    def test_long_reply_chunks(self):
        self.b.process_update(msg(52, OWNER, OWNER, "طولانی"))
        rec = self.b.pending()["records"][0]
        self.b.send_record(rec["id"], "جمله. " * 1500)
        chunks = [s for s in self.tg.sent if s["chat_id"] == OWNER]
        self.assertGreaterEqual(len(chunks), 2)
        self.assertTrue(all(len(c["text"]) <= 4096 for c in chunks))

    def test_concurrent_sends_one_wins(self):
        self.b.process_update(msg(53, OWNER, OWNER, "سؤال"))
        rec = self.b.pending()["records"][0]
        results = []

        def attempt():
            try:
                self.b.send_record(rec["id"], "پاسخ")
                results.append("sent")
            except ValueError:
                results.append("refused")

        threads = [threading.Thread(target=attempt) for _ in range(4)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(results.count("sent"), 1)

    def test_partial_queue_line_not_lost(self):
        self.b.process_update(msg(54, OWNER, OWNER, "اول"))
        snap = self.b.pending()
        with self.b.queue_path().open("a", encoding="utf-8") as fh:
            fh.write('{"id": "x:1", "tier": "owner_private", "text": "نیمه')
        snap2 = self.b.pending()
        self.assertEqual(snap2["eof"], snap["eof"])  # partial line excluded
        with self.b.queue_path().open("a", encoding="utf-8") as fh:
            fh.write('", "chat_id": 111}\n')
        texts = [r.get("text") for r in self.b.pending()["records"]]
        self.assertIn("نیمه", texts)

    def test_off_pause_and_callback_in_group(self):
        self.b.process_update(msg(60, OWNER, OWNER, "/pause"))
        self.approve_group("ambient")
        self.assertEqual(self.b.process_update(msg(61, STRANGER, GROUP, "سلام", "supergroup")),
                         "paused")
        self.b.process_update(msg(62, OWNER, OWNER, "/resume"))
        # panel button tapped in a group must do nothing
        self.b.process_callback({"id": "cb1", "from": {"id": OWNER}, "data": "ctl:off",
                                 "message": {"message_id": 1,
                                             "chat": {"id": GROUP, "type": "supergroup"}}})
        self.assertTrue(self.b.config()["enabled"])
        # same callback twice in private: second ignored
        cb = {"id": "cb2", "from": {"id": OWNER}, "data": "ctl:pause",
              "message": {"message_id": 2, "chat": {"id": OWNER, "type": "private"}}}
        self.b.process_callback(cb)
        self.b.update_config(lambda c: c.__setitem__("paused", False))
        self.b.process_callback(cb)
        self.assertFalse(self.b.config()["paused"])

    def test_burst_rate_limit_and_context_isolation(self):
        self.approve_group("ambient")
        results = [self.b.process_update(msg(100 + i, STRANGER, GROUP, f"m{i}", "supergroup"))
                   for i in range(15)]
        self.assertIn("rate_limited", results)
        # admin private context must not leak into business record
        self.connect_business()
        self.b.update_config(lambda c: c.__setitem__("admin_user_ids", [ADMIN]))
        self.b.process_update(msg(200, ADMIN, ADMIN, "راز ادمین"))
        upd = {"update_id": 201, "business_message": {
            "message_id": 201, "date": 1, "text": "سلام",
            "business_connection_id": "biz1",
            "from": {"id": ADMIN, "first_name": "A"},
            "chat": {"id": ADMIN, "type": "private"}}}
        self.b.process_update(upd)
        rec = self.b.pending(tier="business_private")["records"][0]
        ctx_text = json.dumps(rec.get("context") or [], ensure_ascii=False)
        self.assertNotIn("راز ادمین", ctx_text)


class SimulationRound2(SimulationMixin, unittest.TestCase):
    def test_old_approval_button_cannot_reenable(self):
        self.b.process_update(msg(300, STRANGER, GROUP, "hi", "supergroup"))
        cb = {"id": "g1", "from": {"id": OWNER}, "data": f"grp:{GROUP}:on",
              "message": {"message_id": 1, "chat": {"id": OWNER, "type": "private"}}}
        self.b.process_callback(cb)
        self.b.update_config(lambda c: c["groups"].__setitem__(
            str(GROUP), {"mode": "off", "title": "x"}))
        cb2 = dict(cb, id="g2")
        self.b.process_callback(cb2)
        self.assertEqual(self.b.config()["groups"][str(GROUP)]["mode"], "off")

    def test_owner_burst_not_dropped(self):
        results = [self.b.process_update(msg(400 + i, OWNER, OWNER, f"m{i}"))
                   for i in range(70)]
        self.assertEqual(results.count("queued_owner"), 70)


if __name__ == "__main__":
    unittest.main()
