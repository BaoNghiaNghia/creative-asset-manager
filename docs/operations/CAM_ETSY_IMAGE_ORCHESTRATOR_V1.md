# Etsy Picked → CAM Image Orchestrator V1 (guarded)

## Scope
The existing dedicated Image Agent transport supports an opt-in, pinned `orchestrator_v1` claim mode for new Etsy Picked extraction jobs. The normal CAM/Codex provider, Etsy Spy scanning, historic receipts and previously leased jobs are unchanged.

## Production switches
- `CAM_ETSY_EXTRACTION_WORKER_ENABLED=1` and a provisioned `CAM_ETSY_EXTRACTION_STORAGE_ROOT` are the existing transport/storage prerequisites.
- `CAM_ETSY_IMAGE_ORCHESTRATOR_ENABLED=0` is the **new default**. This is intentionally **off** on deploy; enabling it is an operator-controlled pilot decision after the currently outstanding old ImageGen job is resolved.
- New Windows relay sends `X-CAM-Image-Worker: orchestrator-v1` on Claim. If disabled, the response is `{task:null,pause_reason:"orchestrator_not_enabled"}`. Old relays are paused with `orchestrator_device_upgrade_required` when the feature is on. Previously leased old-mode jobs can still complete via Check/Result, with no mode mutation.
- Once opted in, CAM pins `execution_mode:"orchestrator_v1"` into the claimed job and response. Subsequent retries of the same device/lease are idempotent.

## Scheduling across extensions

CAM alternates new orchestrator claims between Picked and Eligible within each tenant, starting with Picked. Four new assignments take two from each when both have work. All ChatGPT and Gemini Web workers share the rotation under the tenant claim lock. A replay returns its original lease. The ratio applies to listing assignments. Placement counts, completion times and the number of published PNGs may differ.

Current Picked membership determines the queue. CAM records the assigned queue in `dispatch_scope` and preserves `source_scope`. On an Eligible turn CAM considers ready jobs first, then creates one from an eligible listing if enabled. When a queue has no claimable work CAM tries the other immediately. Daily caps, provider holds, manual review, legacy Picked-first mode and retry rules still apply. Empty Design recovery runs after this rotation finds no new work.

To roll back just the scheduling policy, redeploy the previous API release. No schema or client change is required. Existing leases remain valid.

## Durable processing
1. Windows image agent checks its dedicated device pairing, local bridge v0.9.1 and absence of an incompatible older active journal. The preflight does not claim.
2. After one CAM Claim, it caches the original image immutably, rejects a pre-existing direct ImageGen pilot for that same CAM job ID, and enqueues one local orchestrator job.
3. Fast CPU handles suitable PNG/JPEG sources. A harder `auto` task may enter the guarded ChatGPT assisted queue, using the current Chrome tab. The relay renews its existing CAM lease every polling iteration while a user saves/imports the exact job PNG. No ChatGPT session scrape or auto-resend of unknown results.
4. The local QA gate checks the PNG SHA-256, actual alpha pixel data, 4500×5400 RGBA canvas and 300 DPI metadata. It never asserts text parity, print approval or commercial rights.
5. CAM accepts `needs_review` with `engine:"chatgpt_assisted"` **only** for the pinned v1 lease and only with the bounded `cam-image-orchestrator-qa-v1` evidence. Old/unauthorized clients may still upload only Fast CPU review PNGs. A failed/ambiguous image remains held for operator review rather than being silently marked complete.

## Rollback
Disable `CAM_ETSY_IMAGE_ORCHESTRATOR_ENABLED` for **new** claims, then restart the API. Already leased pinned-v1 jobs must be allowed to Check/Result/ACK using the original Windows journal until completed/cancelled; never delete or reassign their outputs. Legacy launchers continue to use the original paths. Do not start old and new Windows daemons concurrently. The CAM image agent remains separate from Etsy Scout credentials.

## Verification before enabling
- Run backend Etsy Spy image-agent regression tests, confirm daily cap, storage quota, rights and tenant isolation.
- Confirm Windows local bridge `0.9.1` reports `orchestrator_job_lookup`, paired device probe `orchestrator_enabled:true` and healthy storage.
- Verify there is no active legacy device journal and no duplicate direct ImageGen pilot for the target job.
- Run exactly one new Etsy Picked pilot through Fast or ChatGPT, check source hash, lease renewal, immutable PNG receipt, private preview, manual QA and unpick cancellation before increasing daily cap.

