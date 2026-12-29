# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Yarumin
"""Deterministic, allowlist-only broker for an owner's Telegram user account.

This module is deliberately isolated from the ordinary bot bridge: importing
it imports neither Telethon nor ``cryptography`` and changes no bot-chat
behaviour.  Telethon is imported lazily, only inside the real client adapter
and the interactive local setup, so the core policy/state code and its tests
run with the standard library alone.

Trust and access model
----------------------
* Default deny.  Only the exact roles ``owner`` and ``admin`` may use a
  stored account; ordinary users and other bots get nothing.
* The owner manages the account, approves/rejects requests, and revokes
  grants.  An admin may only *create* a request and later *invoke* a grant
  that the owner approved for that named admin id, exact action, exact
  target, and exact scope.  An admin cannot add/remove the account, view or
  export session/credentials, approve their own request, expand a grant,
  change account/session settings directly, or bypass owner approval for
  any write.
* Admin writes are always one-time and owner-approved (recurrence is
  read/search-only for everyone).  Admin use is audited and flagged with
  ``owner_alert`` so the bridge can notify the owner.
* The bridge (trusted local code) must pass the *authenticated* role/id it
  derived from the sender; role/id are never accepted inside a request spec,
  so message content cannot forge them.  Returned message/chat content is
  untrusted data: it is flagged as such and can never expand a grant.

Allowlisted actions only: ``list_chats``, ``read_history``,
``search_history``, ``send_message``, ``edit_own_message``,
``delete_own_message``, ``download_profile_photo`` (one current profile
photo of one exact peer, size-bounded, into a private broker file),
``set_reaction`` (one allowlisted emoji on one exact message, one-time
write), ``list_stories`` (metadata for one exact peer's current and
pinned/profile stories; no read/view marking and no media download),
``download_story`` (one exact story id of one exact peer, media/caption
only, no read/view marking), ``get_user_info`` (public profile fields
only for one exact user; never phone/access-hash/contact/private data),
``random_group_member``
(bounded dialog/group/member sampling, never a full scan),
``create_public_group`` (one exact title and a bounded, approval-bound
list of exact 10-character public-username candidates; one supergroup
creation, then username attempts only from that list, returning the
public/invite link), and
``find_personal_channel_history`` (one exact broadcast
channel the account administers: find a subscriber whose profile
personal channel title matches exact approved variants -- search-verified
first, otherwise a bounded subscriber-profile scan -- then read that
personal channel's last N messages and download only those messages'
media, size-bounded, into private broker files; this is also the copy
route for protected/noforwards channels, since no forward is made).
Expanded exact operations cover bounded chat/channel/group/member,
message, poll, folder, contact-public, story and profile actions; each
is one exact target/scope and approval-bound; that includes the exact
contact, join/leave, block/unblock, and profile-edit operations in the
expanded registry.  There is no arbitrary method call, shell, code
execution, plugin/URL loading, session export/management exposure,
account-settings change, report action, typing automation, arbitrary
media saving, clock automation, or mass action.
Targets are a single exact peer; broadcast lists are rejected.

Approval binding
----------------
An approval is bound by a SHA-256 hash to the exact account fingerprint,
requester role/id, action, target, scope/count, query hash, text hash,
message id, recurrence, and idempotency key.  Approvals have no time
expiry; they end only by execution (one-time), rejection, cancellation,
revocation, account deletion/replacement, or invalidation when the stored
state/target no longer matches the binding hash.  Recurring grants are
read/search-only, run at an interval of hours with deterministic jitter,
persist until revoked/deleted, and bind to the resolved peer id once known.
Writes are one-time and idempotent: a retry never re-sends.

Storage
-------
Everything lives in one private directory (0700).  ``state.json`` (0600)
holds requests/grants/audit/limiter metadata only -- never secrets, message
text, or search queries.  Credentials and pending text/query payloads live
in the vault file (0600), Fernet-encrypted when ``cryptography`` is
installed (key in a separate 0600 file); otherwise the vault is honestly
flagged ``plaintext_at_rest`` in its metadata and in :meth:`Broker.status`.
The Telethon session file is 0600 but is not encrypted by this module;
status says so honestly.

Rate limits: official vs heuristic
----------------------------------
Telegram's own FloodWait signal is authoritative: when the client reports
one, the broker obeys it and pauses until it elapses.  Every numeric
bucket/cap/backoff in this file is a conservative *local heuristic*, not an
official Telegram limit, and nothing here is a guarantee against account
restriction.  The heuristics are: per-action token buckets, separate
read/write buckets, hourly/daily caps, per-target and distinct-target write
caps, duplicate suppression, deterministic jitter/backoff, and a circuit
breaker that opens on repeated flood or any restriction signal.
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import importlib.util
import json
import os
import re
import shutil
import secrets
import sys
import threading
import time
from pathlib import Path

try:  # POSIX file locking; the broker still works without it.
    import fcntl
except Exception:  # pragma: no cover - non-POSIX fallback
    fcntl = None

__all__ = [
    "ALLOWED_ACTIONS",
    "REACTION_EMOJIS",
    "MAX_PROFILE_PHOTO_BYTES",
    "MAX_MESSAGE_MEDIA_BYTES",
    "MAX_MESSAGE_MEDIA_TOTAL_BYTES",
    "Broker",
    "BrokerClientError",
    "BrokerError",
    "AccessDeniedError",
    "ApprovalError",
    "MissingDependencyError",
    "NotConfiguredError",
    "ValidationError",
    "main",
    "setup_interactive",
]

ALLOWED_ACTIONS = frozenset(
    {
        "list_chats",
        "read_history",
        "search_history",
        "send_message",
        "edit_own_message",
        "delete_own_message",
        "download_profile_photo",
        "set_reaction",
        "find_personal_channel_history",
        "list_stories",
        "download_story",
        "get_user_info",
        "random_group_member",
        "create_public_group",
    }
)
_EXPANDED_READ_ACTIONS = frozenset({
    "get_chat_info", "list_members", "get_member_info", "list_contacts",
    "search_public", "list_folders", "get_poll_results",
    "list_pinned_messages", "get_message_link", "list_scheduled_messages",
    "get_common_chats", "list_forum_topics"})
_EXPANDED_WRITE_ACTIONS = frozenset({
    "create_channel", "create_private_group", "edit_chat_title",
    "edit_chat_about", "edit_chat_username", "delete_chat", "join_chat",
    "leave_chat", "invite_user", "remove_member", "ban_member",
    "unban_member", "restrict_member", "promote_admin", "demote_admin",
    "pin_message", "unpin_message", "unpin_all_messages",
    "forward_message", "copy_message", "send_poll", "vote_poll",
    "archive_chat", "unarchive_chat", "mute_chat", "unmute_chat",
    "mark_read", "mark_unread", "pin_dialog", "unpin_dialog",
    "set_slow_mode", "toggle_forum", "toggle_signatures",
    "toggle_join_to_send", "toggle_no_forwards", "create_forum_topic",
    "edit_forum_topic", "close_forum_topic", "reopen_forum_topic",
    "block_user", "unblock_user", "add_contact", "delete_contact",
    "remove_reaction", "delete_story", "pin_story", "unpin_story",
    "edit_profile", "schedule_message", "delete_scheduled_message",
    "save_draft", "clear_draft", "get_invite_link"})
ALLOWED_ACTIONS = ALLOWED_ACTIONS | _EXPANDED_READ_ACTIONS | _EXPANDED_WRITE_ACTIONS
READ_ACTIONS = frozenset(
    {"list_chats", "read_history", "search_history", "download_profile_photo",
     "find_personal_channel_history", "list_stories", "download_story",
     "get_user_info", "random_group_member"}) | _EXPANDED_READ_ACTIONS
WRITE_ACTIONS = frozenset(
    {"send_message", "edit_own_message", "delete_own_message", "set_reaction",
     "create_public_group"}) | _EXPANDED_WRITE_ACTIONS
# Single-emoji allowlist for set_reaction (canonical forms; "❤️" is
# normalized to "❤" during validation so the binding is exact).
REACTION_EMOJIS = frozenset(
    {"👍", "👎", "❤", "🔥", "🎉", "😂", "😮", "😢", "🙏", "👏"})
MAX_PROFILE_PHOTO_BYTES = 5 * 1024 * 1024
# find_personal_channel_history media: only the approved last-N messages'
# own media, per-file and total bounds, into a private broker directory.
MAX_MESSAGE_MEDIA_BYTES = 20 * 1024 * 1024
MAX_MESSAGE_MEDIA_TOTAL_BYTES = 60 * 1024 * 1024
MAX_SCAN_LIMIT = 500
_DEFAULT_SCAN_LIMIT = 100
RECURRING_ACTIONS = frozenset({"read_history", "search_history"})
ROLES = frozenset({"owner", "admin"})

_LIMIT_CAPS = {"list_chats": 100, "read_history": 50, "search_history": 50,
               "find_personal_channel_history": 20, "list_stories": 50,
               "list_members": 200, "list_contacts": 50,
               "search_public": 50, "list_folders": 50,
               "list_pinned_messages": 50, "list_scheduled_messages": 50,
               "get_common_chats": 50, "list_forum_topics": 100}
MAX_DIALOG_SAMPLE = 100
MAX_MEMBER_SAMPLE = 200
_DEFAULT_LIMIT = 20
_MAX_TEXT = 4096
_MAX_QUERY = 200
_MIN_INTERVAL_HOURS = 1
_MAX_INTERVAL_HOURS = 24 * 30
_AUDIT_CAP = 500

# Conservative local heuristics (NOT official Telegram limits; see module
# docstring).  Token bucket: capacity, seconds per refilled token.
_BUCKETS = {
    # Risk-balanced, not one-size-fits-all: exact small reads are normal
    # Telegram use; dialog enumeration, search, writes and profile scans
    # stay conservative because their fan-out/pattern risk is higher.
    "list_chats": (2, 300),
    "read_history": (6, 60),
    "search_history": (2, 300),
    "send_message": (3, 60),
    "edit_own_message": (2, 180),
    "delete_own_message": (2, 180),
    "download_profile_photo": (4, 120),
    "set_reaction": (4, 60),
    "find_personal_channel_history": (1, 900),
    "list_stories": (4, 60),
    "download_story": (4, 60),
    "get_user_info": (4, 120),
    "random_group_member": (2, 300),
    "create_public_group": (1, 3600),
    "read": (10, 30),
    "write": (4, 60),
}
# Weighted request budget: one approved action can fan out into many
# MTProto calls (profile scans, album expansion, downloads), so count
# estimated internal cost, not just actions.  Local heuristics only.
_ACTION_COST = {"list_chats": 3, "read_history": 2, "search_history": 6,
                "send_message": 3, "edit_own_message": 3,
                "delete_own_message": 3, "download_profile_photo": 2,
                "set_reaction": 2, "find_personal_channel_history": 14,
                "list_stories": 3, "download_story": 4,
                "get_user_info": 3, "random_group_member": 5,
                "create_public_group": 8}
_BUDGET_10MIN = 42
_BUDGET_HOURLY = 96
_BUDGET_DAILY = 288
_SENSITIVE_COST = 12
_PREVENTIVE_COOLDOWN_SECONDS = 1800
# Hourly / daily caps per action (local heuristics).
_CAPS = {
    "list_chats": (6, 24),
    "read_history": (12, 60),
    "search_history": (6, 24),
    "send_message": (20, 100),
    "edit_own_message": (8, 24),
    "delete_own_message": (8, 24),
    "download_profile_photo": (6, 24),
    "set_reaction": (12, 60),
    "find_personal_channel_history": (2, 6),
    "list_stories": (12, 48),
    "download_story": (12, 48),
    "get_user_info": (12, 48),
    "random_group_member": (6, 24),
    "create_public_group": (2, 6),
}
for _action in _EXPANDED_READ_ACTIONS:
    _BUCKETS.setdefault(_action, (4, 120))
    _ACTION_COST.setdefault(_action, 3)
    _CAPS.setdefault(_action, (12, 48))
for _action in _EXPANDED_WRITE_ACTIONS:
    _BUCKETS.setdefault(_action, (2, 300))
    _ACTION_COST.setdefault(_action, 5)
    _CAPS.setdefault(_action, (6, 24))
for _action in ("create_channel", "create_private_group", "delete_chat",
                "join_chat", "leave_chat", "invite_user", "ban_member",
                "promote_admin", "demote_admin"):
    _BUCKETS[_action] = (1, 3600)
    _ACTION_COST[_action] = 8
    _CAPS[_action] = (2, 6)
del _action
_PER_TARGET_WRITE_HOURLY = 10
_PER_TARGET_WRITE_DAILY = 30
_DISTINCT_WRITE_TARGETS_HOURLY = 5
_CIRCUIT_FLOOD_THRESHOLD = 2
_CIRCUIT_FLOOD_WINDOW = 24 * 3600
_CIRCUIT_OPEN_SECONDS = 3600
_CIRCUIT_RESTRICTION_SECONDS = 24 * 3600
# After any flood/restriction signal the broker does not return to full
# speed when the wait expires: it ramps back slowly (recovery window,
# reduced budget, long spacing between operations).  Repeated signals
# escalate the level, the circuit duration, and the recovery window.
_RECOVERY_SECONDS = (6 * 3600, 24 * 3600, 72 * 3600)
_RECOVERY_BUDGET_FRACTION = (0.25, 0.1, 0.05)
_RECOVERY_SPACING_SECONDS = (300, 900, 1800)

_USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{5,32}$")
_PUBLIC_USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{9}$")
MAX_USERNAME_ATTEMPTS = 5
_IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_PHONE_RE = re.compile(r"^\+[0-9]{7,15}$")

_SPEC_KEYS = frozenset(
    {"action", "target", "limit", "query", "text", "message_id", "emoji",
     "title_variants", "scan_limit", "include_grouped_media",
     "download_media", "fallback_if_empty", "dialog_limit", "member_limit",
     "story_id", "include_thumbnails", "group_title",
     "username_candidates", "user_target", "source_target",
     "destination_target", "about", "invite_hash", "duration_seconds",
     "enabled", "option_indices", "poll_question", "poll_options",
     "poll_anonymous", "poll_multiple", "confirm_title", "member_filter",
     "first_name", "last_name", "bio", "schedule_at", "topic_id",
     "recurrence", "idempotency_key", "purpose"}
)


# --------------------------------------------------------------------------
# Errors: grouped, with a reason and a next step; never a raw traceback or
# the underlying exception text (which could carry secrets or message text).
# --------------------------------------------------------------------------
class BrokerError(Exception):
    code = "broker_error"

    def __init__(self, reason, next_step, code=None):
        super().__init__(reason)
        self.reason = reason
        self.next_step = next_step
        if code:
            self.code = code

    def to_dict(self):
        return {"code": self.code, "reason": self.reason, "next_step": self.next_step}


class ValidationError(BrokerError):
    code = "validation"


class AccessDeniedError(BrokerError):
    code = "access_denied"


class ApprovalError(BrokerError):
    code = "approval"


class NotConfiguredError(BrokerError):
    code = "not_configured"


class MissingDependencyError(BrokerError):
    code = "missing_dependency"


class BrokerClientError(Exception):
    """Client-protocol error.  ``seconds`` = flood wait, ``partial`` = items
    fetched before failing, ``restricted`` = account restriction signal."""

    def __init__(self, code="client_error", seconds=None, partial=None, restricted=False):
        super().__init__(code)
        self.code = code
        self.seconds = seconds
        self.partial = partial
        self.restricted = restricted


def _err(code, reason, next_step):
    return {"code": code, "reason": reason, "next_step": next_step}


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------
def _module_available(name):
    if name in sys.modules:
        return True
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def telegram_proxy_from_env(env=None):
    """Return Telethon proxy dict from standard proxy environment.

    Muse's VM egress is proxy-only for arbitrary TCP: direct MTProto to a
    Telegram DC is reset during auth-key generation, while HTTP CONNECT
    through the configured egress proxy reaches every DC.  Telethon does
    not read proxy environment variables itself, so the broker must pass
    them explicitly.  Only the parsed dict is returned to Telethon; proxy
    credentials are never logged or included in status.
    """
    env = os.environ if env is None else env
    raw = ""
    for name in ("TELEGRAM_PROXY", "ALL_PROXY", "all_proxy",
                 "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        raw = str(env.get(name) or "").strip()
        if raw:
            break
    if not raw:
        return None
    from urllib.parse import unquote, urlparse

    parsed = urlparse(raw if "://" in raw else "http://" + raw)
    scheme = (parsed.scheme or "http").lower()
    proxy_type = {
        "http": "http",
        "https": "http",
        "socks5": "socks5",
        "socks5h": "socks5",
        "socks4": "socks4",
        "socks4a": "socks4",
    }.get(scheme)
    if not proxy_type or not parsed.hostname or not parsed.port:
        raise MissingDependencyError(
            "The configured Telegram proxy is invalid.",
            "Set TELEGRAM_PROXY or HTTPS_PROXY to a valid http/socks proxy URL.",
            code="proxy_invalid",
        )
    if not _module_available("python_socks"):
        raise MissingDependencyError(
            "python-socks is required for the configured Telegram proxy.",
            "Install python-socks[asyncio] in the broker environment, then retry.",
            code="proxy_dependency_missing",
        )
    proxy = {
        "proxy_type": proxy_type,
        "addr": parsed.hostname,
        "port": int(parsed.port),
        "rdns": True,
    }
    if parsed.username:
        proxy["username"] = unquote(parsed.username)
    if parsed.password:
        proxy["password"] = unquote(parsed.password)
    return proxy


def telegram_client_kwargs(env=None, timeout=20):
    """Connection settings shared by every real Telethon client.

    ``request_retries=0`` is deliberate: retrying an RPC whose response was
    lost could duplicate a login-code request or a write.  Connection
    retries only cover establishing/re-establishing the MTProto transport.
    ``raise_last_call_error=True`` is essential with zero request retries:
    after a Phone/Network/User migrate response Telethon switches DC and
    otherwise raises a bare ``ValueError: Request was unsuccessful`` instead
    of the real migrate error, hiding the cause and preventing a safe
    one-time retry on the new DC.
    """
    kwargs = {
        "connection_retries": 3,
        "retry_delay": 2,
        "timeout": timeout,
        "request_retries": 0,
        # Broker schedules every flood wait itself; Telethon must not
        # silently sleep/retry inside an approved operation.
        "flood_sleep_threshold": 0,
        "raise_last_call_error": True,
        "auto_reconnect": True,
        "receive_updates": False,
        "use_ipv6": False,
    }
    proxy = telegram_proxy_from_env(env)
    if proxy:
        kwargs["proxy"] = proxy
    return kwargs


def _load_fernet():
    """Return the Fernet class if cryptography is installed, else None."""
    try:
        from cryptography.fernet import Fernet
    except Exception:
        return None
    return Fernet


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _binding_hash(fields):
    return _sha(_canonical(fields))


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _deterministic_jitter(seed_text, cap_seconds):
    if cap_seconds <= 0:
        return 0
    return int(_sha(seed_text)[:8], 16) % (int(cap_seconds) + 1)


def _chmod(path, mode):
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def _atomic_write(path, data_bytes):
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data_bytes)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    _chmod(tmp, 0o600)
    os.replace(tmp, path)
    _chmod(path, 0o600)


def _check_actor(role, actor_id, *, owner_only=False, allow_system=False):
    if allow_system and role == "system":
        return
    if role not in ROLES or not _is_int(actor_id) or actor_id <= 0:
        raise AccessDeniedError(
            "Only the owner or a bridge admin may use the stored account.",
            "Ask the owner to perform or approve this action.",
        )
    if owner_only and role != "owner":
        raise AccessDeniedError(
            "Only the owner may manage the account, approvals, and settings.",
            "Ask the owner to do this; admins act only inside an owner-approved grant.",
        )


# --------------------------------------------------------------------------
# Spec validation (strict allowlist; anything else is rejected, unexecuted)
# --------------------------------------------------------------------------
def _validate_target(target):
    if not isinstance(target, dict) or len(target) != 1:
        raise ValidationError(
            "Target must name exactly one chat.",
            "Use {'peer_id': <id>} from list_chats, or {'username': '<name>'}.",
        )
    if "peer_id" in target:
        peer = target["peer_id"]
        if not _is_int(peer) or peer == 0 or abs(peer) >= 2**63:
            raise ValidationError("peer_id must be a non-zero integer.", "Copy it from list_chats.")
        return {"peer_id": peer}
    if "username" in target:
        name = target["username"]
        if not isinstance(name, str) or not _USERNAME_RE.match(name):
            raise ValidationError("username is not a valid Telegram username.", "Check the spelling.")
        return {"username": name}
    raise ValidationError(
        "Target must use peer_id or username.",
        "Use {'peer_id': <id>} from list_chats, or {'username': '<name>'}.",
    )


def _validate_spec(spec):
    if not isinstance(spec, dict):
        raise ValidationError("Request spec must be an object.", "Send one allowlisted action.")
    unknown = set(spec) - _SPEC_KEYS
    if unknown:
        raise ValidationError(
            "Request contains fields outside the allowlist: " + ", ".join(sorted(map(str, unknown))),
            "Remove them; only action/target/limit/query/text/message_id/emoji/recurrence/idempotency_key/purpose exist.",
        )
    action = spec.get("action")
    if action not in ALLOWED_ACTIONS:
        raise ValidationError(
            "Action is not allowlisted.",
            "Use one of: " + ", ".join(sorted(ALLOWED_ACTIONS)) + ".",
        )
    out = {"action": action}
    purpose = spec.get("purpose") or f"approved {action}"
    if not isinstance(purpose, str) or not purpose.strip() or len(purpose) > 200:
        raise ValidationError("purpose must be 1-200 characters.", "State the exact purpose.")
    out["purpose"] = " ".join(purpose.split())

    _no_target = {"list_chats", "random_group_member", "create_public_group",
                  "create_channel", "create_private_group", "list_contacts",
                  "search_public", "list_folders", "edit_profile",
                  "forward_message", "copy_message"}
    if action in _no_target or (action == "join_chat" and spec.get("invite_hash")):
        if "target" in spec:
            raise ValidationError(f"{action} takes no target.", "Remove target.")
        out["target"] = None
    else:
        if "target" not in spec:
            raise ValidationError("This action needs exactly one target chat.", "Add target.")
        out["target"] = _validate_target(spec["target"])

    if action in _LIMIT_CAPS:
        limit = spec.get("limit", _DEFAULT_LIMIT)
        if not _is_int(limit) or limit < 1 or limit > _LIMIT_CAPS[action]:
            raise ValidationError(
                f"limit must be between 1 and {_LIMIT_CAPS[action]} for {action}.",
                "Ask for a smaller page; there is no bulk scraping.",
            )
        out["limit"] = limit
    elif "limit" in spec:
        raise ValidationError("limit does not apply to this action.", "Remove limit.")

    if action == "random_group_member":
        for field, default, cap in (("dialog_limit", 30, MAX_DIALOG_SAMPLE),
                                    ("member_limit", 50, MAX_MEMBER_SAMPLE)):
            value = spec.get(field, default)
            if not _is_int(value) or not (1 <= value <= cap):
                raise ValidationError(
                    f"{field} must be between 1 and {cap}.",
                    "Bound the random sampling; there is no full scan.")
            out[field] = value
    elif "dialog_limit" in spec or "member_limit" in spec:
        raise ValidationError(
            "dialog_limit/member_limit only apply to random_group_member.",
            "Remove them.")

    if action in ("create_public_group", "create_channel", "create_private_group",
                  "edit_chat_title", "create_forum_topic", "edit_forum_topic"):
        title = spec.get("group_title")
        if not isinstance(title, str):
            raise ValidationError("group_title must be text.",
                                  "Give the exact group title.")
        title = title.strip()
        if not (1 <= len(title) <= 128) or any(
                ord(ch) < 32 or ord(ch) == 127 for ch in title):
            raise ValidationError(
                "group_title must be 1-128 visible characters.",
                "Give the exact group title.")
        candidates = spec.get("username_candidates")
        if action in ("create_private_group", "edit_chat_title",
                      "create_forum_topic", "edit_forum_topic"):
            if candidates is not None:
                raise ValidationError(
                    "username_candidates does not apply to this action.",
                    "Remove username_candidates.")
            candidates = []
        if action == "create_channel" and candidates is None:
            candidates = []
        if not isinstance(candidates, list) or not (
                (0 if action in ("create_channel", "create_private_group",
                                 "edit_chat_title", "create_forum_topic",
                                 "edit_forum_topic") else 1)
                <= len(candidates) <= MAX_USERNAME_ATTEMPTS):
            raise ValidationError(
                "username_candidates must list 1-5 exact candidates.",
                "Propose bounded 10-character usernames on the card.")
        cleaned_candidates = []
        seen_candidates = set()
        for candidate in candidates:
            if not isinstance(candidate, str) or not _PUBLIC_USERNAME_RE.match(candidate):
                raise ValidationError(
                    "Each username candidate must be exactly 10 characters: "
                    "a letter, then letters/digits/underscores.",
                    "Propose valid 10-character usernames.")
            folded = candidate.casefold()
            if folded in seen_candidates:
                raise ValidationError(
                    "username_candidates must be unique.",
                    "Remove duplicate candidates.")
            seen_candidates.add(folded)
            cleaned_candidates.append(candidate)
        out["group_title"] = title
        out["username_candidates"] = cleaned_candidates
    elif action == "edit_chat_username":
        candidates = spec.get("username_candidates")
        if not isinstance(candidates, list) or not (
                1 <= len(candidates) <= MAX_USERNAME_ATTEMPTS):
            raise ValidationError(
                "username_candidates must list 1-5 exact candidates.",
                "Propose bounded 10-character usernames on the card.")
        cleaned_candidates = []
        seen_candidates = set()
        for candidate in candidates:
            if not isinstance(candidate, str) or not _PUBLIC_USERNAME_RE.match(candidate):
                raise ValidationError(
                    "Each username candidate must be exactly 10 characters.",
                    "Propose valid 10-character usernames.")
            if candidate.casefold() in seen_candidates:
                raise ValidationError("username_candidates must be unique.",
                                      "Remove duplicates.")
            seen_candidates.add(candidate.casefold())
            cleaned_candidates.append(candidate)
        out["group_title"] = None
        out["username_candidates"] = cleaned_candidates
    elif "group_title" in spec or "username_candidates" in spec:
        raise ValidationError(
            "group_title/username_candidates only apply to group/channel "
            "create/edit actions.", "Remove them.")
    else:
        out["group_title"] = None
        out["username_candidates"] = None

    if action in ("download_story", "delete_story", "pin_story", "unpin_story"):
        story_id = spec.get("story_id")
        if not _is_int(story_id) or story_id <= 0:
            raise ValidationError(
                "story_id must be a positive integer.",
                "Copy it from list_stories.")
        out["story_id"] = story_id
    elif "story_id" in spec:
        raise ValidationError(
            "story_id only applies to story actions.", "Remove story_id.")
    include_thumbnails = spec.get("include_thumbnails", False)
    if not isinstance(include_thumbnails, bool):
        raise ValidationError("include_thumbnails must be true or false.",
                              "Use a boolean.")
    if include_thumbnails and action != "list_stories":
        raise ValidationError(
            "include_thumbnails only applies to list_stories.", "Remove it.")
    out["include_thumbnails"] = include_thumbnails

    if action in ("search_history", "search_public", "list_contacts",
                  "list_members"):
        query = spec.get("query")
        if action != "list_members" and (
                not isinstance(query, str) or not query.strip()
                or len(query) > _MAX_QUERY):
            raise ValidationError("query must be 1-200 characters.", "Shorten the search query.")
        if query is not None and (not isinstance(query, str)
                                  or len(query) > _MAX_QUERY):
            raise ValidationError("query must be at most 200 characters.", "Shorten it.")
        out["query"] = query
    elif "query" in spec:
        raise ValidationError("query does not apply to this action.", "Remove query.")

    for flag in ("include_grouped_media", "download_media", "fallback_if_empty"):
        value = spec.get(flag, False)
        if not isinstance(value, bool):
            raise ValidationError(f"{flag} must be true or false.", "Use a boolean.")
        if value and flag != "fallback_if_empty" and action not in ("read_history", "search_history"):
            raise ValidationError(f"{flag} only applies to read/search history.", "Remove it.")
        out[flag] = value

    if action in ("send_message", "edit_own_message", "schedule_message",
                  "save_draft"):
        text = spec.get("text")
        if not isinstance(text, str) or not text or len(text) > _MAX_TEXT:
            raise ValidationError("text must be 1-4096 characters.", "Shorten the message text.")
        out["text"] = text
    elif "text" in spec:
        raise ValidationError("text only applies to send/edit/schedule/draft.", "Remove text.")

    if action in ("edit_own_message", "delete_own_message", "set_reaction",
                  "read_history", "pin_message", "unpin_message",
                  "forward_message", "copy_message", "vote_poll",
                  "get_poll_results", "get_message_link", "remove_reaction",
                  "delete_scheduled_message"):
        mid = spec.get("message_id")
        if action == "read_history" and mid is None:
            out["message_id"] = None
        elif not _is_int(mid) or mid <= 0:
            raise ValidationError("message_id must be a positive integer.", "Copy it from read_history.")
        else:
            out["message_id"] = mid
    elif "message_id" in spec:
        raise ValidationError(
            "message_id does not apply to this action.",
            "Remove message_id.")

    if action == "read_history" and out.get("message_id") is not None:
        if out.get("limit") != 1:
            raise ValidationError(
                "read_history with message_id is one exact message; limit must be 1.",
                "Set limit to 1.")
    if action == "find_personal_channel_history":
        variants = spec.get("title_variants")
        if not isinstance(variants, list) or not (1 <= len(variants) <= 8):
            raise ValidationError(
                "title_variants must list 1-8 exact personal-channel titles.",
                "Give the exact title spellings to match, nothing broader.")
        cleaned_variants = []
        for variant in variants:
            if not isinstance(variant, str):
                raise ValidationError("Each title variant must be text.",
                                      "Give exact title spellings.")
            variant = " ".join(variant.split())
            if not (2 <= len(variant) <= 80):
                raise ValidationError(
                    "Each title variant must be 2-80 characters.",
                    "Give exact title spellings.")
            if variant not in cleaned_variants:
                cleaned_variants.append(variant)
        out["title_variants"] = cleaned_variants
        scan_limit = spec.get("scan_limit", _DEFAULT_SCAN_LIMIT)
        if not _is_int(scan_limit) or not (1 <= scan_limit <= MAX_SCAN_LIMIT):
            raise ValidationError(
                f"scan_limit must be between 1 and {MAX_SCAN_LIMIT}.",
                "Bound the subscriber-profile scan.")
        out["scan_limit"] = scan_limit
    elif "title_variants" in spec or "scan_limit" in spec:
        raise ValidationError(
            "title_variants/scan_limit only apply to "
            "find_personal_channel_history.",
            "Remove them.")

    if action == "set_reaction":
        emoji = spec.get("emoji")
        if emoji == "❤️":  # variation-selector form of the allowlisted heart
            emoji = "❤"
        if not isinstance(emoji, str) or emoji not in REACTION_EMOJIS:
            raise ValidationError(
                "emoji must be exactly one allowlisted reaction: "
                + " ".join(sorted(REACTION_EMOJIS)) + ".",
                "Pick one allowlisted emoji; custom/multiple reactions are not supported.")
        out["emoji"] = emoji
    elif "emoji" in spec:
        raise ValidationError("emoji only applies to set_reaction.", "Remove emoji.")

    # Expanded exact-operation fields.  Every value is approval-bound;
    # no field can name an arbitrary MTProto method or bulk list.
    _user_actions = {"invite_user", "remove_member", "ban_member",
                     "unban_member", "restrict_member", "promote_admin",
                     "demote_admin", "get_member_info", "block_user",
                     "unblock_user", "add_contact", "delete_contact",
                     "get_common_chats"}
    if action in _user_actions:
        if "user_target" not in spec:
            raise ValidationError("This action needs exactly one user_target.",
                                  "Add one exact user.")
        out["user_target"] = _validate_target(spec["user_target"])
    elif "user_target" in spec:
        raise ValidationError("user_target does not apply to this action.",
                              "Remove user_target.")
    else:
        out["user_target"] = None
    if action in ("forward_message", "copy_message"):
        for field in ("source_target", "destination_target"):
            if field not in spec:
                raise ValidationError(f"This action needs {field}.",
                                      "Give one exact source and destination.")
            out[field] = _validate_target(spec[field])
    elif "source_target" in spec or "destination_target" in spec:
        raise ValidationError("source/destination only apply to forward/copy.",
                              "Remove them.")
    else:
        out["source_target"] = None
        out["destination_target"] = None
    if action in ("create_channel", "create_private_group",
                  "create_public_group", "edit_chat_about"):
        about = spec.get("about", "")
        if not isinstance(about, str) or len(about) > 255:
            raise ValidationError("about must be at most 255 characters.",
                                  "Shorten the description.")
        out["about"] = about
    elif "about" in spec:
        raise ValidationError("about does not apply to this action.", "Remove about.")
    else:
        out["about"] = None
    if action == "join_chat":
        invite_hash = spec.get("invite_hash")
        if invite_hash is not None and (
                not isinstance(invite_hash, str)
                or not re.match(r"^[A-Za-z0-9_-]{8,64}$", invite_hash)):
            raise ValidationError("invite_hash is invalid.",
                                  "Copy only the hash from an exact invite link.")
        out["invite_hash"] = invite_hash
    elif "invite_hash" in spec:
        raise ValidationError("invite_hash only applies to join_chat.",
                              "Remove invite_hash.")
    else:
        out["invite_hash"] = None
    if action in ("mute_chat", "restrict_member", "set_slow_mode"):
        duration = spec.get("duration_seconds")
        caps = {"mute_chat": 366 * 86400, "restrict_member": 366 * 86400,
                "set_slow_mode": 3600}
        minimum = 60 if action == "restrict_member" else 0
        if not _is_int(duration) or not (minimum <= duration <= caps[action]):
            raise ValidationError(
                f"duration_seconds must be {minimum}-{caps[action]} for {action}.",
                "Give one exact bounded duration; restrict needs at "
                "least 60 seconds (0 would be permanent).")
        out["duration_seconds"] = duration
    elif "duration_seconds" in spec:
        raise ValidationError("duration_seconds does not apply here.",
                              "Remove duration_seconds.")
    else:
        out["duration_seconds"] = None
    if action in ("toggle_forum", "toggle_signatures",
                  "toggle_join_to_send", "toggle_no_forwards"):
        enabled = spec.get("enabled")
        if not isinstance(enabled, bool):
            raise ValidationError("enabled must be true or false.",
                                  "State the exact desired setting.")
        out["enabled"] = enabled
    elif "enabled" in spec:
        raise ValidationError("enabled does not apply here.", "Remove enabled.")
    else:
        out["enabled"] = None
    if action == "send_poll":
        question = spec.get("poll_question")
        options = spec.get("poll_options")
        if not isinstance(question, str) or not (1 <= len(question.strip()) <= 255):
            raise ValidationError("poll_question must be 1-255 characters.",
                                  "Give the exact question.")
        if not isinstance(options, list) or not (2 <= len(options) <= 10) or any(
                not isinstance(x, str) or not (1 <= len(x.strip()) <= 100)
                for x in options):
            raise ValidationError("poll_options must list 2-10 exact options.",
                                  "Give bounded poll options.")
        for field in ("poll_anonymous", "poll_multiple"):
            if not isinstance(spec.get(field, True if field == "poll_anonymous" else False), bool):
                raise ValidationError(f"{field} must be true or false.", "Use a boolean.")
        out["poll_question"] = question.strip()
        out["poll_options"] = [x.strip() for x in options]
        out["poll_anonymous"] = spec.get("poll_anonymous", True)
        out["poll_multiple"] = spec.get("poll_multiple", False)
        out["option_indices"] = None
    elif action == "vote_poll":
        indices = spec.get("option_indices")
        if not isinstance(indices, list) or not (1 <= len(indices) <= 10) or any(
                not _is_int(x) or not (0 <= x <= 9) for x in indices) or len(set(indices)) != len(indices):
            raise ValidationError("option_indices must list unique indices 0-9.",
                                  "Give exact poll option indices.")
        out["option_indices"] = indices
        out["poll_question"] = None; out["poll_options"] = None
        out["poll_anonymous"] = None; out["poll_multiple"] = None
    elif any(k in spec for k in ("option_indices", "poll_question",
                                 "poll_options", "poll_anonymous",
                                 "poll_multiple")):
        raise ValidationError("Poll fields only apply to send_poll/vote_poll.",
                              "Remove poll fields.")
    else:
        out["option_indices"] = None; out["poll_question"] = None
        out["poll_options"] = None; out["poll_anonymous"] = None
        out["poll_multiple"] = None
    if action == "delete_chat":
        confirm = spec.get("confirm_title")
        if not isinstance(confirm, str) or not (1 <= len(confirm.strip()) <= 128):
            raise ValidationError("confirm_title must exactly name the chat.",
                                  "Copy the exact current title.")
        out["confirm_title"] = confirm.strip()
    elif "confirm_title" in spec:
        raise ValidationError("confirm_title only applies to delete_chat.",
                              "Remove confirm_title.")
    else:
        out["confirm_title"] = None
    if action == "list_members":
        member_filter = spec.get("member_filter", "all")
        if member_filter not in ("all", "admins", "banned"):
            raise ValidationError("member_filter must be all/admins/banned.",
                                  "Pick one bounded member list.")
        out["member_filter"] = member_filter
    elif "member_filter" in spec:
        raise ValidationError("member_filter only applies to list_members.",
                              "Remove member_filter.")
    else:
        out["member_filter"] = None
    if action == "edit_profile":
        values = {}
        for field, cap in (("first_name", 64), ("last_name", 64), ("bio", 140)):
            value = spec.get(field)
            if value is not None and (not isinstance(value, str) or len(value) > cap):
                raise ValidationError(f"{field} must be at most {cap} characters.",
                                      "Shorten the profile field.")
            values[field] = value
        if all(v is None for v in values.values()):
            raise ValidationError("edit_profile needs one exact field.",
                                  "Give first_name, last_name, or bio.")
        out.update(values)
    elif any(k in spec for k in ("first_name", "last_name", "bio")):
        raise ValidationError("Profile fields only apply to edit_profile.",
                              "Remove them.")
    else:
        out["first_name"] = None; out["last_name"] = None; out["bio"] = None
    if action == "schedule_message":
        schedule_at = spec.get("schedule_at")
        if not isinstance(schedule_at, str) or len(schedule_at) > 40:
            raise ValidationError("schedule_at must be an ISO timestamp.",
                                  "Give one exact future time.")
        try:
            from datetime import datetime as _dt
            parsed = _dt.fromisoformat(schedule_at.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                raise ValueError
            from datetime import timezone as _tz
            if parsed.timestamp() <= time.time() + 30:
                raise ValidationError(
                    "schedule_at must be in the future.",
                    "Give one exact future time; a past time would "
                    "send immediately.")
        except ValidationError:
            raise
        except Exception:
            raise ValidationError("schedule_at must be ISO with timezone.",
                                  "Give one exact future time.")
        out["schedule_at"] = schedule_at
    elif "schedule_at" in spec:
        raise ValidationError("schedule_at only applies to schedule_message.",
                              "Remove schedule_at.")
    else:
        out["schedule_at"] = None
    if action in ("edit_forum_topic", "close_forum_topic",
                  "reopen_forum_topic"):
        topic_id = spec.get("topic_id")
        if not _is_int(topic_id) or topic_id <= 0:
            raise ValidationError("topic_id must be a positive integer.",
                                  "Copy it from list_forum_topics.")
        out["topic_id"] = topic_id
    elif "topic_id" in spec:
        raise ValidationError("topic_id only applies to forum-topic edit/close.",
                              "Remove topic_id.")
    else:
        out["topic_id"] = None

    recurrence = spec.get("recurrence")
    if recurrence is not None:
        if action not in RECURRING_ACTIONS:
            raise ValidationError(
                "Only read_history/search_history may recur; writes are one-time.",
                "Remove recurrence, or use a read/search action.",
            )
        if not isinstance(recurrence, dict) or set(recurrence) != {"interval_hours"}:
            raise ValidationError(
                "recurrence must be {'interval_hours': <hours>}.",
                "Give one interval in hours.",
            )
        hours = recurrence["interval_hours"]
        if isinstance(hours, bool) or not isinstance(hours, (int, float)) or not (
            _MIN_INTERVAL_HOURS <= hours <= _MAX_INTERVAL_HOURS
        ):
            raise ValidationError(
                f"interval_hours must be between {_MIN_INTERVAL_HOURS} and {_MAX_INTERVAL_HOURS}.",
                "Use an interval of at least one hour.",
            )
        if out.get("include_grouped_media") or out.get("download_media") or out.get("fallback_if_empty") or out.get("message_id"):
            raise ValidationError("Grouped-media expansion/download is one-time only.", "Remove recurrence.")
        out["recurrence"] = {"interval_hours": hours}
    else:
        out["recurrence"] = None

    key = spec.get("idempotency_key")
    if key is not None:
        if not isinstance(key, str) or not _IDEMPOTENCY_RE.match(key):
            raise ValidationError("idempotency_key has invalid characters.", "Use letters/digits/._:- only.")
        out["idempotency_key"] = key
    else:
        out["idempotency_key"] = None
    return out


def _binding_fields(record, fingerprint):
    return {
        "account_fingerprint": fingerprint,
        "requester_role": record["requester_role"],
        "requester_id": record["requester_id"],
        "action": record["action"],
        "target": record["target"],
        "limit": record.get("limit"),
        "query_hash": record.get("query_hash"),
        "text_hash": record.get("text_hash"),
        "message_id": record.get("message_id"),
        "emoji": record.get("emoji"),
        "title_variants": record.get("title_variants"),
        "scan_limit": record.get("scan_limit"),
        "dialog_limit": record.get("dialog_limit"),
        "member_limit": record.get("member_limit"),
        **({"story_id": record.get("story_id")}
           if record.get("story_id") is not None else {}),
        **({"include_thumbnails": True}
           if record.get("include_thumbnails") else {}),
        **({"group_title": record.get("group_title"),
            "username_candidates": record.get("username_candidates")}
           if record.get("group_title") is not None
           or record.get("username_candidates") is not None else {}),
        **({field: record.get(field) for field in (
            "user_target", "source_target", "destination_target", "about",
            "invite_hash", "duration_seconds", "enabled", "option_indices",
            "poll_question", "poll_options", "poll_anonymous",
            "poll_multiple", "confirm_title", "member_filter", "first_name",
            "last_name", "bio", "schedule_at", "topic_id")}
           if record.get("action") in _EXPANDED_READ_ACTIONS
           or record.get("action") in _EXPANDED_WRITE_ACTIONS else {}),
        "include_grouped_media": bool(record.get("include_grouped_media")),
        "download_media": bool(record.get("download_media")),
        "fallback_if_empty": bool(record.get("fallback_if_empty")),
        "recurrence": record.get("recurrence"),
        "idempotency_key_hash": record.get("idempotency_key_hash"),
        "purpose": record.get("purpose"),
    }


def _sanitize_items(raw, limit):
    """Keep only known fields; content stays data, capped at the approved limit."""
    items = []
    seen = set()
    total_chars = 0
    if not isinstance(raw, (list, tuple)):
        return items
    for entry in raw[:limit]:
        if not isinstance(entry, dict):
            continue
        clean = {}
        for key in ("id", "peer_id", "sender_id", "message_id", "grouped_id",
                    "reply_to_message_id", "views", "group_peer_id",
                    "media_ttl_seconds", "media_duration_seconds",
                    "media_size_bytes", "common_chats_count",
                    "personal_channel_id", "username_attempts",
                    "participants_count", "admins_count", "online_count",
                    "slow_mode_seconds", "unread_count", "pinned_count",
                    "total_voters", "topic_id", "folder_id", "chat_count"):
            if _is_int(entry.get(key)):
                clean[key] = entry[key]
        for key in ("title", "type", "date", "username", "username_display",
                    "sender_name", "media_type", "media_error",
                    "expire_date", "name", "group_title", "group_username",
                    "group_username_display", "first_name", "last_name",
                    "status", "last_seen", "media_mime_type",
                    "public_link", "invite_link", "username_error",
                    "about", "member_role", "question", "topic_title",
                    "folder_title", "link"):
            if isinstance(entry.get(key), str):
                clean[key] = entry[key][:200]
        for key in ("username", "username_display", "group_username",
                    "group_username_display"):
            if key in entry and entry[key] is None:
                clean[key] = None
        if isinstance(entry.get("caption"), str):
            clean["caption"] = entry["caption"][:2048]
        if isinstance(entry.get("bio"), str):
            clean["bio"] = entry["bio"][:1000]
        options = entry.get("options")
        if isinstance(options, (list, tuple)):
            clean["options"] = [str(x)[:100] for x in options[:10]
                                if isinstance(x, (str, int))]
        votes = entry.get("votes")
        if isinstance(votes, (list, tuple)):
            clean["votes"] = [x for x in votes[:10] if _is_int(x)]
        usernames = entry.get("usernames")
        if isinstance(usernames, (list, tuple)):
            clean["usernames"] = [name[:32] for name in usernames[:10]
                                  if isinstance(name, str)
                                  and _USERNAME_RE.match(name)]
        if isinstance(entry.get("text"), str):
            clean["text"] = entry["text"][:_MAX_TEXT]
        for key in ("outgoing", "pinned", "public", "close_friends", "thumbnail",
                    "is_bot", "premium", "verified", "scam", "fake",
                    "restricted", "has_profile_photo", "is_public",
                    "is_admin", "is_creator", "is_banned", "is_restricted",
                    "forum", "signatures", "join_to_send", "no_forwards",
                    "archived", "muted", "closed"):
            if isinstance(entry.get(key), bool):
                clean[key] = entry[key]
        if isinstance(entry.get("reply_quote_text"), str) and entry["reply_quote_text"]:
            clean["reply_quote_text"] = entry["reply_quote_text"][:500]
        reply_context = entry.get("reply_context")
        if isinstance(reply_context, dict):
            nested = {}
            for key in ("id", "sender_id", "grouped_id"):
                if _is_int(reply_context.get(key)):
                    nested[key] = reply_context[key]
            for key in ("date", "sender_name", "media_type"):
                if isinstance(reply_context.get(key), str):
                    nested[key] = reply_context[key][:200]
            if isinstance(reply_context.get("text"), str):
                nested["text"] = reply_context["text"][:500]
            if nested:
                clean["reply_context"] = nested
        identity = clean.get("id") or clean.get("message_id") or clean.get("peer_id")
        if identity is not None and identity in seen:
            continue
        if identity is not None:
            seen.add(identity)
        size = len(json.dumps(clean, ensure_ascii=False))
        if total_chars + size > 12000:
            break
        total_chars += size
        items.append(clean)
    return items


# --------------------------------------------------------------------------
# Telethon adapter (lazy import; sync facade over asyncio).  One short-lived
# connection per operation, no always-online/typing presence, and no
# arbitrary method/media surface: every handler is one exact, approval-bound
# registry operation (see ALLOWED_ACTIONS), never a caller-chosen call.
# --------------------------------------------------------------------------
class _TelethonSyncClient:
    def __init__(self, session_path, api_id, api_hash):
        self._session_path = str(session_path)
        self._api_id = api_id
        self._api_hash = api_hash

    def _run(self, coro_fn, timeout=20):
        import asyncio

        try:
            from telethon import TelegramClient
            from telethon.errors import FloodWaitError
        except Exception:
            raise MissingDependencyError(
                "Telethon is not installed, so the user account cannot be used.",
                "Install telethon in the bridge environment, then retry.",
            )

        async def _main():
            client = TelegramClient(
                self._session_path, self._api_id, self._api_hash,
                **telegram_client_kwargs(timeout=timeout))
            await client.connect()
            try:
                if not await client.is_user_authorized():
                    raise BrokerClientError("not_authorized")
                return await coro_fn(client)
            finally:
                await client.disconnect()
                for suffix in (".session", ".session-journal"):
                    _chmod(Path(self._session_path + suffix), 0o600)

        try:
            return asyncio.run(_main())
        except FloodWaitError as exc:  # official flood signal: obey it
            raise BrokerClientError("flood_wait", seconds=int(getattr(exc, "seconds", 60)))
        except (BrokerClientError, MissingDependencyError):
            raise
        except Exception as exc:
            name = type(exc).__name__
            restricted = any(s in name for s in ("PeerFlood", "UserRestricted", "Flood"))
            code = re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()[:40]
            raise BrokerClientError(
                "restricted" if restricted else code or "client_error",
                restricted=restricted)

    async def _entity(self, client, target):
        from telethon import utils

        if "peer_id" in target:
            entity = await client.get_entity(target["peer_id"])
        else:
            entity = await client.get_entity(target["username"])
        return entity, utils.get_peer_id(entity)

    @staticmethod
    def _message_dict(msg):
        sender = getattr(msg, "sender", None)
        sender_name = ""
        if sender is not None:
            sender_name = " ".join(str(getattr(sender, k, "") or "") for k in ("first_name", "last_name")).strip()
            sender_name = sender_name or str(getattr(sender, "title", "") or "")
            username = str(getattr(sender, "username", "") or "")
            if username:
                sender_name = f"{sender_name} (@{username})".strip()
        media_type = None
        for attr, label in (("photo", "photo"), ("sticker", "sticker"), ("voice", "voice"),
                            ("audio", "audio"), ("video", "video"), ("document", "document"),
                            ("gif", "animation"), ("poll", "poll"), ("contact", "contact"),
                            ("geo", "location")):
            if getattr(msg, attr, None):
                media_type = label
                break
        media = getattr(msg, "media", None)
        if media_type is None and media is not None:
            # Telethon convenience properties are None for empty/TTL
            # photo/document media and for newer media containers.
            # Preserve the real kind instead of reporting generic media.
            kind = type(media).__name__.lower()
            if "photo" in kind:
                media_type = "photo"
            elif "document" in kind:
                media_type = "document"
            elif "webpage" in kind:
                webpage = getattr(media, "webpage", None)
                media_type = "webpage_photo" if getattr(webpage, "photo", None) else "webpage"
            elif "paid" in kind:
                media_type = "paid_media"
            elif "story" in kind:
                media_type = "story"
            elif "dice" in kind:
                media_type = "dice"
            elif "game" in kind:
                media_type = "game"
            elif "invoice" in kind:
                media_type = "invoice"
            elif "venue" in kind:
                media_type = "venue"
            elif "empty" not in kind:
                media_type = "unsupported_media"
        reply_to = getattr(msg, "reply_to", None)
        reply_to_message_id = getattr(msg, "reply_to_msg_id", None)
        if not isinstance(reply_to_message_id, int):
            reply_to_message_id = getattr(reply_to, "reply_to_msg_id", None)
        ttl_seconds = getattr(media, "ttl_seconds", None)
        if not isinstance(ttl_seconds, int):
            ttl_seconds = getattr(msg, "ttl_period", None)
        document = getattr(media, "document", None) or getattr(msg, "document", None)
        duration = None; mime_type = None; media_size = None
        if document is not None:
            mime_type = str(getattr(document, "mime_type", "") or "") or None
            media_size = getattr(document, "size", None)
            for attr in getattr(document, "attributes", None) or []:
                value = getattr(attr, "duration", None)
                if isinstance(value, (int, float)):
                    duration = int(value); break
        reply_quote_text = getattr(msg, "reply_to_quote_text", None)
        if not isinstance(reply_quote_text, str):
            reply_quote_text = getattr(reply_to, "quote_text", None)
        return {
            "id": msg.id,
            "date": msg.date.isoformat() if getattr(msg, "date", None) else None,
            "sender_id": msg.sender_id,
            "sender_name": sender_name[:200],
            "media_type": media_type,
            "media_ttl_seconds": ttl_seconds if isinstance(ttl_seconds, int) and ttl_seconds > 0 else None,
            "media_duration_seconds": duration,
            "media_mime_type": mime_type[:100] if mime_type else None,
            "media_size_bytes": media_size if isinstance(media_size, int) and media_size > 0 else None,
            "grouped_id": getattr(msg, "grouped_id", None),
            "text": msg.message or "",
            "outgoing": bool(msg.out),
            "reply_to_message_id": reply_to_message_id
            if isinstance(reply_to_message_id, int) else None,
            "reply_quote_text": reply_quote_text[:500]
            if isinstance(reply_quote_text, str) and reply_quote_text else None,
        }

    def list_chats(self, limit):
        async def go(client):
            from telethon import utils

            items = []
            async for dialog in client.iter_dialogs(limit=limit):
                kind = "channel" if dialog.is_channel else "group" if dialog.is_group else "private"
                items.append(
                    {"peer_id": utils.get_peer_id(dialog.entity), "title": dialog.name or "", "type": kind}
                )
            return {"items": items}

        return self._run(go)

    def list_stories(self, target, limit, include_thumbnails=False,
                    media_dir=None):
        """Current + pinned/profile story metadata only.

        GetPeerStories and GetPinnedStories fetch story lists; this
        deliberately never calls ReadStories (which marks viewed) and
        never downloads media.  Results are de-duplicated by story id;
        ``pinned`` is true for profile/pinned stories.
        """
        async def go(client):
            from telethon.tl.functions.stories import (
                GetPeerStoriesRequest, GetPinnedStoriesRequest)
            entity, peer_id = await self._entity(client, target)
            input_peer = await client.get_input_entity(entity)
            current = await client(GetPeerStoriesRequest(peer=input_peer))
            pinned_result = await client(GetPinnedStoriesRequest(
                peer=input_peer, offset_id=0, limit=limit))
            current_stories = getattr(
                getattr(current, "stories", None), "stories", None) or []
            pinned_stories = getattr(pinned_result, "stories", None) or []
            merged = {}
            for story, from_pinned in (
                    [(story, False) for story in current_stories] +
                    [(story, True) for story in pinned_stories]):
                story_id = getattr(story, "id", None)
                if story_id in merged:
                    merged[story_id][1] = merged[story_id][1] or from_pinned
                else:
                    merged[story_id] = [story, from_pinned]
            items = []
            for story, from_pinned in list(merged.values())[:limit]:
                media = getattr(story, "media", None)
                kind = type(media).__name__.lower() if media is not None else ""
                media_type = ("photo" if "photo" in kind else
                              "video" if "document" in kind else
                              "unsupported_media" if kind and "empty" not in kind else None)
                views = getattr(story, "views", None)
                items.append({
                    "id": getattr(story, "id", None),
                    "date": story.date.isoformat() if getattr(story, "date", None) else None,
                    "expire_date": (story.expire_date.isoformat()
                                    if getattr(story, "expire_date", None) else None),
                    "caption": str(getattr(story, "caption", "") or "")[:1000],
                    "media_type": media_type,
                    "pinned": bool(from_pinned or getattr(story, "pinned", False)),
                    "public": bool(getattr(story, "public", False)),
                    "close_friends": bool(getattr(story, "close_friends", False)),
                    "views": getattr(views, "views_count", None),
                })
            if include_thumbnails and media_dir is not None:
                total = 0
                story_by_id = {getattr(story, "id", None): story
                               for story, _pinned in merged.values()}
                for item in items:
                    story = story_by_id.get(item.get("id"))
                    media = getattr(story, "media", None)
                    if media is None or total >= 10 * 1024 * 1024:
                        continue
                    file_name = f"story_{item['id']}_thumb.jpg"
                    path = Path(media_dir) / file_name
                    try:
                        await client.download_media(
                            media, file=str(path), thumb=0)
                    except Exception as exc:
                        if "Flood" in type(exc).__name__:
                            raise
                        if path.is_file(): path.unlink()
                        continue
                    if path.is_file() and 0 < path.stat().st_size <= 1024 * 1024:
                        item["media_file_name"] = file_name
                        item["thumbnail"] = True
                        total += path.stat().st_size
                    elif path.is_file():
                        path.unlink()
            return {"items": items, **self._resolved_identity(entity, peer_id)}
        return self._run(go, timeout=60 if include_thumbnails else 20)

    def download_story(self, target, story_id, media_dir):
        """One exact story's media/caption; never ReadStories."""
        async def go(client):
            from telethon.tl.functions.stories import (
                GetPinnedStoriesRequest, GetStoriesByIDRequest)
            entity, peer_id = await self._entity(client, target)
            input_peer = await client.get_input_entity(entity)
            story = None
            try:
                pinned = await client(GetPinnedStoriesRequest(
                    peer=input_peer, offset_id=0, limit=50))
                story = next((item for item in
                              (getattr(pinned, "stories", None) or [])
                              if getattr(item, "id", None) == story_id
                              and getattr(item, "media", None) is not None), None)
            except Exception as exc:
                if "Flood" in type(exc).__name__:
                    raise
                story = None
            if story is None:
                result = await client(GetStoriesByIDRequest(
                    peer=input_peer, id=[story_id]))
                story = next((item for item in
                              (getattr(result, "stories", None) or [])
                              if getattr(item, "id", None) == story_id
                              and getattr(item, "media", None) is not None), None)
            if story is None:
                raise BrokerClientError("story_not_found")
            media = story.media
            kind = type(media).__name__.lower()
            if "photo" in kind:
                media_type = "photo"; ext = ".jpg"
                nested = getattr(media, "photo", None)
                sizes = getattr(nested, "sizes", None) or []
                size = max((getattr(item, "size", 0) or 0 for item in sizes),
                           default=0)
            elif "document" in kind:
                nested = getattr(media, "document", None)
                mime = str(getattr(nested, "mime_type", "") or "")
                media_type = "video" if mime.startswith("video/") else "document"
                ext = {"video/mp4": ".mp4", "video/quicktime": ".mov",
                       "image/jpeg": ".jpg", "image/png": ".png",
                       "image/webp": ".webp"}.get(mime, ".bin")
                size = getattr(nested, "size", None)
            else:
                raise BrokerClientError("unsupported_media")
            if isinstance(size, int) and size > MAX_MESSAGE_MEDIA_BYTES:
                raise BrokerClientError("media_too_large")
            if media_dir is None:
                raise BrokerClientError("media_download_failed")
            file_name = f"story_{story_id}{ext}"
            path = Path(media_dir) / file_name
            try:
                if media_type in ("video", "document") and nested is not None:
                    # Smaller MTProto parts avoid Telegram RPC TIMEOUT
                    # on proxied story-video downloads.
                    with open(path, "wb") as fh:
                        async for chunk in client.iter_download(
                                nested, request_size=128 * 1024):
                            fh.write(chunk)
                            if fh.tell() > MAX_MESSAGE_MEDIA_BYTES:
                                break
                else:
                    await client.download_media(media, file=str(path))
            except Exception:
                if path.is_file(): path.unlink()
                raise
            if not path.is_file() or path.stat().st_size <= 0:
                raise BrokerClientError("media_download_failed")
            if path.stat().st_size > MAX_MESSAGE_MEDIA_BYTES:
                path.unlink(); raise BrokerClientError("media_too_large")
            views = getattr(story, "views", None)
            item = {
                "id": story_id,
                "date": story.date.isoformat() if getattr(story, "date", None) else None,
                "expire_date": (story.expire_date.isoformat()
                                if getattr(story, "expire_date", None) else None),
                "caption": str(getattr(story, "caption", "") or "")[:2048],
                "media_type": media_type,
                "media_file_name": file_name,
                "pinned": bool(getattr(story, "pinned", False)),
                "public": bool(getattr(story, "public", False)),
                "close_friends": bool(getattr(story, "close_friends", False)),
                "views": getattr(views, "views_count", None),
            }
            return {"items": [item], **self._resolved_identity(entity, peer_id)}
        return self._run(go, timeout=120)

    def get_user_info(self, target):
        """Public profile fields only for one exact user.

        Deliberately excludes phone, access_hash, contact/mutual-contact,
        blocked/settings/session and every non-public field, even when
        Telegram returns them to the stored account.
        """
        async def go(client):
            from telethon.tl.functions.users import GetFullUserRequest
            entity, peer_id = await self._entity(client, target)
            if not hasattr(entity, "first_name") or hasattr(entity, "title"):
                raise BrokerClientError("target_not_user")
            full = await client(GetFullUserRequest(
                id=await client.get_input_entity(entity)))
            full_user = getattr(full, "full_user", None)
            users = getattr(full, "users", None) or []
            user = next((item for item in users
                         if getattr(item, "id", None) == getattr(entity, "id", None)), entity)
            identity = self._user_identity(user)
            username = identity["username"]
            usernames = []
            for entry in getattr(user, "usernames", None) or []:
                name = getattr(entry, "username", None)
                if isinstance(name, str) and name not in usernames:
                    usernames.append(name)
            status_obj = getattr(user, "status", None)
            status_name = type(status_obj).__name__.lower() if status_obj else ""
            status = ("online" if "online" in status_name else
                      "offline" if "offline" in status_name else
                      "recently" if "recently" in status_name else
                      "last_week" if "lastweek" in status_name else
                      "last_month" if "lastmonth" in status_name else None)
            was_online = getattr(status_obj, "was_online", None)
            item = {
                "id": identity["id"],
                "first_name": str(getattr(user, "first_name", "") or "")[:200],
                "last_name": str(getattr(user, "last_name", "") or "")[:200],
                "name": identity["name"],
                "username": username,
                "username_display": f"@{username}" if username else None,
                "usernames": usernames,
                "bio": str(getattr(full_user, "about", "") or "")[:1000],
                "is_bot": bool(getattr(user, "bot", False)),
                "premium": bool(getattr(user, "premium", False)),
                "verified": bool(getattr(user, "verified", False)),
                "scam": bool(getattr(user, "scam", False)),
                "fake": bool(getattr(user, "fake", False)),
                "restricted": bool(getattr(user, "restricted", False)),
                "has_profile_photo": bool(getattr(user, "photo", None)),
                "status": status,
                "last_seen": was_online.isoformat() if hasattr(was_online, "isoformat") else None,
                "common_chats_count": getattr(full_user, "common_chats_count", None),
                "personal_channel_id": getattr(full_user, "personal_channel_id", None),
            }
            return {"items": [item], **self._resolved_identity(user, peer_id)}
        return self._run(go)

    def random_group_member(self, dialog_limit, member_limit):
        """Bounded sampling only: recent dialogs, then a capped member
        page from one randomly chosen group (at most five group tries).
        No dialog/member full scan and no profile fan-out."""
        async def go(client):
            import asyncio as _asyncio
            import random as _random
            from telethon import utils
            groups = []
            async for dialog in client.iter_dialogs(limit=dialog_limit):
                if dialog.is_group:
                    groups.append(dialog)
            if not groups:
                raise BrokerClientError("no_group_in_sample")
            rng = _random.SystemRandom()
            rng.shuffle(groups)
            me = await client.get_me()
            my_id = getattr(me, "id", None)
            scanned_members = 0
            for dialog in groups[:5]:
                await _asyncio.sleep(0.5)  # pace participant fan-out
                members = []
                async for user in client.iter_participants(
                        dialog.entity, limit=member_limit):
                    scanned_members += 1
                    if getattr(user, "id", None) == my_id or getattr(user, "bot", False):
                        continue
                    members.append(user)
                if not members:
                    continue
                user = rng.choice(members)
                identity = self._user_identity(user)
                group_username = getattr(dialog.entity, "username", None)
                if not isinstance(group_username, str) or not group_username:
                    group_username = None
                item = {
                    "id": identity["id"], "name": identity["name"],
                    "username": identity["username"],
                    "username_display": (f"@{identity['username']}"
                                         if identity["username"] else None),
                    "is_bot": bool(getattr(user, "bot", False)),
                    "premium": bool(getattr(user, "premium", False)),
                    "verified": bool(getattr(user, "verified", False)),
                    "group_peer_id": utils.get_peer_id(dialog.entity),
                    "group_title": str(dialog.name or "")[:200],
                    "group_username": group_username,
                    "group_username_display": (f"@{group_username}"
                                               if group_username else None),
                }
                return {"items": [item], "scanned_count": scanned_members,
                        "scan_truncated": len(groups) > 5 or scanned_members >= member_limit}
            raise BrokerClientError("no_member_in_sample")
        return self._run(go)

    def create_public_group(self, group_title, username_candidates):
        """Create one supergroup and try only approved usernames.

        Availability is decided by Telegram at assignment time.  At most
        five exact candidates from the approval card are attempted, in
        order; no unapproved username is generated after approval.  If
        every candidate is occupied/invalid, the created group and its
        invite link are still returned so the owner is not left with an
        invisible orphan group.
        """
        async def go(client):
            import asyncio as _asyncio
            from telethon import utils
            from telethon.tl.functions.channels import (
                CreateChannelRequest, UpdateUsernameRequest)
            from telethon.tl.functions.messages import ExportChatInviteRequest
            updates = await client(CreateChannelRequest(
                title=group_title, about="", megagroup=True))
            chats = list(getattr(updates, "chats", None) or [])
            channel = next((chat for chat in chats
                            if getattr(chat, "megagroup", False)
                            or getattr(chat, "title", None) == group_title),
                           chats[0] if chats else None)
            if channel is None:
                raise BrokerClientError("group_create_failed")
            input_channel = await client.get_input_entity(channel)
            username = None
            username_error = None
            attempts = 0
            for candidate in username_candidates[:MAX_USERNAME_ATTEMPTS]:
                if attempts:
                    await _asyncio.sleep(0.5)
                attempts += 1
                try:
                    await client(UpdateUsernameRequest(
                        channel=input_channel, username=candidate))
                    username = candidate
                    username_error = None
                    break
                except Exception as exc:
                    name = type(exc).__name__
                    if "Flood" in name or "PeerFlood" in name:
                        raise
                    if any(part in name for part in (
                            "UsernameOccupied", "UsernameInvalid",
                            "UsernamePurchaseAvailable")):
                        username_error = re.sub(
                            r"(?<!^)(?=[A-Z])", "_", name).lower()[:40]
                        continue
                    raise
            invite_link = None
            try:
                invite = await client(ExportChatInviteRequest(
                    peer=input_channel))
                link = getattr(invite, "link", None)
                if isinstance(link, str) and link.startswith("https://t.me/"):
                    invite_link = link
            except Exception as exc:
                if "Flood" in type(exc).__name__:
                    raise
                invite_link = None
            peer_id = utils.get_peer_id(channel)
            item = {
                "id": peer_id,
                "peer_id": peer_id,
                "group_title": str(getattr(channel, "title", None)
                                   or group_title)[:200],
                "username": username,
                "username_display": f"@{username}" if username else None,
                "group_username": username,
                "group_username_display": f"@{username}" if username else None,
                "is_public": bool(username),
                "public_link": f"https://t.me/{username}" if username else None,
                "invite_link": invite_link,
                "username_attempts": attempts,
                "username_error": username_error,
            }
            return {"items": [item], "resolved_peer_id": peer_id,
                    "resolved_username": username,
                    "resolved_title": item["group_title"]}
        return self._run(go, timeout=60)

    def expanded_action(self, action, grant, payload):
        """Registry-driven exact operations (no arbitrary MTProto).

        Each registry entry is one allowlisted action with one exact
        target/scope already validated and approval-bound by Broker.
        Shared helpers resolve entities, pace username attempts, and
        shape bounded public result items; handlers never receive a
        caller-chosen method name or bulk list.
        """
        async def go(client):
            import asyncio as _asyncio
            from datetime import datetime, timedelta, timezone
            from telethon import utils
            from telethon.tl import functions, types

            async def entity(target):
                if not target:
                    return None, None
                return await self._entity(client, target)

            async def input_entity(target):
                ent, peer_id = await entity(target)
                return ent, peer_id, await client.get_input_entity(ent)

            def chat_item(ent, peer_id=None, **extra):
                username = getattr(ent, "username", None)
                if not isinstance(username, str) or not username:
                    username = None
                item = {
                    "id": peer_id if peer_id is not None else utils.get_peer_id(ent),
                    "peer_id": peer_id if peer_id is not None else utils.get_peer_id(ent),
                    "group_title": str(getattr(ent, "title", "") or "")[:200],
                    "title": str(getattr(ent, "title", "") or "")[:200],
                    "username": username,
                    "username_display": f"@{username}" if username else None,
                    "group_username": username,
                    "group_username_display": f"@{username}" if username else None,
                    "is_public": bool(username),
                    "public_link": f"https://t.me/{username}" if username else None,
                    "participants_count": getattr(ent, "participants_count", None),
                    "forum": bool(getattr(ent, "forum", False)),
                    "signatures": bool(getattr(ent, "signatures", False)),
                    "join_to_send": bool(getattr(ent, "join_to_send", False)),
                    "no_forwards": bool(getattr(ent, "noforwards", False)),
                }
                item.update(extra)
                return item

            def user_item(user, **extra):
                identity = self._user_identity(user)
                item = {"id": identity["id"], "name": identity["name"],
                        "username": identity["username"],
                        "username_display": (f"@{identity['username']}"
                                             if identity["username"] else None),
                        "is_bot": bool(getattr(user, "bot", False)),
                        "premium": bool(getattr(user, "premium", False)),
                        "verified": bool(getattr(user, "verified", False))}
                item.update(extra)
                return item

            async def invite_link(inp):
                try:
                    invite = await client(functions.messages.ExportChatInviteRequest(peer=inp))
                    link = getattr(invite, "link", None)
                    return link if isinstance(link, str) and link.startswith("https://t.me/") else None
                except Exception as exc:
                    if "Flood" in type(exc).__name__:
                        raise
                    return None

            async def try_usernames(inp, candidates):
                username = None; error = None; attempts = 0
                for candidate in candidates or []:
                    if attempts:
                        await _asyncio.sleep(0.5)
                    attempts += 1
                    try:
                        await client(functions.channels.UpdateUsernameRequest(
                            channel=inp, username=candidate))
                        return candidate, attempts, None
                    except Exception as exc:
                        name = type(exc).__name__
                        if "Flood" in name or "PeerFlood" in name:
                            raise
                        if any(x in name for x in ("UsernameOccupied",
                                                   "UsernameInvalid",
                                                   "UsernamePurchaseAvailable")):
                            error = re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()[:40]
                            continue
                        raise
                return username, attempts, error

            async def create_chat(broadcast, megagroup):
                updates = await client(functions.channels.CreateChannelRequest(
                    title=grant["group_title"], about=grant.get("about") or "",
                    broadcast=broadcast, megagroup=megagroup))
                chats = list(getattr(updates, "chats", None) or [])
                channel = next((c for c in chats
                                if getattr(c, "title", None) == grant["group_title"]),
                               chats[0] if chats else None)
                if channel is None:
                    raise BrokerClientError("group_create_failed")
                inp = await client.get_input_entity(channel)
                username, attempts, error = await try_usernames(
                    inp, grant.get("username_candidates") or [])
                item = chat_item(channel, username=username,
                                 username_display=f"@{username}" if username else None,
                                 group_username=username,
                                 group_username_display=f"@{username}" if username else None,
                                 is_public=bool(username),
                                 public_link=f"https://t.me/{username}" if username else None,
                                 invite_link=await invite_link(inp),
                                 username_attempts=attempts,
                                 username_error=error)
                return {"items": [item], "resolved_peer_id": item["peer_id"],
                        "resolved_username": username,
                        "resolved_title": item["group_title"]}

            target = grant.get("target")
            ent = peer_id = inp = None
            if target:
                ent, peer_id, inp = await input_entity(target)
            user_ent = user_peer_id = user_inp = None
            if grant.get("user_target"):
                user_ent, user_peer_id, user_inp = await input_entity(grant["user_target"])
            limit = grant.get("limit") or 20
            message_id = grant.get("message_id")

            async def get_chat_info():
                item = chat_item(ent, peer_id)
                try:
                    if getattr(ent, "megagroup", False) or getattr(ent, "broadcast", False):
                        full = await client(functions.channels.GetFullChannelRequest(channel=inp))
                        fc = getattr(full, "full_chat", None)
                        item.update({
                            "about": str(getattr(fc, "about", "") or "")[:1000],
                            "participants_count": getattr(fc, "participants_count", None),
                            "admins_count": getattr(fc, "admins_count", None),
                            "online_count": getattr(fc, "online_count", None),
                            "slow_mode_seconds": getattr(fc, "slowmode_seconds", None),
                            "pinned_count": getattr(getattr(fc, "pinned_msg_id", None), "real", None),
                        })
                    elif hasattr(ent, "first_name"):
                        item.update({
                            "is_bot": bool(getattr(ent, "bot", False)),
                            "premium": bool(getattr(ent, "premium", False)),
                            "verified": bool(getattr(ent, "verified", False)),
                        })
                except Exception as exc:
                    if "Flood" in type(exc).__name__:
                        raise
                return {"items": [item], "resolved_peer_id": peer_id,
                        "resolved_username": item["username"],
                        "resolved_title": item["group_title"]}

            async def list_members():
                filt = None
                if grant.get("member_filter") == "admins":
                    filt = types.ChannelParticipantsAdmins()
                elif grant.get("member_filter") == "banned":
                    filt = types.ChannelParticipantsBanned(q="")
                items = []
                async for user in client.iter_participants(
                        ent, limit=limit, search=grant.get("query") or "",
                        filter=filt):
                    participant = getattr(user, "participant", None)
                    role = type(participant).__name__.lower() if participant else ""
                    items.append(user_item(
                        user,
                        member_role=("creator" if "creator" in role else
                                     "admin" if "admin" in role else
                                     "banned" if "banned" in role else "member"),
                        is_admin="admin" in role or "creator" in role,
                        is_creator="creator" in role,
                        is_banned="banned" in role))
                return {"items": items, "resolved_peer_id": peer_id}

            async def get_member_info():
                result = await client(functions.channels.GetParticipantRequest(
                    channel=inp, participant=user_inp))
                participant = getattr(result, "participant", None)
                role = type(participant).__name__.lower() if participant else ""
                return {"items": [user_item(
                    user_ent,
                    member_role=("creator" if "creator" in role else
                                 "admin" if "admin" in role else
                                 "banned" if "banned" in role else "member"),
                    is_admin="admin" in role or "creator" in role,
                    is_creator="creator" in role,
                    is_banned="banned" in role,
                    is_restricted="restricted" in role)],
                    "resolved_peer_id": peer_id}

            async def list_contacts():
                result = await client(functions.contacts.SearchRequest(
                    q=grant["query"], limit=limit))
                items = [user_item(u) for u in (getattr(result, "users", None) or [])[:limit]]
                return {"items": items}

            async def search_public():
                result = await client(functions.contacts.SearchRequest(
                    q=grant["query"], limit=limit))
                items = []
                for chat in (getattr(result, "chats", None) or [])[:limit]:
                    items.append(chat_item(chat))
                for user in (getattr(result, "users", None) or [])[:max(0, limit-len(items))]:
                    items.append(user_item(user))
                return {"items": items[:limit]}

            async def list_folders():
                result = await client(functions.messages.GetDialogFiltersRequest())
                filters = getattr(result, "filters", result) or []
                items = []
                for entry in list(filters)[:limit]:
                    title = getattr(entry, "title", "")
                    if not isinstance(title, str):
                        title = str(getattr(title, "text", "") or "")
                    peers = (getattr(entry, "include_peers", None) or []) + \
                            (getattr(entry, "pinned_peers", None) or [])
                    items.append({"folder_id": getattr(entry, "id", None),
                                  "folder_title": title[:200],
                                  "title": title[:200],
                                  "chat_count": len(peers)})
                return {"items": items}

            async def poll_item():
                msg = await client.get_messages(ent, ids=message_id)
                poll = getattr(getattr(msg, "media", None), "poll", None)
                results = getattr(getattr(msg, "media", None), "results", None)
                if poll is None:
                    raise BrokerClientError("poll_not_found")
                question = getattr(poll, "question", "")
                if not isinstance(question, str):
                    question = str(getattr(question, "text", "") or "")
                options = []
                for answer in getattr(poll, "answers", None) or []:
                    text = getattr(answer, "text", "")
                    options.append(text if isinstance(text, str)
                                   else str(getattr(text, "text", "") or ""))
                votes = [getattr(x, "voters", None)
                         for x in (getattr(results, "results", None) or [])]
                return {"items": [{"id": message_id, "question": question[:255],
                                   "options": options, "votes": votes,
                                   "total_voters": getattr(results, "total_voters", None),
                                   "closed": bool(getattr(poll, "closed", False))}],
                        "resolved_peer_id": peer_id}

            async def list_pinned():
                items = []
                async for msg in client.iter_messages(
                        ent, limit=limit,
                        filter=types.InputMessagesFilterPinned()):
                    items.append(self._message_dict(msg))
                return {"items": items, "resolved_peer_id": peer_id}

            async def get_message_link():
                result = await client(functions.channels.ExportMessageLinkRequest(
                    channel=inp, id=message_id, grouped=False))
                return {"items": [{"id": message_id,
                                   "link": getattr(result, "link", None),
                                   "public_link": getattr(result, "link", None)}],
                        "resolved_peer_id": peer_id}

            async def list_scheduled():
                result = await client(functions.messages.GetScheduledHistoryRequest(
                    peer=inp, hash=0))
                items = [self._message_dict(m) for m in
                         (getattr(result, "messages", None) or [])[:limit]]
                return {"items": items, "resolved_peer_id": peer_id}

            async def get_common():
                result = await client(functions.messages.GetCommonChatsRequest(
                    user_id=user_inp, max_id=0, limit=limit))
                items = [chat_item(c) for c in
                         (getattr(result, "chats", None) or [])[:limit]]
                return {"items": items}

            async def list_topics():
                result = await client(functions.messages.GetForumTopicsRequest(
                    peer=inp, offset_date=None, offset_id=0, offset_topic=0,
                    limit=limit))
                items = []
                for topic in (getattr(result, "topics", None) or [])[:limit]:
                    items.append({"topic_id": getattr(topic, "id", None),
                                  "id": getattr(topic, "id", None),
                                  "topic_title": str(getattr(topic, "title", "") or "")[:200],
                                  "title": str(getattr(topic, "title", "") or "")[:200],
                                  "closed": bool(getattr(topic, "closed", False)),
                                  "pinned_count": getattr(topic, "unread_count", None)})
                return {"items": items, "resolved_peer_id": peer_id}

            async def get_invite():
                link = await invite_link(inp)
                return {"items": [chat_item(ent, peer_id, invite_link=link)],
                        "resolved_peer_id": peer_id}

            def done(item=None, resolved=None):
                return {"items": [item or chat_item(ent, peer_id)],
                        "resolved_peer_id": resolved if resolved is not None else peer_id,
                        "resolved_username": getattr(ent, "username", None),
                        "resolved_title": getattr(ent, "title", None)}

            async def edit_title():
                if getattr(ent, "megagroup", False) or getattr(ent, "broadcast", False):
                    await client(functions.channels.EditTitleRequest(
                        channel=inp, title=grant["group_title"]))
                else:
                    await client(functions.messages.EditChatTitleRequest(
                        chat_id=abs(peer_id), title=grant["group_title"]))
                return done(chat_item(ent, peer_id, group_title=grant["group_title"],
                                      title=grant["group_title"]))

            async def edit_about():
                await client(functions.messages.EditChatAboutRequest(
                    peer=inp, about=grant.get("about") or ""))
                return done(chat_item(ent, peer_id, about=grant.get("about") or ""))

            async def edit_username():
                username, attempts, error = await try_usernames(
                    inp, grant["username_candidates"])
                return done(chat_item(
                    ent, peer_id, username=username,
                    username_display=f"@{username}" if username else None,
                    group_username=username,
                    group_username_display=f"@{username}" if username else None,
                    is_public=bool(username),
                    public_link=f"https://t.me/{username}" if username else None,
                    username_attempts=attempts, username_error=error))

            async def delete_chat():
                current = str(getattr(ent, "title", "") or "")
                if current != grant["confirm_title"]:
                    raise BrokerClientError("confirm_title_mismatch")
                if getattr(ent, "megagroup", False) or getattr(ent, "broadcast", False):
                    await client(functions.channels.DeleteChannelRequest(channel=inp))
                else:
                    await client(functions.messages.DeleteChatRequest(chat_id=abs(peer_id)))
                return done()

            async def join_chat():
                if grant.get("invite_hash"):
                    updates = await client(functions.messages.ImportChatInviteRequest(
                        hash=grant["invite_hash"]))
                    chats = list(getattr(updates, "chats", None) or [])
                    if not chats:
                        return {"items": [{"title": "", "group_title": ""}]}
                    channel = chats[0]
                    return {"items": [chat_item(channel)],
                            "resolved_peer_id": utils.get_peer_id(channel),
                            "resolved_username": getattr(channel, "username", None),
                            "resolved_title": getattr(channel, "title", None)}
                await client(functions.channels.JoinChannelRequest(channel=inp))
                return done()

            async def leave_chat():
                await client(functions.channels.LeaveChannelRequest(channel=inp))
                return done()

            async def invite_user():
                if getattr(ent, "megagroup", False) or getattr(ent, "broadcast", False):
                    await client(functions.channels.InviteToChannelRequest(
                        channel=inp, users=[user_inp]))
                else:
                    await client(functions.messages.AddChatUserRequest(
                        chat_id=abs(peer_id), user_id=user_inp, fwd_limit=0))
                return {"items": [user_item(user_ent)], "resolved_peer_id": peer_id}

            async def member_write(kind):
                if kind == "remove":
                    await client.kick_participant(ent, user_ent)
                elif kind == "ban":
                    await client.edit_permissions(ent, user_ent, view_messages=False)
                elif kind == "unban":
                    await client.edit_permissions(ent, user_ent, view_messages=True)
                elif kind == "restrict":
                    until = datetime.now(timezone.utc) + timedelta(
                        seconds=grant["duration_seconds"])
                    await client.edit_permissions(
                        ent, user_ent, until_date=until, send_messages=False)
                elif kind == "promote":
                    await client.edit_admin(
                        ent, user_ent, change_info=True, post_messages=True,
                        edit_messages=True, delete_messages=True, ban_users=True,
                        invite_users=True, pin_messages=True, manage_call=True,
                        is_admin=True)
                elif kind == "demote":
                    await client.edit_admin(ent, user_ent, is_admin=False)
                return {"items": [user_item(user_ent)], "resolved_peer_id": peer_id}

            async def forward_copy(drop_author):
                source, source_peer, _source_inp = await input_entity(grant["source_target"])
                dest, dest_peer, _dest_inp = await input_entity(grant["destination_target"])
                sent = await client.forward_messages(
                    dest, message_id, from_peer=source, drop_author=drop_author)
                sent_id = getattr(sent[0] if isinstance(sent, (list, tuple)) else sent,
                                  "id", None)
                return {"items": [{"id": sent_id, "message_id": sent_id,
                                   "peer_id": dest_peer}],
                        "message_id": sent_id, "resolved_peer_id": dest_peer}

            async def send_poll():
                poll = types.Poll(
                    id=0,
                    question=types.TextWithEntities(
                        text=grant["poll_question"], entities=[]),
                    answers=[types.PollAnswer(
                        text=types.TextWithEntities(text=x, entities=[]),
                        option=bytes([i]))
                        for i, x in enumerate(grant["poll_options"])],
                    public_voters=not grant["poll_anonymous"],
                    multiple_choice=grant["poll_multiple"])
                media = types.InputMediaPoll(poll=poll)
                sent = await client.send_message(ent, file=media)
                return {"items": [{"id": sent.id, "message_id": sent.id,
                                   "question": grant["poll_question"],
                                   "options": grant["poll_options"]}],
                        "message_id": sent.id, "resolved_peer_id": peer_id}

            async def vote_poll():
                await client(functions.messages.SendVoteRequest(
                    peer=inp, msg_id=message_id,
                    options=[bytes([i]) for i in grant["option_indices"]]))
                return await poll_item()

            async def archive(archived):
                await client(functions.folders.EditPeerFoldersRequest(
                    folder_peers=[types.InputFolderPeer(
                        peer=inp, folder_id=1 if archived else 0)]))
                return done(chat_item(ent, peer_id, archived=archived))

            async def mute(muted):
                until = int((datetime.now(timezone.utc) + timedelta(
                    seconds=grant["duration_seconds"] if muted else 0)).timestamp())
                await client(functions.account.UpdateNotifySettingsRequest(
                    peer=types.InputNotifyPeer(peer=inp),
                    settings=types.InputPeerNotifySettings(
                        mute_until=until if muted else 0)))
                return done(chat_item(ent, peer_id, muted=muted))

            async def simple(request):
                await client(request)
                return done()

            async def topic_write(kind):
                if kind == "create":
                    result = await client(functions.messages.CreateForumTopicRequest(
                        peer=inp, title=grant["group_title"]))
                    topic_id = None
                    for update in getattr(result, "updates", None) or []:
                        topic_id = getattr(update, "id", topic_id)
                    return {"items": [{"topic_id": topic_id, "id": topic_id,
                                       "topic_title": grant["group_title"],
                                       "title": grant["group_title"]}],
                            "resolved_peer_id": peer_id}
                await client(functions.messages.EditForumTopicRequest(
                    peer=inp, topic_id=grant["topic_id"],
                    title=grant.get("group_title") if kind == "edit" else None,
                    closed=(True if kind == "close" else
                            False if kind == "reopen" else None)))
                return {"items": [{"topic_id": grant["topic_id"],
                                   "id": grant["topic_id"],
                                   "topic_title": grant.get("group_title") or "",
                                   "closed": kind == "close"}],
                        "resolved_peer_id": peer_id}

            async def contact_write(kind):
                if kind == "block":
                    await client(functions.contacts.BlockRequest(id=user_inp))
                elif kind == "unblock":
                    await client(functions.contacts.UnblockRequest(id=user_inp))
                elif kind == "add":
                    name = self._user_identity(user_ent)["name"].split(" ", 1)
                    await client(functions.contacts.AddContactRequest(
                        id=user_inp, first_name=name[0] if name else "User",
                        last_name=name[1] if len(name) > 1 else "", phone="",
                        add_phone_privacy_exception=False))
                elif kind == "delete":
                    await client(functions.contacts.DeleteContactsRequest(id=[user_inp]))
                return {"items": [user_item(user_ent)]}

            async def story_write(kind):
                if kind == "delete":
                    await client(functions.stories.DeleteStoriesRequest(
                        peer=inp, id=[grant["story_id"]]))
                else:
                    await client(functions.stories.TogglePinnedRequest(
                        peer=inp, id=[grant["story_id"]],
                        pinned=kind == "pin"))
                return {"items": [{"id": grant["story_id"],
                                   "pinned": kind == "pin"}],
                        "resolved_peer_id": peer_id}

            async def edit_profile():
                await client(functions.account.UpdateProfileRequest(
                    first_name=grant.get("first_name"),
                    last_name=grant.get("last_name"),
                    about=grant.get("bio")))
                me = await client.get_me()
                return {"items": [user_item(me, bio=grant.get("bio") or "")]}

            async def schedule():
                when = datetime.fromisoformat(
                    grant["schedule_at"].replace("Z", "+00:00"))
                sent = await client.send_message(
                    ent, payload.get("text") or "", schedule=when)
                return {"items": [{"id": sent.id, "message_id": sent.id}],
                        "message_id": sent.id, "resolved_peer_id": peer_id}

            # Capability registry: action -> one exact handler.  Adding a
            # capability means one registry entry plus its schema/limits;
            # validation, pacing, approval and delivery stay shared.
            registry = {
                "get_chat_info": get_chat_info,
                "list_members": list_members,
                "get_member_info": get_member_info,
                "list_contacts": list_contacts,
                "search_public": search_public,
                "list_folders": list_folders,
                "get_poll_results": poll_item,
                "list_pinned_messages": list_pinned,
                "get_message_link": get_message_link,
                "list_scheduled_messages": list_scheduled,
                "get_common_chats": get_common,
                "list_forum_topics": list_topics,
                "get_invite_link": get_invite,
                "create_channel": lambda: create_chat(True, False),
                "create_private_group": lambda: create_chat(False, True),
                "edit_chat_title": edit_title,
                "edit_chat_about": edit_about,
                "edit_chat_username": edit_username,
                "delete_chat": delete_chat,
                "join_chat": join_chat,
                "leave_chat": leave_chat,
                "invite_user": invite_user,
                "remove_member": lambda: member_write("remove"),
                "ban_member": lambda: member_write("ban"),
                "unban_member": lambda: member_write("unban"),
                "restrict_member": lambda: member_write("restrict"),
                "promote_admin": lambda: member_write("promote"),
                "demote_admin": lambda: member_write("demote"),
                "pin_message": lambda: simple(functions.messages.UpdatePinnedMessageRequest(peer=inp, id=message_id, silent=True)),
                "unpin_message": lambda: simple(functions.messages.UpdatePinnedMessageRequest(peer=inp, id=message_id, unpin=True)),
                "unpin_all_messages": lambda: simple(functions.messages.UnpinAllMessagesRequest(peer=inp)),
                "forward_message": lambda: forward_copy(False),
                "copy_message": lambda: forward_copy(True),
                "send_poll": send_poll,
                "vote_poll": vote_poll,
                "archive_chat": lambda: archive(True),
                "unarchive_chat": lambda: archive(False),
                "mute_chat": lambda: mute(True),
                "unmute_chat": lambda: mute(False),
                "mark_read": lambda: simple(functions.messages.ReadHistoryRequest(peer=inp, max_id=0)),
                "mark_unread": lambda: simple(functions.messages.MarkDialogUnreadRequest(peer=types.InputDialogPeer(peer=inp), unread=True)),
                "pin_dialog": lambda: simple(functions.messages.ToggleDialogPinRequest(peer=types.InputDialogPeer(peer=inp), pinned=True)),
                "unpin_dialog": lambda: simple(functions.messages.ToggleDialogPinRequest(peer=types.InputDialogPeer(peer=inp), pinned=False)),
                "set_slow_mode": lambda: simple(functions.channels.ToggleSlowModeRequest(channel=inp, seconds=grant["duration_seconds"])),
                "toggle_forum": lambda: simple(functions.channels.ToggleForumRequest(channel=inp, enabled=grant["enabled"], tabs=True, sidebar=True)),
                "toggle_signatures": lambda: simple(functions.channels.ToggleSignaturesRequest(channel=inp, signatures_enabled=grant["enabled"])),
                "toggle_join_to_send": lambda: simple(functions.channels.ToggleJoinToSendRequest(channel=inp, enabled=grant["enabled"])),
                "toggle_no_forwards": lambda: simple(functions.messages.ToggleNoForwardsRequest(peer=inp, enabled=grant["enabled"])),
                "create_forum_topic": lambda: topic_write("create"),
                "edit_forum_topic": lambda: topic_write("edit"),
                "close_forum_topic": lambda: topic_write("close"),
                "reopen_forum_topic": lambda: topic_write("reopen"),
                "block_user": lambda: contact_write("block"),
                "unblock_user": lambda: contact_write("unblock"),
                "add_contact": lambda: contact_write("add"),
                "delete_contact": lambda: contact_write("delete"),
                "remove_reaction": lambda: simple(functions.messages.SendReactionRequest(peer=inp, msg_id=message_id, reaction=[])),
                "delete_story": lambda: story_write("delete"),
                "pin_story": lambda: story_write("pin"),
                "unpin_story": lambda: story_write("unpin"),
                "edit_profile": edit_profile,
                "schedule_message": schedule,
                "delete_scheduled_message": lambda: simple(functions.messages.DeleteScheduledMessagesRequest(peer=inp, id=[message_id])),
                "save_draft": lambda: simple(functions.messages.SaveDraftRequest(peer=inp, message=payload.get("text") or "")),
                "clear_draft": lambda: simple(functions.messages.SaveDraftRequest(peer=inp, message="")),
            }
            handler = registry.get(action)
            if handler is None:
                raise BrokerClientError("action_not_allowlisted")
            return await handler()
        return self._run(go, timeout=60)

    async def _download_one_media(self, client, msg, item, media_dir, total):
        media_type = item.get("media_type")
        file_obj = getattr(msg, "file", None)
        size = getattr(file_obj, "size", None)
        if media_type not in ("photo", "sticker", "voice", "audio",
                              "video", "document", "animation", "webpage_photo"):
            if getattr(msg, "media", None) is not None:
                item["media_error"] = "unsupported_media"
            return total
        if not isinstance(size, int) or size <= 0:
            # Photo sizes may not expose msg.file.size in every
            # Telethon version; inspect the concrete nested object.
            nested = getattr(msg, "photo", None) or getattr(msg, "document", None)
            size = getattr(nested, "size", None)
            sizes = getattr(nested, "sizes", None) or []
            if (not isinstance(size, int) or size <= 0) and sizes:
                size = getattr(sizes[-1], "size", None)
        if not isinstance(size, int) or size <= 0:
            item["media_error"] = "unsupported_media"; return total
        if size > MAX_MESSAGE_MEDIA_BYTES or total + size > MAX_MESSAGE_MEDIA_TOTAL_BYTES:
            item["media_error"] = "media_too_large"; return total
        ext = str(getattr(file_obj, "ext", "") or "")
        if not re.match(r"^\.[A-Za-z0-9]{1,8}$", ext): ext = ".bin"
        file_name = f"{msg.id}{ext.lower()}"; path = Path(media_dir) / file_name
        try:
            # download_media(message) only unwraps MessageMediaPhoto/
            # Document.  Web-preview/service photos need the concrete
            # Photo/Document object.
            media_kind = type(getattr(msg, "media", None)).__name__
            target = msg if media_kind in (
                "MessageMediaPhoto", "MessageMediaDocument") else (
                getattr(msg, "photo", None) or getattr(msg, "document", None) or msg)
            await client.download_media(target, file=str(path))
        except Exception:
            if path.is_file(): path.unlink()
            raise
        if path.is_file() and path.stat().st_size > 0:
            item["media_file_name"] = file_name
            return total + path.stat().st_size
        item["media_error"] = "media_download_failed"; return total

    @staticmethod
    def _logical_count(messages):
        seen_groups = set(); count = 0
        for msg in messages:
            grouped = getattr(msg, "grouped_id", None)
            if grouped:
                if grouped in seen_groups: continue
                seen_groups.add(grouped)
            count += 1
        return count

    async def _fetch_history(self, client, entity, limit, min_id=0,
                             include_grouped_media=False):
        """Fetch only enough raw messages for ``limit`` logical posts.

        A grouped album counts as one post, so start with exactly
        ``limit`` raw messages (one for the latest post) and fetch older
        messages only by the remaining logical deficit.  Never use a
        speculative ``limit * 10`` window: that over-fetches ordinary
        chats and makes the local/Telegram rate pattern heavier for no
        benefit.  Album siblings themselves are completed separately by
        ``_expand_grouped`` with a narrow neighbour lookup.
        """
        if not include_grouped_media:
            return [m async for m in client.iter_messages(
                entity, limit=limit, min_id=min_id or 0)]
        messages = []; seen_ids = set(); offset_id = 0
        while self._logical_count(messages) < limit:
            deficit = limit - self._logical_count(messages)
            kwargs = {"limit": deficit, "min_id": min_id or 0}
            if offset_id:
                kwargs["offset_id"] = offset_id
            chunk = [m async for m in client.iter_messages(entity, **kwargs)]
            fresh = [m for m in chunk if m is not None and m.id not in seen_ids]
            if not fresh:
                break
            messages.extend(fresh)
            seen_ids.update(m.id for m in fresh)
            offset_id = min(m.id for m in messages)
            if len(chunk) < deficit:
                break  # history exhausted
        return messages

    async def _expand_grouped(self, client, entity, messages,
                              older_only=False, min_id=0):
        # Caption search hits omit textless album siblings; complete the
        # album by same grouped_id among nearby message ids.  An album
        # has at most 10 items, so only the still-missing neighbour IDs
        # are requested -- not a fixed +/-20 window.  For a contiguous
        # newest-first history window only the group touching the oldest
        # fetched message can be incomplete on the older side.
        by_id = {m.id: m for m in messages}
        if not by_id:
            return []
        oldest_id = min(by_id)
        groups = {}
        for msg in messages:
            grouped = getattr(msg, "grouped_id", None)
            if grouped:
                groups.setdefault(grouped, []).append(msg)
        for grouped, known in groups.items():
            missing = 10 - len(known)
            if missing <= 0:
                continue
            known_ids = {m.id for m in known}
            low, high = min(known_ids), max(known_ids)
            if older_only:
                if low != oldest_id:
                    continue
                candidate_ids = list(range(low - missing, low))
            else:
                candidate_ids = list(range(low - missing, high + missing + 1))
            candidate_ids = [mid for mid in candidate_ids
                             if mid > max(0, min_id or 0)
                             and mid not in by_id]
            if not candidate_ids:
                continue
            nearby = await client.get_messages(entity, ids=candidate_ids)
            if not isinstance(nearby, (list, tuple)): nearby = [nearby]
            for sibling in nearby:
                if sibling is not None and getattr(sibling, "grouped_id", None) == grouped:
                    by_id[sibling.id] = sibling
        return [by_id[k] for k in sorted(by_id)]

    async def _history_items(self, client, entity, messages, include_grouped_media,
                             download_media, media_dir, limit=None,
                             logical_limit=False, older_only=False, min_id=0):
        if include_grouped_media:
            messages = await self._expand_grouped(
                client, entity, messages, older_only=older_only, min_id=min_id)
        if logical_limit and limit:
            # _expand_grouped returns chronological order; logical
            # limiting must select the NEWEST groups first.
            messages = sorted(messages, key=lambda m: m.id, reverse=True)
            # limit counts logical posts: an album is ONE post, however
            # many raw sibling messages it has.  Input is newest-first,
            # so keep the first `limit` groups, then flatten in
            # chronological order.  This is the omission fix: a raw
            # limit could cut an album before its caption sibling.
            groups = []
            by_group = {}
            for msg in messages:
                grouped = getattr(msg, "grouped_id", None)
                if grouped and grouped in by_group:
                    by_group[grouped].append(msg)
                elif grouped:
                    by_group[grouped] = [msg]
                    groups.append(by_group[grouped])
                else:
                    groups.append([msg])
            messages = [msg for group in groups[:limit] for msg in group]
            messages.sort(key=lambda m: m.id)
        # Reply context for exactly the selected messages (bounded).
        reply_targets = {}
        reply_ids = []
        for msg in messages:
            reply_id = self._message_dict(msg).get("reply_to_message_id")
            if reply_id and reply_id not in reply_ids:
                reply_ids.append(reply_id)
        if reply_ids and hasattr(client, "get_messages"):
            try:
                fetched = await client.get_messages(entity, ids=reply_ids[:20])
                if not isinstance(fetched, (list, tuple)):
                    fetched = [fetched]
                for target in fetched:
                    if target is not None:
                        reply_targets[target.id] = target
            except Exception as exc:
                if "Flood" in type(exc).__name__:
                    raise
                reply_targets = {}
        items = []; total = 0
        for msg in messages:
            item = self._message_dict(msg)
            target = reply_targets.get(item.get("reply_to_message_id"))
            if target is not None:
                context = self._message_dict(target)
                item["reply_context"] = {
                    key: context.get(key) for key in
                    ("id", "date", "sender_id", "sender_name", "media_type",
                     "grouped_id")
                }
                item["reply_context"]["text"] = str(
                    context.get("text") or "")[:500]
            if download_media and media_dir is not None:
                try:
                    total = await self._download_one_media(client, msg, item, media_dir, total)
                except Exception as exc:
                    if "Flood" in type(exc).__name__: raise
                    item["media_error"] = "media_download_failed"
            items.append(item)
        return items

    def read_history(self, target, limit, min_id=0, include_grouped_media=False,
                     download_media=False, media_dir=None, message_id=None):
        async def go(client):
            entity, peer_id = await self._entity(client, target)
            if message_id:
                # One exact message (+ its complete album/reply context).
                found = await client.get_messages(entity, ids=message_id)
                messages = [found] if found is not None else []
            else:
                messages = await self._fetch_history(
                    client, entity, limit, min_id=min_id,
                    include_grouped_media=include_grouped_media)
            items = await self._history_items(
                client, entity, messages, include_grouped_media, download_media,
                media_dir, limit=limit,
                logical_limit=include_grouped_media or bool(message_id),
                older_only=not message_id, min_id=min_id)
            return {"items": items, "resolved_peer_id": peer_id}
        return self._run(go)

    def search_history(self, target, query, limit, min_id=0, include_grouped_media=False, download_media=False, media_dir=None):
        async def go(client):
            entity, peer_id = await self._entity(client, target)
            messages = [m async for m in client.iter_messages(entity, search=query, limit=limit, min_id=min_id or 0)]
            items = await self._history_items(
                client, entity, messages, include_grouped_media, download_media,
                media_dir, limit=limit, logical_limit=include_grouped_media)
            return {"items": items, "resolved_peer_id": peer_id}
        return self._run(go)

    def send_message(self, target, text, idempotency_key):
        # Telegram has no client idempotency key; the broker's one-time,
        # no-retry-on-uncertainty rule is what prevents duplicates.
        async def go(client):
            entity, peer_id = await self._entity(client, target)
            msg = await client.send_message(entity, text)
            return {"message_id": msg.id, "resolved_peer_id": peer_id}

        return self._run(go)

    async def _own_message(self, client, target, message_id):
        entity, peer_id = await self._entity(client, target)
        msg = await client.get_messages(entity, ids=message_id)
        if msg is None or not msg.out:
            raise BrokerClientError("not_own_message")
        return entity, peer_id, msg

    def edit_message(self, target, message_id, text):
        async def go(client):
            entity, peer_id, _msg = await self._own_message(client, target, message_id)
            msg = await client.edit_message(entity, message_id, text)
            return {"message_id": msg.id, "resolved_peer_id": peer_id}

        return self._run(go)

    def delete_message(self, target, message_id):
        async def go(client):
            entity, peer_id, _msg = await self._own_message(client, target, message_id)
            await client.delete_messages(entity, [message_id], revoke=True)
            return {"message_id": message_id, "resolved_peer_id": peer_id}

        return self._run(go)

    @staticmethod
    def _resolved_identity(entity, peer_id):
        username = getattr(entity, "username", None)
        title = getattr(entity, "title", None)
        if not title:
            title = " ".join(
                part for part in (getattr(entity, "first_name", None),
                                  getattr(entity, "last_name", None)) if part)
        return {
            "resolved_peer_id": peer_id,
            "resolved_username": username if isinstance(username, str) else None,
            "resolved_title": title if isinstance(title, str) and title else None,
        }

    def download_profile_photo(self, target, output_path):
        # Exactly one current profile photo of the exact peer; the broker
        # chose output_path and enforces the size bound on the result.
        # No arbitrary media/message download surface exists here.
        async def go(client):
            entity, peer_id = await self._entity(client, target)
            path = await client.download_profile_photo(
                entity, file=str(output_path), download_big=True)
            if not path:
                raise BrokerClientError("no_profile_photo")
            return self._resolved_identity(entity, peer_id)

        return self._run(go)

    def set_reaction(self, target, message_id, emoji):
        async def go(client):
            from telethon.tl.functions.messages import SendReactionRequest
            from telethon.tl.types import ReactionEmoji

            entity, peer_id = await self._entity(client, target)
            await client(SendReactionRequest(
                peer=entity, msg_id=message_id,
                reaction=[ReactionEmoji(emoticon=emoji)]))
            return {"message_id": message_id, "emoji": emoji,
                    **self._resolved_identity(entity, peer_id)}

        return self._run(go)

    # -- find_personal_channel_history ------------------------------------
    # Narrow composite read, exactly as approved: one broadcast channel
    # the account administers, exact title variants, bounded scan, last
    # N messages of the matched subscriber's profile personal channel,
    # and only those messages' media (size-bounded by the broker).
    # Search-verified first (candidate channel -> its creator/admin ->
    # profile personal_channel_id + subscriber check) so the common
    # case touches a handful of profiles, never the whole subscriber
    # list; the bounded subscriber scan is only a fallback.
    @staticmethod
    def _normalize_title(text):
        import unicodedata

        text = unicodedata.normalize("NFKC", str(text or "")).casefold()
        for src, dst in (("ي", "ی"), ("ى", "ی"), ("ك", "ک"), ("ة", "ه"),
                         ("ؤ", "و"), ("إ", "ا"), ("أ", "ا"), ("آ", "ا"),
                         ("‌", " "), ("ـ", "")):
            text = text.replace(src, dst)
        text = "".join(
            ch for ch in text
            if not unicodedata.combining(ch)
            and (ch.isalnum() or ch.isspace()))
        return " ".join(text.split())

    @classmethod
    def _title_matches(cls, title, variants):
        normalized = cls._normalize_title(title)
        if not normalized:
            return False
        return any(
            cls._normalize_title(variant)
            and cls._normalize_title(variant) in normalized
            for variant in variants)

    @staticmethod
    def _user_identity(user):
        name = " ".join(
            str(getattr(user, key, "") or "")
            for key in ("first_name", "last_name")).strip()
        username = getattr(user, "username", None)
        return {
            "id": getattr(user, "id", None),
            "name": name[:200],
            "username": username if isinstance(username, str) else None,
        }

    def find_personal_channel_history(self, target, title_variants, limit,
                                      scan_limit, media_dir):
        async def go(client):
            from telethon import utils
            from telethon.errors import FloodWaitError
            from telethon.tl.functions.channels import GetFullChannelRequest, GetParticipantRequest
            from telethon.tl.functions.contacts import SearchRequest
            from telethon.tl.functions.messages import GetMessageReactionsListRequest
            from telethon.tl.functions.users import GetFullUserRequest
            from telethon.tl.types import (
                ChannelParticipantsAdmins, PeerChannel)

            entity, peer_id = await self._entity(client, target)
            if not getattr(entity, "broadcast", None) \
                    or getattr(entity, "megagroup", None):
                raise BrokerClientError("target_not_broadcast_channel")
            if not (getattr(entity, "creator", None)
                    or getattr(entity, "admin_rights", None)):
                # Subscriber lists / participant checks need admin rights
                # on a broadcast channel; refuse rather than guess.
                raise BrokerClientError("not_channel_admin")
            me = await client.get_me()
            my_id = getattr(me, "id", None)

            async def personal_channel_of(user):
                """Profile personal channel, else a matching bio t.me link."""
                import asyncio as _asyncio
                await _asyncio.sleep(1.0)  # pace profile fan-out
                full = await client(GetFullUserRequest(
                    await client.get_input_entity(user)))
                full_user = getattr(full, "full_user", None)
                channel_id = getattr(full_user, "personal_channel_id", None)
                if channel_id:
                    for chat in getattr(full, "chats", None) or []:
                        if getattr(chat, "id", None) == channel_id:
                            return channel_id, chat
                    try:
                        chat = await client.get_entity(PeerChannel(channel_id))
                    except FloodWaitError:
                        raise
                    except Exception:
                        chat = None
                    return channel_id, chat
                about = str(getattr(full_user, "about", "") or "")
                for username in re.findall(
                        r"(?:t\.me|telegram\.me)/([A-Za-z0-9_]{5,64})",
                        about):
                    try:
                        chat = await client.get_entity(username)
                    except FloodWaitError:
                        raise
                    except Exception:
                        continue
                    if getattr(chat, "broadcast", None) and \
                            self._title_matches(
                                getattr(chat, "title", ""), title_variants):
                        return getattr(chat, "id", None), chat
                return None, None

            async def is_subscriber(user):
                try:
                    await client(GetParticipantRequest(
                        channel=entity,
                        participant=await client.get_input_entity(user)))
                    return True
                except FloodWaitError:
                    raise
                except Exception as exc:
                    if type(exc).__name__ in (
                            "UserNotParticipantError",
                            "ChatAdminRequiredError"):
                        return False
                    raise

            match = None  # (user, channel_entity, method, scanned)
            # 1) Search-verified route: minimal profiles touched.
            candidates = []
            seen_candidate_ids = set()
            for variant in title_variants[:3]:
                try:
                    found = await client(SearchRequest(q=variant, limit=20))
                except FloodWaitError:
                    raise
                except Exception:
                    continue
                for chat in getattr(found, "chats", None) or []:
                    if getattr(chat, "id", None) in seen_candidate_ids:
                        continue
                    if not getattr(chat, "broadcast", None) \
                            or getattr(chat, "megagroup", None):
                        continue
                    if not self._title_matches(
                            getattr(chat, "title", ""), title_variants):
                        continue
                    seen_candidate_ids.add(chat.id)
                    candidates.append(chat)
                if len(candidates) >= 5:
                    break
            for candidate in candidates[:5]:
                if match:
                    break
                try:
                    admins = [user async for user in client.iter_participants(
                        candidate, filter=ChannelParticipantsAdmins)]
                except FloodWaitError:
                    raise
                except Exception:
                    continue
                creators = [
                    user for user in admins
                    if "Creator" in type(
                        getattr(user, "participant", None)).__name__]
                for user in (creators or admins)[:3]:
                    if getattr(user, "bot", None) \
                            or getattr(user, "id", None) == my_id:
                        continue
                    channel_id, _chat = await personal_channel_of(user)
                    if channel_id != candidate.id:
                        continue
                    if not await is_subscriber(user):
                        continue
                    match = (user, candidate, "search_verified", 0)
                    break
            # 2) Narrow visible sources inside the exact channel:
            # admins, recent authors/forward origins, reactors, and
            # linked-discussion commenters. Profile checks share the
            # same scan_limit budget as the subscriber fallback.
            scanned = 0
            scan_truncated = False
            checked_ids = set()

            async def check_user(user, method):
                nonlocal scanned, match
                uid = getattr(user, "id", None)
                if match or uid in checked_ids or scanned >= scan_limit:
                    return
                if getattr(user, "bot", None) or getattr(user, "deleted", None) \
                        or uid == my_id:
                    return
                checked_ids.add(uid)
                scanned += 1
                channel_id, chat = await personal_channel_of(user)
                if channel_id and chat is not None and \
                        getattr(chat, "broadcast", None) and \
                        self._title_matches(
                            getattr(chat, "title", ""), title_variants):
                    match = (user, chat, method, scanned)

            async def check_user_id(uid, method):
                if not uid or uid in checked_ids or match:
                    return
                try:
                    user = await client.get_entity(uid)
                except FloodWaitError:
                    raise
                except Exception:
                    return
                await check_user(user, method)

            if not match:
                try:
                    async for user in client.iter_participants(
                            entity, filter=ChannelParticipantsAdmins):
                        await check_user(user, "channel_admin")
                        if match:
                            break
                except FloodWaitError:
                    raise
                except Exception:
                    pass
            recent_messages = []
            if not match:
                try:
                    async for msg in client.iter_messages(entity, limit=30):
                        recent_messages.append(msg)
                        await check_user_id(
                            getattr(msg, "sender_id", None), "recent_author")
                        fwd = getattr(msg, "fwd_from", None)
                        await check_user_id(
                            getattr(fwd, "from_id", None)
                            and getattr(fwd.from_id, "user_id", None),
                            "forward_origin")
                        if match:
                            break
                except FloodWaitError:
                    raise
                except Exception:
                    pass
            if not match:
                for msg in recent_messages[:10]:
                    try:
                        reactions = await client(GetMessageReactionsListRequest(
                            peer=entity, id=msg.id, limit=100))
                    except FloodWaitError:
                        raise
                    except Exception:
                        continue
                    for user in getattr(reactions, "users", None) or []:
                        await check_user(user, "reactor")
                        if match:
                            break
                    if match:
                        break
            if not match:
                try:
                    full_channel = await client(GetFullChannelRequest(entity))
                    linked_id = getattr(
                        getattr(full_channel, "full_chat", None),
                        "linked_chat_id", None)
                    if linked_id:
                        discussion = await client.get_entity(
                            PeerChannel(linked_id))
                        async for msg in client.iter_messages(
                                discussion, limit=100):
                            await check_user_id(
                                getattr(msg, "sender_id", None),
                                "discussion_commenter")
                            if match:
                                break
                except FloodWaitError:
                    raise
                except Exception:
                    pass
            # 3) Bounded subscriber-profile scan fallback.
            if not match:
                async for user in client.iter_participants(
                        entity, limit=scan_limit):
                    await check_user(user, "subscriber_scan")
                    if match:
                        break
                else:
                    total = getattr(entity, "participants_count", None)
                    scan_truncated = bool(
                        isinstance(total, int) and total > scan_limit)
            base = self._resolved_identity(entity, peer_id)
            if not match:
                return {**base, "items": [],
                        "personal_channel_match": None,
                        "scanned_count": scanned,
                        "scan_truncated": scan_truncated}
            user, channel, method, scanned_count = match
            # Album-complete without speculative over-fetch: fetch the
            # logical limit adaptively, then complete only the boundary
            # album's missing neighbours.
            raw_messages = await self._fetch_history(
                client, channel, limit, include_grouped_media=True)
            items = await self._history_items(
                client, channel, raw_messages, True, True, media_dir,
                limit=limit, logical_limit=True, older_only=True)
            username = getattr(channel, "username", None)
            return {
                **base,
                "items": items,
                "scanned_count": scanned_count,
                "scan_truncated": False,
                "personal_channel_match": {
                    "user": self._user_identity(user),
                    "channel": {
                        "peer_id": utils.get_peer_id(channel),
                        "title": str(getattr(channel, "title", "") or "")[:200],
                        "username": username
                        if isinstance(username, str) else None,
                        "noforwards": bool(
                            getattr(channel, "noforwards", None)),
                    },
                    "match_method": method,
                    "scanned_count": scanned_count,
                },
            }

        return self._run(go)

    def logout(self):
        async def go(client):
            await client.log_out()
            return {"ok": True}

        return self._run(go)


