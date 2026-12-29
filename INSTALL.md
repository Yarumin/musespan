# Install and setup

Requirements: Muse environment, Python 3.10+, Unix-like runtime, and a
Telegram bot.

1. Create the bot with BotFather. For selected chats only, enable
   Secretary Mode. Keep Group Privacy on unless a group needs wider
   message visibility.
2. Connect the bot through Muse's secure custom-connector flow as
   `custom.telegram`, host `api.telegram.org`, credential field
   `access_token`, placement `url_path_segment:/bot{}/`. Do not URL-encode
   the credential surrogate. Never put the token in chat or a file.
3. Copy this whole directory into the Muse workspace, for example
   `~/workspace/telegram-bridge/`.
4. Run `python3 run_tests.py`, `python3 -m bridge doctor`, and
   `python3 -m bridge get-me`.
5. Start setup mode with `python3 -m bridge activate`.
6. Message the bot. In the Muse app, confirm the recorded name and exact
   numeric Telegram ID, then register the owner.
7. Configure the processing chat, hook, and health check from
   [`HOOK_AND_CRON-fa.md`](HOOK_AND_CRON-fa.md). Recovery must never reverse
   a deliberate off.
8. Enable only the groups and selected chats you intend to use.

Fresh installs use 90-day retention. On first owner `/start`, choose
پارسی or English; Telegram `language_code` is not inferred. Change later
in Settings or with `/language fa|en`.

## Optional stored Telegram account

Start in the bot: `/panel` → 👤 My Telegram account → ➕ Add Telegram
account, or `/account`, and confirm in the Muse chat; the agent
invokes the private Space `beginSetup` and shows its card/link there.
A private Space has no public URL: set `account_setup_space_url` only
if a real https URL exists and you want a 🔐 button in the owner DM
(without it, the DM carries the short code and says to open the Space
from the Muse chat). Never publish/share the Space to obtain a URL.
Secret entry happens only in that private Space (browser-encrypted to
the broker), never in Telegram. The agent must not present shell/pip
commands or an owner-ID placeholder as the normal setup route.

Manual operator recovery only (not the normal owner setup route):

```bash
python3 -m pip install "telethon>=1.36,<2" "cryptography>=42" "python-socks[asyncio]>=2,<3"
python3 user_account_broker.py --root state/user_account --owner-id <numeric-owner-id> setup
```

The broker honours `TELEGRAM_PROXY`/`ALL_PROXY`/`HTTPS_PROXY`/`HTTP_PROXY`
for MTProto (required on proxy-only egress such as Muse's VM).
Use your own api_id/api_hash from my.telegram.org. Selected chats use Chat
Automation first; the stored account is only for an exact approved task
Automation cannot do. Never copy or publish `state/user_account/`.
