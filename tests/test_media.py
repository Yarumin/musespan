# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Yarumin
"""Media regression: replied-to media, owner-active guard, album/actions."""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge import Bridge, TelegramError, VERSION  # noqa: E402

OWNER, OTHER, GROUP = 111, 333, -1001


class FakeAPI:
    def __init__(self):
        self.calls = []
        self.multipart = []
        self.multipart_files = []
        self.downloads = []
        self.fail_getfile = 0
        self.next_id = 1000

    def call(self, method, payload=None, timeout=35):
        payload = payload or {}
        self.calls.append((method, payload))
        if method == "getMe":
            return {"id": 999, "username": "muse_test_bot",
                    "can_read_all_group_messages": True,
                    "can_connect_to_business": True}
        if method == "getFile":
            if self.fail_getfile:
                self.fail_getfile -= 1
                raise TelegramError("temporary", code=502)
            return {"file_path": f"voice/{payload['file_id']}.ogg"}
        self.next_id += 1
        return {"message_id": self.next_id}

    def call_multipart(self, method, fields, file_field, file_path, timeout=120):
        self.multipart.append((method, fields, file_field, Path(file_path).name))
        self.next_id += 1
        return {"message_id": self.next_id}

    def call_multipart_files(self, method, fields, files, timeout=180):
        self.multipart_files.append(
            (method, fields, [(field, Path(path).name) for field, path in files]))
        return [{"message_id": self.next_id + i + 1}
                for i in range(len(files))]

    def download(self, telegram_file_path, destination, max_bytes):
        self.downloads.append(telegram_file_path)
        destination.write_bytes(b"fake-media-bytes")
        return 16


def business(uid, user, text=None, date=None, **extra):
    message = {
        "message_id": uid, "date": date or int(time.time()),
        "business_connection_id": "biz1",
        "from": {"id": user, "first_name": f"U{user}"},
        "chat": {"id": OTHER, "type": "private"},
    }
    if text is not None:
        message["text"] = text
    message.update(extra)
    return {"update_id": uid, "business_message": message}


class MediaFinalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.api = FakeAPI()
        self.b = Bridge(Path(self.tmp.name), api=self.api)
        self.b.set_owner(OWNER, notify=False)
        self.b.update_config(lambda c: c.__setitem__("bot_username", "muse_test_bot"))
        self.b.process_business_connection({
            "id": "biz1", "user": {"id": OWNER}, "is_enabled": True,
            "rights": {"can_reply": True}})
        self.b.update_config(lambda c: (c.__setitem__("business_mode", "auto"), c.__setitem__("business_delivery", "direct")))

    def tearDown(self):
        self.tmp.cleanup()

    def test_version_stays_142(self):
        self.assertEqual(VERSION, "1.1.0")

    def test_replied_to_voice_in_selected_chat_downloads(self):
        reply = {
            "message_id": 10, "date": int(time.time()),
            "from": {"id": OTHER, "first_name": "C"},
            "chat": {"id": OTHER, "type": "private"},
            "voice": {"file_id": "voice-file", "file_unique_id": "uniq-voice",
                      "file_size": 1234, "duration": 7,
                      "mime_type": "audio/ogg"},
        }
        result = self.b.process_update(business(
            11, OTHER, "این ویس رو گوش بده", reply_to_message=reply))
        self.assertEqual(result, "queued_business")
        record = self.b.pending(tier="business_private")["records"][0]
        self.assertEqual(record["reply_media"]["file_id"], "voice-file")
        # Prefetch is parallel; wait briefly then download must be cache hit
        # or a direct download, but either way the file must exist.
        for _ in range(50):
            if self.api.downloads:
                break
            time.sleep(0.02)
        out = self.b.download_record_media(record["id"], source="reply")
        self.assertEqual(out["source"], "reply")
        self.assertTrue(Path(out["path"]).is_file())
        self.assertEqual(out["media"]["type"], "voice")
        again = self.b.download_record_media(record["id"])
        self.assertTrue(again["cached"])
        self.assertEqual(len(self.api.downloads), 1)

    def test_same_unique_media_downloads_once_across_records(self):
        for uid in (20, 21):
            self.b.process_update(business(
                uid, OTHER, "عکس", photo=[{
                    "file_id": f"photo-{uid}", "file_unique_id": "same-photo",
                    "file_size": 100, "width": 10, "height": 10}]))
        records = self.b.pending(tier="business_private")["records"]
        first = self.b.download_record_media(records[0]["id"])
        second = self.b.download_record_media(records[1]["id"])
        self.assertEqual(first["path"], second["path"])
        self.assertTrue(second["cached"])
        self.assertEqual(len(self.api.downloads), 1)

    def test_transient_getfile_retries_and_thumbnail_fallback(self):
        self.api.fail_getfile = 1
        self.b.process_update(business(
            30, OTHER, "ویدیو", video={
                "file_id": "big-video", "file_unique_id": "big1",
                "file_size": 99 * 1024 * 1024,
                "thumbnail": {"file_id": "thumb1",
                              "file_unique_id": "thumb-uniq",
                              "file_size": 1000}}))
        record = self.b.pending(tier="business_private")["records"][0]
        out = self.b.download_record_media(record["id"])
        self.assertTrue(out["thumbnail_only"])
        self.assertIn("thumb1", self.api.downloads[0])

    def test_owner_reply_after_other_message_skips_auto_reply(self):
        now = int(time.time())
        self.b.process_update(business(40, OTHER, "سلام", date=now))
        record = self.b.pending(tier="business_private")["records"][0]
        self.assertEqual(
            self.b.process_update(business(41, OWNER, "سلام خودم جواب میدم",
                                           date=now + 5)),
            "business_owner_context")
        sent_before = len([m for m, _ in self.api.calls if m == "sendMessage"])
        result = self.b.send_record(record["id"], "پاسخ خودکار")
        self.assertEqual(result["skipped"], "owner_active")
        self.assertEqual(
            len([m for m, _ in self.api.calls if m == "sendMessage"]),
            sent_before)

    def test_owner_recently_active_metadata_and_assistant_echo(self):
        now = int(time.time())
        self.b.process_update(business(50, OWNER, "دارم حرف میزنم", date=now))
        self.b.process_update(business(51, OTHER, "باشه", date=now + 20))
        record = self.b.pending(tier="business_private")["records"][0]
        self.assertEqual(record["owner_recently_active_seconds"], 20)
        # Bot's own business send echoes under owner identity; it must not
        # refresh owner activity.
        sent = self.b.send_record(record["id"], "پاسخ")
        echo_id = sent["message_ids"][0]
        self.assertEqual(
            self.b.process_update(business(echo_id, OWNER, "پاسخ",
                                           date=now + 30)),
            "business_assistant_context")
        chats = self.b.config()["business_chats"][str(OTHER)]
        self.assertEqual(chats["last_owner_at"], now)

    def test_album_send_and_owner_approval(self):
        self.b.update_config(lambda c: c["groups"].__setitem__(
            str(GROUP), {"mode": "ambient", "title": "G"}))
        update = {"update_id": 60, "message": {
            "message_id": 60, "date": int(time.time()), "text": "عکسا رو بفرست",
            "from": {"id": OTHER, "first_name": "C"},
            "chat": {"id": GROUP, "type": "supergroup", "title": "G"}}}
        self.b.process_update(update)
        record = self.b.pending(tier="group_public")["records"][0]
        files = []
        for name in (".bridge-album-a.jpg", ".bridge-album-b.jpg"):
            path = Path.home() / "workspace" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"jpg")
            files.append(path)
        try:
            result = self.b.send_record(record["id"], file_paths=files,
                                        caption="آلبوم")
            self.assertEqual(result["status"], "pending_owner_file_approval")
            notice = self.b.decide_file_request(result["approval_id"], "approve")
            self.assertIn("ارسال شد", notice)
            self.assertEqual(self.api.multipart_files[-1][0], "sendMediaGroup")
            self.assertEqual(len(self.api.multipart_files[-1][2]), 2)
        finally:
            for path in files:
                path.unlink(missing_ok=True)

    def test_owner_photo_album_exact_caption_same_media_send(self):
        files = []
        for name in (".bridge-caption-a.jpg", ".bridge-caption-b.jpg"):
            path = Path.home() / "workspace" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"jpg")
            files.append(path)
        try:
            caption = "کپشن دقیق **اصلی**"
            baseline = len([m for m, _ in self.api.calls
                            if m == "sendMessage"])
            self.b.send_owner("", file_paths=files[:1], caption=caption)
            self.assertEqual(self.api.multipart[-1][0], "sendPhoto")
            self.assertEqual(self.api.multipart[-1][1]["caption"], caption)
            self.assertEqual(
                len([m for m, _ in self.api.calls if m == "sendMessage"]),
                baseline)
            self.b.send_owner("", file_paths=files, caption=caption)
            method, fields, uploads = self.api.multipart_files[-1]
            self.assertEqual(method, "sendMediaGroup")
            media = json.loads(fields["media"])
            self.assertEqual(media[0]["caption"], caption)
            self.assertNotIn("caption", media[1])
            self.assertEqual(
                len([m for m, _ in self.api.calls if m == "sendMessage"]),
                baseline)
            long_caption = "x" * 1024 + "**remainder**"
            self.b.send_owner("", file_paths=files, caption=long_caption)
            media = json.loads(self.api.multipart_files[-1][1]["media"])
            self.assertEqual(media[0]["caption"], "x" * 1024)
            messages = [p for m, p in self.api.calls if m == "sendMessage"]
            self.assertEqual(len(messages), baseline + 1)
            self.assertEqual(messages[-1]["text"], "**remainder**")
            self.assertNotIn("parse_mode", messages[-1])
        finally:
            for path in files:
                path.unlink(missing_ok=True)

    def test_actions_owner_only_and_poll(self):
        update = {"update_id": 70, "message": {
            "message_id": 70, "date": int(time.time()), "text": "پین کن",
            "from": {"id": OWNER, "first_name": "Owner"},
            "chat": {"id": OWNER, "type": "private"}}}
        self.b.process_update(update)
        record = self.b.pending(tier="owner_private")["records"][0]
        out = self.b.action_record(record["id"], "pin")
        self.assertTrue(out["ok"])
        self.assertIn("pinChatMessage", [m for m, _ in self.api.calls])
        # Ordinary selected-chat record cannot pin/forward.
        self.b.process_update(business(71, OTHER, "پین کن"))
        other = self.b.pending(tier="business_private")["records"][0]
        with self.assertRaises(ValueError):
            self.b.action_record(other["id"], "pin")
        poll = self.b.action_record(
            other["id"], "poll", question="کدوم؟", options=["الف", "ب"])
        self.assertTrue(poll["ok"])
        self.assertIn("sendPoll", [m for m, _ in self.api.calls])


if __name__ == "__main__":
    unittest.main()


class PrefetchBoundTests(unittest.TestCase):
    def test_prefetch_slots_bounded_and_released(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = Bridge(Path(tmp), api=FakeAPI())
            acquired = [bridge._prefetch_slots.acquire(blocking=False)
                        for _ in range(5)]
            self.assertEqual(acquired, [True, True, True, True, False])
            for _ in range(4):
                bridge._prefetch_slots.release()
            # Direct call without a reserved slot must not raise.
            bridge.download_record_media = lambda *a, **k: None
            bridge._prefetch_media("rec-1")

    def test_triggered_albums_pruned(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = Bridge(Path(tmp), api=FakeAPI())
            bridge._triggered_albums = {"old": time.time() - 301,
                                        "fresh": time.time()}
            bridge._remember_triggered_album("new")
            self.assertNotIn("old", bridge._triggered_albums)
            self.assertIn("fresh", bridge._triggered_albums)
            self.assertIn("new", bridge._triggered_albums)
