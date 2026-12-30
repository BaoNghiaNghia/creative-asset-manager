"""Post-extraction Design PNG Trademark (OCR Phrase) & Visual IP Screening Worker.

Automatically screens transparent extracted Design PNGs (`etsy_design_extract`) across
both Picked and Eligible listings (Etsy + Amazon `98...` redesign keys).

Architecture:
- Immutable SHA-256 cache in `etsy_spy_trademark_checks` (`agent_id='cam-design-tm-v2'`,
  `kind='design_sha'`, `check_id='sha:<sha256>'`) so identical extracted PNGs are never
  analyzed twice.
- Materialized per-listing verdict (`kind='design_listing'`, `check_id='lst:<listing_key>'`)
  enabling zero-N+1 SQL joins and server-side filtering across `/listings`.
- Alpha-aware high-contrast backdrop compositing + ink-bbox cropping so white-ink,
  black-ink, curved, vintage, and halftone typography on transparent PNGs are razor-sharp.
- Uses CAM's 13-credential Gemini Flash-Lite pool round-robin with Codex CLI fallback;
  never holds a DB session during Google Drive or AI network I/O.
"""
from __future__ import annotations

import asyncio
import base64
from contextlib import closing
from datetime import datetime, timezone
from io import BytesIO
import itertools
import json
import logging
import os
from pathlib import Path
import re
from typing import Any

import httpx
from PIL import Image
from sqlalchemy import and_, desc, inspect as sa_inspect, or_, select, text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.modules.ai_operations.credentials import (
    CreativeAiCredentialRepository,
    CreativeCredentialError,
    creative_credential_cipher,
)
from app.modules.processing.model import ProcessingJobModel
from .design_artifacts import project_design_assets
from .extraction import EXTRACTION_JOB_TYPE, extraction_job_allowed
from .model import EtsySpyPicked, EtsySpyTrademark
from .phrase_screening_v2 import (
    open_index as open_phrase_index,
    resolve_index_path,
    screen_design_phrases,
)

LOG = logging.getLogger("uvicorn.error")

DESIGN_TM_AGENT_ID = "cam-design-tm-v2"
DESIGN_TM_SOURCE = "Extracted Design TM & IP V2"
KIND_DESIGN_SHA = "design_sha"
KIND_DESIGN_LISTING = "design_listing"

GEMINI_VISION_MODELS: tuple[str, ...] = (
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-2.5-flash-lite",
    "gemini-2.5-flash",
)

BATCH_LIMIT = 4
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_ROUND_ROBIN_COUNTER = itertools.count()

PUBLIC_DOMAIN_FIGURES = frozenset({
    "jesus", "jesus christ", "virgin mary", "santa", "santa claus", "saint nicholas",
    "george washington", "abraham lincoln", "thomas jefferson", "benjamin franklin",
    "albert einstein", "william shakespeare", "vincent van gogh", "mona lisa",
    "statue of liberty", "uncle sam", "grim reaper", "bigfoot", "sasquatch",
})

GENERIC_NON_IP_SUBJECTS = frozenset({
    "none", "generic", "original", "unknown", "n/a", "cartoon goose", "silly goose",
    "generic cat", "generic dog", "generic bear", "generic frog", "generic skeleton",
    "generic skull", "generic cowboy", "generic flower", "generic dinosaur",
})

DESIGN_VISION_PROMPT = """Inspect this extracted print-on-demand apparel design graphic (transparent PNG composited onto a flat backdrop for legibility).

Perform two exact tasks and respond ONLY with one valid JSON object matching the schema below:

1. "extracted_phrases": Read ALL visible text, slogans, quotes, or brand lettering inside the design as intact phrases/clauses (preserve exact spelling; read curved, arched, varsity, script, retro, vertical, or distressed text accurately). Group words that belong to the same continuous phrase or sentence together—NEVER split a phrase into isolated single words. Return [] if there is no readable text.

2. "visual_ip": Inspect the artwork/illustration/photo ONLY for third-party copyright, trademark logo, or celebrity right-of-publicity violations:
   - "character": Specific recognizable copyrighted characters from movies, cartoons, anime, video games, comics, TV, or books (e.g., Snoopy, Grinch, Mickey Mouse, Pikachu, Kuromi, Hello Kitty, Bluey, SpongeBob, Spider-Man, Totoro, Nezuko, Darth Vader, Mario, Stitch). Do NOT flag generic non-franchise animals, skeletons, flowers, or original clipart.
   - "logo": Recognizable corporate/brand logos, luxury monograms, car emblems, or pro/college sports team & NCAA logos/mascots (e.g., Nike Swoosh, Harley shield, NFL/NBA/MLB/NCAA team logos, Georgia 'G', Dr Pepper logo).
   - "celebrity": Recognizable real-person photo, portrait, or caricature of a celebrity, singer, band, actor, modern politician, or pro/college athlete (e.g., Taylor Swift, Ryan Gosling, Joe Burrow, Morgan Wallen, Kobe Bryant). Public-domain historical/religious/folklore figures (Jesus, Santa Claus, George Washington, Abraham Lincoln) are NOT violations.

JSON format:
{
  "extracted_phrases": ["EXACT PHRASE 1", "EXACT PHRASE 2"],
  "visual_ip": {
    "has_violation": false,
    "risk": "clear",
    "category": "none",
    "entity_name": "",
    "owner": "",
    "confidence": 0.0,
    "reason": ""
  }
}
Rules for visual_ip.risk:
- "conflict": Clear, specific recognizable copyrighted character, trademark logo, sports team emblem, or celebrity/athlete portrait (confidence >= 0.82).
- "review": Strong parody/homage lookalike or uncertain brand/character resemblance (0.55 <= confidence < 0.82).
- "clear": Original/generic graphic or public-domain figure (has_violation = false).
"""

