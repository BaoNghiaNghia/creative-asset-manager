"""Bounded tenant-local SMS lifecycle projection; no SMS call on page read."""
from datetime import datetime, timedelta, timezone
from collections import defaultdict
from urllib.parse import urlsplit
import re
from sqlalchemy import BigInteger, case, cast, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from .listing_sms_sync import RECEIPT_KEY, LISTING, UUID, SMS_CODE, valid, SHOP
from .model import EtsySpyPicked, EtsySpyListing, EtsySpyListingIdeaLifecycle

EVIDENCE = {"open": "sms_open_list", "discarded": "sms_discarded_list",
            "deleted": "sms_explicit_delete_event", "unverified": "sms_direct_not_found"}
WORKFLOWS = {"idea", "design", "listing", "done"}
MAX_BATCH = 500

RENDER_HOLD_REASON = "sms_listing_idea_discarded"


def render_allowed(tenant, listing):
    model = EtsySpyListingIdeaLifecycle
    return ~select(model.idea_id).where(
        model.tenant_id == tenant,
        model.listing_key == listing,
        model.status == "discarded",
        model.evidence == EVIDENCE["discarded"],
    ).correlate_except(model).exists()


def render_blocked(db, tenant, listing):
    return db.scalar(select(~render_allowed(tenant, listing))) is True


def historical(draft, key):
    row = draft.get(RECEIPT_KEY) if isinstance(draft, dict) else None
    if (not isinstance(row, dict) or row.get("etsy_id") != key
            or not valid(UUID, row.get("idea_id")) or not valid(SMS_CODE, row.get("idea_code"))):
        return None
    return {"ideaId": row["idea_id"], "ideaCode": row["idea_code"], "status": "reported",
            "workflow": None, "observedAt": row.get("reported_at"),
            "evidence": "historical_sms_readback"}


def view(row):
    at = row.observed_at
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    return {"ideaId": row.idea_id, "ideaCode": row.idea_code,
            "status": row.status, "workflow": row.workflow,
            "observedAt": at.isoformat(), "evidence": row.evidence}


def project(db, tenant, keys):
    keys = set(keys)
    if not keys:
        return {}
    result = defaultdict(list)
    model = EtsySpyListingIdeaLifecycle
    for row in db.scalars(select(model).where(model.tenant_id == tenant,
            model.listing_key.in_(keys)).order_by(model.listing_key, model.idea_code)):
        result[row.listing_key].append(view(row))
    for key, draft in db.execute(select(EtsySpyPicked.listing_key, EtsySpyPicked.listing_idea_draft)
            .where(EtsySpyPicked.tenant_id == tenant, EtsySpyPicked.listing_key.in_(keys))):
        receipt = historical(draft, key)
        if receipt and not any(x["ideaId"] == receipt["ideaId"] for x in result[key]):
            result[key].append(receipt)
    return dict(result)


LISTING_IDEA_FILTERS = {
    "active": ("unlisted", "listed"),
    "unlisted": ("unlisted",),
    "listed": ("listed",),
    "discarded": ("discarded",),
    "all": ("unlisted", "listed", "discarded"),
}


def listing_idea_bucket(tenant, listing):
    """Display groups only; never change lifecycle or render admission."""
    model = EtsySpyListingIdeaLifecycle
    picked = EtsySpyPicked
    current = select(model.idea_id).where(
        model.tenant_id == tenant, model.listing_key == listing,
    ).correlate_except(model)
    receipt = picked.listing_idea_draft[RECEIPT_KEY]
    legacy_id = receipt["idea_id"].as_string()
    legacy_code = receipt["idea_code"].as_string()
    reported = select(picked.listing_key).where(
        picked.tenant_id == tenant, picked.listing_key == listing,
        receipt["etsy_id"].as_string() == picked.listing_key,
        legacy_id.regexp_match("^" + UUID.pattern + "$"),
        legacy_code.regexp_match("^" + SMS_CODE.pattern + "$"),
        ~select(model.idea_id).where(
            model.tenant_id == tenant, model.listing_key == picked.listing_key,
            model.idea_id == legacy_id,
        ).correlate(picked).exists(),
    ).correlate_except(picked).exists()
    return case(
        (current.where(model.status == "discarded").exists(), "discarded"),
        (current.where(model.status.in_(("open", "unverified"))).exists(), "listed"),
        (reported, "listed"),
        (current.where(model.status == "deleted").exists(), "discarded"),
        else_="unlisted",
    )


