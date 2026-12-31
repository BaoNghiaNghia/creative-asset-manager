"""Dual-Stage Multimodal IP & Design Trademark Screening Worker V3 for TikTok Spy.

Stage 1 — Pre-Extraction Mockup + Title Triage (`kind='mockup_triage'`, `mck:<listing_key>`):
- Runs BEFORE Image Agents spend scarce extraction slots on `Eligible` listings (Etsy + Amazon).
- Compresses public CDN mockup thumbnails to 512px WebP in RAM and inspects `(Competitor Title + Mockup)`
  concurrently across CAM's 13-key Gemini Flash-Lite pool (`CONCURRENCY = 6`).
- Separates text actually printed on the garment (`extracted_phrases`) from competitor SEO filler,
  catching stealth visual bootlegs, pop-culture franchises, BookTok novels, video games, copyrighted
  song lyrics, musician/celebrity abbreviations ("NK" -> Noah Kahan), and brand mascots early.

Stage 2 — Post-Extraction High-Res PNG Verification (`kind='design_listing'`, `lst:<listing_key>`):
- Alpha-aware high-contrast backdrop compositing + ink-bbox cropping on extracted transparent PNGs,
  cached immutably by SHA-256 (`kind='design_sha'`, `sha:<sha256>`), prioritizing `Picked` listings.

Dual-Objective Merge (`merge_title_and_design_tm`):
- Distinguishes true IP/Brand conflicts (`tmDecision='block_ip'`, Red `LIVE`) from clean shirt concepts
  whose competitor Etsy/Amazon title merely contained weak/single-class 025 SEO filler
  (`tmDecision='safe_scrub_seo'`, Green `no_match` + `tmScrubTerms` auto-blocked in outbound TikTok SEO).
"""
from __future__ import annotations

import asyncio
import base64
from contextlib import closing
from datetime import datetime, timezone
import hashlib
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
from sqlalchemy import and_, desc, func, inspect as sa_inspect, literal, or_, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.modules.ai_operations.credentials import (
    CreativeAiCredentialRepository,
    CreativeCredentialError,
    creative_credential_cipher,
)
from app.modules.processing.model import ProcessingJobModel
from .design_artifacts import project_design_assets
from .extraction import EXTRACTION_JOB_TYPE, extraction_access_condition, extraction_job_allowed
from .ip_memory_v3 import get_tenant_ip_rules
from .model import EtsySpyListing, EtsySpyPicked, EtsySpyTrademark
from .phrase_screening_v2 import (
    normalize_clause_text,
    open_index as open_phrase_index,
    resolve_index_path,
    screen_design_phrases,
    screen_text,
)
from .service import verified_image_url

LOG = logging.getLogger("uvicorn.error")

DESIGN_TM_AGENT_ID = "cam-design-tm-v2"
DESIGN_TM_SOURCE = "Extracted Design TM & IP V3"
MOCKUP_TRIAGE_SOURCE = "Pre-Extraction Mockup & Title AI V3"

KIND_DESIGN_SHA = "design_sha"
KIND_DESIGN_LISTING = "design_listing"
KIND_MOCKUP_SHA = "mockup_sha"
KIND_MOCKUP_TRIAGE = "mockup_triage"

GEMINI_VISION_MODELS: tuple[str, ...] = (
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-2.5-flash-lite",
    "gemini-2.5-flash",
)

CONCURRENCY = 6
DESIGN_BATCH_LIMIT = 10
MOCKUP_BATCH_LIMIT = 14
MAX_MOCKUP_DOWNLOAD_BYTES = 8 * 1024 * 1024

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
    "generic raccoon", "generic sheep", "generic cow", "generic horse",
})

DESIGN_VISION_PROMPT = """Inspect this extracted print-on-demand apparel design graphic (transparent PNG composited onto a flat backdrop for legibility).

Perform two exact tasks and respond ONLY with one valid JSON object matching the schema below:

1. "extracted_phrases": Read ALL visible text, slogans, quotes, or brand lettering inside the design as intact phrases/clauses (preserve exact spelling; read curved, arched, varsity, script, retro, vertical, or distressed text accurately). Group words that belong to the same continuous phrase or sentence together—NEVER split a phrase into isolated single words. Return [] if there is no readable text.

2. "visual_ip": Inspect the artwork/illustration/photo AND text semantics for third-party copyright, trademark, franchise, music lyric, or celebrity right-of-publicity violations:
   - "character": Specific recognizable copyrighted characters, items, maps, symbols, or world-building from movies, cartoons, anime, video games, comics, TV, or books/BookTok (e.g., Snoopy, Grinch, Mickey Mouse, Pikachu, Kuromi, Bluey, SpongeBob, Spider-Man, Totoro, Lord of the Rings / Narsil / Elvish ring script, Fourth Wing / Basgiath, ACOTAR, Hunger Games, Silent Hill, Resident Evil, Dungeon Crawler Carl, Better Call Saul / University of American Samoa, Fiona the Hippo). Do NOT flag generic non-franchise animals, skeletons, flowers, Bible verses, or original funny jokes.
   - "logo": Recognizable corporate/brand logos, luxury monograms, food/drink packaging logos, or pro/college sports team & NCAA logos/mascots (e.g., Nike Swoosh, Harley shield, NFL/NBA/MLB/NCAA team logos, Dr Pepper, Diet Coke).
   - "celebrity": Recognizable real-person photo/portrait/caricature OR specific copyrighted song lyrics/album titles of a singer, band, actor, modern politician, or pro/college athlete (e.g., Taylor Swift, Noah Kahan, Riley Green, Kanye West, Ryan Gosling, Joe Burrow, Morgan Wallen). Public-domain historical/religious/folklore figures (Jesus, Santa Claus, George Washington) are NOT violations.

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
- "conflict": Clear, specific recognizable copyrighted character, franchise world/prop, trademark logo, sports team, copyrighted song lyric, or celebrity/athlete (confidence >= 0.80).
- "review": Strong parody/homage lookalike or uncertain brand/franchise resemblance (0.55 <= confidence < 0.80).
- "clear": Original/generic graphic, everyday humor, Bible scripture, or public-domain figure (has_violation = false).
"""