CODEX_DESIGN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["extracted_phrases", "visual_ip"],
    "properties": {
        "extracted_phrases": {
            "type": "array",
            "items": {"type": "string"},
        },
        "visual_ip": {
            "type": "object",
            "additionalProperties": False,
            "required": ["has_violation", "risk", "category", "entity_name", "owner", "confidence", "reason"],
            "properties": {
                "has_violation": {"type": "boolean"},
                "risk": {"type": "string", "enum": ["clear", "review", "conflict"]},
                "category": {"type": "string", "enum": ["none", "character", "logo", "celebrity", "sports_team"]},
                "entity_name": {"type": "string"},
                "owner": {"type": "string"},
                "confidence": {"type": "number"},
                "reason": {"type": "string"},
            },
        },
    },
}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def sha_check_id(digest: str) -> str:
    return f"sha:{digest}"


def listing_check_id(listing_key: str) -> str:
    return f"lst:{listing_key}"


def prepare_design_vision_image(png_bytes: bytes, *, max_side: int = 896) -> tuple[bytes, str]:
    """Crop transparent margins and composite onto an alpha-aware high-contrast backdrop."""
    with Image.open(BytesIO(png_bytes)) as src:
        rgba = src.convert("RGBA")
        alpha = rgba.getchannel("A")
        mask = alpha.point(lambda a: 255 if a > 18 else 0)
        bbox = mask.getbbox()
        if bbox:
            pad_x = max(12, int((bbox[2] - bbox[0]) * 0.04))
            pad_y = max(12, int((bbox[3] - bbox[1]) * 0.04))
            cropped_box = (
                max(0, bbox[0] - pad_x),
                max(0, bbox[1] - pad_y),
                min(rgba.width, bbox[2] + pad_x),
                min(rgba.height, bbox[3] + pad_y),
            )
            rgba = rgba.crop(cropped_box)

        # Sample luminance of opaque ink pixels to avoid white-on-white or black-on-black invisibility
        sample = rgba.copy()
        sample.thumbnail((160, 160), Image.Resampling.NEAREST)
        raw_rgba = sample.tobytes()
        lums: list[int] = []
        for idx in range(0, len(raw_rgba), 4):
            if raw_rgba[idx + 3] >= 48:
                lums.append((299 * raw_rgba[idx] + 587 * raw_rgba[idx + 1] + 114 * raw_rgba[idx + 2]) // 1000)

        if not lums:
            bg_color = (244, 245, 247)
        else:
            lums.sort()
            p10 = lums[len(lums) // 10]
            p90 = lums[(len(lums) * 9) // 10]
            mean_lum = sum(lums) / len(lums)
            if p10 < 50 and p90 > 215:
                # Design contains both pure dark ink and pure white ink without outlines
                bg_color = (118, 126, 140)
            elif mean_lum > 145:
                # Light / white / pastel ink -> dark charcoal backdrop
                bg_color = (28, 32, 40)
            else:
                # Dark / mid ink -> crisp off-white backdrop
                bg_color = (245, 246, 248)

        if max(rgba.width, rgba.height) > max_side:
            rgba.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)

        canvas = Image.new("RGB", rgba.size, bg_color)
        canvas.paste(rgba, mask=rgba.getchannel("A"))
        out = BytesIO()
        canvas.save(out, format="JPEG", quality=90, optimize=True)
        return out.getvalue(), "image/jpeg"


async def load_extracted_design_png(
    session_factory,
    *,
    tenant_id: str,
    job_id: str,
    asset_id: str,
) -> tuple[bytes, str] | None:
    """Resolve Drive/local design pointer, close DB session, and return verified PNG bytes + SHA."""
    from .image_agent import _checked_design_media, _private_drive_design
    from .imagegen_drive import read_design_from_drive

    remote: dict[str, Any] | None = None
    local_path: Path | None = None
    digest = ""
    with session_factory() as db:
        try:
            remote = _private_drive_design(job_id, asset_id, tenant_id, db)
        except Exception:
            remote = None
        if remote is None:
            try:
                local_path, digest = _checked_design_media(job_id, asset_id, db, tenant_id)
            except Exception:
                return None

    if remote is not None:
        output_sha = str(remote.get("output_sha256") or "")
        if not SHA_RE.fullmatch(output_sha):
            return None
        # Prefer full design file up to 20 MB if thumbnail is tiny, OR use Drive original
        # capped at 25 MB so small sub-text is completely legible (prepared down to 896px in RAM).
        drive_file_id = str(remote.get("drive_file_id") or "")
        thumb_id = str(remote.get("drive_thumbnail_id") or "")
        thumb_sha = str(remote.get("thumbnail_sha256") or "")
        # Try original first when under 25 MB; fall back to thumbnail if larger
        if drive_file_id:
            try:
                png = await read_design_from_drive(
                    tenant_id=tenant_id,
                    asset_id=f"{job_id}:{asset_id}:original",
                    remote_id=drive_file_id,
                    sha256=output_sha,
                    max_bytes=25 * 1024 * 1024,
                )
                return png, output_sha
            except Exception:
                pass
        if thumb_id and SHA_RE.fullmatch(thumb_sha):
            try:
                png = await read_design_from_drive(
                    tenant_id=tenant_id,
                    asset_id=f"{job_id}:{asset_id}:thumbnail",
                    remote_id=thumb_id,
                    sha256=thumb_sha,
                    max_bytes=2 * 1024 * 1024,
                )
                return png, output_sha
            except Exception:
                return None
        return None

    if local_path is not None and local_path.is_file():
        data = await asyncio.to_thread(local_path.read_bytes)
        return data, digest
    return None


def _resolve_tenant_gemini_keys(session_factory, tenant_id: str) -> list[tuple[str, str]]:
    """Return all active `(provider_slot, api_key)` entries for round-robin failover."""
    settings = get_settings()
    keys: list[tuple[str, str]] = []
    try:
        cipher = creative_credential_cipher(settings)
    except CreativeCredentialError:
        cipher = None

    if cipher is not None:
        with session_factory() as db:
            repo = CreativeAiCredentialRepository(db, cipher)
            providers = ["gemini", *repo.list_active_backup_providers(tenant_id)]
            for prov in providers:
                try:
                    cred = repo.get_active_secret(tenant_id, provider=prov)
                    if cred and cred.secret:
                        keys.append((prov, cred.secret))
                except CreativeCredentialError:
                    continue

    env_key = (settings.GEMINI_API_KEY or "").strip()
    if env_key and all(sec != env_key for _, sec in keys):
        keys.append(("gemini_env", env_key))
    return keys


def _parse_json_response(raw_text: str) -> dict[str, Any]:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict):
        raise ValueError("vision_response_not_object")
    return parsed


def _normalize_vision_payload(raw: dict[str, Any]) -> dict[str, Any]:
    raw_phrases = raw.get("extracted_phrases")
    phrases: list[str] = []
    if isinstance(raw_phrases, list):
        seen: set[str] = set()
        for item in raw_phrases[:24]:
            if isinstance(item, str):
                cleaned = " ".join(item.split()).strip()
                if 2 <= len(cleaned) <= 220 and cleaned.casefold() not in seen:
                    seen.add(cleaned.casefold())
                    phrases.append(cleaned)

    vip = raw.get("visual_ip") if isinstance(raw.get("visual_ip"), dict) else {}
    entity = " ".join(str(vip.get("entity_name") or "").split()).strip()[:120]
    owner = " ".join(str(vip.get("owner") or "").split()).strip()[:120]
    reason = " ".join(str(vip.get("reason") or "").split()).strip()[:240]
    category = str(vip.get("category") or "none").strip().lower()
    if category not in {"none", "character", "logo", "celebrity", "sports_team"}:
        category = "none"
    try:
        confidence = max(0.0, min(1.0, float(vip.get("confidence") or 0.0)))
    except (TypeError, ValueError):
        confidence = 0.0
    has_violation = bool(vip.get("has_violation"))
    raw_risk = str(vip.get("risk") or "clear").strip().lower()

    entity_low = entity.casefold()
    if (
        not has_violation
        or not entity
        or entity_low in PUBLIC_DOMAIN_FIGURES
        or entity_low in GENERIC_NON_IP_SUBJECTS
        or confidence < 0.55
    ):
        norm_risk = "clear"
        has_violation = False
        category = "none"
    elif raw_risk == "conflict" and confidence >= 0.82:
        norm_risk = "conflict"
    else:
        norm_risk = "review"

    return {
        "extracted_phrases": phrases,
        "visual_ip": {
            "has_violation": has_violation,
            "risk": norm_risk,
            "category": category,
            "entity_name": entity if has_violation else "",
            "owner": owner if has_violation else "",
            "confidence": round(confidence, 3),
            "reason": reason if has_violation else "",
        },
    }


async def analyze_design_with_vision(
    session_factory,
    *,
    tenant_id: str,
    image_bytes: bytes,
    image_mime: str,
) -> tuple[dict[str, Any], str]:
    """Call 13-key Gemini Flash-Lite failover pool, with Codex CLI fallback if needed."""
    keys = _resolve_tenant_gemini_keys(session_factory, tenant_id)
    if keys:
        start_idx = next(_ROUND_ROBIN_COUNTER) % len(keys)
        ordered_keys = keys[start_idx:] + keys[:start_idx]
        b64_img = base64.b64encode(image_bytes).decode("ascii")
        body = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"text": DESIGN_VISION_PROMPT},
                        {"inlineData": {"mimeType": image_mime, "data": b64_img}},
                    ],
                }
            ],
            "generationConfig": {
                "temperature": 0.0,
                "responseMimeType": "application/json",
            },
        }
        # Try up to 4 rotated credentials across primary Flash-Lite models
        async with httpx.AsyncClient(timeout=httpx.Timeout(28.0, connect=8.0)) as client:
            for slot_name, api_key in ordered_keys[:4]:
                for model in GEMINI_VISION_MODELS[:2]:
                    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
                    try:
                        resp = await client.post(
                            url,
                            headers={"x-goog-api-key": api_key},
                            json=body,
                        )
                    except httpx.HTTPError:
                        continue
                    if resp.status_code == 200:
                        try:
                            payload = resp.json()
                            parts = (
                                ((payload.get("candidates") or [{}])[0].get("content") or {}).get("parts")
                                or []
                            )
                            text_out = "".join(
                                str(p.get("text") or "") for p in parts if isinstance(p, dict)
                            )
                            parsed = _parse_json_response(text_out)
                            return _normalize_vision_payload(parsed), f"{slot_name}:{model}"
                        except (ValueError, KeyError, TypeError):
                            continue
                    if resp.status_code in (400, 404):
                        # Try next model on this key
                        continue
                    # On 401/403/429/5xx rotate immediately to next credential key
                    break

    # Fallback to Codex CLI if Gemini pool is temporarily unavailable
    settings = get_settings()
    codex_homes = [
        p
        for p in (
            getattr(settings, "ETSY_TIKTOK_CODEX_HOME", ""),
            "/var/lib/creative-asset-manager/codex",
            "/var/lib/creative-asset-manager/codex-account-2",
        )
        if isinstance(p, str) and p.strip() and Path(p).is_dir()
    ]
    from .tiktok_codex import CodexListingUnavailable, generate_codex_listing

    for home in dict.fromkeys(codex_homes):
        try:
            raw_doc = await generate_codex_listing(
                photo=image_bytes,
                mime=image_mime,
                prompt=DESIGN_VISION_PROMPT,
                schema=CODEX_DESIGN_SCHEMA,
                codex_home=home,
                timeout_seconds=90,
            )
            return _normalize_vision_payload(raw_doc), "codex_fallback"
        except (CodexListingUnavailable, ValueError, TimeoutError):
            continue

    raise RuntimeError("design_vision_providers_unavailable")


