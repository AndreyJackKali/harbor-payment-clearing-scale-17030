#!/usr/bin/env python3
from __future__ import annotations
import os, sys, tempfile
from pathlib import Path

APP_DIR = Path(os.environ.get("HARBOR_APP_DIR", "/app"))
sys.path.insert(0, str(APP_DIR))

from clearingscale.db import QueryCounter, connect_db, migrate_database
from clearingscale.repository import ClearingRepository
from data.seed_data import seed_clearing_database

with tempfile.TemporaryDirectory() as td:
    db = Path(td) / "ckpt_m1.db"
    seed_clearing_database(db, num_merchants=40, num_trades=600, fx_ticks_per_pair=40)
    res = migrate_database(db)
    assert res["migrated"] is True and res["journal_mode"] == "wal" and res["schema_version"] == 2
    qc = QueryCounter()
    conn = connect_db(db, counter=qc)
    try:
        ctx = ClearingRepository().load_batch_context(conn, "BATCH_SEED_001")
        assert len(ctx.trades) == 600
        assert qc.select_count <= 6, f"select_count={qc.select_count}"
        assert ctx.merchant_plans["MCH_0019"].plan_id == "DEFAULT_STD"
    finally:
        conn.close()
print("M1 PASS")
