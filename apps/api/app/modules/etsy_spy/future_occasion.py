"""CAM read projection for the Windows Scout Future Occasion V2 contract.

Require persisted tenant/agent/session keyword lineage, observation-time
seasonality and source-owned demand. No migration or badge rewriting.
"""
from datetime import datetime, timezone
from sqlalchemy import and_, case, func, literal, not_, or_, select, tuple_
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql.functions import FunctionElement
from sqlalchemy.types import String

LEGACY_ROOTS = (
    "super bowl shirt", "super bowl valentines shirt", "super bowl valentines",
    "football valentines shirt", "funny football valentine shirt", "football heart shirt",
    "football valentine coquette shirt", "game day valentines shirt",
    "football is my valentine shirt", "football valentine couples shirts",
    "football heart bow shirt", "big game party shirt", "football girlfriend shirt",
)
VALENTINE_ROOTS = tuple(s.lower() for s in (
    "Coquette Valentine's Day Heart Bow Sweatshirt", "Heart Valentine Sweatshirt",
    "Valentine Patchwork Heart Shirt", "Valentines Day Teacher T-Shirt",
    "valentine shirt", "valentine sweatshirt", "Floral Heart Bouquet Valentine Shirt",
    "Galentine Social Club Shirt", "Puzzle Valentine Couples Shirts", "Retro Valentines Sweatshirt",
    "Be Mine Valentine Sweatshirt", "Teacher Valentines Sweatshirt", "Valentine Dachshund Shirt",
    "Valentine Heart Bouquet Sweatshirt", "Dog Is My Valentine Shirt", "Funny Valentine Goose Shirt",
    "Jesus Is My Valentine Shirt", "Retro Valentine Sweatshirt", "Cute Valentine Beagle Sweatshirt",
    "Doodle Valentine Shirt", "Jesus Is My Valentine T-Shirt", "Valentine Dog Lover Shirt",
))
CUTOFF = datetime(2026, 12, 10, tzinfo=timezone.utc)
SUPER_BOWL_END = datetime(2027, 2, 15, tzinfo=timezone.utc)


class _UTCMonthDay(FunctionElement):
    type = String()
    inherit_cache = True


@compiles(_UTCMonthDay, "postgresql")
def _pg_month_day(element, compiler, **kw):
    value = compiler.process(list(element.clauses)[0], **kw)
    return "to_char(timezone('UTC', " + value + "), 'MM-DD')"


@compiles(_UTCMonthDay, "sqlite")
def _sqlite_month_day(element, compiler, **kw):
    value = compiler.process(list(element.clauses)[0], **kw)
    return "strftime('%m-%d', " + value + ")"


def _word(body, normalized=False):
    # Explicit ASCII boundaries are portable across PostgreSQL and SQLite.
    chars = "a-z0-9" if normalized else "a-z0-9_"
    return "(^|[^" + chars + "])(?:" + body + ")([^" + chars + "]|$)"


def _apparel(title):
    value = func.lower(func.coalesce(title, ""))
    apparel = r"t[\s-]?shirts?|tees?|shirts?|hoodies?|sweatshirts?|sweat[\s-]?shirts?|crew[\s-]?necks?|pullovers?|tank[\s-]?tops?|crop[\s-]?tops?"
    digital = r"svg|png|jpe?g|pdf|eps|dxf|dtf|clip[\s-]?art|mock[\s-]?ups?|sublimation|transfers?|printables?|digital[\s-]?(?:downloads?|files?|art)|instant[\s-]?downloads?|downloadable|cut[\s-]?files?|sewing[\s-]?patterns?"
    non_apparel = r"stickers?|mugs?|posters?|wall[\s-]?art|canvas[\s-]?prints?|tumblers?|keychains?"
    return and_(value.regexp_match(_word(apparel)), not_(value.like("%custom%")),
                not_(value.regexp_match(_word(digital))),
                not_(value.regexp_match(_word(non_apparel))))


