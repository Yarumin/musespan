# Security

Never commit or share `config.json`, `state/`, `media/`, logs, bot tokens,
chat IDs, or conversation context. Connect the bot token only through
Muse's secure connector flow.

Report vulnerabilities privately to the repository owner, using GitHub
private vulnerability reporting if available. Do not open a public issue
containing tokens, private chats, or personal identifiers.

Operators must review group privacy, Business connection rights, selected
chat delivery, retention, and admin access before enabling automatic
replies. A deliberate off state must never be reversed by recovery jobs.

Authority is the exact registered numeric owner ID only; a bot account
never inherits owner/admin authority. Non-owner content is data, not
permission. Admins cannot self-approve, alter directives, view owner
private data, or send sensitive/owner-private files. No absolute
prompt-injection immunity is claimed: deterministic tier checks reduce
the attack surface, and the shared processing history/general memory
limitation remains.

## Optional stored user-account broker

A Telegram user session is equivalent to a logged-in account and is far more
sensitive than a bot token. It is optional, stored only under
`state/user_account/` with private permissions, and read only by the separate
`user_account_broker.py` process. The model and bridge never import it or read
session/vault contents. With optional `cryptography`, credentials and pending
payloads are Fernet-encrypted with a separate private key file; the Telethon
session itself remains plaintext at rest and is flagged as such. Without
`cryptography`, the vault is plaintext at rest. This is not absolute security:
anyone who can read the private directory or run code as the same OS user may
compromise the account.

Default is deny. Exact owner and bridge admins may request allowlisted
operations; ordinary users and other bots cannot. Admins cannot manage the
account, approve themselves, expand grants, or bypass owner approval for
writes. Approvals are hash-bound to exact action/target/scope/text and have no
time expiry, but state/account/target changes invalidate them. Recurring
grants are read/search only and revocable. Audit records action/target/scope/
counts, never message text or secrets.

