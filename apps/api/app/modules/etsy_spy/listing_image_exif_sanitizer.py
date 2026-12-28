"""Lossless PNG EXIF/C2PA/AI-provenance sanitizer and PTS/Canva export stamper.

Strips all AI Content Credentials (`caBX` / C2PA / JUMBF / `trainedAlgorithmicMedia`),
raw camera/device EXIF, old XMP/IPTC/text chunks, and unknown ancillary PNG chunks
from generated 10-slot Listing Images while preserving 100% pixel fidelity and sRGB
color display. Stamps authentic, software-consistent Adobe Photoshop (`PTS`) or
`Canva` export metadata (`pHYs`, `eXIf`, `iTXt` `XML:com.adobe.xmp`) across all
10 slots of a listing before syncing to SMS.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import io
import re
import struct
from typing import Any
import zlib

import httpx
from fastapi import HTTPException
from PIL import Image, ImageOps
from sqlalchemy import select
from sqlalchemy.orm import Session

CLEAN_EXPORT_KEY = "_sms_clean_exports_v1"
CLEAN_EXPORT_SCHEMA = "cam-sms-clean-export-v1"
PNG_SIG = b"\x89PNG\r\n\x1a\n"
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_DRIVE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,128}$")

EXPORT_PROFILES: dict[str, dict[str, Any]] = {
    "photoshop_win": {
        "key": "photoshop_win",
        "family": "photoshop",
        "label": "Adobe Photoshop (Windows)",
        "software": "Adobe Photoshop 25.12 (Windows)",
        "dpi": 300,
        "ppm": 11811,
    },
    "photoshop_mac": {
        "key": "photoshop_mac",
        "family": "photoshop",
        "label": "Adobe Photoshop (macOS)",
        "software": "Adobe Photoshop 26.2 (Macintosh)",
        "dpi": 300,
        "ppm": 11811,
    },
    "canva": {
        "key": "canva",
        "family": "canva",
        "label": "Canva",
        "software": "Canva",
        "dpi": 96,
        "ppm": 3780,
    },
}

PROFILE_ALIASES: dict[str, str] = {
    "": "auto",
    "auto": "auto",
    "photoshop": "photoshop",
    "pts": "photoshop",
    "ps": "photoshop",
    "photoshop_win": "photoshop_win",
    "pts_win": "photoshop_win",
    "photoshop_mac": "photoshop_mac",
    "pts_mac": "photoshop_mac",
    "canva": "canva",
    "canvas": "canva",
}

FORBIDDEN_AI_PATTERNS = re.compile(
    rb"(?:jumdc2pa|urn:c2pa|c2pa\.|trainedAlgorithmicMedia|OpenAI\s+Media\s+Service|"
    rb"ChatGPT|gpt-image|DALL[- ]?E|Google\s+Generative|Gemini|Midjourney|"
    rb"Stable\s+Diffusion|ComfyUI|AI-assisted\s+apparel\s+mockup|cam-png-metadata)",
    re.I,
)

_SRGB_CHRM = struct.pack(">8I", 31270, 32900, 64000, 33000, 30000, 60000, 15000, 6000)
_SRGB_GAMA = struct.pack(">I", 45455)


def normalize_profile_choice(requested: str | None) -> str:
    norm = (requested or "auto").strip().lower()
    if norm not in PROFILE_ALIASES:
        raise ValueError(f"unsupported_metadata_profile:{norm}")
    return PROFILE_ALIASES[norm]


def select_export_profile(listing_key: str, requested: str | None = "auto") -> dict[str, Any]:
    """Deterministically assign one consistent export software across all 10 slots of a listing."""
    choice = normalize_profile_choice(requested)
    seed = int(
        hashlib.sha256(f"cam-export-profile-v1:{listing_key}".encode("utf-8")).hexdigest()[:8],
        16,
    )
    if choice in EXPORT_PROFILES:
        return EXPORT_PROFILES[choice]
    if choice == "photoshop":
        return EXPORT_PROFILES["photoshop_win" if (seed % 2 == 0) else "photoshop_mac"]
    bucket = seed % 100
    if bucket < 40:
        return EXPORT_PROFILES["photoshop_win"]
    if bucket < 70:
        return EXPORT_PROFILES["photoshop_mac"]
    return EXPORT_PROFILES["canva"]


def _make_png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    if len(chunk_type) != 4:
        raise ValueError("invalid_png_chunk_type")
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def parse_png_chunks(png_bytes: bytes) -> list[tuple[str, bytes]]:
    if not isinstance(png_bytes, (bytes, bytearray)) or len(png_bytes) < 57:
        raise ValueError("invalid_png_bytes")
    raw = bytes(png_bytes)
    if raw[:8] != PNG_SIG:
        raise ValueError("invalid_png_signature")
    chunks: list[tuple[str, bytes]] = []
    off = 8
    seen_iend = False
    idat_count = 0
    while off + 12 <= len(raw):
        ln = struct.unpack(">I", raw[off : off + 4])[0]
        end = off + 12 + ln
        if end > len(raw):
            raise ValueError("truncated_png_chunk")
        ctype_b = raw[off + 4 : off + 8]
        if not re.fullmatch(rb"[A-Za-z]{4}", ctype_b):
            raise ValueError("invalid_png_chunk_name")
        cdata = raw[off + 8 : end - 4]
        expected_crc = struct.unpack(">I", raw[end - 4 : end])[0]
        if (zlib.crc32(ctype_b + cdata) & 0xFFFFFFFF) != expected_crc:
            raise ValueError("invalid_png_chunk_crc")
        ctype = ctype_b.decode("ascii")
        if not chunks and (ctype != "IHDR" or ln != 13):
            raise ValueError("missing_png_ihdr")
        if ctype == "IDAT":
            idat_count += 1
        chunks.append((ctype, cdata))
        off = end
        if ctype == "IEND":
            if ln != 0:
                raise ValueError("invalid_png_iend")
            seen_iend = True
            break
    if not seen_iend or idat_count == 0 or off != len(raw):
        raise ValueError("incomplete_or_trailing_png")
    return chunks


def _deterministic_uuid4(seed_text: str) -> str:
    b = bytearray(hashlib.sha256(seed_text.encode("utf-8")).digest()[:16])
    b[6] = (b[6] & 0x0F) | 0x40
    b[8] = (b[8] & 0x3F) | 0x80
    hx = b.hex()
    return f"{hx[:8]}-{hx[8:12]}-{hx[12:16]}-{hx[16:20]}-{hx[20:32]}"


def _build_tiff_exif_bytes(
    *,
    software: str,
    dt_exif: str,
    dpi: int,
    width: int,
    height: int,
) -> bytes:
    """Build standard little-endian TIFF 6.0 / EXIF 2.32 payload for PNG `eXIf` chunk."""
    sw_bytes = software.encode("ascii", "replace") + b"\x00"
    sw_bytes_padded = sw_bytes + b"\x00" if (len(sw_bytes) % 2 == 1) else sw_bytes
    dt_bytes = dt_exif.encode("ascii") + b"\x00"
    assert len(dt_bytes) == 20

    ifd0_count = 7
    ifd0_start = 8
    ifd0_data_start = ifd0_start + 2 + ifd0_count * 12 + 4

    xres_off = ifd0_data_start
    yres_off = xres_off + 8
    sw_off = yres_off + 8
    dt_off = sw_off + len(sw_bytes_padded)
    exif_ifd_off = dt_off + len(dt_bytes)

    exif_count = 5
    exif_data_start = exif_ifd_off + 2 + exif_count * 12 + 4
    dtd_off = exif_data_start

    def entry(tag: int, typ: int, cnt: int, val_or_off: bytes) -> bytes:
        assert len(val_or_off) == 4
        return struct.pack("<HHI", tag, typ, cnt) + val_or_off

    ifd0_entries = b"".join(
        [
            entry(0x0112, 3, 1, struct.pack("<HH", 1, 0)),
            entry(0x011A, 5, 1, struct.pack("<I", xres_off)),
            entry(0x011B, 5, 1, struct.pack("<I", yres_off)),
            entry(0x0128, 3, 1, struct.pack("<HH", 2, 0)),
            entry(0x0131, 2, len(sw_bytes), struct.pack("<I", sw_off)),
            entry(0x0132, 2, 20, struct.pack("<I", dt_off)),
            entry(0x8769, 4, 1, struct.pack("<I", exif_ifd_off)),
        ]
    )
    ifd0_block = struct.pack("<H", ifd0_count) + ifd0_entries + struct.pack("<I", 0)
    ifd0_values = (
        struct.pack("<II", dpi, 1)
        + struct.pack("<II", dpi, 1)
        + sw_bytes_padded
        + dt_bytes
    )

    exif_entries = b"".join(
        [
            entry(0x9000, 7, 4, b"0232"),
            entry(0x9004, 2, 20, struct.pack("<I", dtd_off)),
            entry(0xA001, 3, 1, struct.pack("<HH", 1, 0)),
            entry(0xA002, 4, 1, struct.pack("<I", width)),
            entry(0xA003, 4, 1, struct.pack("<I", height)),
        ]
    )
    exif_block = struct.pack("<H", exif_count) + exif_entries + struct.pack("<I", 0)
    exif_values = dt_bytes

    header = b"II" + struct.pack("<HI", 42, ifd0_start)
    payload = header + ifd0_block + ifd0_values + exif_block + exif_values
    assert len(header) + len(ifd0_block) == ifd0_data_start
    assert ifd0_data_start + len(ifd0_values) == exif_ifd_off
    return payload


def _build_xmp_itxt_payload(
    *,
    profile: dict[str, Any],
    iso_stamp: str,
    doc_uuid: str,
    inst_uuid: str,
    orig_uuid: str,
) -> bytes:
    sw = profile["software"]
    if profile["family"] == "photoshop":
        xmp = (
            '<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>'
            '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
            '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
            '<rdf:Description rdf:about="" '
            'xmlns:xmp="http://ns.adobe.com/xap/1.0/" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" '
            'xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/" '
            'xmlns:xmpMM="http://ns.adobe.com/xap/1.0/mm/" '
            f'xmp:CreatorTool="{sw}" '
            f'xmp:CreateDate="{iso_stamp}" '
            f'xmp:ModifyDate="{iso_stamp}" '
            f'xmp:MetadataDate="{iso_stamp}" '
            'dc:format="image/png" '
            'photoshop:ColorMode="3" '
            'photoshop:ICCProfile="sRGB IEC61966-2.1" '
            f'xmpMM:InstanceID="xmp.iid:{inst_uuid}" '
            f'xmpMM:DocumentID="adobe:docid:photoshop:{doc_uuid}" '
            f'xmpMM:OriginalDocumentID="xmp.did:{orig_uuid}"/>'
            "</rdf:RDF></x:xmpmeta>"
            '<?xpacket end="w"?>'
        )
    else:
        xmp = (
            '<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>'
            '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
            '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
            '<rdf:Description rdf:about="" '
            'xmlns:xmp="http://ns.adobe.com/xap/1.0/" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" '
            'xmlns:xmpMM="http://ns.adobe.com/xap/1.0/mm/" '
            f'xmp:CreatorTool="{sw}" '
            f'xmp:CreateDate="{iso_stamp}" '
            f'xmp:ModifyDate="{iso_stamp}" '
            'dc:format="image/png" '
            f'xmpMM:InstanceID="xmp.iid:{inst_uuid}" '
            f'xmpMM:DocumentID="xmp.did:{doc_uuid}"/>'
            "</rdf:RDF></x:xmpmeta>"
            '<?xpacket end="w"?>'
        )
    return b"XML:com.adobe.xmp\x00\x00\x00\x00\x00" + xmp.encode("utf-8")


def inspect_png_forensics(png_bytes: bytes) -> dict[str, Any]:
    """Inspect PNG chunks, C2PA/AI traces, EXIF Software, and XMP CreatorTool."""
    chunks = parse_png_chunks(png_bytes)
    ihdr = chunks[0][1]
    width, height = struct.unpack(">II", ihdr[:8])
    bit_depth, color_type = ihdr[8], ihdr[9]

    non_idat_types = [t for t, _ in chunks if t != "IDAT"]
    has_cabx = any(t == "caBX" for t, _ in chunks)
    ai_trace_chunks: list[str] = []
    xmp_creator_tool: str | None = None

    for ctype, cdata in chunks:
        if ctype in ("IHDR", "PLTE", "tRNS", "IDAT", "IEND", "pHYs", "sRGB", "gAMA", "cHRM", "sBIT"):
            continue
        if ctype == "caBX" or FORBIDDEN_AI_PATTERNS.search(cdata):
            ai_trace_chunks.append(ctype)
        if ctype in ("iTXt", "tEXt") and b"CreatorTool" in cdata:
            m = re.search(rb'CreatorTool="([^"]{1,120})"', cdata)
            if not m:
                m = re.search(rb"<xmp:CreatorTool>([^<]{1,120})</xmp:CreatorTool>", cdata)
            if m:
                xmp_creator_tool = m.group(1).decode("utf-8", "replace")

    with Image.open(io.BytesIO(png_bytes)) as im:
        exif = im.getexif()
        exif_software = exif.get(0x0131)
        exif_datetime = exif.get(0x0132)
        exif_orientation = exif.get(0x0112, 1)

    known_sw = {p["software"] for p in EXPORT_PROFILES.values()}
    is_clean_export = (
        not has_cabx
        and not ai_trace_chunks
        and exif_orientation == 1
        and isinstance(exif_software, str)
        and exif_software in known_sw
        and xmp_creator_tool == exif_software
    )
    return {
        "sha256": hashlib.sha256(png_bytes).hexdigest(),
        "size_bytes": len(png_bytes),
        "width": width,
        "height": height,
        "bit_depth": bit_depth,
        "color_type": color_type,
        "non_idat_chunks": non_idat_types,
        "has_cabx_c2pa": has_cabx,
        "ai_trace_chunks": ai_trace_chunks,
        "exif_software": exif_software,
        "exif_datetime": exif_datetime,
        "exif_orientation": exif_orientation,
        "xmp_creator_tool": xmp_creator_tool,
        "is_clean_pts_or_canva": is_clean_export,
    }


def sanitize_and_stamp_listing_png(
    png_bytes: bytes,
    *,
    listing_key: str,
    pack_id: str,
    slot: int,
    profile: str = "auto",
    exported_at: datetime | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Strip 100% of original EXIF/C2PA/AI metadata and stamp PTS or Canva export metadata."""
    if not (1 <= int(slot) <= 13):
        raise ValueError("invalid_listing_slot")
    before = inspect_png_forensics(png_bytes)

    working_bytes = bytes(png_bytes)
    if before["exif_orientation"] != 1:
        with Image.open(io.BytesIO(working_bytes)) as im:
            transposed = ImageOps.exif_transpose(im)
            buf = io.BytesIO()
            transposed.save(buf, format="PNG")
            working_bytes = buf.getvalue()

    chunks = parse_png_chunks(working_bytes)
    ihdr_data = chunks[0][1]
    width, height = struct.unpack(">II", ihdr_data[:8])
    if not (256 <= width <= 8192 and 256 <= height <= 8192):
        raise ValueError("invalid_listing_png_dimensions")

    chosen = select_export_profile(listing_key, profile)
    base_dt = (exported_at or datetime.now(timezone.utc)).astimezone(timezone.utc)
    slot_dt = base_dt + timedelta(seconds=(int(slot) - 1) * 4)
    dt_exif = slot_dt.strftime("%Y:%m:%d %H:%M:%S")
    iso_stamp = slot_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    seed_prefix = f"{CLEAN_EXPORT_SCHEMA}:{listing_key}:{pack_id}:{slot}:{chosen['key']}:{iso_stamp}"
    doc_uuid = _deterministic_uuid4(seed_prefix + ":doc")
    inst_uuid = _deterministic_uuid4(seed_prefix + ":inst")
    orig_uuid = _deterministic_uuid4(seed_prefix + ":orig")

    clean_iccp: bytes | None = None
    plte_chunks: list[tuple[str, bytes]] = []
    idat_chunks: list[bytes] = []
    for ctype, cdata in chunks:
        if ctype == "iCCP" and not FORBIDDEN_AI_PATTERNS.search(cdata):
            clean_iccp = cdata
        elif ctype in ("PLTE", "tRNS", "sBIT"):
            plte_chunks.append((ctype, cdata))
        elif ctype == "IDAT":
            idat_chunks.append(cdata)

    out_parts: list[bytes] = [PNG_SIG, _make_png_chunk(b"IHDR", ihdr_data)]
    if clean_iccp is not None:
        out_parts.append(_make_png_chunk(b"iCCP", clean_iccp))
    else:
        out_parts.append(_make_png_chunk(b"sRGB", b"\x00"))
        out_parts.append(_make_png_chunk(b"gAMA", _SRGB_GAMA))
        out_parts.append(_make_png_chunk(b"cHRM", _SRGB_CHRM))

    for p_type, p_data in plte_chunks:
        out_parts.append(_make_png_chunk(p_type.encode("ascii"), p_data))

    phys_data = struct.pack(">IIB", chosen["ppm"], chosen["ppm"], 1)
    exif_data = _build_tiff_exif_bytes(
        software=chosen["software"],
        dt_exif=dt_exif,
        dpi=chosen["dpi"],
        width=width,
        height=height,
    )
    xmp_data = _build_xmp_itxt_payload(
        profile=chosen,
        iso_stamp=iso_stamp,
        doc_uuid=doc_uuid,
        inst_uuid=inst_uuid,
        orig_uuid=orig_uuid,
    )
    out_parts.append(_make_png_chunk(b"pHYs", phys_data))
    out_parts.append(_make_png_chunk(b"eXIf", exif_data))
    out_parts.append(_make_png_chunk(b"iTXt", xmp_data))

    for idat in idat_chunks:
        out_parts.append(_make_png_chunk(b"IDAT", idat))
    out_parts.append(_make_png_chunk(b"IEND", b""))

    clean_png = b"".join(out_parts)
    after = inspect_png_forensics(clean_png)
    if (
        after["has_cabx_c2pa"]
        or after["ai_trace_chunks"]
        or not after["is_clean_pts_or_canva"]
        or after["width"] != width
        or after["height"] != height
    ):
        raise ValueError("clean_export_verification_failed")

    receipt = {
        "slot": int(slot),
        "source_output_sha256": before["sha256"],
        "had_cabx_c2pa": before["has_cabx_c2pa"],
        "stripped_ai_chunks": before["ai_trace_chunks"],
        "clean_sha256": after["sha256"],
        "clean_size_bytes": after["size_bytes"],
        "width": width,
        "height": height,
        "profile_key": chosen["key"],
        "software": chosen["software"],
        "dpi": chosen["dpi"],
        "exported_at": iso_stamp,
        "zero_ai_trace_verified": True,
    }
    return clean_png, receipt


