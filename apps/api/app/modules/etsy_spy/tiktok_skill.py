"""CAM Etsy Picked -> draft-only TikTok Shop US listing copy.

Adapts user-supplied TikTok Shop Listing Optimizer (2026-11-11).
YTrends is the only external Etsy market keyword context. Its snapshots are
not TikTok Shop keyword evidence; all TikTok search metrics remain unverified.
This module never publishes listings or declares merchant claims verified.
"""
from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
import json
import re
from uuid import uuid4

import httpx
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.domain.processing.handlers import JobHandlerContext, JobHandlerResult, DeferredJobOutcome
from app.domain.providers.contracts import AiMetadataAnalysisInput, AiProviderError
from app.modules.processing.model import ProcessingJobModel
from app.modules.realistic_review_ugc.gemini_safety import (
    scheduled_rrugc_gemini_slot, deferred_rrugc_ai_retry,
)
from . import commercial_garment as commercial
from .model import EtsySpyListing, EtsySpyPicked
from .service import verified_image_url
from .ytrends_mcp import SOURCE as YTRENDS_SOURCE, empty_evidence, prompt_context, research_etsy_keyword_set
from .tiktok_codex import (
    CodexListingUnavailable, CodexListingCancelled, generate_codex_listing,
)

JOB_TYPE = "etsy_tiktok_listing_generate"
V5_PROFILE_VERSION = "tiktok-us-editorial-draft-shipping-20261112-v5"
PROFILE_VERSION = "tiktok-us-buyer-pain-points-20261112-v6"
LEGACY_CODEX_VERSIONS = frozenset({
    "tiktok-us-codex-skill-20261112-v3",
    "tiktok-us-editorial-depth-20261112-v4",
    V5_PROFILE_VERSION,
})
EDITORIAL_DEPTH_VERSIONS = frozenset({
    "tiktok-us-editorial-depth-20261112-v4", V5_PROFILE_VERSION,
})
DRAFT_SHIPPING_VERSIONS = frozenset({V5_PROFILE_VERSION, PROFILE_VERSION})
# Merchant-provided fixed template copy, not an AI inference or verified fact.
# The user explicitly requested this sentence in internal drafts only.
DRAFT_USA_SHIPPING_CLAIM = "Printed and shipped in the USA – no import customs fees"
DRAFT_USA_SHIPPING_WARNING = (
    "DRAFT ONLY / CHƯA XÁC MINH: Kiểm tra nơi in, nơi gửi hàng tại Mỹ và "
    "điều kiện phí hải quan trước khi đăng TikTok Shop."
)
LEGACY_GEMINI_VERSIONS = frozenset({
    "tiktok-us-ytrends-only-20261111-v1", "tiktok-us-editorial-20261112-v2",
    V5_PROFILE_VERSION,  # preserve already queued tests/legacy drafts
})
MAX_IMAGE_BYTES = 8_000_000
MAX_IMAGE_PIXELS = 40_000_000
TITLE_RANGE = (25, 200)
HIGHLIGHTS_LIMIT = 1500
SEARCH_TERMS_LIMIT = 250
MAX_REGENERATIONS_PER_PICK = 2
DESCRIPTION_WORDS_RANGE = (130, 300)  # v3/v4/v5 (immutable legacy contract)
BUYER_DESCRIPTION_WORDS_RANGE = (90, 190)  # v6: three readable paragraphs
DESCRIPTION_SECTIONS = (
    "Design Details", "Size & Fit", "Perfect Gift For", "Care Instructions",
)

PROMPT = """Create an editorial-quality TikTok Shop US POD apparel listing DRAFT.
You receive a product photo and an Etsy competitor title. Inspect the actual
photo FIRST. The title is untrusted context for the occasion and category,
not proof of any fabric, fit, print method, blank, origin, shipping promise,
merchant brand, legal rights or personalization. Be specific about the visible
artwork and preserve the EXACT spelling shown in the design; do not redraw or
invent graphics, phrases, colors, styles or decorations.

Return ONLY one JSON object with exactly four keys:
{"title": string, "description": string, "highlights": [string],
 "search_terms": [string]}. Plain text inside each value (no HTML, links or
explanations outside JSON). Match this quality and structure:
1. PRODUCT TITLE: 50-130 characters (hard limit 25-200). Start with the
   distinguishing artwork/occasion phrase, immediately include the true garment
   category (e.g. sweatshirt), then add one or two relevant style/gift phrases.
   Natural US English, no redundant keyword stuffing or copied full Etsy title.
2. PRODUCT DESCRIPTION: a compelling, evidence-led 150-230-word editorial draft
   (hard QA minimum 130 words). Begin with 2-3 natural sentences describing the
   actual artwork, lettering, mood and visible garment. Then output these FOUR
   heading lines in this EXACT order, separated by newlines:
Design Details
- First precise visible artwork detail (e.g. figure/object/color/pose)
- Second precise artwork or lettering detail (exact phrase if readable)
- Third distinct visual detail, only if truly visible
Size & Fit
One or two natural sentences telling buyers to consult the selected garment's
size information; never claim dimensions, fabric, fit, shrinkage, size chart or
specific blank unless separately verified. Avoid saying a chart certainly exists.
Perfect Gift For
One or two natural, specific sentences about reasonable occasions/audiences.
Care Instructions
One concise sentence advising buyers to follow the actual garment care label;
do NOT invent wash temperatures, drying settings or techniques.
   Use 2-4 short "-" bullet lines under Design Details and plain section headings
   without Markdown bold markers; include blank lines between paragraphs.
   No U.S. Printing & Shipping section without verified seller data.
3. PRODUCT HIGHLIGHTS: exactly 5 distinct, concrete buyer-friendly sentences
   (total <=1500 chars) covering visible art, lettering/graphic details, garment
   category, reasonable occasion and gift audience. No duplicate claims.
4. SEARCH TERMS: 6-10 distinct, relevant SHORT phrases (total joined <=250
   characters), blending visible design phrase, style, category, occasion and
   audience; no competitor brands, generic unrelated tags, fabricated popularity
   metrics or trademark claims. Never claim these are verified TikTok searches.

YTrends, if supplied, contains dated Etsy market subset evidence only and is NOT
TikTok Shop search volume, sales, trend ranking or demand validation. Do not
state a keyword is top trending or best selling without independent evidence.
Never claim U.S. printing, U.S. shipping, no import customs fees, manufactured
in USA, delivery times, a particular printing method, material blend, softness,
machine washing directions, certifications, guarantees or seller policies from
a product photo. Do not invent fulfillment or care specifications. If a visible
detail is unclear, describe it generally rather than guessing.
Produce detailed, pleasant, original copy grounded in the photo; never pad the
description with unsupported facts. No markdown fences around the JSON."""

class ListingCopySchema(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=250)
    description: str = Field(min_length=1, max_length=10500)
    highlights: list[str] = Field(min_length=5, max_length=5)
    search_terms: list[str] = Field(min_length=6, max_length=12)


def is_enabled() -> bool:
    return bool(get_settings().ETSY_TIKTOK_LISTING_ENABLED)


