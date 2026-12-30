"""Replace only a reviewed C1717 Main through normal Picked leases.

No new database fields. Until the new Drive files and approval are verified,
the old gallery and its receipts remain intact. Never recycle a submitted job.
"""
import hashlib
import re

TENANT = "creative-assets-prod"
POLICY = "C1717_NECK_VISIBLE_V1"
BLANK = "4cefa83f7b9a6ca350d0b424ed6eaac5808b410d036a7fb4b66df62f87f92c87"
LABEL = "83e07d4e1f396d62c0b69cb96f022ea4bfb0abb377ab3edba9fc77a6b4ef495f"
# Commitments to (listing, pack, previous job, previous bytes), in audit order.
TARGETS = (
    "ab75a574ef5863f0bab69124441d00867e79246fdae6956aa084fa1dcef40ed5",
    "a591352960c092da70f9d0f4f4058c0af678a743962331b149897ec4125afbc9",
    "44b6c3c70832a7446310135ae6e02f00f63ae998b99842907d1417816745e28b",
    "51354d6feef2bcd62c99c87133f84cc42ba4a1c16f9de99dc02911392be8eaff",
    "8c4664202dc49134507cee768b24000a85e12d8b47cfb294a87046a9d326bb82",
    "cc7b6904183a65a6d5a474644ea061632312c5583af7a9cd4b7afe1267cf9a80",
    "2dc35783261b2b1e8cc96025ffb67b648087e432397a47840e67590d0354a59a",
    "36cb0df55f4e3332a396eb99ef61c54f6664853de7519843a493f7437aaef86e",
    "e30dea2dcf5854b7988146e8bc21c1f9b683758b425c432fc90f7080bae1be3d",
    "ead383306d775e81b624eccb0df8c5293dba52c0e3966b74d7d8abd0460bff84",
    "7dfe684bcf0464117b0ae43d5e8183cd46859672865c3dc6416b5afeb543f7da",
    "679d8a26626edf05954067a39b5b792b47b10f3cfb984f3819b388c5e64e9b4e",
    "7a45234aad072175413cddf847bb358145c7941052bb905e8d2503dc64d4d1ee",
    "ab01629787d9f72911978fb7f5685666f81928a32dd54081b0d0ca2553034ade",
    "2d3369ac52cde45d9590502cf47c508da47ca634a6ef51a810140a0a37836d76",
    "d5e7985efa30bdcebe3affa4cf70b579507ae4e484966c70044ec3ce323aa984",
    "e4462dcae7b65ab6e293984504abc22d9de92b23874a4b00831291c4d556d68c",
    "3e505aac0c3c1a80be96d662aab242395981bef993058cd3664900f6434474eb",
    "c73f6ffd76cfb9f893686c1bf3ef9d9c571a2a7a477c63f87342d321e316d108",
    "fc00d09dce397250a3dc37c0352ebe522b8876aeefbaf9b3d9448730c66cc60b",
    "f24b4d1214a98963ccef083627286340d2a71611104c332f463427e1793fa3d8",
    "cb95ab899da0b613757b8d90c99d66a7b22d62e4299338b403255155665f8cb0",
    "1bfb1627e3579da70c2ec76322f7b0b95bd3bb45200b5a56646866614e582387",
    "0f62f34875e0d0f0575837693a3dd03ae0c60c45ee4044cbe9125c57eb6f2976",
    "c8cda1ce05ca1323f51cd764e5a8cfe9e99fe2c22a0d77ec5371969e36e10c30",
    "10da933d9a9b94dc46887faf3bd84a78e70ad3667255e1b8d370cc43293d0d5e",
    "0bad240eb455ba1292a3cb3b0320fcb45d8d29a27ecfa2bd0c9c3a98a8afa5dd",
)


# These six plans already had an older, superseded send before their
# currently saved Main. Other sends still block both reservation and start.
SUPERSEDED = {
    TARGETS[21]: "sg-dc5ba76d1471041ef67b7ca8d6570e9942c53b4a",
    TARGETS[22]: "sg-59fa7e96b2930520f13f6430a87aa16dedc60b42",
    TARGETS[23]: "sg-114a50a91d619d4710c737532fb6c0816d79bb59",
    TARGETS[24]: "sg-f211bbc0da13a5057b376d652b5451f15dd5f309",
    TARGETS[25]: "sg-e3c78876d029ae2428631afb67b8f7cce91ae31b",
    TARGETS[26]: "sg-d5fa108c1a3eacf68a78563e67567d379f5cf4ea",
}