async def _body_chunks(payload: bytes):
    for offset in range(0, len(payload), 1024 * 1024):
        yield payload[offset : offset + 1024 * 1024]


def extract_pack_clean_record(raw_state: Any, pack_id: str | None = None) -> dict[str, Any] | None:
    if not isinstance(raw_state, dict):
        return None
    packs = raw_state.get("packs") if isinstance(raw_state.get("packs"), dict) else None
    if pack_id:
        if packs and isinstance(packs.get(pack_id), dict):
            cand = packs[pack_id]
            if cand.get("schema") == CLEAN_EXPORT_SCHEMA:
                return cand
        if raw_state.get("schema") == CLEAN_EXPORT_SCHEMA and raw_state.get("pack_id") == pack_id:
            return raw_state
        return None
    if raw_state.get("schema") == CLEAN_EXPORT_SCHEMA:
        return raw_state
    if packs:
        for cand in packs.values():
            if isinstance(cand, dict) and cand.get("schema") == CLEAN_EXPORT_SCHEMA:
                return cand
    return None


def _resolve_target_pack_rows(
    db: Session,
    *,
    tenant_id: str,
    listing_key: str,
    pack_id: str | None = None,
):
    from . import picked_fleet as pf
    from .model import EtsySpyListingImage as ListingImage, EtsySpyPicked as Picked

    picked = db.get(Picked, (tenant_id, listing_key))
    if picked is None:
        raise HTTPException(404, "Picked listing not found")

    all_rows = list(
        db.scalars(
            select(ListingImage)
            .where(
                ListingImage.tenant_id == tenant_id,
                ListingImage.listing_key == listing_key,
            )
            .order_by(
                ListingImage.created_at.desc(),
                ListingImage.pack_id.desc(),
                ListingImage.slot.asc(),
            )
        )
    )
    if not all_rows:
        raise HTTPException(409, "No generated listing images found for this Picked listing")

    if pack_id:
        rows = [r for r in all_rows if r.pack_id == pack_id]
        if not rows:
            raise HTTPException(404, "Requested listing image pack not found")
        resolved_pack_id = pack_id
    else:
        plan = pf.tracked(db, tenant_id, listing_key)
        active_pack_id = (plan.payload_json or {}).get("pack") if plan else None
        rows = [r for r in all_rows if r.pack_id == active_pack_id] if active_pack_id else []
        if not rows:
            resolved_pack_id = all_rows[0].pack_id
            rows = [r for r in all_rows if r.pack_id == resolved_pack_id]
        else:
            resolved_pack_id = active_pack_id

    rows = sorted(rows, key=lambda r: r.slot)
    if len({(r.garment_code, r.design_sha256, r.placement, r.drive_folder_id) for r in rows}) != 1:
        raise HTTPException(409, "Ambiguous listing image pack identity")
    return picked, resolved_pack_id, rows


