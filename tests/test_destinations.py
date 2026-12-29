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
BOT = 999


class DestinationAPI(FakeAPI):
    def __init__(self):
        super().__init__()
        self.members = {}
        self.chats = {}

    def call(self, method, payload=None, timeout=35):
        payload = payload or {}
        if method == "getChatMember":
            self.calls.append((method, payload))
            member = self.members.get(payload.get("chat_id"))
            if isinstance(member, Exception):
                raise member
            return member or {"status": "member",
                              "user": {"id": payload.get("user_id")}}
        if method == "getChat":
            self.calls.append((method, payload))
            chat = self.chats.get(payload.get("chat_id"))
            if isinstance(chat, Exception):
                raise chat
            if chat:
                return chat
            return {"id": payload.get("chat_id"), "type": "supergroup",
                    "title": "چت"}
        return super().call(method, payload, timeout)


class DestinationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.api = DestinationAPI()
        self.bridge = Bridge(Path(self.tmp.name), api=self.api)
        self.bridge.set_owner(OWNER, notify=False)
        self.bridge.update_config(lambda c: c.update(
            {"bot_id": BOT, "bot_username": "muse_test_bot"}))
        self._cb = 0
        self._upd = 10

    def tearDown(self):
        self.tmp.cleanup()

    def owner_record(self, text="انجام بده"):
        self._upd += 1
        self.bridge.process_update(private_update(self._upd, OWNER, text))
        return f"{self._upd}:{self._upd}"

    def callback(self, data, user_id=OWNER, chat_id=OWNER,
                 chat_type="private"):
        self._cb += 1
        self.bridge.process_callback({
            "id": f"cb-{self._cb}",
            "from": {"id": user_id, "is_bot": False},
            "data": data,
            "message": {"message_id": 77,
                        "chat": {"id": chat_id, "type": chat_type}}})

    def buttons(self, payload):
        markup = payload.get("reply_markup") or payload
        return [b for row in markup.get("inline_keyboard", [])
                for b in row]

    def choice_buttons(self):
        for method, payload in reversed(self.api.calls):
            if method == "sendMessage" and any(
                    b["callback_data"].startswith("tgt:")
                    for b in self.buttons(payload)):
                return payload, self.buttons(payload)
        raise AssertionError("no target choice prompt")

    def add_group(self, chat_id=-1001, title="گروه الف", status="administrator",
                  **perms):
        cfg = self.bridge.config()
        groups = dict(cfg.get("groups") or {})
        groups[str(chat_id)] = {"mode": "ambient", "title": title}
        self.bridge.update_config(lambda c: c.__setitem__("groups", groups))
        member = {"status": status, "user": {"id": BOT}}
        member.update(perms)
        self.api.members[chat_id] = member
        self.api.chats[chat_id] = {
            "id": chat_id, "type": "supergroup", "title": title}

    def add_channel(self, chat_id=-1009, title="کانال من",
                    status="administrator", **perms):
        known = dict(self.bridge.config().get("known_chats") or {})
        known[str(chat_id)] = {"type": "channel", "title": title,
                               "username": "mychan"}
        self.bridge.update_config(
            lambda c: c.__setitem__("known_chats", known))
        member = {"status": status, "user": {"id": BOT},
                  "can_post_messages": True, "can_edit_messages": True,
                  "can_change_info": True}
        member.update(perms)
        self.api.members[chat_id] = member
        self.api.chats[chat_id] = {
            "id": chat_id, "type": "channel", "title": title,
            "username": "mychan"}

    def connect_business(self, chats):
        self.bridge.process_business_connection(
            {"id": "biz1", "user": {"id": OWNER}, "is_enabled": True,
             "rights": {"can_reply": True}})
        self.bridge.update_config(
            lambda c: c.__setitem__("business_chats", chats))
        self.bridge._sync_destinations()

    # --- registry + readable access list ---
    def test_registry_and_access_list(self):
        self.add_group(-1001, "گروه الف", can_change_info=True,
                       can_pin_messages=True)
        self.add_group(-1002, "گروه ب", status="member")
        self.add_channel()
        self.connect_business({
            "333": {"name": "کاربر نمونه (@example_user)", "username": "sample_name",
                    "last_other_at": int(time.time())}})
        record_id = self.owner_record("کجاها ادمینی؟")
        result = self.bridge.destinations_list(record_id)
        by_id = {d["chat_id"]: d for d in result["destinations"]}
        self.assertEqual(by_id[-1001]["status"], "administrator")
        self.assertEqual(by_id[-1002]["status"], "member")
        self.assertEqual(by_id[-1009]["kind"], "channel")
        self.assertEqual(by_id[333]["status"], "selected")
        text = result["text"]
        for name in ("گروه الف", "گروه ب", "کانال من", "کاربر نمونه"):
            self.assertIn(name, text)
        self.assertIn("ادمین است", text)
        self.assertIn("دسترسی پاسخ دارد", text)
        self.assertIn("شناسه: <code>-1001</code>", text)
        # Registry persists metadata only, no conversation text.
        raw = (self.bridge.state / "destinations.json").read_text()
        self.assertNotIn("کجاها ادمینی", raw)
        # Panel view + owner command render the same list.
        view, markup = self.bridge._destinations_view()
        self.assertIn("کانال من", view)
        self.assertTrue(any(b["callback_data"] == "ctl:destinations:refresh"
                            for b in self.buttons(markup)))
        self.api.calls.clear()
        self.bridge.owner_command({"text": "/destinations",
                                   "chat": {"id": OWNER}})
        sent = [p["text"] for m, p in self.api.calls if m == "sendMessage"]
        self.assertTrue(any("گروه الف" in t for t in sent))

    def test_non_owner_cannot_list_destinations(self):
        self.add_group()
        self.bridge.update_config(
            lambda c: c.__setitem__("admin_user_ids", [222]))
        self.bridge.process_update(private_update(50, 222, "کجاها ادمینی؟"))
        admin_record = [r for r in self.bridge.pending()["records"]
                        if r["tier"] == "admin_private"][0]
        with self.assertRaises(ValueError):
            self.bridge.destinations_list(admin_record["id"])

    def test_membership_updates_channel_trust_and_loss(self):
        # Stranger adds the bot to a channel: known, but not trusted
        # for implicit inference.
        self.bridge.process_update({"update_id": 1, "my_chat_member": {
            "chat": {"id": -1010, "type": "channel", "title": "کانال غریبه"},
            "from": {"id": 555},
            "new_chat_member": {"status": "administrator",
                                "user": {"id": BOT},
                                "can_post_messages": True}}})
        entry = self.bridge._sync_destinations()["-1010"]
        self.assertFalse(entry["trusted"])
        self.assertEqual(
            self.bridge._implicit_candidates("send-text"), [])
        # Owner adds the bot: trusted destination.
        self.bridge.process_update({"update_id": 2, "my_chat_member": {
            "chat": {"id": -1011, "type": "channel", "title": "کانال مالک"},
            "from": {"id": OWNER},
            "new_chat_member": {"status": "administrator",
                                "user": {"id": BOT},
                                "can_post_messages": True,
                                "can_change_info": True}}})
        entry = self.bridge._sync_destinations()["-1011"]
        self.assertTrue(entry["trusted"])
        self.assertEqual(
            [e["chat_id"] for e in
             self.bridge._implicit_candidates("send-text")], [-1011])
        # Demotion then removal are reflected immediately.
        self.bridge.process_update({"update_id": 3, "chat_member": {
            "chat": {"id": -1011, "type": "channel", "title": "کانال مالک"},
            "from": {"id": OWNER},
            "new_chat_member": {"status": "member",
                                "user": {"id": BOT}}}})
        self.assertEqual(
            self.bridge._sync_destinations()["-1011"]["status"], "member")
        self.assertEqual(
            self.bridge._implicit_candidates("send-text"), [])
        self.bridge.process_update({"update_id": 4, "my_chat_member": {
            "chat": {"id": -1011, "type": "channel", "title": "کانال مالک"},
            "from": {"id": OWNER},
            "new_chat_member": {"status": "kicked",
                                "user": {"id": BOT}}}})
        entry = self.bridge._sync_destinations()["-1011"]
        self.assertEqual(entry["status"], "kicked")
        self.assertFalse(entry["trusted"])

    def test_verify_lost_access_exact_error(self):
        self.add_group(-1001, "گروه الف", can_pin_messages=True)
        self.api.members[-1001] = TelegramError(
            "Bad Request: bot was kicked from the supergroup chat",
            code=400)
        record_id = self.owner_record("پیام رو پین کن")
        with self.assertRaises(ValueError) as ctx:
            self.bridge.action_record(
                record_id, "pin", message_id=42, target_ref="-1001")
        self.assertIn("گروه الف", str(ctx.exception))
        entry = self.bridge._sync_destinations()["-1001"]
        self.assertEqual(entry["status"], "left")
        self.assertIn("kicked", entry["check_error"])

    # --- implicit destination inference ---
    def test_unique_implicit_destination_from_owner_dm(self):
        self.add_group(-1001, "گروه الف")
        self.add_channel(status="member")  # cannot post: not eligible
        record_id = self.owner_record("یه پیام بفرست")
        out = self.bridge.action_record(
            record_id, "send-text", text="سلام")
        self.assertTrue(out["target_inferred"])
        self.assertEqual(out["target"]["chat_id"], -1001)
        sent = [p for m, p in self.api.calls if m == "sendMessage"]
        self.assertEqual(sent[-1]["chat_id"], -1001)

    def test_hint_picks_contextual_destination(self):
        self.add_group(-1001, "گروه الف")
        self.add_group(-1002, "گروه ب")
        record_id = self.owner_record("تو همون گروه ب بفرست")
        out = self.bridge.action_record(
            record_id, "send-text", text="سلام", target_hint="گروه ب")
        self.assertEqual(out["target"]["chat_id"], -1002)
        self.assertTrue(out["target_inferred"])

    def test_multiple_destinations_glass_choice_executes_once(self):
        self.add_group(-1001, "گروه الف")
        self.add_channel()
        record_id = self.owner_record("یه پیام بفرست")
        out = self.bridge.action_record(
            record_id, "send-text", text="سلام مقصد")
        self.assertEqual(out["status"], "pending_target_choice")
        prompt, buttons = self.choice_buttons()
        labels = [b["text"] for b in buttons]
        self.assertTrue(any("گروه الف" in x for x in labels), labels)
        self.assertTrue(any("کانال من" in x for x in labels), labels)
        # Non-owner tap does nothing.
        group_button = [b for b in buttons
                        if b["callback_data"].endswith(":-1001")][0]
        self.callback(group_button["callback_data"], user_id=333)
        self.assertNotIn("سلام مقصد",
                         [p.get("text") for m, p in self.api.calls
                          if m == "sendMessage"])
        # Owner tap executes without repeating the order; answer first.
        self.api.calls.clear()
        self.callback(group_button["callback_data"])
        self.assertIn("answerCallbackQuery", [m for m,_ in self.api.calls])
        sent = [p for m, p in self.api.calls
                if m == "sendMessage" and p.get("text") == "سلام مقصد"]
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["chat_id"], -1001)
        # Double tap: no duplicate send.
        self.callback(group_button["callback_data"])
        sent = [p for m, p in self.api.calls
                if m == "sendMessage" and p.get("text") == "سلام مقصد"]
        self.assertEqual(len(sent), 1)

    def test_choice_cancel_and_no_time_expiry(self):
        self.add_group(-1001, "گروه الف")
        self.add_group(-1002, "گروه ب")
        record_id = self.owner_record("بفرست")
        self.bridge.action_record(record_id, "send-text", text="x")
        _prompt, buttons = self.choice_buttons()
        cancel = [b for b in buttons
                  if b["callback_data"].endswith(":cancel")][0]
        self.callback(cancel["callback_data"])
        self.assertNotIn("x", [p.get("text") for m, p in self.api.calls
                               if m == "sendMessage"
                               and p.get("chat_id") in (-1001, -1002)])
        # An old timestamp does not expire a pending choice.
        record_id = self.owner_record("بفرست")
        out = self.bridge.action_record(record_id, "send-text", text="y")
        path = self.bridge.state / "target_choices.json"
        data = json.loads(path.read_text())
        data[out["choice_id"]]["expires_at"] = int(time.time()) - 1
        path.write_text(json.dumps(data))
        _prompt, buttons = self.choice_buttons()
        target = [b for b in buttons
                  if b["callback_data"].endswith(":-1001")][0]
        self.callback(target["callback_data"])
        self.assertIn("y", [p.get("text") for m, p in self.api.calls
                            if m == "sendMessage"
                            and p.get("chat_id") in (-1001, -1002)])

    def test_ambiguous_name_offers_buttons(self):
        self.add_group(-1001, "گروه تست")
        self.add_group(-1002, "گروه تست")
        record_id = self.owner_record("تو گروه تست بفرست")
        out = self.bridge.action_record(
            record_id, "send-text", text="سلام", target_ref="گروه تست")
        self.assertEqual(out["status"], "pending_target_choice")
        self.assertEqual(len(out["candidates"]), 2)
        _prompt, buttons = self.choice_buttons()
        second = [b for b in buttons
                  if b["callback_data"].endswith(":-1002")][0]
        self.callback(second["callback_data"])
        sent = [p for m, p in self.api.calls
                if m == "sendMessage" and p.get("text") == "سلام"]
        self.assertEqual(sent[-1]["chat_id"], -1002)

    def test_same_group_default_for_photo_and_text(self):
        self.add_group(-1001, "گروه الف", can_change_info=True)
        self.add_group(-1002, "گروه ب", can_change_info=True)
        self.bridge.process_update({"update_id": 90, "message": {
            "message_id": 90, "date": int(time.time()),
            "text": "عکس گروه رو عوض کن و یه پیام هم بفرست",
            "from": {"id": OWNER, "first_name": "Owner"},
            "chat": {"id": -1001, "type": "supergroup",
                     "title": "گروه الف"}}})
        records = self.bridge.pending(tier="group_public")["records"]
        self.assertTrue(records, "owner group instruction must queue")
        record_id = records[0]["id"]
        photo = Path(self.tmp.name) / "p.jpg"
        photo.write_bytes(b"\xff\xd8\xff")
        result = self.bridge.set_chat_photo(record_id, photo)
        self.assertEqual(result["chat_id"], -1001)
        out = self.bridge.action_record(
            record_id, "send-text", text="سلام گروه")
        self.assertEqual(out["target"]["chat_id"], -1001)

    def test_implicit_photo_unique_and_choice(self):
        self.add_group(-1001, "گروه الف", can_change_info=True)
        photo = Path(self.tmp.name) / "p.jpg"
        photo.write_bytes(b"\xff\xd8\xff")
        record_id = self.owner_record("عکس رو عوض کن")
        result = self.bridge.set_chat_photo(record_id, photo)
        self.assertEqual(result["chat_id"], -1001)
        self.assertTrue(result["target_inferred"])
        self.add_channel()
        record_id = self.owner_record("عکس رو عوض کن")
        out = self.bridge.set_chat_photo(record_id, photo)
        self.assertEqual(out["status"], "pending_target_choice")
        _prompt, buttons = self.choice_buttons()
        channel = [b for b in buttons
                   if b["callback_data"].endswith(":-1009")][0]
        self.callback(channel["callback_data"])
        photos = [p for m, p in self.api.calls if m == "setChatPhoto"]
        self.assertEqual(photos[-1]["chat_id"], -1009)

    # --- selected PV destinations ---
    def test_selected_implicit_unique_and_multiple(self):
        self.connect_business({
            "333": {"name": "کاربر نمونه", "last_other_at": int(time.time())}})
        record_id = self.owner_record("بهش بگو سلام")
        out = self.bridge.send_business(
            None, "سلام کاربر نمونه", authorized_record_id=record_id)
        self.assertTrue(out["target_inferred"])
        self.assertEqual(out["chat_id"], 333)
        sent = [p for m, p in self.api.calls if m == "sendMessage"]
        self.assertEqual(sent[-1]["business_connection_id"], "biz1")
        # A second eligible selected chat becomes a glass choice.
        self.connect_business({
            "333": {"name": "کاربر نمونه", "last_other_at": int(time.time())},
            "444": {"name": "کاربر نمونه", "last_other_at": int(time.time())}})
        record_id = self.owner_record("بهش بگو درود")
        out = self.bridge.send_business(
            None, "درود", authorized_record_id=record_id)
        self.assertEqual(out["status"], "pending_target_choice")
        _prompt, buttons = self.choice_buttons()
        labels = [b["text"] for b in buttons]
        self.assertTrue(any("کاربر نمونه" in x for x in labels), labels)
        self.assertTrue(any("کاربر نمونه" in x for x in labels), labels)
        example_user = [b for b in buttons
                if b["callback_data"].endswith(":444")][0]
        self.callback(example_user["callback_data"])
        sent = [p for m, p in self.api.calls
                if m == "sendMessage" and p.get("text") == "درود"]
        self.assertEqual(sent[-1]["chat_id"], 444)

    def test_owner_file_choice_sends_directly(self):
        self.add_group(-1001, "گروه الف")
        self.add_channel()
        target_file = Path.home() / "workspace" / ".dest-test.txt"
        target_file.parent.mkdir(parents=True, exist_ok=True)
        target_file.write_text("hello", encoding="utf-8")
        try:
            record_id = self.owner_record("فایل رو بفرست")
            out = self.bridge.action_record(
                record_id, "send-file", file_paths=[target_file])
            self.assertEqual(out["status"], "pending_target_choice")
            _prompt, buttons = self.choice_buttons()
            channel = [b for b in buttons
                       if b["callback_data"].endswith(":-1009")][0]
            self.callback(channel["callback_data"])
            # The exact owner needs no second file approval.
            self.assertIn("sendDocument", [m for m, _ in self.api.calls])
            approvals_path = self.bridge.state / "file_approvals.json"
            approvals = json.loads(approvals_path.read_text()) \
                if approvals_path.exists() else {}
            self.assertEqual(len(approvals), 0)
        finally:
            target_file.unlink(missing_ok=True)

    def test_ordinary_message_no_access_check(self):
        self.add_group(-1001, "گروه الف")
        self.api.calls.clear()
        start = time.perf_counter()
        self.bridge.process_update(private_update(99, OWNER, "سلام"))
        elapsed_ms = (time.perf_counter() - start) * 1000
        self.assertNotIn("getChatMember", [m for m, _ in self.api.calls])
        self.assertNotIn("getChat", [m for m, _ in self.api.calls])
        self.assertLess(elapsed_ms, 100)


if __name__ == "__main__":
    unittest.main()