The opt-in flag must remain disabled until the pilot checks pass.

## Design extraction recovery

A claim first checks both Picked and Eligible under the tenant lock, including valid Eligible listings without an existing job. Pending first passes, even when delayed, locked or assigned to another provider, block new retry assignments. The same applies to an active first-pass lease or recent asynchronous handoff. Cancelled jobs and jobs outside the allowed queue do not create a waiting backlog. Extension observations expire after ten minutes. The next claim always checks new work again, even when retries were queued earlier. An existing worker lease may finish.

New orchestrated first claims for the configured tenant enroll in bounded recovery. Older orchestrator timeouts lacking an enrollment marker can qualify using the same verified receipt, source, access, and empty-output checks. Explicit opt-outs remain excluded. No historical row is rewritten. CAM allows two retry dispatches per tenant and listing across automatic and reviewed retries. A numbered, source-bound historical replacement or a reviewed round recorded as zero consumes a turn. A normal thumbnail edit does not. Replaying or renewing a lease does not spend another round. Granting a new lease after expiry costs a turn and repeats the output checks. A new claim checks this cap even for old queued batches. An internal held or opaque design also blocks recovery, while listing previews remain separate.

The listing and extraction status APIs can include design_retry with state waiting, running or exhausted, plus round 1 or 2. Waiting includes the cooldown. The UI shows this only on empty cells. After two unsuccessful retries the empty Design cell requests manual review. A late image clears the retry indicator even if it belongs to a prior receipt. The API does not revoke work already sent to the provider. CAM checks up to eight listing histories per scan and schedules at most one retry while handling a new claim. The scan runs at most once per 45 seconds per API process. No separate service or worker install is needed. Database state controls the retry count across restarts. The previous pool rotation, daily capacity, lease, storage, SMS render and emergency gates still apply.

| Closed outcome with zero images | First wait | Second wait |
| --- | --- | --- |
| ChatGPT or Gemini timeout | 2 hours | 6 hours |
| Gemini pre-send exhaustion | 15 minutes | 1 hour |
| Gemini overload exhaustion | 1 hour | 4 hours |

Waits start after the latest completion, update or matching observation. Claims can occur later when workers are busy. Missing acknowledgements, refusals, unresolved reviews, captured images, protected sources, partial sets and unverified history do not trigger automatic generation. The worker may still return a late image on the original receipt. CAM checks history under lock again before a new lease. A result arriving after that lease cannot retract an external request already made.

For an explicitly reviewed batch, use the operator-only design_retry.reviewed_batch in the CAM backend transaction. Check the latest device records for missing outputs, stopped work and source restrictions. Compare sorted lines of listing ID, last job UUID and source SHA-256 separated by spaces, joined with LF without trailing LF, against the SHA-256 computed from the operator's list. Preview with apply=False. Under the existing extraction lock, apply=True rejects a changed scope and creates ordinary pending generations. The caller commits once. Read back the parent IDs before considering a retry of an interrupted command. Review outcomes keep the original provider and stay outside automatic generation. All outputs require rights review and manual QA.

The deployment uses the existing authorized backend release with --no-migrate. No change to schema, dependencies or credentials. CAM_ETSY_DESIGN_RETRY_TENANT defaults to creative-assets-prod. Set CAM_ETSY_DESIGN_AUTO_RETRY=0 and restart the API to stop new automatic admissions. Existing work remains queued. Drain reviewed retries before reverting to a release without provider checks. Roll back using scripts/cam-rebuild-backend.sh --rollback and verify /version, /live and /ready.

### Empty Design account rotation (2026-12-20)

A new retry lease must go to a different paired Image Agent profile from the previous attempt. CAM derives the previous owner from the parent receipt, including for retries already queued. For an expired ChatGPT retry it uses the last owner of that retry. The candidate filter excludes both the paired ID and other registrations with the same normalized profile name within the tenant before selecting the next listing. Separate profiles on one PC can take each other's retries. CAM does not receive provider login addresses. Keep one provider account per named pairing.

If no other eligible profile is available, the job waits without consuming a turn. A second closed failure rotates from the most recent profile. Normal lease replays and renewals are unchanged. A fresh claim by an expired ChatGPT retry owner releases the expired retry to its provider queue and preserves its prior owner. Gemini claims already sent stay bound to the original session for reconciliation. Existing review, refusal, source, receipt, emergency stop, daily cap and late-image restrictions still apply. No new database objects, dependencies or credentials. Rollback uses the prior backend release and restores previous routing for pending work.
