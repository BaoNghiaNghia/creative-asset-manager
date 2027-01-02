"""Operator canary. Preview one front/back pair, then submit only its first draft Main."""
import argparse
import json

from sqlalchemy import text

from app.core.database import SessionLocal
from app.modules.etsy_spy import multi_print as mp, print_review as pr, picked_fleet as pf


def preview(db, key, sku):
    t = pr.TENANT
    pf.require(pf.ID.fullmatch(key) and sku in {"C1717", "G180", "G185", "G500"}, "invalid_scope")
    a = mp.eligible(db, t, key, sku)
    pf.require(not mp.row_for(db, t, key, sku), "existing_draft")
    views = mp.shape(a, [v["id"] for v in a["views"]])
    pf.require(a["state"] == "review" and a["reasons"] == ["multiple_positions"]
               and a["placement"] == "front" and [v["position"] for v in views] == ["front","back"]
               and a["shade"] and views[0]["group"] and all(v["verified"] for v in views)
               and views[0]["variant"] == views[1]["variant"], "check_pair")
    proof = pr.digest(["main-only-v2", t, key, sku, a["version"], [v["id"] for v in views]])
    return a, views, proof


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("listing")
    p.add_argument("garment")
    p.add_argument("--submit-main", metavar="PREVIEW_DIGEST")
    args = p.parse_args()
    key, sku = args.listing, args.garment
    with SessionLocal() as db:
        if args.submit_main is None:
            db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        db.execute(text("SET LOCAL lock_timeout='3s'"))
        db.execute(text("SET LOCAL statement_timeout='12s'"))
        a, views, proof = preview(db, key, sku)
        result = dict(listing=key, garment=sku, shade=a["shade"], group=views[0]["group"],
                      sides=[v["position"] for v in views], proof=proof)
        if args.submit_main is not None:
            pf.require(proof == args.submit_main, "preview_changed")
            # The standard application operation rechecks the version and empty batch
            # under the fleet lock. No approval, replacement, retry or continuation.
            request = mp.RequestDraft(action="create", version=a["version"], positions=[v["id"] for v in views])
            draft = mp.change(db, pr.TENANT, key, sku, request, "ops:picked_multi_print")
            result.update(state=draft["state"], slot=draft["slot"])
        print(json.dumps(result))


if __name__ == "__main__":
    main()
