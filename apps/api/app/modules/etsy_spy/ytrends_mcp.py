"""Read-only YTuong YTrends Etsy keyword context for manually queued Picked drafts.

YTrends indexes a subset of Etsy listings, NOT TikTok Shop search. Never
represent the market snapshot or seller counts as TikTok Shop metrics.
No per-listing images, tenant IDs or credentials are sent to the MCP server.
"""
from __future__ import annotations

import json
import math
import re
import threading
import time
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

MCP_URL = "https://mcp.trends.ytuong.ai/mcp"
SOURCE = "trends.ytuong.ai"
MAX_RESPONSE_BYTES = 96_000
CACHE_LIMIT = 256
CACHE_VALID_SECONDS = 6 * 60 * 60
CACHE_NO_DATA_SECONDS = 20 * 60
CACHE_FAILURE_SECONDS = 90
_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_CACHE_LOCK = threading.Lock()
_GARMENT_SUFFIX = re.compile(
    r"\s+(?:(?:t[ -]?shirt|shirt|tee|sweatshirt|sweater|hoodie|pullover|"
    r"long sleeve|crewneck)s?)\s*$", re.IGNORECASE
)
_SAFE_KEYWORD = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9 '&/\-]{0,100}$")


_SELLER_BRANDS = re.compile(r"\b(?:comfort\s+colors?|gildan)\b", re.IGNORECASE)
_FIRST_GARMENT = re.compile(
    r"\b(?:t[ -]?shirts?|shirts?|tees?|sweatshirts?|sweaters?|hoodies?|"
    r"pullovers?|crewnecks?)\b", re.IGNORECASE
)


def research_query(title: str) -> str:
    """Safe, short artwork phrase; never search long Etsy titles or blank brands."""
    if (not isinstance(title, str) or re.search(r"[\x00-\x1f\x7f]", title)
            or chr(92) in title):
        return ""
    # Seller punctuation and registered-trademark marks are not artwork keywords.
    phrase = title.replace("\u00ae", " ").replace("\u2122", " ").replace("\u2019", "'")
    phrase = re.split(r"[,|;:\n\r]", phrase, maxsplit=1)[0]
    phrase = _SELLER_BRANDS.sub(" ", phrase)
    phrase = re.sub(r"[^A-Za-z0-9 '&/\-]", " ", phrase)
    phrase = re.sub(r"\s+", " ", phrase).strip(" -")
    match = _FIRST_GARMENT.search(phrase)
    if match and len(phrase[:match.start()].strip(" -")) >= 3:
        phrase = phrase[:match.start()].strip(" -")
    for _ in range(2):
        shortened = _GARMENT_SUFFIX.sub("", phrase).strip(" -")
        if shortened == phrase or len(shortened) < 3:
            break
        phrase = shortened
    if len(phrase) > 70:
        phrase = " ".join(phrase.split()[:8])[:70].strip(" -")
    if not _SAFE_KEYWORD.fullmatch(phrase) or not 3 <= len(phrase) <= 100:
        return ""
    return phrase.casefold()


def empty_evidence(query: str, status: str = "unavailable") -> dict:
    return {
        "status": status,
        "source": SOURCE,
        "marketplace": "etsy",
        "query": query,
        "as_of_date": None,
        "median_data_age_days": None,
        "total_listings": None,
        "total_sellers": None,
        "competition_level": None,
        "opportunity_score": None,
        "dataset_note": "Indexed Etsy subset; not TikTok Shop search data.",
    }


def _number(value: Any, *, integer: bool = False, ceiling: float = 100_000_000):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number < 0 or number > ceiling:
        return None
    return int(number) if integer else round(number, 2)


def normalize_research(payload: Any, keyword: str) -> dict:
    """Only a small, typed, provenance-aware portion of provider data is stored."""
    if not isinstance(payload, dict) or payload.get("source") != SOURCE:
        return empty_evidence(keyword)
    snapshot = payload.get("snapshot") if isinstance(payload.get("snapshot"), dict) else {}
    stamp = snapshot.get("as_of_date")
    if not isinstance(stamp, str):
        stamp = None
    else:
        try:
            stamp = date.fromisoformat(stamp).isoformat()
        except ValueError:
            stamp = None
    if not stamp:
        # A real source without a usable snapshot is not verified market evidence.
        return empty_evidence(keyword)
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    stats = data.get("stats") if isinstance(data.get("stats"), dict) else None
    evidence = empty_evidence(keyword, "connected" if stats else "no_data")
    evidence["as_of_date"] = stamp
    evidence["median_data_age_days"] = _number(
        snapshot.get("median_data_age_days"), integer=True, ceiling=36500)
    if not stats:
        return evidence
    evidence["total_listings"] = _number(stats.get("total_listings"), integer=True)
    evidence["total_sellers"] = _number(stats.get("total_sellers"), integer=True)
    level = stats.get("competition_level")
    if isinstance(level, str) and re.fullmatch(r"[a-zA-Z _-]{2,35}", level):
        evidence["competition_level"] = level
    evidence["opportunity_score"] = _number(stats.get("opportunity_score"), ceiling=100)
    return evidence


