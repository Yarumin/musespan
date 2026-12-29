# Third-party notices and prior art

This project is an independent implementation by Yarumin. No third-party
source code, prompt text, tests, or assets were copied into this
repository.

Before the 1.0.0 publication, public Muse Telegram bridge projects were
reviewed for general architecture and release practices. Generic ideas
that informed clean-room improvements in this release include lease
fencing for claimed queue records and a local doctor/health command.
Projects reviewed for prior art include:

- https://github.com/z1010223zero-pixel/telegram-muse-bridge (MIT)
- https://github.com/mohtagtry-create/muse-telegram-bridge (MIT)
- https://github.com/morinohikari/telegram-muse-bridge (MIT)
- https://github.com/sinahosa/muse-telegram-bridge (MIT)
- https://github.com/AZiPA/muse-telegram-bridge (MPL-2.0)
- https://github.com/twiceyuan/muse-telegram-connector (MIT)
- https://github.com/bni016/telegram-muse-bridge (MIT)
- https://github.com/deondevin9218-maker/muse-on-telegram

A second clean-room review looked at the Hermes Agent Telegram gateway
(https://github.com/NousResearch/hermes-agent, MIT) and public Telegram
userbot/self-bot projects for interaction patterns only. Distinctive
generic ideas implemented from that review include a central command
registry, editable paginated panel navigation with current-value markers,
confirmation cards with scope/expiry, tap-time button reauthorization,
grouped help, a keyed Persian/English UI catalog, and doctor
symptom/cause/fix reporting. No Hermes or userbot code, prompt text, UI
text, tests, or assets were copied; account-automation, presence
simulation, and strict conversational restrictions from those projects
were deliberately not adopted.

Features already present in this bridge before that review — trust
tiers, scoped owner directives, group modes, selected-chat
behaviour/delivery, drafts, file-approval buttons, media handling, and
bilingual documentation — remain Yarumin's implementation and are not
attributed to those projects.

If future contributions copy or adapt third-party material, the relevant
copyright and license notices must be added here and in the affected
files before merging.

- Telethon is an optional runtime dependency (MIT License), not vendored or
  copied. Generic clean-room userbot patterns were informed by prior review
  of Hermes/selfbot projects; Hikka (AGPL-3.0) was idea-only, with no code,
  text, or assets copied. Risky selfbot features such as always-online,
  deleted-media saving, enemy mode, mass spam, arbitrary code execution, and
  presence simulation were rejected.
