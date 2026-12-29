#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Yarumin
# MuseSpan queue watcher.
#
# Token/latency design:
# - The Muse hook still polls every 5 seconds, but one invocation becomes a
#   single-flight long-poll watcher for up to ~9.5 minutes. Other invocations
#   exit silently on the lock. This removes the 0-5s hook polling delay
#   without waking the model while idle.
# - Urgent records (owner/admin, selected chat, triggered group) wake after a
#   100ms micro-batch (800ms for albums) so rapid same-chat fragments become
#   one model wake instead of several.
# - Ambient group records are low priority and coalesce for 8 seconds.
# - The wake payload embeds a compact same-tier/same-chat batch: destination
#   IDs and duplicated context are stripped, and short messages keep only
#   relevant context plus the last four recent entries.
# - Same-record retries back off 15/45/90/180s; a newer record breaks
#   through immediately.
set -euo pipefail
source "$HATCH_HOOK_RUNTIME"

BASE="${TELEGRAM_BRIDGE_BASE:-$HOME/workspace/telegram-bridge}"
STATE_DIR="${HATCH_HOOK_STATE_DIR:-/tmp/telegram-bridge-hook}"
DRY_RUN="${HATCH_HOOK_DRY_RUN:-0}"
mkdir -p "$STATE_DIR"

# Dry runs are one-shot and must not block behind (or consume) the live
# watcher. Live invocations are single-flight: the first becomes the watcher,
# the rest are cheap silent lock contenders.
if [ "$DRY_RUN" != "1" ] && command -v flock >/dev/null 2>&1; then
  exec 9>"$STATE_DIR/watcher.lock"
  if ! flock -n 9; then
    silent "watcher-active" '{}'
    exit 0
  fi
fi

if ! result="$(python3 - "$BASE" "$STATE_DIR" "$DRY_RUN" <<'PY'
import json
import os
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(sys.argv[1])
STATE_DIR = Path(sys.argv[2])
DRY_RUN = sys.argv[3] == "1"


def env_float(name, default, minimum, maximum):
    try:
        value = float(os.environ.get(name, default))
    except Exception:
        value = default
    return max(minimum, min(maximum, value))


WAIT_SECONDS = 0.0 if DRY_RUN else env_float(
    "TELEGRAM_BRIDGE_WAKE_SECONDS", 570.0, 0.0, 585.0)
CHECK_SECONDS = env_float(
    "TELEGRAM_BRIDGE_WAKE_CHECK_MS", 50.0, 10.0, 1000.0) / 1000.0
MICRO_BATCH_SECONDS = env_float(
    "TELEGRAM_BRIDGE_MICRO_BATCH_MS", 100.0, 0.0, 2000.0) / 1000.0
ALBUM_BATCH_SECONDS = env_float(
    "TELEGRAM_BRIDGE_ALBUM_BATCH_MS", 800.0, 0.0, 5000.0) / 1000.0
AMBIENT_COALESCE_SECONDS = env_float(
    "TELEGRAM_BRIDGE_AMBIENT_COALESCE_SECONDS", 8.0, 0.0, 120.0)
MAX_EMBED_RECORDS = 8
MAX_EMBED_BYTES = 24000


def load_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def read_text(path, default=""):
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except Exception:
        return default


def read_float(path, default=0.0):
    try:
        return float(read_text(path))
    except Exception:
        return default


def read_int(path, default=0):
    try:
        return int(float(read_text(path)))
    except Exception:
        return default


def signature(path):
    try:
        st = Path(path).stat()
        return (st.st_ino, st.st_size, st.st_mtime_ns)
    except OSError:
        return None


def atomic_write_json(path, data):
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


