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

OWNER = 111
ADMIN = 222
ORDINARY = 333
GROUP = -1001
SECRET_DIRECTIVE = "دستور محرمانه آزمایشی <b>مالک</b>"
EXAMPLE_PRIVATE_VALUE = "راز فقط در پی‌وی مالک درباره پروژه آلفا"


def group_update(update_id, user_id, text, *, is_bot=False):
    return {"update_id": update_id, "message": {
        "message_id": update_id, "date": 1, "text": text,
        "from": {"id": user_id, "first_name": "User", "is_bot": is_bot},
        "chat": {"id": GROUP, "type": "supergroup", "title": "گروه تست"}}}


def business_update(update_id, user_id, text, chat_id=ORDINARY):
    return {"update_id": update_id, "business_message": {
        "message_id": update_id, "date": int(time.time()), "text": text,
        "business_connection_id": "biz1",
        "from": {"id": user_id, "first_name": "Customer"},
        "chat": {"id": chat_id, "type": "private"}}}


class BridgeRegressionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.api = FakeAPI()
        self.bridge = Bridge(Path(self.tmp.name), api=self.api)
        self.bridge.set_owner(OWNER, notify=False)
        self.bridge.update_config(lambda cfg: cfg.update({
            "admin_user_ids": [ADMIN],
            "bot_id": 999,
            "bot_username": "muse_test_bot",
            "groups": {str(GROUP): {"mode": "ambient", "title": "گروه تست"}},
        }))
        self.bridge.process_business_connection({
            "id": "biz1", "user": {"id": OWNER}, "is_enabled": True,
            "rights": {"can_reply": True}})

    def tearDown(self):
        self.tmp.cleanup()

    def sent(self, chat_id=None):
        return [payload for method, payload in self.api.calls
                if method == "sendMessage"
                and (chat_id is None or payload.get("chat_id") == chat_id)]

    def buttons(self, payload):
        return [button
                for row in (payload.get("reply_markup") or {}).get(
                    "inline_keyboard", [])
                for button in row]

    def callback(self, data, callback_id, user_id=OWNER, chat_id=OWNER,
                 chat_type="private", is_bot=False):
        self.bridge.process_callback({
            "id": callback_id,
            "from": {"id": user_id, "is_bot": is_bot},
            "data": data,
            "message": {"message_id": 77,
                        "chat": {"id": chat_id, "type": chat_type}}})

    def seed_directives(self):
        self.bridge.add_owner_directive_direct(
            SECRET_DIRECTIVE, scope="global")
        self.bridge.add_owner_directive_direct(
            "دستور مخصوص گروه", scope="chat", chat_id=GROUP)
        self.bridge.add_owner_directive_direct(
            "دستور مخصوص چت منتخب", scope="chat", chat_id=ORDINARY)
        return self.bridge.list_owner_directives()

    def test_version_panel_help_and_owner_command_menu(self):
        self.assertEqual(VERSION, "1.0.1")
        self.assertEqual(self.bridge.status()["version"], "1.0.1")
        callbacks = {button["callback_data"]
                     for row in self.bridge.panel_markup()["inline_keyboard"]
                     for button in row}
        self.assertIn("ctl:directives", callbacks)
        self.assertIn("/directives", self.bridge.help_text("home"))
        self.assertIn("/directives add global", self.bridge.help_text("commands"))
        self.assertIn("/directives clear chat|global|all",
                      self.bridge.help_text("commands"))

        self.bridge.set_commands()
        menus = [payload for method, payload in self.api.calls
                 if method == "setMyCommands"]
        owner_menus = [menu for menu in menus
                       if (menu.get("scope") or {}).get("chat_id") == OWNER]
        self.assertTrue(owner_menus)
        for owner_menu in owner_menus:
            self.assertIn("directives",
                          [item["command"] for item in owner_menu["commands"]])
        for menu in menus:
            if menu not in owner_menus:
                self.assertNotIn(
                    "directives",
                    [item["command"] for item in menu["commands"]])

    def test_command_add_list_edit_delete_and_clear_scopes(self):
        result = self.bridge.process_update(
            private_update(2, OWNER, "/directives"))
        self.assertEqual(result, "owner_command")
        self.assertIn("موردی نیست.", self.sent(OWNER)[-1]["text"])
        self.assertEqual(self.bridge.pending()["total_unhandled"], 0)

        self.bridge.process_update(private_update(
            3, OWNER, f"/directives add global {SECRET_DIRECTIVE}"))
        self.bridge.process_update(private_update(
            4, OWNER, f"/directives add chat {GROUP} دستور گروه"))
        self.bridge.process_update(private_update(
            5, OWNER, "/directives add here دستور همین پی‌وی"))
        items = self.bridge.list_owner_directives()
        self.assertEqual([item["scope"] for item in items],
                         ["global", "chat", "chat"])
        self.assertEqual(items[1]["chat_id"], GROUP)
        self.assertEqual(items[2]["chat_id"], OWNER)

        self.bridge.process_update(private_update(6, OWNER, "/directives list"))
        listing = self.sent(OWNER)[-1]
        self.assertIn("🌐 سراسری", listing["text"])
        self.assertIn("گروه «گروه تست»", listing["text"])
        self.assertIn(str(GROUP), listing["text"])
        self.assertIn("&lt;b&gt;مالک&lt;/b&gt;", listing["text"])
        self.assertNotIn(SECRET_DIRECTIVE, listing["text"])
        self.assertTrue(all(len(button["callback_data"].encode()) <= 64
                            for button in self.buttons(listing)))

        self.bridge.process_update(private_update(
            7, OWNER, "/directives edit 2 دستور گروه ویرایش‌شده"))
        self.assertEqual(self.bridge.list_owner_directives()[1]["text"],
                         "دستور گروه ویرایش‌شده")
        directive_id = self.bridge.list_owner_directives()[0]["id"]
        self.bridge.process_update(private_update(
            8, OWNER, f"/directives edit {directive_id} دستور سراسری تازه"))
        self.assertEqual(self.bridge.list_owner_directives()[0]["text"],
                         "دستور سراسری تازه")
        self.bridge.process_update(private_update(
            9, OWNER, "/directives delete ۳"))
        self.assertEqual(len(self.bridge.list_owner_directives()), 2)

        # Clear without confirm only prompts; cancel keeps the registry.
        self.bridge.process_update(private_update(
            10, OWNER, "/directives clear chat"))
        prompt = self.sent(OWNER)[-1]
        cancel = [button["callback_data"] for button in self.buttons(prompt)
                  if button["callback_data"].startswith("dir:clearcancel:")][0]
        self.callback(cancel, "cb-clear-cancel")
        self.assertEqual(len(self.bridge.list_owner_directives()), 2)

        # A fresh prompt can confirm; replaying it cannot clear again.
        self.bridge.process_update(private_update(
            11, OWNER, "/directives clear chat"))
        prompt = self.sent(OWNER)[-1]
        confirm = [button["callback_data"] for button in self.buttons(prompt)
                   if button["callback_data"].startswith("dir:clearconfirm:")][0]
        self.callback(confirm, "cb-clear-confirm")
        self.assertEqual([item["scope"] for item in
                          self.bridge.list_owner_directives()], ["global"])
        self.bridge.add_owner_directive_direct(
            "دستور چت تازه", scope="chat", chat_id=GROUP)
        self.callback(confirm, "cb-clear-replay")
        self.assertEqual(len(self.bridge.list_owner_directives()), 2)

        self.bridge.process_update(private_update(
            12, OWNER, "/directives clear global confirm"))
        self.assertEqual([item["scope"] for item in
                          self.bridge.list_owner_directives()], ["chat"])
        self.bridge.process_update(private_update(
            13, OWNER, "/directives clear all confirm"))
        self.assertEqual(self.bridge.list_owner_directives(), [])
        stored = json.loads((Path(self.tmp.name) / "state" /
                             "owner_directives.json").read_text())
        self.assertEqual(stored, [])

    def test_clear_specific_chat_by_command(self):
        self.seed_directives()
        self.bridge.process_update(private_update(
            20, OWNER, f"/directives clear chat {GROUP} confirm"))
        remaining = self.bridge.list_owner_directives()
        self.assertEqual(len(remaining), 2)
        self.assertNotIn(GROUP, [item.get("chat_id") for item in remaining])

    def test_panel_pagination_delete_clear_and_back(self):
        for index in range(9):
            self.bridge.add_owner_directive_direct(
                f"دستور شماره {index + 1} " + "x" * 300, scope="global")
        text, markup = self.bridge.directives_view(0)
        self.assertLessEqual(len(text), 4040)
        callbacks = [button["callback_data"]
                     for row in markup["inline_keyboard"] for button in row]
        self.assertIn("dir:list:1", callbacks)
        self.assertIn("dir:clear:chat", callbacks)
        self.assertIn("dir:clear:global", callbacks)
        self.assertIn("dir:clear:all", callbacks)
        self.assertIn("dir:panel", callbacks)
        self.assertTrue(all(len(data.encode()) <= 64 for data in callbacks))

        self.callback("ctl:directives", "cb-open")
        edits = [payload for method, payload in self.api.calls
                 if method == "editMessageText"]
        self.assertIn("دستورهای پایدار مالک", edits[-1]["text"])

        # Regression: a generated directive ID may contain only digits;
        # it must still be treated as an ID, not a list position.
        stored_path = Path(self.tmp.name) / "state" / "owner_directives.json"
        stored = json.loads(stored_path.read_text())
        stored[0]["id"] = "123456789012"
        stored_path.write_text(json.dumps(stored))
        first_id = self.bridge.list_owner_directives()[0]["id"]
        self.callback(f"dir:del:{first_id}:0", "cb-delete")
        # Irreversible delete now asks for scoped confirmation first.
        self.assertEqual(len(self.bridge.list_owner_directives()), 9)
        prompt = [payload for method, payload in self.api.calls
                  if method == "editMessageText"][-1]
        self.assertIn("تعداد: ۱ دستور", prompt["text"])
        confirm = [button["callback_data"] for button in self.buttons(prompt)
                   if button["callback_data"].startswith("dir:delconfirm:")][0]
        self.callback(confirm, "cb-delete-confirm")
        self.assertEqual(len(self.bridge.list_owner_directives()), 8)
        self.callback(f"dir:del:{first_id}:0", "cb-delete-stale")
        self.assertEqual(len(self.bridge.list_owner_directives()), 8)
        edits = [payload for method, payload in self.api.calls
                 if method == "editMessageText"]
        self.assertIn("دیگر در فهرست نیست", edits[-1]["text"])

        self.callback("dir:clear:all", "cb-clear-prompt")
        # Prompt edits the directives message in place, no new message.
        prompt = [payload for method, payload in self.api.calls
                  if method == "editMessageText"][-1]
        confirm = [button["callback_data"] for button in self.buttons(prompt)
                   if button["callback_data"].startswith("dir:clearconfirm:")][0]
        self.callback(confirm, "cb-clear-all")
        self.assertEqual(self.bridge.list_owner_directives(), [])

        self.callback("dir:panel", "cb-back")
        edits = [payload for method, payload in self.api.calls
                 if method == "editMessageText"]
        panel_callbacks = {
            button["callback_data"]
            for row in edits[-1]["reply_markup"]["inline_keyboard"]
            for button in row}
        self.assertIn("ctl:directives", panel_callbacks)

        calls_before = len(self.api.calls)
        self.callback("dir:unknown:thing", "cb-unknown")
        new_methods = [method for method, _ in self.api.calls[calls_before:]]
        self.assertIn("answerCallbackQuery", new_methods)
        self.assertNotIn("editMessageText", new_methods)

    def test_non_owners_cannot_list_or_mutate_directives(self):
        self.seed_directives()
        before = self.bridge.list_owner_directives()

        # Admin private chat: deterministic owner-only answer, no queue.
        result = self.bridge.process_update(
            private_update(30, ADMIN, "/directives delete 1"))
        self.assertEqual(result, "admin_command")
        self.assertEqual(self.bridge.pending()["total_unhandled"], 0)
        self.assertNotIn("محرمانه", self.sent(ADMIN)[-1]["text"])

        # Ordinary private chat is dropped before any reply/queue.
        calls_before = len(self.api.calls)
        result = self.bridge.process_update(
            private_update(31, ORDINARY, "/directives"))
        self.assertEqual(result, "stranger_dropped")
        self.assertEqual(len(self.api.calls), calls_before)

        # Ordinary/admin/bot group commands never queue or disclose.
        for update_id, user_id, is_bot in (
                (32, ORDINARY, False), (33, ADMIN, False),
                (34, 555, True)):
            result = self.bridge.process_update(group_update(
                update_id, user_id, "/directives delete 1",
                is_bot=is_bot))
            self.assertEqual(result, "directives_denied")
        self.assertEqual(self.bridge.pending()["total_unhandled"], 0)
        self.assertFalse(any("محرمانه" in payload.get("text", "")
                             for payload in self.sent(GROUP)))

        # Selected-chat participant: context only, no queue or reply.
        result = self.bridge.process_update(
            business_update(35, ORDINARY, "/directives"))
        self.assertEqual(result, "directives_denied")
        self.assertEqual(self.bridge.pending()["total_unhandled"], 0)
        self.assertFalse(any("محرمانه" in payload.get("text", "")
                             for payload in self.sent(ORDINARY)))

        # Callbacks: admin is answered, ordinary/bot get silence; the
        # registry is untouched in every case.
        first_id = before[0]["id"]
        self.callback(f"dir:del:{first_id}:0", "cb-admin",
                      user_id=ADMIN, chat_id=ADMIN)
        self.assertIn("answerCallbackQuery",
                      [method for method, _ in self.api.calls])
        calls_before = len(self.api.calls)
        self.callback(f"dir:del:{first_id}:0", "cb-ordinary",
                      user_id=ORDINARY, chat_id=ORDINARY)
        self.callback(f"dir:del:{first_id}:0", "cb-bot",
                      user_id=555, chat_id=OWNER, is_bot=True)
        self.callback(f"dir:del:{first_id}:0", "cb-owner-group",
                      user_id=OWNER, chat_id=GROUP, chat_type="supergroup")
        self.assertEqual(self.bridge.list_owner_directives(), before)
        # Only the owner-in-group callback gets an answerCallbackQuery.
        new_methods = [method for method, _ in self.api.calls[calls_before:]]
        self.assertEqual(new_methods, ["answerCallbackQuery"])

    def test_owner_in_group_or_selected_gets_list_only_privately(self):
        self.seed_directives()
        result = self.bridge.process_update(
            group_update(40, OWNER, "/directives"))
        self.assertEqual(result, "owner_directives_private")
        self.assertIn("محرمانه", self.sent(OWNER)[-1]["text"])
        self.assertNotIn("محرمانه", self.sent(GROUP)[-1]["text"])
        self.assertEqual(self.bridge.pending()["total_unhandled"], 0)

        result = self.bridge.process_update(
            business_update(41, OWNER, "/ask /directives"))
        self.assertEqual(result, "owner_directives_private")
        self.assertIn("محرمانه", self.sent(OWNER)[-1]["text"])
        self.assertFalse(any("محرمانه" in payload.get("text", "")
                             for payload in self.sent(ORDINARY)))
        self.assertEqual(self.bridge.pending()["total_unhandled"], 0)

    def test_one_way_context_flow(self):
        self.seed_directives()
        seeds = [
            ("owner_private", OWNER, EXAMPLE_PRIVATE_VALUE),
            ("admin_private", ADMIN, "موضوع آلفا در پی‌وی ادمین"),
            ("group_public", GROUP, "موضوع آلفا در گروه کاربر عادی"),
            ("business_private", ORDINARY, "موضوع آلفا در چت کاربر عادی"),
        ]
        for index, (surface, chat_id, text) in enumerate(seeds, start=1):
            self.bridge.add_context(chat_id, {
                "from_name": "شخص", "role": "other", "text": text,
                "from_id": 444, "message_id": index}, surface=surface)

        # Upward: owner-private work may connect lower-access chats.
        self.bridge.process_update(private_update(
            50, OWNER, "موضوع آلفا در چت‌های دیگر چه بود؟"))
        owner_record = self.bridge.pending(
            tier="owner_private")["records"][-1]
        owner_result = self.bridge.context_search(
            owner_record["id"], "آلفا")
        owner_text = "\n".join(
            entry["text"] for group in owner_result["results"]
            for entry in group["entries"])
        self.assertIn("گروه کاربر عادی", owner_text)
        self.assertIn("چت کاربر عادی", owner_text)

        # Downward is closed for admin, group and selected chat: neither
        # injected context nor context-search contains owner-private data.
        cases = [
            (private_update(51, ADMIN, "موضوع آلفا چیست؟"), "admin_private"),
            (group_update(52, ORDINARY, "@muse_test_bot موضوع آلفا چیست؟"),
             "group_public"),
            (business_update(53, ORDINARY, "موضوع آلفا چیست؟"),
             "business_private"),
        ]
        for update, tier in cases:
            self.bridge.process_update(update)
            record = self.bridge.pending(tier=tier)["records"][-1]
            injected = "\n".join(
                str(item.get("text") or "")
                for item in record.get("context") or [])
            result = self.bridge.context_search(record["id"], "آلفا")
            searched = "\n".join(
                entry["text"] for group in result["results"]
                for entry in group["entries"])
            self.assertNotIn(EXAMPLE_PRIVATE_VALUE, injected)
            self.assertNotIn(EXAMPLE_PRIVATE_VALUE, searched)
            self.assertNotIn("پی‌وی مالک", searched)

        # A global directive still shapes a group reply record, but the
        # management list/text is not disclosed on that surface (covered
        # above); the record carries only the behaviour instruction.
        group_record = self.bridge.pending(tier="group_public")["records"][-1]
        self.assertTrue(any(
            item["text"] == SECRET_DIRECTIVE
            for item in group_record.get("owner_directives") or []))

    def test_protocol_documents_on_demand_one_way_context(self):
        protocol = (Path(__file__).resolve().parents[1] /
                    "AGENT_PROTOCOL.md").read_text()
        self.assertIn("Cross-chat context is on demand, never routine",
                      protocol)
        self.assertIn("Information flow is\n    one-way", protocol)
        self.assertIn("must never read, attach, quote, paraphrase",
                      protocol)
        self.assertIn("Deliver a private owner answer only to the",
                      protocol)
        self.assertIn("owner_authorized", protocol)
        self.assertIn("--public-text", protocol)
        self.assertIn("Directive management from", protocol)
        # Natural language is the creation path; command/buttons are
        # only management tools. Scope is inferred, one-offs stay
        # one-off, and cancellation/change need no slash command.
        self.assertIn("does not need a slash command or a", protocol)
        self.assertIn("only management,", protocol)
        self.assertIn("repeated", protocol)
        self.assertIn("global scope", protocol)
        self.assertIn("--scope chat|global", protocol)
        self.assertIn("default to the current chat rather than global",
                      protocol)
        self.assertIn("must not be turned into a standing directive",
                      protocol)
        self.assertIn("Natural-language cancellation and change also work",
                      protocol)
        self.assertIn("does not need a slash command",
                      protocol)


if __name__ == "__main__":
    unittest.main()