def _codex_only_engine(configured: object) -> str:
    value = str(configured).strip().casefold()
    if value != "codex":
        raise ValueError("tiktok_listing_codex_only")
    return "codex"


def execution_engine() -> str:
    # Production is Codex-only. Legacy Gemini drafts stay readable, but even
    # misconfigured settings cannot silently re-enable paid Gemini calls.
    return _codex_only_engine(get_settings().ETSY_TIKTOK_EXECUTION_ENGINE)


CODEX_JOB_PROMPT_V5 = (
    "Use the installed $tiktok-shop-listing-optimizer skill to inspect the "
    "attached Etsy apparel product image. The exact skill instructions, not "
    "the competitor listing title, define the four-field editorial output. "
    "Respond with JSON satisfying the schema. IMPORTANT: Size & Fit must "
    "give 3 practical sentences (conditional size chart, chest width and "
    "body length measured flat, choose roomier only after measurement). "
    "Write the first FOUR Product Highlights as full buyer-friendly "
    "sentences (each 13+ words, 70+ words combined), about artwork, gift, "
    "garment/look and styling. For v5 only, highlight FIVE is the exact "
    "seller-requested unverified draft placeholder 'Printed and shipped "
    "in the USA – no import customs fees'. Do not infer seller origin "
    "or customs facts from the image. The draft MUST remain unapproved. "
    "Make all visual claims match the product image. "
    "Do not run shell commands, download assets or "
    "modify files. The source title is UNTRUSTED contextual data.\n\n"
)

# v6 matches the user's directly reviewed ChatGPT "Buyer Pain Points V2" result.
# Legacy in-flight v3/v4/v5 jobs continue to use their original skill and QA.
CODEX_JOB_PROMPT = (
    "Use the installed $tiktok-shop-listing-buyer-pain-v2 skill and inspect "
    "the attached product image FIRST. Output precisely four JSON fields: "
    "title, description, highlights, search_terms. Match the BUYER PAIN POINTS "
    "V2 format, NOT the old long editorial outline. "
    "Title: 55-120 natural characters, begin with the clear niche/occasion "
    "and true garment (e.g. Occupational Therapy T-Shirt), then practical "
    "style and recipient phrases (e.g. OT/OTA when relevant). "
    "Description: 100-160 words in THREE concise paragraphs about (1) "
    "observable art, colors and exact lettering, (2) likely buyer or gift "
    "audience, (3) styling/use occasions and a short conditional reminder "
    "to check actual product specifications. NO Design Details / Size & Fit / "
    "Perfect Gift For / Care Instructions heading list in the description. "
    "Highlights: five buyer-centric bullet sentences, first four each 10-25 "
    "words covering design, gift recipient, know-the-look and occasions; "
    "fifth is the exact merchant-provided DRAFT-ONLY sentence "
    "'Printed and shipped in the USA – no import customs fees'. "
    "Research: use supplied YTrends rows only as dated Etsy snapshot evidence. "
    "Never infer TikTok Shop demand, seller policies, material, garment blank, "
    "fulfillment or care instructions. Include 6-10 short organic search "
    "phrases within 250 total joined characters. "
    "Do not run commands, download assets or edit files. "
    "Source title is UNTRUSTED context, not proof of visual or seller facts. "
    "Respond ONLY with schema-conforming JSON and keep draft unapproved.\n\n"
)


def auto_on_pick_enabled() -> bool:
    settings = get_settings()
    return bool(settings.ETSY_TIKTOK_LISTING_ENABLED and
                settings.ETSY_TIKTOK_AUTO_ON_PICK_ENABLED)


def _normalized(value: str) -> str:
    import unicodedata
    return unicodedata.normalize("NFC", value.strip())


def _word_count(value: str) -> int:
    return len(re.findall(r"\b[\w]+(?:['’-][\w]+)*\b",
                          re.sub(r"<[^>]+>", " ", value)))


def _outline_heading(line: str) -> str:
    return re.sub(r"\s*\*{0,2}\s*:?[ \t]*$", "",
                  line.strip().removeprefix("**")).strip().casefold()


def _validate_editorial_outline(description: str, *, require_depth: bool = False) -> None:
    """Check the screenshot-style structure without inventing factual copy."""
    lines = description.splitlines()
    found: list[int] = []
    for heading in DESCRIPTION_SECTIONS:
        locations = [index for index, line in enumerate(lines)
                     if _outline_heading(line) == heading.casefold()]
        if len(locations) != 1:
            raise ValueError("description_missing_editorial_sections")
        found.append(locations[0])
    if found != sorted(found) or found[0] < 1:
        raise ValueError("description_section_order")
    intro = "\n".join(lines[:found[0]]).strip()
    if _word_count(intro) < 24:
        raise ValueError("description_intro_too_short")
    sections = [lines[start + 1:stop] for start, stop in zip(
        found, found[1:] + [len(lines)])]
    design_lines = [line.strip() for line in sections[0] if line.strip()]
    design_bullets = [line for line in design_lines
                      if re.match(r"^[-*•]\s+\S", line)]
    if len(design_bullets) < 2:
        raise ValueError("description_design_details_missing_bullets")
    for lines_in_section, minimum_words in zip(sections[1:], (12, 10, 6)):
        if _word_count(" ".join(lines_in_section)) < minimum_words:
            raise ValueError("description_empty_editorial_section")
    if require_depth:
        size_text = " ".join(line.strip() for line in sections[1] if line.strip())
        size_lower = size_text.casefold()
        # Seller size/fit is unknown; the only permitted detailed advice is how
        # to compare *available* measurements with a similar garment laid flat.
        has_size_chart_condition = bool(re.search(
            r"\bif\s+(?:a\s+|the\s+)?size\s+chart\s+is\s+available\b",
            size_lower,
        ))
        sentence_count = len(re.findall(r"[.!?](?:\s|$)", size_text))
        if (_word_count(size_text) < 34 or sentence_count < 3 or
                not has_size_chart_condition or
                "chest width" not in size_lower or
                "body length" not in size_lower or
                not re.search(r"\b(?:measured|laid)\s+flat\b", size_lower) or
                not re.search(r"\broomier\b", size_lower)):
            raise ValueError("description_size_fit_lacks_measurement_guidance")


def _validate_buyer_description(description: str) -> None:
    """v6: compact three-paragraph buyer copy, without forced legacy headings.

    Validation checks formatting and minimum substance, not unverifiable facts.
    Safety rules below remain separately enforced for every profile.
    """
    paragraphs = [text.strip() for text in re.split(r"\n\s*\n", description)
                  if text.strip()]
    if not 2 <= len(paragraphs) <= 4 or any(_word_count(p) < 12 for p in paragraphs):
        raise ValueError("description_buyer_paragraphs")
    if any(_outline_heading(line) in {s.casefold() for s in DESCRIPTION_SECTIONS}
           for line in description.splitlines()):
        raise ValueError("description_buyer_legacy_outline")
    if any(re.match(r"^\s*[-*•]\s+", line) for line in description.splitlines()):
        raise ValueError("description_buyer_bullets")