class Watcher:
    def __init__(self):
        self.config_path = BASE / "config.json"
        self.queue_path = BASE / "state" / "queue.jsonl"
        self.cursor_path = BASE / "state" / "cursor.txt"
        self.handled_path = BASE / "state" / "handled.json"
        self.edits_path = BASE / "state" / "edits.json"
        self.deleted_path = BASE / "state" / "deleted.json"
        self.lease_path = BASE / "state" / "wake_lease.json"
        self.heartbeat_path = BASE / "state" / "heartbeat.json"
        self.fast_agent_path = BASE / "state" / "fast_agent.json"
        self.claims_path = BASE / "state" / "record_claims.json"

        self.last_wake = read_float(STATE_DIR / "last_wake")
        self.last_work_key = read_text(STATE_DIR / "last_work_key")
        active = load_json(STATE_DIR / "active_batch_ids.json", [])
        if isinstance(active, dict):
            self.active_batch_ids = [
                str(item) for item in active.get("ids") or []]
            self.active_batch_tier = str(active.get("tier") or "")
            self.active_batch_chat_id = str(active.get("chat_id") or "")
        else:
            self.active_batch_ids = [str(item) for item in active] \
                if isinstance(active, list) else []
            self.active_batch_tier = ""
            self.active_batch_chat_id = ""
        self.wake_attempts = read_int(STATE_DIR / "wake_attempts")
        self.last_watchdog = read_float(STATE_DIR / "last_watchdog")
        self.watchdog_attempts = read_int(STATE_DIR / "watchdog_attempts")
        self.watchdog_down_wake = read_float(
            STATE_DIR / "watchdog_down_wake")

        self._snapshot_signature = None
        self._snapshot = None
        self._wait_reason = "idle"

    def snapshot(self):
        sig = tuple(signature(path) for path in (
            self.config_path, self.queue_path, self.cursor_path,
            self.handled_path, self.edits_path, self.deleted_path,
            self.lease_path, self.heartbeat_path, self.fast_agent_path,
            self.claims_path,
        ))
        if sig == self._snapshot_signature and self._snapshot is not None:
            return self._snapshot

        cfg = load_json(self.config_path, {})
        if not isinstance(cfg, dict):
            cfg = {}
        try:
            queue_bytes = self.queue_path.stat().st_size
        except OSError:
            queue_bytes = 0
        cursor = read_int(self.cursor_path)
        if cursor < 0 or cursor > queue_bytes:
            cursor = 0
        handled_raw = load_json(self.handled_path, [])
        handled = set(handled_raw) if isinstance(handled_raw, list) else set()
        edits = load_json(self.edits_path, {})
        if not isinstance(edits, dict):
            edits = {}
        deleted_raw = load_json(self.deleted_path, {})
        deleted = set(deleted_raw) if isinstance(deleted_raw, dict) else set()
        lease = load_json(self.lease_path, {})
        if not isinstance(lease, dict):
            lease = {}
        heartbeat = load_json(self.heartbeat_path, {})
        heartbeat_ts = 0.0
        heartbeat_pid = 0
        if isinstance(heartbeat, dict):
            try:
                heartbeat_ts = float(heartbeat.get("ts") or 0)
            except Exception:
                heartbeat_ts = 0.0
            try:
                heartbeat_pid = int(heartbeat.get("pid") or 0)
            except Exception:
                heartbeat_pid = 0
        fast_agent_ts = 0.0
        fast_agent_state = ""
        for name in ("fast_agent.json", "fast_agent_all.json",
                     "fast_agent_owner.json", "fast_agent_nonowner.json"):
            fast_agent = load_json(BASE / "state" / name, {})
            if isinstance(fast_agent, dict):
                try:
                    ts = float(fast_agent.get("ts") or 0)
                except Exception:
                    ts = 0.0
                if ts >= fast_agent_ts:
                    fast_agent_ts = ts
                    fast_agent_state = str(fast_agent.get("state") or "")
        claims_raw = load_json(self.claims_path, {})
        now_ts = time.time()
        claims = set()
        if isinstance(claims_raw, dict):
            for key, value in claims_raw.items():
                expires = value.get("expires") \
                    if isinstance(value, dict) else value
                if isinstance(expires, (int, float)) \
                        and float(expires) > now_ts:
                    claims.add(str(key))

        records = []
        if queue_bytes > cursor:
            try:
                with self.queue_path.open("rb") as fh:
                    fh.seek(cursor)
                    for raw in fh:
                        if not raw.endswith(b"\n"):
                            break
                        try:
                            record = json.loads(raw.decode("utf-8"))
                        except Exception:
                            continue
                        if not isinstance(record, dict) \
                                or not isinstance(record.get("id"), str) \
                                or record["id"] in handled \
                                or record["id"] in claims:
                            continue
                        key = (f"{record.get('tier')}:{record.get('chat_id')}:"
                               f"{record.get('message_id')}")
                        if key in deleted or self._expired(record):
                            continue
                        overlay = edits.get(key)
                        if isinstance(overlay, dict):
                            if overlay.get("text") is not None:
                                record["text"] = overlay["text"]
                            if "media" in overlay:
                                if overlay["media"]:
                                    record["media"] = overlay["media"]
                                else:
                                    record.pop("media", None)
                            record["edited"] = True
                        records.append(record)
            except OSError:
                records = []

        self._snapshot = {
            "cfg": cfg,
            "queue_bytes": queue_bytes,
            "cursor": cursor,
            "records": records,
            "lease_ts": float(lease.get("ts") or 0)
            if isinstance(lease.get("ts"), (int, float)) else 0.0,
            "lease_size": int(lease.get("queue_bytes") or 0)
            if isinstance(lease.get("queue_bytes"), (int, float)) else 0,
            "heartbeat_ts": heartbeat_ts,
            "heartbeat_pid": heartbeat_pid,
            "fast_agent_ts": fast_agent_ts,
            "fast_agent_state": fast_agent_state,
        }
        self._snapshot_signature = sig
        return self._snapshot

    @staticmethod
    def _expired(record):
        limits = {"business_private": 86400, "group_public": 3 * 86400,
                  "admin_private": 3 * 86400}
        tier = record.get("tier")
        if tier not in limits:
            return False
        try:
            queued = float(record.get("queued_at") or record.get("date") or 0)
        except Exception:
            return False
        return bool(queued > 1_000_000_000
                    and queued < time.time() - limits[tier])

    @staticmethod
    def candidates(snapshot):
        route = os.environ.get("BRIDGE_ROUTE", "all")
        cfg = snapshot["cfg"]
        paused = bool(cfg.get("paused"))
        groups = cfg.get("groups") or {}
        result = []
        for record in snapshot["records"]:
            if route == "owner" and not (
                    record.get("tier") == "owner_private"
                    or record.get("approval_id")):
                continue
            if route == "nonowner" and (
                    record.get("tier") == "owner_private"
                    or record.get("approval_id")):
                continue
            tier = record.get("tier")
            if paused and tier in ("group_public", "business_private"):
                continue
            if tier == "business_private" and not record.get("owner_trigger"):
                chats = cfg.get("business_chats") or {}
                known = chats.get(str(record.get("chat_id"))) or {}
                mode = known.get("mode") if isinstance(known, dict) else None
                if mode not in ("draft", "auto", "silent"):
                    mode = cfg.get("business_mode") or "draft"
                if mode == "silent":
                    continue
            if tier == "group_public":
                group = dict(groups.get(str(record.get("chat_id"))) or {})
                thread_id = record.get("message_thread_id")
                if thread_id and isinstance(group.get("topics"), dict):
                    topic = group["topics"].get(str(thread_id)) or {}
                    if isinstance(topic, dict) and topic.get("mode"):
                        group["mode"] = topic["mode"]
                if group.get("mode") in (None, "off"):
                    continue
            result.append(record)
        return result

    @staticmethod
    def queued_at(record):
        try:
            value = float(record.get("queued_at") or record.get("date") or 0)
        except Exception:
            value = 0.0
        return value if value > 1_000_000_000 else 0.0

    @staticmethod
    def compact_record(record, first_in_batch):
        keep = (
            "id", "tier", "chat_title", "from_name", "sender_is_bot",
            "sender_role", "text", "trigger", "friendly_banter",
            "reply_media", "external_reply_media",
            "owner_recently_active_seconds",
            "group_mode", "business_mode", "owner_trigger",
            "sender_is_admin", "approval_id", "approved_tool", "approved_scope",
            "reply_to_text", "reply_to_from", "reply_to_is_bot",
            "reply_to_role", "media", "media_group_id", "forwarded",
            "forwarded_from", "forward_origin", "location", "venue",
            "contact", "poll", "edited", "edited_after_reply",
            "previous_text", "entities", "quote", "external_reply",
            "sender_chat", "via_bot", "author_signature", "dice",
            "message_thread_id", "is_topic_message", "reply_to_message_id",
            "mode", "mode_confidence", "mode_directive", "mode_overlay",
            "owner_directives", "owner_authorized", "authorization",
            "account_setup_request_id", "owner_priority",
            
            "confirmation_required", "next_action",
            "private_output_route", "preferred_reply_to_message_id",
            "reply_to_media_type", "group_rules", "context",
        )
        compact = {key: record[key] for key in keep
                   if record.get(key) not in (None, "", [], {})
                   or key == "friendly_banter" and key in record}
        for media_key in ("media", "reply_media", "external_reply_media"):
            media = compact.get(media_key)
            if isinstance(media, dict):
                compact[media_key] = {
                    key: media[key] for key in (
                        "type", "mime_type", "duration", "width", "height",
                        "file_size", "file_name", "emoji", "set_name",
                        "is_animated", "is_video", "title", "performer", "star_count")
                    if media.get(key) not in (None, "", [], {})
                }
        if not first_in_batch:
            # Same tier/chat batch: context and rules ride only on the
            # first record instead of being repeated for every fragment.
            compact.pop("context", None)
            compact.pop("group_rules", None)
            compact.pop("mode_directive", None)
            compact.pop("owner_directives", None)
            return compact

        context = compact.get("context")
        if isinstance(context, list):
            cleaned = []
            for item in context:
                if not isinstance(item, dict):
                    continue
                entry = {
                    key: item[key] for key in (
                        "from_name", "sender_is_bot", "role", "text",
                        "media_type", "message_id", "reply_to_from",
                        "reply_to_is_bot", "reply_to_message_id",
                        "thread_id", "context_kind")
                    if item.get(key) not in (None, "", [], {})
                }
                if entry.get("role") in ("owner", "assistant",
                                         "assistant_as_owner"):
                    entry.pop("from_name", None)
                if record.get("tier") in ("owner_private",
                                          "admin_private"):
                    entry.pop("message_id", None)
                    entry.pop("thread_id", None)
                cleaned.append(entry)
            text = str(record.get("text") or "")
            referential = any(marker in text for marker in (
                "اون", "آن", "همون", "همان", "قبلی", "قبلا", "قبلاً",
                "ادامه", "یادت", "گفتی", "گفتیم", "گفتم", "دوباره",
                "previous", "earlier", "continue"))
            if len(text) <= 80 and not record.get("media") \
                    and not referential and record.get("mode") in (
                        "casual", "banter", "hostile", "intimate",
                        "urgent", None):
                # Same trim as the warm path: last four recent entries
                # (hostile continuation needs them) plus at most two
                # keyword-relevant older entries.
                relevant = [item for item in cleaned
                            if item.get("context_kind") == "relevant"][-2:]
                recent = [item for item in cleaned
                          if item.get("context_kind") != "relevant"][-4:]
                selected_ids = {id(item) for item in relevant + recent}
                cleaned = [item for item in cleaned
                           if id(item) in selected_ids]
            for entry in cleaned:
                entry.pop("context_kind", None)
            if cleaned:
                compact["context"] = cleaned
            else:
                compact.pop("context", None)
        return compact

    def choose_batch(self, candidates):
        confirmations = [r for r in candidates
                         if r.get("trigger")
                         == "account_setup_confirmation"]
        if confirmations:
            return [min(confirmations, key=lambda r: (
                self.queued_at(r) or float("inf"),
                str(r.get("id"))))], True
        urgent = [r for r in candidates if not r.get("ambient_untriggered")]
        ambient = [r for r in candidates if r.get("ambient_untriggered")]
        pool = urgent or ambient
        if not pool:
            return [], False
        # Owner first, then admin, selected chats, groups — the same
        # priority as bridge next_batch; anything waiting over a minute
        # ages to the front. Never mix tiers/chats/topics in one
        # embedded payload.
        now = time.time()
        aged = [r for r in pool
                if self.queued_at(r) and now - self.queued_at(r) > 60]
        if aged:
            anchor = min(aged, key=lambda r: (self.queued_at(r),
                                              str(r.get("id"))))
        else:
            rank = {"owner_private": 0, "admin_private": 1,
                    "business_private": 2, "group_public": 3}
            anchor = min(pool, key=lambda r: (
                rank.get(r.get("tier"), 99),
                self.queued_at(r) or float("inf"),
                str(r.get("id"))))
        batch = [r for r in pool
                 if r.get("tier") == anchor.get("tier")
                 and r.get("chat_id") == anchor.get("chat_id")
                 and r.get("message_thread_id")
                 == anchor.get("message_thread_id")]
        return batch[:MAX_EMBED_RECORDS], bool(urgent)

    def payload(self, snapshot, candidates, batch):
        payload = {
            "queue_bytes": snapshot["queue_bytes"],
            "cursor": snapshot["cursor"],
            "pending_count": len(candidates),
            "tier": batch[0].get("tier") if batch else None,
        }
        if batch and batch[0].get("trigger") \
                == "account_setup_confirmation":
            # Do not embed: the woken agent must claim this exact
            # record through next-batch, so warm/hook races cannot
            # produce two visible confirmation questions.
            payload["embedded_count"] = 0
            payload["confirmation_required"] = True
            return payload
        compact = [self.compact_record(record, index == 0)
                   for index, record in enumerate(batch)]
        while compact:
            candidate = dict(payload)
            candidate["embedded_count"] = len(compact)
            candidate["records"] = compact
            blob = json.dumps(candidate, ensure_ascii=False,
                              separators=(",", ":"))
            if len(blob.encode("utf-8")) <= MAX_EMBED_BYTES:
                return candidate
            context = compact[0].get("context")
            if isinstance(context, list) and len(context) > 2:
                compact[0] = {**compact[0], "context": context[1:]}
                continue
            if len(compact) > 1:
                compact.pop()
                continue
            if context:
                compact[0] = dict(compact[0])
                compact[0].pop("context", None)
                continue
            break
        payload["embedded_count"] = 0
        return payload

    def remember_wake(self, batch, attempts, snapshot, embedded):
        batch_ids = [str(record.get("id")) for record in batch]
        if DRY_RUN:
            return
        now = time.time()
        self.last_wake = now
        self.last_work_key = batch_ids[-1] if batch_ids else ""
        self.active_batch_ids = list(batch_ids)
        self.active_batch_tier = str(batch[0].get("tier") or "") if batch else ""
        self.active_batch_chat_id = (
            str(batch[0].get("chat_id") or "") if batch else "")
        self.wake_attempts = attempts
        try:
            (STATE_DIR / "last_wake").write_text(str(now), encoding="utf-8")
            (STATE_DIR / "last_work_key").write_text(
                self.last_work_key, encoding="utf-8")
            atomic_write_json(STATE_DIR / "active_batch_ids.json", {
                "ids": self.active_batch_ids,
                "tier": self.active_batch_tier,
                "chat_id": self.active_batch_chat_id,
            })
            (STATE_DIR / "wake_attempts").write_text(
                str(attempts), encoding="utf-8")
            if embedded:
                # The agent skips initial next-batch for embedded records,
                # so set the lease here for timing and duplicate suppression.
                atomic_write_json(self.lease_path, {
                    "ts": now,
                    "queue_bytes": snapshot["queue_bytes"],
                })
                self._snapshot_signature = None
        except OSError:
            pass

    @staticmethod
    def _pid_alive(pid):
        if not pid or pid <= 0:
            return False
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False
        return True

    def _watchdog_state(self, attempts=None, down_wake=None):
        if DRY_RUN:
            return
        if attempts is not None:
            self.watchdog_attempts = attempts
            try:
                (STATE_DIR / "watchdog_attempts").write_text(
                    str(attempts), encoding="utf-8")
            except OSError:
                pass
        if down_wake is not None:
            self.watchdog_down_wake = down_wake
            try:
                (STATE_DIR / "watchdog_down_wake").write_text(
                    str(down_wake), encoding="utf-8")
            except OSError:
                pass

    def watchdog(self, snapshot, now, blocking=True):
        """Self-heal a dead/hung listener without waking the model.

        A dead pid is proof enough: recover on the next poll
        (seconds), not after minutes. A live pid gets 90s, beyond
        one 25s long-poll plus the 30s network backoff, and the
        listener heartbeat thread keeps that honest during long
        update/media processing. Worst case is bounded: ensure
        retries back off 30/60/120/240/300s (at most ~12/hour in a
        crash loop, each a ~0.1s local call), and a permanently
        down listener wakes the model at most once per 15 minutes,
        never every cycle. Healthy state resets the breaker.
        """
        heartbeat_ts = snapshot["heartbeat_ts"]
        # A missing heartbeat in live mode is a down listener, not a
        # healthy one; setup/off never reach here. Future timestamps
        # (clock skew) clamp to age 0, but a dead pid still recovers.
        age = max(0.0, now - heartbeat_ts) if heartbeat_ts else 9999.0
        pid = snapshot.get("heartbeat_pid") or 0
        dead = not heartbeat_ts or (bool(pid)
                                    and not self._pid_alive(pid))
        if not dead and age <= 90:
            if self.watchdog_attempts or self.watchdog_down_wake:
                self._watchdog_state(attempts=0, down_wake=0.0)
            return False
        delay = min(30 * (2 ** min(self.watchdog_attempts, 4)), 300)
        if now - self.last_watchdog < delay:
            self._wait_reason = "watchdog-wait"
            return None
        if DRY_RUN:
            return ("wake", "telegram listener is down",
                    {"heartbeat_age_seconds": int(age)})
        self.last_watchdog = now
        try:
            (STATE_DIR / "last_watchdog").write_text(
                str(now), encoding="utf-8")
        except OSError:
            pass
        # ensure() itself refuses to start anything when the bridge
        # is off/setup or another assistant holds the bot (409), so
        # deliberate off is never reversed here. It also verifies
        # the listener pid by /proc cmdline, so PID reuse is safe.
        try:
            env = {
                **os.environ,
                "PYTHONPATH": str(BASE) + (
                    os.pathsep + os.environ["PYTHONPATH"]
                    if os.environ.get("PYTHONPATH") else ""),
                "TELEGRAM_BRIDGE_ROOT": str(BASE),
            }
            if blocking:
                subprocess.run(
                    [sys.executable, "-m", "bridge", "ensure"],
                    cwd=str(BASE), env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=25, check=False)
            else:
                # Records are waiting: never let self-heal delay
                # their wake. ensure is single-flight safe through
                # the listener lock, so detach and move on.
                subprocess.Popen(
                    [sys.executable, "-m", "bridge", "ensure"],
                    cwd=str(BASE), env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True)
                self._watchdog_state(
                    attempts=self.watchdog_attempts + 1)
                self._wait_reason = "self-healing"
                return None
        except Exception:
            pass
        self._snapshot_signature = None
        refreshed = self.snapshot()
        refreshed_age = now - refreshed["heartbeat_ts"] \
            if refreshed["heartbeat_ts"] else age
        if refreshed["heartbeat_ts"] and refreshed_age <= 90 \
                and self._pid_alive(refreshed.get("heartbeat_pid") or 0):
            self._watchdog_state(attempts=0, down_wake=0.0)
            self._wait_reason = "self-healed"
            return None
        self._watchdog_state(attempts=self.watchdog_attempts + 1)
        age = refreshed_age
        # Escalating wake cap: first alert after 15m, then hourly,
        # then every 4h. A day-long permanent failure costs single
        # digit model wakes, not ~96.
        wake_gap = (900 if self.watchdog_attempts < 5 else
                    3600 if self.watchdog_attempts < 10 else 14400)
        if age > 180 and now - self.watchdog_down_wake >= wake_gap:
            self._watchdog_state(down_wake=now)
            return ("wake", "telegram listener is down",
                    {"heartbeat_age_seconds": int(age)})
        self._wait_reason = "watchdog-wait"
        return None

    def decide(self):
        snapshot = self.snapshot()
        cfg = snapshot["cfg"]
        now = time.time()
        if cfg.get("mode", "setup") != "live":
            self._wait_reason = "not-live"
            return None
        if not cfg.get("enabled", True):
            self._wait_reason = "off"
            return None

        candidates = self.candidates(snapshot)
        watchdog = self.watchdog(snapshot, now,
                                 blocking=not candidates)
        if watchdog:
            return watchdog
        if not candidates and self.active_batch_ids and not DRY_RUN:
            self.active_batch_ids = []
            self.last_work_key = ""
            self.wake_attempts = 0
            if not DRY_RUN:
                try:
                    atomic_write_json(STATE_DIR / "active_batch_ids.json", [])
                    (STATE_DIR / "last_work_key").write_text(
                        "", encoding="utf-8")
                    (STATE_DIR / "wake_attempts").write_text(
                        "0", encoding="utf-8")
                except OSError:
                    pass
        if not candidates:
            if snapshot["records"]:
                self._wait_reason = "paused-or-off"
                return None
            if watchdog is None:
                return None
            self._wait_reason = "idle"
            return None

        batch, urgent = self.choose_batch(candidates)
        confirmation = bool(batch and batch[0].get("trigger")
                            == "account_setup_confirmation")
        # Persistent warm agent is primary: it blocks in wait-next and
        # replies without fresh-worker startup. This hook is fallback
        # only if that agent is dead/stale or the record has waited 8s.
        # A setup confirmation is the exception: if the warm agent is
        # busy handling other work, wake now instead of leaving the
        # owner with a bot message and no Muse confirmation prompt.
        if urgent and snapshot.get("fast_agent_ts") \
                and now - snapshot["fast_agent_ts"] < 15:
            oldest = min((self.queued_at(r) for r in batch
                          if self.queued_at(r)), default=now)
            if confirmation and snapshot.get("fast_agent_state") \
                    == "waiting" and now - oldest < 8:
                self._wait_reason = "fast-agent"
                return None
            if not confirmation and now - oldest < 8:
                self._wait_reason = "fast-agent"
                return None
        batch_ids = [str(record.get("id")) for record in batch]
        candidate_ids = {str(record.get("id")) for record in candidates}
        fast_agent_ts = float(snapshot.get("fast_agent_ts") or 0)
        warm_stale = not fast_agent_ts or now - fast_agent_ts >= 60
        active_ids = set(self.active_batch_ids)
        if not active_ids and self.last_work_key:
            # Migration from the previous newest-record state format.
            active_ids = {self.last_work_key}
        if active_ids and not active_ids.intersection(candidate_ids):
            # The woken batch finished; a new record should wake now, not
            # wait for an empty-queue scan to clear stale active state.
            active_ids = set()
            self.active_batch_ids = []
            self.active_batch_tier = ""
            self.active_batch_chat_id = ""
            self.last_work_key = ""
            self.wake_attempts = 0
            if not DRY_RUN:
                try:
                    atomic_write_json(STATE_DIR / "active_batch_ids.json", [])
                    (STATE_DIR / "last_work_key").write_text(
                        "", encoding="utf-8")
                    (STATE_DIR / "wake_attempts").write_text(
                        "0", encoding="utf-8")
                except OSError:
                    pass
        # An already-woken batch suppresses duplicate wakes even if more
        # same-chat fragments arrive while Muse is working. Those records
        # are returned by the completion call's --next result; if that is
        # missed, they wake immediately once the active batch is handled.
        # A disjoint batch (including urgent work preempting ambient) wakes
        # immediately. Cursor/size never drive this decision, so queue
        # compaction cannot make new work look like a retry.
        new_batch_ids = set(batch_ids) - active_ids
        if urgent and warm_stale and active_ids and new_batch_ids:
            # A newer urgent record is proof the previous wake did not
            # drain the queue (dead/superseded warm agent). Wake now;
            # do not make ordinary owner chat wait out retry backoff
            # or the same-chat completion grace.
            attempts = 1
        elif active_ids.intersection(batch_ids):
            if now - snapshot["lease_ts"] < 15 \
                    and snapshot["queue_bytes"] <= snapshot["lease_size"]:
                self._wait_reason = "lease"
                return None
            # First retry is 15s, not 45s: if the runtime superseded the
            # wake (for example the hook definition changed while the
            # long watcher was running), the message must not sit for
            # three quarters of a minute. Later retries back off harder.
            if confirmation or self.wake_attempts <= 1:
                retry_after = 15
            elif urgent and batch[0].get("tier") in (
                    "owner_private", "admin_private"):
                # Owner/admin chat is interactive: a superseded wake
                # retries within half a minute, never 90/180 seconds.
                retry_after = 30
            else:
                retry_after = 45 if self.wake_attempts == 2 else \
                    90 if self.wake_attempts == 3 else 180
            if now - self.last_wake < retry_after:
                self._wait_reason = "handling"
                return None
            attempts = self.wake_attempts + 1
        elif not confirmation and active_ids and not warm_stale \
                and self.active_batch_tier == batch[0].get("tier") \
                and self.active_batch_chat_id == str(batch[0].get("chat_id")) \
                and now - self.last_wake < 20:
            # A new same-chat fragment while Muse is already working is
            # returned by that agent's completion --next. Waking a second
            # agent immediately only duplicates work and tokens. If the
            # first agent misses it, this wakes after a short grace.
            self._wait_reason = "handling-next"
            return None
        else:
            attempts = 1

        if attempts == 1:
            oldest = min((self.queued_at(r) for r in batch
                          if self.queued_at(r)), default=0.0)
            if urgent:
                if not DRY_RUN:
                    delay = ALBUM_BATCH_SECONDS if any(
                        r.get("media_group_id") for r in batch) \
                        else MICRO_BATCH_SECONDS
                    if oldest and now < oldest + delay:
                        self._wait_reason = "micro-batch"
                        return None
            else:
                # Ambient participation is optional and token-expensive;
                # coalesce a burst, but never let it starve indefinitely.
                if len(batch) < 5 and oldest \
                        and now < oldest + AMBIENT_COALESCE_SECONDS:
                    self._wait_reason = "ambient-coalesce"
                    return None

        payload = self.payload(snapshot, candidates, batch)
        self.remember_wake(
            batch, attempts, snapshot,
            embedded=bool(payload.get("embedded_count")))
        return ("wake", "telegram queue has pending records", payload)

    def run(self):
        deadline = time.monotonic() + WAIT_SECONDS
        while True:
            decision = self.decide()
            if decision:
                return decision
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return ("silent", self._wait_reason, {})
            # Faster checks only while a time-sensitive coalesce/retry is
            # pending; idle queue detection is already 50ms by default.
            time.sleep(min(CHECK_SECONDS, remaining))


try:
    decision, reason, payload = Watcher().run()
except Exception:
    # Fail open to the agent only when there is plausibly queued work;
    # otherwise stay silent rather than waking the model every poll.
    cfg = load_json(BASE / "config.json", {})
    try:
        queue_bytes = (BASE / "state" / "queue.jsonl").stat().st_size
    except OSError:
        queue_bytes = 0
    cursor = read_int(BASE / "state" / "cursor.txt")
    if isinstance(cfg, dict) and cfg.get("mode") == "live" \
            and cfg.get("enabled", True) and queue_bytes > cursor:
        decision = "wake"
        reason = "telegram queue has pending records"
        payload = {"queue_bytes": queue_bytes, "cursor": cursor,
                   "embedded_count": 0}
    else:
        decision, reason, payload = "silent", "watcher-error", {}

print("\t".join((
    decision,
    reason,
    json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
)))
PY
)"; then
  silent "watcher-error" '{}'
  exit 0
fi

IFS=$'\t' read -r decision reason payload <<< "$result"
case "$decision" in
  wake)
    wake "$reason" "$payload"
    ;;
  *)
    silent "${reason:-idle}" "${payload:-{\}}"
    ;;
esac
