"""Tenant-scoped commercial copy adaptation for C1717, G180, G185, and G500.

Source Etsy/Amazon evidence remains immutable. Each garment bundle adapts
draft-only TikTok Shop copy to its exact commercial blank without asserting
unverified material percentages, care instructions, or origin promises.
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

CATEGORY = re.compile(
    r"\b(?:(?:(?:zip[- ]?up|hooded|long[- ]sleeved?|short[- ]sleeved?|crew[- ]?neck|pullover)\s+)?"
    r"(?:sweat[- ]?shirts?|sweaters?|hoodies?|hoodys?|pullovers?|cardigans?|"
    r"jackets?|tank[- ]tops?|vests?|crop[- ]tops?|long[- ]sleeved?\s+(?:shirts?|tees?|tops?))"
    r"|crew[- ]?necks?(?!\s+neckline)|t[- ]?shirts?|tee[- ]shirts?|tees?(?!\s+time\b)|shirts?)\b",
    re.I,
)
INCOMPATIBLE = re.compile(
    r"\b(?:sweat[- ]?shirts?|sweaters?|hoodies?|hoodys?|hooded|pullovers?|"
    r"cardigans?|jackets?|tank[- ]tops?|vests?|crop[- ]tops?|"
    r"crew[- ]?necks?|long[- ]sleeved?|long\s+sleeves|zip[- ]?up)\b",
    re.I,
)
SOURCE_FEATURE = re.compile(
    r"\b(?:drawstrings?|kangaroo\s+pockets?|hoods?|ribbed\s+(?:cuffs?|hems?|waistbands?)|"
    r"cuff\s+bands?|cuffs?|fleece(?:[- ]lined)?|zippers?|zip[- ]front|"
    r"knit(?:ted)?\s+(?:fabric|construction)|(?:hood|pocket)\s+details?)\b",
    re.I,
)
QUOTE = re.compile(r'“[^”\n]+”|"[^"\n]+"|‘[^’\n]+’|(?<!\w)\'[^\'\n]+\'(?!\w)')
TARGET = re.compile(r"\bT-shirt(?:s)?\b", re.I)
DUP_CATEGORY = re.compile(r"\b(T-shirts?)\s+(?:T-shirts?)\b", re.I)
BASE_COLOR = re.compile(
    r"\b(?:heather(?:ed)?\s+)?(?:(?:light|dark|soft|muted|pale|deep|washed|dusty)\s+)?"
    r"(?:blue\s+jean|true\s+navy|blue\s+spruce|chalky\s+mint|"
    r"black|white|ivory|cream|beige|gray|grey|navy|blue|green|red|pink|"
    r"purple|lavender|yellow|brown|tan|orange|burgundy|maroon|charcoal|"
    r"oatmeal|sage|teal)(?:[- ]colou?red)?\s+(?=(?:T-shirts?|Sweatshirts?|Hoodies?)\b)",
    re.I,
)
FEATURE_PHRASE = (
    r"(?:a\s+|an\s+|the\s+)?(?:visible\s+|ribbed\s+)?"
    r"(?:cuff bands?|cuffs?|drawstrings?|kangaroo pockets?|pouch pockets?|hoods?|zippers?|"
    r"fleece(?: lining)?|ribbed hems?|ribbed waistbands?)"
)
NEUTRAL_PRODUCT = (
    "This design is intended for a Comfort Colors C1717 T-shirt; "
    "check the selected color and size information for the exact product."
)

PROFILES: dict[str, dict] = {
    "C1717": {
        "policy": POLICY,
        "garment": GARMENT,
        "singular": "T-shirt",
        "plural": "T-shirts",
        "target_re": TARGET,
        "dup_re": DUP_CATEGORY,
        "incompatible_re": INCOMPATIBLE,
        "source_feature_re": SOURCE_FEATURE,
        "neutral_product": NEUTRAL_PRODUCT,
        "warning_adapt": "c1717_commercial_adaptation_not_verified_etsy_search",
        "warning_terms": "c1717_search_terms_need_review",
        "keyword_source": "c1717_adapted_unverified_suggestions",
        "title_err": "c1717_target_title_required",
        "leak_err": "c1717_source_garment_leak",
        "prompt": PROMPT,
    },
    "G500": {
        "policy": "CAM_G500_COMMERCIAL_COPY_V1",
        "garment": "Gildan 5000 Classic T-shirt",
        "singular": "T-shirt",
        "plural": "T-shirts",
        "target_re": TARGET,
        "dup_re": DUP_CATEGORY,
        "incompatible_re": re.compile(
            r"\b(?:sweat[- ]?shirts?|sweaters?|hoodies?|hoodys?|hooded|pullovers?|"
            r"cardigans?|jackets?|tank[- ]tops?|vests?|crop[- ]tops?|"
            r"crew[- ]?necks?|long[- ]sleeved?|long\s+sleeves|zip[- ]?up|"
            r"comfort\s+colors?|c1717|garment[- ]dyed)\b",
            re.I,
        ),
        "source_feature_re": SOURCE_FEATURE,
        "neutral_product": (
            "This design is intended for a classic short-sleeve T-shirt; "
            "check the selected color and size information for the exact product."
        ),
        "warning_adapt": "g500_commercial_adaptation_not_verified_etsy_search",
        "warning_terms": "g500_search_terms_need_review",
        "keyword_source": "g500_adapted_unverified_suggestions",
        "title_err": "target_title_required",
        "leak_err": "source_garment_leak",
        "prompt": (
            "\n\nCAM TARGET PRODUCT OVERRIDE (takes precedence over the skill and source): "
            "The only commercial product is a Gildan 5000 classic short-sleeve T-shirt. "
            "The source image and title are ARTWORK and niche reference only, NOT garment "
            "specifications. Never market a sweatshirt, sweater, hoodie, crewneck sweatshirt, "
            "pullover, jacket, cardigan, tank top, long-sleeve shirt, Comfort Colors blank or garment-dyed tee. "
            "Title must contain T-shirt. Description and highlights must describe the design on "
            "the target short-sleeve T-shirt without asserting fabric percentages, washing rules, "
            "hoods, cuffs, or pockets. Search phrases must target T-shirt buyers. Preserve exact "
            "printed artwork lettering in quotes. Keep the existing draft-only schema and QA.\n"
        ),
    },
    "G180": {
        "policy": "CAM_G180_COMMERCIAL_COPY_V1",
        "garment": "Gildan 18000 Crewneck Sweatshirt",
        "singular": "Sweatshirt",
        "plural": "Sweatshirts",
        "target_re": re.compile(r"\bsweat[- ]?shirt(?:s)?\b", re.I),
        "dup_re": re.compile(r"\b(Sweatshirts?)\s+(?:Sweatshirts?)\b", re.I),
        "incompatible_re": re.compile(
            r"\b(?:hoodies?|hoodys?|hooded|cardigans?|jackets?|tank[- ]tops?|vests?|crop[- ]tops?|"
            r"t[- ]?shirts?|tee[- ]shirts?|tees?(?!\s+time\b)|short[- ]sleeved?|short\s+sleeves|"
            r"zip[- ]?up|zip[- ]front|comfort\s+colors?|c1717|garment[- ]dyed)\b",
            re.I,
        ),
        "source_feature_re": re.compile(
            r"\b(?:drawstrings?|kangaroo\s+pockets?|pouch\s+pockets?|hoods?|zippers?|zip[- ]front|"
            r"(?:hood|pocket)\s+details?|garment[- ]dyed)\b",
            re.I,
        ),
        "neutral_product": (
            "This design is intended for a crewneck sweatshirt; "
            "check the selected color and size information for the exact product."
        ),
        "warning_adapt": "g180_commercial_adaptation_not_verified_etsy_search",
        "warning_terms": "g180_search_terms_need_review",
        "keyword_source": "g180_adapted_unverified_suggestions",
        "title_err": "target_title_required",
        "leak_err": "source_garment_leak",
        "prompt": (
            "\n\nCAM TARGET PRODUCT OVERRIDE (takes precedence over the skill and source): "
            "The only commercial product is a Gildan 18000 crewneck long-sleeve sweatshirt. "
            "The source image and title are ARTWORK and niche reference only, NOT garment "
            "specifications. Never market a T-shirt, tee, short-sleeve shirt, hoodie, hooded "
            "pullover, kangaroo pocket, drawstring, jacket, tank top or Comfort Colors blank. "
            "Title must contain Sweatshirt (or Crewneck Sweatshirt). Description and highlights "
            "must describe the design on the target crewneck sweatshirt without asserting fabric "
            "blend percentages or washing instructions. Search phrases must target sweatshirt "
            "buyers; category-free niche and gift phrases are allowed. Preserve exact printed "
            "artwork lettering in quotes. Keep the existing draft-only schema and QA.\n"
        ),
    },
    "G185": {
        "policy": "CAM_G185_COMMERCIAL_COPY_V1",
        "garment": "Gildan 18500 Pullover Hoodie",
        "singular": "Hoodie",
        "plural": "Hoodies",
        "target_re": re.compile(r"\bhoodie(?:s)?\b", re.I),
        "dup_re": re.compile(r"\b(Hoodies?)\s+(?:Hoodies?)\b", re.I),
        "incompatible_re": re.compile(
            r"\b(?:crew[- ]?neck\s+sweat[- ]?shirts?|crew[- ]?necks?(?!\s+neckline)|sweaters?|"
            r"cardigans?|jackets?|tank[- ]tops?|vests?|crop[- ]tops?|"
            r"t[- ]?shirts?|tee[- ]shirts?|tees?(?!\s+time\b)|short[- ]sleeved?|short\s+sleeves|"
            r"zip[- ]?up|zip[- ]front|comfort\s+colors?|c1717|garment[- ]dyed)\b",
            re.I,
        ),
        "source_feature_re": re.compile(
            r"\b(?:zippers?|zip[- ]front|garment[- ]dyed)\b",
            re.I,
        ),
        "neutral_product": (
            "This design is intended for a pullover hoodie; "
            "check the selected color and size information for the exact product."
        ),
        "warning_adapt": "g185_commercial_adaptation_not_verified_etsy_search",
        "warning_terms": "g185_search_terms_need_review",
        "keyword_source": "g185_adapted_unverified_suggestions",
        "title_err": "target_title_required",
        "leak_err": "source_garment_leak",
        "prompt": (
            "\n\nCAM TARGET PRODUCT OVERRIDE (takes precedence over the skill and source): "
            "The only commercial product is a Gildan 18500 pullover hoodie. "
            "The source image and title are ARTWORK and niche reference only, NOT garment "
            "specifications. Never market a T-shirt, tee, short-sleeve shirt, crewneck-only "
            "sweatshirt, zip-up jacket, cardigan, tank top or Comfort Colors blank. "
            "Title must contain Hoodie. Description and highlights must describe the design on "
            "the target pullover hoodie without asserting fabric blend percentages or washing "
            "instructions. Search phrases must target hoodie buyers; category-free niche and "
            "gift phrases are allowed. Preserve exact printed artwork lettering in quotes. "
            "Keep the existing draft-only schema and QA.\n"
        ),
    },
}


def _profile(garment_code: str = "C1717") -> dict:
    sku = str(garment_code or "C1717").strip().upper()
    return PROFILES.get(sku, PROFILES["C1717"])


def prompt_for(garment_code: str = "C1717") -> str:
    return _profile(garment_code)["prompt"]


def policy_for(garment_code: str = "C1717") -> str:
    return _profile(garment_code)["policy"]


def garment_for(garment_code: str = "C1717") -> str:
    return _profile(garment_code)["garment"]


def enabled(tenant: str | None) -> bool:
    return tenant == TENANT


def _replace_categories(text: str, garment_code: str = "C1717") -> str:
    prof = _profile(garment_code)
    singular, plural = prof["singular"], prof["plural"]
    sku = str(garment_code or "C1717").strip().upper()

    def replacement(match):
        value = match.group(0)
        is_pl = value.lower().endswith((
            "shirts", "tees", "sweaters", "hoodies", "hoodys",
            "pullovers", "cardigans", "jackets", "tops", "vests", "necks",
        ))
        return plural if is_pl else singular

    value = re.sub(r"\bcrew[- ]?neck\s+neckline\b|\bcrew\s+neckline\b", "neckline", text, flags=re.I)
    value = re.sub(r"\bcomfort\s+colors?\s*(?:c?1717)?\b\s*", "", value, flags=re.I) if sku != "C1717" else value
    value = re.sub(r"\bgarment[- ]dyed\b\s*", "", value, flags=re.I) if sku != "C1717" else value
    value = CATEGORY.sub(replacement, value)
    if sku in ("C1717", "G500"):
        value = re.sub(
            r"\b(?:long[- ]sleeved?|long\s+sleeves)\b",
            lambda m: "short sleeves" if m.group(0).lower().endswith("sleeves") else "short-sleeve",
            value,
            flags=re.I,
        )
        value = re.sub(
            r"\b(?:hooded|zip[- ]?up)\s+(?:style|silhouette|look)\b",
            "casual T-shirt style",
            value,
            flags=re.I,
        )
        value = re.sub(r"\b(?:hooded|zip[- ]?up)\b\s*", "", value, flags=re.I)
    elif sku == "G180":
        value = re.sub(
            r"\b(?:short[- ]sleeved?|short\s+sleeves)\b",
            lambda m: "long sleeves" if m.group(0).lower().endswith("sleeves") else "long-sleeve",
            value,
            flags=re.I,
        )
        value = re.sub(r"\b(?:hooded|zip[- ]?up)\b\s*", "", value, flags=re.I)
    elif sku == "G185":
        value = re.sub(
            r"\b(?:short[- ]sleeved?|short\s+sleeves)\b",
            lambda m: "long sleeves" if m.group(0).lower().endswith("sleeves") else "long-sleeve",
            value,
            flags=re.I,
        )
        value = re.sub(r"\bzip[- ]?up\b\s*", "pullover ", value, flags=re.I)
        value = re.sub(r"\bcrew[- ]?neck\s+(?=Hoodies?\b)", "pullover ", value, flags=re.I)

    value = prof["dup_re"].sub(r"\1", value)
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


def adapt_keyword(value: str, *, require_target: bool = False, garment_code: str = "C1717") -> str:
    if not isinstance(value, str) or not value.strip():
        return ""
    prof = _profile(garment_code)
    text = _replace_categories(value, garment_code)
    text = re.sub(r"\s+", " ", text).strip(" ,;-/")
    if require_target and text and not prof["target_re"].search(text):
        text += f" {prof['singular']}"
    return text


def adapt_keywords(values, *, require_target=False, limit=None, garment_code: str = "C1717") -> list[str]:
    prof = _profile(garment_code)
    result = []
    seen = set()
    for raw in values if isinstance(values, list) else []:
        text = adapt_keyword(raw, require_target=require_target, garment_code=garment_code)
        unq = _unquoted(text)
        if not text or text.casefold() in seen:
            continue
        if prof["incompatible_re"].search(unq) or prof["source_feature_re"].search(unq):
            continue
        if limit is not None and len(", ".join([*result, text])) > limit:
            continue
        seen.add(text.casefold())
        result.append(text)
    return result


def adapt_title(value: str, *, garment_code: str = "C1717") -> str:
    if not isinstance(value, str) or not value.strip():
        return ""
    prof = _profile(garment_code)
    target_re = prof["target_re"]
    singular = prof["singular"]
    text = _preserve_quotes(
        value,
        lambda s: prof["source_feature_re"].sub("", _replace_categories(s, garment_code)),
    ).strip()
    if not target_re.search(_unquoted(text)):
        text += f" {singular}"
    parts = []
    seen = False
    for part in re.split(r",\s*", text):
        part = part.strip()
        if seen:
            part = _preserve_quotes(part, lambda x: target_re.sub("", x))
        elif target_re.search(_unquoted(part)):
            seen = True
        part = re.sub(r"[ \t]{2,}", " ", part).strip(" ,;-/")
        if part:
            parts.append(part)
    text = ", ".join(parts)
    if len(text) > 200:
        cutoff = 200 - len(singular) - 1
        text = text[:cutoff].rsplit(" ", 1)[0].rstrip(" ,;-/")
        if not target_re.search(_unquoted(text)):
            text += f" {singular}"
    return text


def adapt_body(value: str, *, garment_code: str = "C1717") -> str:
    """Convert product-type copy without claiming the source photo is the target blank."""
    if not isinstance(value, str):
        return value
    prof = _profile(garment_code)
    singular = prof["singular"]
    plural = prof["plural"]
    noun_pat = f"(?:{re.escape(singular)}|{re.escape(plural)})"
    sku = str(garment_code or "C1717").strip().upper()

    quotes = []

    def protect(m):
        quotes.append(m.group())
        return "\ue000" + str(len(quotes) - 1) + "\ue001"

    text = QUOTE.sub(protect, value)
    text = _replace_categories(text, garment_code)
    text = re.sub(
        r"\b(?:pictured|photographed|shown)\s+"
        rf"(?=(?:[\w-]+\s+){{0,4}}{noun_pat}\b)",
        "",
        text,
        flags=re.I,
    )
    text = re.sub(
        r"\b(?:the\s+)?(?:reference|photo|image)\s+"
        r"(?:shows|depicts|features)\s+(?:a|an|the)\s+"
        rf"(?:[\w-]+\s+){{0,5}}{noun_pat}\s+(?:with|featuring)\b",
        f"The target {singular} features",
        text,
        flags=re.I,
    )
    if sku in ("C1717", "G500"):
        text = re.sub(
            r"\b(with|has|have)\s+(?:a\s+)?(?:neckline,\s+)?"
            r"short\s+sleeves(?:,\s*|\s+)and\s+",
            lambda m: m.group(1) + " ",
            text,
            flags=re.I,
        )
        text = re.sub(
            r"\b(with|featuring|including)\s+" + FEATURE_PHRASE +
            r"(?:\s*,\s*" + FEATURE_PHRASE + r")*\s*(?:,\s*)?and\s+",
            lambda m: m.group(1) + " ",
            text,
            flags=re.I,
        )
        text = re.sub(
            r"\b(?:with|featuring|including|complete with)\s+" + FEATURE_PHRASE +
            r"(?:\s*(?:,|and)\s*" + FEATURE_PHRASE + r")*(?=\s*[.,;]|\s*$)",
            "",
            text,
            flags=re.I,
        )
    text = re.sub(r"\bsleeve\s+(?=artwork|graphic|design|illustration|print)", "", text, flags=re.I)
    text = re.sub(r"[ \t]+([,.;])", r"\1", text)
    text = re.sub(r"[ \t]{2,}", " ", text)

    chunks = re.split(r"(?<=[.!?])([ \t]+)|((?:\r?\n)+)", text)
    for i, part in enumerate(chunks):
        if not part or part.isspace():
            continue
        if prof["source_feature_re"].search(part) or prof["incompatible_re"].search(part):
            protected = re.findall(r"\ue000\d+\ue001", part)
            chunks[i] = (
                "The referenced artwork includes " + ", ".join(protected) + ". " + prof["neutral_product"]
            ) if protected else prof["neutral_product"]
    text = "".join(x or "" for x in chunks)
    text = re.sub(r"\ue000(\d+)\ue001", lambda m: quotes[int(m.group(1))], text)
    return text.strip()


def adapt_draft(draft: dict, *, garment_code: str = "C1717") -> dict:
    if not isinstance(draft, dict) or draft.get("published") is not False:
        return draft
    if (not all(isinstance(draft.get(k), str) for k in ("title", "description")) or
            not all(isinstance(draft.get(k), list) and all(isinstance(x, str) for x in draft[k])
                    for k in ("highlights", "search_terms"))):
        return draft
    prof = _profile(garment_code)
    if draft.get("commercial_copy_policy") == prof["policy"]:
        return draft
    title = adapt_title(draft["title"], garment_code=garment_code)
    description = adapt_body(draft["description"], garment_code=garment_code)
    highlights = [adapt_body(x, garment_code=garment_code) for x in draft.get("highlights", [])]
    raw_terms = draft.get("search_terms", [])
    terms = adapt_keywords(raw_terms, require_target=True, limit=250, garment_code=garment_code)
    if len(terms) < 6:
        terms = adapt_keywords(raw_terms, limit=250, garment_code=garment_code)
    warnings = list(draft.get("warnings") or [])
    if prof["warning_adapt"] not in warnings:
        warnings.append(prof["warning_adapt"])
    if len(terms) < 6 and prof["warning_terms"] not in warnings:
        warnings.append(prof["warning_terms"])

    def words(value):
        return len(re.findall(r"\b[\w]+(?:['’-][\w]+)*\b", value))

    counts = [words(h) for h in highlights]
    metrics = {
        **(draft.get("metrics") or {}),
        "title_characters": len(title),
        "description_characters": len(description),
        "description_words": words(description),
        "highlights_count": len(highlights),
        "highlights_characters_total": sum(map(len, highlights)),
        "highlights_min_words": min(counts, default=0),
        "highlights_total_words": sum(counts),
        "search_terms_count": len(terms),
        "search_terms_characters_total": sum(map(len, terms)),
        "search_terms_joined_characters": len(", ".join(terms)),
    }
    return {
        **draft,
        "title": title,
        "description": description,
        "highlights": highlights,
        "search_terms": terms,
        "metrics": metrics,
        "warnings": warnings,
        "commercial_copy_policy": prof["policy"],
        "target_garment": prof["garment"],
        "keyword_source": prof["keyword_source"],
        "qa_status": "needs_fact_check",
        "published": False,
    }


def validate_target(draft: dict, *, garment_code: str = "C1717") -> None:
    prof = _profile(garment_code)
    if not prof["target_re"].search(_unquoted(draft.get("title", ""))):
        raise ValueError(prof["title_err"])
    fields = [
        draft.get("title", ""),
        draft.get("description", ""),
        *draft.get("highlights", []),
        *draft.get("search_terms", []),
    ]
    if any(
        prof["incompatible_re"].search(_unquoted(x)) or prof["source_feature_re"].search(_unquoted(x))
        for x in fields
    ):
        raise ValueError(prof["leak_err"])
