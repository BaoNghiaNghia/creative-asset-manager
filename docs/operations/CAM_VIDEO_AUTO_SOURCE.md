# Video UGC automatic source approval

For the production CAM tenant, the existing recovery sweep now admits the current saved
front Native Master for a picked listing with no review verdict, prior media, active
lease or hold. The original digest, source reference, native locator and listing bind
the decision. CAM rechecks the binding at claim. A real review failure, unknown
placement, SMS discard or missing original has no automatic approval. Creative quality
can vary because the automatic path skips the independent input comparison.

The change is confined to the API. There are no migrations, dependency or credential
changes. Use the existing approved backend release process with --no-migrate.
The first sweep closes only untouched recovery reviews as superseded. Normal refill
owns new command creation and quota enforcement. The sourceAutoApproved counter
counts transitions in that sweep. Check the number of eligible commands, runner
signals and verified uploads separately. A closed review is no evidence of output.

For rollback first let any owned video finish. Use the backend release workflow
with --rollback or set CAM_MUSE_VIDEO_AUTO_SOURCE_ENABLED=false and restart the API.
Automatic approvals no longer authorize new claims. Existing auto-only pending
commands remain in place and will need the policy restored or a scoped reconciliation
for manual review. Keep all leases, attempt history, command identities and media.
