"""Tenant-scoped C1717 commercial copy; source Etsy evidence is immutable.

The operator sells C1717 T-shirts, regardless of the competitor garment.
The conversion is a draft adaptation, never new verified search evidence or
a claim that the source photograph depicts the target blank.
"""
from __future__ import annotations

import re

TENANT = "creative-assets-prod"
POLICY = "CAM_C1717_COMMERCIAL_COPY_V1"
GARMENT = "Comfort Colors C1717 T-shirt"

PROMPT = (
    "\n\nCAM TARGET PRODUCT OVERRIDE (takes precedence over the skill and source): "
    "The only commercial product is a Comfort Colors C1717 short-sleeve T-shirt. "
    "The Etsy image and title are ARTWORK and niche reference only, NOT garment "
    "specifications. Never market a sweatshirt, sweater, hoodie, crewneck sweatshirt, "
    "pullover, jacket, cardigan, tank top or long-sleeve shirt. Title must contain "
    "T-shirt. Description and highlights must describe the design on the TARGET T-shirt, "
    "not the photographed competitor garment, its color, material, hood, cuffs, pocket, "
    "fit or construction. Search phrases must target T-shirt buyers; category-free art, "
    "audience and gift phrases are allowed. Preserve exact printed artwork lettering "
    "as quotations even if it mentions a garment. Do not infer printing/embroidery "
    "method, material, fulfillment, rights or TikTok metrics. Keep original photo "
    "facts limited to artwork. Keep the existing draft-only schema and QA requirements.\n"
)

# Match longest compound terms first; don't mistake 'crew neckline' for a garment.
CATEGORY = re.compile(
    r"\b(?:(?:(?:zip[- ]?up|hooded|long[- ]sleeved?|crew[- ]?neck)\s+)?"
    r"(?:sweat[- ]?shirts?|sweaters?|hoodies?|hoodys?|pullovers?|cardigans?|"
    r"jackets?|tank[- ]tops?|vests?|crop[- ]tops?|long[- ]sleeved?\s+(?:shirts?|tees?|tops?))"
    r"|crew[- ]?necks?(?!\s+neckline)|t[- ]?shirts?|tee[- ]shirts?|tees?(?!\s+time\b)|shirts?)\b", re.I
)
INCOMPATIBLE = re.compile(
    r"\b(?:sweat[- ]?shirts?|sweaters?|hoodies?|hoodys?|hooded|pullovers?|"
    r"cardigans?|jackets?|tank[- ]tops?|vests?|crop[- ]tops?|"
    r"crew[- ]?necks?|long[- ]sleeved?|long\s+sleeves|zip[- ]?up)\b", re.I
)
# Explicit descriptions of the competitor's construction are not product facts.
SOURCE_FEATURE = re.compile(
    r"\b(?:drawstrings?|kangaroo\s+pockets?|hoods?|ribbed\s+(?:cuffs?|hems?|waistbands?)|"
    r"cuff\s+bands?|cuffs?|fleece(?:[- ]lined)?|zippers?|zip[- ]front|"
    r"knit(?:ted)?\s+(?:fabric|construction)|(?:hood|pocket)\s+details?)\b", re.I
)
QUOTE = re.compile(r'“[^”\n]+”|"[^"\n]+"|‘[^’\n]+’|(?<!\w)\'[^\'\n]+\'(?!\w)')
TARGET = re.compile(r"\bT-shirt(?:s)?\b", re.I)
DUP_CATEGORY = re.compile(r"\b(T-shirts?)\s+(?:T-shirts?)\b", re.I)
# Only adjacent garment color adjectives, never ink/design colors.
BASE_COLOR = re.compile(
    r"\b(?:heather(?:ed)?\s+)?(?:(?:light|dark|soft|muted|pale|deep|washed|dusty)\s+)?"
    r"(?:blue\s+jean|true\s+navy|blue\s+spruce|chalky\s+mint|"
    r"black|white|ivory|cream|beige|gray|grey|navy|blue|green|red|pink|"
    r"purple|lavender|yellow|brown|tan|orange|burgundy|maroon|charcoal|"
    r"oatmeal|sage|teal)(?:[- ]colou?red)?\s+(?=T-shirts?\b)", re.I
)
FEATURE_PHRASE = (
    r"(?:a\s+|an\s+|the\s+)?(?:visible\s+|ribbed\s+)?"
    r"(?:cuff bands?|cuffs?|drawstrings?|kangaroo pockets?|hoods?|zippers?|"
    r"fleece(?: lining)?|ribbed hems?|ribbed waistbands?)"
)
NEUTRAL_PRODUCT = (
    "This design is intended for a Comfort Colors C1717 T-shirt; "
    "check the selected color and size information for the exact product."
)