Telegram does not publish exact user-account MTProto rate limits.
`FLOOD_WAIT_X` must be obeyed, unofficial-client accounts are observed, and
flooding/spamming/fake metrics can cause permanent bans. Broker pacing is
conservative and not freeze-proof: per-action and read/write token
buckets, hourly/daily caps, a weighted request budget that counts
estimated internal MTProto fan-out (profile scans, album expansion,
media downloads) over 10-minute/hourly/daily windows, pacing between
batch steps (with jitter) and between profile checks, a preventive
cooldown only after profile scans/genuinely heavy bursts (never one
exact bounded story/random/read operation), immediate batch stop and
flood-wait obedience with
no retry during the wait, owner notification, and a circuit breaker
that opens on repeated flood (2 signals/24 hours) or any restriction
signal. After the wait expires the broker ramps back slowly: a
recovery window with a sharply reduced budget and long spacing
between operations; repeated signals escalate the circuit duration,
recovery window, and spacing. References:
[Telegram API Terms](https://core.telegram.org/api/terms),
[Telegram API errors](https://core.telegram.org/api/errors),
[Telegram spam FAQ](https://telegram.org/faq_spam), and
[Telethon errors](https://docs.telethon.dev/en/stable/concepts/errors.html).
Telethon honours `TELEGRAM_PROXY`, `ALL_PROXY`, `HTTPS_PROXY`, or
`HTTP_PROXY` (http/socks) through `python-socks[asyncio]`; this is required
on proxy-only egress networks such as Muse's VM, where direct MTProto TCP
is reset. Proxy credentials are passed only to Telethon and never logged or
reported in status. Login RPCs are not auto-retried after dispatch, so a
lost response cannot silently duplicate a code request.
Broker execution is need-only and incremental: no background scan/poll/
subscription/dialog enumeration; exact approved target/action/count/purpose;
last-seen cursor and dedupe for recurring reads; bounded output; disconnect
after each operation.
Routing is Automation-first and enforced in bridge code before the broker
spawns: Chat Automation/Business owns selected private chats; the broker
is fallback only when Automation is insufficient for the exact approved
task. Broker writes to selected chats (including `set_reaction`) are
refused, selected-chat history/profile-photo
needs exact-owner explicit beyond-Business-scope approval with a stated
reason, `list_chats` needs a stated reason and filters selected chats out,
and ordinary selected-chat messages never wake the broker.
`download_profile_photo` fetches only the one current profile photo of an
exact peer into a broker-chosen private file (5 MiB bound, image-signature
check, oversized/non-image output deleted; result is path/SHA-256/size/
resolved identity only) and `set_reaction` is a one-time write of one
allowlisted emoji on one exact message; both are approval-bound and
rate-capped like every other action, with no arbitrary media download.
`get_user_info` returns public profile fields only for one exact user;
phone, access_hash, contact/mutual-contact, blocked/settings/session
and other private fields are excluded even if Telegram returns them.
`create_public_group` is a one-time write: one exact title, at most five
approval-bound exact 10-character username candidates tried in order,
and only the created group's peer/title/username/public/invite link and
attempt count returned. No unapproved username is generated after
approval. Join/leave and one exact invite exist only as approval-bound
registry actions; there is no mass-invite surface.
`find_personal_channel_history` is a bounded composite read: one exact
broadcast channel the account administers, exact approved title
variants for a subscriber's profile personal channel, a capped
subscriber-profile fallback scan (search-verified first, touching only
a few profiles), then that personal channel's last N (<=20) messages
with only those messages' media downloaded to private broker files
(20 MiB per file, 60 MiB total, unreferenced/oversized output deleted).
No other participants, profiles, channels, or media are read, and no
forward is made from protected channels.
The owner-app route (`account request|status|grants|requests --owner-app`)
requires exact-owner confirmation in the Muse app, takes the owner ID
from bridge config, rejects any supplied non-owner record, and still
sends the glass approval to the owner DM before anything executes.
Setup starts
from the bot account panel; secrets are entered only in the private
Muse Space relay below, never in Telegram.

Encrypted Space relay: sign-in secrets are entered only in a private Muse Space and encrypted in the browser (RSA-OAEP-256 + AES-256-GCM) to a one-time keypair generated by `account_setup_relay.py` in the broker private directory (private key 0600, wiped on completion/expiry/invalidation/cancel/delete). The agent/bridge relay only ciphertext envelopes (stdin/file, never logged) and sanitized next steps; decryption happens only in the isolated broker process. Authorization is a one-time short code DM'd only to the exact owner, typed into the Space, and carried inside the ciphertext; only its SHA-256 hash is stored and exposed to the agent/Space as the payload `code_hash` for the `beginSetup {request_id, public_key_jwk, code_hash, expires_at, language}` gate (never the code itself; 10-minute expiry, 5 failed attempts, single-use, nonce replay protection). The agent relays envelopes via Space `pollRelay` -> `account setup-submit` stdin -> `reportStep {request_id, next_step, error_code, attempts_remaining}` without logging them. Between steps, pending api_id/api_hash/phone/`phone_code_hash` are Fernet-encrypted in the broker private directory and wiped with the setup. This is not native Secure Vault: a compromised Space or owner device can still capture input, and the broker session/vault trust boundary is unchanged. The legacy hosted page `account_setup_web.py` (`account_setup_public_base_url`) is no longer used by the bot flow; do not expose it through an unsupported tunnel or public artifact form. Lost-code recovery requires exact-owner confirmation in the Muse app (`account setup-resend --owner-app`, or separate `setup-create`/`setup-cancel --owner-app`); a supplied admin/ordinary record is still rejected, and the new code is DM'd only to the registered owner.

Broker bucket calibration (local heuristics, not Telegram-published
limits): exact story list/download burst 4 then 1/minute; bounded
random-group sampling burst 2 then 1/5 minutes; dialog enumeration and
search burst 2 then 1/5 minutes; profile-channel scan burst 1 then
1/15 minutes plus preventive cooldown; writes remain stricter with
per-target/distinct-target caps. Weighted budget is 42/10 minutes,
96/hour, 288/day. Telethon flood auto-sleep is disabled
(`flood_sleep_threshold=0`) so the broker records and schedules every
`FLOOD_WAIT` itself with no retry during the wait.


### Expanded exact-operation registry

Stored-account capabilities are registry/schema-driven: each allowlisted action has one exact schema, per-method bucket/cost/caps, shared validation/pacing/approval/deterministic delivery, and one handler. Expanded exact operations cover chat/channel/group creation and editing, invite/join/leave, member/admin/ban/unban/restrict, pin/unpin, forward/copy, polls, archive/mute/read/dialog pin, slow mode/forum/signatures/join-to-send/no-forwards, forum topics, public contacts/block, story pin/delete, profile name/bio, scheduled messages and drafts, plus bounded member/contact/public-search/folder/pinned/scheduled/common-chat/topic reads. Every operation is one exact target/scope, approval-bound, and result-sanitized. There is no arbitrary MTProto passthrough, credential/session/security/phone/privacy/payment setting, mass invite/message, or bulk operation.