def build_mockup_triage_prompt(competitor_title: str) -> str:
    safe_title = json.dumps((competitor_title or "").strip()[:360], ensure_ascii=False)
    return f"""Inspect this print-on-demand apparel mockup photo alongside the competitor's marketplace title:
COMPETITOR_TITLE: {safe_title}

Respond ONLY with one valid JSON object matching the schema below:

1. "extracted_phrases": Read ONLY the text/slogan ACTUALLY PRINTED ON THE SHIRT/GARMENT in the photo as intact phrases.
   - IGNORE mockup watermarks, blank shirt brand overlays ("Comfort Colors", "Gildan", "Size Chart", "Swipe for Colors"), and IGNORE SEO keywords that only appear in COMPETITOR_TITLE but are NOT printed on the garment!
   - Return [] if the shirt graphic has no printed words.

2. "visual_ip": Evaluate whether the SHIRT CONCEPT (the printed graphic/text OR a disguised pop-culture reference hinted by COMPETITOR_TITLE + photo) infringes third-party IP on TikTok Shop:
   - "character": Movies, TV shows, cartoons, anime, manga, video games, comics, BookTok/fantasy novels, or zoo/brand mascots (e.g., Disney, Marvel, Star Wars, Lord of the Rings, Harry Potter, Fourth Wing, ACOTAR, Dungeon Crawler Carl, Hunger Games / Finnick Odair, Silent Hill, Resident Evil, Studio Ghibli, Pokémon, Fiona the Hippo, Better Call Saul / University of American Samoa).
   - "logo": Corporate/luxury/drink/car brand logos or NFL/NBA/MLB/NHL/NCAA college sports teams & mascots.
   - "celebrity": Real-person celebrity/actor/singer/athlete likeness OR specific modern copyrighted song lyrics / album merch — including abbreviated seller evasions in title+shirt (e.g., "NK" + "The Great Divide" = Noah Kahan; "Kan West" / Graduation Bear = Kanye West; "TS" + Eras/lyrics = Taylor Swift; Ella Langley / Riley Green lyrics).
   - IMPORTANT: Do NOT flag generic animals (a normal cute raccoon, goose, cat, frog, cow), generic hobbies, Bible verses (Psalm 23 / Good Shepherd), or original everyday jokes just because COMPETITOR_TITLE contains generic gift tags like "Cool Aunt Gift" or "Animal Lover Gift"!

JSON format:
{{
  "extracted_phrases": ["EXACT PRINTED SHIRT PHRASE"],
  "visual_ip": {{
    "has_violation": false,
    "risk": "clear",
    "category": "none",
    "entity_name": "",
    "owner": "",
    "confidence": 0.0,
    "reason": ""
  }}
}}
Rules for visual_ip.risk:
- "conflict": Specific recognizable franchise, character, brand logo, sports team, celebrity/athlete, or copyrighted song lyric (confidence >= 0.80).
- "review": Ambiguous parody/homage or possible franchise reference (0.55 <= confidence < 0.80).
- "clear": Clean original/generic POD concept or public-domain theme (has_violation = false).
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


def mockup_sha_check_id(digest: str) -> str:
    return f"msha:{digest}"


def mockup_listing_check_id(listing_key: str) -> str:
    return f"mck:{listing_key}"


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
                bg_color = (118, 126, 140)
            elif mean_lum > 145:
                bg_color = (28, 32, 40)
            else:
                bg_color = (245, 246, 248)

        if max(rgba.width, rgba.height) > max_side:
            rgba.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)

        canvas = Image.new("RGB", rgba.size, bg_color)
        canvas.paste(rgba, mask=rgba.getchannel("A"))
        out = BytesIO()
        canvas.save(out, format="JPEG", quality=90, optimize=True)
        return out.getvalue(), "image/jpeg"


def prepare_mockup_triage_image(raw_bytes: bytes, *, max_side: int = 512) -> tuple[bytes, str]:
    """Compress source mockup thumbnail into a compact 512px WebP (~20-35 KB) for ultra-fast Gemini triage."""
    with Image.open(BytesIO(raw_bytes)) as src:
        rgb = src.convert("RGB")
        if max(rgb.width, rgb.height) > max_side:
            rgb.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        out = BytesIO()
        rgb.save(out, format="WEBP", quality=84, method=4)
        return out.getvalue(), "image/webp"


async def download_verified_mockup_image(url: str) -> bytes | None:
    """Download public Etsy or Amazon CDN mockup image safely with strict size bounds."""
    from app.modules.amazon_spy.service import verified_amazon_image_url

    safe_url = verified_image_url(url) or verified_amazon_image_url(url)
    if not safe_url:
        return None
    try:
        async with httpx.AsyncClient(
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(12.0, connect=4.5),
        ) as client:
            async with client.stream(
                "GET",
                safe_url,
                headers={"Accept": "image/webp,image/jpeg,image/png,*/*;q=0.5"},
            ) as resp:
                if resp.status_code != 200:
                    return None
                chunks: list[bytes] = []
                total = 0
                async for chunk in resp.aiter_bytes():
                    total += len(chunk)
                    if total > MAX_MOCKUP_DOWNLOAD_BYTES:
                        return None
                    chunks.append(chunk)
                data = b"".join(chunks)
                return data if len(data) >= 256 else None
    except Exception:
        return None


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
        drive_file_id = str(remote.get("drive_file_id") or "")
        thumb_id = str(remote.get("drive_thumbnail_id") or "")
        thumb_sha = str(remote.get("thumbnail_sha256") or "")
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
    elif raw_risk == "conflict" and confidence >= 0.80:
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
    prompt: str | None = None,
    allow_codex_fallback: bool = True,
) -> tuple[dict[str, Any], str]:
    """Call 13-key Gemini Flash-Lite failover pool, with optional Codex CLI fallback."""
    active_prompt = prompt or DESIGN_VISION_PROMPT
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
                        {"text": active_prompt},
                        {"inlineData": {"mimeType": image_mime, "data": b64_img}},
                    ],
                }
            ],
            "generationConfig": {
                "temperature": 0.0,
                "responseMimeType": "application/json",
            },
        }
        async with httpx.AsyncClient(timeout=httpx.Timeout(25.0, connect=7.0)) as client:
            for slot_name, api_key in ordered_keys[:4]:
                for model in GEMINI_VISION_MODELS[:3]:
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
                        continue
                    break

    if allow_codex_fallback:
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
                    prompt=active_prompt,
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
    source_label: str = "Extracted Design Visual IP",
    tenant_ip_rules: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run Phrase Screener V3 on OCR slogans and merge with Visual/Semantic IP verdict."""
    phrases: list[str] = vision_doc.get("extracted_phrases") or []
    vip: dict[str, Any] = vision_doc.get("visual_ip") or {}

    index_path = resolve_index_path()
    if index_path.is_file():
        with closing(open_phrase_index(index_path)) as idx:
            phrase_verdict = screen_design_phrases(
                phrases, index=idx, tenant_ip_rules=tenant_ip_rules
            )
    else:
        phrase_verdict = screen_design_phrases(
            phrases, index=None, tenant_ip_rules=tenant_ip_rules
        )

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
                "source": source_label,
                "statusCode": f"VISUAL_{cat.upper()}",
                "class": "Copyright/Visual IP",
                "registered": is_conflict,
                "stdChar": False,
                "isHardIp": True,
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
    projected = project_design_assets(job)
    mapped = [
        a
        for a in projected
        if a.get("source") == "mapped" and SHA_RE.fullmatch(str(a.get("output_sha256") or ""))
    ]
    if mapped:
        return mapped[:3]
    fallback = [
        a for a in projected if SHA_RE.fullmatch(str(a.get("output_sha256") or ""))
    ]
    return fallback[:1]


