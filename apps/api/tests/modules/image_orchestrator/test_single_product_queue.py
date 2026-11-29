"""Single-product queue regression; no live source, renderer or Drive calls."""
from sqlalchemy.orm import Session
from app.modules.image_orchestrator import policy as p
from app.modules.image_orchestrator.model import ImagePack, ImageRole, ImageCommand, ImageUploadIntent
from app.modules.image_orchestrator.commands import command_id
from app.modules.image_orchestrator.single_product_queue import terminal_blocked, another_working_pack
from test_v7_result_flow import env


def mark_hold(db, env, index=0, role=1):
    pack=db.get(ImagePack,(env.identity.tenant,env.ids[index].pack_id))
    row=db.get(ImageRole,(pack.tenant_id,pack.pack_id,role))
    row.status="hold";row.attempts=p.MAX_ROLE_ATTEMPTS;row.attempt_id="old-attempt"
    row.failure_code="independent_qa_rejected"
    db.flush()
    return pack,row


def test_exhausted_hold_does_not_block_next_pack(env):
    with Session(env.eng) as db,db.begin():
        pack,row=mark_hold(db,env)
        assert terminal_blocked(db,pack)
        assert another_working_pack(db,pack.tenant_id) # second pack is still runnable
        mark_hold(db,env,1)
        assert not another_working_pack(db,pack.tenant_id)
        assert row.status=="hold" and row.attempts==p.MAX_ROLE_ATTEMPTS
        assert pack.lease_state is None


def test_exhausted_wave_claims_do_not_block_next_pack(env):
    with Session(env.eng) as db,db.begin():
        pack=db.get(ImagePack,(env.identity.tenant,env.ids[0].pack_id))
        command=db.get(ImageCommand,(pack.tenant_id,command_id(pack.pack_id,1)))
        command.status="hold"
        pack.wave_claims={"1":p.MAX_WAVE_CLAIMS,"2":0}
        db.flush()
        assert terminal_blocked(db,pack)
        role=db.get(ImageRole,(pack.tenant_id,pack.pack_id,1))
        assert role.status=="pending" and role.attempts==0
        role.status="dispatch_uncertain";db.flush()
        assert not terminal_blocked(db,pack)


def test_runnable_and_nonexhausted_hold_still_block(env):
    with Session(env.eng) as db,db.begin():
        pack,row=mark_hold(db,env)
        row.attempts=1;db.flush()
        assert not terminal_blocked(db,pack)
        assert another_working_pack(db,pack.tenant_id)
        row.status="pending";row.attempts=0;db.flush()
        assert not terminal_blocked(db,pack)


def test_uncertain_role_blocks_even_with_exhausted_hold(env):
    with Session(env.eng) as db,db.begin():
        pack,row=mark_hold(db,env)
        other=db.get(ImageRole,(pack.tenant_id,pack.pack_id,2))
        for status in ("dispatch_uncertain","upload_pending","reconcile_required"):
            other.status=status;db.flush()
            assert not terminal_blocked(db,pack)


def test_lease_or_claim_blocks(env):
    with Session(env.eng) as db,db.begin():
        pack,row=mark_hold(db,env)
        pack.lease_state={"expires_at":1};db.flush()
        assert not terminal_blocked(db,pack)
        pack.lease_state=None
        command=db.get(ImageCommand,(pack.tenant_id,command_id(pack.pack_id,1)))
        command.status="claimed";db.flush()
        assert not terminal_blocked(db,pack)


def test_pending_upload_intent_blocks(env):
    with Session(env.eng) as db,db.begin():
        pack,row=mark_hold(db,env)
        intent=ImageUploadIntent(tenant_id=pack.tenant_id,pack_id=pack.pack_id,
            role=2,attempt_id="pending-upload",epoch=1,image_sha256="a"*64,
            qa_receipt_id="b"*64,width=1600,height=1600,status="pending")
        db.add(intent);db.flush()
        assert not terminal_blocked(db,pack)
        intent.status="reconcile_required";db.flush()
        assert not terminal_blocked(db,pack)
        intent.status="verified";db.flush()
        assert terminal_blocked(db,pack)


def test_spent_repair_budget_is_respected(env):
    with Session(env.eng) as db,db.begin():
        pack,row=mark_hold(db,env)
        repair={"protocol":p.REPAIR_PROTOCOL,"roles":{"1":{"repairAttemptId":None}}}
        pack.ack_state={p.REPAIR_METADATA_KEY:repair};db.flush()
        assert not terminal_blocked(db,pack)
        repair={"protocol":p.REPAIR_PROTOCOL,"roles":{"1":{"repairAttemptId":"spent"}}}
        pack.ack_state={p.REPAIR_METADATA_KEY:repair};db.flush()
        assert terminal_blocked(db,pack)