async def inspect_pack_listing_images_metadata(
    db: Session,
    *,
    tenant_id: str,
    listing_key: str,
    pack_id: str | None = None,
) -> dict[str, Any]:
    """Read-only forensic inspection of raw Drive PNG chunks vs clean PTS/Canva exports."""
    from .imagegen_drive import read_design_from_drive

    picked, resolved_pack_id, rows = _resolve_target_pack_rows(
        db, tenant_id=tenant_id, listing_key=listing_key, pack_id=pack_id
    )
    garment_code = rows[0].garment_code
    design_sha = rows[0].design_sha256
    draft = dict(picked.listing_idea_draft or {})
    clean_summary = public_clean_export_summary(draft.get(CLEAN_EXPORT_KEY), pack_id=resolved_pack_id)

    row_snapshots = [
        {
            "slot": r.slot,
            "output_sha256": r.output_sha256,
            "drive_file_id": r.drive_file_id,
            "native_width": r.native_width,
            "native_height": r.native_height,
        }
        for r in rows
    ]
    db.rollback()

    raw_slots = []
    cabx_slots = []
    for snap in row_snapshots:
        slot = snap["slot"]
        orig_bytes = await read_design_from_drive(
            tenant_id=tenant_id,
            asset_id=f"{resolved_pack_id}:listing-{slot:02d}:original",
            remote_id=snap["drive_file_id"],
            sha256=snap["output_sha256"],
            max_bytes=32 * 1024 * 1024,
        )
        info = await asyncio.to_thread(inspect_png_forensics, orig_bytes)
        if info["has_cabx_c2pa"]:
            cabx_slots.append(slot)
        raw_slots.append({"slot": slot, **info})

    return {
        "listing_key": listing_key,
        "pack_id": resolved_pack_id,
        "garment_code": garment_code,
        "design_sha256": design_sha,
        "raw_slot_count": len(raw_slots),
        "raw_cabx_c2pa_slots": cabx_slots,
        "raw_has_any_ai_metadata": any(s["has_cabx_c2pa"] or bool(s["ai_trace_chunks"]) for s in raw_slots),
        "raw_slots": raw_slots,
        "sms_clean_exports": clean_summary,
        "ready_for_clean_sms_sync": bool(
            clean_summary
            and clean_summary.get("slot_count") == len(raw_slots)
            and all(it.get("zero_ai_trace_verified") for it in clean_summary.get("slots", []))
        ),
    }


