from __future__ import annotations

import json
import random
from pathlib import Path

from clearingscale.config import DEFAULT_PLAN_ID, SETTLEMENT_CURRENCY
from clearingscale.db import connect_db, init_v1_schema


def seed_clearing_database(
    db_path: str | Path,
    num_merchants: int = 40,
    num_trades: int = 200,
    fx_ticks_per_pair: int = 50,
    batch_id: str = "BATCH_SEED_001",
    clearing_pool_minor: int = 500_000_000,
    seed: int = 17030,
) -> dict:
    """Create a deterministic synthetic v1 multi-currency clearing SQLite database."""
    rng = random.Random(seed)
    init_v1_schema(db_path)
    conn = connect_db(db_path)
    try:
        conn.execute("BEGIN")
        plans = [
            (DEFAULT_PLAN_ID, SETTLEMENT_CURRENCY, 200, 5, 50_000),
            ("PLAN_ENTERPRISE", SETTLEMENT_CURRENCY, 100, 0, 100_000),
            ("PLAN_GROWTH", SETTLEMENT_CURRENCY, 300, 10, 40_000),
            ("PLAN_CROSSBORDER", SETTLEMENT_CURRENCY, 500, 15, 75_000),
        ]
        conn.executemany(
            "INSERT OR REPLACE INTO plans(plan_id, settlement_currency, reserve_bps, min_fee_minor, max_fee_minor) "
            "VALUES (?, ?, ?, ?, ?)",
            plans,
        )

        conn.execute("DELETE FROM fee_tiers")
        tier_templates = {
            DEFAULT_PLAN_ID: [
                (0, 100_000, 290),
                (100_000, 500_000, 240),
                (500_000, 2_000_000, 190),
                (2_000_000, None, 150),
            ],
            "PLAN_ENTERPRISE": [
                (0, 500_000, 180),
                (500_000, 3_000_000, 135),
                (3_000_000, 10_000_000, 95),
                (10_000_000, None, 70),
            ],
            "PLAN_GROWTH": [
                (0, 50_000, 310),
                (50_000, 250_000, 260),
                (250_000, 1_000_000, 210),
                (1_000_000, None, 175),
            ],
            "PLAN_CROSSBORDER": [
                (0, 200_000, 340),
                (200_000, 1_000_000, 285),
                (1_000_000, 5_000_000, 230),
                (5_000_000, None, 195),
            ],
        }
        for pid, brackets in tier_templates.items():
            for lo, hi, bps in brackets:
                conn.execute(
                    "INSERT INTO fee_tiers(plan_id, min_volume_minor, max_volume_minor, fee_bps) VALUES (?, ?, ?, ?)",
                    (pid, lo, hi, bps),
                )

        plan_ids = [p[0] for p in plans]
        for idx in range(1, num_merchants + 1):
            mid = f"MCH_{idx:04d}"
            # Include occasional unmapped plan_id to exercise DEFAULT_STD fallback
            assigned_plan = "UNMAPPED_LEGACY_PLAN" if idx % 19 == 0 else plan_ids[idx % len(plan_ids)]
            conn.execute(
                "INSERT OR REPLACE INTO merchants(merchant_id, plan_id, status) VALUES (?, ?, 'ACTIVE')",
                (mid, assigned_plan),
            )
            conn.execute(
                "INSERT OR REPLACE INTO merchant_daily_volume(merchant_id, cumulative_minor) VALUES (?, ?)",
                (mid, (idx % 7) * 35_000),
            )

        base_rates = {
            "EUR/USD": 1_084_500,
            "GBP/USD": 1_267_200,
            "JPY/USD": 6_750,
            "SGD/USD": 742_800,
        }
        base_ts = 1_700_000_000
        for pair, base_ppm in base_rates.items():
            for step in range(fx_ticks_per_pair):
                eff_ts = base_ts + step * 60
                drift = rng.randint(-2_500, 2_500)
                ppm = max(1_000, base_ppm + drift)
                conn.execute(
                    "INSERT INTO fx_rates(pair, effective_ts, rate_ppm) VALUES (?, ?, ?)",
                    (pair, eff_ts, ppm),
                )
                # Insert duplicate effective_ts revision every 11th tick to test (effective_ts, id) tie-break
                if step % 11 == 0:
                    conn.execute(
                        "INSERT INTO fx_rates(pair, effective_ts, rate_ppm) VALUES (?, ?, ?)",
                        (pair, eff_ts, ppm + 350),
                    )

        for acct_id, bal in (
            ("PLAT_CLEARING_USD", clearing_pool_minor),
            ("PLAT_FEE_USD", 0),
            ("PLAT_RESERVE_USD", 0),
        ):
            conn.execute(
                "INSERT OR REPLACE INTO accounts(account_id, currency, balance_minor, version) VALUES (?, 'USD', ?, 0)",
                (acct_id, bal),
            )

        conn.execute(
            "INSERT OR REPLACE INTO batches(batch_id, priority, submitted_ts, status) VALUES (?, 'T1_BATCH', ?, 'QUEUED')",
            (batch_id, base_ts + 100),
        )

        currencies = ("USD", "EUR", "GBP", "JPY", "SGD")
        max_fx_ts = base_ts + (fx_ticks_per_pair - 1) * 60
        for tidx in range(1, num_trades + 1):
            tid = f"TRD_{batch_id}_{tidx:06d}"
            mid = f"MCH_{((tidx - 1) % num_merchants) + 1:04d}"
            ccy = currencies[tidx % len(currencies)]
            amt = rng.randint(500, 85_000) if ccy != "JPY" else rng.randint(50_000, 4_500_000)
            tts = rng.randint(base_ts + 60, max(base_ts + 120, max_fx_ts))
            conn.execute(
                "INSERT OR REPLACE INTO trades(trade_id, batch_id, merchant_id, source_currency, amount_minor, trade_ts, status, priority) "
                "VALUES (?, ?, ?, ?, ?, ?, 'PENDING', 'T1_BATCH')",
                (tid, batch_id, mid, ccy, amt, tts),
            )

        conn.execute("COMMIT")
        return {
            "db_path": str(db_path),
            "merchants": num_merchants,
            "trades": num_trades,
            "batch_id": batch_id,
        }
    finally:
        conn.close()


def generate_jsonl_manifest(
    out_path: str | Path,
    num_records: int = 1000,
    num_merchants: int = 40,
    batch_prefix: str = "BATCH_ING",
    batch_size: int = 250,
    seed: int = 17031,
) -> Path:
    rng = random.Random(seed)
    currencies = ("USD", "EUR", "GBP", "SGD")
    base_ts = 1_700_001_000
    p = Path(out_path)
    with p.open("w", encoding="utf-8") as fh:
        for i in range(1, num_records + 1):
            bid = f"{batch_prefix}_{(i - 1) // batch_size + 1:03d}"
            rec = {
                "trade_id": f"ING_TRD_{i:06d}",
                "batch_id": bid,
                "merchant_id": f"MCH_{((i - 1) % num_merchants) + 1:04d}",
                "source_currency": currencies[i % len(currencies)],
                "amount_minor": rng.randint(1_000, 50_000),
                "trade_ts": base_ts + (i % 1_200),
                "priority": "T1_BATCH",
            }
            fh.write(json.dumps(rec, separators=(",", ":")) + "\n")
    return p
