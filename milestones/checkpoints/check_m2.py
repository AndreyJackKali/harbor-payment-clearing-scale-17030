#!/usr/bin/env python3
from __future__ import annotations
import os, sys, tempfile
from pathlib import Path

APP_DIR = Path(os.environ.get("HARBOR_APP_DIR", "/app"))
sys.path.insert(0, str(APP_DIR))

from clearingscale.db import connect_db, migrate_database
from clearingscale.pricing import PricingEngine
from clearingscale.repository import ClearingRepository
from data.seed_data import seed_clearing_database

with tempfile.TemporaryDirectory() as td:
    db = Path(td) / "ckpt_m2.db"
    seed_clearing_database(db, num_merchants=60, num_trades=2000, fx_ticks_per_pair=120)
    migrate_database(db)
    conn = connect_db(db)
    try:
        ctx = ClearingRepository().load_batch_context(conn, "BATCH_SEED_001")
    finally:
        conn.close()
    pe = PricingEngine()
    out = pe.price_batch(ctx.trades, ctx.merchant_plans, ctx.tiers_by_plan, ctx.fx_by_pair)
    assert len(out) == 2000
    assert pe.comparison_count <= 35_000, f"comparisons={pe.comparison_count}"
    assert all(b.gross_settlement_minor == b.platform_fee_minor + b.reserve_withhold_minor + b.merchant_net_minor for b in out)
print(f"M2 PASS comparisons={pe.comparison_count}")
