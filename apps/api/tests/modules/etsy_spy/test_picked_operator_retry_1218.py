import pytest
from fastapi import HTTPException
from test_etsy_spy import scenario
from app.modules.etsy_spy import simple_v3 as v3, picked_fleet as pf, internal_review as ir


@pytest.mark.parametrize("key,slot", [("4312930796", 2), ("4514720716", 4), ("4439621448", 2)])
def test_exact_single_use_authorization(scenario, key, slot):
    db = scenario[1]
    tenant = "creative-assets-prod"
    pack, old, child = v3.RETRY_CHILDREN[key, slot]
    main = "a" * 64
    data = dict(slot=slot, pack=pack, source="b"*64, design="c"*64, qa={"1":main},
                visual_passes={"1":main}, operator_retry=child)
    row = pf.record(db,tenant,pf.PLAN,key,data)
    prior = pf.record(db,tenant,pf.SEND,old,dict(listing=key,slot=slot,plan=row.id))
    prior.claimed_by="original-worker"
    db.flush()
    with pytest.raises(HTTPException,match="prior_dispatch"):
        v3.ensure_unsent(db,tenant,row,child)
    record=dict(state="approved",listing=key,slot=slot,pack=pack,prior=old,child=child,
                prior_plan=row.id,prior_worker=prior.claimed_by,main=main,source=data["source"],design=data["design"])
    ack=pf.record(db,tenant,v3.RETRY_ENTITY,child,record)
    assert v3.retry_approval(db,tenant,row,slot) is ack
    assert v3.retry_approval(db,"other",row,slot) is None
    assert v3.retry_approval(db,tenant,row,slot+1) is None
    for wrong in (old,"sg-"+"0"*40):
        with pytest.raises(HTTPException,match="prior_dispatch"):
            v3.ensure_unsent(db,tenant,row,wrong)
    for field,value in (("prior_worker","other"),("main","changed"),("design","changed"),("state","dispatched")):
        ack.payload_json={**record,field:value}
        db.flush()
        assert v3.retry_approval(db,tenant,row,slot,child) is None
    ack.payload_json=dict(record)
    conflict=pf.record(db,tenant,pf.SEND,child,dict(listing="other",slot=1,plan="other"))
    assert v3.retry_approval(db,tenant,row,slot,child) is None
    db.delete(conflict)
    db.flush()
    preview=pf.Job(tenant_id=tenant,entity_id=key,job_type=ir.REVIEW,entity_type="etsy_internal_review",
                   provider_scope="external",provider_key="windows_image_agent",idempotency_key="late-"+key,
                   status="completed",payload_json={"pack_id":pack,"slot":slot})
    db.add(preview)
    db.flush()
    assert v3.retry_approval(db,tenant,row,slot,child) is None
    db.delete(preview)
    db.flush()
    v3.ensure_unsent(db,tenant,row,child)
    assert ack.payload_json["state"]=="dispatched"
    new=pf.record(db,tenant,pf.SEND,child,dict(listing=key,slot=slot,plan=row.id))
    with pytest.raises(HTTPException,match="prior_dispatch"):
        v3.ensure_unsent(db,tenant,row,child)
    assert {j.id for j in db.scalars(pf.rows(tenant,pf.SEND))}=={prior.id,new.id}
    assert prior.payload_json==dict(listing=key,slot=slot,plan=row.id)
