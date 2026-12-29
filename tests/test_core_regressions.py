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
from bridge import Bridge, VERSION  # noqa: E402
from test_bridge import FakeAPI, private_update  # noqa: E402


def group_update(update_id, user_id, text, chat_id=-1001, **extra):
    message = {
        "message_id": update_id, "date": 1, "text": text,
        "from": {"id": user_id, "first_name": "User"},
        "chat": {"id": chat_id, "type": "supergroup", "title": "Group"},
    }
    message.update(extra)
    return {"update_id": update_id, "message": message}


def business_update(update_id, user_id, text, **extra):
    message = {
        "message_id": update_id, "date": int(time.time()), "text": text,
        "business_connection_id": "biz1",
        "from": {"id": user_id, "first_name": "Customer"},
        "chat": {"id": user_id, "type": "private"},
    }
    message.update(extra)
    return {"update_id": update_id, "business_message": message}


class CoreRegressionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.api = FakeAPI()
        self.bridge = Bridge(Path(self.tmp.name), api=self.api)
        self.bridge.set_owner(111, notify=False)
        self.bridge.update_config(lambda c: c.update(
            {"bot_id": 999, "bot_username": "muse_test_bot"}))

    def tearDown(self):
        self.tmp.cleanup()

    def callback(self, data, cb_id="cb1", chat_id=111, chat_type="private",
                 user_id=111):
        self.bridge.process_callback({
            "id": cb_id, "from": {"id": user_id}, "data": data,
            "message": {"message_id": 77,
                        "chat": {"id": chat_id, "type": chat_type}}})

    def connect_business(self, mode="draft", can_reply=True):
        self.bridge.process_business_connection(
            {"id": "biz1", "user": {"id": 111}, "is_enabled": True,
             "rights": {"can_reply": can_reply}})
        if mode == "draft":
            self.bridge.update_config(lambda c: (c.__setitem__("business_mode", "smart"), c.__setitem__("business_delivery", "draft")))
        else:
            self.bridge.update_config(lambda c: c.__setitem__("business_mode", mode))

    def approve_group(self, mode="mention"):
        self.bridge.update_config(lambda c: c["groups"].__setitem__(
            "-1001", {"mode": mode, "title": "Group"}))

    def test_version_and_health_status(self):
        self.assertEqual(VERSION, "1.1.0")
        self.approve_group("ambient")
        status = self.bridge.status()
        self.assertEqual(status["version"], "1.1.0")
        self.assertIn("pending_drafts", status)
        self.assertIn("warm_agent_age_seconds", status)
        text = self.bridge.status_text()
        self.assertIn("NodBird", text)
        self.assertIn("حریم خصوصی گروه روشن است", text)
        self.assertNotIn("Muse Agent", text)

    def test_unknown_callback_never_edits_panel(self):
        self.callback("hermes:do-something", "cb-unknown")
        methods = [m for m, _ in self.api.calls]
        self.assertIn("answerCallbackQuery", methods)
        self.assertNotIn("editMessageText", methods)
        # Group callbacks get answered (spinner stops), never acted on.
        self.api.calls.clear()
        self.callback("ctl:off:confirm", "cb-group",
                      chat_id=-1001, chat_type="supergroup")
        self.assertIn("answerCallbackQuery", [m for m, _ in self.api.calls])
        self.assertTrue(self.bridge.config()["enabled"])

    def test_sensitive_actions_need_second_confirmation(self):
        self.bridge.update_config(lambda c: c.__setitem__("business_mode", "silent"))
        self.bridge.process_update(private_update(2, 111, "/mode auto"))
        self.assertEqual(self.bridge.config()["business_mode"], "silent")
        self.callback("ctl:mode:auto:cancel", "cb-mode-cancel")
        self.assertEqual(self.bridge.config()["business_mode"], "silent")
        self.bridge.process_update(private_update(3, 111, "/mode auto confirm"))
        self.assertEqual(self.bridge.config()["business_mode"], "smart")
        self.bridge.add_context(111, {"from_name": "Owner", "role": "owner",
                                      "text": "راز", "message_id": 1})
        self.bridge.process_update(private_update(4, 111, "/clearcontext all"))
        self.assertTrue(self.bridge.context_for(111))
        self.callback("ctxclearall:cancel", "cb-clear-cancel")
        self.assertTrue(self.bridge.context_for(111))
        self.bridge.process_update(
            private_update(5, 111, "/clearcontext all confirm"))
        self.assertFalse(self.bridge.context_for(111))

    def test_admin_add_shows_identity_before_confirm(self):
        self.api.responses["getChat"] = {
            "id": 222, "first_name": "Example User", "username": "example_test"}
        self.bridge.process_update(private_update(2, 111, "/addadmin 222"))
        self.assertEqual(self.bridge.config()["admin_user_ids"], [])
        sent = [p["text"] for m, p in self.api.calls if m == "sendMessage"]
        self.assertTrue(any("Example User (@example_test)" in text for text in sent))
        self.callback("adminadd:222:cancel", "cb-admin-cancel")
        self.assertEqual(self.bridge.config()["admin_user_ids"], [])
        self.bridge.process_update(private_update(3, 111, "/addadmin 222"))
        confirm_data = [b["callback_data"]
                        for m, pl in self.api.calls if m == "sendMessage"
                        for row in (pl.get("reply_markup") or {}).get(
                            "inline_keyboard", [])
                        for b in row
                        if b["callback_data"].startswith(
                            "adminadd:222:confirm:")][-1]
        self.callback(confirm_data, "cb-admin-confirm")
        self.assertEqual(self.bridge.config()["admin_user_ids"], [222])

    def test_service_and_empty_messages_do_not_wake_model(self):
        self.approve_group("ambient")
        pinned = group_update(10, 222, "", pinned_message={"message_id": 1})
        pinned["message"].pop("text")
        self.assertEqual(self.bridge.process_update(pinned),
                         "group_service_context_only")
        joined = group_update(11, 222, "",
                              new_chat_members=[{"id": 333}])
        joined["message"].pop("text")
        self.assertEqual(self.bridge.process_update(joined),
                         "group_service_context_only")
        owner_service = private_update(12, 111, "")
        owner_service["message"].pop("text")
        owner_service["message"]["pinned_message"] = {"message_id": 2}
        self.assertEqual(self.bridge.process_update(owner_service),
                         "owner_service_context_only")
        self.assertEqual(self.bridge.pending()["records"], [])

    def test_utf16_entities_and_native_metadata(self):
        self.assertEqual(Bridge._utf16_slice("😀😀 @bot سلام", 5, 4), "@bot")
        self.approve_group()
        update = group_update(
            20, 222, "😀 @muse_test_bot این نقل‌قول را ببین",
            entities=[{"type": "mention", "offset": 3, "length": 14}],
            quote={"text": "بخش دقیق", "position": 0, "is_manual": True},
            forward_origin={
                "type": "channel", "date": 1, "message_id": 9,
                "chat": {"id": -2002, "type": "channel", "title": "کانال"},
                "author_signature": "نویسنده"},
            sender_chat={"id": -1001, "type": "supergroup", "title": "Group"},
            via_bot={"id": 555, "first_name": "Inline", "username": "inline_bot"})
        self.assertEqual(self.bridge.process_update(update), "queued_group")
        record = self.bridge.pending()["records"][0]
        self.assertEqual(record["entities"][0]["text"], "@muse_test_bot")
        self.assertEqual(record["quote"]["text"], "بخش دقیق")
        self.assertEqual(record["forward_origin"]["chat_title"], "کانال")
        self.assertEqual(record["via_bot"]["name"], "Inline (@inline_bot)")

    def test_sticker_poll_and_placeholder_context(self):
        self.bridge.process_update(private_update(2, 111, "سلام"))
        sticker = private_update(3, 111, "")
        sticker["message"].pop("text")
        sticker["message"]["sticker"] = {
            "file_id": "stk1", "emoji": "🔥", "set_name": "pack",
            "is_animated": True, "width": 512, "height": 512}
        self.assertEqual(self.bridge.process_update(sticker), "queued_owner")
        record = self.bridge.pending()["records"][-1]
        self.assertEqual(record["media"]["emoji"], "🔥")
        self.assertIn("[استیکر", record["text"])
        context_texts = [e["text"] for e in self.bridge.context_for(111)]
        self.assertTrue(any("[استیکر" in text for text in context_texts))

    def test_forum_topic_context_rules_and_mode_are_separate(self):
        self.approve_group("mention")
        self.bridge.process_update(group_update(
            10, 222, "پیام تاپیک اول", message_thread_id=10,
            is_topic_message=True))
        self.bridge.process_update(group_update(
            11, 222, "پیام تاپیک دوم", message_thread_id=20,
            is_topic_message=True))
        first = self.bridge.context_for(-1001, surface="group_public",
                                        thread_id=10)
        second = self.bridge.context_for(-1001, surface="group_public",
                                         thread_id=20)
        self.assertEqual([e["text"] for e in first], ["پیام تاپیک اول"])
        self.assertEqual([e["text"] for e in second], ["پیام تاپیک دوم"])
        self.bridge.process_update(group_update(
            12, 111, "/setrules فقط درباره فوتبال", message_thread_id=10))
        self.bridge.process_update(group_update(
            13, 222, "@muse_test_bot سؤال", message_thread_id=10))
        self.bridge.process_update(group_update(
            14, 222, "@muse_test_bot سؤال دیگر", message_thread_id=20))
        records = self.bridge.pending()["records"]
        self.assertEqual(records[0]["group_rules"], "فقط درباره فوتبال")
        self.assertNotIn("group_rules", records[1])
        self.assertNotIn("پیام تاپیک دوم",
                         [e["text"] for e in records[0].get("context", [])])

    def test_chained_replies_append_ids_and_validate_target(self):
        self.bridge.process_update(private_update(2, 111, "سه پیام پشت سر هم بفرست"))
        record = self.bridge.pending()["records"][0]
        first = self.bridge.send_record(record["id"], "پیام اول")
        second = self.bridge.send_record(
            record["id"], "پیام دوم", force=True,
            reply_to_message_id=first["message_ids"][0])
        payloads = [p for m, p in self.api.calls if m == "sendMessage"]
        self.assertEqual(
            payloads[-1]["reply_parameters"]["message_id"],
            first["message_ids"][0])
        self.assertEqual(second["all_message_ids"],
                         first["message_ids"] + second["message_ids"])
        with self.assertRaises(ValueError):
            self.bridge.send_record(record["id"], "هدف جکاربر نمونه", force=True,
                                    reply_to_message_id=424242)
        # Editing one part must not delete the other parts.
        self.api.calls.clear()
        self.bridge.edit_record(record["id"], "پیام دوم اصلاح‌شده",
                                message_id=second["message_ids"][0])
        self.assertNotIn("deleteMessage", [m for m, _ in self.api.calls])

    def test_owner_unspecified_sequence_anti_loop_cap(self):
        self.bridge.process_update(private_update(2, 111, "سلام"))
        record = self.bridge.pending()["records"][0]
        self.assertEqual(self.bridge.send_cap_for(record["id"], 1), 50)
        for index in range(50):
            self.bridge.send_record(record["id"], str(index + 1),
                                    force=index > 0)
        with self.assertRaises(ValueError):
            self.bridge.send_record(record["id"], "51", force=True)

    def test_business_per_chat_modes_override_global(self):
        self.connect_business(mode="auto")
        self.assertEqual(
            self.bridge.process_update(business_update(2, 333, "سلام")),
            "queued_business")
        record = self.bridge.pending()["records"][0]
        self.assertEqual(record["business_mode"], "smart")
        self.bridge.process_update(
            private_update(3, 111, "/chatmode 333 silent"))
        self.assertEqual(
            self.bridge.process_update(business_update(4, 333, "هستی؟")),
            "business_silent")
        # The per-chat mode survives later incoming messages.
        self.assertEqual(
            self.bridge.config()["business_chats"]["333"]["mode"], "silent")
        self.bridge.process_update(
            private_update(5, 111, "/chatmode 333 smart confirm"))
        self.bridge.process_update(
            private_update(55, 111, "/chatdelivery 333 draft"))
        self.assertEqual(
            self.bridge.process_update(business_update(6, 333, "جواب بده")),
            "queued_business")
        draft_record = self.bridge.pending()["records"][-1]
        self.assertEqual(draft_record["business_mode"], "smart")
        self.assertEqual(draft_record["business_delivery"], "draft")
        with self.assertRaises(ValueError):
            self.bridge.send_record(draft_record["id"], "پاسخ مستقیم")
        draft = self.bridge.create_draft(draft_record["id"], "پاسخ پیش‌نویس")
        self.assertTrue(draft["ok"])

    def test_owner_stop_instruction_silences_selected_chat_immediately(self):
        self.connect_business(mode="auto")
        result = self.bridge.process_update({
            "update_id": 20, "business_message": {
                "message_id": 20, "date": 1,
                "text": "/ask دیگه جوابش نده",
                "business_connection_id": "biz1",
                "from": {"id": 111, "first_name": "Owner"},
                "chat": {"id": 333, "type": "private"}}})
        self.assertEqual(result, "queued_business_owner_question")
        self.assertEqual(
            self.bridge.config()["business_chats"]["333"]["mode"], "silent")
        self.assertEqual(
            self.bridge.process_update(business_update(21, 333, "هستی؟")),
            "business_silent")

    def test_owner_directive_persists_on_later_records(self):
        self.bridge.process_update(private_update(30, 111, "از حالا دستور پایدار را اجرا کن"))
        record = self.bridge.pending()["records"][0]
        self.bridge.add_owner_directive(record["id"], "دستور پایدار مالک")
        self.bridge.process_update(private_update(31, 111, "تست"))
        later = self.bridge.pending()["records"][-1]
        self.assertEqual(later["owner_directives"][0]["text"],
                         "دستور پایدار مالک")
        with self.assertRaises(ValueError):
            self.bridge.add_owner_directive(later["id"] + "x", "بد")

    def test_draft_can_be_edited_by_owner_before_approval(self):
        self.connect_business(mode="draft")
        self.bridge.process_update(business_update(2, 333, "قیمت چنده؟"))
        record = self.bridge.pending()["records"][0]
        created = self.bridge.create_draft(record["id"], "متن اول")
        draft_id = created["draft_id"]
        self.callback(f"draft:{draft_id}:edit", "cb-draft-edit")
        result = self.bridge.process_update(
            private_update(3, 111, "متن اصلاح‌شده نهایی"))
        self.assertEqual(result, "draft_edited")
        drafts = json.loads(
            (Path(self.tmp.name) / "state" / "drafts.json").read_text())
        self.assertEqual(drafts[draft_id]["text"], "متن اصلاح‌شده نهایی")
        self.assertTrue(drafts[draft_id]["edited_by_owner"])
        notice, final = self.bridge._decide_draft_result(draft_id, "send")
        self.assertTrue(final)
        sent = [p["text"] for m, p in self.api.calls if m == "sendMessage"]
        self.assertIn("متن اصلاح‌شده نهایی", sent)

    def test_edited_after_reply_material_vs_trivial(self):
        self.bridge.process_update(private_update(2, 111, "قرار ساعت ۵ است"))
        record = self.bridge.pending()["records"][0]
        self.bridge.send_record(record["id"], "ثبت شد")
        trivial = {"update_id": 3, "edited_message": {
            "message_id": 2, "date": 1, "edit_date": 100,
            "text": "قرار ساعت ۵ است.",
            "from": {"id": 111, "first_name": "Owner"},
            "chat": {"id": 111, "type": "private"}}}
        self.assertEqual(self.bridge.process_update(trivial),
                         "edited_trivial_context_only")
        material = {"update_id": 4, "edited_message": {
            "message_id": 2, "date": 1, "edit_date": 200,
            "text": "قرار لغو شد؛ ساعت ۹ فردا بیا",
            "from": {"id": 111, "first_name": "Owner"},
            "chat": {"id": 111, "type": "private"}}}
        self.assertEqual(self.bridge.process_update(material), "queued_owner")
        edited = self.bridge.pending()["records"][-1]
        self.assertTrue(edited["edited_after_reply"])
        self.assertIn("ساعت ۵", edited["previous_text"])

    def test_reaction_is_context_only(self):
        self.approve_group()
        result = self.bridge.process_update({
            "update_id": 30,
            "message_reaction": {
                "chat": {"id": -1001, "type": "supergroup", "title": "Group"},
                "message_id": 5, "date": 1,
                "user": {"id": 222, "first_name": "Other"},
                "old_reaction": [],
                "new_reaction": [{"type": "emoji", "emoji": "❤️"}]}})
        self.assertEqual(result, "reaction_context_only")
        self.assertEqual(self.bridge.pending()["records"], [])
        context = self.bridge.context_for(-1001, surface="group_public")
        self.assertIn("❤️", context[-1]["text"])

    def test_html_long_split_never_cuts_inside_tag(self):
        text = ("الف " * 900) + "<b>مهم</b> " + ("ب " * 900)
        self.bridge.send_text_raw(111, text, parse_mode="HTML")
        chunks = [p["text"] for m, p in self.api.calls if m == "sendMessage"]
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 4096)
            self.assertFalse(chunk.rfind("<") > chunk.rfind(">"))


    def last_callback(self, prefix):
        return [b["callback_data"]
                for m, pl in self.api.calls if m == "sendMessage"
                for row in (pl.get("reply_markup") or {}).get(
                    "inline_keyboard", [])
                for b in row
                if b["callback_data"].startswith(prefix)][-1]

    def test_stateless_or_stale_confirmations_do_nothing(self):
        self.bridge.update_config(lambda c: c.__setitem__("business_mode", "silent"))
        # No prompt was ever issued for these.
        self.callback("ctl:off:confirm:deadbeef", "cb-fake-off")
        self.assertTrue(self.bridge.config()["enabled"])
        self.callback("ctl:mode:smart:confirm:deadbeef", "cb-fake-auto")
        self.assertEqual(self.bridge.config()["business_mode"], "silent")
        self.callback("adminadd:222:confirm:deadbeef", "cb-fake-admin")
        self.assertEqual(self.bridge.config()["admin_user_ids"], [])
        # A real prompt works once; replaying it does nothing.
        self.bridge.process_update(private_update(2, 111, "/off"))
        confirm = self.last_callback("ctl:off:confirm:")
        self.callback(confirm, "cb-off-1")
        self.assertFalse(self.bridge.config()["enabled"])
        self.bridge.update_config(lambda c: c.__setitem__("enabled", True))
        self.callback(confirm, "cb-off-2")
        self.assertTrue(self.bridge.config()["enabled"])

    def test_per_chat_auto_needs_confirmation_naming_chat(self):
        self.connect_business(mode="draft")
        self.bridge.process_update(business_update(2, 333, "سلام"))
        self.bridge.process_update(private_update(3, 111, "/chatmode 333 auto"))
        self.assertEqual(self.bridge._business_mode_for(333), "smart")
        self.assertEqual(self.bridge._business_delivery_for(333), "draft")
        confirm = self.last_callback("bizmodeconfirm:333:smart:confirm:")
        self.callback(confirm, "cb-bizauto")
        self.assertEqual(self.bridge._business_mode_for(333), "smart")

    def test_multi_topic_batch_keeps_context_and_rules_separate(self):
        self.approve_group("mention")
        self.bridge.process_update(group_update(
            10, 111, "/setrules قانون تاپیک یک", message_thread_id=10))
        self.bridge.process_update(group_update(
            11, 222, "@muse_test_bot سؤال یک", message_thread_id=10))
        self.bridge.process_update(group_update(
            12, 222, "@muse_test_bot سؤال دو", message_thread_id=20))
        records = self.bridge.pending()["records"]
        self.assertEqual(len(records), 2)
        by_thread = {r["message_thread_id"]: r for r in records}
        self.assertEqual(by_thread[10]["group_rules"], "قانون تاپیک یک")
        self.assertNotIn("group_rules", by_thread[20])
        fast = self.bridge._fast_batch({"records": records, "eof": 0})
        self.assertEqual(len(fast["records"]), 1)  # one topic per batch
        # Ack cannot consume the other topic's record.
        pending = self.bridge.pending()["records"]
        other = [r for r in pending if r.get("message_thread_id") == 20][0]
        result = self.bridge._ack_related(records[0]["id"], [other["id"]])
        self.assertEqual(result["acked_ids"], [])

    def test_reaction_flood_and_duplicates_are_capped(self):
        self.approve_group()
        for i in range(30):
            self.bridge.process_update({
                "update_id": 100 + i,
                "message_reaction": {
                    "chat": {"id": -1001, "type": "supergroup"},
                    "message_id": 5, "date": 1,
                    "user": {"id": 222, "first_name": "Other"},
                    "new_reaction": [{"type": "emoji",
                                      "emoji": "🔥" if i % 2 else "❤️"}]}})
        context = self.bridge.context_for(-1001, surface="group_public")
        self.assertLessEqual(len(context), 3)

    def test_owner_chunks_and_reactions_count_toward_anti_loop(self):
        self.bridge.process_update(private_update(2, 111, "سلام"))
        record = self.bridge.pending()["records"][0]
        result = self.bridge.send_record(record["id"], "x" * 60000)
        self.assertGreater(len(result["message_ids"]), 12)
        self.assertLessEqual(len(result["message_ids"]), 50)
        for _ in range(50 - len(result["message_ids"])):
            self.bridge.send_record(record["id"], reaction="🔥", force=True)
        with self.assertRaises(ValueError):
            self.bridge.send_record(record["id"], reaction="🔥", force=True)

    def test_reply_target_must_match_tier_and_thread(self):
        self.bridge.process_update(private_update(2, 111, "سلام"))
        record = self.bridge.pending()["records"][0]
        first = self.bridge.send_record(record["id"], "پاسخ")
        # Forge a registry entry from another tier with same chat id.
        import json as _json
        sent_path = Path(self.tmp.name) / "state" / "sent.json"
        registry = _json.loads(sent_path.read_text())
        registry["forged"] = {"chat_id": 111, "message_ids": [987654],
                              "status": "sent", "tier": "business_private",
                              "business_connection_id": "biz1"}
        sent_path.write_text(_json.dumps(registry))
        with self.assertRaises(ValueError):
            self.bridge.send_record(record["id"], "زنجیره", force=True,
                                    reply_to_message_id=987654)
        ok = self.bridge.send_record(
            record["id"], "زنجیره درست", force=True,
            reply_to_message_id=first["message_ids"][0])
        self.assertTrue(ok["ok"])

    def test_user_quote_is_not_attached_to_reply(self):
        self.approve_group()
        self.bridge.process_update(group_update(
            20, 222, "@muse_test_bot این را ببین",
            quote={"text": "بخش دقیق", "position": 0}))
        record = self.bridge.pending()["records"][0]
        self.bridge.send_record(record["id"], "دیدم")
        payloads = [pl for m, pl in self.api.calls if m == "sendMessage"]
        self.assertNotIn("quote", payloads[-1].get("reply_parameters") or {})

    def test_numeric_or_negation_edit_is_material(self):
        self.assertTrue(Bridge._material_edit(
            "قرارمون ساعت ۵ توی کافه است", "قرارمون ساعت ۶ توی کافه است"))
        self.assertTrue(Bridge._material_edit(
            "قیمتش ۱۰۰ هزار تومان است", "قیمتش ۹۰۰ هزار تومان است"))
        self.assertTrue(Bridge._material_edit(
            "میام حتماً", "نمیام حتماً"))
        self.assertFalse(Bridge._material_edit(
            "سلام خوبی؟", "سلام خوبی؟."))

    def test_invalid_modes_fail_closed(self):
        self.bridge.update_config(lambda c: c["groups"].__setitem__(
            "-1001", {"mode": "mention", "title": "G",
                      "topics": {"10": {"mode": "bogus"}}}))
        result = self.bridge.process_update(group_update(
            10, 222, "بدون منشن", message_thread_id=10))
        self.assertNotEqual(result, "queued_group")
        self.connect_business(mode="auto")
        self.bridge.update_config(lambda c: c["business_chats"].__setitem__(
            "333", {"mode": "bogus", "name": "Customer"}))
        self.assertEqual(self.bridge._business_mode_for(333), "silent")

    def test_payment_message_wakes_owner(self):
        update = private_update(2, 111, "")
        update["message"].pop("text")
        update["message"]["successful_payment"] = {
            "currency": "XTR", "total_amount": 100}
        self.assertEqual(self.bridge.process_update(update), "queued_owner")
        record = self.bridge.pending()["records"][0]
        self.assertIn("پرداخت موفق", record["text"])


    def test_ordinary_user_bot_dm_is_completely_silent(self):
        audit_path = Path(self.tmp.name) / "state" / "audit.jsonl"
        audit_before = audit_path.read_bytes() if audit_path.exists() else b""
        self.api.calls.clear()
        # Text, command, photo, edit, reaction, callback: all silent.
        self.assertEqual(
            self.bridge.process_update(private_update(2, 444, "سلام")),
            "stranger_dropped")
        self.assertEqual(
            self.bridge.process_update(private_update(3, 444, "/start")),
            "stranger_dropped")
        photo = private_update(4, 444, "")
        photo["message"].pop("text")
        photo["message"]["photo"] = [{"file_id": "ph1", "width": 10,
                                      "height": 10}]
        self.assertEqual(self.bridge.process_update(photo), "stranger_dropped")
        self.assertEqual(self.bridge.process_update({
            "update_id": 5, "edited_message": {
                "message_id": 2, "date": 1, "text": "ویرایش",
                "from": {"id": 444, "first_name": "Stranger"},
                "chat": {"id": 444, "type": "private"}}}),
            "edited_stranger_dropped")
        self.assertEqual(self.bridge.process_update({
            "update_id": 6, "message_reaction": {
                "chat": {"id": 444, "type": "private"}, "message_id": 2,
                "date": 1, "user": {"id": 444, "first_name": "Stranger"},
                "new_reaction": [{"type": "emoji", "emoji": "🔥"}]}}),
            "reaction_stranger_dropped")
        self.callback("ctl:status", "cb-stranger", chat_id=444, user_id=444)
        self.assertEqual(self.api.calls, [])  # no reply/typing/answer at all
        self.assertEqual(self.bridge.pending()["records"], [])
        self.assertEqual(self.bridge.context_for(444, surface="owner_private"), [])
        audit_after = audit_path.read_bytes() if audit_path.exists() else b""
        self.assertEqual(audit_after, audit_before)  # not even an audit line
        # Owner and admin DMs still work.
        self.assertEqual(
            self.bridge.process_update(private_update(7, 111, "سلام")),
            "queued_owner")
        self.bridge.update_config(
            lambda c: c.__setitem__("admin_user_ids", [222]))
        self.assertEqual(
            self.bridge.process_update(private_update(8, 222, "سلام")),
            "queued_admin")
        # Groups and selected/business chats are unaffected.
        self.approve_group()
        self.assertEqual(self.bridge.process_update(
            group_update(9, 444, "@muse_test_bot سلام")), "queued_group")
        self.connect_business(mode="draft")
        self.assertEqual(
            self.bridge.process_update(business_update(10, 444, "سلام")),
            "queued_business")


    def test_record_claim_prevents_double_delivery(self):
        self.bridge.process_update(private_update(2, 111, "سلام"))
        first = self.bridge.next_batch()
        self.assertEqual(len(first["records"]), 1)
        second = self.bridge.next_batch()
        self.assertEqual(second["records"], [])
        self.bridge.ack(first["eof"], [first["records"][0]["id"]],
                        reason="duplicate")
        self.bridge.process_update(private_update(3, 111, "دوباره"))
        third = self.bridge.next_batch()
        self.assertEqual(len(third["records"]), 1)

    def test_cursor_survives_compaction(self):
        self.bridge.process_update(private_update(2, 111, "قدیمی"))
        batch = self.bridge.next_batch()
        self.bridge.ack(batch["eof"], [batch["records"][0]["id"]],
                        reason="duplicate")
        self.bridge.process_update(private_update(3, 111, "NEW1"))
        self.bridge._compact_queue()
        pending = self.bridge.pending()
        self.assertEqual([r["text"] for r in pending["records"]], ["NEW1"])
        self.bridge.ack(10**9, [], reason="duplicate")  # no deadlock

    def test_admin_file_approval_bound_to_exact_path(self):
        import bridge as bridge_mod
        workspace = Path.home() / "workspace"
        approved = workspace / "your_files" / ".bridge-test-approved.txt"
        other = workspace / "your_files" / ".bridge-test-other.txt"
        approved.parent.mkdir(parents=True, exist_ok=True)
        approved.write_text("ok", encoding="utf-8")
        other.write_text("no", encoding="utf-8")
        try:
            self.bridge.update_config(
                lambda c: c.__setitem__("admin_user_ids", [222]))
            self.bridge.process_update(private_update(2, 222, "فایل رو بفرست"))
            record = self.bridge.pending(tier="admin_private")["records"][0]
            with self.assertRaises(ValueError):
                self.bridge.request_access(
                    record["id"], "files", "send a file")
            result = self.bridge.request_access(
                record["id"], "files", "send approved file",
                file_paths=[str(approved)])
            self.bridge.decide_access_request(result["approval_id"], "approve")
            approved_record = self.bridge.pending(
                tier="admin_private")["records"][0]
            with self.assertRaises(ValueError):
                self.bridge.send_record(
                    approved_record["id"], file_path=other)
            with self.assertRaises(ValueError):
                self.bridge._check_sendable_file(
                    workspace / ".env", "admin_private",
                    approved_record["id"], approved_access=True,
                    approval_id=result["approval_id"])
            sent = self.bridge.send_record(
                approved_record["id"], file_path=approved)
            self.assertTrue(sent["ok"])
        finally:
            approved.unlink(missing_ok=True)
            other.unlink(missing_ok=True)

    def test_sensitive_cli_requires_exact_confirm(self):
        import bridge as bridge_mod
        with self.assertRaises(ValueError):
            bridge_mod._require_confirm(None, "set-owner:111")
        bridge_mod._require_confirm("set-owner:111", "set-owner:111")
        with self.assertRaises(ValueError):
            bridge_mod._require_confirm("set-owner:222", "set-owner:111")

    def test_dead_letter_keeps_failed_update_capped(self):
        self.bridge._dead_letter({"update_id": 99, "message": {"text": "x"}})
        path = Path(self.tmp.name) / "state" / "dead_letter.jsonl"
        self.assertIn('"update_id": 99', path.read_text(encoding="utf-8"))


    def test_protocol_forbids_chatbot_speak(self):
        protocol = (Path(__file__).parent.parent
                    / "AGENT_PROTOCOL.md").read_text(encoding="utf-8")
        for principle in ("Sound like a person",
                          "Do not reach for a ready-made opener",
                          "Length follows the topic"):
            self.assertIn(principle, protocol)

    def test_claim_expiry_and_renew(self):
        import time as _time
        self.bridge.process_update(private_update(2, 111, "سلام"))
        first = self.bridge.next_batch()
        rid = first["records"][0]["id"]
        self.bridge.renew_claims([rid])
        self.assertEqual(self.bridge.next_batch()["records"], [])
        claims = {rid: _time.time() - 1}
        (Path(self.tmp.name) / "state" / "record_claims.json").write_text(
            __import__("json").dumps(claims), encoding="utf-8")
        again = self.bridge.next_batch()
        self.assertEqual([r["id"] for r in again["records"]], [rid])

    def test_route_separation(self):
        self.bridge.process_update(private_update(2, 111, "مالک"))
        self.approve_group()
        self.bridge.process_update(
            group_update(3, 444, "@muse_test_bot سلام"))
        owner_batch = self.bridge.next_batch(tiers={"owner_private"})
        self.assertEqual(owner_batch["tier"], "owner_private")
        nonowner = self.bridge.next_batch(
            tiers={"admin_private", "business_private", "group_public"})
        self.assertEqual(nonowner["tier"], "group_public")

    def test_dead_letter_capped(self):
        for i in range(105):
            self.bridge._dead_letter({"update_id": i})
        lines = (Path(self.tmp.name) / "state"
                 / "dead_letter.jsonl").read_text().splitlines()
        self.assertLessEqual(len(lines), 100)


    def test_conversation_modes(self):
        import bridge as bridge_mod
        classify = bridge_mod.Bridge.classify_mode
        cases = {
            "این کد رو دیباگ کن و دقیق بررسی کن": "deep_work",
            "تحقیق کن ببین کدوم بهتره": "deep_work",
            "درود چخبر": "casual",
            "دلم برات تنگ شده عزیزم": "intimate",
            "می‌دونستی چقدر دوست دارم و عاشقتم؟": "intimate",
            "راجب کص مادرت تحقیق کن، از منابع معتبر استفاده کن": "hostile",
            "😂 مسخره‌ای": "banter",
            "خفه شو احمق": "hostile",
            "حالم بده، دلم گرفته": "emotional",
            "پولم رو پس بده وگرنه وکیل می‌گیرم": "serious_conflict",
            "قیمتش چقدر می‌شه؟ تخفیف داره؟": "negotiation",
            "توضیح بده چطور کار می‌کنه": "teaching",
            "یه داستان بنویس": "creative",
            "فوری همین الان انجامش بده": "urgent",
        }
        for text, expected in cases.items():
            self.assertEqual(classify(text), expected, text)
        self.bridge.process_update(private_update(2, 111, "خفه شو احمق"))
        record = self.bridge.pending()["records"][0]
        self.assertEqual(record["mode"], "hostile")
        self.assertIn("no self-censorship", record["mode_directive"])
        self.assertLess(len(record["mode_directive"]), 500)

    def test_mixed_surface_simulation(self):
        self.approve_group("mention")
        self.connect_business(mode="draft")
        self.bridge.process_update(private_update(2, 111, "سلام Muse"))
        self.bridge.process_update(group_update(3, 222, "بحث عادی گروه"))
        self.bridge.process_update(group_update(4, 222, "@muse_test_bot نظرت؟"))
        self.bridge.process_update(business_update(5, 333, "سلام، وقت داری؟"))
        self.bridge.process_update(private_update(6, 444, "من غریبه‌ام"))
        tiers = [r["tier"] for r in self.bridge.pending()["records"]]
        self.assertEqual(
            sorted(tiers),
            ["business_private", "group_public", "owner_private"])
        # Unknown/stale buttons and service noise change nothing.
        self.callback("old-assistant:panel", "cb-stale")
        pinned = group_update(7, 222, "", pinned_message={"message_id": 1})
        pinned["message"].pop("text")
        self.bridge.process_update(pinned)
        self.assertEqual(len(self.bridge.pending()["records"]), 3)
        self.assertTrue(self.bridge.config()["enabled"])