def evaluate_vision_and_phrases(
    vision_doc: dict[str, Any],
    *,
    design_sha256: str,
    position: str = "front",
) -> dict[str, Any]:
    """Run Phrase Screener V2 on OCR slogans and merge with Visual IP verdict."""
    phrases: list[str] = vision_doc.get("extracted_phrases") or []
    vip: dict[str, Any] = vision_doc.get("visual_ip") or {}

    index_path = resolve_index_path()
    if index_path.is_file():
        with closing(open_phrase_index(index_path)) as idx:
            phrase_verdict = screen_design_phrases(phrases, index=idx)
    else:
        phrase_verdict = screen_design_phrases(phrases, index=None)

    matches: list[dict[str, Any]] = []
    if vip.get("has_violation") and vip.get("risk") in ("conflict", "review"):
        is_conflict = vip["risk"] == "conflict"
        cat = vip.get("category") or "character"
        matches.append(
            {
                "markText": vip["entity_name"],
                "matchedText": vip["entity_name"],
                "serialNumber": f"VISUAL-{cat.upper()}",
                "liveStatus": "LIVE" if is_conflict else "REVIEW",
                "source": "Extracted Design Visual IP",
                "statusCode": f"VISUAL_{cat.upper()}",
                "class": "Copyright/Visual IP",
                "registered": is_conflict,
                "stdChar": False,
                "category": f"design_visual_{cat}",
                "owner": vip.get("owner") or "",
                "reason": vip.get("reason") or "",
                "confidence": vip.get("confidence", 0.0),
                "surface": "design_visual",
                "position": position,
                "designSha256": design_sha256,
                "severity": "conflict" if is_conflict else "review",
            }
        )

    for m in phrase_verdict.matches:
        matches.append({**m, "position": position, "designSha256": design_sha256})

    live_count = sum(1 for m in matches if m.get("severity") == "conflict")
    review_count = sum(1 for m in matches if m.get("severity") == "review")
    dead_count = sum(1 for m in matches if m.get("severity") == "dead")
    if live_count > 0:
        risk = "potential_conflict"
    elif review_count > 0:
        risk = "warning"
    elif dead_count > 0:
        risk = "dead_only"
    else:
        risk = "no_match"

    phrase_summary = " | ".join(phrases)[:680] if phrases else "(Không có chữ trên Design)"
    return {
        "status": "complete",
        "risk": risk,
        "live_count": live_count,
        "unknown_count": review_count,
        "dead_count": dead_count,
        "matches": matches[:12],
        "phrase_summary": phrase_summary,
        "design_sha256": design_sha256,
    }