def _mcp_body(response: httpx.Response) -> dict:
    if len(response.content) > MAX_RESPONSE_BYTES:
        raise ValueError("oversized_mcp_response")
    raw = response.text
    if raw.lstrip().startswith("event:") or raw.lstrip().startswith("data:"):
        events = [line[5:].strip() for line in raw.splitlines() if line.startswith("data:")]
        raw = next((event for event in events if event.startswith("{")), "{}")
    message = json.loads(raw)
    if not isinstance(message, dict) or message.get("error"):
        raise ValueError("invalid_mcp_envelope")
    result = message.get("result")
    if not isinstance(result, dict) or result.get("isError"):
        raise ValueError("mcp_tool_failed")
    if isinstance(result.get("structuredContent"), dict):
        return result["structuredContent"]
    for part in result.get("content") or []:
        if isinstance(part, dict) and part.get("type") == "text":
            document = json.loads(part.get("text") or "")
            if isinstance(document, dict):
                return document
    raise ValueError("missing_mcp_tool_result")


def _retry_after_seconds(response: httpx.Response) -> int | None:
    value = response.headers.get("Retry-After", "").strip()
    if not value:
        return None
    try:
        if value.isdigit():
            return int(value)
        target = parsedate_to_datetime(value)
        if target.tzinfo is None:
            target = target.replace(tzinfo=timezone.utc)
        return max(0, math.ceil((target - datetime.now(timezone.utc)).total_seconds()))
    except (ValueError, TypeError, OverflowError):
        return None


async def research_etsy_keyword(
    title: str, *, enabled: bool = True, bearer_token: str = "",
    timeout_seconds: float = 8.0, transport: httpx.AsyncBaseTransport | None = None,
    raw_query: bool = False, force_refresh: bool = False,
    client: httpx.AsyncClient | None = None, diagnostics: bool = False,
) -> dict:
    """One bounded MCP call, with short failure caching; failures never block Gemini."""
    query = title.casefold().strip() if raw_query and _SAFE_KEYWORD.fullmatch(title) else research_query(title)
    if not enabled or not query:
        return empty_evidence(query, "disabled" if not enabled else "no_data")
    # Cached data is public, but auth-backed and anonymous views never share keys.
    cache_key = ("authenticated:" if bearer_token else "public:") + query
    if transport is None and not force_refresh:
        with _CACHE_LOCK:
            entry = _CACHE.get(cache_key)
            if entry and entry[0] > time.monotonic():
                return dict(entry[1])
    outcome = empty_evidence(query)
    diagnostic = {}
    try:
        headers = {"Accept": "application/json, text/event-stream",
                   "Content-Type": "application/json"}
        if bearer_token:
            headers["Authorization"] = "Bearer " + bearer_token
        request_body = {
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "ytrends_research_keyword", "arguments": {
                "keyword": query, "ltype": "physical", "response_format": "concise",
            }},
        }
        if client is not None:
            response = await client.post(MCP_URL, headers=headers, json=request_body)
        else:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(timeout_seconds, connect=min(timeout_seconds, 3.0)),
                transport=transport, trust_env=False, follow_redirects=False,
            ) as owned_client:
                response = await owned_client.post(MCP_URL, headers=headers, json=request_body)
        response.raise_for_status()
        outcome = normalize_research(_mcp_body(response), query)
        if outcome["status"] == "unavailable" or (
                outcome["status"] == "connected" and type(outcome["total_listings"]) is not int):
            diagnostic = {"failure": "unverified_response"}
    except httpx.HTTPStatusError as exc:
        diagnostic = {"failure": "http_" + str(exc.response.status_code),
                      "retry_after_seconds": _retry_after_seconds(exc.response)}
    except httpx.TimeoutException:
        diagnostic = {"failure": "timeout"}
    except httpx.HTTPError:
        diagnostic = {"failure": "transport"}
    except (ValueError, TypeError, KeyError):
        # Never expose remote error bodies or credentials.
        diagnostic = {"failure": "invalid_mcp_response"}
    if transport is None:
        ttl = (CACHE_VALID_SECONDS if outcome["status"] == "connected" else
               CACHE_NO_DATA_SECONDS if outcome["status"] == "no_data" else
               CACHE_FAILURE_SECONDS)
        with _CACHE_LOCK:
            if len(_CACHE) >= CACHE_LIMIT:
                oldest = min(_CACHE, key=lambda key: _CACHE[key][0])
                _CACHE.pop(oldest, None)
            # Do not let a temporary refresh outage displace cached source-backed
            # metrics for subsequent regular reads.
            old = _CACHE.get(cache_key)
            if not (outcome["status"] == "unavailable" and old
                    and old[1].get("status") == "connected"
                    and old[0] > time.monotonic()):
                _CACHE[cache_key] = (time.monotonic() + ttl, dict(outcome))
    if diagnostics and diagnostic:
        return {**outcome, "_diagnostic": diagnostic}
    return outcome


