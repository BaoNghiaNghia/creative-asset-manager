# CAM video fallback via Jenca Studio MCP

This change is staged for free checks only. Keep existing Muse workers, discovery feed, leases and verification. Never submit a production job as a smoke test.

## Configuration

The following settings describe the intended Muse-first rollout with paid routing **off**.

```ini
CAM_JENCA_MODE=muse_first
CAM_JENCA_PAID_ENABLED=false
CAM_JENCA_MODEL=xai/grok-imagine-video-1.5-lite
CAM_JENCA_MAX_CREDITS=0
```

A rotated JENCA_API_KEY belongs only in the protected backend environment. Never paste it into worker prompts, command lines, Git or logs. A later paid rollout requires explicit spending approval, an approved positive per-video cap, the exact model above and the paid flag. A positive cap is a preflight check. Standard Jenca video prices are not locked. No daily spending guarantee is implemented. The alternate jenca_first mode is not selected for this rollout.

From apps/api, run `PYTHONPATH=. python scripts/check_jenca_video.py`. This reads the public catalog for six-second 720p i2v in both ratios. Without a key it expects an anonymous 401. With a key it checks MCP initialization, required tools, available credit and pricing. No upload, claim, generation or CAM database write. A public catalog check alone says nothing about account readiness.

## Existing runner integration

1. Install app/modules/muse_bridge/jenca_runner.py into the existing authenticated worker runtime. Use the account's single-run lock, durable outbox and CAM-only transport. Refresh /workers/config. Without a videoProvider continue ordinary Muse operation.
2. Use claim_headers(config) for /commands or /commands/wait and both claim requests. A positive fallbackClaimAllowed permits the marked backup requests only. Leave videoClaimAllowed unchanged. A different ready Muse account takes priority. A Jenca-only claim requires a pending native Story Lite command and no gateway binding. Record backup_claim from the claim headers in the local lease state. Never replay an unmarked claim to bypass a blocked renderer.
3. Verify current Original SHA, the pinned hero request, adult subject and source QA. Pass the exact approved reference in the requested ratio. Use dispatch(post, muse_once, refresh_config, **work) with render_step arguments, including the claimed command and video leases. Do not send artwork originals or Drive URLs to Jenca. post must be CAM-authenticated, bounded, with redirects and automatic retries disabled. muse_once must use the existing Muse submission journal. Return MuseRejectedBeforeRender only for a genuine Muse 429 with confirmed non-acceptance and observed retry timing. Unknown, accepted or refused Muse work must never be presented as a quota rejection.
4. On a confirmed rejection dispatch records the cooldown and refreshes config. If another Muse worker can run, use ordinary CAM yield when permitted. If no worker is available and the account is cooling, the backend independently validates backup eligibility before and after preflight. There is no fallback from arbitrary failures.
5. For Step("poll") checkpoint the phase before waiting, honor poll_after, maintain normal lease heartbeats and resume with phase="poll" even if cooldown ends. Handle Step("native_qa") with the existing real video QA, unchanged MP4 upload, private storage verification and completion acknowledgment. Never infer QA from download success. On Reconcile, stop new renders and inspect the saved attempt. A pending submission or accepted job blocks re-claim and yield. Never repost a paid create to investigate a timeout.

## Security and rollback

The adapter uses the pinned studio-worker.jenca.dev host via HTTPS, no redirects or proxy, restricted media paths, bounded responses and separate unauthenticated downloads. MCP handles discovery, wallet, generation and polling. The public catalog covers fixed prices. For compatible dynamic pricing use the MCP quote tool. Upload uses the provider's multipart reference endpoint. PostgreSQL job receipts store the intent, job ID and output digest. No new schema, provider SDK, local credential file or scheduler is required.

Before activation, test a real authenticated read-only check and runner adoption, then obtain separate spending approval. After activation pause new work and reconcile outstanding submissions before disabling. Disabling prevents polling through the integration as well as new submissions. Preserve receipts and active leases. Do not roll back to a binary without the upload and claim guards while attempts remain unresolved. Existing storage and content QA remain authoritative.