def _amazon_mockup_url(row) -> str | None:
    """Discovery and download must choose the same verified source."""
    from app.modules.amazon_spy.service import verified_amazon_image_url

    return verified_amazon_image_url(row.full_image_url) or verified_amazon_image_url(row.thumbnail_url)


def _resolve_listing_title_and_mockup_url(
    db: Session,
    tenant_id: str,
    listing_key: str,
) -> tuple[str, str] | None:
    """Resolve `(title, verified_mockup_url)` for either an Etsy listing or Amazon `98...` / ASIN key."""
    from app.modules.amazon_spy.redesign_bridge import ASIN_RE, redesign_key_to_asin

    asin = listing_key.upper() if ASIN_RE.fullmatch(listing_key.upper()) else redesign_key_to_asin(listing_key)
    if asin and sa_inspect(db.connection()).has_table("amazon_spy_listings"):
        from app.modules.amazon_spy.model import AmazonSpyListing

        amz = db.get(AmazonSpyListing, (tenant_id, asin))
        if amz is not None:
            img_url = _amazon_mockup_url(amz)
            if img_url:
                return str(amz.title or ""), img_url

    etsy = db.scalar(
        select(EtsySpyListing)
        .where(
            EtsySpyListing.tenant_id == tenant_id,
            EtsySpyListing.listing_key == listing_key,
        )
        .order_by(desc(EtsySpyListing.is_current), desc(EtsySpyListing.observed_at))
        .limit(1)
    )
    if etsy is not None:
        meta = etsy.metadata_json if isinstance(etsy.metadata_json, dict) else {}
        img_url = verified_image_url(meta.get("thumbnailUrl")) or verified_image_url(meta.get("fullImageUrl"))
        if img_url:
            return str(etsy.title or ""), img_url
    return None