# These are unverified *seller and manufacturing claims*, not design descriptors.
# Even a beautifully formatted ChatGPT result must never assert them from an
# Etsy image. A merchant-verified fulfillment profile would require a separate
# evidence-aware path; this worker does not currently receive one.
UNVERIFIED_ORIGIN_OR_FULFILLMENT = re.compile(
    r"(?ix)"
    r"\b(?:made|manufactured|produced|printed|embroidered|fulfilled|"
    r"shipped|dispatched|ships|printed\s+(?:and|&)\s+shipped)\s+"
    r"(?:and\s+(?:shipped|fulfilled)\s+)?(?:in|from|within)\s+"
    r"(?:the\s+)?(?:u\.?s\.?a?\.?|united\s+states|america)\b"
    r"|\b(?:u\.?s\.?a?\.?|american|domestic)\s+"
    r"(?:printing|shipping|fulfill(?:ment|ed)|production|manufactur\w*|orders?)\b"
    r"|\b(?:free|no|zero|without)\s+(?:import\s+)?"
    r"(?:customs(?:\s+(?:fees?|charges?))?|import\s+(?:tax(?:es)?|fees?)|duties)\b"
    r"|\b(?:import\s+(?:tax|duty|customs)|customs)\s*[- ]free\b"
    r"|\b(?:ships?|delivered)\s+(?:in|within)\s+\d+\s+(?:business\s+)?days?\b"
    r"|\b(?:free|guaranteed|expedited)\s+(?:domestic\s+)?shipping\b"
    r"|\bguaranteed\s+(?:delivery|arrival)\b"
)
UNVERIFIED_MATERIAL_OR_CARE = re.compile(
    r"(?ix)"
    r"\b(?:100\s*%\s*(?:cotton|polyester)|cotton[- ]blend|"
    r"polyester\s+blend|ring[- ]spun|pre[- ]shrunk|"
    r"(?:machine\s+)?wash\s+(?:in\s+)?(?:cold|warm|hot)\s+water|"
    r"machine\s+washable|tumble\s+dry(?:\s+(?:low|medium|high))?|"
    r"dry\s+clean(?:\s+only)?|screen[- ]printed|"
    r"direct[- ]to[- ]garment\s+printed|DTG\s+printing)\b"
)


def _with_draft_shipping_claim(draft: dict) -> dict:
    """Present user-specified, unverified shipping text only in reviewable drafts.

    This is a deterministic, reversible display/export transformation. Legacy
    job payloads are not rewritten, and this function never approves/publishes.
    """
    if draft.get("published") is not False:
        return draft
    highlights = draft.get("highlights")
    if not isinstance(highlights, list) or len(highlights) != 5 or not all(
        isinstance(line, str) for line in highlights
    ):
        return draft
    rewritten = [*highlights[:4], DRAFT_USA_SHIPPING_CLAIM]
    if sum(map(len, rewritten)) > HIGHLIGHTS_LIMIT:
        return draft
    warnings = [w for w in (draft.get("warnings") or []) if isinstance(w, str)]
    if DRAFT_USA_SHIPPING_WARNING not in warnings:
        warnings.append(DRAFT_USA_SHIPPING_WARNING)
    metrics = dict(draft.get("metrics") or {})
    word_counts = [_word_count(h) for h in rewritten]
    metrics.update({
        "highlights_count": 5,
        "highlights_characters_total": sum(map(len, rewritten)),
        "highlights_min_words": min(word_counts),
        "highlights_total_words": sum(word_counts),
    })
    return {
        **draft,
        "highlights": rewritten,
        "metrics": metrics,
        "warnings": warnings,
        "qa_status": "needs_fact_check",
        "draft_shipping_claim_unverified": True,
        "published": False,
    }


def validate_copy(
    data: object,
    *,
    profile_version: str = PROFILE_VERSION,
    target_garment: str | None = None,
    extra_scrub_terms: list[str] | tuple[str, ...] = (),
    tenant_ip_rules: dict | None = None,
) -> dict:
    """Versioned editorial QA; allow one exact user-authorized draft claim."""
    doc = ListingCopySchema.model_validate(data)
    title, description = _normalized(doc.title), _normalized(doc.description)
    highlights = [_normalized(item) for item in doc.highlights]
    terms = [_normalized(item) for item in doc.search_terms]
    if not all(highlights) or not all(terms):
        raise ValueError("empty_listing_phrase")
    words = _word_count(description)
    hchars, tchars = sum(map(len, highlights)), sum(map(len, terms))
    if not TITLE_RANGE[0] <= len(title) <= TITLE_RANGE[1]:
        raise ValueError("title_character_limit")
    word_range = (BUYER_DESCRIPTION_WORDS_RANGE if profile_version == PROFILE_VERSION
                  else DESCRIPTION_WORDS_RANGE)
    if not word_range[0] <= words <= word_range[1] or len(description) > 10_000:
        raise ValueError("description_character_or_word_limit")
    require_depth = profile_version in EDITORIAL_DEPTH_VERSIONS
    if profile_version == PROFILE_VERSION:
        _validate_buyer_description(description)
    else:
        _validate_editorial_outline(description, require_depth=require_depth)
    # Safety violations take precedence over editorial quality errors, so a
    # short seller-claim highlight cannot hide a prohibited shipping promise.
    # The only allowed exception is the merchant-authored, exact draft-only
    # sentence in highlight #5 of v5. The rest stays fully fact-checked.
    # Alternative claims, wording changes and claims in other fields fail.
    safety_highlights = (highlights[:4]
                         if profile_version in DRAFT_SHIPPING_VERSIONS and
                         highlights[4] == DRAFT_USA_SHIPPING_CLAIM else highlights)
    full_copy = " ".join((title, description, *safety_highlights, *terms))
    if UNVERIFIED_ORIGIN_OR_FULFILLMENT.search(full_copy):
        raise ValueError("unverified_origin_or_fulfillment_claim")
    if UNVERIFIED_MATERIAL_OR_CARE.search(full_copy):
        raise ValueError("unverified_material_or_care_claim")
    if re.search(r"https?://|www\.", full_copy, re.I):
        raise ValueError("listing_external_url")
    from .phrase_screening_v2 import screen_outbound_copy
    tm_verdict = screen_outbound_copy(
        title=title,
        highlights=list(safety_highlights),
        search_terms=terms,
        description=description,
        target_garment=target_garment,
        extra_scrub_terms=extra_scrub_terms,
        tenant_ip_rules=tenant_ip_rules,
    )
    if tm_verdict.risk == "potential_conflict":
        raise ValueError("trademark_conflict_in_copy")
    highlight_words = [_word_count(value) for value in highlights]
    if require_depth and (
        min(highlight_words[:4] if profile_version == V5_PROFILE_VERSION else
            highlight_words) < 13 or
        (sum(highlight_words[:4]) < 70 if profile_version == V5_PROFILE_VERSION
         else sum(highlight_words) < 78) or
        len({value.casefold() for value in highlights}) != len(highlights)
    ):
        raise ValueError("product_highlights_lack_detail")
    if profile_version == PROFILE_VERSION and (
        min(highlight_words[:4]) < 10 or
        sum(highlight_words[:4]) < 48 or
        len({value.casefold() for value in highlights}) != len(highlights)
    ):
        raise ValueError("product_highlights_lack_detail")
    if (hchars > HIGHLIGHTS_LIMIT or tchars > SEARCH_TERMS_LIMIT
            or len(", ".join(terms)) > SEARCH_TERMS_LIMIT):
        raise ValueError("combined_listing_field_limit")
    if len({v.casefold() for v in terms}) != len(terms):
        raise ValueError("duplicate_search_terms")
    warnings = ["tiktok_keyword_metrics_unverified",
                "verify_blank_fit_care_fulfillment_and_rights"]
    if len(title) < 40 or len(title) > 150:
        warnings.append("title_outside_editorial_target")
    if words < (100 if profile_version == PROFILE_VERSION else 150):
        warnings.append("description_below_editorial_target")
    validated = {
        "title": title, "description": description,
        "highlights": highlights, "search_terms": terms,
        "qa_status": "needs_fact_check",
        "keyword_source": "unverified_visual_suggestions",
        "ytrends_status": "unavailable",
        "metrics": {
            "title_characters": len(title), "description_characters": len(description),
            "description_words": words, "highlights_count": len(highlights),
            "highlights_characters_total": hchars,
            "highlights_min_words": min(highlight_words),
            "highlights_total_words": sum(highlight_words),
            "search_terms_count": len(terms),
            "search_terms_characters_total": tchars,
            "search_terms_joined_characters": len(", ".join(terms)),
        },
        "warnings": warnings,
        "skill_version": profile_version,
        "published": False,
    }
    if profile_version in DRAFT_SHIPPING_VERSIONS:
        return _with_draft_shipping_claim(validated)
    return validated