def front(tenant, slot, placement, garment_code="C1717"):
    return (
        (garment_code or "C1717") in ("C1717", "G180", "G185", "G500")
        and tenant == TENANT
        and slot == 1
        and placement in ("front", "left_chest", "right_chest")
    )


def verified(listing, item):
    p = item.get("neck_review")
    sku = item.get("garment_code") or "C1717"
    if "stock_main" in item:
        from . import picked_stock as stock
        s = item["stock_main"]
        pins = stock.pins_for_garment(sku, s.get("renderer")) or {}
        return (isinstance(p, dict) and stock.renderer_allowed(sku, s.get("renderer"), item.get("placement"))
                and s["stock"] == pins.get(s["shade"])
                and p.get("passed") is True and p.get("brand") == stock.BRAND_BY_GARMENT.get(sku)
                and p.get("policy") == s["renderer"] and p.get("id") == item["source_job_id"]
                and p.get("listing") == listing and p.get("pack") == item["pack_id"]
                and p.get("slot") == item["slot"] == 1 and p.get("placement") == item["placement"]
                and p.get("stock") == s["stock"] and p.get("design") == item["design_sha256"]
                and p.get("output") == item["output_sha256"] and p.get("differences") == 0
                and re.fullmatch("[a-f0-9]{64}", p.get("neck", "")) is not None)
    if sku != "C1717":
        return False
    return (isinstance(p, dict) and p.get("passed") is True and type(p.get("slot")) is int
            and isinstance(p.get("review"), str) and re.fullmatch(
                r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", p["review"]) is not None
            and p == dict(policy=POLICY, id=item["source_job_id"], listing=listing, pack=item["pack_id"],
                          slot=1, placement=item["placement"], design=item["design_sha256"],
                          output=item["output_sha256"], blank=BLANK, neck=LABEL,
                          review=p["review"], brand="COMFORT COLORS", passed=True))


def target(tenant, listing, d):
    if (d.get("garment_code") or "C1717") != "C1717":
        return None
    saved = d.get("saved", {}).get("1")
    if (tenant != TENANT or d.get("placement") != "front" or d.get("neck_previous")
            or d.get("render_policy") != "C1717_SKILL_ONLY_V1" or d.get("visual_policy") != "C1717_SOURCE_V4"
            or not isinstance(saved, list) or len(saved) != 4
            or d.get("qa", {}).get("1") != saved[3] or d.get("visual_passes", {}).get("1") != saved[3]
            or d.get("gallery_approvals", {}).get("1", {}).get("sha") != saved[3]):
        return None
    stamp = hashlib.sha256("|".join((listing, d["pack"], *saved[2:])).encode()).hexdigest()
    return stamp if stamp in TARGETS else None


def active(tenant, listing, d):
    return bool(d.get("neck_revision") and d.get("slot") == 1
                and d["neck_revision"] == target(tenant, listing, d))


def swap(old, new, d, pf):
    pf.require(old.slot == new.slot == 1 and old.pack_id == new.pack_id and
               old.output_sha256 == d["saved"]["1"][-1] != new.output_sha256
               and old.source_job_id == d["saved"]["1"][2] != new.source_job_id
               and old.drive_folder_id == new.drive_folder_id and not old.drive_manifest_id
               and {old.drive_file_id, old.drive_thumbnail_id}.isdisjoint(
                   {new.drive_file_id, new.drive_thumbnail_id}), "neck_revision_conflict")
    keys = ("source_job_id", "output_sha256", "thumbnail_sha256", "drive_file_id",
            "drive_thumbnail_id", "drive_thumbnail_folder_id", "native_width", "native_height",
            "garment_color_observation")
    d["neck_previous"] = {**{k:getattr(old, k) for k in keys},
        "approval":d["gallery_approvals"]["1"], "saved":d["saved"]["1"],
        "colors":old.sms_color_metadata, "at":old.created_at.isoformat(), "scope":d.pop("neck_revision")}
    for k in keys:
        setattr(old, k, getattr(new, k))
    old.sms_color_metadata = {k:v for k,v in (old.sms_color_metadata or {}).items()
                              if k != pf.colors10.KEY}
    old.created_at = pf.utcnow()
    return old
