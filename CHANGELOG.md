# Changelog

## 1.0.2

- Faster listener self-heal: the wake hook now treats a dead listener pid as proof and runs `ensure` on the next poll (seconds), and a live pid with a heartbeat older than 90s (beyond one long-poll plus network backoff) as hung. The old 180s heartbeat threshold plus 300s watchdog throttle could delay recovery by minutes on a live machine. Ensure retries back off 30/60/120/240/300s in a crash loop and a permanently down listener wakes the model at most once per 15 minutes, so worst-case token/CPU cost stays bounded; a listener heartbeat thread prevents long update/media processing from looking hung. deliberate off, setup mode, and the 409 conflict path are unchanged, and self-heal still never wakes the model.

## 1.0.1

- Fix the account connection guide appearing twice in the full help
  («همه راهنما» / Full help) in both Persian and English. The account
  and selected-chat sections each carry the guide standalone, so the
  combined help now uses the bare selected-chat body after the account
  section.

## 1.0.0

- MuseSpan: your Muse, across Telegram.

- Self-hosted Telegram Bot API bridge for Muse with owner, admin, group,
  channel, and selected-chat trust tiers.
- Group modes, selected-chat behaviour/delivery settings, drafts, media,
  reactions, destinations, and file approvals.
- Chat-scoped and global owner directives.
- Persian/English deterministic UI, grouped help, paginated panel lists,
  and scoped confirmations.
- Bounded context/media retention, anti-spam limits, outgoing anti-loop
  caps, claim fencing, structured decision logging, and `doctor`.
- Optional stored Telegram account broker with exact owner approval,
  revocable read/search grants, and Automation-first routing.
- Encrypted Muse Space account-setup relay: browser-side
  RSA-OAEP-256 + AES-256-GCM encryption to a one-time broker keypair,
  one-time short code in the owner DM, ciphertext-only agent relay.
- Risk-balanced broker pacing, minimal history fetching, grouped-album
  completion, exact-caption photo/album delivery, deferred-request
  scheduling, and duplicate suppression.
- Claim-expiry recovery and typing cleanup so stale work cannot leave a
  chat apparently active.
- Prior-art and attribution notes in `THIRD_PARTY_NOTICES.md`.
- Final pre-publication review: broker protocol split into on-demand
  `BROKER_PROTOCOL.md` (ordinary chat no longer loads it), bounded
  directive injection, broker-media retention, partial-queue-tail and
  claimed-batch recovery, claim-renew fencing inside the lock, correct
  cancellation locks, file-approval captions on the card, invite-link
  export treated as a write, no auto-retry of flooded writes, and
  future-only scheduled messages.
