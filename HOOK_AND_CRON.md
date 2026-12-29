# Telegram bridge watcher and periodic checks

Version 1.0.1

> **For the processing agent:** before the first run, read `GUIDE.md`,
> `HOOK_AND_CRON.md`, and `AGENT_PROTOCOL.md` in full. The warm
> processor waits with `wait-next --timeout 570` and returns to that
> wait after each batch of messages. Before any diagnosis, check the
> listener, queue, hook, and warm-processor logs.

## Warm agent

In the processing chat, run from the bridge folder:

```bash
python3 -m bridge wait-next --timeout 570
```

- On `timeout`, wait again.
- On `already_running`, stop.
- On `off`, stop and do not start the listener.
- Renew long claims with `claim-renew`.
- The default route is `--route all`. Optional owner/non-owner
  separation uses `--route owner` and `--route nonowner`; an approved
  admin request for owner tools runs only on the owner route.

## Backup hook

Script: `hooks/telegram-bridge-wake.sh`

- Connect the hook to the processing chat with a 5-second interval and
  a 600-second timeout.
- With optional separation, create one hook per route using
  `BRIDGE_ROUTE=owner|nonowner`.
- The hook wakes the agent only when a real record is queued or the
  listener has dropped.
- If the bridge is off or in setup mode, it does not start the listener.

## Health check

Every 30 minutes:

```bash
PYTHONPATH=~/workspace/telegram-bridge python3 -m bridge next-batch --quiet-empty
```

If the bridge is off or in setup mode, nothing happens. A queued record
is handled per `AGENT_PROTOCOL.md`; in a healthy state the output is
silent.

## Rules

- A deliberate owner shutdown is never reversed by the hook or the
  periodic check.
- A 409 conflict means another listener is active on the same bot; the
  bridge turns itself off.
- Ordinary Telegram activity is not reported in the Muse app; only real
  failures, security events, or owner decisions are.
- There are no canned conversational replies in the script; only
  commands, the panel, help, and operational buttons have deterministic
  responses.