def _upsert_trademark_row(db: Session, values: dict[str, Any]) -> None:
    if db.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    stmt = insert(EtsySpyTrademark).values([values])
    db.execute(
        stmt.on_conflict_do_update(
            index_elements=[
                EtsySpyTrademark.tenant_id,
                EtsySpyTrademark.agent_id,
                EtsySpyTrademark.check_id,
            ],
            set_={
                k: getattr(stmt.excluded, k)
                for k in values
                if k not in {"tenant_id", "agent_id", "check_id"}
            },
        )
    )


def _select_scannable_assets(job: ProcessingJobModel) -> list[dict[str, Any]]:
    """Choose mapped design_assets first; fall back to fast_result / legacy_candidate if none mapped yet."""
    projected = project_design_assets(job)
    mapped = [a for a in projected if a.get("source") == "mapped" and SHA_RE.fullmatch(str(a.get("output_sha256") or ""))]
    if mapped:
        return mapped[:3]
    fallback = [a for a in projected if SHA_RE.fullmatch(str(a.get("output_sha256") or ""))]
    return fallback[:1]


async def screen_listing_extracted_designs(
    session_factory,
    *,
    tenant_id: str,
    listing_key: str,
    force_rescan: bool = False,
) -> dict[str, Any]:
    """Screen all active extracted Design PNGs for `listing_key` and materialize `lst:<listing_key>`."""
    with session_factory() as db:
        jobs = list(
            db.scalars(
                select(ProcessingJobModel)
                .where(
                    ProcessingJobModel.tenant_id == tenant_id,
                    ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
                    ProcessingJobModel.entity_id == listing_key,
                    ProcessingJobModel.cancellation_requested.is_(False),
                )
                .order_by(desc(ProcessingJobModel.created_at), desc(ProcessingJobModel.id))
                .limit(4)
            ).all()
        )
        chosen_job = None
        assets: list[dict[str, Any]] = []
        for job in jobs:
            if not extraction_job_allowed(db, tenant_id, job):
                continue
            cand = _select_scannable_assets(job)
            if cand:
                chosen_job = job
                assets = cand
                break

        if chosen_job is None or not assets:
            return {"status": "awaiting_design", "listing_key": listing_key, "assets": 0}

        sha_ids = [sha_check_id(a["output_sha256"]) for a in assets]
        cached_by_sha: dict[str, EtsySpyTrademark] = {}
        if not force_rescan:
            for row in db.scalars(
                select(EtsySpyTrademark).where(
                    EtsySpyTrademark.tenant_id == tenant_id,
                    EtsySpyTrademark.agent_id == DESIGN_TM_AGENT_ID,
                    EtsySpyTrademark.kind == KIND_DESIGN_SHA,
                    EtsySpyTrademark.check_id.in_(sha_ids),
                    EtsySpyTrademark.status == "complete",
                )
            ).all():
                cached_by_sha[row.check_id] = row

    asset_results: list[dict[str, Any]] = []
    stamp = utcnow()

    for asset in assets:
        digest = asset["output_sha256"]
        cid = sha_check_id(digest)
        cached = cached_by_sha.get(cid)
        if cached is not None:
            asset_results.append(
                {
                    "status": "complete",
                    "risk": cached.risk or "no_match",
                    "live_count": cached.live_count,
                    "unknown_count": cached.unknown_count,
                    "dead_count": cached.dead_count,
                    "matches": cached.matched_json if isinstance(cached.matched_json, list) else [],
                    "phrase_summary": cached.title or "",
                    "design_sha256": digest,
                }
            )
            continue

        loaded = await load_extracted_design_png(
            session_factory,
            tenant_id=tenant_id,
            job_id=chosen_job.id,
            asset_id=asset["id"],
        )
        if loaded is None:
            continue
        png_bytes, verified_sha = loaded
        vision_bytes, vision_mime = await asyncio.to_thread(prepare_design_vision_image, png_bytes)
        vision_doc, provider_used = await analyze_design_with_vision(
            session_factory,
            tenant_id=tenant_id,
            image_bytes=vision_bytes,
            image_mime=vision_mime,
        )
        evaluated = evaluate_vision_and_phrases(
            vision_doc,
            design_sha256=verified_sha,
            position=str(asset.get("position") or "front"),
        )
        with session_factory() as db:
            _upsert_trademark_row(
                db,
                {
                    "tenant_id": tenant_id,
                    "agent_id": DESIGN_TM_AGENT_ID,
                    "check_id": sha_check_id(verified_sha),
                    "kind": KIND_DESIGN_SHA,
                    "keyword": provider_used[:220],
                    "title": evaluated["phrase_summary"],
                    "status": "complete",
                    "risk": evaluated["risk"],
                    "live_count": evaluated["live_count"],
                    "dead_count": evaluated["dead_count"],
                    "unknown_count": evaluated["unknown_count"],
                    "matched_json": evaluated["matches"],
                    "source": DESIGN_TM_SOURCE,
                    "checked_at": stamp,
                    "source_as_of": stamp,
                },
            )
            db.commit()
        asset_results.append(evaluated)

    if not asset_results:
        return {"status": "unavailable", "listing_key": listing_key, "assets": 0}

    # Aggregate across all positions (e.g. front + back design PNGs)
    combined_matches: list[dict[str, Any]] = []
    seen_match_keys: set[tuple[str, str]] = set()
    phrase_parts: list[str] = []
    for res in asset_results:
        ps = res.get("phrase_summary") or ""
        if ps and ps != "(Không có chữ trên Design)" and ps not in phrase_parts:
            phrase_parts.append(ps)
        for m in res.get("matches") or []:
            mk = (str(m.get("markText") or ""), str(m.get("surface") or ""))
            if mk not in seen_match_keys:
                seen_match_keys.add(mk)
                combined_matches.append(m)

    sev_order = {"conflict": 0, "review": 1, "dead": 2}
    combined_matches.sort(key=lambda m: sev_order.get(str(m.get("severity")), 3))
    live_total = sum(1 for m in combined_matches if m.get("severity") == "conflict")
    review_total = sum(1 for m in combined_matches if m.get("severity") == "review")
    dead_total = sum(1 for m in combined_matches if m.get("severity") == "dead")
    if live_total > 0:
        agg_risk = "potential_conflict"
    elif review_total > 0:
        agg_risk = "warning"
    elif dead_total > 0:
        agg_risk = "dead_only"
    else:
        agg_risk = "no_match"

    joined_phrases = " | ".join(phrase_parts)[:680] if phrase_parts else "(Không có chữ trên Design)"
    primary_sha = assets[0]["output_sha256"]

    with session_factory() as db:
        _upsert_trademark_row(
            db,
            {
                "tenant_id": tenant_id,
                "agent_id": DESIGN_TM_AGENT_ID,
                "check_id": listing_check_id(listing_key),
                "kind": KIND_DESIGN_LISTING,
                "keyword": primary_sha,
                "title": joined_phrases,
                "status": "complete",
                "risk": agg_risk,
                "live_count": live_total,
                "dead_count": dead_total,
                "unknown_count": review_total,
                "matched_json": combined_matches[:12],
                "source": DESIGN_TM_SOURCE,
                "checked_at": stamp,
                "source_as_of": stamp,
            },
        )
        db.commit()

    return {
        "status": "complete",
        "listing_key": listing_key,
        "risk": agg_risk,
        "live_count": live_total,
        "review_count": review_total,
        "dead_count": dead_total,
        "phrases": joined_phrases,
        "design_sha256": primary_sha,
        "matches": combined_matches[:12],
        "checked_at": stamp,
    }


