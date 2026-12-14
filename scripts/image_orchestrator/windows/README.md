# Picked fleet v2

This release runs on the existing CAM tenant database, the paired Windows Image Agents and the installed single-image skill. No schema, provider, token scope or dependency changes. The recovery companion keeps its own schedule and never submits images. The fleet companion needs the existing rc-sync-v1, bridge, agent and fleet-v6-lock modules on the worker. Place the versioned worker files at matching paths relative to the extension root.

## Operation

1. Deploy CAM. Run node workers/picked-fleet-v2/test.mjs and dispatch.mjs --preview from the extension installation. Keep Gemini on its dedicated extraction protocol.
2. Run dispatch.mjs --scan on both hosts before enabling dispatch. Inventory includes current Picked titles, design hashes, slots and holds. The server stores a separate recovery inbox. Only a missing source job may be created automatically. Existing timeouts, unconfirmed sends, partial results and QA remain with their owner for reconciliation.
3. Run dispatch.mjs --switch on both hosts. It backs up local automatic admission options before disabling duplicate new-parent admission. Existing parent outputs and jobs are preserved. The old scheduler retains responsibility for already owned packs. Never reinterpret old 13-role images as single-v2 roles.
4. Run node workers/picked-fleet-v2/register.mjs picked-fleet-v2 --apply in the installation root. This creates the visible least-privilege task CAM Picked Fleet v2 for the signed-in user. Check the profile status JSON and CAM receipts after activation. An unresolved child is never resubmitted. Never share the private pending journal, which contains a per-role grant.

## Invariants

Paired devices use POST picked-fleet and picked-reference under the existing image-agent API. All group decisions share the extraction claim lock. The second lock serializes Muse admission and the final receipt. The three-minute pre-send reservation can expire. Start consumes one dispatch against the shared cap. A lost acknowledgement only retries the exact PNG. Each profile is limited to one outstanding role. Only a verified current-epoch terminal release without receipts, intents, local conflicts or tombstones can transfer from Muse. The original job retains its immutable history and an explicit handoff marker. Drive bytes are private and digest checked. References require prior verified receipts. All outputs retain existing manual approval and rights policy.

## Pause and rollback

Place a STOP file in the picked-fleet-v2 directory on both hosts before stopping further dispatch. Leave the recovery companion active. Review any outstanding journals and reconcile already sent results with their original agents before rolling back. Preserve the plans and receipts. Use the sanctioned backend rollback script with --rollback --no-migrate to return to the previous release only after outstanding work is accounted for. Keep local auto admission off until all transferred listings have been reconciled with the old controllers. To restore previous admission use the saved previous-admission options through the normal skill-picked-auto endpoint. Do not reset failed Muse jobs or erase image ledgers.

## Relinquishing pre-existing unsent v2 packs

Use the one-time handoff companion on the original owner. Preview with handoff.mjs --preview after switching off local admission. The --offer operation removes only the offered listing IDs from that paired agent's legacy scheduler scope. The full Picked inventory remains available through the CAM user interface and the new scan. Each offer is for one exact design, no child IDs, no written images and no outstanding review. Wait at least 90 seconds and run handoff.mjs --confirm. It checks the refreshed scope, child and pack history again. A failed check leaves the listing fenced. The server still checks membership, historical deletions, design evidence, competing local jobs, Lite reservations and Muse terminal evidence on each grant. An offer alone never releases a Muse job.

To roll back after a handoff, pause legacy parent scheduling on that owner before restoring any version that predates the scope exclusion. Keep new admission stopped until every affected child and receipt has been checked. Existing packs, images and original job identities must remain intact.
