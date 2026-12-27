"""Baseline v1 clearing correctness invariants that every optimized version must preserve."""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_DIR = Path(os.environ.get("HARBOR_APP_DIR", "/app"))
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from clearingscale.db import connect_db  # noqa: E402
from clearingscale.engine import ClearingEngine, verify_ledger_conservation  # noqa: E402
from clearingscale.models import FeeTier, FxQuote, MerchantPlan, TradeRecord  # noqa: E402
from clearingscale.pricing import PricingEngine, round_half_even_div  # noqa: E402
from data.seed_data import generate_jsonl_manifest, seed_clearing_database  # noqa: E402


def test_round_half_even_bankers_ties() -> None:
    assert round_half_even_div(5, 10) == 0
    assert round_half_even_div(15, 10) == 2
    assert round_half_even_div(25, 10) == 2
    assert round_half_even_div(35, 10) == 4
    assert round_half_even_div(14, 10) == 1
    assert round_half_even_div(16, 10) == 2


def test_progressive_marginal_fee_brackets_and_clamping() -> None:
    pe = PricingEngine()
    mp = MerchantPlan(
        merchant_id="M1",
        plan_id="P1",
        settlement_currency="USD",
        reserve_bps=250,
        min_fee_minor=15,
        max_fee_minor=5_000,
        prior_daily_volume_minor=80_000,
    )
    tiers = [
        FeeTier("P1", 0, 100_000, 300),
        FeeTier("P1", 100_000, 300_000, 200),
        FeeTier("P1", 300_000, None, 100),
    ]
    tr = TradeRecord("T1", "B1", "M1", "USD", 50_000, 1_700_000_100)
    res = pe.price_batch([tr], {"M1": mp}, {"P1": tiers}, {})
    assert len(res) == 1
    b = res[0]
    assert b.gross_settlement_minor == 50_000
    assert b.platform_fee_minor == 1_200
    assert b.reserve_withhold_minor == 1_250
    assert b.merchant_net_minor == 50_000 - 1_200 - 1_250


def test_min_and_max_fee_clamping() -> None:
    pe = PricingEngine()
    mp = MerchantPlan("M1", "P1", "USD", 100, min_fee_minor=25, max_fee_minor=200, prior_daily_volume_minor=0)
    tiers = [FeeTier("P1", 0, None, 200)]
    small = TradeRecord("T_SMALL", "B1", "M1", "USD", 500, 1_700_000_100)
    large = TradeRecord("T_LARGE", "B1", "M1", "USD", 50_000, 1_700_000_101)
    out = pe.price_batch([small, large], {"M1": mp}, {"P1": tiers}, {})
    assert out[0].platform_fee_minor == 25
    assert out[1].platform_fee_minor == 200


def test_fx_as_of_tie_break_prefers_latest_ts_then_highest_id() -> None:
    pe = PricingEngine()
    mp = MerchantPlan("M1", "P1", "USD", 0, 0, 100_000, 0)
    tiers = [FeeTier("P1", 0, None, 100)]
    quotes = [
        FxQuote(id=10, pair="EUR/USD", effective_ts=1_000, rate_ppm=1_050_000),
        FxQuote(id=15, pair="EUR/USD", effective_ts=1_000, rate_ppm=1_100_000),
        FxQuote(id=12, pair="EUR/USD", effective_ts=1_000, rate_ppm=1_080_000),
        FxQuote(id=20, pair="EUR/USD", effective_ts=1_200, rate_ppm=1_200_000),
    ]
    tr = TradeRecord("T_FX", "B1", "M1", "EUR", 10_000, 1_050)
    out = pe.price_batch([tr], {"M1": mp}, {"P1": tiers}, {"EUR/USD": quotes})
    assert out[0].fx_quote_id == 15
    assert out[0].gross_settlement_minor == 11_000


def test_unmapped_merchant_plan_falls_back_to_default_std(tmp_path: Path) -> None:
    db_file = tmp_path / "seed.db"
    seed_clearing_database(db_file, num_merchants=25, num_trades=60, fx_ticks_per_pair=20)
    eng = ClearingEngine(db_file)
    res = eng.settle_batch("BATCH_SEED_001")
    assert res.status == "SETTLED"
    assert res.settled_count == 60
    m19 = [b for b in res.breakdowns if b.merchant_id == "MCH_0019"]
    assert len(m19) >= 1


def test_end_to_end_double_entry_zero_sum_conservation(tmp_path: Path) -> None:
    db_file = tmp_path / "e2e.db"
    seed_clearing_database(db_file, num_merchants=16, num_trades=80, fx_ticks_per_pair=25)
    eng = ClearingEngine(db_file)
    res = eng.settle_batch("BATCH_SEED_001")
    assert res.status == "SETTLED"
    assert res.total_gross_minor == res.total_fee_minor + res.total_reserve_minor + res.total_merchant_net_minor

    conn = connect_db(db_file)
    try:
        rep = verify_ledger_conservation(conn)
        assert rep["valid"] is True
        assert rep["settled_trades"] == 80
    finally:
        conn.close()


def test_insufficient_clearing_pool_rejects_atomically(tmp_path: Path) -> None:
    db_file = tmp_path / "low_pool.db"
    seed_clearing_database(db_file, num_merchants=8, num_trades=30, fx_ticks_per_pair=15, clearing_pool_minor=10)
    eng = ClearingEngine(db_file)
    res = eng.settle_batch("BATCH_SEED_001")
    assert res.status == "INSUFFICIENT_LIQUIDITY"

    conn = connect_db(db_file)
    try:
        bal = int(conn.execute("SELECT balance_minor FROM accounts WHERE account_id='PLAT_CLEARING_USD'").fetchone()["balance_minor"])
        settled = int(conn.execute("SELECT COUNT(*) AS c FROM trades WHERE status='SETTLED'").fetchone()["c"])
        assert bal == 10
        assert settled == 0
    finally:
        conn.close()


def test_basic_valid_jsonl_ingestion_and_settlement(tmp_path: Path) -> None:
    db_file = tmp_path / "ing.db"
    seed_clearing_database(db_file, num_merchants=10, num_trades=10, fx_ticks_per_pair=20)
    manifest = generate_jsonl_manifest(tmp_path / "in.jsonl", num_records=25, num_merchants=10, batch_size=25)
    eng = ClearingEngine(db_file)
    ing_res = eng.ingestor.ingest_jsonl_stream(manifest, chunk_size=10)
    assert ing_res["ingested"] == 25
    s_res = eng.settle_batch("BATCH_ING_001")
    assert s_res.status == "SETTLED"
    assert s_res.settled_count == 25