def _discover_next_batch(session_factory, limit: int = BATCH_LIMIT) -> list[tuple[str, str]]:
    """Find Picked first, then newest Eligible listings with extracted designs needing TM/IP scan."""
    with session_factory() as db:
        if db.get_bind().dialect.name == "postgresql":
            db.execute(text("SET LOCAL statement_timeout = '2500ms'"))

        picked_pairs: set[tuple[str, str]] = set(
            db.execute(select(EtsySpyPicked.tenant_id, EtsySpyPicked.listing_key)).all()
        )
        try:
            if sa_inspect(db.connection()).has_table("amazon_spy_picked"):
                from app.modules.amazon_spy.model import AmazonSpyPicked

                picked_pairs.update(
                    db.execute(
                        select(AmazonSpyPicked.tenant_id, AmazonSpyPicked.redesign_listing_key)
                    ).all()
                )
        except Exception:
            pass

        # Pull recent completed / active extraction jobs
        recent_jobs = list(
            db.scalars(
                select(ProcessingJobModel)
                .where(
                    ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
                    ProcessingJobModel.cancellation_requested.is_(False),
                    ProcessingJobModel.status == "completed",
                )
                .order_by(desc(ProcessingJobModel.updated_at), desc(ProcessingJobModel.created_at))
                .limit(600)
            ).all()
        )
        if not recent_jobs:
            return []

        candidate_jobs: dict[tuple[str, str], tuple[bool, str]] = {}
        for job in recent_jobs:
            key = (job.tenant_id, job.entity_id)
            if key in candidate_jobs:
                continue
            assets = _select_scannable_assets(job)
            if not assets:
                continue
            is_picked = key in picked_pairs
            candidate_jobs[key] = (is_picked, assets[0]["output_sha256"])

        if not candidate_jobs:
            return []

        tenants = {t for t, _ in candidate_jobs}
        check_ids = [listing_check_id(lk) for _, lk in candidate_jobs]
        existing_rows = db.scalars(
            select(EtsySpyTrademark).where(
                EtsySpyTrademark.tenant_id.in_(tenants),
                EtsySpyTrademark.agent_id == DESIGN_TM_AGENT_ID,
                EtsySpyTrademark.kind == KIND_DESIGN_LISTING,
                EtsySpyTrademark.check_id.in_(check_ids),
                EtsySpyTrademark.status == "complete",
            )
        ).all()
        already_done = {
            (r.tenant_id, r.check_id.removeprefix("lst:")): (r.keyword or "")
            for r in existing_rows
        }

        todo: list[tuple[bool, str, str]] = []
        for (tenant_id, listing_key), (is_picked, primary_sha) in candidate_jobs.items():
            if already_done.get((tenant_id, listing_key)) == primary_sha:
                continue
            todo.append((is_picked, tenant_id, listing_key))

        # Prioritize Picked listings first!
        todo.sort(key=lambda item: (not item[0],))
        return [(t, lk) for _picked, t, lk in todo[:limit]]


