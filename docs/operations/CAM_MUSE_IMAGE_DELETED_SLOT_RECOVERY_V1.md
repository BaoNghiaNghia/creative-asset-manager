# CAM Muse Image deleted-slot recovery

A user-deleted listing image creates a permanent SHA-bound tombstone.
Verify surviving gallery rows against receipt, immutable source and policy.
A missing receipt is retired only if its pack, role and SHA match an exact
committed tombstone and its upload intent was resolved. Unexplained missing
receipts, foreign pack deletions and unknown tombstones remain blockers.

Deleted receipts are archived, not counted as current saved images or
uncertain uploads. Status returns completedRoles, missingRoles, deletedRoles
and deletedImageShas. Refill a deleted role only with a different newly
generated PNG. Do not upload the deleted SHA anywhere in the pack. Other
roles stay uploadable; original policy and source remain unchanged.
Reconcile the worker journal and review infographic source cards if a
source image was deleted. Completed packs are not automatically reopened.
UI deletion and worker-driven receipt transitions share the tenant image
transaction lock, separate from video leases.

Explicit operator repair of a failed job requires the exact job, epoch,
surviving roles and deletion SHA set. Revalidate surviving original and
thumbnail bytes/provenance first. Call requeue_deleted_pack within the
tenant-locked transaction with the job row locked. It only accepts a
source_or_slot_changed failure with no active lease or unresolved upload,
unchanged Native Master and known receipt deletion. Preserve owner, epoch,
attempts, pack, policy and audit evidence. Archive deleted receipts and set
retry with no lease. Owner finishes its active job before explicit resume.
No bulk revival, forced expiry, tombstone removal or old SHA resurrection.

This release also contains the prepared lease replay feature documented in
CAM_MUSE_IMAGE_LEASE_RECOVERY_V1.md. Old worker requests remain valid.
No database migration.
