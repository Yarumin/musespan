# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Yarumin
"""Legacy one-time hosted Telegram account setup page (fallback only).

The primary setup route is the encrypted Muse Space relay
(``account_setup_relay.py``); this hosted page is kept only for an
explicitly configured legacy public base URL.

The page is served by this isolated process on the Muse computer.  It is
not Muse's native Secure Vault: the owner must treat the link as a
secret until it expires or is used.  Only a SHA-256 hash of the token is
stored.  Submitted values stay in this process and the isolated broker;
they are never returned to the bridge/model or written to logs.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from user_account_broker import (
    Broker, ValidationError, _PHONE_RE, _chmod, telegram_client_kwargs)

TOKEN_TTL_SECONDS = 600
MAX_ATTEMPTS = 5
MAX_BODY = 8192


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _atomic(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.parent.chmod(0o700)
    except OSError:
        pass
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    _chmod(tmp, 0o600)
    tmp.replace(path)
    _chmod(path, 0o600)


class SetupStore:
    def __init__(self, path: Path, clock=time.time):
        self.path = path
        self.clock = clock
        self.lock = threading.Lock()

    def load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def save(self, data: dict) -> None:
        _atomic(self.path, data)

    def issue(self, *, request_id: str, owner_id: int) -> str:
        token = secrets.token_urlsafe(32)
        with self.lock:
            self.save({
                "request_id": request_id,
                "owner_id": int(owner_id),
                "token_hash": _hash(token),
                "expires_at": self.clock() + TOKEN_TTL_SECONDS,
                "attempts": 0,
                "stage": "credentials",
                "status": "waiting",
            })
        return token

    def valid(self, token: str) -> dict | None:
        with self.lock:
            data = self.load()
            if not data or data.get("status") in ("completed", "invalidated"):
                return None
            if self.clock() >= float(data.get("expires_at") or 0):
                data["status"] = "expired"
                self.save(data)
                return None
            if int(data.get("attempts") or 0) >= MAX_ATTEMPTS:
                data["status"] = "invalidated"
                self.save(data)
                return None
            if not hmac.compare_digest(str(data.get("token_hash") or ""), _hash(token)):
                return None
            return dict(data)

    def update(self, **values) -> dict:
        with self.lock:
            data = self.load()
            data.update(values)
            self.save(data)
            return dict(data)

    def fail_attempt(self) -> dict:
        with self.lock:
            data = self.load()
            data["attempts"] = int(data.get("attempts") or 0) + 1
            if data["attempts"] >= MAX_ATTEMPTS:
                data["status"] = "invalidated"
            self.save(data)
            return dict(data)


class TelethonSetup:
    """Staged Telethon login; credentials/client exist only in memory."""

    def __init__(self, broker: Broker, owner_id: int):
        self.broker = broker
        self.owner_id = owner_id
        self.client = None
        self.api_id = None
        self.api_hash = None
        self.phone = None
        self.loop = asyncio.new_event_loop()

    def _run(self, coro):
        return self.loop.run_until_complete(coro)

    def start(self, api_id, api_hash, phone):
        try:
            api_id = int(api_id)
        except Exception:
            raise ValidationError("api_id must be a positive integer.", "Copy it from my.telegram.org.")
        if api_id <= 0 or not isinstance(api_hash, str) or len(api_hash) < 8:
            raise ValidationError("api_id/api_hash look invalid.", "Copy them from my.telegram.org.")
        if not isinstance(phone, str) or not _PHONE_RE.match(phone):
            raise ValidationError("phone must be international format (+...).", "Include the country code.")
        from telethon import TelegramClient

        self.api_id, self.api_hash, self.phone = api_id, api_hash, phone
        self.broker.discard_unauthenticated_session()
        self.client = TelegramClient(
            str(self.broker._session_base), api_id, api_hash,
            **telegram_client_kwargs())

        async def go():
            await self.client.connect()
            if await self.client.is_user_authorized():
                return "done"
            await self.client.send_code_request(phone)
            return "code"

        stage = self._run(go())
        return self._finish() if stage == "done" else {"stage": "code"}

    def submit_code(self, code):
        from telethon.errors import SessionPasswordNeededError

        async def go():
            try:
                await self.client.sign_in(self.phone, str(code or "").strip())
            except SessionPasswordNeededError:
                return "password"
            return "done"

        stage = self._run(go())
        return self._finish() if stage == "done" else {"stage": "password"}

    def submit_password(self, password):
        async def go():
            await self.client.sign_in(password=str(password or ""))
            return "done"

        self._run(go())
        return self._finish()

    def _finish(self):
        async def go():
            me = await self.client.get_me()
            await self.client.disconnect()
            return me.id

        account_id = self._run(go())
        for suffix in (".session", ".session-journal"):
            _chmod(Path(str(self.broker._session_base) + suffix), 0o600)
        self.broker.provision_account_locally(
            api_id=self.api_id, api_hash=self.api_hash, phone=self.phone,
            account_id=account_id, actor_role="owner", actor_id=self.owner_id)
        self.api_hash = self.phone = None
        return {"stage": "done"}

    def close(self):
        try:
            if self.client:
                self._run(self.client.disconnect())
        except Exception:
            pass
        self.api_hash = self.phone = None


PAGE = """<!doctype html><html lang="fa" dir="rtl"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>ورود امن حساب تلگرام</title>
<style>body{font-family:system-ui,sans-serif;background:#0f172a;color:#e5e7eb;margin:0;padding:24px}main{max-width:430px;margin:auto;background:#111827;border:1px solid #334155;border-radius:18px;padding:22px}label{display:block;margin:14px 0 6px}input{box-sizing:border-box;width:100%;padding:12px;border-radius:10px;border:1px solid #475569;background:#020617;color:#fff}button{width:100%;margin-top:18px;padding:13px;border:0;border-radius:10px;background:#229ed9;color:white;font-weight:700}#msg{white-space:pre-wrap;color:#fca5a5}.note{color:#94a3b8;line-height:1.7}</style>
<main><h2>🔐 ورود امن حساب تلگرام</h2>
<p class="note">این لینک یک‌بارمصرف و کوتاه‌عمر است. اطلاعات فقط به واسطه حساب روی همین Muse می‌رسد و در چت یا لاگ ذخیره نمی‌شود. این صفحه Secure Vault بومی Muse نیست.</p>
<form id="f"></form><p id="msg"></p></main>
<script>
const token=location.pathname.split('/').pop();let stage='credentials';
const fields={credentials:[['api_id','api_id','number'],['api_hash','api_hash','password'],['phone','شماره با کد کشور','tel']],
code:[['code','کد ورود تلگرام','one-time-code']],password:[['password','رمز دومرحله‌ای','password']]};
function render(){const f=document.getElementById('f');f.innerHTML='';
 for(const [n,l,t] of fields[stage]){f.insertAdjacentHTML('beforeend',`<label>${l}</label><input name="${n}" type="${t}" autocomplete="off" required>`)}
 f.insertAdjacentHTML('beforeend','<button>ادامه</button>');}
render();
document.getElementById('f').onsubmit=async e=>{e.preventDefault();const data=Object.fromEntries(new FormData(e.target));
 const r=await fetch(location.pathname,{method:'POST',headers:{'Content-Type':'application/json','X-Setup-CSRF':token},body:JSON.stringify({stage,...data})});
 const j=await r.json().catch(()=>({}));e.target.reset();
 if(j.stage==='done'){document.querySelector('main').innerHTML='<h2>✅ حساب متصل شد</h2><p>این لینک منقضی شد. به ربات برگرد.</p>';return}
 if(j.stage){stage=j.stage;render();document.getElementById('msg').textContent='';return}
 document.getElementById('msg').textContent=j.error||'انجام نشد؛ دوباره تلاش کن.'};
</script></html>"""


def make_handler(store: SetupStore, setup_factory):
    sessions = {}

    class Handler(BaseHTTPRequestHandler):
        server_version = "MuseAccountSetup"
        sys_version = ""

        def log_message(self, *_args):
            return

        def _token(self):
            parts = urlparse(self.path).path.strip("/").split("/")
            return parts[1] if len(parts) == 2 and parts[0] == "setup" else ""

        def _send(self, code, body, content_type="text/html; charset=utf-8"):
            raw = body.encode() if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if not store.valid(self._token()):
                return self._send(410, "<h2>این لینک منقضی شده است.</h2>")
            return self._send(200, PAGE)

        def do_POST(self):
            token = self._token()
            state = store.valid(token)
            origin = self.headers.get("Origin")
            host = self.headers.get("Host", "")
            if origin and urlparse(origin).netloc != host:
                return self._send(403, json.dumps({"error": "origin denied"}), "application/json")
            if not state or not hmac.compare_digest(self.headers.get("X-Setup-CSRF", ""), token):
                return self._send(410, json.dumps({"error": "این لینک منقضی شده است."}), "application/json")
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length < 0 or length > MAX_BODY:
                    raise ValueError("invalid body size")
                payload = json.loads(self.rfile.read(length) or b"{}")
                setup = sessions.get(state["request_id"])
                if setup is None:
                    setup = setup_factory(int(state["owner_id"]))
                    sessions[state["request_id"]] = setup
                stage = payload.get("stage")
                if stage == "credentials" and state.get("stage") == "credentials":
                    result = setup.start(payload.get("api_id"), payload.get("api_hash"), payload.get("phone"))
                elif stage == "code" and state.get("stage") == "code":
                    result = setup.submit_code(payload.get("code"))
                elif stage == "password" and state.get("stage") == "password":
                    result = setup.submit_password(payload.get("password"))
                else:
                    raise ValidationError("invalid setup stage", "Open a fresh setup link.")
            except Exception:
                failed = store.fail_attempt()
                if failed.get("status") == "invalidated":
                    setup = sessions.pop(state["request_id"], None)
                    if setup:
                        setup.close()
                return self._send(400, json.dumps({"error": "اطلاعات پذیرفته نشد؛ بررسی کن و دوباره تلاش کن."}, ensure_ascii=False), "application/json")
            if result.get("stage") == "done":
                store.update(stage="done", status="completed", completed_at=time.time())
                sessions.pop(state["request_id"], None)
            else:
                store.update(stage=result["stage"], status="waiting")
            return self._send(200, json.dumps(result), "application/json")

    return Handler


def serve(*, root: Path, state_path: Path, host: str, port: int):
    store = SetupStore(state_path)
    broker = Broker(root)
    handler = make_handler(store, lambda owner_id: TelethonSetup(broker, owner_id))
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.server_close()


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True)
    parser.add_argument("--state", required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--issue", action="store_true")
    parser.add_argument("--request-id", default="")
    parser.add_argument("--owner-id", type=int, default=0)
    args = parser.parse_args(argv)
    store = SetupStore(Path(args.state))
    if args.issue:
        print(store.issue(request_id=args.request_id, owner_id=args.owner_id))
        return 0
    serve(root=Path(args.root), state_path=Path(args.state), host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
