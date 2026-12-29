# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Yarumin
"""Deterministic owner-UI text catalog and command registry.

This module is deliberately pure: it owns no bridge state and performs no
network or file access.  Conversational replies are not translated here;
``ui_language`` only controls deterministic panel/help/button/notice text.
"""

from __future__ import annotations

from typing import Any


REPOSITORY_URL = "https://github.com/Yarumin/nodbird"


def configured_language(value: Any) -> str | None:
    """Return an explicitly configured ``fa``/``en``; otherwise ``None``."""
    raw = str(value or "").strip().casefold().replace("_", "-")
    if raw in {"en", "english", "انگلیسی"} or raw.startswith("en-"):
        return "en"
    if raw in {"fa", "persian", "farsi", "پارسی"} or raw.startswith("fa-"):
        return "fa"
    return None


def normalize_language(value: Any) -> str:
    """Return ``fa`` or ``en``; unset/invalid falls back to Persian."""
    return configured_language(value) or "fa"


# Central command registry: one source for Telegram menus, grouped help,
# aliases, and owner-command discovery.  Authorization still happens in
# bridge.py from verified sender metadata; this table grants nothing.
COMMANDS: tuple[dict[str, Any], ...] = (
    {"name": "start", "group": "basic", "scopes": ("default", "private", "owner"), "fa": "شروع گفت‌وگوی خصوصی", "en": "Start the private chat"},
    {"name": "help", "group": "basic", "scopes": ("default", "private", "group", "owner"), "fa": "راهنما", "en": "Help"},
    {"name": "panel", "group": "basic", "scopes": ("owner", "admin"), "fa": "پنل کنترل", "en": "Control panel"},
    {"name": "status", "group": "basic", "scopes": ("owner", "admin"), "fa": "وضعیت اتصال", "en": "Connection status"},
    {"name": "account", "group": "access", "scopes": ("owner", "admin"), "fa": "👤 حساب تلگرام", "en": "👤 Telegram account"},
    {"name": "cancel", "group": "control", "scopes": ("owner", "admin"), "fa": "❌ لغو تسک جاری", "en": "❌ Cancel the current task"},
    {"name": "language", "group": "basic", "scopes": ("owner",), "aliases": ("lang",), "fa": "زبان پنل: پارسی یا English", "en": "Panel language: پارسی or English"},
    {"name": "pause", "group": "control", "scopes": ("owner",), "fa": "توقف موقت گروه و چت منتخب", "en": "Pause groups and selected chats"},
    {"name": "resume", "group": "control", "scopes": ("owner",), "fa": "ادامه گروه و چت منتخب", "en": "Resume groups and selected chats"},
    {"name": "on", "group": "control", "scopes": ("owner",), "fa": "روشن‌کردن ربات در تلگرام", "en": "Turn the bot on in Telegram"},
    {"name": "off", "group": "control", "scopes": ("owner",), "fa": "خاموش‌کردن کامل ربات", "en": "Turn the bot fully off"},
    {"name": "selected", "group": "selected", "scopes": ("owner",), "fa": "چت‌های منتخب و حالت هرکدام", "en": "Selected chats and their settings"},
    {"name": "mode", "group": "selected", "scopes": ("owner",), "fa": "رفتار پیش‌فرض چت منتخب", "en": "Default selected-chat behaviour"},
    {"name": "delivery", "group": "selected", "scopes": ("owner",), "fa": "تحویل پیش‌فرض چت منتخب", "en": "Default selected-chat delivery"},
    {"name": "chatmode", "group": "selected", "scopes": ("owner",), "fa": "حالت جداگانه هر چت منتخب", "en": "Per-selected-chat behaviour"},
    {"name": "chatdelivery", "group": "selected", "scopes": ("owner",), "fa": "تحویل جداگانه هر چت منتخب", "en": "Per-selected-chat delivery"},
    {"name": "drafts", "group": "selected", "scopes": ("owner",), "fa": "پیش‌نویس‌های در انتظار", "en": "Pending drafts"},
    {"name": "groups", "group": "groups", "scopes": ("owner",), "fa": "مدیریت گروه‌ها", "en": "Manage groups"},
    {"name": "destinations", "group": "groups", "scopes": ("owner",), "fa": "مقصدهای در دسترس", "en": "Available destinations"},
    {"name": "ask", "group": "groups", "scopes": ("group",), "fa": "پرسیدن سؤال از Muse", "en": "Ask Muse a question"},
    {"name": "groupmode", "group": "groups", "scopes": ("group",), "fa": "حالت پاسخ‌گویی گروه", "en": "Group reply mode"},
    {"name": "rules", "group": "groups", "scopes": ("group",), "fa": "قوانین اختصاصی گروه", "en": "Group-specific rules"},
    {"name": "setrules", "group": "groups", "scopes": ("group",), "fa": "ثبت قوانین اختصاصی گروه", "en": "Set group-specific rules"},
    {"name": "clearrules", "group": "groups", "scopes": ("group",), "fa": "حذف قوانین اختصاصی گروه", "en": "Clear group-specific rules"},
    {"name": "contexts", "group": "memory", "scopes": ("owner",), "aliases": ("context",), "fa": "حافظه ذخیره‌شده هر چت", "en": "Stored memory for each chat"},
    {"name": "clearcontext", "group": "memory", "scopes": ("private", "group", "owner"), "fa": "پاک‌کردن حافظه ذخیره‌شده", "en": "Clear stored memory"},
    {"name": "directives", "group": "memory", "scopes": ("owner",), "fa": "دستورهای پایدار مالک", "en": "Owner standing directives"},
    {"name": "admins", "group": "access", "scopes": ("owner",), "fa": "مدیریت ادمین‌ها", "en": "Manage admins"},
    {"name": "addadmin", "group": "access", "scopes": ("owner",), "fa": "افزودن ادمین با شناسه عددی", "en": "Add an admin by numeric ID"},
    {"name": "removeadmin", "group": "access", "scopes": ("owner",), "fa": "حذف ادمین با شناسه عددی", "en": "Remove an admin by numeric ID"},
    {"name": "privacy", "group": "access", "scopes": ("owner",), "fa": "قواعد حریم خصوصی", "en": "Privacy rules"},
    {"name": "confirmations", "group": "access", "scopes": ("owner",), "fa": "تأییدهای در انتظار", "en": "Pending confirmations"},
    {"name": "blocked", "group": "access", "scopes": ("owner",), "fa": "کاربران مسدود ضداسپم", "en": "Anti-spam blocked users"},
    {"name": "unblock", "group": "access", "scopes": ("owner",), "fa": "رفع مسدودی با شناسه عددی", "en": "Unblock by numeric ID"},
    {"name": "pin", "group": "tools", "scopes": ("owner",), "fa": "سنجاق‌کردن پیام ریپلای‌شده", "en": "Pin the replied-to message"},
    {"name": "unpin", "group": "tools", "scopes": ("owner",), "fa": "برداشتن سنجاق پیام ریپلای‌شده", "en": "Unpin the replied-to message"},
)