async def screen_listing_mockup_triage(
    session_factory,
    *,
    tenant_id: str,
    listing_key: str,
    force_rescan: bool = False,
) -> dict[str, Any]:
    """Pre-Extraction Stage 1: Inspect `(Competitor Title + Source Mockup 512px WebP)` before PNG extraction."""
    with session_factory() as db:
        resolved = _resolve_listing_title_and_mockup_url(db, tenant_id, listing_key)
        if resolved is None:
            return {"status": "unavailable", "listing_key": listing_key, "stage": "mockup_triage"}
        comp_title, mockup_url = resolved
        tenant_ip_rules = get_tenant_ip_rules(db, tenant_id)
        fingerprint = hashlib.sha256(
            f"v3|{normalize_clause_text(comp_title, strip_blanks=True)}|{mockup_url}".encode("utf-8")
        ).hexdigest()
        msha_id = mockup_sha_check_id(fingerprint)
        cached = None
        if not force_rescan:
            cached = db.get(EtsySpyTrademark, (tenant_id, DESIGN_TM_AGENT_ID, msha_id))

    stamp = utcnow()
    if cached is not None and cached.status == "complete":
        evaluated = {
            "status": "complete",
            "risk": cached.risk or "no_match",
            "live_count": cached.live_count,
            "unknown_count": cached.unknown_count,
            "dead_count": cached.dead_count,
            "matches": cached.matched_json if isinstance(cached.matched_json, list) else [],
            "phrase_summary": cached.title or "(Không có chữ trên Design)",
            "design_sha256": fingerprint,
        }
    else:
        raw_img = await download_verified_mockup_image(mockup_url)
        if raw_img is None:
            return {"status": "unavailable", "listing_key": listing_key, "stage": "mockup_triage"}
        webp_bytes, webp_mime = await asyncio.to_thread(prepare_mockup_triage_image, raw_img)
        vision_doc, provider_used = await analyze_design_with_vision(
            session_factory,
            tenant_id=tenant_id,
            image_bytes=webp_bytes,
            image_mime=webp_mime,
            prompt=build_mockup_triage_prompt(comp_title),
            allow_codex_fallback=False,
        )
        evaluated = evaluate_vision_and_phrases(
            vision_doc,
            design_sha256=fingerprint,
            position="mockup",
            source_label=MOCKUP_TRIAGE_SOURCE,
            tenant_ip_rules=tenant_ip_rules,
        )
        with session_factory() as db:
            _upsert_trademark_row(
                db,
                {
                    "tenant_id": tenant_id,
                    "agent_id": DESIGN_TM_AGENT_ID,
                    "check_id": msha_id,
                    "kind": KIND_MOCKUP_SHA,
                    "keyword": provider_used[:220],
                    "title": evaluated["phrase_summary"],
                    "status": "complete",
                    "risk": evaluated["risk"],
                    "live_count": evaluated["live_count"],
                    "dead_count": evaluated["dead_count"],
                    "unknown_count": evaluated["unknown_count"],
                    "matched_json": evaluated["matches"],
                    "source": MOCKUP_TRIAGE_SOURCE,
                    "checked_at": stamp,
                    "source_as_of": stamp,
                },
            )
            db.commit()

    with session_factory() as db:
        _upsert_trademark_row(
            db,
            {
                "tenant_id": tenant_id,
                "agent_id": DESIGN_TM_AGENT_ID,
                "check_id": mockup_listing_check_id(listing_key),
                "kind": KIND_MOCKUP_TRIAGE,
                "keyword": fingerprint,
                "title": evaluated["phrase_summary"],
                "status": "complete",
                "risk": evaluated["risk"],
                "live_count": evaluated["live_count"],
                "dead_count": evaluated["dead_count"],
                "unknown_count": evaluated["unknown_count"],
                "matched_json": evaluated["matches"],
                "source": MOCKUP_TRIAGE_SOURCE,
                "checked_at": stamp,
                "source_as_of": stamp,
            },
        )
        db.commit()

    return {
        "status": "complete",
        "stage": "mockup_triage",
        "listing_key": listing_key,
        "risk": evaluated["risk"],
        "live_count": evaluated["live_count"],
        "review_count": evaluated["unknown_count"],
        "dead_count": evaluated["dead_count"],
        "phrases": evaluated["phrase_summary"],
        "design_sha256": fingerprint,
        "matches": evaluated["matches"],
        "checked_at": stamp,
    }


def _design_screening_inputs(session_factory, tenant_id, listing_key, force_rescan):
    # Keep blocking eligibility SQL and its Session on the same worker thread.
    with session_factory() as db:
        tenant_ip_rules = get_tenant_ip_rules(db, tenant_id)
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
            return None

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

        return tenant_ip_rules, chosen_job.id, assets, cached_by_sha


async def screen_listing_extracted_designs(
    session_factory,
    *,
    tenant_id: str,
    listing_key: str,
    force_rescan: bool = False,
) -> dict[str, Any]:
    """Post-Extraction Stage 2: Screen all active extracted Design PNGs for `listing_key`."""
    inputs = await asyncio.to_thread(
        _design_screening_inputs, session_factory, tenant_id, listing_key, force_rescan,
    )
    if inputs is None:
        return {"status": "awaiting_design", "listing_key": listing_key, "assets": 0}
    tenant_ip_rules, chosen_job_id, assets, cached_by_sha = inputs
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
            job_id=chosen_job_id,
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
            source_label="Extracted Design Visual IP",
            tenant_ip_rules=tenant_ip_rules,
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

    sev_order = {"conflict": 0, "review": 1, "scrub_seo": 2, "dead": 3}
    combined_matches.sort(key=lambda m: sev_order.get(str(m.get("severity")), 4))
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
        "stage": "extracted_design",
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


async def screen_listing_best_available(
    session_factory,
    *,
    tenant_id: str,
    listing_key: str,
    force_rescan: bool = False,
) -> dict[str, Any]:
    """On-demand 1-click scan: checks extracted PNG if ready; otherwise immediately triages Mockup + Title!"""
    res = await screen_listing_extracted_designs(
        session_factory,
        tenant_id=tenant_id,
        listing_key=listing_key,
        force_rescan=force_rescan,
    )
    if res.get("status") == "awaiting_design":
        return await screen_listing_mockup_triage(
            session_factory,
            tenant_id=tenant_id,
            listing_key=listing_key,
            force_rescan=force_rescan,
        )
    return res


