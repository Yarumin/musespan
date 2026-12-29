# SPDX-License-Identifier: Apache-2.0
import hashlib
import importlib.util
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

HAS_CRYPTO = importlib.util.find_spec("cryptography") is not None

if HAS_CRYPTO:
    import account_setup_relay as relay_mod
    from account_setup_relay import SetupRelay, encrypt_envelope
    from user_account_broker import Broker

from bridge import Bridge

API_HASH = "0123456789abcdef0123456789abcdef"
PHONE = "+15550001111"
PASSWORD = "synthetic-2fa-password"


class FakeLogin:
    def __init__(self, direct_done=False):
        self.direct_done = direct_done
        self.calls = []

    def start(self, *, api_id, api_hash, phone):
        self.calls.append(("start", api_id, phone))
        assert api_hash == API_HASH
        if self.direct_done:
            return {"next_step": "done", "account_id": 4242}
        return {"next_step": "code", "phone_code_hash": "hash-1"}

    def submit_code(self, *, api_id, api_hash, phone, phone_code_hash,
                    login_code):
        self.calls.append(("code", login_code))
        assert phone_code_hash == "hash-1"
        if login_code != "12345":
            raise RuntimeError("bad code")
        return {"next_step": "password"}

    def submit_password(self, *, api_id, api_hash, password):
        self.calls.append(("password", password))
        if password != PASSWORD:
            raise RuntimeError("bad password")
        return {"next_step": "done", "account_id": 4242}


class FakeAPI:
    def __init__(self):
        self.calls = []

    def call(self, method, payload=None):
        self.calls.append((method, payload or {}))
        return {"message_id": len(self.calls)}