COMMAND_GROUPS = {
    "basic": {"fa": "اصلی", "en": "Basics"},
    "control": {"fa": "کنترل", "en": "Control"},
    "selected": {"fa": "چت‌های منتخب", "en": "Selected chats"},
    "groups": {"fa": "گروه‌ها و مقصدها", "en": "Groups and destinations"},
    "memory": {"fa": "حافظه و دستورها", "en": "Memory and directives"},
    "access": {"fa": "دسترسی و حریم خصوصی", "en": "Access and privacy"},
    "tools": {"fa": "ابزارها", "en": "Tools"},
}


UI_TEXT: dict[str, dict[str, str]] = {
    "fa": {
        "cancel": "✖️ لغو",
        "back_panel": "↩️ بازگشت به پنل",
        "refresh": "🔄 تازه‌سازی",
        "previous": "⬅️ قبلی",
        "next": "بعدی ➡️",
        "page": "📄 صفحه {page} از {pages}",
        "done": "انجام شد.",
        "panel": "پنل کنترل",
        "start_panel": "🎛 پنل کنترل",
        "start_text": "<b>سلام 👋</b>{status}",
        "start_paused": "\n⏸ گروه‌ها و چت‌های منتخب متوقف‌اند؛ این چت فعال است.",
        "start_off": "\n🔴 خاموش است.",
        "start_setup": "\n⚙️ راه‌اندازی کامل نیست.",
        "status": "📊 وضعیت",
        "help": "❓ راهنما",
        "repo_footer": '🔗 <a href="{url}">NodBird on GitHub</a>',
        "selected": "💬 چت‌های منتخب",
        "groups": "👥 گروه‌ها",
        "contexts": "🗂 حافظه چت‌ها",
        "directives": "📌 دستورهای مالک",
        "drafts": "✍️ پیش‌نویس‌ها",
        "destinations": "📍 مقصدها",
        "privacy": "🛡️ حریم خصوصی",
        "pause": "⏸ توقف گروه/منتخب",
        "resume": "▶️ ادامه گروه/منتخب",
        "turn_on": "🟢 روشن‌کردن",
        "turn_off": "🔴 خاموش‌کردن کامل",
        "language": "🌐 انتخاب زبان پنل",
        "settings": "⚙️ تنظیمات",
        "settings_title": "⚙️ تنظیمات ربات",
        "language_current": "زبان فعلی: <b>{current}</b>",
        "close": "✖️ بستن",
        "language_closed": "انتخاب زبان بسته شد.",
        "language_set": "✅ زبان پنل پارسی شد.",
        "language_usage": "زبان پنل: <b>{current}</b>\n\n<code>/language fa</code>\n↳ پارسی\n\n<code>/language en</code>\n↳ English",
        "owner_only_button": "این دکمه فقط برای مالک است.",
        "button_wrong_place": "این دکمه این‌جا کار نمی‌کند.",
        "button_unknown": "این دکمه معتبر نیست.",
        "button_done": "انجام شده است.",
        "bot_off_button": "ربات خاموش است.",
        "confirmation_expired": "⚠️ این تأیید معتبر نیست.",
        "confirm_action": "تأیید کن.",
        "error_generic": "❌ انجام نشد؛ دوباره تلاش کن.",
        "error_send": "❌ ارسال نشد؛ دوباره تلاش کن.",
        "error_uncertain": "⚠️ نتیجه ارسال نامشخص است؛ مقصد را بررسی کن.",
        "selected_title": "💬 چت‌های منتخب",
        "groups_title": "👥 گروه‌ها",
        "contexts_title": "🗂 حافظه ذخیره‌شده چت‌ها",
        "destinations_title": "📍 مقصدهای در دسترس",
        "directives_title": "📌 دستورهای پایدار مالک",
        "privacy_title": "🛡️ حریم خصوصی",
        "id": "شناسه",
        "unknown_chat": "چت ناشناس",
        "unknown_selected": "کاربر تلگرام",
        "back_selected": "↩️ چت‌های منتخب",
        "unknown_group": "گروه ناشناس",
        "silent": "ساکت",
        "smart": "قضاوت هوشمندانه",
        "active": "فعال حداکثری",
        "direct": "ارسال مستقیم",
        "draft": "پیش‌نویس",
        "default": "پیش‌فرض",
        "behaviour": "رفتار",
        "delivery": "تحویل",
        "approve_send": "✅ تأیید و ارسال",
        "approve_once": "✅ تأیید یک‌باره",
        "edit": "✏️ ویرایش",
        "reject": "🚫 رد کن",
        "delete": "🗑 حذف",
        "yes_delete": "🗑 بله، حذف کن",
        "yes_clear": "🗑 بله، پاک کن",
        "yes_direct": "🚀 بله، مستقیم بفرست",
        "account": "👤 حساب تلگرام من",
        "confirmations": "✅ تأییدها",
        "blocked": "🛡️ کاربران محدود",
        "account_title": "👤 حساب تلگرام ذخیره‌شده",
        "account_not_configured": "⚪ حسابی اضافه نشده است.",
        "account_configured": "🟢 حساب اضافه شده است.",
        "account_setup_pending": "🟠 در حال آماده‌سازی حساب · مرحله امن ورود",
        "account_intro": "برای تاریخچه‌ای که ربات نمی‌بیند؛ هر استفاده تأیید تو را می‌خواهد.",
        "account_admin_intro": "درخواست استفاده را مالک تأیید می‌کند.",
        "add_account": "➕ افزودن حساب تلگرام",
        "account_help": "❓ راهنمای اتصال حساب",
        "account_grants": "🔑 مجوزهای فعال",
        "account_approvals": "✅ درخواست‌ها و تأییدها",
        "remove_account": "🗑 حذف حساب ذخیره‌شده",
        "account_back": "↩️ بازگشت به حساب",
        "account_setup_started": "🟠 در حال آماده‌سازی حساب…",
        "account_setup_resumed": "🟠 درخواست قبلی فعال است؛ مرحله امن ورود را دوباره شروع کردم.",
        "account_setup_steps": "اطلاعات ورود را فقط در Space خصوصی Muse وارد کن؛ در تلگرام نفرست.",
        "account_setup_ready": "🟠 آماده‌سازی تمام شد · در چت Muse تأیید کن تا ورود امن Space فعال شود",
        "account_setup_ready_message": "🟠 آماده‌سازی حساب تمام شد. در چت Muse تأیید کن که خودت دکمه را زدی؛ بعد کد کوتاه همین‌جا می‌آید و کارت Space خصوصی در چت Muse نمایش داده می‌شود. اطلاعات ورود را اینجا نفرست.",
        "account_setup_waiting": "🟠 هنوز حسابی وصل نشده است؛ ورود امن Space را با کد کوتاه پیام ربات کامل کن یا در چت Muse تأیید کن.",
        "account_setup_failed": "⚠️ آماده‌سازی حساب کامل نشد؛ دوباره تلاش کن.",
        "account_setup_failed_message": "⚠️ آماده‌سازی حساب کامل نشد. دوباره روی ادامه افزودن حساب بزن.",
        "account_check_status": "🔄 بررسی وضعیت",
        "account_setup_cancel": "✖️ لغو افزودن حساب",
        "account_setup_cancelled": "✅ افزودن حساب لغو شد؛ می‌توانی دوباره شروع کنی.",
        "account_setup_link_button": "🔐 ورود امن حساب",
        "account_setup_link_message": "🔐 ورود امن حساب آماده است و ۱۰ دقیقه اعتبار دارد.\nکد کوتاه: <code>{code}</code>\nدکمه زیر را بزن، کد کوتاه و اطلاعات ورود را فقط در Space خصوصی وارد کن؛ اینجا نفرست.",
        "account_setup_space_message": "🔐 ورود امن حساب آماده است و ۱۰ دقیقه اعتبار دارد.\nکد کوتاه: <code>{code}</code>\nفضای خصوصی نشانی عمومی و دکمه تلگرامی ندارد؛ کارت/پیوندش در چت Muse نمایش داده می‌شود. آن را در اپ Muse باز کن و کد کوتاه و اطلاعات ورود را فقط آن‌جا وارد کن؛ اینجا نفرست.",
        "account_setup_done_message": "✅ حساب تلگرام ذخیره‌شده متصل شد. اتصال تجاری تلگرام همچنان مسیر اصلی چت‌های منتخب است.",
        "account_setup_relay_failed_message": "⚠️ ورود امن حساب کامل نشد و کد باطل شد. برای کد تازه، در چت Muse بگو ادامه بده یا از پنل دوباره شروع کن.",
        "continue_account": "🔄 ادامه افزودن حساب",
        "account_remove_prompt": "⚠️ <b>حساب ذخیره‌شده حذف شود؟</b>\nنشست، اطلاعات ورود، مجوزها، درخواست‌ها و نشانگرهای خواندن از این کامپیوتر پاک می‌شوند.\n\n🚪 گزینه خروج، نشست را در تلگرام هم باطل می‌کند.\n🗑 حذف فقط از این کامپیوتر، نشست تلگرام را باطل نمی‌کند.",
        "account_remove_local": "🗑 تأیید حذف کامل از این کامپیوتر",
        "account_remove_revoke": "🚪 تأیید حذف کامل + خروج از تلگرام",
        "account_removed": "✅ حساب و نشست ذخیره‌شده از این کامپیوتر کامل حذف شد؛ نشست تلگرام باطل نشد.",
        "account_removed_logout": "✅ حساب از این کامپیوتر کامل حذف و از نشست تلگرام خارج شد.",
        "account_removed_logout_failed": "⚠️ حساب از این کامپیوتر کامل حذف شد، اما خروج از نشست تلگرام انجام نشد. از Settings → Devices نشست را ببند.",
        "account_grants_title": "🔑 مجوزهای فعال حساب",
        "account_approvals_title": "✅ درخواست‌های حساب",
        "account_empty": "موردی نیست.",
        "account_revoke": "🚫 لغو مجوز",
        "account_cancel_request": "🚫 لغو درخواست",
        "account_help_text": "<b>❓ راهنمای اتصال حساب</b>\n━━━━━━━━━━━━━━\n💬 <b>اتصال تجاری تلگرام</b>\nمسیر اصلی پی‌وی‌های منتخب؛ در تنظیمات تلگرام فعال می‌شود.\n\n👤 <b>حساب ذخیره‌شده (یوزربات)</b>\nفقط برای کار تأییدشده‌ای که Automation نمی‌تواند انجام دهد؛ از همین بخش اضافه می‌شود و اطلاعات ورود فقط در Space خصوصی Muse با کد کوتاه یک‌بارمصرف وارد می‌شود. راه‌اندازی پیش‌فرض به دسترسی برنامه Muse نیاز دارد؛ لینک داخل ربات فقط با هاست HTTPS واقعی و پروکسی معکوس تنظیم‌شده توسط مالک ممکن است.",
    },
    "en": {
        "cancel": "✖️ Cancel",
        "back_panel": "↩️ Back to panel",
        "refresh": "🔄 Refresh",
        "previous": "⬅️ Previous",
        "next": "Next ➡️",
        "page": "📄 Page {page} of {pages}",
        "done": "Done.",
        "panel": "Control panel",
        "start_panel": "🎛 Control panel",
        "start_text": "<b>Hi 👋</b>{status}",
        "start_paused": "\n⏸ Groups and selected chats are paused; this chat stays active.",
        "start_off": "\n🔴 Off.",
        "start_setup": "\n⚙️ Setup is incomplete.",
        "status": "📊 Status",
        "help": "❓ Help",
        "repo_footer": '🔗 <a href="{url}">NodBird on GitHub</a>',
        "selected": "💬 Selected chats",
        "groups": "👥 Groups",
        "contexts": "🗂 Chat memory",
        "directives": "📌 Owner directives",
        "drafts": "✍️ Drafts",
        "destinations": "📍 Destinations",
        "privacy": "🛡️ Privacy",
        "pause": "⏸ Pause groups/selected",
        "resume": "▶️ Resume groups/selected",
        "turn_on": "🟢 Turn on",
        "turn_off": "🔴 Turn fully off",
        "language": "🌐 Choose panel language",
        "settings": "⚙️ Settings",
        "settings_title": "⚙️ Bot settings",
        "language_current": "Current language: <b>{current}</b>",
        "close": "✖️ Close",
        "language_closed": "Language selection closed.",
        "language_set": "✅ Panel language set to English.",
        "language_usage": "Panel language: <b>{current}</b>\n\n<code>/language fa</code>\n↳ پارسی\n\n<code>/language en</code>\n↳ English",
        "owner_only_button": "This button is owner-only.",
        "button_wrong_place": "This button does not work here.",
        "button_unknown": "This button is not valid.",
        "button_done": "Already done.",
        "bot_off_button": "The bot is off.",
        "confirmation_expired": "⚠️ This confirmation is not valid.",
        "confirm_action": "Tap to confirm.",
        "error_generic": "❌ It failed; try again.",
        "error_send": "❌ Sending failed; try again.",
        "error_uncertain": "⚠️ Send result is uncertain; check the destination.",
        "selected_title": "💬 Selected chats",
        "groups_title": "👥 Groups",
        "contexts_title": "🗂 Stored chat memory",
        "destinations_title": "📍 Available destinations",
        "directives_title": "📌 Owner standing directives",
        "privacy_title": "🛡️ Privacy",
        "id": "ID",
        "unknown_chat": "Unknown chat",
        "unknown_selected": "Telegram user",
        "back_selected": "↩️ Selected chats",
        "unknown_group": "Unknown group",
        "silent": "Silent",
        "smart": "Smart judgement",
        "active": "Maximally active",
        "direct": "Direct send",
        "draft": "Draft",
        "default": "Default",
        "behaviour": "Behaviour",
        "delivery": "Delivery",
        "approve_send": "✅ Approve and send",
        "approve_once": "✅ Approve once",
        "edit": "✏️ Edit",
        "reject": "🚫 Reject",
        "delete": "🗑 Delete",
        "yes_delete": "🗑 Yes, delete it",
        "yes_clear": "🗑 Yes, clear it",
        "yes_direct": "🚀 Yes, send directly",
        "account": "👤 My Telegram account",
        "confirmations": "✅ Approvals",
        "blocked": "🛡️ Limited users",
        "account_title": "👤 Stored Telegram account",
        "account_not_configured": "⚪ No account added.",
        "account_configured": "🟢 Account added.",
        "account_setup_pending": "🟠 Preparing account · secure sign-in step",
        "account_intro": "For history the bot cannot see; each use needs your approval.",
        "account_admin_intro": "The owner approves each use request.",
        "add_account": "➕ Add Telegram account",
        "account_help": "❓ Account connection guide",
        "account_grants": "🔑 Active grants",
        "account_approvals": "✅ Requests and approvals",
        "remove_account": "🗑 Remove stored account",
        "account_back": "↩️ Back to account",
        "account_setup_started": "🟠 Preparing account…",
        "account_setup_resumed": "🟠 The previous request is active; I restarted the secure sign-in step.",
        "account_setup_steps": "Enter sign-in details only in the private Muse Space; never in Telegram.",
        "account_setup_ready": "🟠 Preparation finished · confirm in the Muse chat to enable secure Space sign-in",
        "account_setup_ready_message": "🟠 Account preparation finished. Confirm in the Muse chat that you tapped the button; the short code will then arrive here and the private Space card will be shown in the Muse chat. Never send sign-in details here.",
        "account_setup_waiting": "🟠 No account is connected yet; finish secure Space sign-in with the short code from the bot message, or confirm in the Muse chat.",
        "account_setup_failed": "⚠️ Account preparation did not finish; try again.",
        "account_setup_failed_message": "⚠️ Account preparation did not finish. Tap Continue adding account again.",
        "account_check_status": "🔄 Check status",
        "account_setup_cancel": "✖️ Cancel adding account",
        "account_setup_cancelled": "✅ Adding the account was cancelled; you can start again.",
        "account_setup_link_button": "🔐 Secure account sign-in",
        "account_setup_link_message": "🔐 Secure account sign-in is ready for 10 minutes.\nShort code: <code>{code}</code>\nTap the button below and enter the short code and sign-in details only in the private Space; never here.",
        "account_setup_space_message": "🔐 Secure account sign-in is ready for 10 minutes.\nShort code: <code>{code}</code>\nThe private Space has no public URL or Telegram button; its card/link is shown in the Muse chat. Open it in the Muse app and enter the short code and sign-in details only there; never here.",
        "account_setup_done_message": "✅ Stored Telegram account connected. Chat Automation/Business stays the primary route for selected chats.",
        "account_setup_relay_failed_message": "⚠️ Secure account sign-in did not finish and the code was invalidated. For a fresh code, say continue in the Muse chat or start again from the panel.",
        "continue_account": "🔄 Continue adding account",
        "account_remove_prompt": "⚠️ <b>Remove the stored account?</b>\nThe session, sign-in data, grants, requests, and read cursors will be deleted from this computer.\n\n🚪 Log out also revokes the Telegram session.\n🗑 Computer-only removal does not revoke the Telegram session.",
        "account_remove_local": "🗑 Confirm complete removal from this computer",
        "account_remove_revoke": "🚪 Confirm complete removal + Telegram log out",
        "account_removed": "✅ Stored account and session completely removed from this computer; the Telegram session was not revoked.",
        "account_removed_logout": "✅ Account completely removed from this computer and logged out of Telegram.",
        "account_removed_logout_failed": "⚠️ Account completely removed from this computer, but Telegram log out failed. Terminate the session in Settings → Devices.",
        "account_grants_title": "🔑 Active account grants",
        "account_approvals_title": "✅ Account requests",
        "account_empty": "Nothing here.",
        "account_revoke": "🚫 Revoke grant",
        "account_cancel_request": "🚫 Cancel request",
        "account_help_text": "<b>❓ Account connection guide</b>\n━━━━━━━━━━━━━━\n💬 <b>Chat Automation/Business</b>\nPrimary route for selected private chats; enabled in Telegram settings.\n\n👤 <b>Stored account (userbot)</b>\nOnly for approved work Automation cannot do; added from this section, with sign-in details entered only in the private Muse Space using a one-time short code. Default setup requires Muse app access; a bot-sent link is possible only with an owner-configured real HTTPS host/reverse proxy.",
    },
}