def batch_design_checks_by_listing(
    db: Session,
    tenant_id: str,
    listing_keys: set[str],
) -> dict[str, EtsySpyTrademark]:
    if not listing_keys:
        return {}
    cids = [listing_check_id(k) for k in listing_keys]
    rows = db.scalars(
        select(EtsySpyTrademark).where(
            EtsySpyTrademark.tenant_id == tenant_id,
            EtsySpyTrademark.agent_id == DESIGN_TM_AGENT_ID,
            EtsySpyTrademark.kind == KIND_DESIGN_LISTING,
            EtsySpyTrademark.check_id.in_(cids),
        )
    ).all()
    return {row.check_id.removeprefix("lst:"): row for row in rows}


def merge_title_and_design_tm(
    base_item: dict[str, Any],
    *,
    design_check: EtsySpyTrademark | None,
    has_extracted_design: bool,
) -> dict[str, Any]:
    """Merge Phase 1 (Title Phrase TM) and Phase 2 (Extracted Design PNG TM/IP) cleanly."""
    title_tm = str(base_item.get("tm") or "pending")
    title_matches = list(base_item.get("tmMatches") or [])
    for m in title_matches:
        if isinstance(m, dict) and "surface" not in m:
            m["surface"] = "title"

    if design_check is None or design_check.status != "complete":
        design_tm = "pending_scan" if has_extracted_design else "awaiting_design"
        design_matches: list[dict[str, Any]] = []
        design_phrases = None
        design_checked_at = None
    else:
        if design_check.live_count > 0:
            design_tm = "LIVE"
        elif design_check.unknown_count > 0 or design_check.risk == "warning":
            design_tm = "review"
        else:
            design_tm = "no_match"
        raw_dm = design_check.matched_json if isinstance(design_check.matched_json, list) else []
        design_matches = [m for m in raw_dm if isinstance(m, dict)]
        design_phrases = design_check.title
        design_checked_at = design_check.checked_at

    # Unified overall `tm` status (worst-case wins)
    if title_tm == "LIVE" or design_tm == "LIVE":
        overall_tm = "LIVE"
    elif title_tm == "review" or design_tm == "review":
        overall_tm = "review"
    elif title_tm in ("pending", "unverified"):
        overall_tm = title_tm
    elif title_tm == "DEAD":
        overall_tm = "DEAD"
    else:
        overall_tm = "no_match"

    # Determine primary conflict & trigger surface for instant 1-second operator clarity
    design_conflicts = [
        m for m in design_matches if m.get("severity") == "conflict" or m.get("liveStatus") == "LIVE"
    ]
    title_conflicts = [
        m for m in title_matches if m.get("severity") == "conflict" or m.get("liveStatus") == "LIVE"
    ]
    trigger_surface: str | None = None
    primary_conflict: str | None = None

    if design_conflicts and title_conflicts:
        trigger_surface = "both"
        primary_conflict = str(design_conflicts[0].get("markText") or title_conflicts[0].get("markText") or "")
    elif design_conflicts:
        trigger_surface = str(design_conflicts[0].get("surface") or "design_slogan")
        primary_conflict = str(design_conflicts[0].get("markText") or "")
    elif title_conflicts:
        trigger_surface = "title"
        primary_conflict = str(title_conflicts[0].get("markText") or "")
    elif overall_tm == "review":
        rev_candidates = [*design_matches, *title_matches]
        if rev_candidates:
            trigger_surface = str(rev_candidates[0].get("surface") or "title")
            primary_conflict = str(rev_candidates[0].get("markText") or "")

    merged_matches = [*design_conflicts, *title_conflicts]
    seen_ids = {id(m) for m in merged_matches}
    for m in [*design_matches, *title_matches]:
        if id(m) not in seen_ids:
            merged_matches.append(m)

    return {
        **base_item,
        "tm": overall_tm,
        "tmCommonWord": False if overall_tm != "LIVE" else bool(base_item.get("tmCommonWord") and not design_conflicts and not title_conflicts),
        "tmTitle": title_tm,
        "tmDesign": design_tm,
        "tmDesignPhrases": design_phrases,
        "tmDesignCheckedAt": design_checked_at,
        "tmTriggerSurface": trigger_surface,
        "tmPrimaryConflict": primary_conflict or None,
        "tmMatches": merged_matches[:12],
    }