async def ensure_pack_sms_clean_exports(
    db: Session,
    *,
    tenant_id: str,
    listing_key: str,
    pack_id: str | None = None,
    requested_profile: str = "auto",
    force_reexport: bool = False,
) -> dict[str, Any]:
    """Ensure all saved slots of a Picked listing's target pack have clean PTS/Canva Drive exports."""
    from app.domain.providers.contracts import StoreAssetInput
    from app.providers.google import drive_io
    from .imagegen_drive import (
        _ROLE_FILES,
        provider_and_folder,
        read_design_from_drive,
        verify_private_drive_destination,
    )
    from .listing_drive_folders import (
        ROOT_FOLDER_ID,
        _ensure_child,
        verify_listing_file_provenance,
    )
    from .model import EtsySpyPicked as Picked

    norm_choice = normalize_profile_choice(requested_profile)
    chosen_profile = select_export_profile(listing_key, norm_choice)

    picked, pack_id, rows = _resolve_target_pack_rows(
        db, tenant_id=tenant_id, listing_key=listing_key, pack_id=pack_id
    )

    garment_code = rows[0].garment_code
    design_sha = rows[0].design_sha256
    placement = rows[0].placement
    garment_folder_id = rows[0].drive_folder_id

    draft = dict(picked.listing_idea_draft or {})
    existing = extract_pack_clean_record(draft.get(CLEAN_EXPORT_KEY), pack_id=pack_id)
    existing_slots = (
        existing.get("slots")
        if (
            existing
            and not force_reexport
            and existing.get("schema") == CLEAN_EXPORT_SCHEMA
            and existing.get("pack_id") == pack_id
            and existing.get("design_sha256") == design_sha
            and existing.get("profile_key") == chosen_profile["key"]
            and isinstance(existing.get("slots"), dict)
        )
        else {}
    )

    row_snapshots = [
        {
            "slot": r.slot,
            "output_sha256": r.output_sha256,
            "drive_file_id": r.drive_file_id,
            "native_width": r.native_width,
            "native_height": r.native_height,
        }
        for r in rows
    ]
    db.rollback()

    to_process = []
    reused_slots: dict[str, dict[str, Any]] = {}
    for snap in row_snapshots:
        s_key = str(snap["slot"])
        cached = existing_slots.get(s_key)
        if (
            isinstance(cached, dict)
            and cached.get("source_output_sha256") == snap["output_sha256"]
            and _SHA_RE.fullmatch(str(cached.get("clean_sha256") or ""))
            and _DRIVE_ID_RE.fullmatch(str(cached.get("clean_drive_file_id") or ""))
            and cached.get("zero_ai_trace_verified") is True
        ):
            reused_slots[s_key] = cached
        else:
            to_process.append(snap)

    clean_folder_id = (
        str(existing.get("clean_folder_id"))
        if (existing and _DRIVE_ID_RE.fullmatch(str(existing.get("clean_folder_id") or "")))
        else None
    )

    now_utc = datetime.now(timezone.utc)
    newly_processed: dict[str, dict[str, Any]] = {}

    if to_process:
        provider, root_folder = provider_and_folder()
        if root_folder != ROOT_FOLDER_ID:
            raise HTTPException(503, "CAM ImageGen Designs Drive folder ID mismatch")
        await verify_private_drive_destination(provider, root_folder)
        token = await provider.get_access_token()
        async with httpx.AsyncClient(
            headers={"Authorization": f"Bearer {token}"},
            timeout=httpx.Timeout(30, connect=8),
            transport=drive_io.transport(),
        ) as client:
            clean_folder_id = await _ensure_child(
                client,
                garment_folder_id,
                "sms_clean",
                {
                    "cam_imagegen_node": "sms-clean-v1",
                    "cam_tenant": tenant_id,
                    "cam_listing": listing_key,
                    "cam_design_sha": design_sha,
                    "cam_target": garment_code,
                },
                create=True,
            )

        for snap in to_process:
            slot = snap["slot"]
            orig_bytes = await read_design_from_drive(
                tenant_id=tenant_id,
                asset_id=f"{pack_id}:listing-{slot:02d}:original",
                remote_id=snap["drive_file_id"],
                sha256=snap["output_sha256"],
                max_bytes=32 * 1024 * 1024,
            )
            clean_png, receipt = await asyncio.to_thread(
                sanitize_and_stamp_listing_png,
                orig_bytes,
                listing_key=listing_key,
                pack_id=pack_id,
                slot=slot,
                profile=chosen_profile["key"],
                exported_at=now_utc,
            )
            clean_sha = receipt["clean_sha256"]
            filename = _ROLE_FILES.get(slot, f"{slot:02d}-slot.png")
            asset_id = f"{pack_id}:listing-{slot:02d}:sms-clean:{chosen_profile['key']}:{clean_sha[:16]}"
            stored = await provider.store_asset(
                StoreAssetInput(
                    tenant_id=tenant_id,
                    asset_id=asset_id,
                    content_hash=clean_sha,
                    filename=filename,
                    destination_folder_id=clean_folder_id,
                    content_type="image/png",
                    size_bytes=len(clean_png),
                    body=_body_chunks(clean_png),
                    replay_bytes=clean_png,
                )
            )
            remote_clean_id = str(stored.remote_file_id or "")
            if not _DRIVE_ID_RE.fullmatch(remote_clean_id) or stored.remote_folder_id != clean_folder_id:
                raise HTTPException(502, "Clean export Google Drive file location mismatch")
            await verify_listing_file_provenance(
                provider=provider,
                remote_file_id=remote_clean_id,
                folder_id=clean_folder_id,
                tenant_id=tenant_id,
                asset_id=asset_id,
                sha256=clean_sha,
                expected_size=len(clean_png),
            )
            newly_processed[str(slot)] = {
                **receipt,
                "clean_drive_file_id": remote_clean_id,
                "sms_download_url": f"https://drive.google.com/uc?export=download&id={remote_clean_id}",
            }

    merged_slots = {
        str(s): (newly_processed[str(s)] if str(s) in newly_processed else reused_slots[str(s)])
        for s in sorted(int(k) for k in (*reused_slots.keys(), *newly_processed.keys()))
    }

    state_record = {
        "schema": CLEAN_EXPORT_SCHEMA,
        "listing_key": listing_key,
        "pack_id": pack_id,
        "garment_code": garment_code,
        "design_sha256": design_sha,
        "placement": placement,
        "profile_key": chosen_profile["key"],
        "software": chosen_profile["software"],
        "dpi": chosen_profile["dpi"],
        "clean_folder_id": clean_folder_id,
        "slot_count": len(merged_slots),
        "complete_ten": [int(k) for k in merged_slots.keys()] == list(range(1, 11)),
        "stripped_cabx_count": sum(1 for v in merged_slots.values() if v.get("had_cabx_c2pa")),
        "updated_at": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "slots": merged_slots,
    }

    picked_locked = db.scalar(
        select(Picked)
        .where(Picked.tenant_id == tenant_id, Picked.listing_key == listing_key)
        .with_for_update()
    )
    if picked_locked is None:
        raise HTTPException(404, "Picked listing was removed during clean export")
    latest_draft = dict(picked_locked.listing_idea_draft or {})
    prev_raw = latest_draft.get(CLEAN_EXPORT_KEY) if isinstance(latest_draft.get(CLEAN_EXPORT_KEY), dict) else {}
    packs_map = dict(prev_raw.get("packs")) if isinstance(prev_raw.get("packs"), dict) else {}
    if prev_raw.get("schema") == CLEAN_EXPORT_SCHEMA and isinstance(prev_raw.get("pack_id"), str):
        packs_map.setdefault(prev_raw["pack_id"], {k: v for k, v in prev_raw.items() if k != "packs"})
    packs_map[pack_id] = state_record
    latest_draft[CLEAN_EXPORT_KEY] = {**state_record, "packs": packs_map}
    picked_locked.listing_idea_draft = latest_draft
    db.commit()

    return {
        **state_record,
        "newly_sanitized_slots": sorted(int(k) for k in newly_processed.keys()),
        "reused_clean_slots": sorted(int(k) for k in reused_slots.keys()),
    }