def sort_keys(tenant):
    """One numeric maximum per listing, matching the visible lifecycle/receipt union.

    The caller joins this tenant-scoped aggregate only for Listing Ideas sort.
    Missing or invalid codes are NULL, not zero. BIGINT covers all valid codes.
    """
    model = EtsySpyListingIdeaLifecycle
    picked = EtsySpyPicked
    receipt = picked.listing_idea_draft[RECEIPT_KEY]
    legacy_code = receipt["idea_code"].as_string()
    legacy_id = receipt["idea_id"].as_string()

    def number(code):
        return case(
            (code.regexp_match("^I[0-9]{1,12}$"), cast(func.substr(code, 2), BigInteger)),
            else_=None,
        )

    current = select(
        model.listing_key.label("listing_key"),
        number(model.idea_code).label("idea_number"),
    ).where(model.tenant_id == tenant)
    legacy = select(
        picked.listing_key.label("listing_key"),
        number(legacy_code).label("idea_number"),
    ).where(
        picked.tenant_id == tenant,
        receipt["etsy_id"].as_string() == picked.listing_key,
        legacy_id.regexp_match("^" + UUID.pattern + "$"),
        ~select(model.idea_id).where(
            model.tenant_id == tenant,
            model.listing_key == picked.listing_key,
            model.idea_id == legacy_id,
        ).correlate(picked).exists(),
    )
    combined = current.union_all(legacy).subquery("sms_idea_numbers")
    return select(
        combined.c.listing_key,
        func.max(combined.c.idea_number).label("idea_number"),
    ).group_by(combined.c.listing_key).subquery("sms_idea_sort_keys")


def known_links(db, tenant):
    """Read existing mappings, including earlier handoff receipts, in two queries."""
    model = EtsySpyListingIdeaLifecycle
    result = {}
    for row in db.scalars(select(model).where(model.tenant_id == tenant)):
        result[(row.listing_key, row.idea_id)] = view(row)
    for key, draft in db.execute(select(EtsySpyPicked.listing_key, EtsySpyPicked.listing_idea_draft)
            .where(EtsySpyPicked.tenant_id == tenant)):
        receipt = historical(draft, key)
        if receipt:
            result.setdefault((key, receipt["ideaId"]), receipt)
    return result


def export_links(db, tenant):
    links = known_links(db, tenant)
    return {"shop": SHOP, "items": [{"etsy_id": k, **v} for (k, _), v in links.items()]}


def source_matches(key, source):
    if not isinstance(source, str) or len(source) > 1000:
        return False
    if source == key:
        return True
    try:
        url = urlsplit(source)
        return (url.scheme == "https" and url.netloc.lower() in {"etsy.com", "www.etsy.com"}
                and re.match(r"^/listing/" + re.escape(key) + r"(?:/|$)", url.path) is not None)
    except ValueError:
        return False


