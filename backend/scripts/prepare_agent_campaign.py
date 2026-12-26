"""Explicit isolated, bounded accounting setup. No provider request is sent."""
from __future__ import annotations
import argparse
from datetime import date
from pathlib import Path
import json
import os
import re
import sys

from app.storage.database import DatabaseSettings,PostgresDatabase
from app.storage.ledger import PostgresBudgetLedger,PostgresEvaluationLedger,LIMIT_NANO
from app.services.call_budget import LIMITS
from app.evals.provider_usage import _rate_card


def prepare(args):
    if not args.confirm_isolated_campaign:
        raise ValueError("Explicit approved isolated campaign required")
    if not isinstance(args.campaign,str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}",args.campaign) is None:
        raise ValueError("Expected a specific non-secret campaign identifier")
    if os.environ.get("ACCEPTANCE_BUDGET_FILE") or os.environ.get("TRIP_EVAL_USAGE_LEDGER"):
        raise ValueError("Migrate the old ledger explicitly before creating a campaign")
    database=PostgresDatabase(DatabaseSettings.from_env())
    if args.kind=="acceptance":
        limit=dict(LIMITS)
        if args.text_limit is not None:
            if not 1<=args.text_limit<=LIMITS["text"]:
                raise ValueError("Text cap cannot exceed the standard isolated acceptance limit")
            limit["text"]=args.text_limit
        if args.map_limit is not None:
            if not 1<=args.map_limit<=LIMITS["amap"]:
                raise ValueError("Map cap cannot exceed the standard isolated acceptance limit")
            limit["amap"]=args.map_limit
        if args.rate_card is not None or args.rate_card_sha256 is not None:
            raise ValueError("Rate card applies only to the evaluation campaign")
        ledger=PostgresBudgetLedger(database,args.campaign,limit)
        created=ledger.create()
        return {"kind":"acceptance","created":created,"limits":limit,"counts":ledger.counts(),"provider_requests":0}
    if args.text_limit is not None or args.map_limit is not None or args.rate_card is None or args.rate_card_sha256 is None:
        raise ValueError("Evaluation requires only the frozen approved dated rate card")
    if not args.rate_card.is_absolute() or args.rate_card.is_symlink() or not args.rate_card.is_file():
        raise ValueError("Explicit ordinary absolute rate card required")
    observed,as_of,_=_rate_card(args.rate_card)
    if observed!=args.rate_card_sha256 or re.fullmatch(r"[a-f0-9]{64}",observed) is None:
        raise ValueError("Actual rate card differs from the approved SHA-256")
    ledger=PostgresEvaluationLedger(database,args.campaign,observed,date.fromisoformat(as_of))
    created=ledger.create()
    return {"kind":"evaluation","created":created,"rate_card_sha256":observed,"as_of":as_of,
            "cost_limit_nano_usd":LIMIT_NANO,"record_count":len(ledger.records()),"provider_requests":0}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind",choices=("acceptance","evaluation"),required=True)
    parser.add_argument("--campaign",required=True)
    parser.add_argument("--text-limit",type=int)
    parser.add_argument("--map-limit",type=int)
    parser.add_argument("--rate-card",type=Path)
    parser.add_argument("--rate-card-sha256")
    parser.add_argument("--confirm-isolated-campaign",action="store_true")
    try:
        print(json.dumps(prepare(parser.parse_args(argv)),sort_keys=True))
    except Exception as exc:
        print("Agent accounting setup stopped: "+type(exc).__name__,file=sys.stderr)
        return 1
    return 0


if __name__=="__main__":
    raise SystemExit(main())