def keyword_variants(title: str) -> list[str]:
    """Bounded related garment queries; candidate terms are NOT market facts."""
    core = research_query(title)
    if not core:
        return []
    lower_title = title.casefold()
    # Professional apparel queries need buyer-intent synonyms, not five
    # near-duplicates of the seller's first generic noun phrase.
    if ("occupational therapy" in lower_title or
            "occupational therapist" in lower_title or
            re.search(r"\bota\b", lower_title)):
        return [
            "ota shirt",
            "occupational therapy shirt",
            "occupational therapist shirt",
            "occupational therapy gift",
            "occupational therapy sweatshirt",
        ]
    variants = [core]
    garment = next((g for g in ("sweatshirt", "crewneck", "hoodie", "shirt")
                    if re.search(r"\b" + g + r"\b", title, re.IGNORECASE)), "sweatshirt")
    variants.append(f"{core} {garment}")
    if garment == "sweatshirt":
        variants.append(f"{core} crewneck")
    else:
        variants.append(f"{core} sweatshirt")
    if "santa" in lower_title:
        variants.extend([f"santa {garment}", "christmas sweatshirt"])
    elif "christmas" in lower_title or "xmas" in lower_title or "nutcracker" in lower_title:
        variants.extend([f"christmas {garment}", "christmas crewneck"])
    elif "valentine" in lower_title or "heart" in lower_title:
        variants.extend([f"valentine {garment}", "valentine sweatshirt"])
    elif "birthday" in lower_title:
        variants.extend([f"birthday {garment}", "birthday shirt"])
    else:
        # Shorter grounded synonym searches are preferable to invented
        # marketing prefixes ("vintage ...", "retro ...") on every product.
        tokens = core.split()
        core_short = " ".join(tokens[:3]) if len(tokens) > 3 else core
        variants.extend([f"{core_short} {garment}", f"{core_short} sweatshirt"])
    return list(dict.fromkeys(q for q in variants
                              if 3 <= len(q) <= 100 and _SAFE_KEYWORD.fullmatch(q)))[:5]


async def research_etsy_keyword_set(title: str, **options: Any) -> dict:
    """Query up to five bounded variants; preserve single-result API fields."""
    queries = keyword_variants(title)
    if not queries:
        return empty_evidence("", "no_data")
    # Sequential; bulk callers may provide a run-scoped exact keyword resolver.
    resolver = options.pop("keyword_resolver", None)
    results = [await resolver(q) if resolver is not None else
               await research_etsy_keyword(q, raw_query=True, **options) for q in queries]
    return assemble_keyword_evidence(queries, results)


def assemble_keyword_evidence(queries: list[str], results: list[dict]) -> dict:
    if not queries:
        return empty_evidence("", "no_data")
    # Primary metrics must describe the SAME keyword as primary.query. The old
    # fallback copied the totals of a later successful keyword but retained
    # the first (unavailable) query, which made the UI misleading.
    preferred = next((index for index, row in enumerate(results)
                      if row["status"] == "connected"
                      and type(row.get("total_listings")) is int), None)
    if preferred is None:
        preferred = next((index for index, row in enumerate(results)
                          if row["status"] == "connected"), None)
    if preferred is None:
        preferred = next((index for index, row in enumerate(results)
                          if row["status"] == "no_data"), 0)
    primary = dict(results[preferred])
    primary["query"] = queries[preferred]
    primary["keywords"] = [
        {"keyword": query, "status": row["status"],
         "listings": row.get("total_listings"),
         "competition": row.get("competition_level"),
         "as_of_date": row.get("as_of_date")}
        for query, row in zip(queries, results)
    ]
    primary["refreshed_at"] = datetime.now(timezone.utc).isoformat()
    return primary


def _verified_keyword(row: Any) -> bool:
    return (isinstance(row, dict) and row.get("status") == "connected"
            and type(row.get("listings")) is int
            and isinstance(row.get("as_of_date"), str)
            and bool(row["as_of_date"]))


def verified_keyword_count(evidence: Any) -> int:
    """Count provider-backed Etsy metrics, never candidate words or null values."""
    rows = evidence.get("keywords") if isinstance(evidence, dict) else None
    return sum(_verified_keyword(row) for row in rows or []
               if isinstance(row, dict))


