# CAM_TELEGRAM_CONTROL_BOT_V1

Read-only Telegram reporting, independent of CAM API and all four Muse workers.
Uses the existing alert bot and configured CAM tenant/chat. No AI API,
database migrations, new dependencies or token changes.

Commands: /status, /today, /video, /image, /workers, /errors, /queue,
/extension, /source, /server, /help. Fixed Vietnamese natural-language intents
and reply keyboard; unknown or mutating requests are ignored. Reports use
ICT, one tenant-scoped repeatable-read read-only PostgreSQL transaction,
fixed queries, four-second per-statement limit and bounded detail.
Video coverage uses SHA-bound verified managed Drive receipts. Image
coverage means at least one complete 13-slot pack per picked listing.
Daily videos count storage-verified telemetry, which can undercount when
events are missing. Daily images count existing gallery rows created today.

V2 worker reporting: /workers and the worker sections of /status, /image,
and /video distinguish a recent heartbeat from an active lease, expired
lease, overdue deferred retry, known cooldown, recovery circuit, and lack
of recent evidence. Image active progress uses exact stored SHA-bound
receipts; stall warning after 600 seconds is advisory, never a renderer
idle assertion. Worker-driven completed pack counts use completion
records (not inferred from gallery count). Video idle reports use fresh
poll diagnostics and the current queue sweep. Video cooldowns are read
from the actual API state directory configured in the systemd unit,
with read_only=True (no directory creation); inaccessible state is
reported as unknown. Image idle polling is not independently recorded
per worker, so absence of a lease is not proof of offline or ready.
The bot remains strictly read-only; it never reclaims or mutates a job.

Security: configured private chat only (sender must be that chat's user);
for a configured group, explicit CAM_TELEGRAM_CONTROL_ALLOWED_USER_IDS or
Telegram-verified administrators/creator only. Group reports are visible to
that existing configured group. No other destinations, arbitrary SQL,
shell commands, job mutations, secret output, proxy or redirect. Ignore
old updates (>5 minutes). Cursor is persisted locally, at-most-once
processing; repeat a question if reply delivery failed. Local lock prevents
duplicate receiver; getWebhookInfo must be empty; HTTP 409 stops safely,
never delete webhooks or reset pending updates. The existing sender stays
unchanged. Group privacy may require /command or replying directly to bot.

Deployment: reviewed native backend release installs the service unit;
enable/start it independently after release health verification. Startup
verifies getMe, webhook, configured chat and live read-only report before
polling. Inspect only sanitized service log. No automatic test message is
sent. A real user /status is required to verify round-trip delivery.
Stop/disable creative-asset-manager-telegram-control.service to roll back
receiver without interrupting existing watchdog sender. If another receiver
uses the same bot, do not force takeover: coordinate ownership first.