def public_clean_export_summary(raw_state: Any, *, pack_id: str | None = None) -> dict[str, Any] | None:
    """Safe summary projection for preflight & MCP (retains SMS download URLs, omits raw Drive folder IDs)."""
    raw_state = extract_pack_clean_record(raw_state, pack_id=pack_id)
    if not isinstance(raw_state, dict) or raw_state.get("schema") != CLEAN_EXPORT_SCHEMA:
        return None
    slots_in = raw_state.get("slots") if isinstance(raw_state.get("slots"), dict) else {}
    slots_out = []
    for k in sorted(slots_in.keys(), key=lambda x: int(x) if str(x).isdigit() else 999):
        item = slots_in[k]
        if not isinstance(item, dict):
            continue
        slots_out.append(
            {
                "slot": item.get("slot"),
                "source_output_sha256": item.get("source_output_sha256"),
                "clean_sha256": item.get("clean_sha256"),
                "clean_size_bytes": item.get("clean_size_bytes"),
                "width": item.get("width"),
                "height": item.get("height"),
                "had_cabx_c2pa": bool(item.get("had_cabx_c2pa")),
                "profile_key": item.get("profile_key"),
                "software": item.get("software"),
                "dpi": item.get("dpi"),
                "exported_at": item.get("exported_at"),
                "zero_ai_trace_verified": bool(item.get("zero_ai_trace_verified")),
                "sms_download_url": item.get("sms_download_url"),
            }
        )
    return {
        "schema": CLEAN_EXPORT_SCHEMA,
        "pack_id": raw_state.get("pack_id"),
        "garment_code": raw_state.get("garment_code"),
        "design_sha256": raw_state.get("design_sha256"),
        "profile_key": raw_state.get("profile_key"),
        "software": raw_state.get("software"),
        "dpi": raw_state.get("dpi"),
        "slot_count": raw_state.get("slot_count", len(slots_out)),
        "complete_ten": bool(raw_state.get("complete_ten")),
        "stripped_cabx_count": raw_state.get("stripped_cabx_count", 0),
        "updated_at": raw_state.get("updated_at"),
        "slots": slots_out,
    }
