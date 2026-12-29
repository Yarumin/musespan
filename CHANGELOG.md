# Changelog

## 1.1.0

- Rebrand: MuseSpan is now **NodBird** — a self-hosted Telegram bridge
  for Muse (unofficial). The name reflects the core rule: nothing is
  sent without the owner's nod. Repository, panel, docs, and banner now
  carry the new name and identity; behaviour, access tiers, and the
  queue/claim algorithms are unchanged from 1.0.1.
- Earlier releases (1.0.0-1.0.1) were published as MuseSpan; their
  entries below keep the original name for historical accuracy.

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
