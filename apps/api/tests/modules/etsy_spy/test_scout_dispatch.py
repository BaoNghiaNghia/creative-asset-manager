from datetime import datetime, timezone
from types import SimpleNamespace
from sqlalchemy.dialects import postgresql

def test_stable_dual_routing_and_scope():
    from app.modules.etsy_spy.scout_dispatch import make_plan
    now=datetime(2026,12,18,10,31,tzinfo=timezone.utc)
    rows=[SimpleNamespace(keyword=x, created_at=now, source='manual') for x in ['A','B','C','D']]
    assert make_plan(rows,'other',[]) is None
    p=make_plan(rows,'one',['one','two'])
    q=make_plan(list(reversed(rows)),'two',['one','two'])
    assert p['station']==1 and q['station']==2
    assert {r['keyword']:r['owner'] for r in p['roots']}=={r['keyword']:r['owner'] for r in q['roots']}
    assert {r['owner'] for r in p['roots']}=={1,2}
    assert all(r['batch'] for r in p['roots'])

def test_observed_day_and_filter_before_dedup():
    from app.modules.etsy_spy import router as r
    assert str(r.scout_day(datetime(2026,12,18,22,59,tzinfo=timezone.utc)))=='2026-12-18'
    assert str(r.scout_day(datetime(2026,12,18,23,0,tzinfo=timezone.utc)))=='2026-12-19'
    for query in r._listings_query('tenant-a',q="shirt",pick_state='eligible',tm='LIVE'):
        sql=str(query.compile(dialect=postgresql.dialect()))
        assert 'row_number() OVER (PARTITION BY etsy_spy_listings.tenant_id, etsy_spy_listings.listing_key' in sql
        assert 'eligible_rank' in sql and 'tenant_id' in sql
        assert sql.index('ILIKE') < sql.rindex('eligible_rank')

def test_progress_alerts():
    from app.modules.etsy_spy.scout_dispatch import alert
    assert alert('paused_verification',0,2600,0,0)=='verification'
    assert alert('running',650,1,1,0)=='offline'
    assert alert('running',30,1000,1300,4)=='repeated_error'
    assert alert('running',30,1300,1300,0)=='stalled'
    assert alert('running',10,30,1300,0)=='running'
