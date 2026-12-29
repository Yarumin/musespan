# NodBird — Telegram bridge for Muse

![NodBird — Telegram bridge for Muse: your DM, approved groups and selected chats](docs/assets/social-preview.png)

**English** · [پارسی](README-fa.md)

[![CI](https://github.com/Yarumin/nodbird/actions/workflows/ci.yml/badge.svg)](https://github.com/Yarumin/nodbird/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)
[![Release 1.1.0](https://img.shields.io/badge/release-1.1.0-brightgreen.svg)](https://github.com/Yarumin/nodbird/releases)
[![Core: standard library only](https://img.shields.io/badge/core-stdlib%20only-lightgrey.svg)](pyproject.toml)

Use your Muse personal agent from Telegram — in your own DM, approved
groups, and selected chats — while you decide who can reach it and what
needs your approval before it is sent.

**Try it:** download the [latest release](https://github.com/Yarumin/nodbird/releases),
give the ZIP to your Muse, and use the [one-prompt setup](#one-prompt-setup).
It starts closed: no owner, groups, or selected chats are enabled until you
approve them.

> Unofficial community project, not affiliated with Meta, Muse, or Telegram.
> It needs a Muse environment with the custom Telegram connector and secure
> credential flow.

## What it does

- Long-polls Telegram and queues authorized records for Muse.
- Separates owner, admin, group, channel, and selected-chat trust tiers.
- Keeps chat-scoped owner directives scoped to that chat and tier.
- Supports group modes, selected-chat behaviour/delivery settings, drafts,
  media, reactions, file-approval buttons, and destination actions.
- Multi-step tasks get one edited progress checklist. Ordinary chat and small instant requests get a direct reply with a typing indicator only.
- Includes `python3 -m bridge doctor` for local health checks.
- Deterministic UI is in Persian or English. On first owner `/start`,
  choose پارسی or English; Telegram `language_code` is not inferred.
  Change later in Settings or with `/language fa|en`.
- Bounded local context and media, with retention cleanup.
- Anti-spam and outgoing anti-loop limits bound abnormal non-owner floods;
  the exact owner is exempt from anti-spam.
- Keeps credentials in Muse's secure flow.

## Safety defaults

Fresh installs start in setup mode with no owner, no approved groups, and
`smart` behaviour + `draft` delivery. Direct selected-chat sending, ambient
or active group participation, Group Privacy changes, and Business rights
are explicit operator choices. Read [`SECURITY.md`](SECURITY.md) before
enabling them.

Selected chats can reply in the owner's register. The operator is
responsible for consent, disclosure, Telegram rules, and local law.

## Requirements

- A Muse environment with the custom Telegram connector and secure
  credential flow.
- Python 3.10+ on a Unix-oriented host.
- A Telegram bot created with BotFather.

## One-prompt setup

Give this repository or the release ZIP to your Muse with a prompt like:

> Install NodBird (the Telegram bridge for Muse, unofficial) in `~/workspace/telegram-bridge/`.
> Before doing anything, read `README.md`, `INSTALL.md`, `GUIDE.md`,
> `HOOK_AND_CRON.md`, and `AGENT_PROTOCOL.md` in full; do not handle any
> record or create any hook before reading them. Register the Telegram bot token only through Muse's
> secure custom-connector flow; never ask me to paste it in chat or write
> it to a file. Run `python3 run_tests.py`, verify access with
> `python3 -m bridge get-me`, and start in setup mode. When I message the
> bot, show me the recorded name and numeric Telegram ID in the Muse app
> and register me as owner only after my explicit confirmation. Keep
> groups and selected chats closed until I approve them.

## Manual quick start

1. Create a Telegram bot with BotFather.
2. Connect it through Muse's secure custom-connector flow as
   `custom.telegram`, host `api.telegram.org`, credential field
   `access_token`, placement `url_path_segment:/bot{}/`. Do not URL-encode
   the credential surrogate.
3. Copy this whole directory (including `ui_text.py`) into the Muse
   workspace, for example `~/workspace/telegram-bridge/`. Copying only
   `bridge.py` is not enough.
4. Run `python3 run_tests.py` and `python3 -m bridge doctor`.
5. Verify access with `python3 -m bridge get-me`.
6. Start in setup mode with `python3 -m bridge activate`.
7. Message the bot, confirm the recorded name and exact numeric Telegram
   ID in the Muse app, and only then register the owner.
8. Configure the processing chat, hook, and health check from
   [`HOOK_AND_CRON.md`](HOOK_AND_CRON.md); the warm processor waits
   with `wait-next --timeout 570` and returns to that wait after each
   batch of messages.
9. Enable only the groups and selected chats you intend to use.

Guides: [`GUIDE.md`](GUIDE.md), [`README-fa.md`](README-fa.md),
[`GUIDE-fa.md`](GUIDE-fa.md), and
[`HOOK_AND_CRON.md`](HOOK_AND_CRON.md).

## Architecture

```text
Telegram Bot API
      │ long polling
      ▼
bridge.py ── authorized queue ── Muse processing chat / hook
      ▲                              │
      └──────── reply, draft, reaction, or approved file ────────┘
```

The script enforces access tiers, queueing, modes, approvals, and
destination checks before the model composes a reply. For non-owner
records the model receives the record, relevant same-chat context, the
current mode directive, and applicable owner directives; the owner DM
is the owner's own Muse surface with its normal access.

## Limitations

Muse general memory and processing-chat history are shared across chats;
bridge context isolation is not absolute cognitive isolation.
`/clearcontext` clears bridge-stored context only. Natural-language owner
instructions still pass through the model. Live execution uses one
dispatcher, so heavy work can delay ordinary chat.

## Optional stored Telegram account

For tasks the bot cannot perform — for example reading a private group the
bot has not joined — the owner can optionally store a real Telegram account
behind an isolated broker. Selected chats always use Chat Automation first;
the stored account is a fallback for one exact, owner-approved task at a
time. There is no arbitrary MTProto access, no background scanning, and no
bulk operation. The canonical 79-action list is in
[`BROKER_PROTOCOL.md`](BROKER_PROTOCOL.md); setup and risks are
documented in [`SECURITY.md`](SECURITY.md) and
[`INSTALL.md`](INSTALL.md).

## Documentation

> **For the processing agent:** before the first run, read `GUIDE.md`,
> `HOOK_AND_CRON.md`, and `AGENT_PROTOCOL.md` in full. The warm
> processor waits with `wait-next --timeout 570` and returns to that
> wait after each batch of messages. Before any diagnosis, check the
> listener, queue, hook, and warm-processor logs.

| Document | Contents |
| --- | --- |
| [`INSTALL.md`](INSTALL.md) | Installation and account setup |
| [`GUIDE.md`](GUIDE.md) / [`GUIDE-fa.md`](GUIDE-fa.md) | User guide (English / پارسی) |
| [`SECURITY.md`](SECURITY.md) | Trust tiers, approvals, and stored-account risks |
| [`AGENT_PROTOCOL.md`](AGENT_PROTOCOL.md) | Protocol the Muse processing chat follows |
| [`BROKER_PROTOCOL.md`](BROKER_PROTOCOL.md) | Stored-account broker protocol (loaded on demand) |
| [`CHANGELOG.md`](CHANGELOG.md) | Release history |


## Brand assets

Logo, mascot, and banner live in [`docs/assets/`](docs/assets/):
[`logo.png`](docs/assets/logo.png), [`mascot.png`](docs/assets/mascot.png),
and [`social-preview.png`](docs/assets/social-preview.png) (the README banner and social preview).

## Support

If you run into a problem, report it in GitHub Issues with the exact
steps that led to it. Use Issues for feature requests too, without
private or sensitive data. For a security issue, follow
[`SECURITY.md`](SECURITY.md).

## Development

```bash
python3 run_tests.py
```

See [`CONTRIBUTING.md`](CONTRIBUTING.md),
[`CHANGELOG.md`](CHANGELOG.md), and
[`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).