async def _loop(session_factory) -> None:
    await asyncio.sleep(16)
    while True:
        delay = 20.0
        try:
            if os.getenv("CAM_DESIGN_TM_WORKER_ENABLED", "1") == "1":
                batch = await asyncio.to_thread(_discover_next_batch, session_factory, BATCH_LIMIT)
                if batch:
                    done = 0
                    for tenant_id, listing_key in batch:
                        try:
                            res = await screen_listing_extracted_designs(
                                session_factory,
                                tenant_id=tenant_id,
                                listing_key=listing_key,
                            )
                            if res.get("status") == "complete":
                                done += 1
                        except Exception as exc:
                            LOG.warning(
                                "design_tm_item_skipped listing=%s reason=%s",
                                listing_key,
                                type(exc).__name__,
                            )
                    if done:
                        LOG.info("design_tm_v2 screened=%d", done)
                    delay = 4.0 if len(batch) >= BATCH_LIMIT else 15.0
                else:
                    delay = 30.0
        except Exception as exc:
            LOG.warning("design_tm_v2 paused reason=%s", type(exc).__name__)
            delay = 45.0
        await asyncio.sleep(delay)


async def serve(session_factory) -> None:
    import fcntl

    with open(__file__, "rb") as lock:
        while True:
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                await asyncio.sleep(60)
                continue
            await _loop(session_factory)
