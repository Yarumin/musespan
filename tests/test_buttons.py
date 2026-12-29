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
from bridge import Bridge, TelegramAPI, TelegramError  # noqa: E402
from test_bridge import FakeAPI, private_update  # noqa: E402

OWNER = 111


class ButtonTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.api = FakeAPI()
        self.bridge = Bridge(Path(self.tmp.name), api=self.api)
        self.bridge.set_owner(OWNER, notify=False)
        self.bridge.update_config(lambda c: c.update(
            {"bot_id": 999, "bot_username": "muse_test_bot"}))
        self._cb = 0

    def tearDown(self):
        self.tmp.cleanup()

    def callback(self, data, cb_id=None, user_id=OWNER, chat_id=OWNER,
                 chat_type="private", is_bot=False):
        self._cb += 1
        self.bridge.process_callback({
            "id": cb_id or f"cb-{self._cb}",
            "from": {"id": user_id, "is_bot": is_bot},
            "data": data,
            "message": {"message_id": 77,
                        "chat": {"id": chat_id, "type": chat_type}}})

    def last_edit(self):
        edits = [p for m, p in self.api.calls if m == "editMessageText"]
        return edits[-1] if edits else {}

    def buttons(self, payload):
        return [b for row in (payload.get("reply_markup") or {}).get(
            "inline_keyboard", []) for b in row]

    def prompt_button(self, prefix):
        for method, payload in reversed(self.api.calls):
            if method not in ("editMessageText", "sendMessage"):
                continue
            for button in self.buttons(payload):
                if button.get("callback_data", "").startswith(prefix):
                    return button["callback_data"]
        raise AssertionError(f"no button {prefix}")

    def connect_business(self, chats=None):
        self.bridge.process_business_connection(
            {"id": "biz1", "user": {"id": OWNER}, "is_enabled": True,
             "rights": {"can_reply": True}})
        if chats is not None:
            self.bridge.update_config(
                lambda c: c.__setitem__("business_chats", chats))

    # --- the reported bug: double prompt must not expire the first ---
    def test_mode_auto_double_prompt_first_confirm_works(self):
        self.bridge.update_config(lambda c: c.__setitem__("business_mode", "silent"))
        self.callback("ctl:mode:smart")
        first = self.prompt_button("ctl:mode:smart:confirm:")
        self.callback("ctl:mode:smart")
        second = self.prompt_button("ctl:mode:smart:confirm:")
        self.assertNotEqual(first, second)
        # Tapping confirm on the FIRST prompt works in one tap.
        self.callback(first)
        self.assertEqual(self.bridge.config()["business_mode"], "smart")
        edit = self.last_edit()
        self.assertIn("قضاوت هوشمندانه فعال شد", edit["text"])
        # Panel tick is in sync in the same edit, no second tap needed.
        ticks = [b["text"] for b in self.buttons(edit)
                 if b["callback_data"] == "ctl:mode:smart"]
        self.assertTrue(ticks and ticks[0].startswith("✅"), ticks)
        # The stale second prompt now shows current state, not expired.
        self.callback(second)
        self.assertIn("این حالت فعال است.", self.last_edit()["text"])
        self.assertNotIn("منقضی", self.last_edit()["text"])

    def test_cancel_old_prompt_does_not_kill_new_prompt(self):
        self.bridge.update_config(lambda c: c.__setitem__("business_mode", "silent"))
        self.callback("ctl:mode:smart")
        old_cancel = self.prompt_button("ctl:mode:smart:cancel:")
        self.callback("ctl:mode:smart")
        new_confirm = self.prompt_button("ctl:mode:smart:confirm:")
        self.callback(old_cancel)
        self.assertEqual(self.bridge.config()["business_mode"], "silent")
        self.callback(new_confirm)
        self.assertEqual(self.bridge.config()["business_mode"], "smart")

    def test_fake_nonce_does_nothing_and_old_timestamp_does_not_expire(self):
        self.bridge.update_config(lambda c: c.__setitem__("business_mode", "silent"))
        self.callback("ctl:mode:smart:confirm:deadbeefcafe")
        self.assertEqual(self.bridge.config()["business_mode"], "silent")
        self.assertIn("این تأیید معتبر نیست.", self.last_edit()["text"])
        self.callback("ctl:mode:smart")
        confirm = self.prompt_button("ctl:mode:smart:confirm:")
        path = self.bridge.state / "confirmations.json"
        data = json.loads(path.read_text())
        for entry in data.values():
            entry["expires_at"] = time.time() - 1
        path.write_text(json.dumps(data))
        self.callback(confirm)
        self.assertEqual(self.bridge.config()["business_mode"], "smart")

    def test_off_double_prompt_and_cancel(self):
        self.callback("ctl:off")
        first = self.prompt_button("ctl:off:confirm:")
        self.callback("ctl:off")
        self.callback(first)
        self.assertFalse(self.bridge.config()["enabled"])
        self.callback("ctl:on")
        self.assertTrue(self.bridge.config()["enabled"])
        self.callback("ctl:off")
        cancel = self.prompt_button("ctl:off:cancel:")
        self.callback(cancel)
        self.assertTrue(self.bridge.config()["enabled"])
        self.assertIn("لغو شد", self.last_edit()["text"])

    def test_ctxclearall_double_prompt(self):
        self.bridge.add_context(OWNER, {"from_name": "Owner",
                                        "role": "owner", "text": "سلام",
                                        "message_id": 1})
        self.callback("ctxclearall")
        first = self.prompt_button("ctxclearall:confirm:")
        self.callback("ctxclearall")
        self.callback(first)
        self.assertEqual(self.bridge.context_index(), [])
        self.assertIn("پاک شد", self.last_edit()["text"])

    def test_directives_clear_double_prompt(self):
        self.bridge.add_owner_directive_direct("همیشه مؤدب باش",
                                               scope="global")
        self.callback("dir:clear:all")
        first = self.prompt_button("dir:clearconfirm:")
        self.callback("dir:clear:all")
        self.callback(first)
        self.assertEqual(self.bridge.list_owner_directives(), [])

    def test_duplicate_callback_id_answered_once(self):
        self.callback("ctl:pause", cb_id="dup-1")
        calls = len(self.api.calls)
        self.callback("ctl:resume", cb_id="dup-1")
        new = self.api.calls[calls:]
        self.assertEqual([m for m, _ in new], ["answerCallbackQuery"])
        self.assertIn("انجام شده است.", new[0][1].get("text", ""))
        self.assertTrue(self.bridge.config()["paused"])

    def test_answer_is_first_api_call(self):
        for data in ("ctl:status", "ctl:mode:draft", "ctl:groups",
                     "ctl:selected", "ctl:contexts", "ctl:privacy",
                     "ctl:directives", "help:commands"):
            self.api.calls.clear()
            self.callback(data)
            self.assertIn("answerCallbackQuery", [m for m,_ in self.api.calls], data)

    def test_unauthorized_callbacks_do_nothing(self):
        self.bridge.update_config(
            lambda c: c.__setitem__("admin_user_ids", [222]))
        self.callback("ctl:mode:draft", user_id=222)  # admin
        self.callback("ctl:pause", user_id=333)  # ordinary: silence
        self.callback("ctl:pause", is_bot=True)  # other bot
        self.callback("ctl:pause", chat_id=-1001,
                      chat_type="supergroup")  # owner in group
        self.assertFalse(self.bridge.config()["paused"])
        answers = [p.get("text", "") for m, p in self.api.calls
                   if m == "answerCallbackQuery"]
        self.assertIn("این دکمه فقط برای مالک است.", answers)

    def test_edit_failure_falls_back_to_notice_message(self):
        class EditFailAPI(FakeAPI):
            def call(self, method, payload=None, timeout=35):
                if method == "editMessageText":
                    self.calls.append((method, payload or {}))
                    raise TelegramError("message to edit not found",
                                        code=400)
                return super().call(method, payload, timeout)

        self.bridge.api = EditFailAPI()
        self.api = self.bridge.api
        self.callback("ctl:pause")
        self.assertTrue(self.bridge.config()["paused"])
        sent = [p["text"] for m, p in self.api.calls if m == "sendMessage"]
        self.assertTrue(any("این چت فعال می‌ماند" in text for text in sent), sent)

    def test_not_modified_edit_is_success(self):
        class NotModifiedAPI(FakeAPI):
            def call(self, method, payload=None, timeout=35):
                if method == "editMessageText":
                    self.calls.append((method, payload or {}))
                    raise TelegramError("message is not modified",
                                        code=400)
                return super().call(method, payload, timeout)

        self.bridge.api = NotModifiedAPI()
        self.api = self.bridge.api
        self.callback("ctl:status")
        self.assertNotIn("sendMessage", [m for m, _ in self.api.calls])

    # --- selected chats: names, ticks, one message ---
    def test_selected_view_names_ticks_and_unknown(self):
        self.connect_business({
            "333": {"name": "کاربر نمونه (@example_user)", "mode": "silent"},
            "444": {},
        })
        self.api.calls.clear()
        self.bridge.owner_command({"text": "/selected",
                                   "chat": {"id": OWNER}})
        sends = [p for m, p in self.api.calls if m == "sendMessage"]
        self.assertEqual(len(sends), 1)  # one message, not one per chat
        text = sends[0]["text"]
        self.assertIn("کاربر نمونه", text)
        self.assertIn("کاربر تلگرام", text)
        self.assertIn('href="tg://user?id=444"', text)
        self.assertIn('href="tg://user?id=333"', text)
        self.assertEqual(sends[0]["link_preview_options"],
                         {"is_disabled": True})
        self.assertNotIn("چت منتخب ناشناس", text)
        self.assertNotIn("شناسه:", text)
        buttons = self.buttons(sends[0])
        self.assertIn("ctl:selected:chat:333",
                      [b.get("callback_data") for b in buttons])
        # Names in the text are clickable profile links; no redundant
        # profile glass buttons or URL buttons in the list keyboard.
        self.assertNotIn("👤 پروفایل", [b["text"] for b in buttons])
        self.assertFalse([b for b in buttons if b.get("url")])
        self.assertNotIn("bizmode:333:silent",
                         [b.get("callback_data") for b in buttons])
        rows = sends[0]["reply_markup"]["inline_keyboard"]
        chat_rows = [row for row in rows if any(
            b.get("callback_data", "").startswith("ctl:selected:chat:")
            for b in row)]
        self.assertEqual([len(row) for row in chat_rows], [1, 1])
        self.assertEqual(rows[-1][-2:], [
            {"text": "↩️ بازگشت به پنل", "callback_data": "ctl:panel"},
            {"text": "✖️ بستن", "callback_data": "ctl:close"}])

    def test_panel_sends_and_edits_disable_link_preview(self):
        self.connect_business({
            "333": {"name": "کاربر نمونه (@example_user)"}})
        self.bridge.update_config(lambda c: c.update({
            "groups": {"-1001": {"mode": "ambient", "title": "گروه"}},
        }))
        for command in ("/panel", "/help", "/account", "/selected",
                        "/groups", "/destinations"):
            self.api.calls.clear()
            self.bridge.owner_command({"text": command,
                                       "chat": {"id": OWNER}})
            sends = [p for m, p in self.api.calls if m == "sendMessage"]
            self.assertTrue(sends, command)
            for payload in sends:
                self.assertEqual(payload.get("link_preview_options"),
                                 {"is_disabled": True}, command)
        for data in ("ctl:panel", "ctl:account", "ctl:account:help",
                     "ctl:selected", "ctl:selected:chat:333",
                     "ctl:groups", "ctl:destinations"):
            self.api.calls.clear()
            self.callback(data)
            edits = [p for m, p in self.api.calls
                     if m == "editMessageText"]
            self.assertTrue(edits, data)
            for payload in edits:
                self.assertEqual(payload.get("link_preview_options"),
                                 {"is_disabled": True}, data)
        # Clickable profile links remain in selected list/detail.
        self.callback("ctl:selected")
        self.assertIn('href="tg://user?id=333"',
                      self.last_edit()["text"])
        self.callback("ctl:selected:chat:333")
        self.assertIn('href="tg://user?id=333"',
                      self.last_edit()["text"])

    def test_bizmode_flow_keeps_controls_and_tick(self):
        self.connect_business({"333": {"name": "کاربر نمونه"}})
        self.callback("ctl:selected:chat:333")
        edit = self.last_edit()
        self.assertIn("کاربر نمونه", edit["text"])
        self.assertIn('href="tg://user?id=333"', edit["text"])
        self.assertEqual(edit["link_preview_options"],
                         {"is_disabled": True})
        buttons = self.buttons(edit)
        self.assertNotIn("👤 پروفایل", [b["text"] for b in buttons])
        self.assertFalse([b for b in buttons if b.get("url")])
        self.assertEqual(
            [b["text"] for b in buttons].count("↩️ چت‌های منتخب"), 1)
        self.assertEqual([b["text"] for b in buttons].count("✖️ بستن"), 1)
        self.assertEqual(edit["reply_markup"]["inline_keyboard"][-1], [
            {"text": "↩️ چت‌های منتخب", "callback_data": "ctl:selected"},
            {"text": "✖️ بستن", "callback_data": "ctl:close"}])
        # Returning replaces the whole keyboard: no stale per-chat
        # profile/back state survives in the list.
        self.callback("ctl:selected")
        edit = self.last_edit()
        buttons = self.buttons(edit)
        self.assertNotIn("👤 پروفایل", [b["text"] for b in buttons])
        self.assertNotIn("↩️ چت‌های منتخب", [b["text"] for b in buttons])
        self.assertFalse([b for b in buttons if b.get("url")])
        self.callback("ctl:selected:chat:333")
        self.callback("bizmode:333:silent")
        edit = self.last_edit()
        self.assertIn("کاربر نمونه", edit["text"])
        self.assertIn("ساکت", edit["text"])
        self.assertTrue(self.buttons(edit))  # controls survive
        # Auto needs confirmation, edited in place with the name.
        self.callback("bizmode:333:smart")
        edit = self.last_edit()
        self.assertIn("کاربر نمونه", edit["text"])
        confirm = self.prompt_button("bizmodeconfirm:333:smart:confirm:")
        self.callback(confirm)
        cfg = self.bridge.config()
        self.assertEqual(cfg["business_chats"]["333"]["mode"], "smart")
        edit = self.last_edit()
        auto_btn = [b for b in self.buttons(edit)
                    if b.get("callback_data") == "bizmode:333:smart"]
        self.assertTrue(auto_btn[0]["text"].startswith("✅"))

    def test_business_name_recovered_from_messages(self):
        self.connect_business({"333": {"connection_id": "biz1"}})
        self.assertEqual(self.bridge.business_chat_name("333"),
                         "کاربر تلگرام")
        # Owner-outgoing message: chat object carries counterpart name.
        self.bridge.process_update({"update_id": 10, "business_message": {
            "message_id": 5, "date": int(time.time()), "text": "سلام",
            "business_connection_id": "biz1",
            "from": {"id": OWNER, "first_name": "Owner"},
            "chat": {"id": 333, "type": "private",
                     "first_name": "کاربر نمونه", "username": "example_m"}}})
        self.assertIn("کاربر نمونه", self.bridge.business_chat_name("333"))
        # Incoming message updates a changed name.
        self.bridge.process_update({"update_id": 11, "business_message": {
            "message_id": 6, "date": int(time.time()), "text": "درود",
            "business_connection_id": "biz1",
            "from": {"id": 333, "first_name": "کاربر نمونه",
                     "last_name": "نمونه‌ای"},
            "chat": {"id": 333, "type": "private",
                     "first_name": "کاربر نمونه", "last_name": "نمونه‌ای"}}})
        self.assertIn("نمونه‌ای", self.bridge.business_chat_name("333"))

    def test_refresh_names_via_getchat_and_failure_label(self):
        self.connect_business({"333": {}, "444": {}})

        def get_chat(payload):
            if payload["chat_id"] == 333:
                return {"id": 333, "type": "private",
                        "username": "only_user"}
            raise TelegramError("chat not found", code=400)

        original = self.api.call

        def call(method, payload=None, timeout=35):
            if method == "getChat":
                self.api.calls.append((method, payload or {}))
                return get_chat(payload or {})
            return original(method, payload, timeout)

        self.api.call = call
        self.callback("ctl:names:refresh:selected")
        self.assertEqual(self.bridge.business_chat_name("333"),
                         "@only_user")
        self.assertEqual(self.bridge.business_chat_name("444"),
                         "کاربر تلگرام")
        self.assertIn("کاربر تلگرام", self.last_edit()["text"])
        self.assertIn('href="tg://user?id=444"', self.last_edit()["text"])

    def test_selected_identity_from_destination_and_context_persists(self):
        self.connect_business({"333": {}, "444": {}})
        self.bridge._note_destination(
            333, kind="business", name="نام مقصد",
            username="destination_user", status="selected",
            trusted=True, approval="selected")
        self.bridge.add_context(
            444, {"from_name": "نام زمینه (@context_user)",
                  "from_id": 444, "role": "other", "text": "سلام",
                  "message_id": 9}, surface="business_private")
        text, markup = self.bridge._selected_view()
        self.assertIn("نام مقصد", text)
        self.assertIn("نام زمینه", text)
        self.assertIn('href="tg://user?id=333"', text)
        self.assertIn('href="tg://user?id=444"', text)
        self.assertNotIn("https://t.me/", text)
        cfg = self.bridge.config()
        self.assertEqual(cfg["business_chats"]["333"]["username"],
                         "destination_user")
        self.assertEqual(cfg["business_chats"]["444"]["name"], "نام زمینه")
        detail, detail_markup = self.bridge._selected_chat_view("444")
        self.assertIn("@context_user", detail)
        self.assertIn('href="tg://user?id=444"', detail)
        self.assertFalse([
            b for b in self.buttons({"reply_markup": detail_markup})
            if b.get("url")])

    def test_selected_view_english_profile_and_compact_rows(self):
        self.bridge.set_ui_language("en")
        self.connect_business({"333": {"username": "example_user"},
                               "444": {}})
        text, markup = self.bridge._selected_view()
        self.assertIn("Telegram user", text)
        self.assertIn('href="tg://user?id=444"', text)
        self.assertNotIn("Unknown selected chat", text)
        self.assertNotIn("bizmode:", str(markup))
        buttons = self.buttons({"reply_markup": markup})
        self.assertNotIn("👤 Profile", [b["text"] for b in buttons])
        self.assertFalse([b for b in buttons if b.get("url")])
        detail, detail_markup = self.bridge._selected_chat_view("333")
        self.assertIn('href="tg://user?id=333"', detail)
        detail_buttons = self.buttons({"reply_markup": detail_markup})
        self.assertEqual(
            [b["text"] for b in detail_buttons].count("↩️ Selected chats"), 1)
        self.assertEqual(
            [b["text"] for b in detail_buttons].count("✖️ Close"), 1)
        self.assertNotIn("👤 Profile", [b["text"] for b in detail_buttons])

    def test_panel_subpages_have_single_navigation_buttons(self):
        self.bridge.set_ui_language("fa")
        self.connect_business({"333": {"name": "کاربر نمونه"}})
        self.bridge.update_config(lambda c: c.update({
            "groups": {"-1001": {"mode": "ambient", "title": "گروه"}},
        }))
        views = {
            "settings": self.bridge._settings_view(),
            "language": self.bridge._language_view(),
            "account": self.bridge._account_view(),
            "account_help": self.bridge._account_view(section="help"),
            "account_grants": self.bridge._account_view(section="grants"),
            "account_approvals": self.bridge._account_view(
                section="approvals"),
            "confirmations": self.bridge._confirmations_view(),
            "blocked": self.bridge._blocked_view(),
            "selected": self.bridge._selected_view(),
            "selected_chat": self.bridge._selected_chat_view("333"),
            "groups": self.bridge._groups_view(),
            "contexts": self.bridge._contexts_view(),
            "destinations": self.bridge._destinations_view(),
            "directives": self.bridge.directives_view(),
            "help": ("help", self.bridge.help_markup()),
        }
        back_callbacks = {"ctl:panel", "ctl:selected", "ctl:account",
                          "dir:panel"}
        for name, (_text, markup) in views.items():
            buttons = self.buttons({"reply_markup": markup})
            backs = [b for b in buttons
                     if b.get("callback_data") in back_callbacks
                     and b["text"].startswith("↩️")]
            closes = [b for b in buttons
                      if b.get("callback_data") in (
                          "ctl:close", "ctl:language:close")]
            profiles = [b for b in buttons
                        if b["text"] in ("👤 پروفایل", "👤 Profile")]
            self.assertEqual(len(backs), 1, (name, backs))
            self.assertEqual(len(closes), 1, (name, closes))
            self.assertEqual(profiles, [], (name, profiles))
            labels = [b["text"] for b in buttons]
            self.assertEqual(len(labels), len(set(labels)), (name, labels))

    def test_panel_audit_state_labels_and_rows(self):
        # Off state must not also offer pause/resume.
        self.bridge.update_config(lambda c: c.update(
            {"enabled": False, "paused": False}))
        _text, markup = self.bridge._settings_view()
        callbacks = [b["callback_data"] for b in self.buttons(
            {"reply_markup": markup})]
        self.assertIn("ctl:on", callbacks)
        self.assertNotIn("ctl:pause", callbacks)
        self.assertNotIn("ctl:resume", callbacks)
        self.bridge.update_config(lambda c: c.update(
            {"enabled": True, "paused": True}))
        _text, markup = self.bridge._settings_view()
        callbacks = [b["callback_data"] for b in self.buttons(
            {"reply_markup": markup})]
        self.assertIn("ctl:resume", callbacks)
        self.assertIn("ctl:off", callbacks)
        labels = [b["text"] for b in self.buttons({"reply_markup": markup})]
        self.assertIn("▶️ ادامه گروه/منتخب", labels)
        self.assertIn("این چت فعال است", self.bridge.status_text())

        # Admin account home has no looping back-to-panel button.
        _text, markup = self.bridge._account_view("admin", actor_id=222)
        callbacks = [b["callback_data"] for b in self.buttons(
            {"reply_markup": markup})]
        self.assertNotIn("ctl:panel", callbacks)
        self.assertEqual(callbacks.count("ctl:close"), 1)

        # Selected-chat footer is two readable rows, not four squeezed
        # buttons in one row.
        self.connect_business({"333": {"name": "کاربر نمونه"}})
        _text, markup = self.bridge._selected_view()
        self.assertTrue(all(len(row) <= 3
                            for row in markup["inline_keyboard"]))
        self.assertEqual(
            [b["callback_data"] for b in markup["inline_keyboard"][-1]],
            ["ctl:panel", "ctl:close"])

    def test_group_unknown_title_and_stale_buttons(self):
        self.bridge.update_config(lambda c: c.update({
            "groups": {"-1001": {"mode": "ambient"}},
            "pending_groups": {"-1002": {}},
            "denied_groups": {"-1003": {"title": "گروه قدیمی"}},
        }))
        text, markup = self.bridge._groups_view()
        self.assertIn("گروه ناشناس", text)
        self.assertIn("گروه قدیمی", text)
        # Stale "on" for an already-active group shows current state.
        self.callback("grp:-1001:on")
        self.assertIn("فعال است ✅", self.last_edit()["text"])
        # Pending group activation in one tap, view refreshed.
        self.callback("grp:-1002:on")
        cfg = self.bridge.config()
        self.assertIn("-1002", cfg["groups"])
        self.assertIn("فعال شد", self.last_edit()["text"])

    def test_admin_names_and_add_idempotent(self):
        self.bridge.update_config(lambda c: c.update(
            {"admin_user_ids": [222], "admin_names": {"222": "کاربر نمونه (@example_user)"}}))
        self.api.calls.clear()
        self.bridge.owner_command({"text": "/admins",
                                   "chat": {"id": OWNER}})
        sent = [p["text"] for m, p in self.api.calls if m == "sendMessage"]
        self.assertTrue(any("کاربر نمونه" in t and "222" in t for t in sent), sent)
        # Confirming an already-admin stale prompt shows current state.
        self.callback("adminadd:222:confirm:deadbeefcafe")
        self.assertIn("این شخص ادمین است ✅", self.last_edit()["text"])

    def test_long_persian_name_truncated_buttons_valid(self):
        long_name = "نام بسیار طولانی پارسی 🌟 " * 10
        self.connect_business({"333": {"name": long_name}})
        text, markup = self.bridge._selected_view()
        for button in self.buttons(markup):
            if button.get("callback_data"):
                self.assertLessEqual(len(button["callback_data"].encode()), 64)
            self.assertLessEqual(len(button["text"]), 64)
        self.assertIn("…", text)

    def test_draft_where_never_bare_id(self):
        self.connect_business({"333": {}})
        prompt = self.bridge._draft_prompt({
            "tier": "business_private", "chat_id": 333,
            "where": "333", "text": "پاسخ", "from_name": ""})
        self.assertIn("کاربر تلگرام", prompt)
        prompt = self.bridge._draft_prompt({
            "tier": "group_public", "chat_id": -1001,
            "where": "-1001", "text": "پاسخ"})
        self.assertIn("گروه ناشناس", prompt)

    def test_all_view_buttons_are_known_callbacks(self):
        self.connect_business({"333": {"name": "کاربر نمونه"}})
        self.bridge.update_config(lambda c: c.update({
            "groups": {"-1001": {"mode": "ambient", "title": "گروه"}},
            "pending_groups": {"-1002": {"title": "در انتظار"}},
        }))
        self.bridge.add_context(OWNER, {"from_name": "Owner",
                                        "role": "owner", "text": "سلام",
                                        "message_id": 1})
        views = [self.bridge._panel_view(), self.bridge._selected_view(),
                 self.bridge._selected_chat_view("333"),
                 self.bridge._groups_view(), self.bridge._contexts_view(),
                 self.bridge.directives_view(),
                 ("help", self.bridge.help_markup())]
        for _text, markup in views:
            for button in self.buttons(markup):
                if not button.get("callback_data"):
                    self.assertTrue(button.get("url"))
                    continue
                self.api.calls.clear()
                self.callback(button["callback_data"])
                answers = [p.get("text", "") for m, p in self.api.calls
                           if m == "answerCallbackQuery"]
                self.assertNotIn(
                    "این دکمه قدیمی یا ناشناس است و کاری انجام نشد.",
                    answers, button["callback_data"])