def enabled(tenant: str | None) -> bool:
    return tenant == TENANT

def _replace_categories(text: str) -> str:
    def replacement(match):
        value = match.group(0)
        return "T-shirts" if value.lower().endswith(("shirts", "tees", "sweaters",
            "hoodies", "hoodys", "pullovers", "cardigans", "jackets", "tops", "vests", "necks")) else "T-shirt"
    # Neckline is a construction term, not a second garment type.
    value = re.sub(r"\bcrew[- ]?neck\s+neckline\b|\bcrew\s+neckline\b", "neckline", text, flags=re.I)
    value = CATEGORY.sub(replacement, value)
    value = re.sub(r"\b(?:long[- ]sleeved?|long\s+sleeves)\b",
                   lambda m: "short sleeves" if m.group(0).lower().endswith("sleeves") else "short-sleeve", value, flags=re.I)
    value = re.sub(r"\b(?:hooded|zip[- ]?up)\s+(?:style|silhouette|look)\b",
                   "casual T-shirt style", value, flags=re.I)
    value = re.sub(r"\b(?:hooded|zip[- ]?up)\b\s*", "", value, flags=re.I)
    value = DUP_CATEGORY.sub(r"\1", value)
    # A product photo may be a different blank/color; don't transfer the
    # adjacent source base-color adjective into target sales copy.
    value = BASE_COLOR.sub("", value)
    return re.sub(r"[ \t]{2,}", " ", value)

def _unquoted(text: str) -> str:
    return QUOTE.sub("", text)

def _preserve_quotes(text: str, fn) -> str:
    parts = []
    end = 0
    for m in QUOTE.finditer(text):
        parts.append(fn(text[end:m.start()]))
        parts.append(m.group())
        end = m.end()
    parts.append(fn(text[end:]))
    return "".join(parts)

def adapt_keyword(value: str, *, require_target: bool = False) -> str:
    if not isinstance(value, str) or not value.strip():
        return ""
    # Search phrases are adapted suggestions, not the original observed Etsy
    # query. They can safely be converted even when the phrase is quoted.
    text = _replace_categories(value)
    text = re.sub(r"\s+", " ", text).strip(" ,;-/")
    if require_target and text and not TARGET.search(text):
        text += " T-shirt"
    return text

def adapt_keywords(values, *, require_target=False, limit=None) -> list[str]:
    result = []
    seen = set()
    for raw in values if isinstance(values, list) else []:
        text = adapt_keyword(raw, require_target=require_target)
        if not text or text.casefold() in seen:
            continue
        if limit is not None and len(", ".join([*result, text])) > limit:
            continue
        seen.add(text.casefold())
        result.append(text)
    return result

