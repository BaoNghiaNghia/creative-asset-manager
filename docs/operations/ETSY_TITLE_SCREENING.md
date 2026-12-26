# Etsy Spy title screening and SMS signals

The opt-in worker resolves one active paired agent from the operator file `ops/etsy-tm-sms-v1.json`. That agent binds the tenant. Writes use the existing tenant, agent and TM key primary key. The existing listing read permission applies. Each product keeps its manually controlled Pick, Later, Blacklist and SMS state. No schema migration, changes to credentials, paid API calls or added runtime dependencies.

## Screening

The worker takes up to 32 distinct product checks from current observations per batch, newest first. It waits at least 3 seconds between batches, backs off under load and uses short DB timeouts. It reads a local SQLite index in immutable read-only mode. No title, keyword, image or other listing data leaves CAM. Initial checks, retries after process interruption and 30-day rechecks use the same upsert. A new source snapshot invalidates existing offline evidence. The application never downloads indexes.

The index is a local derivative of public US trademark data mirrored at https://huggingface.co/datasets/illeatmyhat/uspto-trademarks . The operator build in ops/etsy-tm-data pins the release, checks each input digest and joins case, classification and international class data by serial, class sequence and source date. Only international class 025 is retained. Validate the newest complete part and status codes before replacing the index. Build-time DuckDB is isolated from the app. Runtime uses Python sqlite3.

Marks are exact normalized sequences from the title. Generic expressions and blank apparel names are suppressed. Unknown statuses stay reviewable. A match requires human review, including the status date, related goods and printed artwork. A negative result is limited to this snapshot, class and matching method. This check does not clear rights.

## Maintenance

Before the snapshot reaches 90 days, refresh and validate coverage and serial examples. Absent, invalid or stale indexes pause new checks. Check API logs for etsy_tm batch and idle totals. Update the separate SMS snapshot from all pages of Etsy dropped ideas only after reading each exact drop reason. Include only exact Etsy IDs tagged for the SMS trademark or licensed reason and their R-codes. Leave the previous snapshot on ambiguous or partial reads. Never send writes to SMS. Keep the feed outside the web root with operator write access only.

## Rollback

Disable the worker by setting enabled to false in the operator feed. This also hides SMS flags. Restore the prior UI and API with their standard rollback scripts if needed. Existing derived checks remain tenant-scoped. Do not delete listings, source data or migration history.

## Eligible review priority

The LIVE filter includes all LIVE results. The common word filter shows only titles whose LIVE hits are all on the descriptive words list and have no unknown hits. These remain evidence, not a clearance. Attention prioritizes other LIVE results, unknown or incomplete checks and every exact SMS rejection, including rejections on common words. A listing without a client TM key gets a stable, title-derived key at ingestion. Existing agent keys are preserved.

Verification covers title fallback, repeated filings, pending and uncertain states, exact manual rejections across tenants, inactive pairings, filter totals and repeat sweeps. Deploy with the standard backend script and --no-migrate against the current schema, followed by the frontend release. Confirm anonymous health, tenant-scoped totals and evidence before closing.