def _default_client_factory(session_path, credentials):
    if not _module_available("telethon"):
        raise MissingDependencyError(
            "Telethon is not installed, so the user account cannot be used.",
            "Install telethon in the bridge environment, then retry.",
        )
    return _TelethonSyncClient(session_path, credentials["api_id"], credentials["api_hash"])


# --------------------------------------------------------------------------
# Broker
# --------------------------------------------------------------------------
class Broker:
    """Policy/state intermediary.  ``client_factory(session_path, credentials)``
    must return a sync client implementing the allowlisted operations in
    ``ALLOWED_ACTIONS`` (core reads/writes, stories, profile/group helpers,
    find_personal_channel_history, and ``expanded_action`` for the expanded
    registry) plus ``logout``.  ``clock`` returns epoch seconds (injectable
    for tests)."""

    def __init__(self, root, client_factory=None, clock=None):
        self.root = Path(root)
        self._client_factory = client_factory or _default_client_factory
        self._clock = clock or time.time
        self._lock = threading.RLock()
        self._lock_depth = 0
        self._lock_fh = None
        self.root.mkdir(parents=True, exist_ok=True)
        _chmod(self.root, 0o700)
        self._state_path = self.root / "state.json"
        self._vault_plain_path = self.root / "vault.json"
        self._vault_enc_path = self.root / "vault.enc"
        self._key_path = self.root / "vault.key"
        self._session_base = self.root / "session"

    # -- time -------------------------------------------------------------
    def _now(self, now=None):
        if now is None:
            return float(self._clock())
        if hasattr(now, "timestamp"):
            return float(now.timestamp())
        return float(now)

    # -- locking ----------------------------------------------------------
    def _locked(self):
        return _FileLock(self)

    # -- state ------------------------------------------------------------
    def _empty_state(self):
        return {
            "version": 1,
            "requests": {},
            "grants": {},
            "batches": {},
            "audit": [],
            "limiter": {
                "buckets": {},
                "events": [],
                "flood_until": 0,
                "flood_signals": [],
                "circuit": {"state": "closed", "open_until": 0, "reason_code": None},
                "preventive_until": 0,
                "recovery_until": 0,
                "recovery_level": 0,
                "next_allowed_at": 0,
                "last_signal_at": 0,
                "recovery_probe_available": False,
                "last_alert": None,
            },
        }

    def _load_state(self):
        if not self._state_path.exists():
            return self._empty_state()
        try:
            state = json.loads(self._state_path.read_text(encoding="utf-8"))
        except Exception:
            raise BrokerError(
                "Broker state is unreadable; nothing was executed.",
                "Restore state.json from backup or delete the account and set up again.",
                code="state_corrupt",
            )
        base = self._empty_state()
        for key in base:
            state.setdefault(key, base[key])
        for key, value in base["limiter"].items():
            state["limiter"].setdefault(key, value)
        state["limiter"]["circuit"].setdefault("state", "closed")
        state["limiter"]["circuit"].setdefault("open_until", 0)
        state["limiter"]["circuit"].setdefault("reason_code", None)
        return state

    def _save_state(self, state):
        _atomic_write(self._state_path, _canonical(state).encode("utf-8"))

    def _audit(self, state, now, event, *, action=None, request_id=None, grant_id=None,
               requester_role=None, requester_id=None, actor_role=None, actor_id=None,
               count=None, code=None, owner_alert=False):
        state["audit"].append(
            {
                "ts": now,
                "event": event,
                "action": action,
                "request_id": request_id,
                "grant_id": grant_id,
                "requester_role": requester_role,
                "requester_id": requester_id,
                "actor_role": actor_role,
                "actor_id": actor_id,
                "count": count,
                "code": code,
                "owner_alert": bool(owner_alert),
            }
        )
        del state["audit"][:-_AUDIT_CAP]

    # -- vault ------------------------------------------------------------
    def _vault_exists(self):
        return self._vault_enc_path.exists() or self._vault_plain_path.exists()

    def discard_unauthenticated_session(self):
        """Remove a stale pre-login session before a fresh setup.

        A failed direct connection can leave a Telethon session row with
        an empty auth key pinned to a DC.  Reusing it makes every retry
        inherit that broken state.  A configured account's session is
        never touched here.
        """
        if self._vault_exists():
            return False
        removed = False
        for path in self.root.glob("session*"):
            try:
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path)
                else:
                    path.unlink()
                removed = True
            except OSError:
                pass
        return removed

    def _load_vault(self):
        """Return vault dict, or None if absent.  Raises if encrypted but
        cryptography is missing (locked, never silently discarded)."""
        if self._vault_enc_path.exists():
            fernet_cls = _load_fernet()
            if fernet_cls is None or not self._key_path.exists():
                raise MissingDependencyError(
                    "The vault is encrypted but cryptography/key is unavailable.",
                    "Install cryptography (and keep vault.key), then retry.",
                )
            token = self._vault_enc_path.read_bytes()
            try:
                raw = fernet_cls(self._key_path.read_bytes().strip()).decrypt(token)
            except Exception:
                raise BrokerError(
                    "The vault could not be decrypted; nothing was executed.",
                    "Check vault.key, or delete the account and set up again.",
                    code="vault_locked",
                )
            return json.loads(raw.decode("utf-8"))
        if self._vault_plain_path.exists():
            data = json.loads(self._vault_plain_path.read_text(encoding="utf-8"))
            vault = data.get("vault", {})
            if _load_fernet() is not None:
                self._save_vault(vault)  # migrate plaintext -> encrypted
            return vault
        return None

    def _save_vault(self, vault):
        fernet_cls = _load_fernet()
        if fernet_cls is not None:
            if self._key_path.exists():
                key = self._key_path.read_bytes().strip()
            else:
                key = fernet_cls.generate_key()
                _atomic_write(self._key_path, key)
            token = fernet_cls(key).encrypt(_canonical(vault).encode("utf-8"))
            _atomic_write(self._vault_enc_path, token)
            if self._vault_plain_path.exists():
                self._vault_plain_path.unlink()
        else:
            payload = {
                "_metadata": {"encryption": "none", "plaintext_at_rest": True},
                "vault": vault,
            }
            _atomic_write(self._vault_plain_path, _canonical(payload).encode("utf-8"))

    def _credentials(self):
        vault = self._load_vault()
        if not vault or not vault.get("credentials"):
            return None, vault
        return vault["credentials"], vault

    @staticmethod
    def _fingerprint(credentials):
        return credentials.get("account_fingerprint") if credentials else None

    # -- account management (owner; setup starts in bot, secrets local) --
    def provision_account_locally(self, *, api_id, api_hash, phone, account_id=None,
                                  actor_role, actor_id):
        """Store credentials.  Local owner code / TTY setup only; the bridge
        must never expose this to chat users (admins included)."""
        _check_actor(actor_role, actor_id, owner_only=True)
        if not _is_int(api_id) or api_id <= 0:
            raise ValidationError("api_id must be a positive integer.", "Copy it from my.telegram.org.")
        if not isinstance(api_hash, str) or len(api_hash) < 8:
            raise ValidationError("api_hash looks invalid.", "Copy it from my.telegram.org.")
        if not isinstance(phone, str) or not _PHONE_RE.match(phone):
            raise ValidationError("phone must be international format (+...).", "Include the country code.")
        fingerprint = _sha(f"v1:{account_id if account_id is not None else phone}:{api_id}")[:32]
        with self._locked():
            old_credentials, _ = self._credentials()
            old_fingerprint = self._fingerprint(old_credentials)
            state = self._load_state()
            vault = {
                "credentials": {
                    "api_id": api_id,
                    "api_hash": api_hash,
                    "phone": phone,
                    "account_id": account_id,
                    "account_fingerprint": fingerprint,
                },
                "pending": {},
            }
            if old_fingerprint != fingerprint:
                # A different account (or first setup over orphan state)
                # must not inherit another account's pacing, flood, or
                # recovery state. Re-provisioning the same fingerprint
                # preserves it, so a real restriction cannot be reset by
                # merely repeating setup for the same account.
                state["limiter"] = self._empty_state()["limiter"]
            if old_fingerprint and old_fingerprint != fingerprint:
                # Account replaced: every prior approval is invalidated.
                for record in list(state["requests"].values()) + list(state["grants"].values()):
                    if record["status"] in ("pending", "approved", "active"):
                        record["status"] = "invalidated"
                self._audit(state, self._now(), "account_replaced",
                            actor_role=actor_role, actor_id=actor_id, owner_alert=True)
            self._save_vault(vault)
            self._save_state(state)
            return self.status()

    def delete_account(self, revoke_session=False, *, actor_role, actor_id):
        _check_actor(actor_role, actor_id, owner_only=True)
        with self._locked():
            # Load only to surface corrupt-state errors before deletion;
            # the complete local state (requests, grants/cursors, limiter,
            # audit) is removed below rather than retained.
            self._load_state()
            session_present = any(self.root.glob("session*"))
            revoke_failed = False
            if revoke_session:
                try:
                    credentials, _ = self._credentials()
                except Exception:
                    credentials = None
                    revoke_failed = True
                if credentials:
                    try:
                        client = self._client_factory(self._session_base, dict(credentials))
                        client.logout()
                    except Exception:
                        revoke_failed = True
                elif session_present:
                    revoke_failed = True
            for path in (self._vault_plain_path, self._vault_enc_path,
                         self._key_path, self._state_path,
                         self.root / "setup_relay.json",
                         self.root / "setup_relay_private.pem",
                         self.root / "setup_relay_pending.enc",
                         self.root / "setup_relay_pending.key"):
                try:
                    path.unlink()
                except OSError:
                    pass
            for path in self.root.glob("session*"):
                try:
                    if path.is_dir() and not path.is_symlink():
                        shutil.rmtree(path)
                    else:
                        path.unlink()
                except OSError:
                    pass
            shutil.rmtree(self.root / "profile_photos", ignore_errors=True)
            shutil.rmtree(self.root / "message_media", ignore_errors=True)
            return {
                "ok": True,
                "status": "deleted",
                "revoke_session": bool(revoke_session),
                "revoke_failed": revoke_failed,
                "owner_alert": revoke_failed,
                "alert": _err("revoke_failed",
                              "Local account data was deleted, but server-side logout failed.",
                              "Terminate the session from Telegram Settings > Devices.")
                if revoke_failed else None,
            }

    # -- status / listing (sanitized; bridge must not show to ordinary) ---
    def status(self):
        with self._locked():
            state = self._load_state()
            encrypted = self._vault_enc_path.exists()
            configured = self._vault_exists()
            fingerprint = None
            vault_locked = False
            if configured:
                try:
                    credentials, _ = self._credentials()
                    fingerprint = self._fingerprint(credentials)
                except BrokerError:
                    vault_locked = True
            circuit = state["limiter"]["circuit"]
            return {
                "configured": configured,
                "has_local_data": bool(
                    configured or self._key_path.exists()
                    or self._state_path.exists()
                    or (self.root / "setup_relay.json").exists()
                    or any(self.root.glob("session*"))
                    or state["requests"] or state["grants"]),
                "vault_locked": vault_locked,
                "account_fingerprint": fingerprint,
                "encryption": "fernet" if encrypted else "none" if configured else None,
                "plaintext_at_rest": bool(configured and not encrypted),
                "session_plaintext_at_rest": True,
                "telethon_available": _module_available("telethon"),
                "cryptography_available": _load_fernet() is not None,
                "python_socks_available": _module_available("python_socks"),
                "telegram_proxy_configured": any(
                    os.environ.get(name) for name in (
                        "TELEGRAM_PROXY", "ALL_PROXY", "all_proxy",
                        "HTTPS_PROXY", "https_proxy",
                        "HTTP_PROXY", "http_proxy")),
                "pending_requests": sum(1 for r in state["requests"].values() if r["status"] == "pending"),
                "active_grants": sum(1 for g in state["grants"].values()
                                     if g["status"] == "active" and g.get("recurrence")),
                "deferred_requests": sum(1 for g in state["grants"].values()
                                         if g["status"] == "approved" and g.get("next_due")),
                "circuit_breaker": {
                    "state": circuit["state"],
                    "open_until": circuit["open_until"] or None,
                    "reason_code": circuit["reason_code"],
                },
                "flood_until": state["limiter"]["flood_until"] or None,
                "recovery_until": state["limiter"].get(
                    "recovery_until") or None,
                "recovery_level": int(state["limiter"].get(
                    "recovery_level") or 0),
                "next_allowed_at": min([
                    value for value in (
                        state["limiter"].get("next_allowed_at"),
                        state["limiter"].get("preventive_until"),
                        state["limiter"].get("flood_until"),
                        *[g.get("next_due") for g in state["grants"].values()
                          if g["status"] in ("approved", "active")],
                    ) if isinstance(value, (int, float)) and value > self._now()
                ], default=None),
                "last_alert": state["limiter"]["last_alert"],
                "allowed_actions": sorted(ALLOWED_ACTIONS),
            }

    def list_grants(self, *, actor_role, actor_id):
        _check_actor(actor_role, actor_id)
        with self._locked():
            state = self._load_state()
            grants = []
            for grant in state["grants"].values():
                if actor_role == "admin" and grant["requester_id"] != actor_id:
                    continue
                grants.append(self._public_record(grant))
            return grants

    def list_requests(self, *, actor_role, actor_id):
        _check_actor(actor_role, actor_id)
        with self._locked():
            state = self._load_state()
            return [
                self._public_record(r)
                for r in state["requests"].values()
                if actor_role == "owner" or r["requester_id"] == actor_id
            ]

    @staticmethod
    def _public_record(record):
        """Sanitized view: no text, no query, no secrets -- hashes only."""
        keys = (
            "request_id", "grant_id", "action", "target", "limit", "message_id", "emoji",
            "title_variants", "scan_limit", "dialog_limit", "member_limit",
            "story_id", "group_title", "username_candidates",
            "user_target", "source_target", "destination_target", "about",
            "invite_hash", "duration_seconds", "enabled", "option_indices",
            "poll_question", "poll_options", "poll_anonymous",
            "poll_multiple", "confirm_title", "member_filter", "first_name",
            "last_name", "bio", "schedule_at", "topic_id",
            "recurrence", "status", "requester_role", "requester_id", "purpose", "cursor_message_id",
            "approver_id", "binding_hash", "account_fingerprint",
            "resolved_peer_id", "created_at", "approved_at", "next_due",
            "run_count", "last_executed_at", "result_summary",
        )
        return {k: record.get(k) for k in keys if k in record}

    # -- requests / approval ----------------------------------------------
    def create_request(self, spec, *, requester_role, requester_id):
        _check_actor(requester_role, requester_id)
        clean = _validate_spec(spec)
        with self._locked():
            credentials, vault = self._credentials()
            if not credentials:
                raise NotConfiguredError(
                    "No user account is stored.",
                    "The owner sets it up locally in a terminal first.",
                )
            state = self._load_state()
            fingerprint = self._fingerprint(credentials)
            idem_hash = _sha(clean["idempotency_key"]) if clean["idempotency_key"] else None
            if idem_hash:
                for existing in state["requests"].values():
                    if (
                        existing.get("idempotency_key_hash") == idem_hash
                        and existing["requester_id"] == requester_id
                        and existing["status"] in ("pending", "approved", "active", "executed")
                    ):
                        return {
                            "request_id": existing["request_id"],
                            "status": existing["status"],
                            "duplicate_suppressed": True,
                            "binding_hash": existing["binding_hash"],
                            "preview": self._preview(existing, clean),
                        }
            # Suppress an exact repeat (including username<->peer_id
            # aliases learned from prior executions) for a short window.
            # This prevents a processing retry from spending approval,
            # budget and MTProto calls on the same small read again.
            alias_peer = {}
            for prior in list(state["grants"].values()) + list(state["requests"].values()):
                target = prior.get("target") or {}
                resolved = prior.get("resolved_peer_id") or (
                    (prior.get("result_summary") or {}).get("resolved_peer_id"))
                username = target.get("username") or (
                    (prior.get("result_summary") or {}).get("resolved_username"))
                if resolved and username:
                    alias_peer[str(username).lower()] = resolved

            def canonical_target(target):
                target = target or {}
                if target.get("peer_id"):
                    return {"peer_id": target["peer_id"]}
                username = str(target.get("username") or "").lower()
                if username in alias_peer:
                    return {"peer_id": alias_peer[username]}
                return {"username": username} if username else None

            def content_key(action, target, limit, query_hash, text_hash,
                            message_id, emoji, title_variants, scan_limit,
                            grouped, download, fallback, recurrence,
                            dialog_limit=None, member_limit=None,
                            story_id=None, include_thumbnails=False,
                            group_title=None, username_candidates=None,
                            expanded=None):
                return _binding_hash({
                    "action": action, "target": canonical_target(target),
                    "limit": limit, "query_hash": query_hash,
                    "text_hash": text_hash, "message_id": message_id,
                    "emoji": emoji, "title_variants": title_variants,
                    "scan_limit": scan_limit,
                    "dialog_limit": dialog_limit,
                    "member_limit": member_limit, "story_id": story_id,
                    "include_thumbnails": bool(include_thumbnails),
                    "group_title": group_title,
                    "username_candidates": username_candidates,
                    "expanded": expanded,
                    "include_grouped_media": bool(grouped),
                    "download_media": bool(download),
                    "fallback_if_empty": bool(fallback),
                    "recurrence": recurrence})

            new_key = content_key(
                clean["action"], clean["target"], clean.get("limit"),
                _sha(clean["query"]) if clean.get("query") else None,
                _sha(clean["text"]) if clean.get("text") else None,
                clean.get("message_id"), clean.get("emoji"),
                clean.get("title_variants"), clean.get("scan_limit"),
                clean.get("include_grouped_media"),
                clean.get("download_media"), clean.get("fallback_if_empty"),
                clean["recurrence"], clean.get("dialog_limit"),
                clean.get("member_limit"), clean.get("story_id"),
                clean.get("include_thumbnails"), clean.get("group_title"),
                clean.get("username_candidates"),
                {field: clean.get(field) for field in (
                    "user_target", "source_target", "destination_target",
                    "about", "invite_hash", "duration_seconds", "enabled",
                    "option_indices", "poll_question", "poll_options",
                    "poll_anonymous", "poll_multiple", "confirm_title",
                    "member_filter", "first_name", "last_name", "bio",
                    "schedule_at", "topic_id")})
            now = self._now()
            # Exact-repeat suppression is only for reads without an
            # explicit idempotency key. Writes may intentionally repeat,
            # and distinct keys identify distinct approved steps.
            limiter = state.get("limiter") or {}
            in_recovery = bool(
                (limiter.get("recovery_level") and
                 now < limiter.get("recovery_until", 0))
                or now < limiter.get("flood_until", 0)
                or ((limiter.get("circuit") or {}).get("state") == "open"
                    and now < (limiter.get("circuit") or {}).get(
                        "open_until", 0)))
            duplicate_candidates = (
                state["requests"].values()
                if clean["action"] in READ_ACTIONS and not idem_hash
                and not in_recovery else ())
            for existing in duplicate_candidates:
                if (existing.get("requester_id") != requester_id
                        or existing.get("account_fingerprint") != fingerprint
                        or existing.get("status") not in (
                            "pending", "approved", "active", "executed",
                            "executed_partial")):
                    continue
                if existing.get("status") in ("executed", "executed_partial"):
                    grant = state["grants"].get(existing.get("grant_id") or "", {})
                    executed_at = grant.get("last_executed_at") or existing.get("created_at") or 0
                    if now - executed_at > 60:
                        continue
                existing_key = content_key(
                    existing.get("action"), existing.get("target"),
                    existing.get("limit"), existing.get("query_hash"),
                    existing.get("text_hash"), existing.get("message_id"),
                    existing.get("emoji"), existing.get("title_variants"),
                    existing.get("scan_limit"),
                    existing.get("include_grouped_media"),
                    existing.get("download_media"),
                    existing.get("fallback_if_empty"),
                    existing.get("recurrence"), existing.get("dialog_limit"),
                    existing.get("member_limit"), existing.get("story_id"),
                    existing.get("include_thumbnails"),
                    existing.get("group_title"),
                    existing.get("username_candidates"),
                    {field: existing.get(field) for field in (
                        "user_target", "source_target", "destination_target",
                        "about", "invite_hash", "duration_seconds", "enabled",
                        "option_indices", "poll_question", "poll_options",
                        "poll_anonymous", "poll_multiple", "confirm_title",
                        "member_filter", "first_name", "last_name", "bio",
                        "schedule_at", "topic_id")})
                if existing_key == new_key:
                    return {
                        "request_id": existing["request_id"],
                        "status": existing["status"],
                        "duplicate_suppressed": True,
                        "binding_hash": existing["binding_hash"],
                        "preview": self._preview(existing, clean),
                    }
            request_id = "req_" + secrets.token_hex(8)
            record = {
                "request_id": request_id,
                "grant_id": None,
                "action": clean["action"],
                "purpose": clean["purpose"],
                "cursor_message_id": 0,
                "target": clean["target"],
                "limit": clean.get("limit"),
                "query_hash": _sha(clean["query"]) if clean.get("query") else None,
                "text_hash": _sha(clean["text"]) if clean.get("text") else None,
                "text_length": len(clean["text"]) if clean.get("text") else None,
                "message_id": clean.get("message_id"),
                "emoji": clean.get("emoji"),
                "title_variants": clean.get("title_variants"),
                "scan_limit": clean.get("scan_limit"),
                "dialog_limit": clean.get("dialog_limit"),
                "member_limit": clean.get("member_limit"),
                "story_id": clean.get("story_id"),
                "include_thumbnails": clean.get("include_thumbnails", False),
                "group_title": clean.get("group_title"),
                "username_candidates": clean.get("username_candidates"),
                **{field: clean.get(field) for field in (
                    "user_target", "source_target", "destination_target",
                    "about", "invite_hash", "duration_seconds", "enabled",
                    "option_indices", "poll_question", "poll_options",
                    "poll_anonymous", "poll_multiple", "confirm_title",
                    "member_filter", "first_name", "last_name", "bio",
                    "schedule_at", "topic_id")},
                "include_grouped_media": clean.get("include_grouped_media", False),
                "download_media": clean.get("download_media", False),
                "fallback_if_empty": clean.get("fallback_if_empty", False),
                "recurrence": clean["recurrence"],
                "idempotency_key_hash": idem_hash,
                "requester_role": requester_role,
                "requester_id": requester_id,
                "approver_id": None,
                "account_fingerprint": fingerprint,
                "resolved_peer_id": clean["target"].get("peer_id") if clean["target"] else None,
                "status": "pending",
                "created_at": self._now(),
            }
            record["binding_hash"] = _binding_hash(_binding_fields(record, fingerprint))
            content_hash = _binding_hash(
                {k: record.get(k) for k in ("action", "target", "limit", "query_hash", "text_hash",
                                            "message_id", "emoji",
                                            "title_variants", "scan_limit",
                                            "dialog_limit", "member_limit", "story_id", "include_thumbnails",
                                            "group_title", "username_candidates",
                                            "user_target", "source_target",
                                            "destination_target", "about",
                                            "invite_hash", "duration_seconds",
                                            "enabled", "option_indices",
                                            "poll_question", "poll_options",
                                            "poll_anonymous", "poll_multiple",
                                            "confirm_title", "member_filter",
                                            "first_name", "last_name", "bio",
                                            "schedule_at", "topic_id",
                                            "include_grouped_media", "download_media", "fallback_if_empty", "recurrence")}
            )
            record["duplicate_of_recent"] = any(
                g.get("content_hash") == content_hash
                and g["status"] in ("approved", "active", "executed")
                for g in state["grants"].values()
            )
            record["content_hash"] = content_hash
            state["requests"][request_id] = record
            vault.setdefault("pending", {})[request_id] = {
                "text": clean.get("text"),
                "query": clean.get("query"),
            }
            self._save_vault(vault)
            self._audit(state, self._now(), "request_created", action=clean["action"],
                        request_id=request_id, requester_role=requester_role,
                        requester_id=requester_id, actor_role=requester_role,
                        actor_id=requester_id, owner_alert=requester_role == "admin")
            self._save_state(state)
            return {
                "request_id": request_id,
                "status": "pending",
                "duplicate_suppressed": False,
                "binding_hash": record["binding_hash"],
                "owner_alert": requester_role == "admin",
                "preview": self._preview(record, clean),
            }

    def _preview(self, record, clean=None):
        """Owner approval preview.  Contains the exact text/query, so the
        bridge must show it only in the owner's private chat.  The panel's
        approve button must carry request_id + binding_hash (back/close and
        current-value display are bridge UI concerns fed by these fields)."""
        clean = clean or {}
        warnings = []
        if record.get("duplicate_of_recent"):
            warnings.append("identical_write_recently_approved")
        if record["action"] in WRITE_ACTIONS:
            warnings.append("one_time_write_no_retry_on_uncertainty")
        if record["action"] == "download_profile_photo":
            warnings.append("one_current_profile_photo_only")
        if record["action"] == "find_personal_channel_history":
            warnings.append("bounded_subscriber_profile_scan")
        if record["action"] == "list_stories":
            warnings.append("story_thumbnails_no_view_marking"
                            if record.get("include_thumbnails") else
                            "story_metadata_only_no_view_or_download")
        if record["action"] == "download_story":
            warnings.append("one_exact_story_download_no_view_marking")
        if record["action"] == "get_user_info":
            warnings.append("public_user_info_only")
        if record["action"] == "random_group_member":
            warnings.append("bounded_random_sampling_no_full_scan")
        if record["action"] == "create_public_group":
            warnings.append("one_public_group_bounded_username_attempts")
        if record["action"] in _EXPANDED_WRITE_ACTIONS:
            warnings.append("one_exact_expanded_write")
        if record["requester_role"] == "admin":
            warnings.append("requested_by_admin")
        return {
            "action": record["action"],
            "target": record["target"],
            "limit": record.get("limit"),
            "query": clean.get("query"),
            "text": clean.get("text"),
            "text_length": record.get("text_length"),
            "message_id": record.get("message_id"),
            "emoji": record.get("emoji"),
            "title_variants": record.get("title_variants"),
            "scan_limit": record.get("scan_limit"),
            "dialog_limit": record.get("dialog_limit"),
            "member_limit": record.get("member_limit"),
            "story_id": record.get("story_id"),
            "include_thumbnails": bool(record.get("include_thumbnails")),
            "group_title": record.get("group_title"),
            "username_candidates": record.get("username_candidates"),
            **{field: record.get(field) for field in (
                "user_target", "source_target", "destination_target",
                "about", "invite_hash", "duration_seconds", "enabled",
                "option_indices", "poll_question", "poll_options",
                "poll_anonymous", "poll_multiple", "confirm_title",
                "member_filter", "first_name", "last_name", "bio",
                "schedule_at", "topic_id")},
            "include_grouped_media": bool(record.get("include_grouped_media")),
            "download_media": bool(record.get("download_media")),
        "fallback_if_empty": bool(record.get("fallback_if_empty")),
            "max_bytes": (MAX_PROFILE_PHOTO_BYTES
                          if record["action"] == "download_profile_photo"
                          else MAX_MESSAGE_MEDIA_BYTES
                          if record["action"]
                          in ("find_personal_channel_history", "download_story")
                          or record.get("download_media")
                          or record.get("include_thumbnails") else None),
            "recurrence": record.get("recurrence"),
            "purpose": record.get("purpose"),
            "cursor_message_id": record.get("cursor_message_id") or 0,
            "requester_role": record["requester_role"],
            "requester_id": record["requester_id"],
            "account_fingerprint": record["account_fingerprint"],
            "binding_hash": record["binding_hash"],
            "warnings": warnings,
            "next_step": "مالک باید دقیقاً همین مورد را تأیید یا رد کند؛ تغییر هر بخش، تأیید را باطل می‌کند.",
        }

    def create_batch(self, specs, *, requester_role, requester_id):
        """Create one exact multi-step approval; no per-step cards."""
        _check_actor(requester_role, requester_id)
        if not isinstance(specs, list) or not (1 <= len(specs) <= 12):
            raise ValidationError("Batch must contain 1-12 operations.", "Split the task into smaller exact batches.")
        cleaned=[_validate_spec(spec) for spec in specs]
        if cleaned and cleaned[0].get("fallback_if_empty"):
            raise ValidationError("First batch step cannot be a fallback.", "Put the primary step first.")
        if any(spec.get("recurrence") for spec in cleaned):
            raise ValidationError("Recurring operations cannot be batched.", "Request recurring grants separately.")
        created=[self.create_request(spec, requester_role=requester_role, requester_id=requester_id) for spec in specs]
        with self._locked():
            state=self._load_state(); state.setdefault("batches",{})
            # Reuse an identical pending batch (same ordered request ids).
            ids=[item["request_id"] for item in created]
            for existing in state["batches"].values():
                if existing.get("request_ids")==ids and existing.get("status")=="pending" and existing.get("requester_id")==requester_id:
                    return {**existing, "duplicate_suppressed": True,
                            "previews":[item["preview"] for item in created]}
            batch_id="batch_"+secrets.token_hex(8)
            binding=_binding_hash({"request_ids":ids,
                "bindings":[item["binding_hash"] for item in created],
                "requester_role":requester_role,"requester_id":requester_id})
            batch={"batch_id":batch_id,"request_ids":ids,"binding_hash":binding,
                   "status":"pending","requester_role":requester_role,
                   "requester_id":requester_id,"created_at":self._now(),
                   "duplicate_suppressed":False}
            state["batches"][batch_id]=batch
            self._audit(state,self._now(),"batch_created",request_id=batch_id,
                        requester_role=requester_role,requester_id=requester_id,
                        actor_role=requester_role,actor_id=requester_id,count=len(ids),
                        owner_alert=requester_role=="admin")
            self._save_state(state)
            return {**batch,"previews":[item["preview"] for item in created]}

    def decide_batch(self, batch_id, action, *, actor_role, actor_id):
        _check_actor(actor_role, actor_id)
        if action not in ("approve","reject","cancel"):
            raise ValidationError("Unknown batch decision.", "Approve, reject, or cancel the exact batch.")
        if actor_role == "admin" and action != "cancel":
            raise AccessDeniedError(
                "Admins may only cancel their own batch; the owner approves.",
                "Ask the owner to approve or reject it.")
        with self._locked():
            state=self._load_state(); batch=(state.get("batches") or {}).get(batch_id)
            if not batch:
                raise ApprovalError("Batch not found.", "Create a fresh exact batch.")
            if actor_role == "admin" and batch.get("requester_id") != actor_id:
                raise AccessDeniedError(
                    "That batch belongs to someone else.", "Ask the owner.")
            if batch["status"] in ("cancelled","rejected") and \
                    action in ("cancel","reject"):
                return {**batch,"results":[],"duplicate_suppressed":True}
            if batch["status"] not in ("pending","approved") or \
                    (batch["status"]=="approved" and action!="cancel"):
                raise ApprovalError(f"Batch is {batch['status']}, not pending.", "Create a fresh batch if still needed.")
            # Invalidate if any bound request changed/disappeared.
            bindings=[]
            for rid in batch["request_ids"]:
                record=state["requests"].get(rid)
                if not record or record["status"] not in ("pending","approved","active","executed","executed_partial"):
                    batch["status"]="invalidated"; self._save_state(state)
                    raise ApprovalError("A batch operation changed; approval invalidated.", "Create a fresh exact batch.")
                bindings.append(record["binding_hash"])
            expected=_binding_hash({"request_ids":batch["request_ids"],"bindings":bindings,
                "requester_role":batch["requester_role"],"requester_id":batch["requester_id"]})
            if expected != batch["binding_hash"]:
                batch["status"]="invalidated"; self._save_state(state)
                raise ApprovalError("Batch details changed; approval invalidated.", "Create a fresh exact batch.")
            batch["status"]="approved" if action=="approve" else ("rejected" if action=="reject" else "cancelled")
            batch["decided_at"]=self._now(); batch["approver_id"]=actor_id
            self._save_state(state)
        if action!="approve":
            for rid in batch["request_ids"]:
                try:
                    (self.reject_request if action=="reject" else self.cancel_request)(
                        rid, actor_role=actor_role, actor_id=actor_id)
                except ApprovalError:
                    pass
            return {**batch,"results":[]}
        results=[]
        for step_index, rid in enumerate(batch["request_ids"]):
            if step_index and results and results[-1].get("status") in (
                    "executed", "executed_partial"):
                # Pace internal MTProto fan-out between batch steps;
                # never fire sensitive operations back-to-back.
                import time as _time
                _time.sleep(min(20.0, 3.0 + 0.5 * results[-1].get(
                    "request_cost", 4)) + _deterministic_jitter(
                        batch_id + str(step_index), 2.0))
            with self._locked():
                state=self._load_state()
                if (state.get("batches") or {}).get(batch_id,{}).get("status")=="cancelled":
                    # Concurrent owner/admin cancel: stop before the
                    # next step; completed steps stay completed.
                    return {**batch,"status":"cancelled","results":results,
                            "cancelled_mid_run":True}
                record=state["requests"][rid]
            if record.get("fallback_if_empty") and results and (results[-1].get("count") or 0) > 0:
                # Planned fallback inside the SAME approval: primary
                # found something, so never execute/queue the fallback.
                if record["status"]=="pending":
                    self.approve_request(rid, approver_role=actor_role, approver_id=actor_id)
                self.cancel_request(rid, actor_role=actor_role, actor_id=actor_id)
                results.append({"ok":True,"status":"skipped_fallback_not_needed",
                                "action":record["action"],"request_id":rid,
                                "grant_id":record.get("grant_id"),"count":0,
                                "requester_role":record["requester_role"],
                                "requester_id":record["requester_id"]})
                continue
            if record["status"]=="pending":
                self.approve_request(rid, approver_role=actor_role, approver_id=actor_id)
            results.append(self.execute_approved(rid, actor_role=actor_role, actor_id=actor_id))
            if results[-1].get("status") in (
                    "flood_wait", "rate_limited") or (
                    results[-1].get("error") or {}).get("code") in (
                    "restricted", "circuit_open", "flood_wait"):
                # Immediate stop: never approve or attempt later steps
                # during a flood/restriction/rate-limit pause.  They
                # stay pending/approved and resumable after the wait.
                break
        with self._locked():
            state=self._load_state()
            if (state.get("batches") or {}).get(batch_id,{}).get("status")=="cancelled":
                return {**batch,"status":"cancelled","results":results,
                        "cancelled_mid_run":True}
            # Rate-limited/flood steps stay approved and resumable;
            # never mark the batch executed while steps are pending.
            resumable=any(r.get("status") in ("rate_limited","flood_wait")
                          for r in results)
            state["batches"][batch_id]["status"]="approved" if resumable else "executed"
            self._save_state(state)
        return {**batch,"status":"approved" if resumable else "executed",
                "results":results}

    def cancel_pending(self, *, actor_role, actor_id):
        """Cancel every not-yet-executed approval in the actor's scope.

        Owner: all pending/approved batches and requests.  Admin: only
        their own.  Executed steps are reported as completed, never
        undone.  Idempotent: a second call cancels nothing.
        """
        _check_actor(actor_role, actor_id)
        with self._locked():
            state=self._load_state()
            def in_scope(record):
                return actor_role=="owner" or \
                    record.get("requester_id")==actor_id
            # Completed = executed steps of the batches being
            # cancelled (this task), never historical operations.
            batch_request_ids={
                rid for b in (state.get("batches") or {}).values()
                if in_scope(b) and b["status"] in ("pending","approved")
                for rid in b.get("request_ids") or []}
            completed=sum(
                1 for rid,r in state["requests"].items()
                if rid in batch_request_ids and r["status"] in
                ("executed","executed_partial"))
            batch_ids=[bid for bid,b in (state.get("batches") or {}).items()
                       if in_scope(b) and b["status"] in
                       ("pending","approved")]
            request_ids=[rid for rid,r in state["requests"].items()
                         if in_scope(r) and r["status"] in
                         ("pending","approved")]
        cancelled_batches=[]
        for bid in batch_ids:
            try:
                self.decide_batch(bid,"cancel",actor_role=actor_role,
                                  actor_id=actor_id)
                cancelled_batches.append(bid)
            except BrokerError:
                pass
        cancelled_requests=[]
        for rid in request_ids:
            try:
                self.cancel_request(rid,actor_role=actor_role,
                                    actor_id=actor_id)
                cancelled_requests.append(rid)
            except BrokerError:
                pass
        return {"cancelled_batches":cancelled_batches,
                "cancelled_requests":cancelled_requests,
                "completed_requests":completed,
                "duplicate_suppressed":not cancelled_batches
                and not cancelled_requests}

    def get_preview(self, request_id, *, actor_role, actor_id):
        """Re-read a pending preview (owner, or the requesting admin)."""
        _check_actor(actor_role, actor_id)
        with self._locked():
            state = self._load_state()
            record = state["requests"].get(request_id)
            if not record:
                raise ApprovalError("Request not found.", "Create a new request.")
            if actor_role == "admin" and record["requester_id"] != actor_id:
                raise AccessDeniedError("That request belongs to someone else.",
                                        "Ask the owner.")
            _credentials, vault = self._credentials()
            payload = (vault or {}).get("pending", {}).get(request_id, {})
            return self._preview(record, payload)

    def approve_request(self, request_id, *, approver_role, approver_id, expected_binding_hash=None):
        _check_actor(approver_role, approver_id, owner_only=True)
        with self._locked():
            state = self._load_state()
            record = state["requests"].get(request_id)
            if not record:
                raise ApprovalError("Request not found.", "Create a new request.")
            if record["status"] != "pending":
                raise ApprovalError(f"Request is {record['status']}, not pending.",
                                    "Create a new request if still needed.")
            if record["requester_role"] == "admin" and record["requester_id"] == approver_id:
                raise AccessDeniedError("An admin cannot approve their own request.",
                                        "The owner approves admin requests.")
            credentials, _vault = self._credentials()
            fingerprint = self._fingerprint(credentials)
            if not credentials or fingerprint != record["account_fingerprint"]:
                record["status"] = "invalidated"
                self._save_state(state)
                raise ApprovalError("The stored account changed; approval invalidated.",
                                    "Create a fresh request for the current account.")
            if _binding_hash(_binding_fields(record, fingerprint)) != record["binding_hash"]:
                record["status"] = "invalidated"
                self._save_state(state)
                raise ApprovalError("Request details changed since creation; approval invalidated.",
                                    "Create a fresh request and approve its exact preview.")
            if expected_binding_hash is not None and expected_binding_hash != record["binding_hash"]:
                raise ApprovalError("Preview hash does not match this request.",
                                    "Re-open the current preview and approve that exact item.")
            now = self._now()
            grant_id = "grt_" + secrets.token_hex(8)
            grant = dict(record)
            grant.update(
                grant_id=grant_id,
                approver_id=approver_id,
                approved_at=now,
                status="active" if record["recurrence"] else "approved",
                next_due=now if record["recurrence"] else None,
                run_count=0,
                consecutive_failures=0,
                last_executed_at=None,
                result_summary=None,
            )
            record["status"] = grant["status"]
            record["grant_id"] = grant_id
            record["approver_id"] = approver_id
            state["grants"][grant_id] = grant
            self._audit(state, now, "request_approved", action=grant["action"],
                        request_id=request_id, grant_id=grant_id,
                        requester_role=grant["requester_role"],
                        requester_id=grant["requester_id"],
                        actor_role=approver_role, actor_id=approver_id,
                        owner_alert=grant["requester_role"] == "admin")
            self._save_state(state)
            return self._public_record(grant)

    def reject_request(self, request_id, *, actor_role, actor_id):
        _check_actor(actor_role, actor_id, owner_only=True)
        return self._finish_request(request_id, "rejected", actor_role, actor_id)

    def cancel_request(self, request_id, *, actor_role, actor_id):
        _check_actor(actor_role, actor_id)
        with self._locked():
            state = self._load_state()
            record = state["requests"].get(request_id)
            if record and actor_role == "admin" and record["requester_id"] != actor_id:
                raise AccessDeniedError("That request belongs to someone else.", "Ask the owner.")
        return self._finish_request(request_id, "cancelled", actor_role, actor_id)

    def _finish_request(self, request_id, status, actor_role, actor_id):
        with self._locked():
            state = self._load_state()
            record = state["requests"].get(request_id)
            if not record:
                raise ApprovalError("Request not found.", "Create a new request.")
            if record["status"] not in ("pending", "approved", "active"):
                raise ApprovalError(f"Request is already {record['status']}.", "Nothing to change.")
            record["status"] = status
            grant = state["grants"].get(record.get("grant_id") or "")
            if grant and grant["status"] in ("approved", "active"):
                grant["status"] = "revoked" if status == "cancelled" else status
            _credentials, vault = self._credentials()
            if vault and vault.get("pending", {}).pop(request_id, None) is not None:
                self._save_vault(vault)
            self._audit(state, self._now(), f"request_{status}", action=record["action"],
                        request_id=request_id, grant_id=record.get("grant_id"),
                        requester_role=record["requester_role"],
                        requester_id=record["requester_id"],
                        actor_role=actor_role, actor_id=actor_id,
                        owner_alert=record["requester_role"] == "admin")
            self._save_state(state)
            return {"request_id": request_id, "status": status}

    def revoke_grant(self, grant_id, *, actor_role, actor_id):
        _check_actor(actor_role, actor_id)
        with self._locked():
            state = self._load_state()
            grant = state["grants"].get(grant_id)
            if not grant:  # allow passing the request_id too
                grant = next((g for g in state["grants"].values()
                              if g["request_id"] == grant_id), None)
            if not grant:
                raise ApprovalError("Grant not found.", "List grants to see current ids.")
            if actor_role == "admin" and grant["requester_id"] != actor_id:
                raise AccessDeniedError("That grant belongs to someone else.", "Ask the owner.")
            if grant["status"] in ("approved", "active"):
                grant["status"] = "revoked"
                record = state["requests"].get(grant["request_id"])
                if record and record["status"] in ("approved", "active"):
                    record["status"] = "revoked"
                _credentials, vault = self._credentials()
                if vault and vault.get("pending", {}).pop(grant["request_id"], None) is not None:
                    self._save_vault(vault)
                self._audit(state, self._now(), "grant_revoked", action=grant["action"],
                            request_id=grant["request_id"], grant_id=grant["grant_id"],
                            requester_role=grant["requester_role"],
                            requester_id=grant["requester_id"],
                            actor_role=actor_role, actor_id=actor_id,
                            owner_alert=grant["requester_role"] == "admin")
                self._save_state(state)
            return self._public_record(grant)

    # -- limiter ----------------------------------------------------------
    @staticmethod
    def _request_cost(grant):
        cost = _ACTION_COST.get(grant.get("action"), 4)
        limit = grant.get("limit") or 0
        if isinstance(limit, int) and grant.get("action") != "list_stories":
            cost += min(6, limit // 10)
        # Album expansion/download fan-out scales with the bounded
        # logical-post count. A five-post read is not a heavy scan and
        # must not consume half the ten-minute budget by itself.
        media_units = min(3, max(0, limit) // 20)
        if grant.get("include_grouped_media"):
            cost += 1 + media_units
        if grant.get("download_media"):
            cost += 1 + media_units
        scan = grant.get("scan_limit") or 0
        if isinstance(scan, int) and scan:
            cost += min(20, scan // 25)
        return cost

    def _limiter_check(self, state, grant, now):
        """Return (retry_after_seconds, code) or (0, None).  Pure check;
        consumption happens only when execution actually proceeds."""
        limiter = state["limiter"]
        circuit = limiter["circuit"]
        if circuit["state"] == "open" and now < circuit["open_until"]:
            return circuit["open_until"] - now, "circuit_open"
        if now < limiter["flood_until"]:
            return limiter["flood_until"] - now, "flood_wait"
        if now < limiter.get("preventive_until", 0):
            return limiter["preventive_until"] - now, "preventive_cooldown"
        recovery_level = int(limiter.get("recovery_level") or 0)
        in_recovery = bool(recovery_level and now < limiter.get(
            "recovery_until", 0))
        if in_recovery and now < limiter.get("next_allowed_at", 0):
            return limiter["next_allowed_at"] - now, "recovery_spacing"
        recovery_probe = bool(in_recovery and limiter.get(
            "recovery_probe_available"))
        action = grant["action"]
        klass = "read" if action in READ_ACTIONS else "write"
        for name in (action, klass):
            capacity, refill = _BUCKETS[name]
            if in_recovery:
                capacity, refill = 1, refill * 4
            bucket = limiter["buckets"].get(name, {"tokens": capacity, "updated_at": now})
            tokens = min(capacity, bucket["tokens"] + (now - bucket["updated_at"]) / refill)
            if tokens < 1 and not recovery_probe:
                return (1 - tokens) * refill, "rate_limited"
        events = [e for e in limiter["events"] if now - e["ts"] < 86400]
        hourly = [e for e in events if now - e["ts"] < 3600 and e["action"] == action]
        daily = [e for e in events if e["action"] == action]
        cap_h, cap_d = _CAPS[action]
        if len(hourly) >= cap_h or len(daily) >= cap_d:
            return 3600 if len(hourly) >= cap_h else 86400, "cap_reached"
        cost = self._request_cost(grant)
        fraction = (_RECOVERY_BUDGET_FRACTION[
            min(recovery_level, len(_RECOVERY_BUDGET_FRACTION)) - 1]
            if in_recovery else 1.0)
        for window, budget in ((600, _BUDGET_10MIN), (3600, _BUDGET_HOURLY),
                               (86400, _BUDGET_DAILY)):
            budget = max(1, int(budget * fraction))
            spent = sum(e.get("cost", 4) for e in events
                        if now - e["ts"] < window)
            if spent and spent + cost > budget and not recovery_probe:
                # Wait only until enough weighted cost leaves the window,
                # not automatically until the oldest event expires.
                remaining = spent
                for event in sorted((e for e in events
                                     if now - e["ts"] < window),
                                    key=lambda e: e["ts"]):
                    remaining -= event.get("cost", 4)
                    if remaining + cost <= budget:
                        return max(1, event["ts"] + window - now), "request_budget"
                return max(1, window), "request_budget"
        if action in WRITE_ACTIONS:
            target_hash = _sha(_canonical(grant["target"]))
            t_hour = [e for e in events if now - e["ts"] < 3600
                      and e["klass"] == "write" and e["target_hash"] == target_hash]
            t_day = [e for e in events if e["klass"] == "write" and e["target_hash"] == target_hash]
            if len(t_hour) >= _PER_TARGET_WRITE_HOURLY or len(t_day) >= _PER_TARGET_WRITE_DAILY:
                return 3600, "per_target_cap"
            distinct = {e["target_hash"] for e in events
                        if now - e["ts"] < 3600 and e["klass"] == "write"}
            if target_hash not in distinct and len(distinct) >= _DISTINCT_WRITE_TARGETS_HOURLY:
                return 3600, "distinct_target_cap"
        return 0, None

    def _limiter_consume(self, state, grant, now):
        limiter = state["limiter"]
        action = grant["action"]
        klass = "read" if action in READ_ACTIONS else "write"
        for name in (action, klass):
            capacity, refill = _BUCKETS[name]
            bucket = limiter["buckets"].get(name, {"tokens": capacity, "updated_at": now})
            tokens = min(capacity, bucket["tokens"] + (now - bucket["updated_at"]) / refill)
            limiter["buckets"][name] = {"tokens": tokens - 1, "updated_at": now}
        limiter["events"] = [e for e in limiter["events"] if now - e["ts"] < 86400]
        cost = self._request_cost(grant)
        limiter["events"].append(
            {"ts": now, "action": action, "klass": klass, "cost": cost,
             "target_hash": _sha(_canonical(grant["target"]))}
        )
        if action == "find_personal_channel_history" or cost >= 18:
            # Preventive stop BEFORE Telegram has to signal flood,
            # reserved for profile scans / genuinely heavy bursts.
            # Ordinary bounded story/random/read operations rely on
            # buckets + weighted budget only, never this long cooldown.
            # The current approved action still runs; the next waits.
            limiter["preventive_until"] = max(
                limiter.get("preventive_until", 0),
                now + _PREVENTIVE_COOLDOWN_SECONDS)
        recovery_level = int(limiter.get("recovery_level") or 0)
        if recovery_level and now < limiter.get("recovery_until", 0):
            limiter["recovery_probe_available"] = False
            spacing = _RECOVERY_SPACING_SECONDS[
                min(recovery_level, len(_RECOVERY_SPACING_SECONDS)) - 1]
            limiter["next_allowed_at"] = max(
                limiter.get("next_allowed_at", 0), now + spacing)

    def _note_flood_or_restriction(self, state, now, seconds, restricted, grant):
        limiter = state["limiter"]
        failures = grant.get("consecutive_failures", 0) + 1
        grant["consecutive_failures"] = failures
        backoff = min(21600, 300 * (2 ** (failures - 1)))
        backoff += _deterministic_jitter(grant["grant_id"] + str(failures), 30)
        wait = max(seconds or 0, backoff)
        limiter["flood_signals"] = [
            t for t in limiter["flood_signals"] if now - t < _CIRCUIT_FLOOD_WINDOW
        ] + [now]
        signals = len(limiter["flood_signals"])
        level = min(3, max(1, signals, 2 if restricted else 1))
        if now < limiter.get("recovery_until", 0):
            level = min(3, max(level,
                               int(limiter.get("recovery_level") or 0) + 1))
        limiter["recovery_level"] = level
        limiter["last_signal_at"] = now
        circuit = limiter["circuit"]
        if restricted:
            circuit_seconds = _CIRCUIT_RESTRICTION_SECONDS * (3 ** (level - 2)) \
                if level >= 2 else _CIRCUIT_RESTRICTION_SECONDS
            circuit.update(state="open", open_until=now + circuit_seconds,
                           reason_code="restricted")
            wait = max(wait, circuit_seconds)
        elif signals >= _CIRCUIT_FLOOD_THRESHOLD:
            circuit_seconds = _CIRCUIT_OPEN_SECONDS * (6 ** (level - 2)) \
                if level >= 2 else _CIRCUIT_OPEN_SECONDS
            circuit.update(state="open",
                           open_until=now + max(wait, circuit_seconds),
                           reason_code="repeated_flood")
            wait = max(wait, circuit_seconds)
        limiter["flood_until"] = max(limiter["flood_until"], now + wait)
        limiter["recovery_until"] = max(
            limiter.get("recovery_until", 0),
            now + wait + _RECOVERY_SECONDS[level - 1])
        limiter["next_allowed_at"] = max(
            limiter.get("next_allowed_at", 0), now + wait)
        # One slow probe is allowed after the wait; recovery spacing
        # and reduced budget govern everything after that probe.
        limiter["buckets"] = {}
        limiter["recovery_probe_available"] = True
        limiter["last_alert"] = {
            "ts": now,
            "code": "restricted" if restricted else "flood_wait",
            "owner_alert": True,
            "recovery_level": level,
            "retry_after_seconds": wait,
        }
        return wait

    # -- execution --------------------------------------------------------
    def execute_approved(self, request_id, *, actor_role, actor_id, now=None):
        _check_actor(actor_role, actor_id)
        with self._locked():
            state = self._load_state()
            grant = next((g for g in state["grants"].values()
                          if g["request_id"] == request_id), None)
            record = state["requests"].get(request_id)
            if record is None and grant is None:
                raise ApprovalError("Request not found.", "Create a new request.")
            base = grant or record
            if actor_role == "admin" and base["requester_id"] != actor_id:
                raise AccessDeniedError(
                    "Admins may invoke only grants the owner approved for them.",
                    "Ask the owner to approve a request in your name.",
                )
            if grant is None or grant["status"] not in ("approved", "active", "executed",
                                                       "executed_partial", "uncertain",
                                                       "executing"):
                return self._result(base, "denied_not_approved", actor_role, actor_id,
                                    error=_err("not_approved",
                                               "This request has no live owner approval.",
                                               "The owner approves the exact preview first."))
            return self._execute_grant(state, grant, self._now(now), actor_role, actor_id,
                                       manual=True)

    def run_due(self, now=None, *, actor_role="system", actor_id=None):
        """Run due recurring read/search grants.  ``system`` is the local
        scheduler acting for the named requester on each grant; an admin
        caller only runs their own grants; writes never run here."""
        if actor_role != "system":
            _check_actor(actor_role, actor_id)
        moment = self._now(now)
        results = []
        with self._locked():
            state = self._load_state()
            for grant in list(state["grants"].values()):
                recurring = grant["status"] == "active" and grant.get("recurrence")
                deferred_read = (
                    grant["status"] == "approved"
                    and not grant.get("recurrence")
                    and grant["action"] in READ_ACTIONS
                    and grant.get("next_due") is not None)
                if not (recurring or deferred_read):
                    continue
                if actor_role == "admin" and grant["requester_id"] != actor_id:
                    continue
                if recurring and (grant.get("next_due") is None
                                  or grant["next_due"] > moment):
                    continue
                # A deferred one-off may be attempted before its old
                # next_due after a policy/budget correction; _execute_grant
                # re-checks flood/circuit/budget and re-defers if needed.
                results.append(
                    self._execute_grant(state, grant, moment, actor_role, actor_id, manual=False)
                )
        return results

    def _result(self, grant, status, actor_role, actor_id, *, items=None, message_id=None,
                retry_after=None, error=None, owner_alert=False, duplicate=False,
                profile_photo=None, resolved=None, personal_channel_match=None,
                media_files=None, scanned_count=None, scan_truncated=None):
        admin_involved = grant.get("requester_role") == "admin" or actor_role == "admin"
        alert = None
        if error and (owner_alert or admin_involved):
            alert = dict(error)
        elif admin_involved and status in ("executed", "executed_partial"):
            alert = _err("admin_use", "An admin used the stored account inside an owner-approved grant.",
                         "Review the audit if this was unexpected.")
        return {
            "ok": status in ("executed", "executed_partial"),
            "status": status,
            "action": grant["action"], "target": grant.get("target"),
            "request_id": grant["request_id"],
            "grant_id": grant.get("grant_id"),
            "requester_role": grant["requester_role"],
            "requester_id": grant["requester_id"],
            "actor_role": actor_role,
            "actor_id": actor_id,
            "count": (len(items) if items is not None
                      else 1 if (message_id is not None or profile_photo or media_files) else 0),
            "items": items,
            "message_id": message_id,
            "emoji": grant.get("emoji"),
            "profile_photo": profile_photo,
            "personal_channel_match": personal_channel_match,
            "media_files": media_files,
            "scanned_count": scanned_count,
            "scan_truncated": scan_truncated,
            "resolved_peer_id": (resolved or {}).get("resolved_peer_id",
                                                     grant.get("resolved_peer_id")),
            "resolved_username": (resolved or {}).get("resolved_username"),
            "resolved_title": (resolved or {}).get("resolved_title"),
            "retry_after_seconds": retry_after,
            # Terminal one-off results keep one stable identity across
            # the first return and any duplicate-suppressed return, so
            # the bridge queue can dedupe them by record id.
            "completed_at": (grant.get("result_summary") or {}).get("executed_at")
            or grant.get("last_executed_at") or self._now(),
            "duplicate_suppressed": duplicate,
            "untrusted_content": bool(items),
            "owner_alert": bool(owner_alert or admin_involved),
            "cursor_message_id": grant.get("cursor_message_id") or 0,
            "bounded_output_chars": 12000,
            "request_cost": self._request_cost(grant),
            "alert": alert,
            "error": error,
        }

    def _profile_photo_dir(self):
        directory = self.root / "profile_photos"
        directory.mkdir(parents=True, exist_ok=True)
        _chmod(directory, 0o700)
        return directory

    def _profile_photo_tmp_path(self, request_id):
        # Broker-chosen name only; nothing caller-controlled reaches a path.
        safe = re.sub(r"[^A-Za-z0-9_-]", "_", str(request_id))[:64]
        return self._profile_photo_dir() / f"{safe}.download"

    @staticmethod
    def _discard_profile_photo_tmp(path):
        try:
            if path is not None and (path.exists() or path.is_symlink()):
                path.unlink()
        except OSError:
            pass

    def _finalize_profile_photo(self, tmp_path, request_id, resolved):
        """Validate the downloaded file; return safe metadata or None.

        Enforces the size bound, a real image signature, private
        permissions, and a broker-chosen final name.  Oversized or
        non-image output is deleted, never handed back.
        """
        try:
            if tmp_path.is_symlink() or not tmp_path.is_file():
                return None
            size = tmp_path.stat().st_size
            if size <= 0 or size > MAX_PROFILE_PHOTO_BYTES:
                return None
            with open(tmp_path, "rb") as fh:
                head = fh.read(16)
            if head.startswith(b"\xff\xd8\xff"):
                ext = ".jpg"
            elif head.startswith(b"\x89PNG\r\n\x1a\n"):
                ext = ".png"
            elif head[:4] == b"RIFF" and head[8:12] == b"WEBP":
                ext = ".webp"
            else:
                return None
            digest = hashlib.sha256()
            with open(tmp_path, "rb") as fh:
                for chunk in iter(lambda: fh.read(65536), b""):
                    digest.update(chunk)
            safe = re.sub(r"[^A-Za-z0-9_-]", "_", str(request_id))[:64]
            final = self._profile_photo_dir() / f"{safe}{ext}"
            os.replace(tmp_path, final)
            _chmod(final, 0o600)
            return {
                "file_path": str(final),
                "sha256": digest.hexdigest(),
                "size_bytes": size,
                "resolved_peer_id": resolved.get("resolved_peer_id"),
                "resolved_username": resolved.get("resolved_username"),
                "resolved_title": resolved.get("resolved_title"),
            }
        except OSError:
            return None
        finally:
            self._discard_profile_photo_tmp(tmp_path)

    def _message_media_dir(self, request_id):
        safe = re.sub(r"[^A-Za-z0-9_-]", "_", str(request_id))[:64]
        directory = self.root / "message_media" / safe
        directory.mkdir(parents=True, exist_ok=True)
        _chmod(directory.parent, 0o700)
        _chmod(directory, 0o700)
        return directory

    @staticmethod
    def _discard_message_media_dir(directory):
        if directory is not None:
            shutil.rmtree(directory, ignore_errors=True)

    def _finalize_message_media(self, raw_items, items, media_dir):
        """Attach broker-validated media metadata to sanitized items.

        The client only names files inside the broker-chosen directory;
        anything outside it, oversized, symlinked, or unreferenced is
        deleted and never handed back.  Returns the media_files list.
        """
        media_files = []
        referenced = set()
        total = 0
        raw_by_id = {}
        for entry in raw_items or []:
            if isinstance(entry, dict) and _is_int(entry.get("id")):
                raw_by_id[entry["id"]] = entry
        for item in items or []:
            name = (raw_by_id.get(item.get("id")) or {}).get(
                "media_file_name")
            if not isinstance(name, str) or not name \
                    or Path(name).name != name:
                continue
            path = media_dir / name
            referenced.add(name)
            try:
                if path.is_symlink() or not path.is_file():
                    item["media_error"] = "media_download_failed"
                    continue
                size = path.stat().st_size
                if size <= 0 or size > MAX_MESSAGE_MEDIA_BYTES \
                        or total + size > MAX_MESSAGE_MEDIA_TOTAL_BYTES:
                    path.unlink()
                    item["media_error"] = "media_too_large"
                    continue
                digest = hashlib.sha256()
                with open(path, "rb") as fh:
                    for chunk in iter(lambda: fh.read(65536), b""):
                        digest.update(chunk)
            except OSError:
                item["media_error"] = "media_download_failed"
                continue
            _chmod(path, 0o600)
            total += size
            meta = {
                "message_id": item.get("id"),
                "media_type": item.get("media_type"),
                "file_path": str(path),
                "sha256": digest.hexdigest(),
                "size_bytes": size,
            }
            item["media_file"] = meta
            media_files.append(meta)
        try:
            for path in media_dir.iterdir():
                if path.name not in referenced:
                    if path.is_dir() and not path.is_symlink():
                        shutil.rmtree(path, ignore_errors=True)
                    else:
                        path.unlink()
        except OSError:
            pass
        return media_files

    @staticmethod
    def _sanitize_personal_match(raw):
        """Keep only the matched user/channel identity; drop the rest."""
        if not isinstance(raw, dict):
            return None
        user = raw.get("user") if isinstance(raw.get("user"), dict) else {}
        channel = raw.get("channel") \
            if isinstance(raw.get("channel"), dict) else {}
        if not _is_int(user.get("id")) or not _is_int(channel.get("peer_id")):
            return None
        def clean_username(value):
            return value if isinstance(value, str) \
                and _USERNAME_RE.match(value) else None
        method = raw.get("match_method")
        return {
            "user": {
                "id": user["id"],
                "name": " ".join(str(user.get("name") or "").split())[:200],
                "username": clean_username(user.get("username")),
            },
            "channel": {
                "peer_id": channel["peer_id"],
                "title": " ".join(
                    str(channel.get("title") or "").split())[:200],
                "username": clean_username(channel.get("username")),
                "noforwards": bool(channel.get("noforwards")),
            },
            "match_method": method if method in (
                "search_verified", "subscriber_scan") else None,
            "scanned_count": raw.get("scanned_count")
            if _is_int(raw.get("scanned_count")) else None,
        }

    @staticmethod
    def _sanitize_resolved(raw, grant):
        resolved = {"resolved_peer_id": grant.get("resolved_peer_id"),
                    "resolved_username": None, "resolved_title": None}
        if isinstance(raw, dict):
            if _is_int(raw.get("resolved_peer_id")):
                resolved["resolved_peer_id"] = raw["resolved_peer_id"]
            name = raw.get("resolved_username")
            if isinstance(name, str) and _USERNAME_RE.match(name):
                resolved["resolved_username"] = name
            title = raw.get("resolved_title")
            if isinstance(title, str) and title.strip():
                resolved["resolved_title"] = " ".join(title.split())[:200]
        return resolved

    def _execute_grant(self, state, grant, now, actor_role, actor_id, *, manual):
        # Terminal one-time states: idempotent, never re-executed.
        if grant["status"] in ("executed", "executed_partial"):
            summary = grant.get("result_summary") or {}
            return self._result(
                grant, grant["status"], actor_role, actor_id,
                message_id=summary.get("message_id"), duplicate=True,
                profile_photo=summary.get("profile_photo"),
                personal_channel_match=summary.get("personal_channel_match"),
                media_files=summary.get("media_files"),
                scanned_count=summary.get("scanned_count"),
                scan_truncated=summary.get("scan_truncated"),
                resolved={k: summary.get(k) for k in
                          ("resolved_peer_id", "resolved_username",
                           "resolved_title")})
        if grant["status"] == "uncertain":
            return self._result(
                grant, "uncertain", actor_role, actor_id, owner_alert=True,
                error=_err("uncertain_outcome",
                           "A previous write may or may not have landed; it will not be retried.",
                           "Check the chat manually before creating a new request."))
        if grant["status"] == "executing":
            grant["status"] = "uncertain" if grant["action"] in WRITE_ACTIONS else "approved"
            self._save_state(state)
            return self._execute_grant(state, grant, now, actor_role, actor_id, manual=manual)
        if grant["status"] not in ("approved", "active"):
            return self._result(grant, "denied_not_approved", actor_role, actor_id,
                                error=_err("not_approved", "Grant is not live.",
                                           "The owner approves a fresh request."))
        if manual and grant.get("recurrence") and grant.get("next_due") and grant["next_due"] > now:
            return self._result(
                grant, "not_due", actor_role, actor_id,
                retry_after=grant["next_due"] - now,
                error=_err("not_due", "Recurring grant is not due yet.",
                           "Wait for its interval; manual runs do not bypass it."))

        credentials, vault = self._credentials()
        fingerprint = self._fingerprint(credentials)
        if not credentials or fingerprint != grant["account_fingerprint"]:
            grant["status"] = "invalidated"
            self._audit(state, now, "grant_invalidated", action=grant["action"],
                        request_id=grant["request_id"], grant_id=grant["grant_id"],
                        requester_role=grant["requester_role"],
                        requester_id=grant["requester_id"], actor_role=actor_role,
                        actor_id=actor_id, code="account_changed", owner_alert=True)
            self._save_state(state)
            return self._result(grant, "invalidated", actor_role, actor_id, owner_alert=True,
                                error=_err("account_changed",
                                           "The stored account changed; approval invalidated.",
                                           "Create a fresh request."))
        if _binding_hash(_binding_fields(grant, fingerprint)) != grant["binding_hash"]:
            grant["status"] = "invalidated"
            self._audit(state, now, "grant_invalidated", action=grant["action"],
                        request_id=grant["request_id"], grant_id=grant["grant_id"],
                        requester_role=grant["requester_role"],
                        requester_id=grant["requester_id"], actor_role=actor_role,
                        actor_id=actor_id, code="binding_mismatch", owner_alert=True)
            self._save_state(state)
            return self._result(grant, "invalidated", actor_role, actor_id, owner_alert=True,
                                error=_err("binding_mismatch",
                                           "Stored details no longer match the approved preview.",
                                           "Create a fresh request and approve its exact preview."))
        payload = (vault or {}).get("pending", {}).get(grant["request_id"], {})
        if grant.get("text_hash") and _sha(payload.get("text") or "") != grant["text_hash"]:
            grant["status"] = "invalidated"
            self._save_state(state)
            return self._result(grant, "invalidated", actor_role, actor_id, owner_alert=True,
                                error=_err("binding_mismatch", "Approved text is unavailable or changed.",
                                           "Create a fresh request."))
        if grant.get("query_hash") and _sha(payload.get("query") or "") != grant["query_hash"]:
            grant["status"] = "invalidated"
            self._save_state(state)
            return self._result(grant, "invalidated", actor_role, actor_id, owner_alert=True,
                                error=_err("binding_mismatch", "Approved query is unavailable or changed.",
                                           "Create a fresh request."))

        retry_after, limit_code = self._limiter_check(state, grant, now)
        if limit_code:
            # One-off reads get a real due time too; otherwise a promise
            # to resume after local pacing has no scheduler state.
            grant["next_due"] = now + retry_after
            self._audit(state, now, "execution_deferred", action=grant["action"],
                        request_id=grant["request_id"], grant_id=grant["grant_id"],
                        requester_role=grant["requester_role"],
                        requester_id=grant["requester_id"], actor_role=actor_role,
                        actor_id=actor_id, code=limit_code,
                        owner_alert=limit_code in ("circuit_open", "flood_wait")
                        or grant["requester_role"] == "admin")
            self._save_state(state)
            return self._result(
                grant, "rate_limited", actor_role, actor_id, retry_after=retry_after,
                owner_alert=limit_code in ("circuit_open", "flood_wait"),
                error=_err(limit_code,
                           "Conservative local pacing (or a Telegram flood wait) defers this action.",
                           "Retry after the stated wait; approvals do not expire."))

        self._limiter_consume(state, grant, now)
        if not grant.get("recurrence"):
            grant["status"] = "executing"
        self._save_state(state)

        target = grant["target"]
        if target and grant.get("resolved_peer_id") and "username" in target:
            target = {"peer_id": grant["resolved_peer_id"]}
        tmp_photo = (self._profile_photo_tmp_path(grant["request_id"])
                     if grant["action"] == "download_profile_photo" else None)
        if tmp_photo is not None:
            self._discard_profile_photo_tmp(tmp_photo)
        media_dir = (self._message_media_dir(grant["request_id"])
                     if grant["action"] in ("find_personal_channel_history", "download_story")
                     or grant.get("download_media") or grant.get("include_thumbnails") else None)
        if media_dir is not None:
            # Fresh attempt: never mix files from an earlier partial run.
            self._discard_message_media_dir(media_dir)
            media_dir = self._message_media_dir(grant["request_id"])
        try:
            client = self._client_factory(self._session_base, dict(credentials))
            raw = self._call_client(client, grant, target, payload,
                                    tmp_photo=tmp_photo, media_dir=media_dir)
        except MissingDependencyError as exc:
            self._discard_profile_photo_tmp(tmp_photo)
            self._discard_message_media_dir(media_dir)
            return self._finish_failure(state, grant, now, actor_role, actor_id,
                                        exc.to_dict(), retryable=True)
        except Exception as exc:  # duck-typed client errors; never leak str(exc)
            self._discard_profile_photo_tmp(tmp_photo)
            self._discard_message_media_dir(media_dir)
            return self._handle_client_error(state, grant, now, actor_role, actor_id, exc)

        return self._finish_success(state, grant, now, actor_role, actor_id, raw)

    def _call_client(self, client, grant, target, payload, tmp_photo=None,
                     media_dir=None):
        action = grant["action"]
        if action == "list_chats":
            return client.list_chats(grant["limit"])
        if action in ("read_history", "search_history"):
            import inspect
            method = getattr(client, action)
            params = inspect.signature(method).parameters
            kwargs = {}
            if "min_id" in params: kwargs["min_id"] = grant.get("cursor_message_id") or 0
            for flag in ("include_grouped_media", "download_media"):
                if flag in params: kwargs[flag] = bool(grant.get(flag))
            if "media_dir" in params: kwargs["media_dir"] = media_dir
            if action == "read_history" and "message_id" in params:
                kwargs["message_id"] = grant.get("message_id")
            if action == "read_history": return method(target, grant["limit"], **kwargs)
            return method(target, payload.get("query"), grant["limit"], **kwargs)
        if action == "send_message":
            return client.send_message(target, payload.get("text"),
                                       grant["request_id"])
        if action == "edit_own_message":
            return client.edit_message(target, grant["message_id"], payload.get("text"))
        if action == "delete_own_message":
            return client.delete_message(target, grant["message_id"])
        if action == "download_profile_photo":
            return client.download_profile_photo(target, tmp_photo)
        if action == "set_reaction":
            return client.set_reaction(target, grant["message_id"],
                                       grant["emoji"])
        if action == "list_stories":
            return client.list_stories(
                target, grant["limit"],
                include_thumbnails=bool(grant.get("include_thumbnails")),
                media_dir=media_dir)
        if action == "download_story":
            return client.download_story(target, grant["story_id"], media_dir)
        if action == "get_user_info":
            return client.get_user_info(target)
        if action == "random_group_member":
            return client.random_group_member(
                grant["dialog_limit"], grant["member_limit"])
        if action == "create_public_group":
            return client.create_public_group(
                grant["group_title"], grant["username_candidates"])
        if action in _EXPANDED_READ_ACTIONS or action in _EXPANDED_WRITE_ACTIONS:
            return client.expanded_action(action, grant, payload)
        if action == "find_personal_channel_history":
            return client.find_personal_channel_history(
                target, grant["title_variants"], grant["limit"],
                grant["scan_limit"], media_dir)
        raise ValidationError("Action is not allowlisted.", "Use an allowlisted action.")

    def _handle_client_error(self, state, grant, now, actor_role, actor_id, exc):
        seconds = getattr(exc, "seconds", None)
        partial = getattr(exc, "partial", None)
        restricted = bool(getattr(exc, "restricted", False)) or getattr(exc, "code", None) == "restricted"
        code = getattr(exc, "code", None) or type(exc).__name__
        if seconds is not None or restricted or "Flood" in type(exc).__name__:
            wait = self._note_flood_or_restriction(
                state, now, int(seconds) if seconds else None, restricted, grant)
            items = _sanitize_items(partial, grant.get("limit") or 0) if partial else None
            if grant.get("recurrence"):
                grant["next_due"] = now + wait
                grant["status"] = "active"
            elif items:
                grant["status"] = "executed_partial"
            elif grant["action"] in WRITE_ACTIONS:
                # A write may have partially dispatched before the flood
                # signal; retrying could duplicate it (second group,
                # second vote). Mark uncertain, never auto-retry.
                grant["status"] = "uncertain"
            else:
                grant["status"] = "approved"  # read flood: safe to retry later
                grant["next_due"] = now + wait
            self._audit(state, now, "execution_flood", action=grant["action"],
                        request_id=grant["request_id"], grant_id=grant["grant_id"],
                        requester_role=grant["requester_role"],
                        requester_id=grant["requester_id"], actor_role=actor_role,
                        actor_id=actor_id, count=len(items) if items else 0,
                        code="restricted" if restricted else "flood_wait", owner_alert=True)
            self._save_state(state)
            return self._result(
                grant, "executed_partial" if items else "flood_wait", actor_role, actor_id,
                items=items, retry_after=wait, owner_alert=True,
                error=_err("restricted" if restricted else "flood_wait",
                           "Telegram signalled flood/restriction; the broker paused.",
                           "Wait out the pause; do not retry sooner."))
        if partial:
            items = _sanitize_items(partial, grant.get("limit") or 0)
            return self._finish_success(state, grant, now, actor_role, actor_id,
                                        {"items": items}, partial=True)
        if re.match(r"^[a-z_]{1,40}$", str(code)):
            safe_code = code
        else:
            # Precise but sanitized: exception class only, never text.
            safe_code = re.sub(r"(?<!^)(?=[A-Z])", "_",
                               type(exc).__name__).lower()[:40] or "client_error"
        return self._finish_failure(
            state, grant, now, actor_role, actor_id,
            _err(safe_code, "The account action failed.",
                 "Check the target/message, then create a fresh request if needed."),
            retryable=grant["action"] in READ_ACTIONS)

    def _finish_failure(self, state, grant, now, actor_role, actor_id, error, *, retryable):
        if grant.get("recurrence"):
            grant["status"] = "active"
            failures = grant.get("consecutive_failures", 0) + 1
            grant["consecutive_failures"] = failures
            backoff = min(3600, 60 * (2 ** (failures - 1)))
            backoff += _deterministic_jitter(grant["grant_id"] + str(failures), 30)
            grant["next_due"] = now + backoff
            retry_after = backoff
        elif retryable:
            grant["status"] = "approved"
            retry_after = None
        else:
            # Write outcome unknown/failed after dispatch: never auto-retry.
            grant["status"] = "uncertain"
            retry_after = None
        self._audit(state, now, "execution_failed", action=grant["action"],
                    request_id=grant["request_id"], grant_id=grant["grant_id"],
                    requester_role=grant["requester_role"],
                    requester_id=grant["requester_id"], actor_role=actor_role,
                    actor_id=actor_id, code=error["code"], owner_alert=True)
        self._save_state(state)
        return self._result(grant, "failed" if retryable or grant.get("recurrence") else "uncertain",
                            actor_role, actor_id, retry_after=retry_after,
                            owner_alert=True, error=error)

    def _finish_success(self, state, grant, now, actor_role, actor_id, raw, partial=False):
        raw = raw if isinstance(raw, dict) else {"items": raw}
        resolved = raw.get("resolved_peer_id")
        if resolved is not None and grant.get("resolved_peer_id") not in (None, resolved):
            if grant["action"] == "download_profile_photo":
                self._discard_profile_photo_tmp(
                    self._profile_photo_tmp_path(grant["request_id"]))
            if grant["action"] in ("find_personal_channel_history", "download_story") or grant.get("download_media") or grant.get("include_thumbnails"):
                self._discard_message_media_dir(
                    self._message_media_dir(grant["request_id"]))
            grant["status"] = "invalidated"
            self._audit(state, now, "grant_invalidated", action=grant["action"],
                        request_id=grant["request_id"], grant_id=grant["grant_id"],
                        requester_role=grant["requester_role"],
                        requester_id=grant["requester_id"], actor_role=actor_role,
                        actor_id=actor_id, code="peer_mismatch", owner_alert=True)
            self._save_state(state)
            return self._result(grant, "invalidated", actor_role, actor_id, owner_alert=True,
                                error=_err("peer_mismatch",
                                           "The chat resolved to a different peer than approved; data discarded.",
                                           "Create a fresh request for the exact chat."))
        if resolved is not None and _is_int(resolved):
            grant["resolved_peer_id"] = resolved
        resolved_info = self._sanitize_resolved(raw, grant)
        profile_photo = None
        if grant["action"] == "download_profile_photo":
            profile_photo = self._finalize_profile_photo(
                self._profile_photo_tmp_path(grant["request_id"]),
                grant["request_id"], resolved_info)
            if profile_photo is None:
                return self._finish_failure(
                    state, grant, now, actor_role, actor_id,
                    _err("profile_photo_unavailable",
                         "No usable current profile photo within the size "
                         "bound was downloaded; nothing was kept.",
                         "Check the exact target has a profile photo, then "
                         "retry this approved request or create a fresh one."),
                    retryable=True)
        items = None
        personal_match = None
        media_files = None
        scanned_count = raw.get("scanned_count") \
            if _is_int(raw.get("scanned_count")) else None
        scan_truncated = bool(raw.get("scan_truncated")) \
            if grant["action"] in ("find_personal_channel_history",
                                   "random_group_member") else None
        if (grant["action"] in ("list_chats", "read_history", "search_history",
                               "find_personal_channel_history", "list_stories",
                               "download_story", "get_user_info",
                               "random_group_member", "create_public_group")
                or grant["action"] in _EXPANDED_READ_ACTIONS
                or grant["action"] in _EXPANDED_WRITE_ACTIONS):
            item_cap = grant.get("limit") or 1
            if grant.get("include_grouped_media") or \
                    grant["action"] == "find_personal_channel_history":
                item_cap = min(500, item_cap * 10)  # logical posts; album<=10 each
            items = _sanitize_items(raw.get("items") or raw.get("messages") or raw.get("chats"), item_cap)
        if grant["action"] == "find_personal_channel_history":
            personal_match = self._sanitize_personal_match(
                raw.get("personal_channel_match"))
        if grant["action"] in ("find_personal_channel_history", "download_story") or grant.get("download_media") or grant.get("include_thumbnails"):
            media_files = self._finalize_message_media(
                raw.get("items"), items,
                self._message_media_dir(grant["request_id"]))
        if items is not None and grant.get("recurrence"):
            cursor = int(grant.get("cursor_message_id") or 0)
            items = [item for item in items
                     if not _is_int(item.get("id")) or item["id"] > cursor]
            ids = [item["id"] for item in items if _is_int(item.get("id"))]
            if ids:
                grant["cursor_message_id"] = max([cursor] + ids)
        message_id = raw.get("message_id") if _is_int(raw.get("message_id")) else None
        grant["consecutive_failures"] = 0
        grant["run_count"] = grant.get("run_count", 0) + 1
        grant["last_executed_at"] = now
        # A successful probe closes the circuit breaker.
        circuit = state["limiter"]["circuit"]
        if circuit["state"] == "open" and now >= circuit["open_until"] \
                and now >= state["limiter"].get("recovery_until", 0):
            circuit.update(state="closed", open_until=0, reason_code=None)
            state["limiter"]["flood_signals"] = []
            state["limiter"]["recovery_level"] = 0
        status = "executed_partial" if partial else "executed"
        if grant.get("recurrence"):
            grant["status"] = "active"
            interval = grant["recurrence"]["interval_hours"] * 3600
            jitter = _deterministic_jitter(
                grant["grant_id"] + str(grant["run_count"]), min(600, interval * 0.1))
            grant["next_due"] = now + interval + jitter
        else:
            grant["status"] = status
            grant["next_due"] = None
            grant["result_summary"] = {
                "status": status,
                "message_id": message_id,
                "count": len(items) if items is not None else 1,
                "executed_at": now,
                "profile_photo": profile_photo,
                "personal_channel_match": personal_match,
                "media_files": media_files,
                "scanned_count": scanned_count,
                "scan_truncated": scan_truncated,
                "resolved_peer_id": resolved_info["resolved_peer_id"],
                "resolved_username": resolved_info["resolved_username"],
                "resolved_title": resolved_info["resolved_title"],
            }
            record = state["requests"].get(grant["request_id"])
            if record:
                record["status"] = status
            _credentials, vault = self._credentials()
            if vault and vault.get("pending", {}).pop(grant["request_id"], None) is not None:
                self._save_vault(vault)
        self._audit(state, now, "execution_partial" if partial else "execution_succeeded",
                    action=grant["action"], request_id=grant["request_id"],
                    grant_id=grant["grant_id"],
                    requester_role=grant["requester_role"],
                    requester_id=grant["requester_id"], actor_role=actor_role,
                    actor_id=actor_id,
                    count=len(items) if items is not None else 1,
                    owner_alert=grant["requester_role"] == "admin" or actor_role == "admin")
        self._save_state(state)
        return self._result(grant, status, actor_role, actor_id, items=items,
                            message_id=message_id,
                            profile_photo=profile_photo,
                            resolved=resolved_info,
                            personal_channel_match=personal_match,
                            media_files=media_files,
                            scanned_count=scanned_count,
                            scan_truncated=scan_truncated)


class _FileLock:
    """Reentrant: nested broker calls in one process flock only once."""

    def __init__(self, broker):
        self._broker = broker

    def __enter__(self):
        broker = self._broker
        broker._lock.acquire()
        if broker._lock_depth == 0 and fcntl is not None:
            path = broker.root / ".lock"
            broker._lock_fh = open(path, "a+")
            _chmod(path, 0o600)
            fcntl.flock(broker._lock_fh, fcntl.LOCK_EX)
        broker._lock_depth += 1
        return self

    def __exit__(self, *exc):
        broker = self._broker
        broker._lock_depth -= 1
        if broker._lock_depth == 0 and broker._lock_fh is not None:
            fcntl.flock(broker._lock_fh, fcntl.LOCK_UN)
            broker._lock_fh.close()
            broker._lock_fh = None
        broker._lock.release()
        return False


# --------------------------------------------------------------------------
# Interactive secret-entry step (local TTY / Muse secure surface).
# Setup starts from the bot account panel; only secret entry happens
# here.  Secrets are read with getpass, never printed or logged, and
# no chat user -- admin included -- can enter them through Telegram.
# --------------------------------------------------------------------------
def _telethon_login(*, session_path, api_id, api_hash, phone, code_prompt, password_prompt):
    if not _module_available("telethon"):
        raise MissingDependencyError(
            "Telethon is not installed, so setup cannot continue.",
            "Install telethon in this environment, then run setup again.",
        )
    import asyncio

    from telethon import TelegramClient
    from telethon.errors import SessionPasswordNeededError

    async def go():
        client = TelegramClient(
            str(session_path), api_id, api_hash, **telegram_client_kwargs())
        await client.connect()
        try:
            if not await client.is_user_authorized():
                await client.send_code_request(phone)
                code = code_prompt()
                try:
                    await client.sign_in(phone, code)
                except SessionPasswordNeededError:
                    await client.sign_in(password=password_prompt())
            me = await client.get_me()
            return me.id
        finally:
            await client.disconnect()
            for suffix in (".session", ".session-journal"):
                _chmod(Path(str(session_path) + suffix), 0o600)

    return asyncio.run(go())


def setup_interactive(root, *, owner_id, input_fn=input, getpass_fn=getpass.getpass,
                      login_fn=None, stdin=None, stdout=None):
    stdin = stdin if stdin is not None else sys.stdin
    stdout = stdout if stdout is not None else sys.stdout
    if not (getattr(stdin, "isatty", lambda: False)() and getattr(stdout, "isatty", lambda: False)()):
        raise BrokerError(
            "افزودن حساب از پنل ربات شروع می‌شود؛ فقط ورود اطلاعات محرمانه باید در سطح امن Muse یا ترمینال محلی مالک انجام شود، هرگز در تلگرام.",
            "Start in the bot account panel; enter secrets only on the Muse secure surface or a local terminal, never in Telegram.",
            code="tty_required",
        )
    broker = Broker(root)
    api_id_text = input_fn("شناسهٔ API تلگرام (api_id): ").strip()
    try:
        api_id = int(api_id_text)
    except ValueError:
        raise ValidationError("api_id باید عدد باشد.", "Copy it from my.telegram.org.")
    api_hash = getpass_fn("کلید API تلگرام (api_hash، پنهان): ")
    phone = getpass_fn("شمارهٔ تلفن با کد کشور (پنهان): ")
    if not _PHONE_RE.match(phone or ""):
        raise ValidationError("شمارهٔ تلفن معتبر نیست.", "Use international format, e.g. +98...")
    login = login_fn or _telethon_login
    account_id = login(
        session_path=broker._session_base,
        api_id=api_id,
        api_hash=api_hash,
        phone=phone,
        code_prompt=lambda: getpass_fn("کد ورود تلگرام (پنهان): "),
        password_prompt=lambda: getpass_fn("رمز دومرحله‌ای، اگر هست (پنهان): "),
    )
    status = broker.provision_account_locally(
        api_id=api_id, api_hash=api_hash, phone=phone, account_id=account_id,
        actor_role="owner", actor_id=owner_id,
    )
    print("حساب ذخیره شد. هیچ رازی چاپ یا ثبت نشد.", file=stdout)
    return status


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="user_account_broker",
        description=(
            "Local owner tool for the allowlisted user-account broker. "
            "Actions: list_chats, read_history, search_history, send_message, "
            "edit_own_message, delete_own_message, download_profile_photo, "
            "set_reaction, find_personal_channel_history, list_stories, "
            "download_story, get_user_info, random_group_member, "
            "create_public_group and the expanded exact chat/member/"
            "message/poll/folder/profile operations "
            "(each needs owner approval "
            "through the bridge; this CLI only does local setup/status)."
        ),
    )
    parser.add_argument("--root", default=str(Path.home() / ".muse_telegram_user_broker"))
    parser.add_argument("--owner-id", type=int, default=1)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("setup", help="interactive TTY-only account setup")
    sub.add_parser("status", help="sanitized status (no secrets)")
    sub.add_parser("bridge-json", help="deterministic bridge intermediary over stdin/stdout JSON")
    args = parser.parse_args(argv)
    try:
        if args.command == "setup":
            setup_interactive(args.root, owner_id=args.owner_id)
            return 0
        broker = Broker(args.root)
        if args.command == "status":
            print(json.dumps(broker.status(), ensure_ascii=False, indent=2))
            return 0
        # Bridge-only intermediary: model/bridge never import this module or
        # read session files; they send one allowlisted operation and receive
        # only its approved result.  Actor role/id come from verified bridge
        # record metadata, never from message text.
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            raise ValidationError("bridge payload must be an object", "Retry through the bridge.")
        op = payload.get("op")
        kw = payload.get("kwargs") or {}
        if not isinstance(kw, dict):
            raise ValidationError("bridge kwargs must be an object", "Retry through the bridge.")
        ops = {
            "status": lambda: broker.status(),
            "create_request": lambda: broker.create_request(payload.get("spec") or {}, **kw),
            "create_batch": lambda: broker.create_batch(payload.get("spec") or [], **kw),
            "decide_batch": lambda: broker.decide_batch(payload.get("request_id"), payload.get("spec"), **kw),
            "cancel_pending": lambda: broker.cancel_pending(**kw),
            "get_preview": lambda: broker.get_preview(payload.get("request_id"), **kw),
            "approve_request": lambda: broker.approve_request(payload.get("request_id"), **kw),
            "reject_request": lambda: broker.reject_request(payload.get("request_id"), **kw),
            "cancel_request": lambda: broker.cancel_request(payload.get("request_id"), **kw),
            "list_grants": lambda: broker.list_grants(**kw),
            "list_requests": lambda: broker.list_requests(**kw),
            "revoke_grant": lambda: broker.revoke_grant(payload.get("grant_id"), **kw),
            "execute_approved": lambda: broker.execute_approved(payload.get("request_id"), **kw),
            "run_due": lambda: broker.run_due(**kw),
            "delete_account": lambda: broker.delete_account(**kw),
        }
        if op not in ops:
            raise ValidationError("unknown broker operation", "Use an allowlisted bridge operation.")
        print(json.dumps({"ok": True, "result": ops[op]()}, ensure_ascii=False))
        return 0
    except BrokerError as exc:
        if args.command == "bridge-json":
            print(json.dumps({"ok": False, "error": exc.to_dict()}, ensure_ascii=False))
        else:
            print(f"خطا [{exc.code}]: {exc.reason}\nگام بعدی: {exc.next_step}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
