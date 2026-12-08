# YTrends Picked Continuous Campaign V8

Campaign 2026-12-08 covers the current completed SEO draft of every Picked
listing in creative-assets-prod. Existing same-day V7 source-backed
checkpoints are eligible for reuse. Source dates remain independent of
campaign completion. No expiry within this campaign; do not treat an old
snapshot as live market data.

The root-operated, sandboxed systemd oneshot runs the existing approved
production wrapper. Its timer resumes 60 seconds after each pass exits.
One connection is used at a time; adaptive pacing is 0.75-4 seconds, with a
1500-request per-pass safety ceiling, durable per-keyword journal and deferred
retry (5 minutes to 1 hour). Global cooldown remains authoritative, including
Retry-After, authentication failure and four consecutive unverified responses.
No provider limits are bypassed. A second run cannot overlap the active run.

The campaign stops attempting queries after all valid candidates have been
checked. A terminal review-required state distinguishes missing candidates or
preserved stronger old evidence from a fully current display. The fixed
campaign done marker prevents repeated execution. A later refresh needs a
new campaign date and explicit operator configuration; do not delete
checkpoints or cooldown to force a retry.

Read-only audit:
`bash current/scripts/cam-ytrends-refresh-all-picked.sh --tenant creative-assets-prod --limit 2500 --current-only --campaign 2026-12-08`

Check timer/service using systemctl status; aggregate logs contain no
credentials or provider raw bodies. Rollback to a version without campaign
support skips the unit by ConditionPathExists. Pause the prior ChatGPT V7
hourly task after V8 is verified active.
