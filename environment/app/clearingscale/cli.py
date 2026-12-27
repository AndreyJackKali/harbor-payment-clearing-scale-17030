from __future__ import annotations

import argparse
import json
import sys

from .db import connect_db, migrate_database
from .engine import ClearingEngine, verify_ledger_conservation


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="clearingscale")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_mig = sub.add_parser("migrate")
    p_mig.add_argument("--db", required=True)

    p_ing = sub.add_parser("ingest")
    p_ing.add_argument("--db", required=True)
    p_ing.add_argument("--file", required=True)
    p_ing.add_argument("--chunk-size", type=int, default=1000)

    p_set = sub.add_parser("settle")
    p_set.add_argument("--db", required=True)
    p_set.add_argument("--batch-id", default=None)
    p_set.add_argument("--max-capacity", type=int, default=1000)

    p_ver = sub.add_parser("verify-ledger")
    p_ver.add_argument("--db", required=True)

    args = ap.parse_args(argv)

    if args.cmd == "migrate":
        res = migrate_database(args.db)
        print(json.dumps(res, sort_keys=True))
        return 0

    if args.cmd == "ingest":
        eng = ClearingEngine(args.db)
        res = eng.ingestor.ingest_jsonl_stream(args.file, chunk_size=args.chunk_size)
        print(json.dumps(res, sort_keys=True))
        return 0

    if args.cmd == "settle":
        eng = ClearingEngine(args.db, window_capacity_trades=args.max_capacity)
        if args.batch_id:
            r = eng.settle_batch(args.batch_id)
            print(
                json.dumps(
                    {
                        "batch_id": r.batch_id,
                        "status": r.status,
                        "settled_count": r.settled_count,
                        "total_gross_minor": r.total_gross_minor,
                    },
                    sort_keys=True,
                )
            )
            return 0 if r.status in ("SETTLED", "EMPTY") else 1
        out = eng.settle_queued_window()
        out.pop("results", None)
        print(json.dumps(out, sort_keys=True))
        return 0

    if args.cmd == "verify-ledger":
        conn = connect_db(args.db)
        try:
            rep = verify_ledger_conservation(conn)
        finally:
            conn.close()
        print(json.dumps(rep, sort_keys=True))
        return 0 if rep["valid"] else 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
