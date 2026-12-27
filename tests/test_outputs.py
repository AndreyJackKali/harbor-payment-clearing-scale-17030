"""Comprehensive Harbor v1.0 verifier suite for ClearingScale (M1-M6 performance, capacity, concurrency, and conservation)."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import threading
import time
import tracemalloc
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

APP_DIR = Path(os.environ.get("HARBOR_APP_DIR", "/app"))
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from clearingscale.admission import BatchSubmission, PriorityAdmissionController  # noqa: E402
from clearingscale.cache import BoundedSnapshotCache  # noqa: E402
from clearingscale.db import QueryCounter, connect_db, migrate_database  # noqa: E402
from clearingscale.engine import ClearingEngine, verify_ledger_conservation  # noqa: E402
from clearingscale.models import FeeTier, FxQuote, MerchantPlan, TradeRecord  # noqa: E402
from clearingscale.pricing import PricingEngine, round_half_even_div  # noqa: E402
from clearingscale.repository import ClearingRepository  # noqa: E402
from data.seed_data import generate_jsonl_manifest, seed_clearing_database  # noqa: E402


# ==============================================================================
# M1: In-Place WAL Migration, Covering Composite Indexes & Set-Based Reads
# ==============================================================================

def test_m1_migrate_upgrades_v1_to_wal_and_is_idempotent(tmp_path: Path) -> None:
    db_file = tmp_path / "m1_wal.db"
    seed_clearing_database(db_file, num_merchants=12, num_trades=40, fx_ticks_per_pair=15)
    res1 = migrate_database(db_file)
    res2 = migrate_database(db_file)
    assert res1["migrated"] is True
    assert res1["schema_version"] == 2
    assert res1["journal_mode"] == "wal"
    assert len(res1["indexes"]) >= 4
    assert res2["schema_version"] == 2

    conn = connect_db(db_file)
    try:
        jmode = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        ver = conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()["value"]
        cnt = int(conn.execute("SELECT COUNT(*) AS c FROM trades").fetchone()["c"])
        assert jmode == "wal"
        assert ver == "2"
        assert cnt == 40
    finally:
        conn.close()


def test_m1_covering_indexes_eliminate_full_table_scans_on_hot_queries(tmp_path: Path) -> None:
    db_file = tmp_path / "m1_eqp.db"
    seed_clearing_database(db_file, num_merchants=30, num_trades=300, fx_ticks_per_pair=40)
    migrate_database(db_file)
    conn = connect_db(db_file)
    try:
        eqp_trades = " ".join(
            str(dict(r))
            for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT trade_id FROM trades WHERE batch_id = 'BATCH_SEED_001' AND status = 'PENDING'"
            ).fetchall()
        ).upper()
        eqp_fx = " ".join(
            str(dict(r))
            for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT id, rate_ppm FROM fx_rates WHERE pair = 'EUR/USD' ORDER BY effective_ts ASC, id ASC"
            ).fetchall()
        ).upper()
        assert "USING" in eqp_trades and "INDEX" in eqp_trades
        assert "USING" in eqp_fx and "INDEX" in eqp_fx
    finally:
        conn.close()


@pytest.mark.parametrize("num_trades", [500, 2000])
def test_m1_set_based_load_batch_context_uses_at_most_6_selects(tmp_path: Path, num_trades: int) -> None:
    db_file = tmp_path / f"m1_set_{num_trades}.db"
    seed_clearing_database(db_file, num_merchants=60, num_trades=num_trades, fx_ticks_per_pair=60)
    migrate_database(db_file)
    qc = QueryCounter()
    conn = connect_db(db_file, counter=qc)
    try:
        repo = ClearingRepository()
        ctx = repo.load_batch_context(conn, "BATCH_SEED_001")
        assert len(ctx.trades) == num_trades
        assert qc.select_count <= 6, f"Expected <=6 SELECTs, got {qc.select_count}"
        # Verify unmapped merchant plan fallback preserved
        assert ctx.merchant_plans["MCH_0019"].plan_id == "DEFAULT_STD"
        # Verify FX revision tie-breaking order is strictly (effective_ts ASC, id ASC)
        eur_quotes = ctx.fx_by_pair["EUR/USD"]
        assert [(q.effective_ts, q.id) for q in eur_quotes] == sorted((q.effective_ts, q.id) for q in eur_quotes)
        dup_ts_groups = [
            (eur_quotes[i].id, eur_quotes[i + 1].id)
            for i in range(len(eur_quotes) - 1)
            if eur_quotes[i].effective_ts == eur_quotes[i + 1].effective_ts
        ]
        assert len(dup_ts_groups) >= 1 and all(a < b for a, b in dup_ts_groups)
    finally:
        conn.close()


# ==============================================================================
# M2: Binary-Indexed As-Of FX Matcher & Precompiled Progressive Tiered Pricing
# ==============================================================================

def _reference_v1_price_single(
    tr: TradeRecord,
    mp: MerchantPlan,
    prior_vol: int,
    tiers: list[FeeTier],
    quotes: list[FxQuote],
) -> tuple[int, int, int, int, int]:
    if tr.source_currency == mp.settlement_currency:
        fx_id = 0
        gross = tr.amount_minor
    else:
        eligible = [q for q in quotes if q.effective_ts <= tr.trade_ts]
        best = max(eligible, key=lambda q: (q.effective_ts, q.id))
        fx_id = best.id
        gross = round_half_even_div(tr.amount_minor * best.rate_ppm, 1_000_000)

    start = prior_vol
    end = prior_vol + gross
    acc = 0
    for t in sorted(tiers, key=lambda x: x.min_volume_minor):
        lo = max(start, t.min_volume_minor)
        hi = end if t.max_volume_minor is None else min(end, t.max_volume_minor)
        if hi > lo:
            acc += (hi - lo) * t.fee_bps
    fee = max(mp.min_fee_minor, min(mp.max_fee_minor, round_half_even_div(acc, 10_000)))
    reserve = round_half_even_div(gross * mp.reserve_bps, 10_000)
    net = gross - fee - reserve
    return gross, fee, reserve, net, fx_id


def test_m2_comparison_budget_speed_and_zero_minor_unit_drift(tmp_path: Path) -> None:
    db_file = tmp_path / "m2_perf.db"
    seed_clearing_database(db_file, num_merchants=80, num_trades=2000, fx_ticks_per_pair=120)
    migrate_database(db_file)
    conn = connect_db(db_file)
    try:
        ctx = ClearingRepository().load_batch_context(conn, "BATCH_SEED_001")
    finally:
        conn.close()

    pe = PricingEngine()
    t0 = time.perf_counter()
    breakdowns = pe.price_batch(ctx.trades, ctx.merchant_plans, ctx.tiers_by_plan, ctx.fx_by_pair)
    elapsed = time.perf_counter() - t0

    assert len(breakdowns) == 2000
    assert pe.comparison_count <= 35_000, f"Comparisons {pe.comparison_count} exceeded 35,000 budget"
    assert elapsed <= 0.45, f"Pricing took {elapsed:.3f}s > 0.45s"

    # Verify 0 minor-unit drift against reference v1 calculation across all 2,000 trades
    running = {mid: mp.prior_daily_volume_minor for mid, mp in ctx.merchant_plans.items()}
    for tr, b in zip(ctx.trades, breakdowns):
        mp = ctx.merchant_plans[tr.merchant_id]
        pair = f"{tr.source_currency}/{mp.settlement_currency}"
        g, f, r, n, fx_id = _reference_v1_price_single(
            tr, mp, running[tr.merchant_id], ctx.tiers_by_plan[mp.plan_id], ctx.fx_by_pair.get(pair, [])
        )
        running[tr.merchant_id] += g
        assert (b.gross_settlement_minor, b.platform_fee_minor, b.reserve_withhold_minor, b.merchant_net_minor, b.fx_quote_id) == (g, f, r, n, fx_id)


def test_m2_rejects_trade_predating_earliest_fx_quote() -> None:
    pe = PricingEngine()
    mp = MerchantPlan("M1", "P1", "USD", 100, 0, 10_000, 0)
    tiers = [FeeTier("P1", 0, None, 100)]
    quotes = [FxQuote(id=1, pair="EUR/USD", effective_ts=5_000, rate_ppm=1_100_000)]
    tr = TradeRecord("T_EARLY", "B1", "M1", "EUR", 1_000, 4_999)
    with pytest.raises(ValueError):
        pe.price_batch([tr], {"M1": mp}, {"P1": tiers}, {"EUR/USD": quotes})


# ==============================================================================
# M3: Lock-Free Pre-Computation, Hot-Account Multilateral Netting & Contention
# ==============================================================================

def test_m3_pre_commit_hook_runs_outside_write_transaction(tmp_path: Path) -> None:
    db_file = tmp_path / "m3_lock.db"
    seed_clearing_database(db_file, num_merchants=10, num_trades=40, fx_ticks_per_pair=20)
    migrate_database(db_file)
    eng = ClearingEngine(db_file)

    concurrent_write_succeeded = {"ok": False}

    def slow_hook() -> None:
        # While pre_commit_hook runs, another connection MUST be able to acquire BEGIN IMMEDIATE without lock error
        c2 = sqlite3.connect(str(db_file), timeout=0.05, isolation_level=None)
        try:
            c2.execute("BEGIN IMMEDIATE")
            c2.execute("INSERT OR REPLACE INTO schema_meta(key, value) VALUES ('probe', 'ok')")
            c2.execute("COMMIT")
            concurrent_write_succeeded["ok"] = True
        finally:
            c2.close()

    import sqlite3
    res = eng.settle_batch("BATCH_SEED_001", pre_commit_hook=slow_hook)
    assert res.status == "SETTLED"
    assert concurrent_write_succeeded["ok"] is True


def test_m3_eight_thread_hot_clearing_pool_storm_never_overdrafts_or_double_settles(tmp_path: Path) -> None:
    db_file = tmp_path / "m3_storm.db"
    # Seed initial DB with tiny pool we will calibrate strictly to allow 5 of 8 batches
    seed_clearing_database(db_file, num_merchants=20, num_trades=10, fx_ticks_per_pair=25, clearing_pool_minor=0)
    migrate_database(db_file)

    conn = connect_db(db_file)
    try:
        conn.execute("DELETE FROM trades")
        conn.execute("DELETE FROM batches")
        for bidx in range(1, 9):
            bid = f"STORM_B{bidx:02d}"
            conn.execute(
                "INSERT INTO batches(batch_id, priority, submitted_ts, status) VALUES (?, 'T0_INSTANT', ?, 'QUEUED')",
                (bid, 1_700_000_200 + bidx),
            )
            for tidx in range(1, 26):
                conn.execute(
                    "INSERT INTO trades(trade_id, batch_id, merchant_id, source_currency, amount_minor, trade_ts, status, priority) "
                    "VALUES (?, ?, ?, 'USD', 1000, ?, 'PENDING', 'T0_INSTANT')",
                    (f"ST_{bidx}_{tidx}", bid, f"MCH_{(tidx % 12) + 1:04d}", 1_700_000_200 + tidx),
                )
        # Each batch requires exactly 25 * 1000 = 25,000 USD minor units -> fund exactly 5 batches = 125,000
        conn.execute("UPDATE accounts SET balance_minor = 125000 WHERE account_id = 'PLAT_CLEARING_USD'")
    finally:
        conn.close()

    barrier = threading.Barrier(8)

    def worker(bidx: int):
        qc = QueryCounter()
        eng = ClearingEngine(db_file)
        barrier.wait()
        r = eng.settle_batch(f"STORM_B{bidx:02d}", counter=qc)
        return r, qc.commit_count

    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(worker, range(1, 9)))

    settled = [r for r, _ in outcomes if r.status == "SETTLED"]
    rejected = [r for r, _ in outcomes if r.status == "INSUFFICIENT_LIQUIDITY"]
    assert len(settled) == 5
    assert len(rejected) == 3
    for r, commits in outcomes:
        if r.status == "SETTLED":
            assert commits <= 2

    conn = connect_db(db_file)
    try:
        bal = int(conn.execute("SELECT balance_minor FROM accounts WHERE account_id='PLAT_CLEARING_USD'").fetchone()["balance_minor"])
        assert bal == 0
        # Verify account balance deltas match double-entry ledger sum for every account
        acct_rows = conn.execute(
            "SELECT a.account_id, a.balance_minor, COALESCE(SUM(l.delta_minor), 0) AS lsum "
            "FROM accounts a LEFT JOIN ledger_entries l ON l.account_id = a.account_id "
            "GROUP BY a.account_id, a.balance_minor"
        ).fetchall()
        for ar in acct_rows:
            expected_init = 125000 if ar["account_id"] == "PLAT_CLEARING_USD" else 0
            assert int(ar["balance_minor"]) == expected_init + int(ar["lsum"])
        cons = verify_ledger_conservation(conn)
        assert cons["valid"] is True
        assert cons["settled_trades"] == 125
    finally:
        conn.close()


def test_m3_concurrent_duplicate_settlement_of_same_batch_settles_exactly_once(tmp_path: Path) -> None:
    db_file = tmp_path / "m3_dup.db"
    seed_clearing_database(db_file, num_merchants=12, num_trades=40, fx_ticks_per_pair=20, clearing_pool_minor=50_000_000)
    migrate_database(db_file)

    barrier = threading.Barrier(4)

    def run_same(_: int):
        eng = ClearingEngine(db_file)
        barrier.wait()
        return eng.settle_batch("BATCH_SEED_001")

    with ThreadPoolExecutor(max_workers=4) as pool:
        res_list = list(pool.map(run_same, range(4)))

    settled = [r for r in res_list if r.status == "SETTLED"]
    assert len(settled) == 1
    conn = connect_db(db_file)
    try:
        cons = verify_ledger_conservation(conn)
        assert cons["valid"] is True
        assert cons["settled_trades"] == 40
    finally:
        conn.close()


# ==============================================================================
# M4: Dual Entry/Byte-Bounded LRU+TTL Cache with Single-Flight Coalescing
# ==============================================================================

def test_m4_true_lru_eviction_and_strict_byte_and_entry_bounds() -> None:
    now = [100.0]
    cache = BoundedSnapshotCache(max_entries=3, max_bytes=300, ttl_sec=10.0, clock=lambda: now[0])
    cache.put("k1", "A" * 60)
    cache.put("k2", "B" * 60)
    cache.put("k3", "C" * 60)
    # Touch k1 so k2 becomes the least-recently-used key (distinguishes true LRU from FIFO!)
    assert cache.get("k1") == "A" * 60
    cache.put("k4", "D" * 60)
    assert cache.get("k2") is None
    assert cache.get("k1") == "A" * 60
    assert len(cache) <= 3
    assert cache.current_bytes <= 300

    # Byte-cap eviction even when entry count < max_entries
    cache2 = BoundedSnapshotCache(max_entries=20, max_bytes=180, ttl_sec=30.0, clock=lambda: now[0])
    for i in range(10):
        cache2.put(f"b{i}", "X" * 70)
        assert cache2.current_bytes <= 180

    # Oversized single entry must not evict existing valid cache contents
    before_len = len(cache2)
    assert before_len >= 1
    cache2.put("huge", "Z" * 500)
    assert cache2.get("huge") is None
    assert len(cache2) == before_len


def test_m4_strict_ttl_boundary_expires_at_exact_ttl_equality() -> None:
    now = [50.0]
    cache = BoundedSnapshotCache(max_entries=10, max_bytes=10_000, ttl_sec=5.0, clock=lambda: now[0])
    cache.put("fx", {"rate": 1084500})
    now[0] = 54.999
    assert cache.get("fx") == {"rate": 1084500}
    # Exact age == ttl_sec (55.0 - 50.0 == 5.0) MUST be treated as expired!
    now[0] = 55.0
    assert cache.get("fx") is None


def test_m4_single_flight_coalesces_16_concurrent_misses_into_1_loader_call() -> None:
    cache = BoundedSnapshotCache(max_entries=16, max_bytes=65_536, ttl_sec=30.0)
    calls = {"count": 0}
    lock = threading.Lock()
    barrier = threading.Barrier(16)

    def expensive_loader():
        with lock:
            calls["count"] += 1
        time.sleep(0.05)
        return {"matrix": [1, 2, 3, 4]}

    def worker(_: int):
        barrier.wait()
        return cache.get_or_load("hot_key", expensive_loader)

    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(worker, range(16)))

    assert calls["count"] == 1
    assert all(r == {"matrix": [1, 2, 3, 4]} for r in results)


# ==============================================================================
# M5: Streaming Chunked All-or-Nothing Ingestor & Idempotent Volume Rollups
# ==============================================================================

def test_m5_streaming_memory_and_commit_count_are_bounded(tmp_path: Path) -> None:
    db_file = tmp_path / "m5_mem.db"
    seed_clearing_database(db_file, num_merchants=30, num_trades=0, fx_ticks_per_pair=10)
    migrate_database(db_file)
    eng = ClearingEngine(db_file)

    manifest_file = tmp_path / "m5_large_stream.jsonl"
    total_rows = 35_000
    with manifest_file.open("w", encoding="utf-8") as fh:
        for i in range(1, total_rows + 1):
            fh.write(
                json.dumps(
                    {
                        "trade_id": f"STRM_{i:06d}",
                        "batch_id": f"B_STRM_{(i - 1) // 2500 + 1:02d}",
                        "merchant_id": f"MCH_{(i % 30) + 1:04d}",
                        "source_currency": "USD",
                        "amount_minor": 1500 + (i % 100),
                        "trade_ts": 1_700_000_500 + (i % 300),
                        "priority": "T1_BATCH",
                        "acquirer_ref": f"ACQ_MANIFEST_STREAM_PADDING_REF_{i:08d}_0000000000000000",
                    }
                )
                + "\n"
            )

    qc = QueryCounter()
    tracemalloc.start()
    try:
        res = eng.ingestor.ingest_jsonl_stream(manifest_file, chunk_size=2_500, counter=qc)
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert res["ingested"] == total_rows
    assert res["commits"] == 14
    assert peak_bytes <= 6 * 1024 * 1024, f"Peak memory {peak_bytes} exceeded 6 MB streaming bound"


def test_m5_bad_record_rolls_back_entire_chunk_and_protects_settled_trades_and_volume(tmp_path: Path) -> None:
    db_file = tmp_path / "m5_idem.db"
    seed_clearing_database(db_file, num_merchants=5, num_trades=0, fx_ticks_per_pair=10)
    migrate_database(db_file)
    conn = connect_db(db_file)
    try:
        conn.execute("UPDATE merchant_daily_volume SET cumulative_minor = 0")
    finally:
        conn.close()

    eng = ClearingEngine(db_file)
    # Chunk 1 (2 valid records), Chunk 2 (1 valid prefix + 1 corrupt record -> whole chunk 2 must roll back!)
    lines1 = [
        json.dumps({"trade_id": "T_A", "batch_id": "B1", "merchant_id": "MCH_0001", "source_currency": "USD", "amount_minor": 1000, "trade_ts": 1_700_000_100}),
        json.dumps({"trade_id": "T_B", "batch_id": "B1", "merchant_id": "MCH_0001", "source_currency": "USD", "amount_minor": 2000, "trade_ts": 1_700_000_101}),
        json.dumps({"trade_id": "T_C_PREFIX", "batch_id": "B2", "merchant_id": "MCH_0001", "source_currency": "USD", "amount_minor": 5000, "trade_ts": 1_700_000_102}),
        json.dumps({"trade_id": "T_BAD", "batch_id": "B2", "merchant_id": "MCH_0001", "source_currency": "INVALID_CCY", "amount_minor": -50, "trade_ts": 1_700_000_103}),
    ]
    r1 = eng.ingestor.ingest_jsonl_stream(io.StringIO("\n".join(lines1)), chunk_size=2)
    assert r1["ingested"] == 2
    assert r1["failed_chunks"] == 1

    conn = connect_db(db_file)
    try:
        c_prefix = conn.execute("SELECT trade_id FROM trades WHERE trade_id='T_C_PREFIX'").fetchone()
        vol1 = int(conn.execute("SELECT cumulative_minor FROM merchant_daily_volume WHERE merchant_id='MCH_0001'").fetchone()["cumulative_minor"])
        assert c_prefix is None, "Valid prefix of failed chunk must be rolled back atomically"
        assert vol1 == 3000
    finally:
        conn.close()

    # Settle B1 -> T_A and T_B become SETTLED (adds gross 3000 during settlement, or let's check replay immutability!)
    # First test PENDING upsert delta BEFORE settling: update T_B from 2000 -> 2500 (+500 delta, NOT +2500!)
    lines_update = [
        json.dumps({"trade_id": "T_B", "batch_id": "B1", "merchant_id": "MCH_0001", "source_currency": "USD", "amount_minor": 2500, "trade_ts": 1_700_000_101}),
    ]
    r2 = eng.ingestor.ingest_jsonl_stream(io.StringIO("\n".join(lines_update)), chunk_size=2)
    assert r2["updated"] == 1
    conn = connect_db(db_file)
    try:
        vol2 = int(conn.execute("SELECT cumulative_minor FROM merchant_daily_volume WHERE merchant_id='MCH_0001'").fetchone()["cumulative_minor"])
        assert vol2 == 3500, f"Expected idempotent (+2500 - 2000) -> 3500, got {vol2}"
    finally:
        conn.close()

    # Now settle B1 and replay T_A with modified amount 99999 -> SETTLED trade must remain untouched!
    sres = eng.settle_batch("B1")
    assert sres.status == "SETTLED"
    conn = connect_db(db_file)
    try:
        vol_after_settle = int(conn.execute("SELECT cumulative_minor FROM merchant_daily_volume WHERE merchant_id='MCH_0001'").fetchone()["cumulative_minor"])
    finally:
        conn.close()

    replay_settled = [
        json.dumps({"trade_id": "T_A", "batch_id": "B1", "merchant_id": "MCH_0001", "source_currency": "USD", "amount_minor": 99999, "trade_ts": 1_700_000_100}),
    ]
    r3 = eng.ingestor.ingest_jsonl_stream(io.StringIO("\n".join(replay_settled)), chunk_size=2)
    assert r3["skipped_settled"] == 1

    conn = connect_db(db_file)
    try:
        ta = conn.execute("SELECT status, amount_minor FROM trades WHERE trade_id='T_A'").fetchone()
        vol_final = int(conn.execute("SELECT cumulative_minor FROM merchant_daily_volume WHERE merchant_id='MCH_0001'").fetchone()["cumulative_minor"])
        assert ta["status"] == "SETTLED"
        assert int(ta["amount_minor"]) == 1000
        assert vol_final == vol_after_settle
    finally:
        conn.close()


# ==============================================================================
# M6: Priority SLA Admission Control, Conservation Audit & Unified CLI
# ==============================================================================

def test_m6_urgent_reserve_protects_rtgs_and_t0_and_drains_in_priority_order(tmp_path: Path) -> None:
    ctrl = PriorityAdmissionController(window_capacity_trades=1000, urgent_reserve_ratio=0.30)
    # T1_BATCH arrives FIRST trying to consume all 1000 slots, followed by T0_INSTANT (180) and RTGS_URGENT (120)
    subs = [
        BatchSubmission("B_STD_1", "T1_BATCH", 400, 100),
        BatchSubmission("B_STD_2", "T1_BATCH", 400, 101),  # Exceeds 700 non-reserved cap -> must shed!
        BatchSubmission("B_T0_1", "T0_INSTANT", 180, 105),
        BatchSubmission("B_RTGS_1", "RTGS_URGENT", 120, 110),
        BatchSubmission("B_STD_3", "T1_BATCH", 250, 115),  # Fits inside remaining 300 standard cap!
    ]
    admitted, shed = ctrl.plan_window(subs)
    admitted_ids = [s.batch_id for s in admitted]
    shed_ids = [s.batch_id for s in shed]

    # Strict drain order: RTGS_URGENT -> T0_INSTANT -> T1_BATCH
    assert admitted_ids == ["B_RTGS_1", "B_T0_1", "B_STD_1", "B_STD_3"]
    assert shed_ids == ["B_STD_2"]

    # Even when urgent traffic has not arrived yet, T1_BATCH cannot encroach on the 30% urgent reserve (cap = 700)
    adm2, shed2 = ctrl.plan_window(
        [
            BatchSubmission("S_ONLY_1", "T1_BATCH", 700, 10),
            BatchSubmission("S_ONLY_2", "T1_BATCH", 100, 11),
        ]
    )
    assert [s.batch_id for s in adm2] == ["S_ONLY_1"]
    assert [s.batch_id for s in shed2] == ["S_ONLY_2"]


def test_m6_cli_end_to_end_migrate_ingest_settle_verify_and_capacity_report(tmp_path: Path) -> None:
    db_file = tmp_path / "m6_cli.db"
    seed_clearing_database(db_file, num_merchants=20, num_trades=100, fx_ticks_per_pair=30)
    manifest = generate_jsonl_manifest(tmp_path / "cli_in.jsonl", num_records=120, num_merchants=20, batch_size=60)

    env = os.environ.copy()
    env["PYTHONPATH"] = str(APP_DIR)

    def run_cli(*args: str) -> dict:
        p = subprocess.run(
            [sys.executable, "-m", "clearingscale.cli", *args],
            cwd=str(APP_DIR),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert p.returncode == 0, f"CLI {args} failed rc={p.returncode}: {p.stderr}"
        return json.loads(p.stdout.strip())

    mig = run_cli("migrate", "--db", str(db_file))
    assert mig["migrated"] is True and mig["journal_mode"] == "wal"

    ing = run_cli("ingest", "--db", str(db_file), "--file", str(manifest), "--chunk-size", "50")
    assert ing["ingested"] == 120 and ing["commits"] == 3

    st = run_cli("settle", "--db", str(db_file), "--max-capacity", "500")
    assert st["settled_trades"] == 220

    ver = run_cli("verify-ledger", "--db", str(db_file))
    assert ver["valid"] is True and ver["settled_trades"] == 220

    cap = run_cli("capacity-report", "--db", str(db_file))
    assert cap["conservation_ok"] is True
    assert cap["journal_mode"] == "wal"
    assert cap["cache_hit_rate"] > 0.0


def test_m6_verify_ledger_detects_imbalance_and_cli_exits_nonzero(tmp_path: Path) -> None:
    db_file = tmp_path / "m6_tamper.db"
    seed_clearing_database(db_file, num_merchants=10, num_trades=25, fx_ticks_per_pair=15)
    migrate_database(db_file)
    eng = ClearingEngine(db_file)
    r = eng.settle_batch("BATCH_SEED_001")
    assert r.status == "SETTLED"

    conn = connect_db(db_file)
    try:
        assert verify_ledger_conservation(conn)["valid"] is True
        conn.execute("UPDATE ledger_entries SET delta_minor = delta_minor + 7 WHERE entry_id = 1")
        corrupted = verify_ledger_conservation(conn)
        assert corrupted["valid"] is False
    finally:
        conn.close()

    env = os.environ.copy()
    env["PYTHONPATH"] = str(APP_DIR)
    p = subprocess.run(
        [sys.executable, "-m", "clearingscale.cli", "verify-ledger", "--db", str(db_file)],
        cwd=str(APP_DIR),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert p.returncode != 0
    assert json.loads(p.stdout.strip())["valid"] is False