class FinalReviewRegressionTests(unittest.TestCase):
    def make_bridge(self, tmp):
        root = Path(tmp)
        (root / "config.json").write_text(json.dumps({
            "mode": "live", "enabled": True, "owner_user_id": 111,
            "admin_user_ids": [], "bot_id": 999,
            "bot_username": "muse_test_bot", "groups": {},
            "business_mode": "smart", "business_delivery": "direct",
            "ui_language": "en"}), encoding="utf-8")
        return Bridge(root, api=FakeAPI())

    def test_partial_queue_tail_does_not_swallow_next_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp)
            bridge.queue_path().parent.mkdir(parents=True, exist_ok=True)
            bridge.queue_path().write_text('{"id": "partial"', encoding="utf-8")
            self.assertTrue(bridge.queue_record({
                "id": "owner:1", "tier": "owner_private",
                "sender_role": "owner", "chat_id": 111, "text": "hi"}))
            ids = [r["id"] for r in bridge.all_records()]
            self.assertIn("owner:1", ids)

    def test_directive_length_and_injection_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp)
            with self.assertRaises(ValueError):
                bridge.add_owner_directive_direct("x" * 10001)
            for i in range(10):
                bridge.add_owner_directive_direct(f"{i} " + "y" * 1500)
            injected = bridge.owner_directives_for(111, "group_public")
            total = sum(len(d["text"]) for d in injected)
            self.assertLessEqual(total, 6000 + 1502)
            self.assertTrue(injected[-1]["text"].startswith("9 "))

    def test_renew_claims_rejects_foreign_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp)
            claimed = bridge._claim_records(["r1"], kind="fast")
            token = claimed["r1"]
            with self.assertRaises(ValueError):
                bridge.renew_claims(["r1"], claim_token="wrong")
            self.assertTrue(bridge.renew_claims(
                ["r1"], claim_token=token)["ok"])

    def test_protocol_split_core_stays_small(self):
        root = Path(__file__).resolve().parents[1]
        core = (root / "AGENT_PROTOCOL.md").read_text(encoding="utf-8")
        broker = (root / "BROKER_PROTOCOL.md").read_text(encoding="utf-8")
        self.assertLess(len(core), 26000)
        self.assertIn("BROKER_PROTOCOL.md", core)
        self.assertIn("account_setup_confirmation", broker)


if __name__ == "__main__":
    unittest.main()
