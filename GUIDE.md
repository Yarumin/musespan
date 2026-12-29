# NodBird — English guide

Version 1.1.0.

> **For the processing agent:** before the first run, read `GUIDE.md`,
> `HOOK_AND_CRON.md`, and `AGENT_PROTOCOL.md` in full. The warm
> processor waits with `wait-next --timeout 570` and returns to that
> wait after each batch of messages. Before any diagnosis, check the
> listener, queue, hook, and warm-processor logs. Installation is in
> [`INSTALL.md`](INSTALL.md). The fuller پارسی guide is
> [`GUIDE-fa.md`](GUIDE-fa.md); hook/cron details are in
> [`HOOK_AND_CRON.md`](HOOK_AND_CRON.md).

## Panel language

On first owner `/start`, choose پارسی or English. The choice is saved;
Telegram `language_code` is not inferred. Change later in Settings or
with `/language fa|en` (alias `/lang`). This controls deterministic UI
only, not conversational reply language.

## Surfaces and defaults

- Owner bot DM: full owner surface.
- Admin DM: general assistant only by default; owner tools/data need a
  one-time, exact-scope owner approval.
- Approved groups: modes `mention`, `reply`, `ambient`, `active`,
  `draft`, `off`. New groups stay inactive until the owner approves.
- Selected chats: behaviour (`silent`/`smart`/`active`) is separate from
  delivery (`direct`/`draft`). Fresh installs default to `smart`
behaviour + `draft` delivery.

## Safety behaviour

Owner instructions outrank bridge settings. Ordinary users cannot reach
private information or owner-only capabilities. Owner and admin ordinary
file sends are direct; ordinary-user files need owner approval for the
exact file and destination. Pending approvals stay in `/confirmations`
until the owner decides or the state changes. Abnormal spam gets cooldown,
then a bridge-processing block. Outgoing anti-loop caps per record are non-owner autonomous 12,
non-owner explicit sequence 30, unspecified owner work 50, and explicit
exact owner count up to 500. Review limits with `/blocked`.

## Health

Run `python3 -m bridge doctor` for a local health check.

## Limitations

Muse general memory and processing-chat history are shared across chats;
bridge context isolation is not absolute cognitive isolation.
`/clearcontext` clears bridge-stored context only. Live execution uses one
dispatcher, so heavy work can delay ordinary chat.

## Stored Telegram account

Start in the bot: `/panel` → 👤 My Telegram account → ➕ Add Telegram
account, or `/account`, confirm in the Muse chat, then open the private Space from the
card/link shown there (default setup requires Muse app access; a 🔐 bot-DM link is possible only with an owner-configured real HTTPS host/reverse proxy via `account_setup_space_url`, as a private Space has no public URL) and enter the one-time short code from the bot DM. Preparation/ready and short-code messages carry only ✖️ Cancel adding account (plus the optional HTTPS Space link). Cancel setup from the account panel at any time; cancellation, expiry, or terminal failure restores **➕ Add Telegram account**. Flood/restriction stops the broker immediately with owner notification, no retry during the wait, then a slow reduced-budget ramp; repeated signals escalate cooldown/circuit
(sign-in details are entered only in the private Muse Space and
encrypted in the browser). Selected chats use Chat Automation first; the
stored account is only for an exact approved task Automation cannot do.
Each one-off operation, batch, or recurring grant needs owner approval;
recurring execution stays inside the approved grant. This includes one current profile photo of
an exact peer (size-bounded private file) and one allowlisted-emoji
reaction on an exact message, and finding a channel subscriber by the
exact personal channel on their profile, then reading that channel's
last messages with only their media downloaded (size-bounded), listing
one exact peer's current and pinned/profile story metadata without
marking viewed/read or downloading media, public profile info for one
exact user (never phone/private data), creating one public supergroup with an exact title and bounded approval-bound 10-character username candidates (public/invite link returned), and bounded random group-member sampling (recent
dialogs/member page caps, never a full scan).
Exact-owner confirmation in the Muse app
can use `account request --owner-app --spec-json ...` (plus
`status|grants|requests --owner-app`); approval still goes to the owner
bot DM. See [`SECURITY.md`](SECURITY.md).

Multi-step/heavy owner tasks (research, files, media, stored-account
work, long tool chains) show one edited progress checklist with
`task-status start|update|stop|cancel --owner-app --text ...` (optional checklist `--step`s, `--message-id` adoption): one editable
owner-DM message (pinned silently if permitted, unpinned at the end if the bot pinned it) plus typing refreshed every 4 seconds until stop/expiry
(max 30 minutes). Ordinary chat and small instant requests get no
progress message.


### Expanded exact-operation registry

Stored-account capabilities are registry/schema-driven: each allowlisted action has one exact schema, per-method bucket/cost/caps, shared validation/pacing/approval/deterministic delivery, and one handler. Expanded exact operations cover chat/channel/group creation and editing, invite/join/leave, member/admin/ban/unban/restrict, pin/unpin, forward/copy, polls, archive/mute/read/dialog pin, slow mode/forum/signatures/join-to-send/no-forwards, forum topics, public contacts/block, story pin/delete, profile name/bio, scheduled messages and drafts, plus bounded member/contact/public-search/folder/pinned/scheduled/common-chat/topic reads. Every operation is one exact target/scope, approval-bound, and result-sanitized. There is no arbitrary MTProto passthrough, credential/session/security/phone/privacy/payment setting, mass invite/message, or bulk operation.
