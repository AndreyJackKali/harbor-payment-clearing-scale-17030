#!/usr/bin/env python3
from __future__ import annotations
import io, json, os, sys, tempfile
from pathlib import Path

APP_DIR = Path(os.environ.get("HARBOR_APP_DIR", "/app"))
sys.path.insert(0, str(APP_DIR))

from clearingscale.db import connect_db, migrate_database
from clearingscale.engine import ClearingEngine
from data.seed_data import seed_clearing_database

with tempfile.TemporaryDirectory() as td:
    db = Path(td) / "ckpt_m5.db"
    seed_clearing_database(db, num_merchants=5, num_trades=0, fx_ticks_per_pair=10)
    migrate_database(db)
    eng = ClearingEngine(db)
    lines = [
        json.dumps({"trade_id": "X1", "batch_id": "BX1", "merchant_id": "MCH_0001", "source_currency": "USD", "amount_minor": 1000, "trade_ts": 1700000100}),
        json.dumps({"trade_id": "X2", "batch_id": "BX1", "merchant_id": "MCH_0001", "source_currency": "USD", "amount_minor": 2000, "trade_ts": 1700000101}),
        json.dumps({"trade_id": "X3_ROLL", "batch_id": "BX2", "merchant_id": "MCH_0001", "source_currency": "USD", "amount_minor": 3000, "trade_ts": 1700000102}),
        json.dumps({"trade_id": "X4_BAD", "batch_id": "BX2", "merchant_id": "MCH_0001", "source_currency": "BAD", "amount_minor": 0, "trade_ts": 1700000103}),
    ]
    r = eng.ingestor.ingest_jsonl_stream(io.StringIO("\n".join(lines)), chunk_size=2)
    assert r["ingested"] == 2 and r["failed_chunks"] == 1
    conn = connect_db(db)
    try:
        assert conn.execute("SELECT 1 FROM trades WHERE trade_id='X3_ROLL'").fetchone() is None
    finally:
        conn.close()
print("M5 PASS")
