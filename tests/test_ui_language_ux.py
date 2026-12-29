# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Yarumin
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from bridge import Bridge  # noqa: E402
from test_bridge import FakeAPI, private_update  # noqa: E402
from ui_text import (  # noqa: E402
    COMMANDS, REPOSITORY_URL, UI_TEXT, command_by_name,
    configured_language,
    normalize_language)

OWNER = 111
GROUP = -100123


class UiLanguageUxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.api = FakeAPI()
        self.bridge = Bridge(Path(self.tmp.name), api=self.api)
        self.bridge.set_owner(OWNER, notify=False)
        self.bridge.update_config(lambda c: c.update(
            {"bot_id": 999, "bot_username": "muse_test_bot",
             "ui_language": "fa"}))
        self._cb = 0

    def tearDown(self):
        self.tmp.cleanup()

    def callback(self, data, user_id=OWNER, chat_id=OWNER):
        self._cb += 1
        self.bridge.process_callback({
            "id": f"cb-{self._cb}",
            "from": {"id": user_id, "is_bot": False},
            "data": data,
            "message": {"message_id": 77,
                        "chat": {"id": chat_id, "type": "private"}}})

    def last_edit(self):
        edits = [p for m, p in self.api.calls if m == "editMessageText"]
        return edits[-1] if edits else {}

    def sent_texts(self):
        return [p.get("text", "") for m, p in self.api.calls
                if m == "sendMessage"]

    @staticmethod
    def buttons(markup):
        return [b for row in markup["inline_keyboard"] for b in row]

    def last_edit_buttons(self):
        return self.buttons(self.last_edit()["reply_markup"])

    def test_catalog_and_registry_parity(self):
        self.assertEqual(set(UI_TEXT["fa"]), set(UI_TEXT["en"]))
        for item in COMMANDS:
            self.assertTrue(item["fa"].strip(), item)
            self.assertTrue(item["en"].strip(), item)
            self.assertTrue(item["scopes"], item)
        self.assertEqual(command_by_name("lang")["name"], "language")
        self.assertEqual(command_by_name("/context")["name"], "contexts")
        for lang in ("fa", "en"):
            for key in ("language", "language_current", "start_text",
                        "start_panel", "close", "language_closed",
                        "back_panel"):
                self.assertTrue(UI_TEXT[lang][key].strip(), (lang, key))
            self.assertTrue(UI_TEXT[lang]["language"].startswith("🌐 "))

    def test_repo_link_is_footer_only_in_panel_and_help_home(self):
        link = f'<a href="{REPOSITORY_URL}">'
        for lang, label in (("fa", "NodBird on GitHub"),
                            ("en", "NodBird on GitHub")):
            self.bridge.update_config(
                lambda c, lang=lang: c.__setitem__("ui_language", lang))
            panel = self.bridge.status_text()
            self.assertTrue(panel.startswith("˗ˏˋ 🕶️🪽 <b>𝙽𝚘𝚍𝙱𝚒𝚛𝚍</b> ˎˊ˗\n"))
            self.assertIn("<blockquote>", panel)
            self.assertIn("</blockquote>", panel)
            for text in (self.bridge.status_text(),
                         self.bridge.help_text("home")):
                self.assertEqual(text.count(REPOSITORY_URL), 1)
                self.assertIn(link + label + "</a>", text)
                self.assertTrue(text.rstrip().endswith("</a>"))
                self.assertNotIn("\u2066", text)
                self.assertNotIn("\u2069", text)
            # No extra glass/url button is added for the repository.
            for markup in (self.bridge.panel_markup(),
                           self.bridge.help_markup("home")):
                for button in self.buttons(markup):
                    self.assertNotIn("url", button)
                    self.assertNotIn(REPOSITORY_URL, str(button))

    def test_language_normalization_and_fallback(self):
        self.assertEqual(normalize_language("en-US"), "en")
        self.assertEqual(normalize_language("انگلیسی"), "en")
        self.assertEqual(normalize_language("fa-IR"), "fa")
        self.assertEqual(normalize_language("de"), "fa")
        self.assertEqual(normalize_language(None), "fa")
        self.assertEqual(configured_language("en-US"), "en")
        self.assertEqual(configured_language("fa-IR"), "fa")
        self.assertIsNone(configured_language("de"))
        self.assertIsNone(configured_language(None))
        self.bridge.update_config(
            lambda c: c.__setitem__("ui_language", None))
        self.assertIsNone(self.bridge.config()["ui_language"])
        self.assertIsNone(self.bridge.ui_language_choice())
        self.assertEqual(self.bridge.ui_language(), "fa")
        self.bridge.update_config(
            lambda c: c.__setitem__("ui_language", "invalid"))
        self.assertIsNone(self.bridge.config()["ui_language"])
        self.assertIsNone(self.bridge.ui_language_choice())

    def _unset_language(self):
        self.bridge.update_config(
            lambda c: c.__setitem__("ui_language", None))
        self.api.calls.clear()

    def _last_sent(self):
        sent = [p for m, p in self.api.calls if m == "sendMessage"]
        return sent[-1] if sent else {}

    def test_first_start_language_choice_fa_and_en(self):
        for choice, greeting, panel in (
                ("fa", "سلام", "🎛 پنل کنترل"),
                ("en", "Hi", "🎛 Control panel")):
            with self.subTest(choice=choice):
                self._unset_language()
                update = private_update(10, OWNER, "/start")
                update["message"]["from"]["language_code"] = (
                    "en" if choice == "fa" else "fa")
                self.bridge.process_update(update)
                sent = self._last_sent()
                self.assertIn("Choose language", sent["text"])
                self.assertIn("زبان را انتخاب کن", sent["text"])
                self.assertNotIn("/account", sent["text"])
                buttons = {b["callback_data"]: b["text"]
                           for b in self.buttons(sent["reply_markup"])}
                self.assertEqual(buttons, {
                    "ctl:start-language:fa": "پارسی",
                    "ctl:start-language:en": "English",
                })
                self.assertNotIn("🌐", "".join(buttons.values()))
                self.assertIsNone(self.bridge.config()["ui_language"])

                self.callback(f"ctl:start-language:{choice}")
                self.assertEqual(self.bridge.config()["ui_language"], choice)
                self.assertIn(greeting, self.last_edit()["text"])
                callbacks = [b["callback_data"]
                             for b in self.last_edit_buttons()]
                self.assertEqual(callbacks, ["ctl:panel", "ctl:help"])
                labels = [b["text"] for b in self.last_edit_buttons()]
                self.assertIn(panel, labels)

                self.api.calls.clear()
                self.bridge.process_update(private_update(11, OWNER, "/start"))
                sent = self._last_sent()
                self.assertIn(greeting, sent["text"])
                self.assertNotIn("Choose language", sent["text"])
                self.assertNotIn("/account", sent["text"])
                self.assertEqual(
                    [b["callback_data"]
                     for b in self.buttons(sent["reply_markup"])],
                    ["ctl:panel", "ctl:help"])

    def test_existing_language_preserved_and_invalid_picker(self):
        for choice, greeting in (("fa", "سلام"), ("en", "Hi")):
            with self.subTest(choice=choice):
                self.bridge.update_config(
                    lambda c, choice=choice: c.__setitem__(
                        "ui_language", choice))
                self.api.calls.clear()
                self.bridge.process_update(private_update(12, OWNER, "/start"))
                self.assertIn(greeting, self._last_sent()["text"])
                self.assertNotIn("Choose language", self._last_sent()["text"])
                self.assertEqual(self.bridge.config()["ui_language"], choice)
        self.bridge.update_config(
            lambda c: c.__setitem__("ui_language", "invalid"))
        self.api.calls.clear()
        self.bridge.process_update(private_update(13, OWNER, "/start"))
        self.assertIn("Choose language", self._last_sent()["text"])
        self.assertIsNone(self.bridge.config()["ui_language"])

    def test_first_start_picker_admin_and_ordinary_safe(self):
        self._unset_language()
        self.bridge.update_config(
            lambda c: c.__setitem__("admin_user_ids", [333]))
        self.bridge.process_update(private_update(14, 333, "/start"))
        sent = self._last_sent()
        self.assertNotIn("Choose language", sent["text"])
        self.assertNotIn("start-language", str(sent.get("reply_markup")))
        self.assertIsNone(self.bridge.config()["ui_language"])

        self.api.calls.clear()
        self.callback("ctl:start-language:en", user_id=333, chat_id=333)
        self.assertIsNone(self.bridge.config()["ui_language"])
        answers = [p.get("text", "") for m, p in self.api.calls
                   if m == "answerCallbackQuery"]
        self.assertIn("این دکمه فقط برای مالک است.", answers)

        self.api.calls.clear()
        result = self.bridge.process_update(private_update(15, 222, "/start"))
        self.assertEqual(result, "stranger_dropped")
        self.assertFalse(self.api.calls)
        self.callback("ctl:start-language:en", user_id=222, chat_id=222)
        self.assertFalse(self.api.calls)
        self.assertIsNone(self.bridge.config()["ui_language"])

    def test_first_start_picker_condition_is_cached_and_start_only(self):
        self._unset_language()
        self.bridge.config()  # populate the cached scalar once
        original_config = self.bridge.config

        def forbidden_config():
            raise AssertionError("picker check touched config/file")

        self.bridge.config = forbidden_config
        try:
            self.assertIsNone(self.bridge.ui_language_choice())
            self.assertEqual(self.bridge.ui_language(), "fa")
        finally:
            self.bridge.config = original_config

        # Panel/help render in the fallback language without running
        # the picker condition; only owner /start intercepts.
        calls = []
        original_choice = self.bridge.ui_language_choice

        def counting_choice(cfg=None):
            calls.append(cfg)
            return original_choice(cfg)

        self.bridge.ui_language_choice = counting_choice
        try:
            self.bridge.process_update(private_update(20, OWNER, "/panel"))
            self.assertNotIn("Choose language", self._last_sent()["text"])
            self.bridge.process_update(private_update(21, OWNER, "/help"))
            self.assertNotIn("Choose language", self._last_sent()["text"])
            self.callback("ctl:panel")
            self.assertNotIn("Choose language", self.last_edit()["text"])
            self.callback("ctl:help")
            self.assertNotIn("Choose language", self.last_edit()["text"])

            # Ordinary private, group, and selected-chat messages do
            # not run the picker condition at all.
            self.assertEqual(
                self.bridge.process_update(
                    private_update(22, 222, "hello")),
                "stranger_dropped")
            self.assertEqual(calls, [])
            self.bridge.update_config(lambda c: c["groups"].__setitem__(
                str(GROUP), {"mode": "mention", "title": "Synthetic"}))
            calls.clear()
            group_result = self.bridge.process_update({
                "update_id": 23,
                "message": {
                    "message_id": 23, "date": 1, "text": "hello",
                    "from": {"id": 222, "first_name": "Other"},
                    "chat": {"id": GROUP, "type": "supergroup",
                             "title": "Synthetic"}}})
            self.assertEqual(group_result, "group_context_only")
            self.assertEqual(calls, [])
            self.bridge.process_business_connection(
                {"id": "biz1", "user": {"id": OWNER},
                 "is_enabled": True, "rights": {"can_reply": True}})
            calls.clear()
            selected_result = self.bridge.process_update({
                "update_id": 24,
                "business_message": {
                    "message_id": 24, "date": 1, "text": "hello",
                    "business_connection_id": "biz1",
                    "from": {"id": 222, "first_name": "Customer"},
                    "chat": {"id": 222, "type": "private"}}})
            self.assertEqual(selected_result, "queued_business")
            self.assertEqual(calls, [])
        finally:
            self.bridge.ui_language_choice = original_choice

        # A stale picker tap after the choice exists does not persist
        # again or override the saved language.
        self.callback("ctl:start-language:en")
        self.assertEqual(self.bridge.config()["ui_language"], "en")
        writes = []
        original_update = self.bridge.update_config

        def counting_update(mutator):
            writes.append(1)
            return original_update(mutator)

        self.bridge.update_config = counting_update
        try:
            self.callback("ctl:start-language:fa")
        finally:
            self.bridge.update_config = original_update
        self.assertEqual(writes, [])
        self.assertEqual(self.bridge.config()["ui_language"], "en")

    def test_concise_key_screens_and_catalog_references(self):
        expected_empty = {
            "fa": "<b>✅ تأییدهای در انتظار</b>\n━━━━━━━━━━━━━━\nموردی نیست.",
            "en": "<b>✅ Pending approvals</b>\n━━━━━━━━━━━━━━\nNothing here.",
        }
        for lang in ("fa", "en"):
            with self.subTest(lang=lang):
                self.bridge.set_ui_language(lang)
                text, markup = self.bridge._confirmations_view()
                self.assertEqual(text, expected_empty[lang])
                self.assertNotIn("محدودیت زمانی", text)
                self.assertNotIn("time limit", text.lower())
                callbacks = [b["callback_data"]
                             for b in self.buttons(markup)]
                self.assertEqual(callbacks, ["ctl:panel", "ctl:close"])

                start, start_markup = self.bridge._start_view()
                self.assertEqual(
                    start,
                    "<b>سلام 👋</b>" if lang == "fa" else "<b>Hi 👋</b>")
                self.assertNotIn("/account", start)
                self.assertNotIn("Automation", start)
                self.assertEqual(
                    [b["text"] for b in self.buttons(start_markup)],
                    ["🎛 پنل کنترل", "❓ راهنما"] if lang == "fa"
                    else ["🎛 Control panel", "❓ Help"])
                self.assertEqual(
                    [b["callback_data"]
                     for b in self.buttons(start_markup)],
                    ["ctl:panel", "ctl:help"])
                private_help = self.bridge.help_text("private")
                self.assertNotIn("پیام، عکس، ویس یا فایل بفرست",
                                 private_help)
                self.assertNotIn(
                    "Send a message, photo, voice note, or file",
                    private_help)

                for changes, suffix in (
                        ({"paused": True},
                         "\n⏸ گروه‌ها و چت‌های منتخب متوقف‌اند؛ این چت فعال است." if lang == "fa"
                         else "\n⏸ Groups and selected chats are paused; this chat stays active."),
                        ({"enabled": False},
                         "\n🔴 خاموش است." if lang == "fa"
                         else "\n🔴 Off."),
                        ({"mode": "setup"},
                         "\n⚙️ راه‌اندازی کامل نیست." if lang == "fa"
                         else "\n⚙️ Setup is incomplete.")):
                    self.bridge.update_config(
                        lambda c, changes=changes: c.update(changes))
                    attention, _ = self.bridge._start_view()
                    self.assertTrue(attention.endswith(suffix), attention)
                    self.bridge.update_config(lambda c: c.update(
                        {"mode": "live", "enabled": True,
                         "paused": False}))

                account, account_markup = self.bridge._account_view(
                    "owner", actor_id=OWNER)
                self.assertIn("اتصال تجاری تلگرام" if lang == "fa" else "Chat Automation/Business", account)
                self.assertIn(
                    "ctl:account:help",
                    [b["callback_data"] for b in self.buttons(account_markup)])
                account_help, _ = self.bridge._account_view(
                    "owner", section="help", actor_id=OWNER)
                self.assertIn("Chat Automation", account_help)
                self.assertIn("Chat Automation",
                              self.bridge.help_text("account"))
                # Full help joins the account and selected sections;
                # both carry the account guide standalone, so the
                # combined text must contain it exactly once.
                guide_title = ("راهنمای اتصال حساب" if lang == "fa"
                               else "Account connection guide")
                self.assertEqual(
                    self.bridge.help_text("all").count(guide_title), 1)
                self.assertEqual(
                    self.bridge.help_text("selected").count(guide_title), 1)

                for view in (self.bridge._selected_view(),
                             self.bridge._groups_view(),
                             self.bridge._contexts_view(),
                             self.bridge._destinations_view(),
                             self.bridge.directives_view()):
                    callbacks = [b["callback_data"]
                                 for b in self.buttons(view[1])]
                    self.assertIn("ctl:close", callbacks)
                    self.assertTrue(
                        {"ctl:panel", "dir:panel"} & set(callbacks))
                destinations, _ = self.bridge._destinations_view()
                self.assertEqual(destinations.count("\n"), 2)
                contexts, _ = self.bridge._contexts_view()
                self.assertNotIn("\n\n", contexts)

        source = (Path(__file__).resolve().parents[1] / "bridge.py").read_text(
            encoding="utf-8")
        referenced = set(re.findall(r'self\.t\("([a-z0-9_]+)"', source))
        self.assertTrue(referenced)
        self.assertLessEqual(referenced, set(UI_TEXT["fa"]))
        self.assertLessEqual(referenced, set(UI_TEXT["en"]))

        catalog = json.dumps(UI_TEXT, ensure_ascii=False)
        for stale in ("محدودیت زمانی ندارند", "تا تصمیم تو یا تغییر وضعیت",
                      "settings_intro", "confirmation_expiry",
                      "language_prompt"):
            self.assertNotIn(stale, catalog)
            self.assertNotIn(stale, source)

    def test_panel_and_command_language_toggle(self):
        # The single panel button only opens the submenu; nothing changes yet.
        self.callback("ctl:language")
        self.assertEqual(self.bridge.config()["ui_language"], "fa")
        self.assertIn("🌐 انتخاب زبان پنل", self.last_edit()["text"])
        self.assertIn("زبان فعلی: <b>پارسی</b>", self.last_edit()["text"])
        buttons = {b["callback_data"]: b["text"]
                   for b in self.last_edit_buttons()}
        self.assertEqual(buttons["ctl:language:fa"], "پارسی ✅")
        self.assertEqual(buttons["ctl:language:en"], "English")
        self.assertNotIn("🌐", buttons["ctl:language:fa"])
        self.assertNotIn("🌐", buttons["ctl:language:en"])
        self.assertEqual(buttons["ctl:panel"], "↩️ بازگشت به پنل")
        self.assertEqual(buttons["ctl:language:close"], "✖️ بستن")

        # Choosing an option applies immediately and re-renders the
        # submenu in the new language with the tick moved.
        self.callback("ctl:language:en")
        self.assertEqual(self.bridge.config()["ui_language"], "en")
        self.assertIn("Panel language set to English",
                      self.last_edit()["text"])
        self.assertIn("🌐 Choose panel language", self.last_edit()["text"])
        self.assertIn("Current language: <b>English</b>",
                      self.last_edit()["text"])
        buttons = {b["callback_data"]: b["text"]
                   for b in self.last_edit_buttons()}
        self.assertEqual(buttons["ctl:language:fa"], "پارسی")
        self.assertEqual(buttons["ctl:language:en"], "English ✅")
        self.assertNotIn("🌐", buttons["ctl:language:fa"])
        self.assertEqual(buttons["ctl:panel"], "↩️ Back to panel")
        self.assertEqual(buttons["ctl:language:close"], "✖️ Close")

        # The /language command keeps working alongside the submenu.
        self.bridge.process_update(private_update(2, OWNER, "/language fa"))
        self.assertEqual(self.bridge.config()["ui_language"], "fa")
        self.assertIn("زبان پنل پارسی شد", self.sent_texts()[-1])
        self.bridge.process_update(private_update(3, OWNER, "/lang xx"))
        self.assertEqual(self.bridge.config()["ui_language"], "fa")
        self.assertIn("<code>fa</code> یا <code>en</code>", self.sent_texts()[-1])
        self.bridge.process_update(private_update(4, OWNER, "/language"))
        self.assertIn("زبان پنل: <b>پارسی</b>", self.sent_texts()[-1])
        self.assertIn("/language en", self.sent_texts()[-1])

    def test_command_menu_language_codes(self):
        self.bridge.set_commands()
        menus = [p for m, p in self.api.calls if m == "setMyCommands"]
        self.assertIn("fa", [m.get("language_code") for m in menus])
        self.assertIn("en", [m.get("language_code") for m in menus])
        owner_menus = [m for m in menus
                       if (m.get("scope") or {}).get("chat_id") == OWNER]
        self.assertTrue(owner_menus)
        for menu in owner_menus:
            names = [c["command"] for c in menu["commands"]]
            self.assertIn("language", names)
            self.assertIn("directives", names)

    def test_panel_navigation_structure(self):
        markup = self.bridge.panel_markup()
        rows = markup["inline_keyboard"]
        self.assertLessEqual(len(rows), 6)
        buttons = self.buttons(markup)
        callbacks = [b["callback_data"] for b in buttons]
        # Everyday work first; stored account discoverable on main panel.
        for expected in ("ctl:selected", "ctl:groups", "ctl:account",
                         "ctl:drafts", "ctl:confirmations", "ctl:blocked",
                         "ctl:settings", "ctl:close"):
            self.assertIn(expected, callbacks)
        self.assertEqual(len(callbacks), len(set(callbacks)))
        # One relevant emoji per main-panel button.
        for button in buttons:
            self.assertRegex(button["text"], r"^[^A-Za-z\u0600-\u06FF]+\s")
        # Language/power live in settings: exactly one 🌐 selection
        # button there, no bare option labels anywhere on panel/settings.
        self.assertNotIn("ctl:language", callbacks)
        _text, settings = self.bridge._settings_view()
        sbuttons = self.buttons(settings)
        scallbacks = [b["callback_data"] for b in sbuttons]
        self.assertEqual(scallbacks.count("ctl:language"), 1)
        self.assertNotIn("ctl:language:fa", scallbacks)
        self.assertNotIn("ctl:language:en", scallbacks)
        globe = [b for b in buttons + sbuttons if "🌐" in b["text"]]
        self.assertEqual(len(globe), 1)
        self.assertEqual(globe[0]["callback_data"], "ctl:language")
        self.assertEqual(globe[0]["text"], "🌐 انتخاب زبان پنل")
        labels = [b["text"] for b in buttons + sbuttons]
        for bare in ("پارسی", "پارسی ✅", "English", "English ✅"):
            self.assertNotIn(bare, labels)
        self.assertIn("ctl:off", scallbacks)
        self.assertIn("ctl:panel", scallbacks)
        self.bridge.set_ui_language("en")
        _text, settings = self.bridge._settings_view()
        globe = [b for b in self.buttons(settings) if "🌐" in b["text"]]
        self.assertEqual(len(globe), 1)
        self.assertEqual(globe[0]["text"], "🌐 Choose panel language")
        self.assertEqual(globe[0]["callback_data"], "ctl:language")
        self.assertNotIn("ctl:mode:smart", callbacks)

    def test_language_submenu_back_and_close(self):
        self.callback("ctl:settings")
        callbacks = [b["callback_data"] for b in self.last_edit_buttons()]
        self.assertIn("ctl:language", callbacks)
        self.callback("ctl:language")
        self.callback("ctl:panel")
        callbacks = [b["callback_data"] for b in self.last_edit_buttons()]
        self.assertIn("ctl:settings", callbacks)
        self.assertNotIn("ctl:language", callbacks)
        self.assertNotIn("ctl:language:fa", callbacks)
        self.assertEqual(self.bridge.config()["ui_language"], "fa")

        self.callback("ctl:language")
        self.callback("ctl:language:close")
        self.assertEqual(self.last_edit()["text"], "انتخاب زبان بسته شد.")
        self.assertEqual(
            self.last_edit()["reply_markup"], {"inline_keyboard": []})
        self.assertEqual(self.bridge.config()["ui_language"], "fa")

    def test_language_callbacks_owner_only_reauthorization(self):
        # Ordinary user: complete silence, no open and no change.
        self.callback("ctl:language:en", user_id=222, chat_id=OWNER)
        self.assertEqual(self.bridge.config()["ui_language"], "fa")
        self.assertFalse([1 for m, p in self.api.calls
                          if m in ("answerCallbackQuery", "editMessageText")])

        # Admin: answered as owner-only, still no change.
        self.bridge.update_config(
            lambda c: c.__setitem__("admin_user_ids", [333]))
        self.callback("ctl:language", user_id=333, chat_id=OWNER)
        self.callback("ctl:language:en", user_id=333, chat_id=OWNER)
        self.assertEqual(self.bridge.config()["ui_language"], "fa")
        answers = [p.get("text", "") for m, p in self.api.calls
                   if m == "answerCallbackQuery"]
        self.assertIn("این دکمه فقط برای مالک است.", answers)
        self.assertFalse([1 for m, p in self.api.calls
                          if m == "editMessageText"])

        # Owner tapping a stale submenu after ownership moved: the
        # tap-time re-check drops the former owner silently.
        self.bridge.update_config(
            lambda c: c.__setitem__("owner_user_id", 444))
        self.api.calls.clear()
        self.callback("ctl:language:en", user_id=OWNER, chat_id=OWNER)
        self.assertEqual(self.bridge.config()["ui_language"], "fa")
        self.assertFalse([1 for m, p in self.api.calls
                          if m in ("answerCallbackQuery", "editMessageText")])

    def test_pagination_views(self):
        chats = {str(200 + i): {"name": f"Chat {i}"} for i in range(9)}
        self.bridge.update_config(
            lambda c: c.__setitem__("business_chats", chats))
        text, markup = self.bridge._selected_view(page=1)
        self.assertIn("صفحه ۲ از ۲", text)
        callbacks = [b.get("callback_data") for row in markup["inline_keyboard"]
                     for b in row]
        self.assertIn("ctl:selected:page:0", callbacks)
        self.callback("ctl:selected:page:0")
        self.assertIn("صفحه ۱ از ۲", self.last_edit()["text"])

        groups = {str(-1000 - i): {"mode": "reply", "title": f"G{i}"}
                  for i in range(9)}
        self.bridge.update_config(lambda c: c.__setitem__("groups", groups))
        text, markup = self.bridge._groups_view(page=1)
        self.assertIn("صفحه ۲ از ۲", text)

        for i in range(9):
            self.bridge.add_context(
                300 + i, {"from_name": "User", "role": "other",
                          "text": "hello"}, surface="admin_private")
        text, markup = self.bridge._contexts_view(page=1)
        self.assertIn("صفحه ۲ از ۲", text)

        public = [{"name": f"D{i}", "label": f"D{i}", "access": "عضو است",
                   "chat_id": -2000 - i, "approval": "approved"}
                  for i in range(9)]
        self.assertIn("صفحه ۲ از ۲",
                      self.bridge._destinations_text(public, page=1))

    def test_groupmode_confirmation_shows_requested_mode(self):
        self.bridge.update_config(lambda c: c.__setitem__(
            "groups", {str(GROUP): {"mode": "reply", "title": "Synthetic"}}))
        for mode, label in (("ambient", "فعال اما محافظه‌کارانه"),
                            ("active", "فعال حداکثری")):
            self.api.calls.clear()
            self.bridge.process_message({}, {
                "message_id": 5, "date": 1, "text": f"/groupmode {mode}",
                "from": {"id": OWNER, "first_name": "Owner"},
                "chat": {"id": GROUP, "type": "supergroup",
                         "title": "Synthetic"}})
            text = self.sent_texts()[-1]
            self.assertIn(f"/groupmode {mode} confirm", text)
            self.assertIn(label, text)

    def test_help_command_detail_and_nearest_match(self):
        self.bridge.process_update(private_update(2, OWNER, "/help language"))
        self.assertIn("/language", self.sent_texts()[-1])
        self.bridge.process_update(private_update(3, OWNER, "/help languge"))
        self.assertIn("/language", self.sent_texts()[-1])

    def test_expired_confirmation_gives_next_step(self):
        self.callback("ctl:off:confirm:deadbeefcafe")
        self.assertIn("این تأیید معتبر نیست", self.last_edit()["text"])
        self.assertTrue(self.bridge.config()["enabled"])

    def test_single_context_clear_requires_confirmation(self):
        self.bridge.add_context(
            OWNER, {"from_name": "Owner", "role": "owner", "text": "hello"},
            surface="owner_private")
        self.callback(f"ctxclear:owner_private:{OWNER}")
        self.assertTrue(self.bridge.context_index())
        prompt = self.last_edit()
        self.assertIn("تعداد:", prompt["text"])
        confirm = [b["callback_data"]
                   for row in prompt["reply_markup"]["inline_keyboard"]
                   for b in row
                   if b["callback_data"].startswith("ctxclearconfirm:")][0]
        self.callback(confirm)
        self.assertFalse(self.bridge.context_index())

    def test_button_reauthorization_after_owner_change(self):
        self.bridge.update_config(
            lambda c: c.__setitem__("owner_user_id", 222))
        self.callback("ctl:pause", user_id=OWNER, chat_id=OWNER)
        self.assertFalse(self.bridge.config().get("paused"))
        # Former owner is now ordinary: complete silence, no action.
        self.assertFalse([1 for m, p in self.api.calls
                          if m in ("answerCallbackQuery", "editMessageText")])

    def test_approval_error_has_no_raw_exception(self):
        def boom(*args, **kwargs):
            raise RuntimeError("secret-internal-detail")
        self.bridge.decide_file_request = boom
        self.callback("file:abc123:approve")
        self.assertNotIn("secret-internal-detail", self.last_edit()["text"])
        self.assertIn("دوباره تلاش کن", self.last_edit()["text"])

    def test_file_approval_card_concise_and_state_change_invalidates(self):
        self.bridge.update_config(lambda c: c.__setitem__(
            "groups", {str(GROUP): {"mode": "reply", "title": "Synthetic"}}))
        target = Path(self.tmp.name) / "note.txt"
        target.write_text("synthetic")
        self.bridge._check_sendable_file = lambda *a, **k: None
        record = {"id": "rec1", "tier": "group_public", "chat_id": GROUP,
                  "from_name": "Synthetic User", "where": "Synthetic"}
        result = self.bridge._request_file_approval(
            record, target, "", None)
        self.assertTrue(result["ok"])
        card = self.sent_texts()[-1]
        self.assertIn("گیرنده:", card)
        self.assertNotIn("محدودیت زمانی", card)
        self.assertIn("تأیید یک‌بارمصرف برای همین فایل، hash و مقصد است.", card)
        self.assertIn(str(target), card)
        # Underlying group mode changes: approval invalidates, no send.
        self.bridge.update_config(lambda c: c["groups"][str(GROUP)].__setitem__(
            "mode", "off"))
        notice = self.bridge.decide_file_request(
            result["approval_id"], "approve")
        self.assertNotIn("وضعیت زیرین", notice)
        self.assertIn("دوباره درخواست بده", notice)

    def test_doctor_named_failures(self):
        report = self.bridge.doctor()
        checks = {item["check"]: item for item in report["checks"]}
        self.assertIn("code", checks["owner"])
        self.assertIn("symptom", checks["owner"])
        self.assertIn("cause", checks["owner"])
        self.assertIn("fix", checks["owner"])
        self.assertNotIn(str(OWNER), json.dumps(report))

    def test_utf16_splitting(self):
        text = "😀" * 3000
        chunks = []
        remaining = text
        while self.bridge._utf16_len(remaining) > 4096:
            cut = self.bridge._utf16_cut_index(remaining, 4096)
            chunks.append(remaining[:cut])
            remaining = remaining[cut:]
        chunks.append(remaining)
        self.assertTrue(all(self.bridge._utf16_len(c) <= 4096
                            for c in chunks))
        self.assertEqual("".join(chunks), text)
        self.bridge.send_text_raw(OWNER, text)
        sent = [p["text"] for m, p in self.api.calls if m == "sendMessage"]
        self.assertTrue(all(self.bridge._utf16_len(c) <= 4096 for c in sent))


if __name__ == "__main__":
    unittest.main()
