# C1717 — private reviews on Drive

The CAM production tenant uses its existing managed ImageGen OAuth account. Its
private PNGs are stored in CAM-Private-Reviews at the owner's Drive root, outside
the gallery shared by link. Root, parent, tenant, owner-only ACLs, file
properties, size, Google SHA-256 and downloaded bytes must agree. A failed
upload returns an error and never substitutes a guessed color or a public link.
Workers must retry delivery of their existing image, never issue a second Send.

The immutable review and a tenant-specific completed location receipt commit
together. The location is separate from render receipts. Reads still pass the
original tenant and job checks. Approval revalidates the dispatch after remote
I/O. Existing Drive, local and archived galleries remain readable. A retired
approved duplicate already held by the gallery needs no private copy.

## Release

No schema, secret, sharing or dependency changes. Use the reviewed backend
release script with --no-migrate. Verify API/worker health and new delivery
before moving bytes. Only an authorized operator may run the following
commands in the managed production environment. Both default to check.

- python -m app.operations.drive_review_migration --mode check
- python -m app.operations.drive_review_migration --mode copy --limit 3
- python -m app.operations.drive_review_migration --mode move --workers 2
- python -m app.operations.drive_design_migration --mode check
- python -m app.operations.drive_design_migration --mode move

Only single-link regular files are eligible. A changed file, bad digest,
permission error, racing receipt or missing location leaves the local source
in place. Repeat the check after moving files. No customer media, backup or
Drive file should be trashed. A Drive outage can temporarily prevent viewing
or approving a photo. A partial upload may leave an unreferenced private file.

## Recovery

Keep the reader and pointer code installed when rolling back unrelated
changes. Before switching to a pre-Drive reader, restore private reviews via
drive_review_migration --mode restore and verify local capacity. Restore
legacy designs and thumbnails to their original paths from the recorded
private Drive IDs with exact digest checks before any pre-Drive rollback.
Never reset the fleet or roll back the database to undo an image migration.