def text(key: str, language: Any = "fa", **values: Any) -> str:
    lang = normalize_language(language)
    template = UI_TEXT.get(lang, {}).get(key) or UI_TEXT["fa"].get(key) or key
    try:
        return template.format(**values)
    except (KeyError, IndexError, ValueError):
        return template


def command_by_name(name: Any) -> dict[str, Any] | None:
    wanted = str(name or "").strip().lstrip("/").casefold()
    for command in COMMANDS:
        if wanted == command["name"] or wanted in command.get("aliases", ()):
            return command
    return None


HELP_EN: dict[str, str] = {
    "home": (
        "<b>❓ Bot help</b>\n{status_line}\n"
        "✍️ Selected chats: <b>{mode}</b>\n━━━━━━━━━━━━━━\n"
        "<code>/panel</code>\n↳ Control panel\n\n"
        "<code>/account</code>\n↳ 👤 Telegram account\n\n"
        "<code>/language fa|en</code>\n↳ Panel language\n\n"
        "<code>/contexts</code>\n↳ Stored chat memory\n\n"
        "<code>/directives</code>\n↳ Owner directives\n\n"
        "<code>/drafts</code>\n↳ Pending drafts\n\n"
        "<code>/groups</code>\n↳ Groups\n\n"
        "<code>/destinations</code>\n↳ Available destinations"
    ),
    "private": (
        "<b>🔐 Private chat</b>\n━━━━━━━━━━━━━━\n"
        "Owner data and tools are used only here or in the Muse app."
    ),
    "account": (
        "<b>👤 Telegram account</b>\n━━━━━━━━━━━━━━\n"
        "<b>Selected chats</b>\n"
        "<code>Settings → Account → Chat Automation</code>\n"
        "Select this bot, enable <code>Only selected chats</code>, choose chats, and allow replies.\n\n"
        "<b>Stored account</b>\n"
        "For private group/channel history the bot cannot see. Selected chats use Chat Automation first; this account is only for when Automation is not enough. Each use needs owner approval. Sign-in details go only in the private Muse Space with the one-time short code from the bot DM."
    ),
    "selected": (
        "<b>💬 Selected chats</b>\n━━━━━━━━━━━━━━\n"
        "<code>/mode silent</code>\n↳ No reply or reaction\n\n"
        "<code>/mode smart confirm</code>\n↳ Reply, react, or stay silent\n\n"
        "<code>/mode active confirm</code>\n↳ Reply to every meaningful message\n\n"
        "<code>/delivery draft</code>\n↳ Approve before sending\n\n"
        "<code>/delivery direct confirm</code>\n↳ Send without approval\n\n"
        "<code>/selected</code>\n↳ Per-chat settings"
    ),
    "group": (
        "<b>👥 Groups</b>\n━━━━━━━━━━━━━━\n"
        "Add the bot, then approve the group in your private chat.\n"
        "Members can mention it, reply to it, or use <code>/ask</code>.\n\n"
        "<code>/groupmode mention|reply|ambient|active|draft|off</code>\n↳ Reply mode\n\n"
        "<code>/setrules &lt;rules&gt;</code>\n↳ Group rules\n\n"
        "<code>/rules</code>\n↳ View rules\n\n"
        "<code>/clearrules</code>\n↳ Clear rules\n\n"
        "<code>/clearcontext</code>\n↳ Clear this group's stored memory\n\n"
        "⚠️ Admin rights or Group Privacy off lets the bot see more messages."
    ),
    "privacy": (
        "<b>🛡 Privacy</b>\n━━━━━━━━━━━━━━\n"
        "🔐 Owner data and tools: private chat or Muse app only.\n"
        "💬 Selected chats: only chats you select.\n"
        "👥 New groups stay inactive until you approve them.\n\n"
        "⚠️ Never send tokens, passwords, or verification codes in Telegram."
    ),
    "switch": (
        "<b>🔁 Switching assistants</b>\n━━━━━━━━━━━━━━\n"
        "Only one assistant can listen to this bot.\n"
        "Turn this bridge fully off before starting another. To return, turn the other off and re-enable Telegram in the Muse app."
    ),
    "fix": (
        "<b>🩺 No reply?</b>\n━━━━━━━━━━━━━━\n"
        "<code>/status</code>\n↳ Connection status\n\n"
        "• Group: mention/reply may be required.\n"
        "• New group: approve it first.\n"
        "• Selected chat: select it in Telegram.\n"
        "• Another assistant may own the bot."
    ),
}
