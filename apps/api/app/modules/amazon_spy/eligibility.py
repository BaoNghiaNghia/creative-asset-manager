"""Strict Amazon POD Graphic Apparel, Velocity/BSR, and Seasonal Eligibility Engine.

Mirrors `CAM-Amazon-Spy/src/amazon-engine.mjs` so CAM Cloud never projects
non-POD cut-and-sew fashion, plain blank garments, dead high-BSR listings,
trademark conflicts, 1P retail items, or out-of-season holiday designs onto
`Eligible listings`.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
import re
import unicodedata
from typing import Any

from sqlalchemy import and_, case, func, not_, or_, select
from sqlalchemy.orm import Session

from .model import AmazonSpyListing, AmazonSpyPicked, utcnow

TYPE_RE = re.compile(
    r"\b(?:t[\s-]?shirts?|tees?|tshirts?|shirts?|hoodies?|sweatshirts?|sweat[\s-]?shirts?|crew[\s-]?necks?)\b",
    re.I,
)

CUSTOM_RE = re.compile(
    r"\b(?:custom|customized|customizable|customised|personalized|personalised|add\s+your\s+name|your\s+text\s+here)\b",
    re.I,
)

DIGITAL_RE = re.compile(
    r"\b(?:svg|png|jpe?g|pdf|eps|dxf|dtf|clip[\s-]?art|mock[\s-]?ups?|sublimation|transfers?|printables?|"
    r"digital[\s-]?(?:downloads?|files?|art)|instant[\s-]?downloads?|downloadable|cut[\s-]?files?|"
    r"sewing[\s-]?patterns?|embroidery[\s-]?files?)\b",
    re.I,
)

NON_APPAREL_RE = re.compile(
    r"\b(?:stickers?|mugs?|posters?|wall[\s-]?art|canvas[\s-]?prints?|tumblers?|keychains?|tote[\s-]?bags?|"
    r"ornaments?|greeting[\s-]?cards?|coasters?|blankets?|pillows?|hats?|caps?|beanies?|phone[\s-]?cases?|"
    r"popsockets?|jeans|pants|trousers|leggings|skirts?|dresses|gowns?|rompers?|jumpsuits?|pajamas?|pyjamas?|"
    r"lingerie|underwear|bras?|bikinis?|swimsuits?|swimwear|socks?|shoes?|boots?|sandals?|slippers?|"
    r"decals?|patches|iron[\s-]?on|silicone|molds?|balloons?|party[\s-]?supplies|tablecloths?|banners?|"
    r"curtains?|napkins?|plates?|cups?|wrapping[\s-]?paper|gift[\s-]?bags?|jewelry|necklaces?|bracelets?|"
    r"earrings?|rings?|"
    r"shirt[\s-]?stays?|collar[\s-]?stays?|collar[\s-]?(?:supports?|extenders?|stiffeners?)|"
    r"shirt[\s-]?(?:garters?|holders?|clips?|tuckers?)|garters?|suspenders?|cuff[\s-]?links?|"
    r"tie[\s-]?(?:clips?|bars?|pins?|tacks?)|bow[\s-]?ties?|neckties?|belts?|buckles?|"
    r"hangers?|folding[\s-]?boards?|lint[\s-]?rollers?|sweat[\s-]?pads?|underarm[\s-]?pads?)\b",
    re.I,
)

NON_POD_CONSTRUCTION_RE = re.compile(
    r"\b(?:"
    r"3d|all[\s-]?over[\s-]?prints?|full[\s-]?prints?|sublimation|aop|puff[\s-]?prints?|flip[\s-]?up|"
    r"jerseys?|replica|outwear|outerwear|short\s+sleeve\s+hoodies?|hooded\s+t[\s-]?shirts?|"
    r"quick[\s-]?dry|moisture[\s-]?wicking|dry[\s-]?fit|dri[\s-]?fit|upf\s*\d*\+?|uv\s+(?:sun\s+)?protection|sun\s+protection|"
    r"compression|base[\s-]?layer|activewear|sportswear|athletic\s+(?:shirts?|t[\s-]?shirts?|tees?|tops?|hoodies?)|"
    r"workout\s+(?:mens?\s+|womens?\s+|long\s+sleeve\s+|short\s+sleeve\s+|fitted\s+|lightweight\s+|gym\s+)*(?:shirts?|t[\s-]?shirts?|tees?|tops?|hoodies?)|"
    r"muscle\s+(?:workout|sport|gym|shirts?|hoodies?|tees?|tops?)|fishing\s+shirts?|"
    r"polos?|collared|stand\s+collars?|lapel\s+collars?|turn[\s-]?down\s+collars?|spread\s+collars?|quarter[\s-]?buttons?|half[\s-]?buttons?|1/4[\s-]?buttons?|henley\s+buttons?|button\s+placket|button\s+neck|button\s+collar|button[\s-]?(?:up|down)|buttoned|hawaiian|bowling\s+shirts?|henleys?|oxford|dress\s+shirts?|business\s+casual\s+shirts?|wrinkle[\s-]?free|4[\s-]?way\s+stretch|tuxedo|wing\s+collar|french\s+cuffs?|fake\s+collar|dickey\s+collar|half\s+shirt|"
    r"blouses?|tunics?|camisoles?|cami|tank[\s-]?tops?|sleeveless|halter|tube\s+tops?|crop[\s-]?tops?|cropped|crop\s+(?:sweatshirts?|hoodies?|sweaters?|shirts?|tees?|tops?)|"
    r"3/4\s+sleeves?|raglans?|undershirts?|"
    r"sheer|mesh|lace|chiffon|satin|silk|velvet|corduroy|flannel|plaid\s+shirts?|chambray|denim|leather|faux[\s-]?fur|sherpa|fuzzy|plush|chenille|crochet|crocheted|quilted|"
    r"cashmere|merino|wool|mohair|angora|cable[\s-]?knit|rib[\s-]?knit|ribbed|knitted|knitwear|knit|waffle|thermal|"
    r"cardigans?|boleros?|shrugs?|jumpers?|ponchos?|capes?|vests?|blazers?|jackets?|coats?|windbreakers?|parkas?|anoraks?|shackets?|tracksuits?|"
    r"zip[\s-]?up|full[\s-]?zip|quarter[\s-]?zips?|half[\s-]?zips?|1/4[\s-]?zips?|zippers?|zipped|"
    r"turtlenecks?|turtle[\s-]?necks?|mock[\s-]?necks?|mock\s+turtle|cowl[\s-]?necks?|boat[\s-]?necks?|off[\s-]?the[\s-]?shoulder|off[\s-]?shoulder|cold[\s-]?shoulder|one[\s-]?shoulder|strapless|backless|corsets?|bustiers?|bodysuits?|"
    r"lantern[\s-]?sleeves?|bell[\s-]?sleeves?|puff[\s-]?(?:short\s+)?sleeves?|batwing|dolman|kimono|ruffles?|ruffled|scalloped|pleated|ruched|smocked|peplum|asymmetrical|split[\s-]?hem|open[\s-]?front|thumb[\s-]?holes?|fringe|fringed|tassels?|cat\s+ears?|bear\s+ears?|bunny\s+ears?|with\s+bag|balaclava|double[\s-]?layer|"
    r"color[\s-]?block|camo|camouflage|acid[\s-]?wash(?:ed)?|aicd[\s-]?wash|mineral[\s-]?wash|tie[\s-]?dye|"
    r"hoodie\s+dress|sweatshirt\s+dress|t[\s-]?shirt\s+dress|shirt\s+dress|pet[\s-]?pouch|dog\s+pouch|cat\s+pouch|maternity|nursing\s+tops?|"
    r"embroidered|embroidery|sequins?|sequined|sparkly|rhinestones?|beaded|applique|"
    r"pajama\s+sets?|matching\s+family\s+pajamas?|sleepwear|nightgowns?|rash[\s-]?guards?|shorts\s+set|pants\s+set|costumes?|"
    r"square[\s-]?necks?|scoop[\s-]?necks?|sweetheart[\s-]?necks?|halter[\s-]?necks?|"
    r"double[\s-]?lined|going[\s-]?out\s+tops?|crop\s+t[\s-]?shirts?|"
    r"patchwork|jacquard|plaid|gingham|houndstooth|checkered|"
    r"built[\s-]?in\s+eye[\s-]?masks?|eye[\s-]?masks?|"
    r"two[\s-]?piece|2[\s-]?piece|\d+pcs|(?:2|3|4|5|6|7|8|10)[\s-]?pack|pack\s+of\s+\d+|multipack"
    r")\b",
    re.I,
)

SWEATER_WORD_RE = re.compile(r"\bsweaters?\b", re.I)
EXPLICIT_POD_GARMENT_RE = re.compile(
    r"\b(?:t[\s-]?shirts?|tees?|tshirts?|sweat[\s-]?shirts?|hoodies?)\b",
    re.I,
)

UNCOMPOSITED_MERCH_BLANK_IMG_RE = re.compile(
    r"/images/I/[AB]1[A-Za-z0-9+%-]{7,16}(?:\._[^/]+_)?\.png$",
    re.I,
)

BLANK_BRANDS_RE = (
    re.compile(r"\b(?:comfort[\s-]*colou?rs?|colou?rs?[\s-]*comfort)\b(?:\s+(?:c?\s*1717|6014|1566|1466|3023cl|6030|9018))?", re.I),
    re.compile(r"\bgildan\b(?:\s+(?:soft[\s-]*style|heavy[\s-]*cotton|heavy[\s-]*blend|ultra[\s-]*cotton|dryblend|5000b?|64000l?|18000|18500|2000|2400|8000|8800|9800))*", re.I),
    re.compile(r"\bbella[\s+&-]*canvas\b(?:\s+(?:3001c?|3005|3413|3719|3901))?", re.I),
    re.compile(r"\bjerzees\b(?:\s+(?:562m?|996m?|29m?))?", re.I),
    re.compile(r"\bhanes\b(?:\s+(?:beefy[\s-]*t|ecosmart))?", re.I),
)

GENERIC_DESCRIPTOR_WORDS = frozenset({
    "shirt", "shirts", "tshirt", "tshirts", "tee", "tees", "hoodie", "hoodies",
    "sweatshirt", "sweatshirts", "crewneck", "crewnecks", "pullover", "pullovers",
    "tank", "top", "tops", "long", "sleeve", "sleeves", "raglan", "vneck", "sweater", "sweaters",
    "cotton", "comfort", "colors", "color", "colours", "colour", "blank", "blanks",
    "apparel", "clothing", "softstyle", "style", "fit", "heavy", "blend", "oversized", "oversize", "plus", "size",
    "men", "mens", "women", "womens", "kids", "youth", "boys", "girls", "adult", "unisex", "teen",
    "graphic", "printed", "streetwear", "casual", "aesthetic", "workout", "summer", "winter", "fall",
    "funny", "cute", "retro", "vintage", "gift", "gifts", "for", "with", "and", "the",
    "short", "zip", "zipper", "up", "hooded", "pocket", "pockets", "drawstring", "kangaroo",
    "loose", "baggy", "slim", "cropped", "crop", "basic", "plain", "solid", "striped", "acid", "wash", "washed",
    "heavyweight", "lightweight", "soft", "cozy", "warm", "fleece", "lined", "classic", "trendy",
    "fashion", "clothes", "outfits", "outfit", "wear", "dressy", "daily", "everyday", "lounge", "loungewear",
    "spring", "autumn", "athletic", "running", "yoga", "office", "business",
    "inspirational", "motivational", "saying", "sayings", "quote", "quotes", "novelty", "humor",
    "sarcastic", "curvy", "petite", "tall", "big", "large", "medium", "small", "xl", "xxl", "2xl", "3xl", "4xl",
    "toddler", "toddlers", "baby", "infant", "junior", "juniors", "ladies", "years", "year", "old",
    "fitted", "regular", "sport", "sports", "fitness", "gym",
    "girl", "boy", "child", "children", "couple", "couples", "crew", "neck", "round", "v", "drop", "shoulder",
    "travel", "going", "out", "y2k", "90s", "80s", "2000s", "2024", "2025", "2026", "2027",
    "grunge", "edgy", "preppy", "boho", "harajuku", "goth", "gothic", "hip", "hop", "urban", "designer",
    "slogan", "letter", "letters", "print", "prints", "design", "designs", "pattern", "patterns", "cool", "colorful",
    "tight", "square", "scoop", "lined", "double", "basics", "hoody", "clamps", "straps",
    "elastic", "adjustable", "holder", "cufflinks", "garters", "garter", "stays", "stay",
})

LEADING_SEO_PREFIX_RE = re.compile(
    r"^(?:(?:plus\s+size|oversized|womens?|women'?s|mens?|men'?s|unisex|youth|kids?|toddlers?|teen\s+girls?|girls?|boys?|"
    r"crew[\s-]?neck|v[\s-]?neck|long\s+sleeve|short\s+sleeve|graphic|streetwear|vintage|retro|casual|aesthetic|loose\s+fit|lightweight)\s+)+",
    re.I,
)

OCCASION_FIXED_DATES: dict[str, str] = {
    "valentine": "02-14",
    "st_patricks": "03-17",
    "fourth_of_july": "07-04",
    "back_to_school": "08-15",
    "halloween": "10-31",
    "christmas": "12-25",
}

OCCASION_FLOATING_DATES: dict[str, tuple[str, ...]] = {
    "super_bowl": ("2026-02-08", "2027-02-14", "2028-02-13"),
    "easter": ("2026-04-05", "2027-03-28", "2028-04-16", "2029-04-01"),
    "mothers_day": ("2026-05-10", "2027-05-09", "2028-05-14", "2029-05-13"),
    "fathers_day": ("2026-06-21", "2027-06-20", "2028-06-18", "2029-06-17"),
    "thanksgiving": ("2026-11-26", "2027-11-25", "2028-11-23", "2029-11-22"),
}


def _clean_space(value: str | None) -> str:
    return re.sub(r"\s+", " ", (value or "").replace("\u200b", "").replace("\ufeff", "")).strip()


def _normalize_kw(value: str | None) -> str:
    raw = unicodedata.normalize("NFKD", _clean_space(value))
    ascii_text = "".join(ch for ch in raw if not unicodedata.combining(ch)).lower()
    ascii_text = ascii_text.replace("&", " and ")
    ascii_text = re.sub(r"[^a-z0-9\s]", " ", ascii_text)
    ascii_text = re.sub(r"\b(?:t\s?shirts?|t-shirts?|tees?)\b", "tshirt", ascii_text)
    ascii_text = re.sub(r"\bhoodies\b", "hoodie", ascii_text)
    ascii_text = re.sub(r"\b(?:sweat\s?shirts?|sweatshirts?)\b", "sweatshirt", ascii_text)
    return re.sub(r"\s+", " ", ascii_text).strip()


def is_generic_fashion_phrase(value: str | None) -> bool:
    words = [w for w in _normalize_kw(value).split(" ") if w]
    if not words:
        return True
    distinct = [
        w
        for w in words
        if w not in GENERIC_DESCRIPTOR_WORDS and not re.fullmatch(r"\d+(?:xl|x|t|m|y|yrs?)?", w)
    ]
    if not distinct:
        return True
    if len(distinct) == 1 and distinct[0] in {
        "mom", "moms", "mama", "dad", "dads", "papa", "man", "woman",
        "girl", "boy", "kid", "baby", "wife", "husband", "teacher", "nurse",
        "floral", "flower", "flowers", "cartoon", "nature",
    }:
        return True
    return False


def extract_design_phrase(title: str | None, brand_name: str | None = None) -> str:
    raw = re.sub(r"[®™©]", " ", _clean_space(title))
    if not raw:
        return ""
    text = raw
    for pat in BLANK_BRANDS_RE:
        text = pat.sub(" ", text)
    clean_brand = re.sub(r"[®™©]", "", _clean_space(brand_name)).strip()
    if clean_brand and len(clean_brand) >= 3 and len(clean_brand.split()) <= 3:
        text = re.sub(rf"^{re.escape(clean_brand)}\s+", "", text, flags=re.I)
    text = _clean_space(text)

    split_garment_re = re.compile(
        r"\b(?:funny\s+gift|gifts?\s+for|unisex\s+t|pullover\s+hoodies?|long\s+sleeves?|short\s+sleeves?|"
        r"crew[\s-]?neck\s+sweatshirts?|graphic\s+tees?|t[\s-]?shirts?|shirts?|tees?|sweat[\s-]?shirts?|"
        r"hoodies?|crew[\s-]?necks?|pullovers?|tank\s+tops?|raglans?|v[\s-]?necks?|tops?)\b"
        r"(?:\s+(?:for\s+)?(?:women'?s?|men'?s?|kids?|teen\s+girls?|girls?|boys?|adults?|unisex))*",
        re.I,
    )
    primary_clauses: list[str] = []
    for chunk in re.split(r"\s*[|,–—/]\s*|\s+-\s+", text):
        primary_clauses.extend(split_garment_re.split(chunk))

    best_phrase = ""
    best_score = -1
    for idx, raw_clause in enumerate(primary_clauses):
        clause = re.sub(r"\b(?:comfort\s*colou?rs?|gildan|bella\s*canvas)\b", " ", raw_clause, flags=re.I)
        clause = LEADING_SEO_PREFIX_RE.sub("", clause)
        clause = re.sub(
            r"\b(?:for\s+(?:women|men|kids|girls|boys)|men\s+women(?:\s+kids)?|pullover|top|tee|tshirt|shirt|hoodie|sweatshirt)\s*$",
            "",
            clause,
            flags=re.I,
        )
        clause = _clean_space(clause.strip(" ,-"))
        if not clause:
            continue
        words = clause.split(" ")
        if len(words) < 2:
            continue
        trimmed = " ".join(words[:7])
        if is_generic_fashion_phrase(trimmed):
            continue
        norm_words = [w for w in _normalize_kw(trimmed).split(" ") if w]
        quote_words = [w for w in norm_words if w not in GENERIC_DESCRIPTOR_WORDS]
        score = len(quote_words) * 12 + min(len(norm_words), 6) * 2 - idx * 5
        if score > best_score:
            best_score = score
            best_phrase = trimmed
    return best_phrase


def occasion_for_text(value: str | None) -> str:
    t = _normalize_kw(value)
    if not t:
        return ""
    if re.search(r"\b(?:valentine|valentines|galentine|galentines|cupid|be\s+mine|conversation\s+hearts)\b", t):
        return "valentine"
    if re.search(r"\b(?:st\s+patricks?|saint\s+patricks?|st\s+paddys?|shamrocks?|leprechauns?|shenanigans)\b", t):
        return "st_patricks"
    if re.search(r"\b(?:easter|he\s+is\s+risen|resurrection\s+sunday|some\s+bunny)\b", t):
        return "easter"
    if re.search(r"\b(?:mothers?\s+day|first\s+mothers?\s+day)\b", t):
        return "mothers_day"
    if re.search(r"\b(?:fathers?\s+day|first\s+fathers?\s+day|grillfather)\b", t):
        return "fathers_day"
    if re.search(r"\b(?:4th\s+of\s+july|fourth\s+of\s+july|independence\s+day|1776|merica)\b", t):
        return "fourth_of_july"
    if re.search(r"\b(?:back\s+to\s+school|first\s+day\s+of\s+school|100\s+days\s+of\s+school|hello\s+kindergarten)\b", t):
        return "back_to_school"
    if re.search(r"\b(?:halloween|trick\s+or\s+treat|spooky\s+season|hocus\s+pocus)\b", t):
        return "halloween"
    if re.search(r"\b(?:thanksgiving|friendsgiving|turkey\s+day|turkey\s+trot|gobble\s+gobble)\b", t):
        return "thanksgiving"
    if re.search(r"\b(?:christmas|xmas|merry\s+christmas|santa\s+claus|rudolph|reindeer|gingerbread)\b", t):
        return "christmas"
    if re.search(r"\b(?:super\s*bowl|superbowl|big\s+game|football\s+sunday|football\s+tailgate)\b", t):
        return "super_bowl"
    return ""


def is_uncomposited_merch_blank_image(url: str | None) -> bool:
    s = (url or "").strip()
    if not s or re.search(r"_CLa", s, re.I):
        return False
    return bool(UNCOMPOSITED_MERCH_BLANK_IMG_RE.search(s))


def core_occasion_for_title(title: str | None) -> str:
    full_occ = occasion_for_text(title)
    if not full_occ:
        return ""
    if full_occ not in ("mothers_day", "fathers_day"):
        return full_occ
    raw = title or ""
    clauses = re.split(r"\s*[|–—]\s*|\s+-\s+", raw)
    head = re.split(r"\b(?:gifts?\s+for|great\s+gift)\b", clauses[0] or "", flags=re.I)[0]
    phrase = extract_design_phrase(raw)
    if occasion_for_text(head) == full_occ or occasion_for_text(phrase) == full_occ:
        return full_occ
    for raw_clause in clauses.copy()[1:]:
        c = _clean_space(raw_clause)
        if not c or "," in c:
            continue
        if len(c.split()) <= 9 and re.search(
            r"\b(?:fathers?|father['’]s|mothers?|mother['’]s)\s+day\b",
            c,
            flags=re.I,
        ):
            return full_occ
    return ""


def occasion_phase_on_date(occasion: str, ref_dt: datetime | None = None) -> str:
    dt = ref_dt or utcnow()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    day_str = dt.astimezone(timezone.utc).date().isoformat()
    year = int(day_str[:4])

    next_str: str | None = None
    if occasion in OCCASION_FIXED_DATES:
        md = OCCASION_FIXED_DATES[occasion]
        cand = f"{year}-{md}"
        next_str = cand if day_str <= cand else f"{year + 1}-{md}"
    elif occasion in OCCASION_FLOATING_DATES:
        dates = OCCASION_FLOATING_DATES[occasion]
        next_str = next((d for d in dates if d >= day_str), dates[-1])

    if not next_str:
        return "out_of_season"
    days_until = (date.fromisoformat(next_str) - date.fromisoformat(day_str)).days
    if days_until < 0 or days_until > 95:
        return "out_of_season"
    if days_until >= 46:
        return "early_pre_season"
    if days_until >= 11:
        return "peak_velocity"
    return "prime_last_minute"


def is_pod_replicable_title(
    title: str | None,
    brand_name: str | None = None,
    fulfillment_class: str | None = None,
) -> tuple[bool, str]:
    cleaned = _clean_space(title)
    if not cleaned:
        return False, "missing_title"
    if CUSTOM_RE.search(cleaned):
        return False, "custom_title"
    if DIGITAL_RE.search(cleaned) or NON_APPAREL_RE.search(cleaned):
        return False, "not_target_apparel"
    if NON_POD_CONSTRUCTION_RE.search(cleaned):
        return False, "non_pod_construction"
    if SWEATER_WORD_RE.search(cleaned) and not EXPLICIT_POD_GARMENT_RE.search(cleaned):
        return False, "non_pod_construction"
    if not TYPE_RE.search(cleaned):
        return False, "not_target_apparel"
    if is_generic_fashion_phrase(cleaned) or (
        len(cleaned.split()) >= 4
        and not extract_design_phrase(cleaned, brand_name)
    ):
        return False, "plain_fashion_no_design"
    return True, "ok"


def classify_amazon_listing(
    *,
    title: str | None,
    brand_name: str | None = None,
    fulfillment_class: str | None = None,
    source_kind: str | None = None,
    occasion_lane: str | None = None,
    tm_risk: str | None = None,
    bought_past_month: int | None = None,
    bsr_clothing: int | None = None,
    days_on_market: int | None = None,
    item_reviews: int | None = None,
    search_badge: str | None = None,
    bestseller: bool = False,
    has_image: bool = True,
    image_url: str | None = None,
    ref_dt: datetime | None = None,
) -> tuple[str, str]:
    """Return `(bucket, reason)` where `bucket` is `'eligible'`, `'later'`, or `'observed'`."""
    fc = (fulfillment_class or "").strip().upper()
    if fc == "AMAZON_RETAIL":
        return "observed", "amazon_1p_retail_excluded"
    if (tm_risk or "").strip().lower() == "potential_conflict":
        return "observed", "tm_potential_conflict"
    if not has_image:
        return "observed", "missing_hires_image"
    if image_url and is_uncomposited_merch_blank_image(image_url):
        return "observed", "blank_uncomposited_image"

    pod_ok, pod_reason = is_pod_replicable_title(title, brand_name, fc)
    if not pod_ok:
        return "observed", pod_reason

    bought = bought_past_month if (bought_past_month is not None and bought_past_month > 0) else None
    bsr = bsr_clothing if (bsr_clothing is not None and bsr_clothing > 0) else None
    dom = days_on_market if (days_on_market is not None and days_on_market >= 0) else None
    reviews = item_reviews if (item_reviews is not None and item_reviews >= 0) else None

    # Strict mandatory demand condition: Bought 30d >= 100+ AND Reviews > 100
    if not (bought is not None and bought >= 100 and reviews is not None and reviews > 100):
        return "observed", "below_bought_100_and_reviews_100"

    title_occ = core_occasion_for_title(title)
    occ_norm = (occasion_lane or "").strip().lower()
    if occ_norm == "evergreen":
        occ_norm = ""
    cand_occ = title_occ or occ_norm

    if cand_occ in OCCASION_FIXED_DATES or cand_occ in OCCASION_FLOATING_DATES:
        phase = occasion_phase_on_date(cand_occ, ref_dt)
        apply_seasonal = bool(title_occ) or phase in ("early_pre_season", "peak_velocity")
        if apply_seasonal:
            if phase == "early_pre_season":
                return "eligible", "eligible_seasonal_pre_season"
            if phase == "peak_velocity":
                return "eligible", "eligible_seasonal_peak"
            if phase == "prime_last_minute":
                ok = (bought >= 200) or (bsr is not None and bsr <= 60_000)
                return ("later", "prime_last_minute_vault_for_next_year") if ok else ("observed", "below_last_minute_threshold")
            return "later", "out_of_season_later_vault"

    is_store = (source_kind or "").strip().lower() in ("shop", "store", "store_seller", "store_brand")
    if is_store:
        ok = bsr is None or bsr <= 350_000
        return ("eligible", "eligible_store_top20_velocity") if ok else ("observed", "below_store_threshold")

    fresh_ev = dom is not None and dom <= 45
    return (
        "eligible",
        "eligible_fresh_breakout_velocity" if fresh_ev else "eligible_search_velocity",
    )


def is_amazon_row_eligible(row: AmazonSpyListing, ref_dt: datetime | None = None) -> bool:
    if (row.qualification_bucket or "eligible") not in ("eligible", "picked"):
        return False
    img = (row.full_image_url or "").strip() or (row.thumbnail_url or "").strip()
    bucket, _reason = classify_amazon_listing(
        title=row.title,
        brand_name=row.brand_name,
        fulfillment_class=row.fulfillment_class,
        source_kind=row.source_kind,
        occasion_lane=row.occasion_lane,
        tm_risk=row.tm_risk,
        bought_past_month=row.bought_past_month,
        bsr_clothing=row.bsr_clothing,
        days_on_market=row.days_on_market,
        item_reviews=row.item_reviews,
        search_badge=row.search_badge,
        bestseller=bool(row.bestseller),
        has_image=bool(img),
        image_url=img,
        ref_dt=ref_dt or row.observed_at,
    )
    return bucket == "eligible"


def amazon_eligible_sql_conditions() -> tuple[Any, ...]:
    """Portable SQLite + PostgreSQL SQL predicates for Amazon `Eligible listings`."""
    demand_gate = and_(
        func.coalesce(AmazonSpyListing.bought_past_month, 0) >= 100,
        func.coalesce(AmazonSpyListing.item_reviews, 0) > 100,
    )
    velocity_gate = or_(
        func.coalesce(AmazonSpyListing.bought_past_month, 0) >= 50,
        AmazonSpyListing.bsr_clothing.is_(None),
        and_(
            func.coalesce(AmazonSpyListing.occasion_lane, "evergreen").in_(
                ("valentine", "st_patricks", "easter", "super_bowl")
            ),
            AmazonSpyListing.bsr_clothing
            <= case(
                (
                    and_(
                        AmazonSpyListing.days_on_market.is_not(None),
                        AmazonSpyListing.days_on_market <= 35,
                    ),
                    350_000,
                ),
                else_=250_000,
            ),
        ),
        AmazonSpyListing.bsr_clothing
        <= case(
            (
                and_(
                    AmazonSpyListing.days_on_market.is_not(None),
                    AmazonSpyListing.days_on_market <= 45,
                ),
                280_000,
            ),
            (AmazonSpyListing.bestseller.is_(True), 250_000),
            else_=150_000,
        ),
    )
    return (
        or_(
            AmazonSpyListing.qualification_bucket.is_(None),
            AmazonSpyListing.qualification_bucket.in_(("eligible", "picked")),
        ),
        or_(
            AmazonSpyListing.fulfillment_class.is_(None),
            AmazonSpyListing.fulfillment_class != "AMAZON_RETAIL",
        ),
        or_(
            AmazonSpyListing.tm_risk.is_(None),
            AmazonSpyListing.tm_risk != "potential_conflict",
        ),
        or_(
            func.coalesce(AmazonSpyListing.full_image_url, "") != "",
            func.coalesce(AmazonSpyListing.thumbnail_url, "") != "",
        ),
        not_(
            and_(
                func.lower(
                    func.coalesce(AmazonSpyListing.full_image_url, AmazonSpyListing.thumbnail_url, "")
                ).like("%.png"),
                not_(
                    func.lower(
                        func.coalesce(AmazonSpyListing.full_image_url, AmazonSpyListing.thumbnail_url, "")
                    ).like("%_cla%")
                ),
                or_(
                    func.lower(
                        func.coalesce(AmazonSpyListing.full_image_url, AmazonSpyListing.thumbnail_url, "")
                    ).like("%/images/i/a1%"),
                    func.lower(
                        func.coalesce(AmazonSpyListing.full_image_url, AmazonSpyListing.thumbnail_url, "")
                    ).like("%/images/i/b1%"),
                ),
            )
        ),
        demand_gate,
        velocity_gate,
    )


def reconcile_stored_amazon_eligibility(
    db: Session,
    *,
    tenant_id: str | None = None,
    ref_dt: datetime | None = None,
) -> dict[str, int]:
    """Re-evaluate existing non-picked `amazon_spy_listings` rows against strict POD & velocity rules."""
    picked_pairs = {
        (t_id, asin)
        for t_id, asin in db.execute(
            select(AmazonSpyPicked.tenant_id, AmazonSpyPicked.listing_key)
        ).all()
    }
    q = select(AmazonSpyListing)
    if tenant_id:
        q = q.where(AmazonSpyListing.tenant_id == tenant_id)
    rows = list(db.scalars(q).all())
    now = ref_dt or utcnow()

    counts = {"checked": 0, "kept_eligible": 0, "routed_later": 0, "demoted_observed": 0}
    for row in rows:
        if (row.tenant_id, row.listing_key) in picked_pairs:
            continue
        counts["checked"] += 1
        resolved_img = (row.full_image_url or "").strip() or (row.thumbnail_url or "").strip()
        bucket, reason = classify_amazon_listing(
            title=row.title,
            brand_name=row.brand_name,
            fulfillment_class=row.fulfillment_class,
            source_kind=row.source_kind,
            occasion_lane=row.occasion_lane,
            tm_risk=row.tm_risk,
            bought_past_month=row.bought_past_month,
            bsr_clothing=row.bsr_clothing,
            days_on_market=row.days_on_market,
            item_reviews=row.item_reviews,
            search_badge=row.search_badge,
            bestseller=bool(row.bestseller),
            has_image=bool(resolved_img),
            image_url=resolved_img,
            ref_dt=now,
        )
        new_phrase = extract_design_phrase(row.title, row.brand_name)
        if new_phrase and not row.design_phrase:
            row.design_phrase = new_phrase
        title_occ = core_occasion_for_title(row.title)
        if title_occ and row.occasion_lane in (None, "", "evergreen"):
            row.occasion_lane = title_occ

        if bucket == "eligible" and row.is_current:
            counts["kept_eligible"] += 1
            if row.qualification_bucket != "eligible":
                row.qualification_bucket = "eligible"
                row.eligibility_gate = reason
        elif bucket == "later" and row.is_current:
            counts["routed_later"] += 1
            if row.qualification_bucket != "later":
                row.qualification_bucket = "later"
                row.eligibility_gate = reason
        else:
            if row.qualification_bucket != "observed":
                row.qualification_bucket = "observed"
                row.eligibility_gate = reason
                counts["demoted_observed"] += 1

    db.commit()
    return counts