def _recent_extractions():
    # Keep the invariant predicate visible to PostgreSQL even on generic
    # prepared plans, so it can use ix_cam_tm_recent_extractions.
    return (
        select(ProcessingJobModel)
        .where(
            ProcessingJobModel.job_type == literal(EXTRACTION_JOB_TYPE, literal_execute=True),
            ProcessingJobModel.cancellation_requested.is_(False),
            ProcessingJobModel.status == literal("completed", literal_execute=True),
        )
        .order_by(desc(ProcessingJobModel.updated_at), desc(ProcessingJobModel.created_at),
                  desc(ProcessingJobModel.id))
        .limit(800)
    )


def _available_design_jobs(db, tenant: str, by_key: dict[str, str]) -> set[str]:
    """Match the same four-record history and access gate used by the screener."""
    job = ProcessingJobModel
    keys = list(by_key)
    ranked = select(
        job.id,
        func.row_number().over(
            partition_by=job.entity_id, order_by=(job.created_at.desc(), job.id.desc()),
        ).label("recency"),
    ).where(
        job.tenant_id == tenant, job.job_type == EXTRACTION_JOB_TYPE,
        job.entity_id.in_(keys), job.cancellation_requested.is_(False),
    ).subquery()
    return set(db.scalars(select(job.id).where(
        job.tenant_id == tenant, job.job_type == EXTRACTION_JOB_TYPE,
        job.status == "completed", job.cancellation_requested.is_(False),
        job.id.in_(list(by_key.values())),
        job.id.in_(select(ranked.c.id).where(ranked.c.recency <= 4)),
        extraction_access_condition(tenant, db=db, listing_keys=keys),
    )))


