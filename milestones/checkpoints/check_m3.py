#!/usr/bin/env python3
from __future__ import annotations
import os, sqlite3, sys, tempfile, threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

APP_DIR = Path(os.environ.get("HARBOR_APP_DIR", "/app"))
sys.path.insert(0, str(APP_DIR))

from clearingscale.db import connect_db, migrate_database
from clearingscale.engine import ClearingEngine, verify_ledger_conservation
from data.seed_data import seed_clearing_database

with tempfile.TemporaryDirectory() as td:
    db = Path(td) / "ckpt_m3.db"
    seed_clearing_database(db, num_merchants=15, num_trades=10, fx_ticks_per_pair=20, clearing_pool_minor=0)
    migrate_database(db)
    conn = connect_db(db)
    try:
        conn.execute("DELETE FROM trades")
        conn.execute("DELETE FROM batches")
        for b in range(1, 7):
            bid = f"CK3_B{b}"
            conn.execute("INSERT INTO batches(batch_id, priority, submitted_ts, status) VALUES (?, 'T0_INSTANT', ?, 'QUEUED')", (bid, 1700000200 + b))
            for t in range(1, 21):
                conn.execute(
                    "INSERT INTO trades(trade_id, batch_id, merchant_id, source_currency, amount_minor, trade_ts, status, priority) "
                    "VALUES (?, ?, ?, 'USD', 1000, ?, 'PENDING', 'T0_INSTANT')",
                    (f"T_{b}_{t}", bid, f"MCH_{(t % 10) + 1:04d}", 1700000200 + t),
                )
        conn.execute("UPDATE accounts SET balance_minor = 80000 WHERE account_id = 'PLAT_CLEARING_USD'")
    finally:
        conn.close()

    hook_ok = {"outside_lock": False}
    def probe_hook():
        c2 = sqlite3.connect(str(db), timeout=0.05, isolation_level=None)
        try:
            c2.execute("BEGIN IMMEDIATE")
            c2.execute("COMMIT")
            hook_ok["outside_lock"] = True
        finally:
            c2.close()

    bar = threading.Barrier(6)
    def run_b(i: int):
        eng = ClearingEngine(db)
        bar.wait()
        return eng.settle_batch(f"CK3_B{i}", pre_commit_hook=probe_hook if i == 1 else None)

    with ThreadPoolExecutor(max_workers=6) as ex:
        res = list(ex.map(run_b, range(1, 7)))

    assert hook_ok["outside_lock"] is True
    assert sum(1 for r in res if r.status == "SETTLED") == 4
    conn = connect_db(db)
    try:
        assert verify_ledger_conservation(conn)["valid"] is True
    finally:
        conn.close()
print("M3 PASS")