class KeepAliveTests(unittest.TestCase):
    def test_retry_safe_method_reconnects_once(self):
        api = TelegramAPI()
        attempts = []

        class FlakyConn:
            timeout = 35
            sock = None

            def request(self, *args, **kwargs):
                attempts.append(1)
                if len(attempts) == 1:
                    raise ConnectionResetError("stale")

            def getresponse(self):
                class Response:
                    status = 200
                    will_close = False

                    def read(self):
                        return b'{"ok": true, "result": {"id": 1}}'
                return Response()

            def close(self):
                pass

        api._connection = lambda timeout: FlakyConn()
        api._url = lambda method: "https://api.telegram.org/botX/getMe"
        self.assertEqual(api.call("getMe", {}), {"id": 1})
        self.assertEqual(len(attempts), 2)

    def test_send_is_never_retried(self):
        api = TelegramAPI()
        attempts = []

        class DeadConn:
            timeout = 35
            sock = None

            def request(self, *args, **kwargs):
                attempts.append(1)
                raise ConnectionResetError("stale")

            def close(self):
                pass

        api._connection = lambda timeout: DeadConn()
        api._url = lambda method: \
            "https://api.telegram.org/botX/sendMessage"
        with self.assertRaises(TelegramError):
            api.call("sendMessage", {"chat_id": 1, "text": "x"})
        self.assertEqual(len(attempts), 1)


