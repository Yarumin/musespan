# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Yarumin
"""Encrypted Muse Space relay for stored Telegram account setup.

Trust model
-----------
The owner enters api_id/api_hash/phone, the Telegram login code, and any
2FA password only in a private Muse Space.  The Space encrypts each step
in the browser (WebCrypto) to a one-time RSA public key generated here;
the agent/bridge only relays the ciphertext envelope and the sanitized
next step.  Decryption happens only in this isolated broker-side module,
running under the broker's private venv.  Plaintext secrets are never
returned, printed, logged, or written to bridge state.

Authorization is a one-time short code (``XXXX-XXXX-XXXX``) generated
here, shown only in the exact owner's bot DM by bridge code, typed by
the owner into the Space, and carried *inside* the ciphertext.  Only
its SHA-256 hash is stored; that hash (never the code) is the payload's
``code_hash`` for the Space ``beginSetup`` gate.  A setup expires after 10 minutes, allows
at most 5 failed attempts, is single-use, and wipes its private key and
pending state on completion, expiry, invalidation, cancel, or account
deletion.

Envelope (Space -> agent -> ``bridge.py account setup-submit``)::

    {"v": 1, "request_id": "...", "step": "credentials|code|password",
     "wrapped_key": "<base64url>", "iv": "<base64url>",
     "ciphertext": "<base64url>"}

Encryption: a fresh AES-256-GCM key encrypts the UTF-8 JSON plaintext
with AAD ``"<request_id>:<step>"``; the raw AES key is wrapped with
RSA-OAEP (SHA-256, MGF1-SHA-256) to ``public_key_jwk`` from the setup
payload.  Plaintexts (strict allowlists, no extra fields)::

    credentials: {"v":1,"request_id":...,"step":"credentials",
                  "code":"XXXX-XXXX-XXXX","nonce":"<random>",
                  "api_id":123,"api_hash":"...","phone":"+..."}
    code:        {... "step":"code", "login_code":"12345"}
    password:    {... "step":"password", "password":"..."}

Between steps the pending api_id/api_hash/phone and Telegram
``phone_code_hash`` are Fernet-encrypted in the broker private
directory (0600 files, 0700 directory) -- the same trust boundary as
the broker vault/session -- and wiped with the setup.  This module
performs no logging.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import hmac
import json
import os
import secrets
import sys
import time
import traceback
from pathlib import Path

from user_account_broker import (
    Broker, ValidationError, _PHONE_RE, _chmod, telegram_client_kwargs)

TTL_SECONDS = 600
MAX_ATTEMPTS = 5
MAX_ENVELOPE_BYTES = 16384
_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_STEPS = ("credentials", "code", "password")
_PLAINTEXT_FIELDS = {
    "credentials": {"v", "request_id", "step", "code", "nonce",
                    "api_id", "api_hash", "phone"},
    "code": {"v", "request_id", "step", "code", "nonce", "login_code"},
    "password": {"v", "request_id", "step", "code", "nonce", "password"},
}
_MESSAGES = {
    "setup_not_active": ("این ورود امن فعال نیست؛ از پنل ربات دوباره شروع کن.",
                         "This secure sign-in is not active; start again from the bot panel."),
    "expired": ("مهلت ۱۰ دقیقه‌ای تمام شد؛ دوباره شروع کن.",
                "The 10-minute window expired; start again."),
    "attempts_exceeded": ("تلاش‌های ناموفق زیاد شد؛ این ورود باطل شد. دوباره شروع کن.",
                          "Too many failed attempts; this sign-in was invalidated. Start again."),
    "invalid_envelope": ("داده رمزنگاری‌شده پذیرفته نشد؛ در Space دوباره تلاش کن.",
                         "The encrypted payload was not accepted; try again in the Space."),
    "invalid_code": ("کد کوتاه درست نیست؛ کد پیام ربات را بررسی کن.",
                     "The short code is wrong; check the code in the bot message."),
    "wrong_stage": ("این مرحله با مرحله فعلی ورود یکی نیست.",
                    "This step does not match the current sign-in step."),
    "invalid_input": ("اطلاعات این مرحله پذیرفته نشد؛ بررسی کن و دوباره تلاش کن.",
                      "This step's input was not accepted; check it and try again."),
    "telegram_rejected": ("تلگرام این مرحله را نپذیرفت؛ کد تشخیصی زیر را بررسی کن و دوباره تلاش کن.",
                          "Telegram did not accept this step; check the diagnostic code below and try again."),
    "telegram_unknown": ("تلگرام خطای ناشناخته‌ای برگرداند؛ اطلاعاتت لزوماً غلط نیست. کد تشخیصی زیر را نگه دار و دوباره تلاش کن.",
                         "Telegram returned an unrecognized error; your input is not necessarily wrong. Keep the diagnostic code below and try again."),
    "auth_restart": ("تلگرام خواست ورود از اول شروع شود؛ دوباره از پنل ربات شروع کن.",
                     "Telegram asked to restart sign-in; start again from the bot panel."),
    "session_password_needed": ("حساب رمز دومرحله‌ای می‌خواهد؛ مرحله رمز را کامل کن.",
                                "The account requires its two-step password; complete the password step."),
    "auth_key_invalid": ("نشست موقت تلگرام معتبر نیست؛ دوباره شروع کن تا نشست تازه ساخته شود.",
                         "The temporary Telegram session is invalid; start again to create a fresh session."),
    "send_code_unavailable": ("تلگرام فعلاً ارسال کد ورود را در دسترس نمی‌داند؛ کمی بعد دوباره شروع کن.",
                              "Telegram says sending a login code is currently unavailable; start again later."),
    "update_app_to_login": ("تلگرام این روش ورود را برای حساب محدود کرده است؛ اول در برنامه رسمی تلگرام وارد شو، بعد دوباره تلاش کن.",
                            "Telegram restricted this sign-in method for the account; sign in with the official Telegram app first, then try again."),
    "api_id_invalid": ("تلگرام جفت api_id و api_hash را نپذیرفت؛ هر دو را از یک برنامه در my.telegram.org دوباره کپی کن.",
                       "Telegram rejected the api_id/api_hash pair; copy both again from the same app at my.telegram.org."),
    "api_id_published_flood": ("این api_id به‌علت انتشار یا استفاده زیاد محدود شده است؛ در my.telegram.org یک برنامه تازه بساز و api_id/api_hash تازه را وارد کن.",
                               "This api_id is limited because it was published or heavily used; create a fresh app at my.telegram.org and enter its new api_id/api_hash."),
    "phone_invalid": ("تلگرام شماره را نپذیرفت؛ شماره حساب را با کد کشور و به شکل +98... وارد کن.",
                      "Telegram rejected the phone number; enter the account number with country code, e.g. +98..."),
    "phone_banned": ("تلگرام این شماره را مسدود کرده است؛ با این شماره ورود ممکن نیست.",
                     "Telegram has banned this phone number; sign-in with it is not possible."),
    "phone_flood": ("تلگرام برای این شماره درخواست کد را موقتاً محدود کرده است؛ مدتی صبر کن و بعد دوباره شروع کن.",
                    "Telegram temporarily limited code requests for this number; wait, then start again."),
    "flood_wait": ("تلگرام موقتاً محدودیت گذاشته است؛ تا پایان زمان اعلام‌شده صبر کن و دوباره شروع کن.",
                   "Telegram temporarily rate-limited this sign-in; wait for the shown period, then start again."),
    "code_invalid": ("کد ورود درست نیست؛ آخرین کد دریافتی تلگرام را وارد کن.",
                     "The login code is wrong; enter the latest code from Telegram."),
    "code_expired": ("کد ورود منقضی شده است؛ دوباره شروع کن تا کد تازه بیاید.",
                     "The login code expired; start again to receive a fresh code."),
    "password_invalid": ("رمز دومرحله‌ای درست نیست؛ رمز 2FA حساب را بررسی کن.",
                         "The two-step password is wrong; check the account 2FA password."),
    "network_unavailable": ("اتصال واسطه به تلگرام برقرار نشد؛ کمی بعد دوباره تلاش کن.",
                            "The broker could not connect to Telegram; try again shortly."),
    "dc_migration": ("تلگرام حساب را به دیتاسنتر دیگری منتقل کرد؛ واسطه روی دیتاسنتر تازه دوباره تلاش می‌کند. اگر باز هم آمد، دوباره شروع کن.",
                     "Telegram migrated the account to another data center; the broker retries on the new DC. If it repeats, start again."),
    "api_credentials_empty": ("api_id یا api_hash خالی رسید؛ هر دو را از my.telegram.org دوباره وارد کن.",
                              "api_id or api_hash arrived empty; enter both again from my.telegram.org."),
    "proxy_invalid": ("پروکسی خروجی واسطه معتبر نیست؛ این خطای اطلاعات حساب تو نیست. کمی بعد دوباره شروع کن.",
                      "The broker egress proxy is invalid; this is not your account input. Start again later."),
    "dc_unavailable": ("دیتاسنتر تلگرام برای این حساب پیدا نشد؛ دوباره شروع کن تا نشست تازه ساخته شود.",
                       "Telegram's data center for this account was not found; start again to create a fresh session."),
    "unavailable": ("واسطه حساب در دسترس نیست؛ دوباره تلاش کن.",
                    "The account broker is unavailable; try again."),
}


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _unb64url(value) -> bytes:
    if not isinstance(value, str) or not value or len(value) > MAX_ENVELOPE_BYTES:
        raise ValueError("bad base64url")
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _digits(text) -> str:
    return str(text or "").translate(str.maketrans(
        "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))


def _normalize_phone(value) -> str:
    phone = "".join(_digits(value).split()).replace("-", "").replace("(", "").replace(")", "")
    if phone.startswith("00"):
        phone = "+" + phone[2:]
    return phone


def classify_telegram_error(exc: Exception, stage: str | None = None) -> tuple[str, dict]:
    """Map Telethon/network errors to safe codes; never return raw text.

    Only the exception class, a strictly-shaped Telegram RPC message
    (``[A-Z0-9_]+``), its numeric RPC code, category, stage, wait
    seconds, an allowlisted message template, a safe subcategory,
    validation field/rule when known, and stack function names are
    exposed/logged.  Raw exception text/args are never returned: the
    template is chosen from a fixed allowlist after matching a known
    Telethon message shape, with every variable part redacted.
    """
    import re
    name = type(exc).__name__
    raw_message = str(exc) if isinstance(exc, ValueError) else ""
    subcategory = None
    message_template = None
    field = getattr(exc, "field", None)
    rule = getattr(exc, "rule", None)
    if not isinstance(field, str) or not re.fullmatch(r"[a-z_]{1,32}", field):
        field = None
    if not isinstance(rule, str) or not re.fullmatch(r"[a-z0-9_]{1,48}", rule):
        rule = None
    value_error_map = (
        (r"Request was unsuccessful \d+ time\(s\)", "dc_migration",
         "request_unsuccessful_after_dc_migration",
         "Request was unsuccessful {n} time(s)"),
        (r"Your API ID or Hash cannot be empty or None\..*",
         "api_credentials_empty", "api_id_or_hash_empty",
         "Your API ID or Hash cannot be empty or None."),
        (r"Unknown proxy protocol type: .*", "proxy_invalid",
         "unknown_proxy_protocol", "Unknown proxy protocol type: {redacted}"),
        (r"Failed to get DC \d+ \(cdn = (?:True|False)\)", "dc_unavailable",
         "dc_not_found", "Failed to get DC {dc} (cdn = {cdn})"),
        (r"No phone number or bot token provided\.", "phone_invalid",
         "phone_missing", "No phone number or bot token provided."),
        (r"You also need to provide a phone_code_hash\.", "code_expired",
         "phone_code_hash_missing",
         "You also need to provide a phone_code_hash."),
    )
    value_error_code = None
    if name == "ValueError":
        for pattern, code, sub, template in value_error_map:
            if re.fullmatch(pattern, raw_message, flags=re.DOTALL):
                value_error_code, subcategory, message_template = code, sub, template
                break
        if value_error_code is None:
            subcategory = "unrecognized_value_error"
            message_template = "{redacted}"
    wait = getattr(exc, "seconds", None)
    rpc_message = getattr(exc, "message", None)
    if not isinstance(rpc_message, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]{2,63}", rpc_message):
        rpc_message = None
    rpc_code = getattr(exc, "code", None)
    if not isinstance(rpc_code, int) or isinstance(rpc_code, bool):
        rpc_code = None
    mapping = {
        "ApiIdInvalidError": "api_id_invalid",
        "ConnectionApiIdInvalidError": "api_id_invalid",
        "ApiIdPublishedFloodError": "api_id_published_flood",
        "PhoneNumberInvalidError": "phone_invalid",
        "PhoneNumberUnoccupiedError": "phone_invalid",
        "PhoneNotOccupiedError": "phone_invalid",
        "PhoneNumberBannedError": "phone_banned",
        "PhoneNumberFloodError": "phone_flood",
        "PhonePasswordFloodError": "phone_flood",
        "FloodWaitError": "flood_wait",
        "FloodPremiumWaitError": "flood_wait",
        "FloodTestPhoneWaitError": "flood_wait",
        "SlowModeWaitError": "flood_wait",
        "PhoneCodeInvalidError": "code_invalid",
        "CodeInvalidError": "code_invalid",
        "CodeEmptyError": "code_invalid",
        "PhoneCodeEmptyError": "code_invalid",
        "CodeHashInvalidError": "code_expired",
        "PhoneCodeHashEmptyError": "code_expired",
        "PhoneCodeExpiredError": "code_expired",
        "PhoneHashExpiredError": "code_expired",
        "PasswordHashInvalidError": "password_invalid",
        "PasswordEmptyError": "password_invalid",
        "PasswordMissingError": "password_invalid",
        "SessionPasswordNeededError": "session_password_needed",
        "AuthRestartError": "auth_restart",
        "AuthKeyInvalidError": "auth_key_invalid",
        "AuthKeyUnregisteredError": "auth_key_invalid",
        "AuthKeyDuplicatedError": "auth_key_invalid",
        "SessionExpiredError": "auth_key_invalid",
        "SessionRevokedError": "auth_key_invalid",
        "SendCodeUnavailableError": "send_code_unavailable",
        "UpdateAppToLoginError": "update_app_to_login",
        "PhoneNumberAppSignupForbiddenError": "update_app_to_login",
        "TimedOutError": "network_unavailable",
        "TimedoutError": "network_unavailable",
        "BotResponseTimeoutError": "network_unavailable",
        "ServerError": "network_unavailable",
        "RpcCallFailError": "network_unavailable",
        "RpcMcgetFailError": "network_unavailable",
        "InterdcCallErrorError": "network_unavailable",
        "NetworkMigrateError": "dc_migration",
        "PhoneMigrateError": "dc_migration",
        "UserMigrateError": "dc_migration",
        "IncompleteReadError": "network_unavailable",
        "ConnectionError": "network_unavailable",
        "ConnectionResetError": "network_unavailable",
        "ConnectionAbortedError": "network_unavailable",
        "BrokenPipeError": "network_unavailable",
        "EOFError": "network_unavailable",
        "TimeoutError": "network_unavailable",
        "asyncio.TimeoutError": "network_unavailable",
        "CancelledError": "network_unavailable",
        "OSError": "network_unavailable",
    }
    rpc_mapping = {
        "API_ID_INVALID": "api_id_invalid",
        "API_ID_PUBLISHED_FLOOD": "api_id_published_flood",
        "PHONE_NUMBER_INVALID": "phone_invalid",
        "PHONE_NUMBER_UNOCCUPIED": "phone_invalid",
        "PHONE_NUMBER_BANNED": "phone_banned",
        "PHONE_NUMBER_FLOOD": "phone_flood",
        "PHONE_PASSWORD_FLOOD": "phone_flood",
        "PHONE_CODE_INVALID": "code_invalid",
        "PHONE_CODE_EXPIRED": "code_expired",
        "PHONE_HASH_EXPIRED": "code_expired",
        "PASSWORD_HASH_INVALID": "password_invalid",
        "SESSION_PASSWORD_NEEDED": "session_password_needed",
        "AUTH_RESTART": "auth_restart",
        "AUTH_KEY_INVALID": "auth_key_invalid",
        "AUTH_KEY_UNREGISTERED": "auth_key_invalid",
        "SEND_CODE_UNAVAILABLE": "send_code_unavailable",
        "UPDATE_APP_TO_LOGIN": "update_app_to_login",
    }
    error_code = value_error_code or mapping.get(name) or rpc_mapping.get(rpc_message or "")
    if error_code is None and rpc_message and rpc_message.startswith("FLOOD_WAIT"):
        error_code = "flood_wait"
    if error_code is None:
        error_code = "telegram_unknown"
    category = ("network" if error_code in ("network_unavailable", "dc_migration", "proxy_invalid", "dc_unavailable") else
                "input" if error_code in ("api_credentials_empty",) else
                "rate_limit" if error_code in ("flood_wait", "phone_flood", "api_id_published_flood") else
                "auth" if rpc_message or name.endswith("Error") else "unknown")
    diagnostic = {"error_class": name, "category": category}
    if stage:
        diagnostic["stage"] = stage
    if rpc_code is not None:
        diagnostic["rpc_code"] = rpc_code
    if rpc_message:
        diagnostic["rpc_message"] = rpc_message
    if isinstance(wait, (int, float)) and wait > 0:
        diagnostic["wait_seconds"] = int(wait)
    if subcategory:
        diagnostic["subcategory"] = subcategory
    if message_template:
        diagnostic["message_template"] = message_template
    if field:
        diagnostic["field"] = field
    if rule:
        diagnostic["rule"] = rule
    frames = []
    for frame in traceback.extract_tb(exc.__traceback__)[-6:]:
        module = Path(frame.filename).stem
        if re.fullmatch(r"[A-Za-z0-9_]{1,64}", module) and re.fullmatch(r"[A-Za-z0-9_<>]{1,64}", frame.name):
            frames.append(f"{module}.{frame.name}")
    if frames:
        diagnostic["stack_functions"] = frames
    diagnostic["diagnostic_code"] = ":".join(
        str(x) for x in (stage or "setup", error_code, name,
                         subcategory or rpc_message or rpc_code or category))
    return error_code, diagnostic

def _validation(field: str, rule: str) -> ValidationError:
    exc = ValidationError(f"{field} invalid", "Check the field and try again.")
    exc.field = field
    exc.rule = rule
    return exc


def normalize_code(code) -> str:
    return "".join(str(code or "").split()).replace("-", "").upper()


def _atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.parent.chmod(0o700)
    except OSError:
        pass
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    _chmod(tmp, 0o600)
    os.replace(tmp, path)
    _chmod(path, 0o600)


def encrypt_envelope(public_jwk: dict, request_id: str, step: str,
                     plaintext: dict) -> dict:
    """Reference encryptor (tests / Space-builder verification).

    Mirrors exactly what the Space must do with WebCrypto.
    """
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    numbers = rsa.RSAPublicNumbers(
        int.from_bytes(_unb64url(public_jwk["e"]), "big"),
        int.from_bytes(_unb64url(public_jwk["n"]), "big"))
    public_key = numbers.public_key()
    aes_key = AESGCM.generate_key(256)
    iv = os.urandom(12)
    ciphertext = AESGCM(aes_key).encrypt(
        iv, json.dumps(plaintext, ensure_ascii=False).encode(),
        f"{request_id}:{step}".encode())
    wrapped = public_key.encrypt(aes_key, padding.OAEP(
        mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(),
        label=None))
    return {"v": 1, "request_id": request_id, "step": step,
            "wrapped_key": _b64url(wrapped), "iv": _b64url(iv),
            "ciphertext": _b64url(ciphertext)}


class TelethonLoginAdapter:
    """Real staged Telethon login; one short-lived client per step.

    Each method returns ``{"next_step": ..., "phone_code_hash": ...,
    "account_id": ...}`` and raises on failure without leaking input.
    """

    def __init__(self, broker: Broker):
        self.broker = broker

    def _run(self, api_id, api_hash, go, *, dispatched=None):
        from telethon import TelegramClient

        async def main():
            client = TelegramClient(
                str(self.broker._session_base), api_id, api_hash,
                **telegram_client_kwargs())
            try:
                await client.connect()
                return await go(client)
            finally:
                try:
                    await client.disconnect()
                finally:
                    for suffix in (".session", ".session-journal"):
                        _chmod(Path(str(self.broker._session_base) + suffix),
                               0o600)

        def run_once():
            # Bound each attempt well inside the bridge subprocess
            # timeout: Telethon connection retries alone can exceed it
            # (3 x 20s), and the safe pre-dispatch retry doubles that.
            return asyncio.run(asyncio.wait_for(main(), timeout=45))

        try:
            return run_once()
        except Exception as exc:
            code, _diag = classify_telegram_error(exc)
            # DC migration is the one dispatched-RPC retry that is safe:
            # Telegram rejected the request with Phone/Network/UserMigrate
            # (or, on old Telethon settings, the bare ValueError after
            # switching DC), so it was not processed on the old DC and
            # must be resent once on the new DC.  The session file now
            # points at the new DC, so a fresh client lands correctly.
            if code == "dc_migration":
                return run_once()
            # Retry only a transport failure before the login RPC was
            # dispatched.  Once send_code/sign_in may have reached
            # Telegram, an automatic retry could duplicate a code
            # request or login attempt and invite flood limits.
            if code != "network_unavailable" or (
                    dispatched is not None and dispatched.get("sent")):
                raise
            return run_once()

    def start(self, *, api_id, api_hash, phone):
        dispatched = {"sent": False}

        async def go(client):
            if await client.is_user_authorized():
                me = await client.get_me()
                return {"next_step": "done", "account_id": me.id}
            dispatched["sent"] = True
            sent = await client.send_code_request(phone)
            return {"next_step": "code",
                    "phone_code_hash": sent.phone_code_hash}

        return self._run(api_id, api_hash, go, dispatched=dispatched)

    def submit_code(self, *, api_id, api_hash, phone, phone_code_hash,
                    login_code):
        from telethon.errors import SessionPasswordNeededError

        dispatched = {"sent": False}

        async def go(client):
            try:
                dispatched["sent"] = True
                await client.sign_in(
                    phone, login_code, phone_code_hash=phone_code_hash)
            except SessionPasswordNeededError:
                return {"next_step": "password"}
            me = await client.get_me()
            return {"next_step": "done", "account_id": me.id}

        return self._run(api_id, api_hash, go, dispatched=dispatched)

    def submit_password(self, *, api_id, api_hash, password):
        dispatched = {"sent": False}

        async def go(client):
            dispatched["sent"] = True
            await client.sign_in(password=password)
            me = await client.get_me()
            return {"next_step": "done", "account_id": me.id}

        return self._run(api_id, api_hash, go, dispatched=dispatched)


class SetupRelay:
    """One active encrypted setup per broker root."""

    def __init__(self, root, *, login_adapter=None, clock=time.time):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            self.root.chmod(0o700)
        except OSError:
            pass
        self.clock = clock
        self.broker = Broker(self.root)
        self.adapter = login_adapter or TelethonLoginAdapter(self.broker)
        self.state_path = self.root / "setup_relay.json"
        self.key_path = self.root / "setup_relay_private.pem"
        self.pending_path = self.root / "setup_relay_pending.enc"
        self.pending_key_path = self.root / "setup_relay_pending.key"

    # -- state ---------------------------------------------------------
    def _load(self) -> dict:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save(self, state: dict) -> None:
        _atomic(self.state_path,
                json.dumps(state, ensure_ascii=False).encode())

    def _wipe(self) -> None:
        for path in (self.state_path, self.key_path, self.pending_path,
                     self.pending_key_path):
            path.unlink(missing_ok=True)

    def _save_pending(self, pending: dict) -> None:
        from cryptography.fernet import Fernet

        if self.pending_key_path.exists():
            key = self.pending_key_path.read_bytes().strip()
        else:
            key = Fernet.generate_key()
            _atomic(self.pending_key_path, key)
        _atomic(self.pending_path, Fernet(key).encrypt(
            json.dumps(pending, ensure_ascii=False).encode()))

    def _load_pending(self) -> dict:
        from cryptography.fernet import Fernet

        key = self.pending_key_path.read_bytes().strip()
        raw = Fernet(key).decrypt(self.pending_path.read_bytes())
        data = json.loads(raw.decode())
        if not isinstance(data, dict):
            raise ValueError("bad pending")
        return data

    def _active(self) -> tuple[dict | None, str | None]:
        """Return (state, error_code); wipes on expiry."""
        state = self._load()
        if not state or state.get("status") != "waiting":
            return None, "setup_not_active"
        if self.clock() >= float(state.get("expires_at") or 0):
            self._wipe()
            return None, "expired"
        return state, None

    @staticmethod
    def _payload(state: dict) -> dict:
        return {
            "ok": True,
            "version": 1,
            "request_id": state["request_id"],
            "public_key_jwk": state["public_key_jwk"],
            "code_hash": state["token_hash"],
            "stage": state["stage"],
            "expires_at": state["expires_at"],
            "encryption": {
                "scheme": "RSA-OAEP-256+A256GCM",
                "wrapped_key": "base64url RSA-OAEP(SHA-256,MGF1-SHA-256,label=null) of raw 32-byte AES key",
                "iv": "base64url 12 random bytes",
                "ciphertext": "base64url AES-256-GCM ciphertext+tag of UTF-8 JSON plaintext",
                "aad": "utf8(request_id + ':' + step)",
            },
            "steps": list(_STEPS),
            "plaintext_fields": {k: sorted(v) for k, v in _PLAINTEXT_FIELDS.items()},
        }

    def _failure(self, state: dict | None, error_code: str, *,
                 count_attempt: bool = True,
                 diagnostic: dict | None = None) -> dict:
        attempts_remaining = None
        next_step = "restart"
        if state is not None:
            if count_attempt:
                state["attempts"] = int(state.get("attempts") or 0) + 1
            attempts_remaining = max(
                0, MAX_ATTEMPTS - int(state.get("attempts") or 0))
            next_step = state.get("stage") or "restart"
            if int(state.get("attempts") or 0) >= MAX_ATTEMPTS:
                self._wipe()
                if diagnostic is not None:
                    diagnostic = {**diagnostic, "original_error_code": error_code}
                error_code = "attempts_exceeded"
                next_step = "restart"
                attempts_remaining = 0
            else:
                self._save(state)
        fa, en = _MESSAGES[error_code]
        if diagnostic and diagnostic.get("diagnostic_code"):
            fa += f" کد تشخیصی: {diagnostic['diagnostic_code']}"
            en += f" Diagnostic code: {diagnostic['diagnostic_code']}"
        if diagnostic and diagnostic.get("wait_seconds"):
            fa += f" ({diagnostic['wait_seconds']} ثانیه)"
            en += f" ({diagnostic['wait_seconds']} seconds)"
        result = {"ok": False, "error_code": error_code,
                  "next_step": next_step,
                  "attempts_remaining": attempts_remaining,
                  "message_fa": fa, "message_en": en}
        if diagnostic:
            result["diagnostic"] = diagnostic
        return result

    # -- API -----------------------------------------------------------
    def create(self, *, owner_id: int) -> tuple[dict, str]:
        """Create a fresh setup; returns (public payload, short code).

        The short code must go only to the exact owner's bot DM; it is
        never part of the payload the agent passes to the Space.  The
        payload carries only its SHA-256 ``code_hash``.
        """
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa

        if not isinstance(owner_id, int) or isinstance(owner_id, bool) \
                or owner_id <= 0:
            raise ValidationError("owner_id must be a positive integer.",
                                  "Register the exact owner first.")
        self._wipe()
        self.broker.discard_unauthenticated_session()
        private_key = rsa.generate_private_key(
            public_exponent=65537, key_size=3072)
        numbers = private_key.public_key().public_numbers()
        jwk = {
            "kty": "RSA", "use": "enc", "alg": "RSA-OAEP-256",
            "key_ops": ["encrypt"], "ext": True,
            "n": _b64url(numbers.n.to_bytes(
                (numbers.n.bit_length() + 7) // 8, "big")),
            "e": _b64url(numbers.e.to_bytes(
                (numbers.e.bit_length() + 7) // 8, "big")),
        }
        raw_code = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(12))
        short_code = "-".join(
            raw_code[i:i + 4] for i in range(0, 12, 4))
        now = self.clock()
        state = {
            "v": 1,
            "request_id": "setup_" + secrets.token_hex(8),
            "owner_id": owner_id,
            "token_hash": _hash(raw_code),
            "public_key_jwk": jwk,
            "stage": "credentials",
            "status": "waiting",
            "attempts": 0,
            "used_nonce_hashes": [],
            "created_at": now,
            "expires_at": now + TTL_SECONDS,
        }
        _atomic(self.key_path, private_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption()))
        self._save(state)
        return self._payload(state), short_code

    def payload(self) -> dict:
        state, error = self._active()
        if error:
            return self._failure(None, error, count_attempt=False)
        return self._payload(state)

    def status(self) -> dict:
        state, error = self._active()
        if error:
            return {"ok": True, "status": error, "stage": None,
                    "request_id": None, "expires_at": None,
                    "attempts_remaining": None}
        return {"ok": True, "status": "waiting", "stage": state["stage"],
                "request_id": state["request_id"],
                "expires_at": state["expires_at"],
                "attempts_remaining": max(
                    0, MAX_ATTEMPTS - int(state.get("attempts") or 0))}

    def cancel(self) -> dict:
        self._wipe()
        return {"ok": True, "status": "cancelled", "next_step": "restart"}

    def _decrypt(self, state: dict, envelope: dict) -> dict:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        private_key = serialization.load_pem_private_key(
            self.key_path.read_bytes(), password=None)
        aes_key = private_key.decrypt(_unb64url(envelope["wrapped_key"]),
                                      padding.OAEP(
                                          mgf=padding.MGF1(hashes.SHA256()),
                                          algorithm=hashes.SHA256(),
                                          label=None))
        if len(aes_key) != 32:
            raise ValueError("bad aes key")
        raw = AESGCM(aes_key).decrypt(
            _unb64url(envelope["iv"]), _unb64url(envelope["ciphertext"]),
            f"{state['request_id']}:{state['stage']}".encode())
        if len(raw) > MAX_ENVELOPE_BYTES:
            raise ValueError("plaintext too large")
        plaintext = json.loads(raw.decode("utf-8"))
        if not isinstance(plaintext, dict):
            raise ValueError("plaintext not object")
        return plaintext

    def submit(self, envelope) -> dict:
        """Accept one ciphertext envelope; return sanitized next step."""
        state, error = self._active()
        if error:
            return self._failure(None, error, count_attempt=False)
        if not isinstance(envelope, dict) \
                or set(envelope) != {"v", "request_id", "step",
                                     "wrapped_key", "iv", "ciphertext"} \
                or envelope.get("v") != 1 \
                or envelope.get("request_id") != state["request_id"]:
            return self._failure(state, "invalid_envelope")
        if envelope.get("step") != state["stage"]:
            return self._failure(state, "wrong_stage")
        try:
            plain = self._decrypt(state, envelope)
        except Exception:
            return self._failure(state, "invalid_envelope")
        stage = state["stage"]
        if set(plain) != _PLAINTEXT_FIELDS[stage] \
                or plain.get("v") != 1 \
                or plain.get("request_id") != state["request_id"] \
                or plain.get("step") != stage \
                or not isinstance(plain.get("nonce"), str) \
                or not (8 <= len(plain["nonce"]) <= 128):
            return self._failure(state, "invalid_envelope")
        nonce_hash = _hash(plain["nonce"])
        if nonce_hash in state.get("used_nonce_hashes", []):
            return self._failure(state, "invalid_envelope")
        state.setdefault("used_nonce_hashes", []).append(nonce_hash)
        if not hmac.compare_digest(
                str(state.get("token_hash") or ""),
                _hash(normalize_code(plain.get("code")))):
            return self._failure(state, "invalid_code")
        try:
            result = self._run_step(state, plain)
        except ValidationError as exc:
            field = getattr(exc, "field", None) or "input"
            rule = getattr(exc, "rule", None) or "invalid"
            return self._failure(state, "invalid_input",
                                 diagnostic={"stage": stage,
                                             "error_class": "ValidationError",
                                             "category": "input",
                                             "subcategory": f"{field}_{rule}",
                                             "field": field, "rule": rule,
                                             "message_template": "{field} invalid",
                                             "diagnostic_code": f"{stage}:invalid_input:ValidationError:{field}_{rule}"})
        except Exception as exc:
            error_code, diagnostic = classify_telegram_error(exc, stage)
            return self._failure(state, error_code, diagnostic=diagnostic)
        next_step = result.get("next_step")
        if next_step == "done":
            pending = result["pending"]
            self.broker.provision_account_locally(
                api_id=pending["api_id"], api_hash=pending["api_hash"],
                phone=pending["phone"],
                account_id=result.get("account_id"),
                actor_role="owner", actor_id=int(state["owner_id"]))
            request_id = state["request_id"]
            self._wipe()
            return {"ok": True, "request_id": request_id,
                    "next_step": "done", "stage": "done",
                    "attempts_remaining": max(
                        0, MAX_ATTEMPTS - int(state.get("attempts") or 0))}
        state["stage"] = next_step
        self._save(state)
        return {"ok": True, "request_id": state["request_id"],
                "next_step": next_step, "stage": next_step,
                "expires_at": state["expires_at"],
                "attempts_remaining": max(
                    0, MAX_ATTEMPTS - int(state.get("attempts") or 0))}

    def _run_step(self, state: dict, plain: dict) -> dict:
        stage = state["stage"]
        if stage == "credentials":
            try:
                api_id = int(_digits(plain.get("api_id")).strip())
            except Exception:
                raise _validation("api_id", "positive_integer")
            api_hash = str(plain.get("api_hash") or "").strip()
            phone = _normalize_phone(plain.get("phone"))
            if isinstance(plain.get("api_id"), bool) or api_id <= 0:
                raise _validation("api_id", "positive_integer")
            if not (8 <= len(api_hash) <= 256):
                raise _validation("api_hash", "length_8_256")
            if not _PHONE_RE.match(phone):
                raise _validation("phone", "international_format")
            result = self.adapter.start(
                api_id=api_id, api_hash=api_hash, phone=phone)
            pending = {"api_id": api_id, "api_hash": api_hash, "phone": phone,
                       "phone_code_hash": result.get("phone_code_hash")}
            if result.get("next_step") == "done":
                return {**result, "pending": pending}
            if result.get("next_step") != "code" \
                    or not pending["phone_code_hash"]:
                raise ValidationError("unexpected login step", "Restart setup.")
            self._save_pending(pending)
            return result
        pending = self._load_pending()
        if stage == "code":
            login_code = _digits(plain.get("login_code")).strip()
            if not (3 <= len(login_code) <= 16):
                raise _validation("login_code", "length_3_16")
            result = self.adapter.submit_code(
                api_id=pending["api_id"], api_hash=pending["api_hash"],
                phone=pending["phone"],
                phone_code_hash=pending.get("phone_code_hash"),
                login_code=login_code)
            if result.get("next_step") == "done":
                return {**result, "pending": pending}
            if result.get("next_step") != "password":
                raise ValidationError("unexpected login step", "Restart setup.")
            return result
        password = plain.get("password")
        if not isinstance(password, str) or not (1 <= len(password) <= 1024):
            raise _validation("password", "length_1_1024")
        result = self.adapter.submit_password(
            api_id=pending["api_id"], api_hash=pending["api_hash"],
            password=password)
        if result.get("next_step") != "done":
            raise ValidationError("unexpected login step", "Restart setup.")
        return {**result, "pending": pending}


def main(argv=None) -> int:
    """Isolated relay CLI; bridge code is the only intended caller.

    ``create`` prints ``{"payload": ..., "short_code": ...}`` on stdout
    for bridge code to DM the code and return only the payload to the
    agent.  ``submit`` reads the envelope JSON from stdin (never argv)
    and prints only the sanitized result.
    """
    parser = argparse.ArgumentParser(prog="account_setup_relay")
    parser.add_argument("--root", required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create")
    create.add_argument("--owner-id", type=int, required=True)
    sub.add_parser("payload")
    sub.add_parser("status")
    sub.add_parser("cancel")
    sub.add_parser("submit")
    args = parser.parse_args(argv)
    relay = SetupRelay(Path(args.root))
    try:
        if args.command == "create":
            payload, short_code = relay.create(owner_id=args.owner_id)
            print(json.dumps({"payload": payload, "short_code": short_code},
                             ensure_ascii=False))
            return 0
        if args.command == "payload":
            result = relay.payload()
        elif args.command == "status":
            result = relay.status()
        elif args.command == "cancel":
            result = relay.cancel()
        else:  # submit: envelope via stdin only, never logged
            raw = sys.stdin.read(MAX_ENVELOPE_BYTES + 1)
            if len(raw) > MAX_ENVELOPE_BYTES:
                result = relay._failure(
                    relay._load() or None, "invalid_envelope")
            else:
                try:
                    envelope = json.loads(raw or "{}")
                except Exception:
                    envelope = None
                result = relay.submit(envelope)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result.get("ok") else 2
    except Exception:
        fa, en = _MESSAGES["unavailable"]
        print(json.dumps({"ok": False, "error_code": "unavailable",
                          "next_step": "restart",
                          "message_fa": fa, "message_en": en},
                         ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