def normalize_batch(body, now=None):
    if not isinstance(body, dict) or set(body) != {"shop", "observed_at", "ideas"} or body["shop"] != SHOP:
        raise ValueError("invalid_snapshot")
    try:
        value = body["observed_at"]
        if not isinstance(value, str) or len(value) > 40:
            raise ValueError()
        at = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if at.tzinfo is None or at > (now or datetime.now(timezone.utc)) + timedelta(minutes=2):
            raise ValueError()
        at = at.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise ValueError("invalid_observation_time") from None
    ideas = body["ideas"]
    if not isinstance(ideas, list) or not 1 <= len(ideas) <= MAX_BATCH:
        raise ValueError("invalid_snapshot_size")
    seen = set()
    normalized = []
    for row in ideas:
        if not isinstance(row, dict) or not {"idea_id", "idea_code", "status", "workflow", "evidence"} <= set(row) or set(row) - {"idea_id", "idea_code", "status", "workflow", "evidence", "etsy_id", "source_ref"}:
            raise ValueError("invalid_idea")
        ident, code = row["idea_id"], row["idea_code"]
        status, workflow = row["status"], row["workflow"]
        if (not valid(UUID, ident) or not valid(SMS_CODE, code)
                or not isinstance(status, str) or EVIDENCE.get(status) != row["evidence"]
                or (workflow is not None and (not isinstance(workflow, str) or workflow not in WORKFLOWS))
                or (status == "open" and workflow is None)):
            raise ValueError("invalid_idea_observation")
        ident = ident.lower()
        if ident in seen:
            raise ValueError("duplicate_idea")
        seen.add(ident)
        key, source = row.get("etsy_id"), row.get("source_ref")
        if key is not None or source is not None:
            if not valid(LISTING, key) or not source_matches(key, source) or status in {"deleted", "unverified"}:
                raise ValueError("invalid_source_mapping")
        normalized.append(dict(row, idea_id=ident, observed_at=at))
    return normalized


def ingest(db, tenant, body):
    observations = normalize_batch(body)
    links = known_links(db, tenant)
    by_id = defaultdict(list)
    for (key, idea), old in links.items():
        by_id[idea.lower()].append((key, old))
    explicit_keys = {row["etsy_id"] for row in observations if row.get("etsy_id")}
    existing = set(db.scalars(select(EtsySpyListing.listing_key).where(
        EtsySpyListing.tenant_id == tenant, EtsySpyListing.listing_key.in_(explicit_keys)).distinct())) if explicit_keys else set()
    payload, unresolved = [], []
    for row in observations:
        ident = row["idea_id"]
        prior = by_id.get(ident, [])
        key = row.get("etsy_id")
        if key and key not in existing and not any(k == key for k, _ in prior):
            unresolved.append(ident)
            continue
        if any(old["ideaCode"] != row["idea_code"] for _, old in prior):
            raise ValueError("idea_code_conflict")
        if key and prior and key not in {k for k, _ in prior}:
            raise ValueError("source_mapping_conflict")
        keys = [key] if key else [k for k, _ in prior]
        if not keys:
            unresolved.append(ident)
            continue
        for key in keys:
            payload.append(dict(tenant_id=tenant, listing_key=key, idea_id=ident,
                                **{k: row[k] for k in ("idea_code", "status", "workflow", "observed_at", "evidence")}))
    model = EtsySpyListingIdeaLifecycle
    dialect = db.get_bind().dialect.name
    if dialect not in {"postgresql", "sqlite"}:
        raise RuntimeError("unsupported_lifecycle_database")
    changed = 0
    if payload:
        insert = pg_insert if dialect == "postgresql" else sqlite_insert
        stmt = insert(model).values(payload)
        stmt = stmt.on_conflict_do_update(
            index_elements=["tenant_id", "listing_key", "idea_id"],
            set_={k: getattr(stmt.excluded, k) for k in ("status", "workflow", "observed_at", "evidence")},
            where=(stmt.excluded.observed_at > model.observed_at) & (stmt.excluded.idea_code == model.idea_code),
        )
        changed = db.execute(stmt).rowcount
    return {"observed": len(observations), "matched": len(observations) - len(unresolved),
            "changed": changed, "unresolved_idea_ids": unresolved,
            "source": "authorized_sms_observation", "live_sms_fetched_by_cam": False}
