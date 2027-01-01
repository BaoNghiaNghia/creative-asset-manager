"""Read-only admission for new paid Jenca renders. Never gates collection."""
from sqlalchemy import select

from app.modules.etsy_spy import picked_fleet as fleet
from app.modules.etsy_spy.sms_listing_idea_lifecycle import render_allowed

SLOTS = frozenset(range(1, 11))


def completed_listings(tenant):
    """Filter before the bounded command scan. Full receipt checks still follow."""
    return fleet.rows(tenant).with_only_columns(fleet.Job.entity_id).where(
        fleet.Job.payload_json["state"].as_string() == "complete")


def matches(images, plan, artwork):
    """All ten saved originals must belong to this exact completed generation."""
    if not (isinstance(plan, dict) and plan.get("state") == "complete" and plan.get("pack")
            and artwork and plan.get("design") == artwork and len(images) == len(SLOTS)
            and {i.slot for i in images} == SLOTS):
        return False
    try:
        return (fleet.usable_images(images, plan) and fleet.receipts_match(images, plan)
                and len({i.drive_file_id for i in images}) == len(SLOTS)
                and len({i.output_sha256 for i in images}) == len(SLOTS)
                and all(i.drive_file_id and i.drive_file_id != i.drive_thumbnail_id
                        and fleet.SHA.fullmatch(i.output_sha256 or "")
                        and plan["qa"][str(i.slot)] == i.output_sha256 for i in images))
    except (KeyError, IndexError, TypeError, AttributeError):
        return False


def complete(db, tenant, listing, artwork, *, lock=False, garment_code: str = "C1717"):
    """Refresh even in a reused session. Hold rows only through local reservation."""
    sku = str(garment_code or "C1717").strip().upper()
    if sku not in ("C1717", "G180", "G185", "G500"):
        return False
    peid = listing if sku == "C1717" else f"{listing}:{sku}"

    def current(query):
        if lock:
            query = query.with_for_update(read=True)
        return db.scalars(query.execution_options(populate_existing=True))

    picked = current(select(fleet.Picked).where(
        fleet.Picked.tenant_id == tenant, fleet.Picked.listing_key == listing,
        render_allowed(tenant, fleet.Picked.listing_key))).one_or_none()
    if picked is None:
        return False
    row = current(fleet.rows(tenant).where(fleet.Job.entity_id == peid)).one_or_none()
    plan = row.payload_json if row else None
    if not (isinstance(plan, dict) and plan.get("state") == "complete"
            and (plan.get("garment_code") or "C1717") == sku
            and plan.get("design") == artwork and isinstance(plan.get("pack"), str) and plan["pack"]
            and plan.get("picked_at") == fleet.when(picked.picked_at).isoformat()):
        return False
    photo = fleet.Image
    images = current(select(photo).where(
        photo.tenant_id == tenant, photo.listing_key == listing,
        photo.garment_code == sku,
        photo.pack_id == plan["pack"], fleet.active_image(tenant)).order_by(photo.slot)).all()
    if not matches(images, plan, artwork):
        return False
    from app.modules.etsy_spy import print_review
    if print_review.enabled(tenant, plan):
        return print_review.video_ready(db, tenant, listing, plan, lock=lock)
    return True