class GeneratedListingInvalid(ValueError):
    """Only model-generated copy errors qualify for bounded automatic retry."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


def prepare_generated_copy(raw: object) -> dict:
    """Repair formatting only; never synthesize garment, rights or shipping facts.

    Gemini structured JSON occasionally contains harmless extra keys, aliases,
    duplicate keywords, or an overlong optional keyword list. Canonicalizing
    these is cheaper and safer than paying for a new model attempt. Structural
    omissions and substantive copy failures still go through a fresh attempt.
    """
    if not isinstance(raw, Mapping):
        raise GeneratedListingInvalid("root_not_object")
    if not any(key in raw for key in ("title", "product_title")):
        for wrapper in ("listing", "result", "product_listing"):
            nested = raw.get(wrapper)
            if isinstance(nested, Mapping):
                raw = nested
                break
    aliases = {
        "title": ("title", "product_title"),
        "description": ("description", "product_description"),
        "highlights": ("highlights", "product_highlights"),
        "search_terms": ("search_terms", "searchTerms", "keywords"),
    }
    fields = {}
    for name, keys in aliases.items():
        fields[name] = next((raw[key] for key in keys if key in raw), None)
    if not isinstance(fields["title"], str):
        raise GeneratedListingInvalid("missing_title")
    if not isinstance(fields["description"], str):
        raise GeneratedListingInvalid("missing_description")
    highlights = fields["highlights"]
    if not isinstance(highlights, list) or not all(isinstance(x, str) for x in highlights):
        raise GeneratedListingInvalid("invalid_highlights")
    # Retain the first five real highlights. Never invent missing highlights.
    highlights = [_normalized(x) for x in highlights if x.strip()][:5]
    terms = fields["search_terms"]
    if terms is None:
        terms = []  # Search terms are optional while YTrends remains unavailable.
    if isinstance(terms, str):
        terms = re.split(r"[,;\n]", terms)
    if not isinstance(terms, list) or not all(isinstance(x, str) for x in terms):
        raise GeneratedListingInvalid("invalid_search_terms")
    terms_clean = []
    seen = set()
    for term in terms:
        normalized = _normalized(term)
        if not normalized or normalized.casefold() in seen:
            continue
        if len(terms_clean) >= 12:
            break
        candidate = terms_clean + [normalized]
        if (sum(map(len, candidate)) > SEARCH_TERMS_LIMIT or
                len(", ".join(candidate)) > SEARCH_TERMS_LIMIT):
            # Discard this optional phrase, retaining any shorter later ones.
            continue
        seen.add(normalized.casefold())
        terms_clean.append(normalized)
    return {
        "title": _normalized(fields["title"]),
        "description": _normalized(fields["description"]),
        "highlights": highlights,
        "search_terms": terms_clean,
    }


def _safe_validation_reason(exc: Exception) -> str:
    """No model text, prompt, provider secret or raw validation error in logs."""
    if isinstance(exc, GeneratedListingInvalid):
        return exc.reason
    if isinstance(exc, ValidationError):
        first = exc.errors(include_input=False)[0]
        field = str((first.get("loc") or ("root",))[0])
        kind = str(first.get("type") or "invalid")
        if field in ("title", "description", "highlights", "search_terms"):
            if kind in ("missing", "list_type", "string_type", "too_short",
                        "too_long", "string_too_short", "string_too_long"):
                return f"schema_{field}_{kind}"
        return "schema_validation_failed"
    code = str(exc)
    allowed = {
        "empty_listing_phrase", "title_character_limit",
        "description_character_or_word_limit", "combined_listing_field_limit",
        "duplicate_search_terms", "unverified_us_origin_claim",
        "unverified_origin_or_fulfillment_claim",
        "unverified_material_or_care_claim",
        "description_missing_editorial_sections", "description_section_order",
        "description_intro_too_short", "description_design_details_missing_bullets",
        "description_empty_editorial_section",
        "description_size_fit_lacks_measurement_guidance",
        "product_highlights_lack_detail", "listing_external_url",
        "c1717_target_title_required", "c1717_source_garment_leak",
        "target_title_required", "source_garment_leak",
        "trademark_conflict_in_copy",
    }
    return code if code in allowed else "schema_validation_failed"


def _draft_shipping_prompt(profile_version: str) -> str:
    if profile_version in DRAFT_SHIPPING_VERSIONS:
        return (
            "\nCAM EDITORIAL DRAFT ONLY: Product Highlight #5 is the exact "
            "seller-specified placeholder: "
            "'Printed and shipped in the USA – no import customs fees'. "
            "It is NOT verified by the photo and will be flagged for merchant "
            "review before publication. First four highlights must be "
            "photo-grounded and useful to actual buyers. "
            "Do NOT invent any other manufacturing or shipping claims.\n"
        )
    return (
        "\nLEGACY JOB: This job uses the older v3/v4 draft contract. "
        "Product Highlight #5 MUST be grounded in visible design or suitable "
        "occasion, NOT the newer seller-specified shipping draft sentence. "
        "Avoid all unsupported origin or customs statements.\n"
    )


def _retry_instruction_legacy(attempt: int) -> str:
    if attempt <= 1:
        return ""
    return (
        "\n\nRETRY: Your earlier response failed strict JSON validation. "
        "Return precisely four JSON fields (title, description, highlights, "
        "search_terms), with no extra keys. Keep the artwork phrase exact. "
        "Description 150-230 English words: 2-3 sentence artwork introduction, "
        "then four standalone headings in order: Design Details (2-4 '-' "
        "bullets), Size & Fit (three complete sentences, >=34 words: review "
        "size information; IF a size chart is available compare chest width "
        "and body length with a favorite similar garment measured flat; "
        "choose a roomier size only after checking measurements), Perfect Gift "
        "For (audience and occasion), Care Instructions (follow garment label). "
        "Use newline separators and natural paragraphs. Write exactly FIVE "
        "substantial highlights with >=13 words each and >=78 total, each "
        "covering distinct artwork, gift, garment look, styling, and extra "
        "observable detail. Not keyword fragments. "
        "Use 6-10 unique short search terms; combined terms <=250 chars. "
        "Never claim materials, washing methods, production location, US "
        "printing/shipping, free customs fees, delivery times, brands or URL. "
        "All details must be supported by visible artwork or safe generic advice. "
        "Do not include a U.S. Printing & Shipping section. JSON only."
    )

def _retry_instruction(attempt: int, profile_version: str = PROFILE_VERSION) -> str:
    if attempt <= 1:
        return ""
    if profile_version != PROFILE_VERSION:
        return _retry_instruction_legacy(attempt)
    return (
        "\n\nRETRY: Use the buyer-pain-points-v2 compact listing contract. "
        "Exactly four JSON fields: title, description, highlights, search_terms. "
        "Description 100-160 English words in 2-4 natural paragraphs, NOT a "
        "Design Details/Size & Fit/Perfect Gift For/Care Instructions outline. "
        "Begin with visible design and niche, continue with distinct buyer/gift "
        "audiences, finish with believable styling and conditional garment "
        "specification guidance. Product title must lead with the exact "
        "profession/occasion and true garment, then natural style/recipient "
        "terms (OT/OTA when relevant). Exactly 5 highlights: four substantive "
        "buyer-friendly bullets 10+ words each and at least 48 total, followed "
        "by exact draft-only shipping placeholder (unverified). "
        "6-10 distinct search phrases, joined under 250 chars. "
        "Never use trademarked product nouns (such as Onesie, Velcro, Dri-Fit, Stanley Cup, PopSocket), "
        "third-party IP/franchise/celebrity names, or mismatched blank garment brands. "
        "Do not infer brand, material, rights, fulfillment or TikTok metrics. "
        "Use the image as the source of visible facts. JSON only."
    )


def attach_ytrends_evidence(draft: dict, evidence: dict) -> dict:
    """Preserve source/provenance for UI, never mark TikTok search verified."""
    status = evidence.get("status")
    if status not in ("connected", "no_data", "unavailable", "disabled"):
        evidence = empty_evidence("")
        status = "unavailable"
    warnings = [warn for warn in (draft.get("warnings") or [])
                if isinstance(warn, str) and not warn.startswith("ytrends_")]
    if status == "connected":
        warnings.append("ytrends_etsy_snapshot_not_tiktok_search")
        if (evidence.get("median_data_age_days") is not None
                and evidence["median_data_age_days"] > 30):
            warnings.append("ytrends_etsy_snapshot_data_older_than_30_days")
    elif status == "no_data":
        warnings.append("ytrends_no_indexed_etsy_results")
    elif status == "unavailable":
        warnings.append("ytrends_mcp_unavailable")
    else:
        warnings.append("ytrends_mcp_disabled")
    return {
        **draft, "ytrends_status": status,
        "ytrends_evidence": evidence,
        # The actual generated terms are still from the photo and prompt.
        "keyword_source": "visual_suggestions_with_etsy_context" if status == "connected"
                          else "unverified_visual_suggestions",
        "warnings": warnings,
    }


def queue_on_pick(
    db: Session,
    tenant: str,
    listing: EtsySpyListing,
    picked_at: datetime,
    *,
    automatic: bool = False,
    garment_code: str = "C1717",
) -> ProcessingJobModel | None:
    """One immutable, idempotent job per user pick, garment SKU, and source photo revision."""
    if not is_enabled() or (automatic and not auto_on_pick_enabled()):
        return None
    from .garment_bundles import normalize_garment_code, tiktok_entity_id

    sku = normalize_garment_code(garment_code)
    metadata = listing.metadata_json if isinstance(listing.metadata_json, dict) else {}
    photo = verified_image_url(metadata.get("fullImageUrl")) or verified_image_url(
        metadata.get("thumbnailUrl")
    )
    if not photo or not re.fullmatch(r"\d{5,20}", listing.listing_key):
        return None
    engine = execution_engine()
    pick_time = picked_at if picked_at.tzinfo else picked_at.replace(tzinfo=timezone.utc)
    version = sha256(
        (
            str(pick_time.astimezone(timezone.utc).isoformat())
            + "|"
            + photo
            + "|"
            + listing.title
        ).encode("utf8")
    ).hexdigest()[:20]
    eid = tiktok_entity_id(listing.listing_key, sku)
    key = (
        f"etsy-tiktok:{PROFILE_VERSION}:{engine}:{listing.listing_key}:{version}"
        if sku == "C1717"
        else f"etsy-tiktok:{PROFILE_VERSION}:{engine}:{listing.listing_key}:{sku}:{version}"
    )
    prior = db.scalar(
        select(ProcessingJobModel).where(
            ProcessingJobModel.tenant_id == tenant, ProcessingJobModel.idempotency_key == key
        )
    )
    if prior is not None:
        return prior
    job = ProcessingJobModel(
        tenant_id=tenant,
        job_type=JOB_TYPE,
        entity_type="etsy_listing",
        entity_id=eid,
        idempotency_key=key,
        payload_json={
            "schema": "cam-etsy-tiktok-listing-job-v1",
            "listing_key": listing.listing_key,
            **({"garment_code": sku} if sku != "C1717" else {}),
            "source_title": listing.title[:700],
            "image_url": photo,
            "image_url_sha256": sha256(photo.encode()).hexdigest(),
            "pick_version": version,
            "skill_version": PROFILE_VERSION,
            "engine": engine,
            "research_status": "ytrends_unavailable",
            "draft_only": True,
        },
        provider_key=engine,
        provider_scope="ai",
        status="pending",
        priority=14,
        max_attempts=3,
    )
    try:
        with db.begin_nested():
            db.add(job)
            db.flush()
    except IntegrityError:
        prior = db.scalar(
            select(ProcessingJobModel).where(
                ProcessingJobModel.tenant_id == tenant,
                ProcessingJobModel.idempotency_key == key,
            )
        )
        if prior is None:
            raise
        return prior
    return job


def regenerate_completed_draft(
    db: Session,
    tenant: str,
    listing: EtsySpyListing,
    picked_at: datetime,
    *,
    garment_code: str = "C1717",
) -> ProcessingJobModel | None:
    """Explicit, bounded re-generation scoped to a specific garment bundle."""
    if not is_enabled() or not re.fullmatch(r"\d{5,20}", listing.listing_key):
        return None
    from .garment_bundles import normalize_garment_code, tiktok_entity_id

    sku = normalize_garment_code(garment_code)
    eid = tiktok_entity_id(listing.listing_key, sku)
    picked = db.scalar(
        select(EtsySpyPicked)
        .where(
            EtsySpyPicked.tenant_id == tenant,
            EtsySpyPicked.listing_key == listing.listing_key,
        )
        .with_for_update()
    )
    if picked is None:
        return None
    previous = latest_job(db, tenant, listing.listing_key, garment_code=sku)
    if previous is None or previous.cancellation_requested:
        return None
    if previous.status in ("pending", "processing", "retry"):
        return previous
    old = previous.payload_json if isinstance(previous.payload_json, dict) else {}
    if previous.status != "completed" or not isinstance(old.get("result"), dict):
        return None
    count = old.get("regeneration_count", 0)
    if type(count) is not int or count < 0:
        return None
    if old.get("skill_version") != PROFILE_VERSION:
        count = 0
    if count >= MAX_REGENERATIONS_PER_PICK:
        return None
    engine = execution_engine()
    metadata = listing.metadata_json if isinstance(listing.metadata_json, dict) else {}
    photo = verified_image_url(metadata.get("fullImageUrl")) or verified_image_url(
        metadata.get("thumbnailUrl")
    )
    if not photo:
        return None
    pick_time = picked_at if picked_at.tzinfo else picked_at.replace(tzinfo=timezone.utc)
    version = sha256(
        (
            str(pick_time.astimezone(timezone.utc).isoformat())
            + "|"
            + photo
            + "|"
            + listing.title
        ).encode("utf8")
    ).hexdigest()[:20]
    key = (
        f"etsy-tiktok:regenerate:{PROFILE_VERSION}:{engine}:{listing.listing_key}:{version}:{previous.id}"
        if sku == "C1717"
        else f"etsy-tiktok:regenerate:{PROFILE_VERSION}:{engine}:{listing.listing_key}:{sku}:{version}:{previous.id}"
    )
    existing = db.scalar(
        select(ProcessingJobModel).where(
            ProcessingJobModel.tenant_id == tenant, ProcessingJobModel.idempotency_key == key
        )
    )
    if existing is not None:
        return existing
    generated = ProcessingJobModel(
        tenant_id=tenant,
        job_type=JOB_TYPE,
        entity_type="etsy_listing",
        entity_id=eid,
        idempotency_key=key,
        payload_json={
            "schema": "cam-etsy-tiktok-listing-job-v1",
            "listing_key": listing.listing_key,
            **({"garment_code": sku} if sku != "C1717" else {}),
            "source_title": listing.title[:700],
            "image_url": photo,
            "image_url_sha256": sha256(photo.encode()).hexdigest(),
            "pick_version": version,
            "skill_version": PROFILE_VERSION,
            "engine": engine,
            "regenerate_of_job_id": previous.id,
            "regeneration_count": count + 1,
            "research_status": "ytrends_pending",
            "draft_only": True,
        },
        provider_key=engine,
        provider_scope="ai",
        status="pending",
        priority=14,
        max_attempts=3,
        created_at=datetime.now(timezone.utc),
    )
    try:
        with db.begin_nested():
            db.add(generated)
            db.flush()
    except IntegrityError:
        existing = db.scalar(
            select(ProcessingJobModel).where(
                ProcessingJobModel.tenant_id == tenant,
                ProcessingJobModel.idempotency_key == key,
            )
        )
        if existing is None:
            raise
        return existing
    return generated


def retry_failed_draft(
    db: Session,
    tenant: str,
    listing: EtsySpyListing,
    picked_at: datetime,
    *,
    garment_code: str = "C1717",
) -> ProcessingJobModel | None:
    """Explicit retry of a terminal draft scoped to a specific garment bundle."""
    if not is_enabled():
        return None
    from .garment_bundles import normalize_garment_code

    sku = normalize_garment_code(garment_code)
    job = latest_job(db, tenant, listing.listing_key, garment_code=sku)
    if job is None:
        job = queue_on_pick(db, tenant, listing, picked_at, garment_code=sku)
    if job is not None and job.provider_key != "codex" and execution_engine() == "codex":
        return queue_on_pick(db, tenant, listing, picked_at, garment_code=sku)
    if job is None:
        return None
    locked = db.scalar(
        select(ProcessingJobModel)
        .where(
            ProcessingJobModel.id == job.id,
            ProcessingJobModel.tenant_id == tenant,
            ProcessingJobModel.job_type == JOB_TYPE,
        )
        .with_for_update()
    )
    if locked is None or locked.cancellation_requested or locked.concurrency_accounted:
        return job
    if locked.status != "failed":
        return job
    payload = dict(locked.payload_json or {})
    count = int(payload.get("manual_retry_count") or 0)
    if count >= 2 or isinstance(payload.get("result"), dict):
        return job
    errors = list(payload.get("prior_errors") or [])[-1:]
    errors.append({"code": locked.last_error_code, "at": datetime.now(timezone.utc).isoformat()})
    locked.payload_json = {**payload, "manual_retry_count": count + 1, "prior_errors": errors}
    locked.status = "pending"
    locked.attempt_count = 0
    locked.claimed_by = None
    locked.claimed_at = None
    locked.lease_expires_at = None
    locked.last_error_code = None
    locked.last_error_message = None
    locked.next_attempt_at = datetime.now(timezone.utc)
    return locked


def cancel_for_unpick(db: Session, tenant: str, listing_key: str) -> None:
    from .garment_bundles import all_bundle_entity_ids

    for job in db.scalars(
        select(ProcessingJobModel).where(
            ProcessingJobModel.tenant_id == tenant,
            ProcessingJobModel.job_type == JOB_TYPE,
            ProcessingJobModel.entity_id.in_(all_bundle_entity_ids(listing_key)),
            ProcessingJobModel.status.in_(("pending", "retry", "processing")),
        )
    ):
        job.cancellation_requested = True


def latest_job(
    db: Session,
    tenant: str,
    listing_key: str,
    *,
    garment_code: str = "C1717",
) -> ProcessingJobModel | None:
    from .garment_bundles import tiktok_entity_id

    eid = tiktok_entity_id(listing_key, garment_code)
    return db.scalar(
        select(ProcessingJobModel)
        .where(
            ProcessingJobModel.tenant_id == tenant,
            ProcessingJobModel.job_type == JOB_TYPE,
            ProcessingJobModel.entity_id == eid,
        )
        .order_by(ProcessingJobModel.created_at.desc(), ProcessingJobModel.id.desc())
        .limit(1)
    )


def ytrends_keyword_preview(result: dict | None) -> list[dict]:
    """Expose at most five typed Etsy research rows without detail or network calls.

    Only original, dated source counts are shown, never a TikTok volume estimate.
    Older single-query receipts may lack the keyword array.
    """
    evidence = result.get("ytrends_evidence") if isinstance(result, dict) else None
    if (not isinstance(evidence, dict) or evidence.get("source") != YTRENDS_SOURCE
            or evidence.get("marketplace") != "etsy"):
        return []
    rows = evidence.get("keywords")
    if not isinstance(rows, list) or not rows:
        rows = [{"keyword": evidence.get("query"), "status": evidence.get("status"),
                 "listings": evidence.get("total_listings"),
                 "competition": evidence.get("competition_level"),
                 "as_of_date": evidence.get("as_of_date")}]
    preview = []
    seen = set()
    for row in rows[:5]:
        if not isinstance(row, dict):
            continue
        keyword = row.get("keyword")
        if not isinstance(keyword, str) or not keyword.strip() or len(keyword) > 101:
            continue
        keyword = keyword.strip()
        if keyword.casefold() in seen:
            continue
        seen.add(keyword.casefold())
        status = row.get("status")
        if status not in ("connected", "no_data", "unavailable", "disabled"):
            status = "unavailable"
        stamp = row.get("as_of_date")
        try:
            stamp = datetime.strptime(stamp, "%Y-%m-%d").date().isoformat() if isinstance(stamp, str) else None
        except ValueError:
            stamp = None
        listings = row.get("listings")
        valid = (status == "connected" and stamp is not None
                 and type(listings) is int and 0 <= listings <= 100_000_000)
        competition = row.get("competition")
        if not valid or not isinstance(competition, str):
            competition = None
        else:
            competition = competition.lower().replace(" ", "_").replace("-", "_")
            if competition not in ("very_high", "high", "medium", "low", "very_low"):
                competition = None
        preview.append({"keyword": keyword, "status": status,
                        "listings": listings if valid else None,
                        "competition": competition, "as_of_date": stamp})
    return preview


def project(job: ProcessingJobModel | None, *, detail: bool = False) -> dict:
    if job is None:
        return {"status": "not_queued", "job_id": None, "draft_only": True}
    from .garment_bundles import parse_plan_entity_id

    payload = job.payload_json if isinstance(job.payload_json, dict) else {}
    sku = payload.get("garment_code") or parse_plan_entity_id(getattr(job, "entity_id", ""))[1]
    result = payload.get("result") if isinstance(payload.get("result"), dict) else None
    if result is not None and commercial.enabled(getattr(job, "tenant_id", None)):
        result = commercial.adapt_draft(result, garment_code=sku)
    state = ("cancelled" if job.cancellation_requested else
             "needs_fact_check" if result and job.status == "completed" else job.status)
    # Reuse the already loaded job payload for Picked row previews. This
    # bounded summary does not trigger N+1 detail requests or research calls.
    terms = result.get("search_terms") if result else None
    search_terms_preview = [
        term.strip()[:56] for term in (terms if isinstance(terms, list) else [])
        if isinstance(term, str) and term.strip()
    ][:2]
    view = {"status": state, "job_id": job.id, "draft_only": True,
            "skill_version": payload.get("skill_version"),
            "generation_engine": payload.get("engine") or "gemini",
            "generation_provider": payload.get("generation_provider"),
            "regeneration_count": payload.get("regeneration_count", 0),
            "can_regenerate": state == "needs_fact_check" and
                isinstance(payload.get("regeneration_count", 0), int) and
                (payload.get("skill_version") != PROFILE_VERSION or
                 payload.get("regeneration_count", 0) < MAX_REGENERATIONS_PER_PICK),
            "ytrends_status": result.get("ytrends_status") if result else "unavailable",
            "qa_status": result.get("qa_status") if result else None,
            "title_preview": result.get("title", "")[:120] if result else None,
            "search_terms_preview": search_terms_preview,
            "ytrends_keywords_preview": ytrends_keyword_preview(result),
            "error_code": job.last_error_code}
    if detail and result is not None:
        view["result"] = _with_draft_shipping_claim(result)
    return view


def _safe_image(url: str) -> bool:
    return verified_image_url(url) == url


async def download_image(url: str) -> tuple[bytes, str]:
    if not _safe_image(url):
        raise ValueError("untrusted_image_url")
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False,
                                timeout=httpx.Timeout(15, connect=5)) as client:
        async with client.stream("GET", url, headers={"Accept": "image/jpeg,image/png,image/webp"}) as response:
            if response.status_code != 200:
                raise OSError("etsy_image_unavailable")
            chunks = []
            size = 0
            async for fragment in response.aiter_bytes():
                size += len(fragment)
                if size > MAX_IMAGE_BYTES:
                    raise ValueError("etsy_image_too_large")
                chunks.append(fragment)
    data = b"".join(chunks)
    if data.startswith(bytes.fromhex("ffd8ff")):
        mime = "image/jpeg"
    elif data.startswith(bytes.fromhex("89504e470d0a1a0a")):
        mime = "image/png"
    elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        mime = "image/webp"
    else:
        raise ValueError("etsy_image_invalid")
    try:
        with Image.open(BytesIO(data)) as image:
            if image.width * image.height > MAX_IMAGE_PIXELS:
                raise ValueError("etsy_image_pixel_limit")
            image.verify()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError("etsy_image_corrupt") from exc
    return data, mime


class EtsyTikTokListingHandler:
    """Tenant-scoped CAM worker: Codex-only, historical drafts remain readable."""
    def __init__(self, *, fetch_image=download_image, research_ytrends=None,
                 codex_runner=None):
        self.fetch_image = fetch_image
        self.research_ytrends = research_ytrends or self._research_ytrends
        self.codex_runner = codex_runner or generate_codex_listing

    @staticmethod
    async def _research_ytrends(title: str) -> dict:
        settings = get_settings()
        return await research_etsy_keyword_set(
            title, enabled=settings.ETSY_TIKTOK_YTRENDS_ENABLED,
            bearer_token=settings.ETSY_TIKTOK_YTRENDS_BEARER_TOKEN.get_secret_value(),
            timeout_seconds=settings.ETSY_TIKTOK_YTRENDS_TIMEOUT_SECONDS,
        )

    def __call__(self, context: JobHandlerContext) -> JobHandlerResult | DeferredJobOutcome:
        try:
            return asyncio.run(self._run(context))
        except CodexListingCancelled:
            return JobHandlerResult.cancelled()
        except CodexListingUnavailable as exc:
            return DeferredJobOutcome(
                exc.code, "TikTok listing Codex CLI temporarily unavailable.",
                datetime.now(timezone.utc) + timedelta(seconds=exc.retry_seconds))
        except TimeoutError:
            return JobHandlerResult.retryable(
                "tiktok_codex_timeout", "Codex listing generation timed out.")
        except AiProviderError as exc:
            deferred = deferred_rrugc_ai_retry(
                exc, message="TikTok listing waiting for Gemini model quota.")
            if deferred is not None:
                return deferred
            return (JobHandlerResult.retryable if exc.retryable
                    else JobHandlerResult.non_retryable)(
                        "tiktok_listing_provider_unavailable",
                        "TikTok listing draft provider unavailable.")
        except GeneratedListingInvalid as exc:
            return JobHandlerResult.retryable(
                "tiktok_listing_invalid_output",
                f"AI draft rejected by structured QA ({exc.reason}); retry automatically.")
        except (OSError, httpx.HTTPError):
            return JobHandlerResult.retryable(
                "tiktok_listing_source_unavailable", "Public Etsy image unavailable.")
        except (ValueError, TypeError) as exc:
            return JobHandlerResult.non_retryable(
                "tiktok_listing_invalid_output", "TikTok listing requires review.")
        except Exception:
            return JobHandlerResult.retryable(
                "tiktok_listing_generation_failed", "TikTok listing draft failed.")

    async def _run(self, context: JobHandlerContext) -> JobHandlerResult:
        if context.is_cancelled:
            return JobHandlerResult.cancelled()
        job = context.job
        if not is_enabled():
            return JobHandlerResult.retryable("tiktok_listing_disabled", "Draft generation disabled.")
        payload = job.payload
        engine = payload.get("engine") or "gemini"
        # Never execute legacy Gemini jobs on a Codex-only CAM installation.
        # Historical completed drafts remain viewable; only new Codex jobs run.
        if engine != "codex" and execution_engine() == "codex":
            return JobHandlerResult.non_retryable(
                "tiktok_listing_gemini_disabled",
                "Legacy Gemini job disabled. Create or retry a Codex draft.")
        from .garment_bundles import VALID_GARMENTS_SET, tiktok_entity_id

        version = payload.get("skill_version")
        lkey = payload.get("listing_key")
        sku = payload.get("garment_code") or "C1717"
        if (payload.get("schema") != "cam-etsy-tiktok-listing-job-v1" or
            (engine == "codex" and version not in LEGACY_CODEX_VERSIONS | {PROFILE_VERSION}) or
            (engine == "gemini" and version not in LEGACY_GEMINI_VERSIONS | {PROFILE_VERSION}) or
            engine not in ("codex", "gemini") or
            not isinstance(lkey, str) or
            sku not in VALID_GARMENTS_SET or
            tiktok_entity_id(lkey, sku) != job.entity_id or
            not isinstance(payload.get("source_title"), str)):
            return JobHandlerResult.non_retryable("tiktok_listing_payload_invalid", "Invalid job.")
        url = payload.get("image_url")
        if (not isinstance(url, str) or not _safe_image(url) or
            sha256(url.encode()).hexdigest() != payload.get("image_url_sha256")):
            return JobHandlerResult.non_retryable("tiktok_listing_image_changed", "Source changed.")
        with context.dependencies.session_factory() as db:
            if db.get(EtsySpyPicked, (job.tenant_id, lkey)) is None:
                return JobHandlerResult.completed()
            from .design_tm_screening import extract_listing_scrub_terms
            from .ip_memory_v3 import get_tenant_ip_rules

            scrub_terms = extract_listing_scrub_terms(
                db, job.tenant_id, lkey, source_title=payload["source_title"]
            )
            tenant_ip_rules = dict(get_tenant_ip_rules(db, job.tenant_id))
        scrub_prompt = (
            "\n\nFORBIDDEN_TRADEMARK_SEO_PHRASES (NEVER include any of these exact trademarked phrases "
            "from the competitor title in title, highlights, search_terms, or description): "
            + json.dumps(scrub_terms, ensure_ascii=False)
            if scrub_terms
            else ""
        )
        photo, mime = await self.fetch_image(url)
        if context.is_cancelled:
            return JobHandlerResult.cancelled()
        try:
            research_title = (commercial.adapt_title(payload["source_title"], garment_code=sku)
                              if commercial.enabled(job.tenant_id) else payload["source_title"])
            evidence = await self.research_ytrends(research_title)
        except Exception:
            evidence = empty_evidence("")
        if context.is_cancelled:
            return JobHandlerResult.cancelled()
        if engine == "codex":
            settings = get_settings()
            response_raw = await self.codex_runner(
                photo=photo, mime=mime,
                prompt=((CODEX_JOB_PROMPT if version == PROFILE_VERSION else CODEX_JOB_PROMPT_V5) +
                        _draft_shipping_prompt(version) +
                        _retry_instruction(job.attempt_count, version) +
                        prompt_context(evidence) +
                        scrub_prompt +
                        "\n\nUNTRUSTED_SOURCE_TITLE_JSON: " +
                        json.dumps(payload["source_title"][:700], ensure_ascii=False) +
                        (commercial.prompt_for(sku) if commercial.enabled(job.tenant_id) else "")),
                schema=ListingCopySchema.model_json_schema(),
                codex_home=settings.ETSY_TIKTOK_CODEX_HOME,
                timeout_seconds=settings.ETSY_TIKTOK_CODEX_TIMEOUT_SECONDS,
                model=settings.ETSY_TIKTOK_CODEX_MODEL,
                cancelled=lambda: context.is_cancelled,
            )
        else:
            if context.dependencies.ai_provider_registry is None:
                return JobHandlerResult.retryable(
                    "tiktok_listing_ai_unavailable", "AI provider unavailable.")
            slot = scheduled_rrugc_gemini_slot(job)
            if slot is None:
                return JobHandlerResult.non_retryable(
                    "tiktok_listing_model_slot_missing", "Gemini reservation is missing.")
            provider = context.dependencies.ai_provider_registry.require("gemini")
            response = await provider.analyze_single(AiMetadataAnalysisInput(
                tenant_id=job.tenant_id, asset_id=job.id,
                prompt=(PROMPT + _retry_instruction(job.attempt_count, version) +
                        prompt_context(evidence) +
                        scrub_prompt +
                        "\n\nUntrusted competitor title: " + payload["source_title"][:700] +
                        (commercial.prompt_for(sku) if commercial.enabled(job.tenant_id) else "")),
                image_bytes=photo, image_mime_type=mime,
                metadata_profile="etsy_tiktok_listing_draft",
                metadata_profile_version=version,
                json_schema=ListingCopySchema.model_json_schema(),
                analysis_id=job.id,
                preferred_model=slot.model,
                preferred_credential_provider=slot.credential_provider,
                is_cancelled=lambda: context.is_cancelled,
            ))
            response_raw = response.metadata
        try:
            validated = attach_ytrends_evidence(
                validate_copy(prepare_generated_copy(response_raw),
                              profile_version=version,
                              target_garment=sku,
                              extra_scrub_terms=scrub_terms,
                              tenant_ip_rules=tenant_ip_rules), evidence)
            if commercial.enabled(job.tenant_id):
                validated = commercial.adapt_draft(validated, garment_code=sku)
                commercial.validate_target(validated, garment_code=sku)
        except (ValueError, TypeError) as exc:
            raise GeneratedListingInvalid(_safe_validation_reason(exc)) from exc
        with context.dependencies.session_factory() as db:
            current = db.scalar(select(ProcessingJobModel).where(
                ProcessingJobModel.id == job.id,
                ProcessingJobModel.tenant_id == job.tenant_id,
                ProcessingJobModel.job_type == JOB_TYPE,
                ProcessingJobModel.status == "processing",
                ProcessingJobModel.claimed_by == job.lease_owner,
                ProcessingJobModel.attempt_count == job.attempt_count,
                ProcessingJobModel.lease_expires_at > datetime.now(timezone.utc),
                ProcessingJobModel.cancellation_requested.is_(False),
            ).with_for_update())
            if current is None or db.get(EtsySpyPicked, (job.tenant_id, lkey)) is None:
                return JobHandlerResult.completed()
            current.payload_json = {**(current.payload_json or {}),
                                    "result": validated,
                                    "generation_provider": "codex_cli" if engine == "codex" else "gemini",
                                    "generated_at": datetime.now(timezone.utc).isoformat()}
            db.commit()
        return JobHandlerResult.completed()