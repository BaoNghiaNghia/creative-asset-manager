"""Future Occasion V2 SQL fixture contract. SELECT-only; never create tables."""
from datetime import datetime, timezone
from sqlalchemy import select, literal, union_all, create_engine
from app.modules.etsy_spy.future_occasion import future_occasion_condition
from app.modules.etsy_spy.model import EtsySpyListing, EtsySpyKeyword

def run_contract(db, gate, listing, keyword):
    def rows_cte(rows, model, fields):
        branches = [select(*(literal(r.get(k),type_=model.__table__.c[k].type).label(k) for k in fields)) for r in rows]
        return union_all(*branches).cte()
    k0={"tenant_id":"fixture-tenant","agent_id":"fixture-agent","source_session_id":"fixture-session"}
    roots=[
        dict(k0,node_id="v",keyword="valentine shirt",parent_id=None,depth=0),
        dict(k0,node_id="f",keyword="super bowl shirt",parent_id=None,depth=0),
        dict(k0,node_id="o",keyword="generic shirt",parent_id=None,depth=0),
        dict(k0,node_id="c",keyword="valentine goose shirt",parent_id="v",depth=1),
        dict(k0,node_id="d",keyword="ambiguous tee",parent_id="v",depth=1),
        dict(k0,node_id="e",keyword="ambiguous tee",parent_id="o",depth=1),
        dict(k0,node_id="a",keyword="mixed heart tee",parent_id="v",depth=1),
        dict(k0,node_id="b",keyword="mixed heart tee",parent_id="f",depth=1),
        dict(k0,node_id="z",keyword="orphan tee",parent_id="absent",depth=1),
        dict(k0,node_id="x",keyword="other agent tee",agent_id="other-agent",parent_id="v",depth=1),
    ]
    day=lambda month,day,year=2026:datetime(year,month,day,tzinfo=timezone.utc)
    common=dict(k0,keyword="valentine shirt",title="Valentine Heart Shirt",views24h=6,in_carts=None,
                observed_at=day(12,10),source_kind="search",has_search=True,has_shop=False,
                source_shop_url=None,shop_position=None,metadata_json={})
    shop=dict(source_kind="shop",has_search=False,has_shop=True,source_shop_url="https://www.etsy.com/shop/ExampleShop")
    cases=[
        ("valentine",{},True),
        ("legacy football",dict(keyword="super bowl shirt",title="Football Tee"),True),
        ("descendant",dict(keyword="valentine goose shirt"),True),
        ("no demand",dict(views24h=5,in_carts=19),False),
        ("unknown demand",dict(views24h=None,in_carts=None),False),
        ("carts only",dict(views24h=None,in_carts=20),True),
        ("ordinary root",dict(keyword="generic shirt"),False),
        ("missing root",dict(keyword="unregistered valentine shirt"),False),
        ("ambiguous",dict(keyword="ambiguous tee"),False),
        ("mixed cohorts",dict(keyword="mixed heart tee"),False),
        ("orphan",dict(keyword="orphan tee"),False),
        ("other tenant",dict(tenant_id="other-tenant"),False),
        ("other agent",dict(agent_id="other-agent"),False),
        ("other session",dict(source_session_id="other-session"),False),
        ("wrong title",dict(title="Generic Plain Shirt"),False),
        ("digital",dict(title="Valentine Shirt SVG Digital Download"),False),
        ("custom",dict(title="Custom Valentine Shirt"),False),
        ("pre-policy Valentine",dict(observed_at=day(12,9)),False),
        ("legacy V1 retained",dict(keyword="super bowl shirt",observed_at=day(12,9)),True),
        ("last occasion day",dict(observed_at=day(2,14,2027)),True),
        ("after occasion",dict(observed_at=day(2,15,2027)),False),
        ("unknown date",dict(observed_at=None),False),
        ("next Valentine year",dict(observed_at=day(12,10,2027)),True),
        ("unknown next NFL",dict(keyword="super bowl shirt",observed_at=day(12,10,2027)),False),
        ("wrong source",dict(source_kind="other"),False),
        ("source flag missing",dict(has_search=False),False),
        ("shop position 22",dict(shop,shop_position=22),True),
        ("shop invalid position",dict(shop,shop_position=513),False),
        ("shop missing provenance",dict(shop,source_shop_url=None,shop_position=1),False),
        ("shop invalid host",dict(shop,source_shop_url="https://etsy.com.evil.test/shop/ExampleShop",shop_position=1),False),
        ("shop reviewed source",dict(shop,metadata_json={"shopReviewDiscovery":{"version":1,"page":3,"stars":5}}),True),
        ("shop invalid review stars",dict(shop,metadata_json={"shopReviewDiscovery":{"version":1,"page":3,"stars":3}}),False),
    ]
    k_cte=rows_cte(roots,keyword,tuple(roots[0]))
    samples=[dict(common,**patch,listing_key=str(i)) for i,(_,patch,_) in enumerate(cases)]
    l_cte=rows_cte(samples,listing,tuple(samples[0]))
    stmt=select(l_cte.c.listing_key,gate(l_cte.c,k_cte).label("qualified")).select_from(l_cte)
    result={int(i):bool(v) for i,v in db.execute(stmt)}
    failed=[(name,expected,result.get(i)) for i,(name,_,expected) in enumerate(cases) if result.get(i)!=expected]
    assert not failed,failed
    return {"cases":len(cases),"passed":len(cases),"failures":failed}

def test_future_occasion_select_only_contract():
    # CI uses a transient SQL interpreter, no tables, schema or persistent
    # test database. The same SELECT-only contract was exercised on live
    # PostgreSQL in an explicitly read-only transaction before rollout.
    engine = create_engine("sqlite://")
    try:
        with engine.connect() as db:
            report = run_contract(db, future_occasion_condition, EtsySpyListing, EtsySpyKeyword)
            assert report["passed"] == 32
    finally:
        engine.dispose()
