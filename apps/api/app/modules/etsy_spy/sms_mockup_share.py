"""Explicit operator-only export of already shared, SHA-verified PNGs.

Never grant public permission, proxy private media, change SMS, or infer color.
"""
import asyncio
import hashlib
import re
from urllib.parse import urljoin, urlsplit
import httpx
from .sms_mockup_sync import plan_chunks

ID = re.compile(r"[A-Za-z0-9_-]{10,128}\Z")
SHA = re.compile(r"[0-9a-f]{64}\Z")
MAX_PNG = 32 * 1024 * 1024
MAX_PACK = 160 * 1024 * 1024
VERIFY_CONCURRENCY = 4


def _safe_host(url):
    p = urlsplit(url)
    return (
        p.scheme == "https"
        and not p.username
        and not p.password
        and p.port in (None, 443)
        and not p.fragment
        and (
            p.hostname in ("drive.google.com", "drive.usercontent.google.com")
            or bool(p.hostname and p.hostname.endswith(".googleusercontent.com"))
        )
    )


async def verify_public_png(client, url, sha, limit=MAX_PNG, *, forbid_ai_metadata=False):
    """Streaming anonymous GET, bounded and exact SHA; optionally enforces zero AI/C2PA metadata."""
    digest = hashlib.sha256()
    size = 0
    prefix = b""
    buf = bytearray() if forbid_ai_metadata else None
    for _ in range(4):
        if not _safe_host(url):
            raise ValueError("unsafe_image_redirect")
        async with client.stream("GET", url, follow_redirects=False) as response:
            if response.status_code in (301, 302, 303, 307, 308):
                location = response.headers.get("location")
                if not location:
                    raise ValueError("invalid_image_redirect")
                url = urljoin(url, location)
                continue
            if (
                response.status_code != 200
                or response.headers.get("content-type", "").split(";")[0].lower() != "image/png"
            ):
                raise ValueError("original_png_not_public")
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > limit:
                    raise ValueError("original_png_size_limit")
                if len(prefix) < 8:
                    prefix = (prefix + chunk)[:8]
                digest.update(chunk)
                if buf is not None:
                    buf.extend(chunk)
            if prefix != b"\x89PNG\r\n\x1a\n" or digest.hexdigest() != sha:
                raise ValueError("original_png_sha_mismatch")
            if buf is not None:
                from .listing_image_exif_sanitizer import inspect_png_forensics

                info = inspect_png_forensics(bytes(buf))
                if (
                    info["has_cabx_c2pa"]
                    or info["ai_trace_chunks"]
                    or not info["is_clean_pts_or_canva"]
                ):
                    raise ValueError("unsanitized_ai_metadata_blocked")
            return size
    raise ValueError("image_redirect_limit")


def _resolve_clean_slot_entry(clean_exports, slot, row):
    ce = clean_exports.get(str(slot)) if isinstance(clean_exports, dict) else None
    if not isinstance(ce, dict):
        ce = clean_exports.get(slot) if isinstance(clean_exports, dict) else None
    if (
        not isinstance(ce, dict)
        or ce.get("source_output_sha256") != row.output_sha256
        or not ID.fullmatch(str(ce.get("clean_drive_file_id") or ""))
        or ce.get("clean_drive_file_id") == row.drive_file_id
        or ce.get("clean_drive_file_id") == row.drive_thumbnail_id
        or not SHA.fullmatch(str(ce.get("clean_sha256") or ""))
        or ce.get("zero_ai_trace_verified") is not True
    ):
        raise ValueError("clean_export_identity_invalid")
    return ce