@unittest.skipUnless(HAS_CRYPTO, "cryptography is in the broker venv")
class RelayTests(unittest.TestCase):
    def make(self, tmp, fake=None, clock=None):
        self.clock = clock or [1000.0]
        return SetupRelay(Path(tmp) / "user_account",
                          login_adapter=fake or FakeLogin(),
                          clock=lambda: self.clock[0])

    def envelope(self, payload, code, step, nonce="nonce-0001", **fields):
        plain = {"v": 1, "request_id": payload["request_id"],
                 "step": step, "code": code, "nonce": nonce, **fields}
        return encrypt_envelope(payload["public_key_jwk"],
                                payload["request_id"], step, plain)

    def credentials(self, payload, code, nonce="nonce-0001"):
        return self.envelope(payload, code, "credentials", nonce,
                             api_id=12345, api_hash=API_HASH, phone=PHONE)

    def test_create_payload_hash_only_and_private_key_0600(self):
        with tempfile.TemporaryDirectory() as tmp:
            relay = self.make(tmp)
            payload, code = relay.create(owner_id=1001)
            self.assertNotIn(code, json.dumps(payload))
            self.assertNotIn(code.replace("-", ""), json.dumps(payload))
            # beginSetup contract: SHA-256 code_hash only, never the code.
            self.assertEqual(
                payload["code_hash"],
                hashlib.sha256(
                    code.replace("-", "").encode()).hexdigest())
            self.assertRegex(payload["code_hash"], r"^[0-9a-f]{64}$")
            self.assertEqual(payload["stage"], "credentials")
            self.assertEqual(payload["expires_at"], 1600.0)
            self.assertEqual(payload["public_key_jwk"]["kty"], "RSA")
            self.assertEqual(payload["public_key_jwk"]["alg"], "RSA-OAEP-256")
            state_raw = relay.state_path.read_text(encoding="utf-8")
            self.assertNotIn(code, state_raw)
            self.assertNotIn(code.replace("-", ""), state_raw)
            self.assertIn("token_hash", state_raw)
            mode = stat.S_IMODE(os.stat(relay.key_path).st_mode)
            self.assertEqual(mode, 0o600)
            self.assertEqual(relay.status()["status"], "waiting")
            self.assertEqual(relay.payload()["request_id"],
                             payload["request_id"])
            self.assertEqual(relay.payload()["code_hash"],
                             payload["code_hash"])

    def test_full_flow_done_single_use_no_plaintext_at_rest(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeLogin()
            relay = self.make(tmp, fake)
            payload, code = relay.create(owner_id=1001)
            result = relay.submit(self.credentials(payload, code))
            self.assertEqual(result["next_step"], "code")
            # Pending secrets are encrypted, never plaintext on disk.
            for path in relay.root.iterdir():
                if path.is_file() and path.suffix not in (".enc",):
                    raw = path.read_bytes()
                    for secret in (API_HASH, PHONE, code):
                        self.assertNotIn(secret.encode(), raw, path.name)
            self.assertNotIn(API_HASH.encode(),
                             relay.pending_path.read_bytes())
            wrong = relay.submit(self.envelope(
                payload, code, "code", "nonce-0002", login_code="99999"))
            self.assertFalse(wrong["ok"])
            self.assertEqual(wrong["error_code"], "telegram_unknown")
            self.assertIn("diagnostic_code", wrong["diagnostic"])
            self.assertIn(wrong["diagnostic"]["diagnostic_code"], wrong["message_fa"])
            self.assertEqual(wrong["next_step"], "code")
            result = relay.submit(self.envelope(
                payload, code, "code", "nonce-0003", login_code="12345"))
            self.assertEqual(result["next_step"], "password")
            result = relay.submit(self.envelope(
                payload, code, "password", "nonce-0004", password=PASSWORD))
            self.assertTrue(result["ok"])
            self.assertEqual(result["next_step"], "done")
            self.assertTrue(relay.broker.status()["configured"])
            for name in ("setup_relay.json", "setup_relay_private.pem",
                         "setup_relay_pending.enc",
                         "setup_relay_pending.key"):
                self.assertFalse((relay.root / name).exists(), name)
            replay = relay.submit(self.envelope(
                payload, code, "password", "nonce-0005", password=PASSWORD))
            self.assertFalse(replay["ok"])
            self.assertEqual(replay["error_code"], "setup_not_active")
            audit = (relay.root / "state.json").read_text(encoding="utf-8")
            for secret in (API_HASH, PHONE, PASSWORD, code, "12345"):
                self.assertNotIn(secret, audit)

    def test_specific_telegram_error_and_input_normalization(self):
        class ApiIdInvalidError(Exception):
            pass
        class RejectingLogin(FakeLogin):
            def start(self, **kw):
                raise ApiIdInvalidError("raw secret must not leak")
        with tempfile.TemporaryDirectory() as tmp:
            relay = self.make(tmp, RejectingLogin())
            payload, code = relay.create(owner_id=1001)
            result = relay.submit(self.envelope(
                payload, code, "credentials", "nonce-norm",
                api_id="۱۲۳۴۵", api_hash=" " + API_HASH + " ",
                phone="۰۰۹۸ ۹۱۲-۳۴۵-۶۷۸۹"))
            self.assertEqual(result["error_code"], "api_id_invalid")
            self.assertEqual(result["diagnostic"]["stage"], "credentials")
            self.assertEqual(result["diagnostic"]["error_class"],
                             "ApiIdInvalidError")
            self.assertNotIn("raw secret", json.dumps(result))

    def test_classify_all_auth_network_unknown_errors(self):
        cases = {
            "ApiIdInvalidError": "api_id_invalid",
            "ApiIdPublishedFloodError": "api_id_published_flood",
            "PhoneNumberInvalidError": "phone_invalid",
            "PhoneNumberBannedError": "phone_banned",
            "PhoneNumberFloodError": "phone_flood",
            "FloodWaitError": "flood_wait",
            "PhoneCodeInvalidError": "code_invalid",
            "PhoneCodeExpiredError": "code_expired",
            "PasswordHashInvalidError": "password_invalid",
            "SessionPasswordNeededError": "session_password_needed",
            "AuthRestartError": "auth_restart",
            "IncompleteReadError": "network_unavailable",
            "ConnectionResetError": "network_unavailable",
            "EOFError": "network_unavailable",
            "TimeoutError": "network_unavailable",
            "SomethingNewError": "telegram_unknown",
        }
        for class_name, expected in cases.items():
            exc = type(class_name, (Exception,), {})("secret text")
            exc.code = 400
            exc.message = "SOME_RPC_MESSAGE"
            if class_name == "FloodWaitError":
                exc.seconds = 42
            code, diag = relay_mod.classify_telegram_error(exc, "credentials")
            self.assertEqual(code, expected, class_name)
            self.assertEqual(diag["stage"], "credentials")
            self.assertEqual(diag["error_class"], class_name)
            self.assertEqual(diag["rpc_code"], 400)
            self.assertEqual(diag["rpc_message"], "SOME_RPC_MESSAGE")
            self.assertIn(class_name, diag["diagnostic_code"])
            self.assertNotIn("secret", json.dumps(diag))
        # Unsafe RPC message text is dropped, never logged/shown.
        exc = type("WeirdError", (Exception,), {})()
        exc.message = "phone +98912 secret"
        _code, diag = relay_mod.classify_telegram_error(exc, "code")
        self.assertNotIn("rpc_message", diag)
        self.assertNotIn("98912", json.dumps(diag))


    def test_value_error_subcategories_and_dc_migration_retry(self):
        cases = [
            (ValueError("Request was unsuccessful 1 time(s)"),
             "dc_migration", "request_unsuccessful_after_dc_migration"),
            (ValueError("Your API ID or Hash cannot be empty or None. "
                        "Refer to telethon.rtfd.io for more information."),
             "api_credentials_empty", "api_id_or_hash_empty"),
            (ValueError("Unknown proxy protocol type: secretproxy"),
             "proxy_invalid", "unknown_proxy_protocol"),
            (ValueError("Failed to get DC 4 (cdn = False)"),
             "dc_unavailable", "dc_not_found"),
            (ValueError("something with +989120000000 secret"),
             "telegram_unknown", "unrecognized_value_error"),
        ]
        for exc, expected, subcategory in cases:
            try:
                raise exc
            except ValueError as caught:
                code, diag = relay_mod.classify_telegram_error(
                    caught, "credentials")
            self.assertEqual(code, expected)
            self.assertEqual(diag["subcategory"], subcategory)
            self.assertIn("message_template", diag)
            self.assertTrue(diag["stack_functions"])
            self.assertNotIn("secret", json.dumps(diag))
            self.assertNotIn("98912", json.dumps(diag))

        # Adapter: a migrate rejection was not processed on the old DC,
        # so exactly one resend on the new DC is safe and required.
        import types
        calls = {"clients": 0, "send_code": 0}
        class FakeSent:
            phone_code_hash = "hash-dc"
        class MigratingClient:
            def __init__(self, *args, **kwargs):
                calls["clients"] += 1
                self.assert_kwargs = kwargs
            async def connect(self):
                pass
            async def disconnect(self):
                pass
            async def is_user_authorized(self):
                return False
            async def send_code_request(self, phone):
                calls["send_code"] += 1
                if calls["send_code"] == 1:
                    raise ValueError("Request was unsuccessful 1 time(s)")
                return FakeSent()
        fake_telethon = types.ModuleType("telethon")
        fake_telethon.TelegramClient = MigratingClient
        with tempfile.TemporaryDirectory() as tmp:
            relay = self.make(tmp)
            adapter = relay_mod.TelethonLoginAdapter(relay.broker)
            env = {"HTTPS_PROXY": "http://user:pass@proxy.example:3128"}
            with patch.dict(sys.modules, {"telethon": fake_telethon}), \
                    patch.dict(os.environ, env, clear=True), \
                    patch("user_account_broker._module_available",
                          return_value=True):
                result = adapter.start(
                    api_id=12345, api_hash=API_HASH, phone=PHONE)
            self.assertEqual(result["next_step"], "code")
            self.assertEqual(calls, {"clients": 2, "send_code": 2})

    def test_telethon_adapter_uses_proxy_and_never_retries_sent_code(self):
        import types
        calls = {"clients": 0, "send_code": 0, "kwargs": []}

        class IncompleteReadError(Exception):
            pass

        class FakeSent:
            phone_code_hash = "hash-proxy"

        class FakeClient:
            def __init__(self, *args, **kwargs):
                calls["clients"] += 1
                calls["kwargs"].append(kwargs)

            async def connect(self):
                if calls["clients"] == 1:
                    raise IncompleteReadError("dropped before dispatch")

            async def disconnect(self):
                pass

            async def is_user_authorized(self):
                return False

            async def send_code_request(self, phone):
                calls["send_code"] += 1
                return FakeSent()

        fake_telethon = types.ModuleType("telethon")
        fake_telethon.TelegramClient = FakeClient
        with tempfile.TemporaryDirectory() as tmp:
            relay = self.make(tmp)
            adapter = relay_mod.TelethonLoginAdapter(relay.broker)
            env = {"HTTPS_PROXY": "http://user:pass@proxy.example:3128"}
            with patch.dict(sys.modules, {"telethon": fake_telethon}), \
                    patch.dict(os.environ, env, clear=True), \
                    patch("user_account_broker._module_available",
                          return_value=True):
                result = adapter.start(
                    api_id=12345, api_hash=API_HASH, phone=PHONE)
            self.assertEqual(result["next_step"], "code")
            self.assertEqual(calls["clients"], 2)  # connect retry only
            self.assertEqual(calls["send_code"], 1)
            self.assertEqual(calls["kwargs"][0]["proxy"]["addr"],
                             "proxy.example")
            self.assertEqual(calls["kwargs"][0]["request_retries"], 0)

            # Once send_code_request is dispatched, a lost response must
            # not trigger an automatic second code request.
            calls.update({"clients": 0, "send_code": 0, "kwargs": []})

            class DroppingClient(FakeClient):
                async def connect(self):
                    pass

                async def send_code_request(self, phone):
                    calls["send_code"] += 1
                    raise IncompleteReadError("response lost")

            fake_telethon.TelegramClient = DroppingClient
            with patch.dict(sys.modules, {"telethon": fake_telethon}), \
                    patch.dict(os.environ, env, clear=True), \
                    patch("user_account_broker._module_available",
                          return_value=True):
                with self.assertRaises(IncompleteReadError):
                    adapter.start(
                        api_id=12345, api_hash=API_HASH, phone=PHONE)
            self.assertEqual(calls["clients"], 1)
            self.assertEqual(calls["send_code"], 1)

    def test_direct_done_and_cancel(self):
        with tempfile.TemporaryDirectory() as tmp:
            relay = self.make(tmp, FakeLogin(direct_done=True))
            payload, code = relay.create(owner_id=1001)
            self.assertEqual(
                relay.submit(self.credentials(payload, code))["next_step"],
                "done")
            payload, _code = relay.create(owner_id=1001)
            self.assertEqual(relay.cancel()["status"], "cancelled")
            self.assertEqual(relay.status()["status"], "setup_not_active")

    def test_wrong_code_stage_tamper_nonce_and_attempt_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            relay = self.make(tmp)
            payload, code = relay.create(owner_id=1001)
            wrong_stage = relay.submit(self.envelope(
                payload, code, "code", "nonce-s001", login_code="12345"))
            self.assertEqual(wrong_stage["error_code"], "wrong_stage")
            bad_code = relay.submit(
                self.credentials(payload, "AAAA-AAAA-AAAA", "nonce-s002"))
            self.assertEqual(bad_code["error_code"], "invalid_code")
            env = self.credentials(payload, code, "nonce-s003")
            env["ciphertext"] = env["ciphertext"][:-4] + "AAAA"
            self.assertEqual(relay.submit(env)["error_code"],
                             "invalid_envelope")
            good = self.credentials(payload, code, "nonce-s004")
            self.assertEqual(relay.submit(good)["next_step"], "code")
            replay = relay.submit(self.envelope(
                payload, code, "code", "nonce-s004", login_code="12345"))
            self.assertEqual(replay["error_code"], "invalid_envelope")
            last = relay.submit(self.envelope(
                payload, "BBBB-BBBB-BBBB", "code", "nonce-s005",
                login_code="12345"))
            self.assertEqual(last["error_code"], "attempts_exceeded")
            self.assertEqual(last["next_step"], "restart")
            self.assertEqual(relay.status()["status"], "setup_not_active")
            self.assertFalse(relay.key_path.exists())

    def test_expiry_wipes_setup(self):
        with tempfile.TemporaryDirectory() as tmp:
            relay = self.make(tmp)
            payload, code = relay.create(owner_id=1001)
            self.clock[0] += relay_mod.TTL_SECONDS + 1
            result = relay.submit(self.credentials(payload, code))
            self.assertEqual(result["error_code"], "expired")
            self.assertFalse(relay.state_path.exists())
            self.assertFalse(relay.key_path.exists())

    def test_delete_logout_wipes_relay(self):
        with tempfile.TemporaryDirectory() as tmp:
            relay = self.make(tmp)
            relay.broker.provision_account_locally(
                api_id=12345, api_hash=API_HASH, phone=PHONE,
                account_id=4242, actor_role="owner", actor_id=1001)
            relay.create(owner_id=1001)
            logged_out = []

            class FakeClient:
                def logout(self):
                    logged_out.append(True)
                    return {"ok": True}

            broker = Broker(relay.root,
                            client_factory=lambda *a: FakeClient())
            result = broker.delete_account(
                revoke_session=True, actor_role="owner", actor_id=1001)
            self.assertTrue(result["ok"])
            self.assertFalse(result["revoke_failed"])
            self.assertEqual(logged_out, [True])
            for name in ("setup_relay.json", "setup_relay_private.pem",
                         "vault.enc", "state.json"):
                self.assertFalse((relay.root / name).exists(), name)


class BridgeRelayFlowTests(unittest.TestCase):
    def make_bridge(self, tmp, space_url=None):
        bridge = Bridge(Path(tmp), api=FakeAPI())
        bridge.update_config(lambda cfg: cfg.update({
            "owner_user_id": 1001, "admin_user_ids": [2002],
            "enabled": True, "account_setup_space_url": space_url}))
        bridge.queue_record({
            "id": "account-setup-confirmation:abc", "tier": "owner_private",
            "chat_id": 1001, "chat_type": "private", "from_id": 1001,
            "from_name": "Synthetic", "sender_role": "owner",
            "sender_is_bot": False, "text": "synthetic",
            "queued_at": 1, "date": 1})
        return bridge

    def fake_relay(self, bridge, submit_result=None):
        def call(op, **kwargs):
            if op == "create":
                return {"payload": {
                    "ok": True, "version": 1, "request_id": "setup_x",
                    "public_key_jwk": {"kty": "RSA", "n": "n", "e": "AQAB"},
                    "code_hash": "a" * 64,
                    "stage": "credentials", "expires_at": 9999999999},
                    "short_code": "ABCD-EFGH-JKLM"}
            if op == "submit":
                return submit_result or {"ok": True, "request_id": "setup_x",
                                         "next_step": "code",
                                         "expires_at": 9999999999}
            if op == "status":
                return {"ok": True, "status": "waiting",
                        "stage": "credentials", "request_id": "setup_x",
                        "expires_at": 9999999999, "attempts_remaining": 5}
            if op == "cancel":
                return {"ok": True, "status": "cancelled"}
            raise AssertionError(op)
        return patch.object(bridge, "_relay_call", side_effect=call)

    def test_create_dms_code_and_space_button_payload_has_no_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(
                tmp, "https://example.invalid/spaces/telegram-account-setup")
            with patch.object(bridge, "_prepare_account_setup_internal",
                              return_value={"ok": True}), \
                    patch.object(bridge, "_account_status_safe",
                                 return_value={"configured": False}), \
                    self.fake_relay(bridge):
                payload = bridge.account_setup_create(
                    "account-setup-confirmation:abc")
            self.assertNotIn("ABCD-EFGH-JKLM", json.dumps(payload))
            self.assertNotIn("ABCDEFGHJKLM", json.dumps(payload))
            self.assertEqual(payload["code_hash"], "a" * 64)
            self.assertEqual(payload["language"], "fa")
            self.assertEqual(payload["space_action"], "beginSetup")
            self.assertTrue(payload["code_delivered_to_owner_dm"])
            sends = [p for m, p in bridge.api.calls if m == "sendMessage"]
            self.assertEqual(len(sends), 1)
            self.assertIn("ABCD-EFGH-JKLM", sends[0]["text"])
            buttons = [b for row in sends[0]["reply_markup"]["inline_keyboard"]
                       for b in row]
            self.assertIn({"text": "🔐 ورود امن حساب",
                           "url": "https://example.invalid/spaces/"
                                  "telegram-account-setup"}, buttons)
            audit = (bridge.state / "audit.jsonl").read_text(encoding="utf-8")
            self.assertNotIn("ABCD-EFGH-JKLM", audit)
            self.assertNotIn("a" * 64, audit)
            state = bridge._account_setup_state()
            self.assertNotIn("a" * 64, json.dumps(state))
            self.assertNotIn("ABCD-EFGH-JKLM", json.dumps(state))
            self.assertEqual(state["relay_request_id"], "setup_x")

    def test_create_without_url_honest_space_message_en(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp, None)
            bridge.set_ui_language("en")
            with patch.object(bridge, "_prepare_account_setup_internal",
                              return_value={"ok": True}), \
                    patch.object(bridge, "_account_status_safe",
                                 return_value={"configured": False}), \
                    self.fake_relay(bridge):
                bridge.account_setup_create("account-setup-confirmation:abc")
            sends = [p for m, p in bridge.api.calls if m == "sendMessage"]
            self.assertIn("no public URL or Telegram button",
                          sends[0]["text"])
            self.assertIn("card/link is shown in the Muse chat",
                          sends[0]["text"])
            self.assertIn("ABCD-EFGH-JKLM", sends[0]["text"])
            buttons = [b for row in sends[0]["reply_markup"]["inline_keyboard"]
                       for b in row]
            self.assertFalse(any("url" in b for b in buttons))

    def test_create_without_url_honest_space_message_fa(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp, None)
            with patch.object(bridge, "_prepare_account_setup_internal",
                              return_value={"ok": True}), \
                    patch.object(bridge, "_account_status_safe",
                                 return_value={"configured": False}), \
                    self.fake_relay(bridge):
                payload = bridge.account_setup_create(
                    "account-setup-confirmation:abc")
            self.assertEqual(payload["code_hash"], "a" * 64)
            sends = [p for m, p in bridge.api.calls if m == "sendMessage"]
            self.assertIn("نشانی عمومی و دکمه تلگرامی ندارد",
                          sends[0]["text"])
            self.assertIn("کارت/پیوندش در چت Muse", sends[0]["text"])
            self.assertIn("ABCD-EFGH-JKLM", sends[0]["text"])
            buttons = [b for row in sends[0]["reply_markup"]["inline_keyboard"]
                       for b in row]
            self.assertFalse(any("url" in b for b in buttons))

    def test_submit_done_and_terminal_failure_dm_and_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp)
            bridge._write_account_setup_state({
                "request_id": "abc", "owner_id": 1001,
                "status": "secure_entry", "relay_request_id": "setup_x"})
            with self.fake_relay(bridge, {"ok": True,
                                          "request_id": "setup_x",
                                          "next_step": "done"}):
                result = bridge.account_setup_submit(
                    {"v": 1, "request_id": "setup_x", "step": "password",
                     "wrapped_key": "x", "iv": "y", "ciphertext": "z"})
            self.assertEqual(result["next_step"], "done")
            self.assertEqual(bridge._account_setup_state()["status"],
                             "completed")
            sends = [p["text"] for m, p in bridge.api.calls
                     if m == "sendMessage"]
            self.assertTrue(any("متصل شد" in t for t in sends))
            with self.fake_relay(bridge, {
                    "ok": False, "error_code": "expired",
                    "next_step": "restart"}):
                result = bridge.account_setup_submit(
                    {"v": 1, "request_id": "setup_x", "step": "code",
                     "wrapped_key": "x", "iv": "y", "ciphertext": "z"})
            self.assertFalse(result["ok"])
            sends = [p["text"] for m, p in bridge.api.calls
                     if m == "sendMessage"]
            self.assertTrue(any("کد باطل شد" in t for t in sends))
            audit = (bridge.state / "audit.jsonl").read_text(encoding="utf-8")
            self.assertNotIn("ciphertext", audit)

    def test_submit_subprocess_timeout_is_sanitized_retryable(self):
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp)
            bridge._write_account_setup_state({
                "request_id": "abc", "owner_id": 1001,
                "status": "secure_entry", "relay_request_id": "setup_x"})
            with patch.object(
                    bridge, "_relay_call",
                    side_effect=subprocess.TimeoutExpired("relay", 120)):
                result = bridge.account_setup_submit(
                    {"v": 1, "request_id": "setup_x", "step": "credentials",
                     "wrapped_key": "x", "iv": "y", "ciphertext": "z"})
            self.assertFalse(result["ok"])
            self.assertEqual(result["error_code"], "network_unavailable")
            self.assertEqual(result["next_step"], "credentials")
            self.assertIn("TimeoutExpired", result["diagnostic"]
                          ["diagnostic_code"])
            audit = (bridge.state / "audit.jsonl").read_text(encoding="utf-8")
            self.assertIn("account_setup_step_failed", audit)
            self.assertNotIn("ciphertext", audit)

    def test_admin_cannot_create_or_cancel(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp)
            bridge.queue_record({
                "id": "admin-req", "tier": "admin_private",
                "chat_id": 2002, "chat_type": "private", "from_id": 2002,
                "from_name": "Synthetic", "sender_role": "admin",
                "sender_is_bot": False, "text": "synthetic",
                "queued_at": 1, "date": 1})
            with self.assertRaises(ValueError):
                bridge.account_setup_create("admin-req")
            with self.assertRaises(ValueError):
                bridge.account_setup_cancel("admin-req")

    def test_owner_app_resend_without_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp)
            # Simulate confirmation record already handled/gone.
            bridge._write_account_setup_state({
                "request_id": "old", "owner_id": 1001,
                "status": "secure_entry", "relay_request_id": "setup_old"})
            with patch.object(bridge, "_prepare_account_setup_internal",
                              return_value={"ok": True}), \
                    patch.object(bridge, "_account_status_safe",
                                 return_value={"configured": False}), \
                    self.fake_relay(bridge):
                payload = bridge.account_setup_resend(owner_app=True)
            self.assertTrue(payload["resent"])
            self.assertTrue(payload["cancelled_previous"])
            self.assertEqual(payload["space_action"], "beginSetup")
            self.assertTrue(payload["code_delivered_to_owner_dm"])
            self.assertNotIn("ABCD-EFGH-JKLM", json.dumps(payload))
            sends = [p for m, p in bridge.api.calls if m == "sendMessage"]
            self.assertEqual(len(sends), 1)
            self.assertIn("ABCD-EFGH-JKLM", sends[0]["text"])
            audit = (bridge.state / "audit.jsonl").read_text(encoding="utf-8")
            self.assertIn("owner_app", audit)
            self.assertNotIn("ABCD-EFGH-JKLM", audit)

    def test_setup_requires_record_or_owner_app(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp)
            for fn in (bridge.account_setup_create,
                       bridge.account_setup_cancel,
                       bridge.account_setup_resend):
                with self.assertRaises(ValueError):
                    fn()
            # Admin record still cannot use owner-app route by itself:
            # record validation wins when a record-id is supplied.
            bridge.queue_record({
                "id": "admin-req2", "tier": "admin_private",
                "chat_id": 2002, "chat_type": "private", "from_id": 2002,
                "from_name": "Synthetic", "sender_role": "admin",
                "sender_is_bot": False, "text": "synthetic",
                "queued_at": 1, "date": 1})
            with self.assertRaises(ValueError):
                bridge.account_setup_resend("admin-req2", owner_app=True)


if __name__ == "__main__":
    unittest.main()