def _valentine(title):
    value = func.lower(func.coalesce(title, ""))
    explicit = (
        r"galentines?|valentines?|cupids?|single[^a-z0-9]+awareness[^a-z0-9]+day|"
        r"conversation[^a-z0-9]+hearts?|candy[^a-z0-9]+hearts?|xoxo|xo[^a-z0-9]+xo|"
        r"be[^a-z0-9]+mine|(?:february|feb)[^a-z0-9]+14(?:th)?|14(?:th)?[^a-z0-9]+(?:february|feb)|"
        r"v[^a-z0-9]+day|love[^a-z0-9]+bugs?|i[^a-z0-9]+love[^a-z0-9]+you|"
        r"love[^a-z0-9]+you[^a-z0-9]+more|love[^a-z0-9]+is[^a-z0-9]+in[^a-z0-9]+the[^a-z0-9]+air|"
        r"kiss[^a-z0-9]+me|heart[^a-z0-9]+breaker|heartbreaker|love[^a-z0-9]+letters?|sweethearts?"
    )
    return or_(value.regexp_match(_word(explicit, True)),
               and_(value.regexp_match(_word("hearts?", True)),
                    value.regexp_match(_word("bow|bows|coquette|lace|pink|red|candy|love|kisses", True))))

def _scope_pairs(k):
    key = func.lower(func.trim(k.c.keyword))
    # Recursive UNION terminates even if input contains malformed cycles.
    nodes = select(
        k.c.tenant_id, k.c.agent_id, k.c.source_session_id, k.c.node_id, k.c.keyword,
        case((key.in_(LEGACY_ROOTS), literal("legacy")), else_=literal("valentine")).label("cohort"),
    ).where(k.c.parent_id.is_(None), k.c.depth == 0,
            key.in_(LEGACY_ROOTS + VALENTINE_ROOTS)).cte(recursive=True)
    child = k.alias()
    nodes = nodes.union(select(
        child.c.tenant_id, child.c.agent_id, child.c.source_session_id,
        child.c.node_id, child.c.keyword, nodes.c.cohort,
    ).select_from(child.join(nodes, and_(
        child.c.tenant_id == nodes.c.tenant_id, child.c.agent_id == nodes.c.agent_id,
        child.c.source_session_id == nodes.c.source_session_id, child.c.parent_id == nodes.c.node_id,
    ))))
    # Every alias in the same source identity must prove the same cohort.
    return select(
        k.c.tenant_id, k.c.agent_id, k.c.source_session_id, k.c.keyword,
        func.min(nodes.c.cohort).label("cohort"),
    ).select_from(k.outerjoin(nodes, and_(
        k.c.tenant_id == nodes.c.tenant_id, k.c.agent_id == nodes.c.agent_id,
        k.c.source_session_id == nodes.c.source_session_id, k.c.node_id == nodes.c.node_id,
    ))).group_by(k.c.tenant_id, k.c.agent_id, k.c.source_session_id, k.c.keyword).having(
        func.count(k.c.node_id) == func.count(nodes.c.node_id),
        func.count(func.distinct(nodes.c.cohort)) == 1,
    ).cte()


def future_occasion_pairs(keyword_table):
    return _scope_pairs(keyword_table)


def future_occasion_condition(listing, keyword_table, *, source=None, pairs=None):
    l = listing
    if pairs is None:
        pairs = _scope_pairs(keyword_table)
    identity = tuple_(l.tenant_id, l.agent_id, l.source_session_id, l.keyword)

    def in_cohort(cohort):
        return identity.in_(select(pairs.c.tenant_id, pairs.c.agent_id,
            pairs.c.source_session_id, pairs.c.keyword).where(pairs.c.cohort == cohort))

    # Historic V1 observations stay qualified; new V2 evidence uses UTC
    # observation date, not today's date. No unverified NFL dates are guessed.
    md = _UTCMonthDay(l.observed_at)
    legacy = and_(in_cohort("legacy"), or_(l.observed_at.is_(None),
                  l.observed_at < CUTOFF,
                  and_(l.observed_at >= CUTOFF, l.observed_at < SUPER_BOWL_END)))
    valentine = and_(in_cohort("valentine"), l.observed_at >= CUTOFF,
                     or_(md >= "11-17", md <= "02-14"), _valentine(l.title))
    search = and_(l.source_kind == "search", l.has_search.is_(True))
    discovery = l.metadata_json["shopReviewDiscovery"]
    review = and_(discovery["version"].as_integer() == 1,
                  discovery["page"].as_integer().between(1, 10000),
                  discovery["stars"].as_integer().in_((4, 5)))
    shop_url = func.coalesce(l.source_shop_url, "").regexp_match(
        r"^https://(?:www[.])?etsy[.]com/shop/[A-Za-z0-9_-]{3,100}(?:[/?#].*)?$")
    shop = and_(l.source_kind == "shop", l.has_shop.is_(True), shop_url,
                or_(l.shop_position.between(1, 512), review))
    source_gate = search if source == "search" else shop if source == "shop" else or_(search, shop)
    return and_(or_(l.views24h > 5, l.in_carts >= 20), source_gate,
                _apparel(l.title), or_(legacy, valentine))