def _discover_next_design_batch(session_factory, limit: int = DESIGN_BATCH_LIMIT) -> list[tuple[str, str]]:
    """Find Picked first, then newest Eligible listings with extracted PNGs needing Stage 2 verification."""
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
        except SQLAlchemyError:
            # A failed statement invalidates this transaction on PostgreSQL.
            raise
        except Exception as exc:
            LOG.warning("tm_vision_v3 optional_amazon_skipped reason=%s", type(exc).__name__)

        recent_jobs = db.scalars(_recent_extractions()).all()
        if not recent_jobs:
            return []

        candidate_jobs: dict[tuple[str, str], tuple[bool, str, str]] = {}
        for job in recent_jobs:
            key = (job.tenant_id, job.entity_id)
            if key in candidate_jobs:
                continue
            assets = _select_scannable_assets(job)
            if not assets:
                continue
            is_picked = key in picked_pairs
            candidate_jobs[key] = (is_picked, assets[0]["output_sha256"], job.id)

        if not candidate_jobs:
            return []

        tenants = {t for t, _ in candidate_jobs}
        check_ids = [listing_check_id(lk) for _, lk in candidate_jobs]
        existing_rows = db.execute(
            select(EtsySpyTrademark.tenant_id, EtsySpyTrademark.check_id, EtsySpyTrademark.keyword).where(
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

        todo: list[tuple[bool, str, str, str]] = []
        for (tenant_id, listing_key), (is_picked, primary_sha, job_id) in candidate_jobs.items():
            if already_done.get((tenant_id, listing_key)) == primary_sha:
                continue
            todo.append((is_picked, tenant_id, listing_key, job_id))

        todo.sort(key=lambda item: (not item[0],))
        # Filter BEFORE the limit. A full page of retired jobs otherwise
        # occupies every slot forever, even when later listings are eligible.
        allowed = set()
        for tenant in {row[1] for row in todo}:
            by_key = {k: jid for _, t, k, jid in todo if t == tenant}
            allowed.update((tenant, jid) for jid in _available_design_jobs(db, tenant, by_key))
        return [(t, k) for _, t, k, jid in todo if (t, jid) in allowed][:limit]


def _discover_next_mockup_batch(session_factory, limit: int = MOCKUP_BATCH_LIMIT) -> list[tuple[str, str]]:
    """Find newest Eligible Etsy & Amazon listings that have NOT yet run Stage 1 Pre-Extraction Mockup Triage."""
    with session_factory() as db:
        if db.get_bind().dialect.name == "postgresql":
            db.execute(text("SET LOCAL statement_timeout = '2500ms'"))

        candidates: list[tuple[datetime, str, str]] = []

        # 1. Recent active Etsy listings
        etsy_rows = db.execute(
            select(
                EtsySpyListing.tenant_id,
                EtsySpyListing.listing_key,
                EtsySpyListing.observed_at,
                EtsySpyListing.metadata_json,
            )
            .where(
                EtsySpyListing.is_current.is_(True),
                ~EtsySpyListing.title.ilike("%custom%"),
            )
            .order_by(EtsySpyListing.observed_at.desc().nulls_last())
            .limit(450)
        ).all()
        seen_pairs: set[tuple[str, str]] = set()
        for t_id, l_key, obs_at, meta in etsy_rows:
            if (t_id, l_key) in seen_pairs:
                continue
            m = meta if isinstance(meta, dict) else {}
            if not (verified_image_url(m.get("thumbnailUrl")) or verified_image_url(m.get("fullImageUrl"))):
                continue
            seen_pairs.add((t_id, l_key))
            ts = obs_at if isinstance(obs_at, datetime) else datetime.min.replace(tzinfo=timezone.utc)
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            candidates.append((ts, t_id, l_key))

        # 2. Recent active Amazon listings (mapped via bijective `98...` redesign key)
        try:
            if sa_inspect(db.connection()).has_table("amazon_spy_listings"):
                from app.modules.amazon_spy.eligibility import is_amazon_row_eligible
                from app.modules.amazon_spy.model import AmazonSpyListing
                from app.modules.amazon_spy.redesign_bridge import asin_to_redesign_key

                amz_rows = db.scalars(
                    select(AmazonSpyListing)
                    .where(
                        AmazonSpyListing.is_current.is_(True),
                        ~AmazonSpyListing.title.ilike("%custom%"),
                    )
                    .order_by(AmazonSpyListing.observed_at.desc().nulls_last())
                    .limit(250)
                ).all()
                for a_row in amz_rows:
                    if not is_amazon_row_eligible(a_row):
                        continue
                    if not _amazon_mockup_url(a_row):
                        continue
                    try:
                        rkey = asin_to_redesign_key(a_row.listing_key)
                    except ValueError:
                        continue
                    if (a_row.tenant_id, rkey) in seen_pairs:
                        continue
                    seen_pairs.add((a_row.tenant_id, rkey))
                    ts = a_row.observed_at if isinstance(a_row.observed_at, datetime) else datetime.min.replace(tzinfo=timezone.utc)
                    if ts.tzinfo is None:
                        ts = ts.replace(tzinfo=timezone.utc)
                    candidates.append((ts, a_row.tenant_id, rkey))
        except SQLAlchemyError:
            # A failed statement invalidates this transaction on PostgreSQL.
            raise
        except Exception as exc:
            LOG.warning("tm_vision_v3 optional_amazon_skipped reason=%s", type(exc).__name__)

        if not candidates:
            return []

        tenants = {t for _, t, _ in candidates}
        mck_ids = [mockup_listing_check_id(lk) for _, _, lk in candidates]
        lst_ids = [listing_check_id(lk) for _, _, lk in candidates]
        done_rows = db.execute(
            select(EtsySpyTrademark.tenant_id, EtsySpyTrademark.check_id).where(
                EtsySpyTrademark.tenant_id.in_(tenants),
                EtsySpyTrademark.agent_id == DESIGN_TM_AGENT_ID,
                EtsySpyTrademark.check_id.in_(mck_ids + lst_ids),
                EtsySpyTrademark.status == "complete",
            )
        ).all()
        done_pairs: set[tuple[str, str]] = set()
        for t_id, cid in done_rows:
            if cid.startswith("mck:"):
                done_pairs.add((t_id, cid.removeprefix("mck:")))
            elif cid.startswith("lst:"):
                done_pairs.add((t_id, cid.removeprefix("lst:")))

        candidates.sort(key=lambda x: x[0], reverse=True)
        out: list[tuple[str, str]] = []
        for _ts, t_id, l_key in candidates:
            if (t_id, l_key) not in done_pairs:
                out.append((t_id, l_key))
                if len(out) >= limit:
                    break
        return out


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


def batch_mockup_checks_by_listing(
    db: Session,
    tenant_id: str,
    listing_keys: set[str],
) -> dict[str, EtsySpyTrademark]:
    if not listing_keys:
        return {}
    cids = [mockup_listing_check_id(k) for k in listing_keys]
    rows = db.scalars(
        select(EtsySpyTrademark).where(
            EtsySpyTrademark.tenant_id == tenant_id,
            EtsySpyTrademark.agent_id == DESIGN_TM_AGENT_ID,
            EtsySpyTrademark.kind == KIND_MOCKUP_TRIAGE,
            EtsySpyTrademark.check_id.in_(cids),
        )
    ).all()
    return {row.check_id.removeprefix("mck:"): row for row in rows}


def extract_listing_scrub_terms(
    db: Session,
    tenant_id: str,
    listing_key: str,
    *,
    source_title: str = "",
) -> list[str]:
    """Return competitor SEO phrases that must be scrubbed from outbound TikTok Shop SEO copy."""
    scrubs: dict[str, None] = {}
    if source_title:
        idx_path = resolve_index_path()
        tenant_rules = get_tenant_ip_rules(db, tenant_id)
        if idx_path.is_file():
            with closing(open_phrase_index(idx_path)) as idx:
                verdict = screen_text(
                    source_title, index=idx, surface="title", tenant_ip_rules=tenant_rules
                )
        else:
            verdict = screen_text(
                source_title, index=None, surface="title", tenant_ip_rules=tenant_rules
            )
        for term in verdict.scrub_terms:
            scrubs[term] = None
        # Also include any single-class 025 wordmarks not printed on the shirt
        visual_chk = db.get(
            EtsySpyTrademark, (tenant_id, DESIGN_TM_AGENT_ID, listing_check_id(listing_key))
        ) or db.get(
            EtsySpyTrademark, (tenant_id, DESIGN_TM_AGENT_ID, mockup_listing_check_id(listing_key))
        )
        printed_norm = normalize_clause_text(visual_chk.title or "", strip_blanks=False) if visual_chk else ""
        for m in verdict.matches:
            if (
                not m.get("isHardIp")
                and m.get("category") in {
                    "uspto_supplemental_025",
                    "uspto_seo_filler_025",
                    "uspto_ornamental_025",
                    "uspto_incontestable_025",
                    "uspto_wordmark",
                }
            ):
                mt = str(m.get("markText") or "").strip()
                if mt and (not printed_norm or f" {mt} " not in f" {printed_norm} "):
                    scrubs[mt] = None
    return list(scrubs)[:16]


_SCRUBBABLE_025_CATEGORIES = frozenset({
    "uspto_supplemental_025",
    "uspto_seo_filler_025",
    "uspto_ornamental_025",
    "uspto_incontestable_025",
    "uspto_wordmark",
})


def merge_title_and_design_tm(
    base_item: dict[str, Any],
    *,
    design_check: EtsySpyTrademark | None,
    has_extracted_design: bool,
    mockup_check: EtsySpyTrademark | None = None,
) -> dict[str, Any]:
    """Merge Layer 0 (Title Phrase V3), Stage 1 (Pre-Extraction Mockup AI), and Stage 2 (Extracted PNG AI)."""
    title_tm = str(base_item.get("tm") or "pending")
    raw_title_matches = [dict(m) for m in (base_item.get("tmMatches") or []) if isinstance(m, dict)]
    for m in raw_title_matches:
        m.setdefault("surface", "title")

    # Combine visual checks: Stage 2 (Extracted PNG) is authoritative for printed phrases;
    # Stage 1 (Mockup Triage) supplies instant pre-extraction IP & printed-text signal!
    active_visual = (
        design_check
        if (design_check is not None and design_check.status == "complete")
        else (mockup_check if (mockup_check is not None and mockup_check.status == "complete") else None)
    )

    if active_visual is None:
        design_tm = "pending_scan" if has_extracted_design else "awaiting_design"
        design_matches: list[dict[str, Any]] = []
        design_phrases = None
        design_checked_at = None
        visual_stage = None
    else:
        visual_stage = "extracted_design" if active_visual is design_check else "mockup_triage"
        raw_dm = active_visual.matched_json if isinstance(active_visual.matched_json, list) else []
        design_matches = [dict(m) for m in raw_dm if isinstance(m, dict)]
        # If both mockup_check and design_check exist and mockup_check caught a semantic/visual IP conflict
        # that wasn't repeated on a pure textless/cropped back asset, preserve that visual IP conflict!
        if (
            active_visual is design_check
            and mockup_check is not None
            and mockup_check.status == "complete"
            and mockup_check.live_count > 0
            and design_check.live_count == 0
        ):
            for mm in (mockup_check.matched_json or []):
                if isinstance(mm, dict) and mm.get("severity") == "conflict":
                    design_matches.append(dict(mm))

        has_vis_conflict = any(m.get("severity") == "conflict" or m.get("liveStatus") == "LIVE" for m in design_matches)
        has_vis_review = any(m.get("severity") == "review" for m in design_matches)
        if has_vis_conflict or active_visual.live_count > 0:
            design_tm = "LIVE"
        elif has_vis_review or active_visual.unknown_count > 0 or active_visual.risk == "warning":
            design_tm = "review"
        else:
            design_tm = "no_match"
        design_phrases = active_visual.title
        design_checked_at = active_visual.checked_at

    # Print-vs-SEO Separation (`SAFE_CONCEPT_SCRUB_SEO`):
    # When visual inspection confirms the shirt graphic itself is CLEAN (`design_tm == "no_match"`),
    # any single-class Class 025 clothing label in the competitor's title that is NOT printed on the shirt
    # is downgraded to `scrub_seo` (kept out of our outbound TikTok SEO, without false-blocking the design!).
    printed_norm = (
        f" {normalize_clause_text(design_phrases or '', strip_blanks=False)} "
        if (design_phrases and design_phrases != "(Không có chữ trên Design)")
        else ""
    )

    scrub_terms: list[str] = []
    title_matches: list[dict[str, Any]] = []
    for m in raw_title_matches:
        sev = str(m.get("severity") or "")
        cat = str(m.get("category") or "")
        mark_txt = str(m.get("markText") or "").strip()
        norm_mark = normalize_clause_text(mark_txt, strip_blanks=False)
        if sev == "scrub_seo" or m.get("liveStatus") == "SCRUB_SEO":
            if mark_txt and mark_txt not in scrub_terms:
                scrub_terms.append(mark_txt)
            title_matches.append({**m, "severity": "scrub_seo", "liveStatus": "SCRUB_SEO"})
            continue

        if (
            design_tm == "no_match"
            and active_visual is not None
            and not m.get("isHardIp")
            and cat in _SCRUBBABLE_025_CATEGORIES
            and norm_mark
            and (not printed_norm or f" {norm_mark} " not in printed_norm)
        ):
            if mark_txt and mark_txt not in scrub_terms:
                scrub_terms.append(mark_txt)
            title_matches.append(
                {
                    **m,
                    "severity": "scrub_seo",
                    "liveStatus": "SCRUB_SEO",
                    "reason": "Chỉ nằm ở phần SEO của đối thủ (không in trên áo) — sẽ tự động lọc khi viết SEO TikTok Shop.",
                }
            )
        else:
            title_matches.append(m)

    # Recompute effective `title_tm` after Print-vs-SEO Separation
    title_conflicts = [
        m
        for m in title_matches
        if m.get("severity") == "conflict"
        or (m.get("liveStatus") == "LIVE" and m.get("severity") != "scrub_seo")
    ]
    title_reviews = [
        m
        for m in title_matches
        if m.get("severity") == "review" or m.get("liveStatus") in ("PENDING", "REVIEW")
    ]
    if raw_title_matches:
        if title_conflicts:
            effective_title_tm = "LIVE"
        elif title_reviews:
            effective_title_tm = "review"
        elif title_tm in ("LIVE", "review") and scrub_terms:
            effective_title_tm = "no_match"
        else:
            effective_title_tm = title_tm
    else:
        effective_title_tm = title_tm

    design_conflicts = [
        m
        for m in design_matches
        if m.get("severity") == "conflict"
        or (m.get("liveStatus") == "LIVE" and m.get("severity") != "scrub_seo")
    ]

    if effective_title_tm == "LIVE" or design_tm == "LIVE":
        overall_tm = "LIVE"
    elif effective_title_tm == "review" or design_tm == "review":
        overall_tm = "review"
    elif effective_title_tm in ("pending", "unverified") and design_tm not in ("no_match",):
        overall_tm = effective_title_tm
    elif effective_title_tm == "DEAD" and design_tm != "no_match":
        overall_tm = "DEAD"
    elif effective_title_tm == "DEAD" and not scrub_terms:
        overall_tm = "DEAD"
    else:
        overall_tm = "no_match"

    if overall_tm == "LIVE":
        tm_decision = "block_ip"
    elif overall_tm == "review":
        tm_decision = "review_ornamental"
    elif scrub_terms:
        tm_decision = "safe_scrub_seo"
    else:
        tm_decision = "clean"

    trigger_surface: str | None = None
    primary_conflict: str | None = None
    if design_conflicts and title_conflicts:
        trigger_surface = "both"
        primary_conflict = str(
            design_conflicts[0].get("markText") or title_conflicts[0].get("markText") or ""
        )
    elif design_conflicts:
        trigger_surface = str(design_conflicts[0].get("surface") or "design_slogan")
        primary_conflict = str(design_conflicts[0].get("markText") or "")
    elif title_conflicts:
        trigger_surface = "title"
        primary_conflict = str(title_conflicts[0].get("markText") or "")
    elif overall_tm == "review":
        rev_candidates = [
            m for m in [*design_matches, *title_matches] if m.get("severity") == "review"
        ] or [*design_matches, *title_matches]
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
        "tmDecision": tm_decision,
        "tmScrubTerms": scrub_terms,
        "tmVisualStage": visual_stage,
        "tmCommonWord": False
        if overall_tm != "LIVE"
        else bool(base_item.get("tmCommonWord") and not design_conflicts and not title_conflicts),
        "tmTitle": effective_title_tm,
        "tmDesign": design_tm,
        "tmDesignPhrases": design_phrases,
        "tmDesignCheckedAt": design_checked_at,
        "tmTriggerSurface": trigger_surface,
        "tmPrimaryConflict": primary_conflict or None,
        "tmMatches": merged_matches[:12],
    }


async def _run_bounded(sem: asyncio.Semaphore, coro) -> bool:
    async with sem:
        try:
            res = await coro
            return isinstance(res, dict) and res.get("status") == "complete"
        except Exception as exc:
            LOG.warning("tm_v3_vision_item_skipped reason=%s", type(exc).__name__)
            return False


async def _discover_batches(session_factory):
    # Each pass has its own session. A timeout in one must not discard
    # the other pass or schedule duplicate work to retry the whole cycle.
    batches = await asyncio.gather(
        asyncio.to_thread(_discover_next_design_batch, session_factory, DESIGN_BATCH_LIMIT),
        asyncio.to_thread(_discover_next_mockup_batch, session_factory, MOCKUP_BATCH_LIMIT),
        return_exceptions=True,
    )
    for index, batch in enumerate(batches):
        if isinstance(batch, Exception):
            state = getattr(getattr(batch, "orig", None), "sqlstate", None)
            LOG.warning(
                "tm_vision_v3 discovery_failed stage=%s reason=%s sqlstate=%s",
                ("design", "mockup")[index], type(batch).__name__,
                state if isinstance(state, str) and re.fullmatch(r"[0-9A-Z]{5}", state) else "unknown",
            )
            batches[index] = []
        elif isinstance(batch, BaseException):
            raise batch
    return batches


async def _loop(session_factory) -> None:
    await asyncio.sleep(10)
    sem = asyncio.Semaphore(CONCURRENCY)
    while True:
        delay = 18.0
        try:
            if os.getenv("CAM_DESIGN_TM_WORKER_ENABLED", "1") == "1":
                design_batch, mockup_batch = await _discover_batches(session_factory)
                tasks = [
                    *(
                        _run_bounded(
                            sem,
                            screen_listing_extracted_designs(
                                session_factory, tenant_id=t, listing_key=lk
                            ),
                        )
                        for t, lk in design_batch
                    ),
                    *(
                        _run_bounded(
                            sem,
                            screen_listing_mockup_triage(
                                session_factory, tenant_id=t, listing_key=lk
                            ),
                        )
                        for t, lk in mockup_batch
                    ),
                ]
                if tasks:
                    results = await asyncio.gather(*tasks)
                    done = sum(1 for ok in results if ok)
                    if done:
                        LOG.info(
                            "tm_vision_v3 completed=%d design_queued=%d mockup_queued=%d",
                            done,
                            len(design_batch),
                            len(mockup_batch),
                        )
                    full_batch = (
                        len(design_batch) >= DESIGN_BATCH_LIMIT
                        or len(mockup_batch) >= MOCKUP_BATCH_LIMIT
                    )
                    # An unavailable input must not cause an immediate busy loop.
                    delay = (1.8 if full_batch else 10.0) if done else 35.0
                else:
                    delay = 22.0
        except Exception as exc:
            LOG.warning("tm_vision_v3 paused reason=%s", type(exc).__name__)
            delay = 35.0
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