def source_backed_keyword_count(evidence: Any) -> int:
    """A no-data snapshot is evidence; an unavailable placeholder is not."""
    if (not isinstance(evidence, dict) or evidence.get("source") != SOURCE
            or evidence.get("marketplace") != "etsy"):
        return 0
    rows = evidence.get("keywords")
    if not isinstance(rows, list):
        return 0
    return sum(1 for row in rows if isinstance(row, dict) and (
        _verified_keyword(row) or (
            row.get("status") == "no_data"
            and isinstance(row.get("as_of_date"), str)
            and bool(row["as_of_date"])
        )
    ))


def merge_keyword_evidence(previous: dict | None, refreshed: dict) -> dict:
    """Keep valid source-backed rows when refreshed MCP calls intermittently fail.

    The order and identity of candidates follow the NEW query set. No data is
    fabricated; a previous metric can survive only for the SAME keyword and
    retains its original snapshot date.
    """
    if not isinstance(previous, dict) or previous.get("source") != SOURCE:
        return refreshed
    old_rows = previous.get("keywords")
    new_rows = refreshed.get("keywords")
    if not isinstance(new_rows, list) or not new_rows:
        return {**previous, "last_checked_at": datetime.now(timezone.utc).isoformat(),
                "last_refresh_status": refreshed.get("status", "unavailable")}
    lookup = {
        row.get("keyword"): row for row in old_rows or []
        if isinstance(row, dict) and isinstance(row.get("keyword"), str)
    }
    merged_rows = []
    for row in new_rows:
        if not isinstance(row, dict):
            continue
        old = lookup.get(row.get("keyword"))
        if _verified_keyword(old) and (
            not _verified_keyword(row)
            or old["as_of_date"] > row["as_of_date"]
        ):
            merged_rows.append(dict(old))
        else:
            merged_rows.append(dict(row))
    if not merged_rows:
        return previous
    verified = [row for row in merged_rows if _verified_keyword(row)]
    if not verified and any(_verified_keyword(row) for row in old_rows or []):
        # Every candidate failed this round, or the query set changed without
        # yielding evidence. Keep the last verified research until a valid
        # replacement exists; never downgrade data solely on provider failure.
        return {**previous, "last_checked_at": datetime.now(timezone.utc).isoformat(),
                "last_refresh_status": refreshed.get("status", "unavailable")}
    result = {**refreshed, "keywords": merged_rows}
    representative = verified[0] if verified else next(
        (row for row in merged_rows if row.get("status") == "no_data"),
        merged_rows[0],
    )
    if (representative.get("keyword") != refreshed.get("query")
            or representative.get("listings") != refreshed.get("total_listings")
            or representative.get("as_of_date") != refreshed.get("as_of_date")):
        # Aggregate fields must match the representative query and exact
        # snapshot. Older rows do not carry seller counts, so explicitly
        # drop seller totals from a different source snapshot.
        result.update({
            "query": representative.get("keyword", ""),
            "total_listings": representative.get("listings"),
            "total_sellers": None,
            "competition_level": representative.get("competition"),
            "as_of_date": representative.get("as_of_date"),
            "opportunity_score": None,
        })
    result["status"] = ("connected" if verified else
                        "no_data" if any(row.get("status") == "no_data"
                                         for row in merged_rows) else "unavailable")
    result["last_checked_at"] = datetime.now(timezone.utc).isoformat()
    result["last_refresh_status"] = refreshed.get("status", "unavailable")
    return result


def prompt_context(evidence: dict) -> str:
    """Only bounded typed data enters the model prompt; no provider free text."""
    if evidence.get("status") != "connected":
        return "\nYTrends Etsy research: no verified market evidence for this keyword."
    rows = {
        "source": SOURCE, "marketplace": "Etsy (not TikTok Shop)",
        "keyword": evidence.get("query"), "snapshot_as_of": evidence.get("as_of_date"),
        "median_data_age_days": evidence.get("median_data_age_days"),
        "indexed_listings": evidence.get("total_listings"),
        "indexed_sellers": evidence.get("total_sellers"),
        "keyword_candidates": [
            {"query": row.get("keyword"), "indexed_listings": row.get("listings"),
             "competition": row.get("competition")}
            for row in (evidence.get("keywords") or [])[:5]
            if isinstance(row, dict)
        ],
    }
    return (
        "\nYTrends EVIDENCE (read-only Etsy snapshot, NOT TikTok Shop search): "
        + json.dumps(rows, ensure_ascii=True)
        + "\nUse it only to understand audience/occasion relevance. "
        "Do not claim TikTok keyword volume, ranking, demand, conversion, "
        "sales or marketplace endorsements. The photo remains authoritative."
    )
