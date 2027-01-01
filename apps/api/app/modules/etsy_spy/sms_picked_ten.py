"""SMS review for current, QA-receipted Picked sets. No writes or URL creation."""
from . import picked_colors as pc
from .garment_color_observation import row_observation, sms_color_advisory
from .sms_color_v3 import assignment, base_metadata
from .sms_mockup_sync import SHA

ORDER = tuple(range(1, 11))
TAGS = (1, 5, 6, 7, 8, 9, 10)
DRAFT_ORDER = (1, 2, 4, 5, 6, 7, 8, 9, 10, 3)


def draft_order(pack):
    order = tuple(pack.get("publication_order") or ORDER)
    if order not in (DRAFT_ORDER, ORDER):
        raise ValueError("invalid_draft_order")
    return order
ROLES = {1: "hero", 2: "macro", 3: "infographic", 4: "worn",
         **{s: "colorway" for s in TAGS[1:]}}


def marked(row):
    raw = getattr(row, "sms_color_metadata", None)
    return isinstance(raw, dict) and pc.KEY in raw


def _claim(row):
    """Never reinterpret a V13 or extension record as a ten-role disclosure."""
    bound = pc.observed_plan(row)
    if not bound:
        return None
    raw = row.sms_color_metadata
    if base_metadata(raw) or "extension_plan" in raw:
        return None
    corrected = assignment(row)
    if "operator_assignment" in raw and not corrected:
        return None
    color = corrected or bound
    return dict(schema=pc.SCHEMA, role_contract=pc.SCHEMA, role=ROLES[row.slot],
                slot=row.slot, garment_code=row.garment_code, design_sha256=row.design_sha256,
                output_sha256=row.output_sha256, plan_sha=bound["plan_sha"],
                color_name=color["color_name"], color_hex=color["color_hex"],
                color_source=color["color_source"])


def active(items, plan, video_sha):
    """A worker plan alone is insufficient. Check all independent saved and QA identities."""
    if not plan or plan.get("state") != "complete" or not SHA.fullmatch(video_sha or ""):
        return False
    from . import picked_fleet as fleet, picked_main_anchor as anchor
    sku = plan.get("garment_code") or (items[0].garment_code if items else "C1717")
    if any(i.tenant_id == "creative-assets-prod" for i in items) and (
            not anchor.valid(anchor.palette(plan), sku) or any(i.slot in anchor.WEAR and
            i.created_at < items[0].created_at for i in items)):
        return False
    if plan.get("anchor_version") and not anchor.ready(plan):
        return False
    try:
        palette = plan[pc.KEY]
        return (plan.get("visual_policy") == fleet.VISUAL
                and fleet.usable_images(items, plan) and fleet.receipts_match(items, plan)
                and len({r.source_job_id for r in items}) == 10
                and len({r.drive_file_id for r in items}) == 10
                and all(r.drive_file_id and r.drive_file_id != r.drive_thumbnail_id
                        and plan["qa"].get(str(r.slot)) == r.output_sha256
                        and pc.observed_plan(r) == pc.evidence(r, palette) for r in items))
    except (TypeError, KeyError, AttributeError, ValueError, IndexError):
        return False


def project(items, master_sha, plan, video_sha):
    items = sorted(items, key=lambda r: r.slot)
    first = items[0]
    consistent = (first.garment_code in ("C1717", "G180", "G185", "G500")
                  and all(r.garment_code == first.garment_code and type(r.slot) is int and r.slot in ORDER
                          for r in items)
                  and len({(r.tenant_id, r.listing_key, r.design_sha256,
                            r.source_sha256, r.placement) for r in items}) == 1)
    matched = bool(consistent and master_sha and first.design_sha256 == master_sha)
    photos = []
    for r in items:
        m = _claim(r) if consistent else None
        obs = row_observation(r)
        if getattr(r, "garment_color_observation", None) is not None and obs is None:
            m = None
        photos.append(dict(slot=r.slot, output_sha256=r.output_sha256,
            design_sha256=r.design_sha256, width=r.native_width, height=r.native_height,
            preview_only=any(type(v) is not int or v < 2000 for v in (r.native_width, r.native_height)),
            metadata=m, color_observation=obs, color_advisory=sms_color_advisory(obs, m)))
    missing = [p["slot"] for p in photos if not p["metadata"]]
    names = {p["slot"]: p["metadata"]["color_name"] for p in photos if p["metadata"]}
    complete = (matched and not missing and tuple(r.slot for r in items) == ORDER
                and len({r.output_sha256 for r in items}) == 10
                and len({p["metadata"]["plan_sha"] for p in photos}) == 1)
    distinct = {names[s] for s in TAGS if names.get(s)}
    coherent = bool(complete and names[1] == names[2] == names[4] and names[3] is None
                    and len(distinct) == 7)
    status = (plan or {}).get("_print_status")
    from . import print_review
    permitted = (not print_review.enabled(first.tenant_id, plan or {}) if status is None
                 else status["ready"] and not plan.get("_manual_photos"))
    verified = bool(permitted and coherent and active(items, plan, video_sha))
    review = [p["slot"] for p in photos if p["slot"] in TAGS and
              (not p["metadata"] or p["color_advisory"] in ("plan_color_mismatch", "not_applicable"))]
    low = sum(p["preview_only"] for p in photos)
    return dict(garment_code=first.garment_code, pack_id=first.pack_id, matches_current_master=matched,
        publication_order=(plan or {}).get("_draft_order", list(ORDER)), print_review=status,
        separate_photos_required=bool((plan or {}).get("_manual_photos")),
        saved_count=len(items), color_metadata_count=len(items)-len(missing), full_v13=False,
        full_v10=complete, role_contract=pc.SCHEMA, palette_coherent=coherent,
        verified_ten=verified, vertical_video_sha256=video_sha, unique_color_count=len(distinct),
        ready_for_mockup_review=verified and not low and not review,
        color_observation_count=sum(p["color_observation"] is not None for p in photos),
        observed_color_review_slots=review, preview_only_count=low,
        missing_metadata_slots=missing, photos=photos)


def allowed(pack, photo):
    if pack.get("role_contract") != pc.SCHEMA:
        return False
    # A reviewed, identity-checked native plan is usable for exact target matching.
    # A CV candidate in conflict is never used as a substitute or sent as a tag.
    return bool(pack.get("verified_ten") and photo["slot"] in TAGS
                and photo["metadata"] and photo["slot"] not in pack["observed_color_review_slots"])

def target_colors(pack, choices):
    """Validate all seven, including the second batch, before sharing any link."""
    from .sms_mockup_sync import template_name
    sku = pack.get("garment_code")
    if (pack.get("verified_ten") is not True or pack.get("role_contract") != pc.SCHEMA
            or sku not in ("C1717", "G180", "G185", "G500") or not pack.get("palette_coherent")
            or tuple(p["slot"] for p in pack["photos"]) != ORDER):
        raise ValueError("verified_ten_required")
    if not isinstance(choices, list) or not choices:
        raise ValueError("live_target_color_choices_required")
    result = {}
    for slot in TAGS:
        photo = pack["photos"][slot - 1]
        if not allowed(pack, photo):
            raise ValueError("observed_garment_color_requires_review")
        name = photo["metadata"]["color_name"]
        result[str(draft_order(pack).index(slot) + 1)] = template_name(sku, name, choices)
    if len(set(result.values())) != 7:
        raise ValueError("seven_unique_colors_required")
    return result