async def prepare(pack, rows, choices, *, target_id, shop, clean_exports=None):
    # Reuse the already-approved root sharing policy. A restricted root is a
    # blocker, never an invitation to grant permissions.
    from .imagegen_root_sharing import run_root_sharing
    from .sms_picked_ten import target_colors

    target_colors(pack, choices)
    if not pack.get("ready_for_mockup_review"):
        raise ValueError("pack_not_ready")
    if (await run_root_sharing(apply=False)).get("state") != "link_viewer":
        raise ValueError("approved_root_not_link_viewer")
    expected = {p["slot"]: p for p in pack["photos"]}
    if not pack.get("verified_ten") or len(rows) != 10 or {r.slot for r in rows} != set(expected):
        raise ValueError("pack_changed")

    sorted_rows = sorted(rows, key=lambda x: x.slot)
    slot_specs = []
    for r in sorted_rows:
        if (
            r.output_sha256 != expected[r.slot]["output_sha256"]
            or not ID.fullmatch(r.drive_file_id or "")
            or r.drive_file_id == r.drive_thumbnail_id
        ):
            raise ValueError("original_identity_changed")
        if clean_exports is not None:
            ce = _resolve_clean_slot_entry(clean_exports, r.slot, r)
            url = "https://drive.google.com/uc?export=download&id=" + ce["clean_drive_file_id"]
            slot_specs.append((r, url, ce["clean_sha256"], True, ce))
        else:
            url = "https://drive.google.com/uc?export=download&id=" + r.drive_file_id
            slot_specs.append((r, url, r.output_sha256, False, None))

    sem = asyncio.Semaphore(VERIFY_CONCURRENCY)
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(25, connect=5),
        trust_env=False,
        follow_redirects=False,
        headers={"Cache-Control": "no-store"},
    ) as client:

        async def _verify_one(spec):
            r, url, expected_sha, forbid_ai, ce = spec
            async with sem:
                sz = await verify_public_png(
                    client, url, expected_sha, MAX_PNG, forbid_ai_metadata=forbid_ai
                )
            if ce is not None:
                ev = {
                    "url": url,
                    "output_sha256": r.output_sha256,
                    "clean_sha256": ce["clean_sha256"],
                    "software": ce.get("software"),
                    "metadata_sanitized": True,
                    "verified_original": True,
                }
            else:
                ev = {
                    "url": url,
                    "output_sha256": r.output_sha256,
                    "verified_original": True,
                }
            return r.slot, sz, ev

        verified = await asyncio.gather(*[_verify_one(sp) for sp in slot_specs])

    total = sum(sz for _, sz, _ in verified)
    if total > MAX_PACK:
        raise ValueError("original_png_size_limit")
    evidence = {slot: ev for slot, _, ev in verified}
    result = plan_chunks(pack, evidence, choices, target_id=target_id, shop=shop)
    return {
        **result,
        "original_bytes_verified": total,
        "metadata_sanitized": clean_exports is not None,
        "target_color_choices_supplied_by_operator": True,
        "live_sms_verified_by_cam": False,
        "no_sharing_changes": True,
    }


async def verify_incremental_originals(pack, rows, slots, *, clean_exports=None):
    """Verify only the next selected PNGs concurrently (preferring sanitized PTS/Canva exports)."""
    if not slots:
        return {}, 0
    from .imagegen_root_sharing import run_root_sharing

    if (await run_root_sharing(apply=False)).get("state") != "link_viewer":
        raise ValueError("approved_root_not_link_viewer")
    expected = {p["slot"]: p for p in pack["photos"]}
    by_slot = {r.slot: r for r in rows}
    if set(by_slot) != set(expected) or len(rows) != len(expected) or len(slots) > 6:
        raise ValueError("pack_changed")

    slot_specs = []
    for slot in slots:
        r = by_slot[slot]
        if (
            r.output_sha256 != expected[slot]["output_sha256"]
            or not ID.fullmatch(r.drive_file_id or "")
            or r.drive_file_id == r.drive_thumbnail_id
        ):
            raise ValueError("original_identity_changed")
        if clean_exports is not None:
            ce = _resolve_clean_slot_entry(clean_exports, slot, r)
            url = "https://drive.google.com/uc?export=download&id=" + ce["clean_drive_file_id"]
            slot_specs.append((slot, r, url, ce["clean_sha256"], True, ce))
        else:
            url = "https://drive.google.com/uc?export=download&id=" + r.drive_file_id
            slot_specs.append((slot, r, url, r.output_sha256, False, None))

    sem = asyncio.Semaphore(VERIFY_CONCURRENCY)
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(25, connect=5),
        trust_env=False,
        follow_redirects=False,
        headers={"Cache-Control": "no-store"},
    ) as client:

        async def _verify_one(spec):
            slot, r, url, expected_sha, forbid_ai, ce = spec
            async with sem:
                sz = await verify_public_png(
                    client, url, expected_sha, MAX_PNG, forbid_ai_metadata=forbid_ai
                )
            if ce is not None:
                ev = {
                    "url": url,
                    "output_sha256": r.output_sha256,
                    "clean_sha256": ce["clean_sha256"],
                    "software": ce.get("software"),
                    "metadata_sanitized": True,
                    "verified_original": True,
                }
            else:
                ev = {
                    "url": url,
                    "output_sha256": r.output_sha256,
                    "verified_original": True,
                }
            return slot, sz, ev

        verified = await asyncio.gather(*[_verify_one(sp) for sp in slot_specs])

    total = sum(sz for _, sz, _ in verified)
    if total > MAX_PACK:
        raise ValueError("original_png_size_limit")
    evidence = {slot: ev for slot, _, ev in verified}
    return evidence, total