if __name__ == "__main__":
    unittest.main()


class OwnerTargetActionTests(unittest.TestCase):
    """Owner DM orders targeting a named group/channel."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.api = FakeAPI()
        self.bridge = Bridge(Path(self.tmp.name), api=self.api)
        self.bridge.set_owner(OWNER, notify=False)
        self.bridge.update_config(lambda c: c.update({
            "bot_id": 999,
            "groups": {"-1001": {"mode": "ambient", "title": "گروه تست"},
                       "-1002": {"mode": "mention", "title": "گروه تست"}},
        }))
        self.bridge.process_update(
            private_update(2, OWNER, "عکس گروه تست رو عوض کن"))
        self.record_id = "2:2"

    def tearDown(self):
        self.tmp.cleanup()

    def test_resolve_by_id_username_link_and_ambiguous_name(self):
        self.assertEqual(
            self.bridge.resolve_chat_ref("-1001")["name"], "گروه تست")
        self.api.responses["getChat"] = {
            "id": -1009, "type": "channel", "title": "کانال من",
            "username": "mychan"}
        self.assertEqual(
            self.bridge.resolve_chat_ref("@mychan")["kind"], "channel")
        self.assertEqual(
            self.bridge.resolve_chat_ref("https://t.me/mychan")["chat_id"],
            -1009)
        with self.assertRaises(ValueError) as ctx:
            self.bridge.resolve_chat_ref("گروه تست")  # two same-named
        self.assertIn("ambiguous", str(ctx.exception))
        with self.assertRaises(ValueError):
            self.bridge.resolve_chat_ref("گروه ناموجود")

    def test_set_photo_channel_from_owner_dm(self):
        self.api.responses["getChat"] = {
            "id": -1009, "type": "channel", "title": "کانال من",
            "username": "mychan"}
        photo = Path(self.tmp.name) / "p.jpg"
        photo.write_bytes(b"\xff\xd8\xff")
        result = self.bridge.set_chat_photo(
            self.record_id, photo, chat_ref="@mychan")
        self.assertEqual(result["chat_id"], -1009)
        methods = [m for m, _ in self.api.calls]
        self.assertIn("setChatPhoto", methods)

    def test_set_photo_permission_error_is_exact(self):
        class DenyAPI(FakeAPI):
            def call_multipart(self, method, fields, file_field,
                               file_path, timeout=120):
                raise TelegramError(
                    "not enough rights to change chat photo", code=400)

        self.bridge.api = DenyAPI()
        photo = Path(self.tmp.name) / "p.jpg"
        photo.write_bytes(b"\xff\xd8\xff")
        with self.assertRaises(TelegramError) as ctx:
            self.bridge.set_chat_photo(
                self.record_id, photo, chat_ref="-1001")
        self.assertIn("not enough rights", str(ctx.exception))

    def test_send_text_pin_getchat_to_channel(self):
        self.api.responses["getChat"] = {
            "id": -1009, "type": "channel", "title": "کانال من",
            "username": "mychan"}
        out = self.bridge.action_record(
            self.record_id, "send-text", target_ref="@mychan",
            text="سلام کانال")
        self.assertEqual(out["target"]["chat_id"], -1009)
        sent = [p for m, p in self.api.calls if m == "sendMessage"]
        self.assertEqual(sent[-1]["chat_id"], -1009)
        self.bridge.action_record(
            self.record_id, "pin", target_ref="-1009", message_id=42)
        pins = [p for m, p in self.api.calls if m == "pinChatMessage"]
        self.assertEqual(pins[-1], {"chat_id": -1009, "message_id": 42})
        self.bridge.action_record(
            self.record_id, "forward", target_ref="-1001",
            source_ref="-1009", message_id=42)
        fwd = [p for m, p in self.api.calls if m == "forwardMessage"]
        self.assertEqual(fwd[-1]["from_chat_id"], -1009)
        self.assertEqual(fwd[-1]["chat_id"], -1001)

    def test_owner_send_file_to_channel_is_direct(self):
        self.api.responses["getChat"] = {
            "id": -1009, "type": "channel", "title": "کانال من",
            "username": "mychan"}
        target_file = Path.home() / "workspace" / "target-test.txt"
        target_file.parent.mkdir(parents=True, exist_ok=True)
        target_file.write_text("hello", encoding="utf-8")
        try:
            out = self.bridge.action_record(
                self.record_id, "send-file", target_ref="@mychan",
                file_paths=[target_file])
            self.assertTrue(out["ok"])
            self.assertIn("sendDocument", [m for m, _ in self.api.calls])
        finally:
            target_file.unlink(missing_ok=True)

    def test_non_owner_cannot_target(self):
        self.bridge.update_config(
            lambda c: c.__setitem__("admin_user_ids", [222]))
        self.bridge.process_update(private_update(3, 222, "سلام"))
        records = self.bridge.pending()["records"]
        admin_record = [r for r in records
                        if r["tier"] == "admin_private"][0]
        with self.assertRaises(ValueError):
            self.bridge.action_record(
                admin_record["id"], "send-text", target_ref="-1001",
                text="x")