def adapt_title(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        return ""
    # Preserve exact printed quotes. Remove redundant garment nouns from
    # subsequent comma-separated title clauses, without dropping the niche.
    text = _preserve_quotes(value, _replace_categories).strip()
    if not TARGET.search(_unquoted(text)):
        text += " T-shirt"
    parts = []
    seen = False
    for part in re.split(r",\s*", text):
        part = part.strip()
        if seen:
            part = _preserve_quotes(part, lambda x: TARGET.sub("", x))
        elif TARGET.search(_unquoted(part)):
            seen = True
        part = re.sub(r"[ \t]{2,}", " ", part).strip(" ,;-/")
        if part:
            parts.append(part)
    text = ", ".join(parts)
    if len(text) > 200:
        text = text[:192].rsplit(" ", 1)[0].rstrip(" ,;-/")
        if not TARGET.search(_unquoted(text)):
            text += " T-shirt"
    return text

def adapt_body(value: str) -> str:
    """Convert product-type copy without claiming the Etsy photo is C1717."""
    if not isinstance(value, str):
        return value
    quotes = []
    def protect(m):
        quotes.append(m.group())
        return "\ue000" + str(len(quotes)-1) + "\ue001"
    text = QUOTE.sub(protect, value)
    text = _replace_categories(text)
    # Keep the article when replacing a pictured/photographed source garment.
    text = re.sub(r"\b(?:pictured|photographed|shown)\s+"
                  r"(?=(?:[\w-]+\s+){0,4}T-shirts?\b)", "", text, flags=re.I)
    text = re.sub(r"\b(?:the\s+)?(?:reference|photo|image)\s+"
                  r"(?:shows|depicts|features)\s+(?:a|an|the)\s+"
                  r"(?:[\w-]+\s+){0,5}T-shirts?\s+(?:with|featuring)\b",
                  "The target T-shirt features", text, flags=re.I)
    text = re.sub(r"\b(with|has|have)\s+(?:a\s+)?(?:neckline,\s+)?"
                  r"short\s+sleeves(?:,\s*|\s+)and\s+",
                  lambda m: m.group(1)+" ", text, flags=re.I)
    # Remove source-only garment construction and retain the artwork clause.
    text = re.sub(r"\b(with|featuring|including)\s+" + FEATURE_PHRASE +
                  r"(?:\s*,\s*" + FEATURE_PHRASE + r")*\s*(?:,\s*)?and\s+",
                  lambda m: m.group(1)+" ", text, flags=re.I)
    text = re.sub(r"\b(?:with|featuring|including|complete with)\s+" + FEATURE_PHRASE +
                  r"(?:\s*(?:,|and)\s*" + FEATURE_PHRASE + r")*(?=\s*[.,;]|\s*$)",
                  "", text, flags=re.I)
    # A source sleeve print is not a promise of sleeve placement on C1717.
    text = re.sub(r"\bsleeve\s+(?=artwork|graphic|design|illustration|print)", "", text, flags=re.I)
    text = re.sub(r"[ \t]+([,.;])", r"\1", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    # Remaining explicitly incompatible construction language is not safe to
    # mechanically transfer. Replace that sentence with a neutral draft-only
    # product sentence, rather than corrupting grammar or inventing features.
    chunks = re.split(r"(?<=[.!?])([ \t]+)|((?:\r?\n)+)", text)
    for i, part in enumerate(chunks):
        if not part or part.isspace():
            continue
        if SOURCE_FEATURE.search(part) or INCOMPATIBLE.search(part):
            protected = re.findall(r"\ue000\d+\ue001", part)
            # If it includes exact artwork quotes, keep them as source design
            # text without asserting the old garment's construction.
            chunks[i] = ("The referenced artwork includes "+", ".join(protected)+
                         ". "+NEUTRAL_PRODUCT) if protected else NEUTRAL_PRODUCT
    text = "".join(x or "" for x in chunks)
    text = re.sub(r"\ue000(\d+)\ue001", lambda m: quotes[int(m.group(1))], text)
    return text.strip()

def adapt_draft(draft: dict) -> dict:
    if not isinstance(draft, dict) or draft.get("published") is not False:
        return draft
    if (not all(isinstance(draft.get(k), str) for k in ("title", "description")) or
            not all(isinstance(draft.get(k), list) and all(isinstance(x, str) for x in draft[k])
                    for k in ("highlights", "search_terms"))):
        return draft
    if draft.get("commercial_copy_policy") == POLICY:
        return draft
    title = adapt_title(draft["title"])
    description = adapt_body(draft["description"])
    highlights = [adapt_body(x) for x in draft.get("highlights", [])]
    raw_terms = draft.get("search_terms", [])
    terms = adapt_keywords(raw_terms, require_target=True, limit=250)
    # Preserve relevant design/gift phrases without a garment word if needed
    # to retain the original keyword diversity within the character budget.
    if len(terms) < 6:
        terms = adapt_keywords(raw_terms, limit=250)
    warnings = list(draft.get("warnings") or [])
    if "c1717_commercial_adaptation_not_verified_etsy_search" not in warnings:
        warnings.append("c1717_commercial_adaptation_not_verified_etsy_search")
    if len(terms) < 6 and "c1717_search_terms_need_review" not in warnings:
        warnings.append("c1717_search_terms_need_review")
    def words(value):
        return len(re.findall(r"\b[\w]+(?:['’-][\w]+)*\b", value))
    counts = [words(h) for h in highlights]
    metrics = {**(draft.get("metrics") or {}),
        "title_characters": len(title), "description_characters": len(description),
        "description_words": words(description), "highlights_count": len(highlights),
        "highlights_characters_total": sum(map(len, highlights)),
        "highlights_min_words": min(counts, default=0), "highlights_total_words": sum(counts),
        "search_terms_count": len(terms), "search_terms_characters_total": sum(map(len, terms)),
        "search_terms_joined_characters": len(", ".join(terms))}
    return {**draft, "title": title, "description": description, "highlights": highlights,
            "search_terms": terms, "metrics": metrics, "warnings": warnings,
            "commercial_copy_policy": POLICY, "target_garment": GARMENT,
            "keyword_source": "c1717_adapted_unverified_suggestions",
            "qa_status": "needs_fact_check", "published": False}

def validate_target(draft: dict) -> None:
    if not TARGET.search(_unquoted(draft.get("title", ""))):
        raise ValueError("c1717_target_title_required")
    fields = [draft.get("title", ""), draft.get("description", ""),
              *draft.get("highlights", []), *draft.get("search_terms", [])]
    if any(INCOMPATIBLE.search(_unquoted(x)) or SOURCE_FEATURE.search(_unquoted(x))
           for x in fields):
        raise ValueError("c1717_source_garment_leak")
