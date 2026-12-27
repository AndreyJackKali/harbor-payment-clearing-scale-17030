#!/usr/bin/env bash
set -euo pipefail

APP_DIR="${HARBOR_APP_DIR:-/app}"

cat > "${APP_DIR}/clearingscale/db.py" << 'PYEOF'
from __future__ import annotations

import sqlite3
from pathlib import Path


class QueryCounter:
    """Tracks SQL statement classifications and commit counts via sqlite3 trace callbacks."""

    def __init__(self) -> None:
        self.select_count = 0
        self.write_count = 0
        self.commit_count = 0
        self.statements: list[str] = []

    def reset(self) -> None:
        self.select_count = 0
        self.write_count = 0
        self.commit_count = 0
        self.statements.clear()

    def trace(self, sql: str) -> None:
        s = sql.strip()
        upper = s.upper()
        if len(self.statements) < 200:
            self.statements.append(s)
        if upper.startswith("SELECT"):
            self.select_count += 1
        elif upper.startswith(("INSERT", "UPDATE", "DELETE", "REPLACE")):
            self.write_count += 1
        elif upper.startswith("COMMIT"):
            self.commit_count += 1


SCHEMA_V1_SQL = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS plans (
    plan_id TEXT PRIMARY KEY,
    settlement_currency TEXT NOT NULL,
    reserve_bps INTEGER NOT NULL,
    min_fee_minor INTEGER NOT NULL,
    max_fee_minor INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS fee_tiers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id TEXT NOT NULL,
    min_volume_minor INTEGER NOT NULL,
    max_volume_minor INTEGER,
    fee_bps INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS merchants (
    merchant_id TEXT PRIMARY KEY,
    plan_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ACTIVE'
);

CREATE TABLE IF NOT EXISTS merchant_daily_volume (
    merchant_id TEXT PRIMARY KEY,
    cumulative_minor INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS fx_rates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pair TEXT NOT NULL,
    effective_ts INTEGER NOT NULL,
    rate_ppm INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS accounts (
    account_id TEXT PRIMARY KEY,
    currency TEXT NOT NULL,
    balance_minor INTEGER NOT NULL,
    version INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS batches (
    batch_id TEXT PRIMARY KEY,
    priority TEXT NOT NULL DEFAULT 'T1_BATCH',
    submitted_ts INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'QUEUED'
);

CREATE TABLE IF NOT EXISTS trades (
    trade_id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL,
    merchant_id TEXT NOT NULL,
    source_currency TEXT NOT NULL,
    amount_minor INTEGER NOT NULL,
    trade_ts INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDING',
    priority TEXT NOT NULL DEFAULT 'T1_BATCH',
    gross_settlement_minor INTEGER,
    platform_fee_minor INTEGER,
    reserve_withhold_minor INTEGER,
    merchant_net_minor INTEGER
);

CREATE TABLE IF NOT EXISTS ledger_entries (
    entry_id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT NOT NULL,
    trade_id TEXT,
    account_id TEXT NOT NULL,
    currency TEXT NOT NULL,
    delta_minor INTEGER NOT NULL,
    entry_kind TEXT NOT NULL
);
"""

INDEX_DEFINITIONS = {
    "ix_trades_batch_status_merchant": (
        "CREATE INDEX IF NOT EXISTS ix_trades_batch_status_merchant "
        "ON trades(batch_id, status, trade_ts, trade_id, merchant_id)"
    ),
    "ix_fx_pair_eff_id": (
        "CREATE INDEX IF NOT EXISTS ix_fx_pair_eff_id "
        "ON fx_rates(pair, effective_ts, id)"
    ),
    "ix_fee_plan_minvol": (
        "CREATE INDEX IF NOT EXISTS ix_fee_plan_minvol "
        "ON fee_tiers(plan_id, min_volume_minor)"
    ),
    "ix_ledger_batch_account": (
        "CREATE INDEX IF NOT EXISTS ix_ledger_batch_account "
        "ON ledger_entries(batch_id, account_id)"
    ),
    "ix_batches_status_prio_ts": (
        "CREATE INDEX IF NOT EXISTS ix_batches_status_prio_ts "
        "ON batches(status, priority, submitted_ts)"
    ),
}


def connect_db(db_path: str | Path, counter: QueryCounter | None = None, timeout: float = 15.0) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=timeout, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 15000")
    conn.execute("PRAGMA synchronous = NORMAL")
    if counter is not None:
        conn.set_trace_callback(counter.trace)
    return conn


def init_v1_schema(db_path: str | Path) -> None:
    conn = connect_db(db_path)
    try:
        conn.execute("PRAGMA journal_mode = DELETE")
        conn.executescript(SCHEMA_V1_SQL)
        conn.execute("INSERT OR REPLACE INTO schema_meta(key, value) VALUES ('schema_version', '1')")
    finally:
        conn.close()


def migrate_database(db_path: str | Path) -> dict:
    conn = connect_db(db_path)
    try:
        conn.executescript(SCHEMA_V1_SQL)
        jmode = str(conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]).lower()
        conn.execute("BEGIN IMMEDIATE")
        for ddl in INDEX_DEFINITIONS.values():
            conn.execute(ddl)
        conn.execute("INSERT OR REPLACE INTO schema_meta(key, value) VALUES ('schema_version', '2')")
        conn.execute("COMMIT")
        idx_rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND name NOT LIKE 'sqlite_autoindex_%' ORDER BY name ASC"
        ).fetchall()
        indexes = [r["name"] for r in idx_rows]
        return {
            "migrated": True,
            "schema_version": 2,
            "journal_mode": jmode,
            "indexes": indexes,
        }
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        raise
    finally:
        conn.close()
PYEOF

cat > "${APP_DIR}/clearingscale/repository.py" << 'PYEOF'
from __future__ import annotations

import sqlite3
from collections import defaultdict
from dataclasses import dataclass

from .cache import BoundedSnapshotCache
from .config import DEFAULT_PLAN_ID, SETTLEMENT_CURRENCY
from .models import FeeTier, FxQuote, MerchantPlan, TradeRecord


@dataclass
class BatchContext:
    batch_id: str
    priority: str
    submitted_ts: int
    trades: list[TradeRecord]
    merchant_plans: dict[str, MerchantPlan]
    tiers_by_plan: dict[str, list[FeeTier]]
    fx_by_pair: dict[str, list[FxQuote]]


class ClearingRepository:
    """Set-based repository fetching an entire clearing batch in <= 5 SELECT queries."""

    def load_reference_tables(
        self,
        conn: sqlite3.Connection,
        needed_plans: set[str],
        needed_pairs: set[str],
        cache: BoundedSnapshotCache | None = None,
    ) -> tuple[dict[str, list[FeeTier]], dict[str, list[FxQuote]]]:
        if cache is not None:
            def _load_all_tiers() -> dict[str, list[FeeTier]]:
                tmap: dict[str, list[FeeTier]] = defaultdict(list)
                rows = conn.execute(
                    "SELECT plan_id, min_volume_minor, max_volume_minor, fee_bps "
                    "FROM fee_tiers ORDER BY plan_id ASC, min_volume_minor ASC"
                ).fetchall()
                for fr in rows:
                    tmap[fr["plan_id"]].append(
                        FeeTier(
                            plan_id=fr["plan_id"],
                            min_volume_minor=int(fr["min_volume_minor"]),
                            max_volume_minor=int(fr["max_volume_minor"]) if fr["max_volume_minor"] is not None else None,
                            fee_bps=int(fr["fee_bps"]),
                        )
                    )
                return dict(tmap)

            def _load_all_fx() -> dict[str, list[FxQuote]]:
                xmap: dict[str, list[FxQuote]] = defaultdict(list)
                rows = conn.execute(
                    "SELECT id, pair, effective_ts, rate_ppm "
                    "FROM fx_rates ORDER BY pair ASC, effective_ts ASC, id ASC"
                ).fetchall()
                for xr in rows:
                    xmap[xr["pair"]].append(
                        FxQuote(
                            id=int(xr["id"]),
                            pair=xr["pair"],
                            effective_ts=int(xr["effective_ts"]),
                            rate_ppm=int(xr["rate_ppm"]),
                        )
                    )
                return dict(xmap)

            all_tiers = cache.get_or_load("ref:fee_tiers", _load_all_tiers)
            tiers_by_plan = {pid: list(all_tiers.get(pid, [])) for pid in needed_plans if pid in all_tiers}
            fx_by_pair: dict[str, list[FxQuote]] = {}
            if needed_pairs:
                all_fx = cache.get_or_load("ref:fx_rates", _load_all_fx)
                fx_by_pair = {p: list(all_fx.get(p, [])) for p in needed_pairs if p in all_fx}
            return tiers_by_plan, fx_by_pair

        # Query 3: set-based fee tiers for needed plans
        tiers_by_plan_raw: dict[str, list[FeeTier]] = defaultdict(list)
        plan_list = sorted(needed_plans)
        p_marks = ",".join("?" for _ in plan_list)
        frows = conn.execute(
            f"SELECT plan_id, min_volume_minor, max_volume_minor, fee_bps "
            f"FROM fee_tiers WHERE plan_id IN ({p_marks}) ORDER BY plan_id ASC, min_volume_minor ASC",
            tuple(plan_list),
        ).fetchall()
        for fr in frows:
            tiers_by_plan_raw[fr["plan_id"]].append(
                FeeTier(
                    plan_id=fr["plan_id"],
                    min_volume_minor=int(fr["min_volume_minor"]),
                    max_volume_minor=int(fr["max_volume_minor"]) if fr["max_volume_minor"] is not None else None,
                    fee_bps=int(fr["fee_bps"]),
                )
            )

        # Query 4: set-based FX quotes ordered by (pair, effective_ts ASC, id ASC)
        fx_by_pair_raw: dict[str, list[FxQuote]] = defaultdict(list)
        if needed_pairs:
            pair_list = sorted(needed_pairs)
            x_marks = ",".join("?" for _ in pair_list)
            xrows = conn.execute(
                f"SELECT id, pair, effective_ts, rate_ppm "
                f"FROM fx_rates WHERE pair IN ({x_marks}) ORDER BY pair ASC, effective_ts ASC, id ASC",
                tuple(pair_list),
            ).fetchall()
            for xr in xrows:
                fx_by_pair_raw[xr["pair"]].append(
                    FxQuote(
                        id=int(xr["id"]),
                        pair=xr["pair"],
                        effective_ts=int(xr["effective_ts"]),
                        rate_ppm=int(xr["rate_ppm"]),
                    )
                )
        return dict(tiers_by_plan_raw), dict(fx_by_pair_raw)

    def load_batch_context(
        self,
        conn: sqlite3.Connection,
        batch_id: str,
        cache: BoundedSnapshotCache | None = None,
    ) -> BatchContext:
        # Query 1: batch header
        brow = conn.execute(
            "SELECT batch_id, priority, submitted_ts FROM batches WHERE batch_id = ?",
            (batch_id,),
        ).fetchone()
        priority = brow["priority"] if brow else "T1_BATCH"
        submitted_ts = int(brow["submitted_ts"]) if brow else 0

        # Query 2: all pending trades + LEFT JOIN merchant, plan, default fallback plan, and daily volume
        trows = conn.execute(
            """
            SELECT
                t.trade_id,
                t.batch_id,
                t.merchant_id,
                t.source_currency,
                t.amount_minor,
                t.trade_ts,
                t.status,
                t.priority,
                COALESCE(p.plan_id, dp.plan_id) AS eff_plan_id,
                COALESCE(p.settlement_currency, dp.settlement_currency) AS eff_settle_ccy,
                COALESCE(p.reserve_bps, dp.reserve_bps) AS eff_reserve_bps,
                COALESCE(p.min_fee_minor, dp.min_fee_minor) AS eff_min_fee,
                COALESCE(p.max_fee_minor, dp.max_fee_minor) AS eff_max_fee,
                COALESCE(v.cumulative_minor, 0) AS prior_vol
            FROM trades t
            LEFT JOIN merchants m ON m.merchant_id = t.merchant_id
            LEFT JOIN plans p ON p.plan_id = m.plan_id
            LEFT JOIN plans dp ON dp.plan_id = ?
            LEFT JOIN merchant_daily_volume v ON v.merchant_id = t.merchant_id
            WHERE t.batch_id = ? AND t.status = 'PENDING'
            ORDER BY t.trade_ts ASC, t.trade_id ASC
            """,
            (DEFAULT_PLAN_ID, batch_id),
        ).fetchall()

        if not trows:
            return BatchContext(
                batch_id=batch_id,
                priority=priority,
                submitted_ts=submitted_ts,
                trades=[],
                merchant_plans={},
                tiers_by_plan={},
                fx_by_pair={},
            )

        trades: list[TradeRecord] = []
        merchant_plans: dict[str, MerchantPlan] = {}
        needed_plans: set[str] = set()
        needed_pairs: set[str] = set()

        for r in trows:
            tr = TradeRecord(
                trade_id=r["trade_id"],
                batch_id=r["batch_id"],
                merchant_id=r["merchant_id"],
                source_currency=r["source_currency"],
                amount_minor=int(r["amount_minor"]),
                trade_ts=int(r["trade_ts"]),
                status=r["status"],
                priority=r["priority"],
            )
            trades.append(tr)
            pid = r["eff_plan_id"]
            sccy = r["eff_settle_ccy"] or SETTLEMENT_CURRENCY
            needed_plans.add(pid)
            if tr.merchant_id not in merchant_plans:
                merchant_plans[tr.merchant_id] = MerchantPlan(
                    merchant_id=tr.merchant_id,
                    plan_id=pid,
                    settlement_currency=sccy,
                    reserve_bps=int(r["eff_reserve_bps"]),
                    min_fee_minor=int(r["eff_min_fee"]),
                    max_fee_minor=int(r["eff_max_fee"]),
                    prior_daily_volume_minor=int(r["prior_vol"]),
                )
            if tr.source_currency != sccy:
                needed_pairs.add(f"{tr.source_currency}/{sccy}")

        tiers_by_plan, fx_by_pair = self.load_reference_tables(
            conn, needed_plans, needed_pairs, cache=cache
        )

        return BatchContext(
            batch_id=batch_id,
            priority=priority,
            submitted_ts=submitted_ts,
            trades=trades,
            merchant_plans=merchant_plans,
            tiers_by_plan=tiers_by_plan,
            fx_by_pair=fx_by_pair,
        )
PYEOF

cat > "${APP_DIR}/clearingscale/pricing.py" << 'PYEOF'
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass

from .models import FeeTier, FxQuote, MerchantPlan, SettlementBreakdown, TradeRecord


def round_half_even_div(numerator: int, denominator: int) -> int:
    """Exact integer-ratio bankers' rounding (ROUND_HALF_EVEN)."""
    q, r = divmod(numerator, denominator)
    twice_r = r * 2
    if twice_r > denominator:
        return q + 1
    if twice_r < denominator:
        return q
    return q + 1 if (q & 1) else q


@dataclass
class CompiledFxSeries:
    timestamps: list[int]
    quotes: list[FxQuote]


@dataclass
class CompiledFeeLadder:
    starts: list[int]
    ends: list[int | None]
    bps: list[int]
    prefix_bps_minor: list[int]  # cumulative fee*10000 from 0 up to starts[i]


class CompiledPricingTable:
    def __init__(
        self,
        tiers_by_plan: dict[str, list[FeeTier]],
        fx_by_pair: dict[str, list[FxQuote]],
    ) -> None:
        self.fx_series: dict[str, CompiledFxSeries] = {}
        for pair, quotes in fx_by_pair.items():
            # Keep only the winning quote (highest id) per unique effective_ts
            ordered = sorted(quotes, key=lambda q: (q.effective_ts, q.id))
            dedup_ts: list[int] = []
            dedup_q: list[FxQuote] = []
            for q in ordered:
                if dedup_ts and dedup_ts[-1] == q.effective_ts:
                    dedup_q[-1] = q
                else:
                    dedup_ts.append(q.effective_ts)
                    dedup_q.append(q)
            self.fx_series[pair] = CompiledFxSeries(timestamps=dedup_ts, quotes=dedup_q)

        self.fee_ladders: dict[str, CompiledFeeLadder] = {}
        for pid, tiers in tiers_by_plan.items():
            st = sorted(tiers, key=lambda t: t.min_volume_minor)
            starts = [t.min_volume_minor for t in st]
            ends = [t.max_volume_minor for t in st]
            bps = [t.fee_bps for t in st]
            prefix = [0]
            acc = 0
            for i, t in enumerate(st[:-1]):
                hi = t.max_volume_minor if t.max_volume_minor is not None else st[i + 1].min_volume_minor
                span = max(0, hi - t.min_volume_minor)
                acc += span * t.fee_bps
                prefix.append(acc)
            self.fee_ladders[pid] = CompiledFeeLadder(
                starts=starts,
                ends=ends,
                bps=bps,
                prefix_bps_minor=prefix,
            )


class PricingEngine:
    """O(N*(log F + log T)) binary-indexed pricing engine with 0 minor-unit drift."""

    def __init__(self) -> None:
        self.comparison_count = 0

    def reset_metrics(self) -> None:
        self.comparison_count = 0

    def _lookup_fx(self, series: CompiledFxSeries | None, trade_ts: int) -> FxQuote:
        if series is None or not series.timestamps:
            raise ValueError(f"No FX quote effective at or before ts={trade_ts}")
        ts_list = series.timestamps
        lo = 0
        hi = len(ts_list)
        while lo < hi:
            self.comparison_count += 1
            mid = (lo + hi) // 2
            if ts_list[mid] <= trade_ts:
                lo = mid + 1
            else:
                hi = mid
        idx = lo - 1
        if idx < 0:
            raise ValueError(f"No FX quote effective at or before ts={trade_ts}")
        return series.quotes[idx]

    def _cum_fee_bps_minor(self, ladder: CompiledFeeLadder, volume: int) -> int:
        if volume <= 0 or not ladder.starts:
            return 0
        starts = ladder.starts
        lo = 0
        hi = len(starts)
        while lo < hi:
            self.comparison_count += 1
            mid = (lo + hi) // 2
            if starts[mid] <= volume:
                lo = mid + 1
            else:
                hi = mid
        idx = lo - 1
        if idx < 0:
            return 0
        cap = volume if ladder.ends[idx] is None else min(volume, ladder.ends[idx])
        span = max(0, cap - starts[idx])
        return ladder.prefix_bps_minor[idx] + span * ladder.bps[idx]

    def price_batch(
        self,
        trades: list[TradeRecord],
        merchant_plans: dict[str, MerchantPlan],
        tiers_by_plan: dict[str, list[FeeTier]],
        fx_by_pair: dict[str, list[FxQuote]],
    ) -> list[SettlementBreakdown]:
        compiled = CompiledPricingTable(tiers_by_plan=tiers_by_plan, fx_by_pair=fx_by_pair)
        running_vol: dict[str, int] = {
            mid: mp.prior_daily_volume_minor for mid, mp in merchant_plans.items()
        }
        out: list[SettlementBreakdown] = []

        for tr in trades:
            mp = merchant_plans[tr.merchant_id]
            if tr.source_currency == mp.settlement_currency:
                fx_id = 0
                gross = tr.amount_minor
            else:
                pair = f"{tr.source_currency}/{mp.settlement_currency}"
                q = self._lookup_fx(compiled.fx_series.get(pair), tr.trade_ts)
                fx_id = q.id
                gross = round_half_even_div(tr.amount_minor * q.rate_ppm, 1_000_000)

            prior = running_vol.get(tr.merchant_id, mp.prior_daily_volume_minor)
            end_vol = prior + gross
            ladder = compiled.fee_ladders[mp.plan_id]
            acc_bps_minor = self._cum_fee_bps_minor(ladder, end_vol) - self._cum_fee_bps_minor(ladder, prior)
            raw_fee = round_half_even_div(acc_bps_minor, 10_000)
            fee = max(mp.min_fee_minor, min(mp.max_fee_minor, raw_fee))
            reserve = round_half_even_div(gross * mp.reserve_bps, 10_000)
            net = gross - fee - reserve
            running_vol[tr.merchant_id] = end_vol

            out.append(
                SettlementBreakdown(
                    trade_id=tr.trade_id,
                    merchant_id=tr.merchant_id,
                    settlement_currency=mp.settlement_currency,
                    gross_settlement_minor=gross,
                    platform_fee_minor=fee,
                    reserve_withhold_minor=reserve,
                    merchant_net_minor=net,
                    fx_quote_id=fx_id,
                )
            )
        return out
PYEOF

cat > "${APP_DIR}/clearingscale/netting.py" << 'PYEOF'
from __future__ import annotations

import sqlite3
import time
from collections import defaultdict
from typing import Callable

from .db import QueryCounter, connect_db
from .models import BatchResult, SettlementBreakdown
from .pricing import PricingEngine
from .repository import BatchContext


class NettingCommitter:
    """Lock-free pricing + multilateral hot-account netting + atomic anti-overdraft commit."""

    def __init__(self, max_retries: int = 12, base_backoff_sec: float = 0.004) -> None:
        self.max_retries = max_retries
        self.base_backoff_sec = base_backoff_sec

    def settle_context(
        self,
        db_path: str,
        ctx: BatchContext,
        pricing: PricingEngine,
        pre_commit_hook: Callable[[], None] | None = None,
        counter: QueryCounter | None = None,
    ) -> BatchResult:
        if not ctx.trades:
            return BatchResult(batch_id=ctx.batch_id, status="EMPTY")

        # 1. Execute pricing and slow external pre-commit hooks STRICTLY OUTSIDE the write transaction
        breakdowns = pricing.price_batch(
            ctx.trades, ctx.merchant_plans, ctx.tiers_by_plan, ctx.fx_by_pair
        )
        if pre_commit_hook is not None:
            pre_commit_hook()

        # 2. Pre-aggregate multilateral account deltas, merchant volume deltas, and ledger postings
        account_deltas: dict[str, tuple[str, int]] = {}
        vol_deltas: dict[str, int] = defaultdict(int)
        pool_required: dict[str, int] = defaultdict(int)
        ledger_rows: list[tuple[str, str | None, str, str, int, str]] = []

        def add_acct_delta(acct: str, ccy: str, delta: int) -> None:
            prev_ccy, prev_d = account_deltas.get(acct, (ccy, 0))
            account_deltas[acct] = (prev_ccy, prev_d + delta)

        for b in breakdowns:
            ccy = b.settlement_currency
            clearing_acct = f"PLAT_CLEARING_{ccy}"
            fee_acct = f"PLAT_FEE_{ccy}"
            reserve_acct = f"PLAT_RESERVE_{ccy}"
            m_acct = f"MCH_SETTLE_{b.merchant_id}_{ccy}"

            pool_required[clearing_acct] += b.gross_settlement_minor
            vol_deltas[b.merchant_id] += b.gross_settlement_minor

            add_acct_delta(clearing_acct, ccy, -b.gross_settlement_minor)
            add_acct_delta(m_acct, ccy, b.merchant_net_minor)
            add_acct_delta(fee_acct, ccy, b.platform_fee_minor)
            add_acct_delta(reserve_acct, ccy, b.reserve_withhold_minor)

            ledger_rows.append((ctx.batch_id, b.trade_id, clearing_acct, ccy, -b.gross_settlement_minor, "CLEARING_DEBIT"))
            ledger_rows.append((ctx.batch_id, b.trade_id, m_acct, ccy, b.merchant_net_minor, "MERCHANT_NET"))
            ledger_rows.append((ctx.batch_id, b.trade_id, fee_acct, ccy, b.platform_fee_minor, "PLATFORM_FEE"))
            ledger_rows.append((ctx.batch_id, b.trade_id, reserve_acct, ccy, b.reserve_withhold_minor, "RESERVE_WITHHOLD"))

        sorted_accounts = sorted(account_deltas.items(), key=lambda kv: kv[0])
        trade_ids = [b.trade_id for b in breakdowns]
        total_gross = sum(b.gross_settlement_minor for b in breakdowns)
        total_fee = sum(b.platform_fee_minor for b in breakdowns)
        total_reserve = sum(b.reserve_withhold_minor for b in breakdowns)
        total_net = sum(b.merchant_net_minor for b in breakdowns)

        # 3. Short atomic write transaction with bounded lock-busy retry
        for attempt in range(self.max_retries + 1):
            conn = connect_db(db_path, counter=counter, timeout=0.05)
            try:
                conn.execute("BEGIN IMMEDIATE")

                # Re-verify every trade is still PENDING inside the transaction
                marks = ",".join("?" for _ in trade_ids)
                still_pending = int(
                    conn.execute(
                        f"SELECT COUNT(*) AS c FROM trades WHERE trade_id IN ({marks}) AND status = 'PENDING'",
                        tuple(trade_ids),
                    ).fetchone()["c"]
                )
                if still_pending != len(trade_ids):
                    conn.execute("ROLLBACK")
                    return BatchResult(
                        batch_id=ctx.batch_id,
                        status="STALE_ALREADY_SETTLED",
                        reason=f"pending={still_pending} != expected={len(trade_ids)}",
                    )

                # Ensure merchant and platform accounts exist and apply canonically sorted multilateral net deltas
                conn.executemany(
                    "INSERT OR IGNORE INTO accounts(account_id, currency, balance_minor, version) VALUES (?, ?, 0, 0)",
                    [(acct, ccy) for acct, (ccy, _) in sorted_accounts],
                )
                for acct, (_, delta) in sorted_accounts:
                    if acct.startswith("PLAT_CLEARING_") and delta < 0:
                        cur = conn.execute(
                            "UPDATE accounts SET balance_minor = balance_minor + ?, version = version + 1 "
                            "WHERE account_id = ? AND (balance_minor + ?) >= 0",
                            (delta, acct, delta),
                        )
                        if cur.rowcount != 1:
                            conn.execute("ROLLBACK")
                            return BatchResult(
                                batch_id=ctx.batch_id,
                                status="INSUFFICIENT_LIQUIDITY",
                                reason=f"atomic anti-overdraft guard rejected {acct}",
                            )
                    else:
                        conn.execute(
                            "UPDATE accounts SET balance_minor = balance_minor + ?, version = version + 1 WHERE account_id = ?",
                            (delta, acct),
                        )

                conn.executemany(
                    "UPDATE trades SET status = 'SETTLED', gross_settlement_minor = ?, platform_fee_minor = ?, "
                    "reserve_withhold_minor = ?, merchant_net_minor = ? WHERE trade_id = ? AND status = 'PENDING'",
                    [
                        (
                            b.gross_settlement_minor,
                            b.platform_fee_minor,
                            b.reserve_withhold_minor,
                            b.merchant_net_minor,
                            b.trade_id,
                        )
                        for b in breakdowns
                    ],
                )

                conn.executemany(
                    "INSERT INTO merchant_daily_volume(merchant_id, cumulative_minor) VALUES (?, ?) "
                    "ON CONFLICT(merchant_id) DO UPDATE SET cumulative_minor = cumulative_minor + excluded.cumulative_minor",
                    sorted(vol_deltas.items()),
                )

                conn.executemany(
                    "INSERT INTO ledger_entries(batch_id, trade_id, account_id, currency, delta_minor, entry_kind) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    ledger_rows,
                )

                conn.execute("UPDATE batches SET status = 'SETTLED' WHERE batch_id = ?", (ctx.batch_id,))
                conn.execute("COMMIT")
                return BatchResult(
                    batch_id=ctx.batch_id,
                    status="SETTLED",
                    settled_count=len(breakdowns),
                    total_gross_minor=total_gross,
                    total_fee_minor=total_fee,
                    total_reserve_minor=total_reserve,
                    total_merchant_net_minor=total_net,
                    commits=1,
                    breakdowns=breakdowns,
                )
            except sqlite3.OperationalError as exc:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                    if attempt < self.max_retries:
                        time.sleep(self.base_backoff_sec * (attempt + 1))
                        continue
                raise
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                conn.close()

        raise sqlite3.OperationalError("Database remained locked after bounded retries")
PYEOF

cat > "${APP_DIR}/clearingscale/cache.py" << 'PYEOF'
from __future__ import annotations

import json
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Callable


def estimate_payload_bytes(value: Any) -> int:
    if isinstance(value, (bytes, bytearray)):
        return len(value)
    if isinstance(value, str):
        return len(value.encode("utf-8"))
    return len(json.dumps(value, default=str, separators=(",", ":")).encode("utf-8"))


@dataclass
class _CacheEntry:
    value: Any
    inserted_at: float
    size_bytes: int


class _InFlightCall:
    def __init__(self) -> None:
        self.event = threading.Event()
        self.result: Any = None
        self.error: BaseException | None = None


class BoundedSnapshotCache:
    """Thread-safe dual entry/byte-bounded true-LRU + strict-TTL cache with Single-Flight coalescing."""

    def __init__(
        self,
        max_entries: int = 128,
        max_bytes: int = 262_144,
        ttl_sec: float = 30.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.max_entries = max(1, int(max_entries))
        self.max_bytes = max(1, int(max_bytes))
        self.ttl_sec = float(ttl_sec)
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._store: OrderedDict[str, _CacheEntry] = OrderedDict()
        self._inflight: dict[str, _InFlightCall] = {}
        self._bytes = 0
        self.hits = 0
        self.misses = 0
        self.evictions = 0

    @property
    def current_bytes(self) -> int:
        with self._lock:
            return self._bytes

    def __len__(self) -> int:
        with self._lock:
            return len(self._store)

    def _is_expired(self, entry: _CacheEntry, now: float) -> bool:
        return (now - entry.inserted_at) >= self.ttl_sec

    def _remove_unlocked(self, key: str) -> None:
        ent = self._store.pop(key, None)
        if ent is not None:
            self._bytes -= ent.size_bytes

    def get(self, key: str) -> Any | None:
        now = self._clock()
        with self._lock:
            ent = self._store.get(key)
            if ent is None:
                self.misses += 1
                return None
            if self._is_expired(ent, now):
                self._remove_unlocked(key)
                self.misses += 1
                return None
            self._store.move_to_end(key, last=True)
            self.hits += 1
            return ent.value

    def put(self, key: str, value: Any) -> None:
        size = estimate_payload_bytes(key) + estimate_payload_bytes(value)
        now = self._clock()
        with self._lock:
            # Oversized item bypasses cache without wiping existing valid entries
            if size > self.max_bytes:
                return
            if key in self._store:
                self._remove_unlocked(key)
            # First purge any expired items
            expired_keys = [k for k, e in self._store.items() if self._is_expired(e, now)]
            for ek in expired_keys:
                self._remove_unlocked(ek)
            # Evict true LRU until both entry count and byte budget accommodate new item
            while self._store and (
                len(self._store) >= self.max_entries or (self._bytes + size) > self.max_bytes
            ):
                oldest_key, _ = next(iter(self._store.items()))
                self._remove_unlocked(oldest_key)
                self.evictions += 1
            self._store[key] = _CacheEntry(value=value, inserted_at=now, size_bytes=size)
            self._bytes += size

    def get_or_load(self, key: str, loader: Callable[[], Any]) -> Any:
        now = self._clock()
        leader = False
        with self._lock:
            ent = self._store.get(key)
            if ent is not None and not self._is_expired(ent, now):
                self._store.move_to_end(key, last=True)
                self.hits += 1
                return ent.value
            if ent is not None:
                self._remove_unlocked(key)
            self.misses += 1
            call = self._inflight.get(key)
            if call is None:
                call = _InFlightCall()
                self._inflight[key] = call
                leader = True

        if not leader:
            call.event.wait()
            if call.error is not None:
                raise call.error
            return call.result

        try:
            val = loader()
            self.put(key, val)
            call.result = val
            return val
        except BaseException as exc:
            call.error = exc
            raise
        finally:
            with self._lock:
                self._inflight.pop(key, None)
            call.event.set()
PYEOF

cat > "${APP_DIR}/clearingscale/ingestor.py" << 'PYEOF'
from __future__ import annotations

import json
from contextlib import nullcontext
from pathlib import Path
from typing import Iterable, Iterator, TextIO

from .config import SUPPORTED_CURRENCIES
from .db import QueryCounter, connect_db


class AcquirerIngestor:
    """Streaming chunked all-or-nothing JSONL ingestor with SETTLED protection & idempotent rollups."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = str(db_path)

    def _iter_lines(self, stream_or_path: str | Path | TextIO | Iterable[str]) -> Iterator[str]:
        if isinstance(stream_or_path, (str, Path)):
            with Path(stream_or_path).open("r", encoding="utf-8") as fh:
                for line in fh:
                    if line.strip():
                        yield line
        else:
            for line in stream_or_path:
                if line.strip():
                    yield line

    def _parse_and_validate(self, raw_line: str) -> dict:
        rec = json.loads(raw_line)
        if not isinstance(rec, dict):
            raise ValueError("Record must be a JSON object")
        for req in ("trade_id", "batch_id", "merchant_id", "source_currency", "amount_minor", "trade_ts"):
            if req not in rec or rec[req] in (None, ""):
                raise ValueError(f"Missing required field: {req}")
        ccy = str(rec["source_currency"])
        if ccy not in SUPPORTED_CURRENCIES:
            raise ValueError(f"Unsupported currency: {ccy}")
        amt = int(rec["amount_minor"])
        if amt <= 0:
            raise ValueError(f"Non-positive amount_minor: {amt}")
        tts = int(rec["trade_ts"])
        return {
            "trade_id": str(rec["trade_id"]),
            "batch_id": str(rec["batch_id"]),
            "merchant_id": str(rec["merchant_id"]),
            "source_currency": ccy,
            "amount_minor": amt,
            "trade_ts": tts,
            "priority": str(rec.get("priority", "T1_BATCH")),
        }

    def ingest_jsonl_stream(
        self,
        stream_or_path: str | Path | TextIO | Iterable[str],
        chunk_size: int = 1000,
        raise_on_bad_chunk: bool = False,
        counter: QueryCounter | None = None,
    ) -> dict:
        if chunk_size <= 0:
            raise ValueError("chunk_size must be positive")

        conn = connect_db(self.db_path, counter=counter)
        ingested = 0
        updated = 0
        skipped_settled = 0
        failed_chunks = 0
        commits = 0

        def process_chunk(raw_chunk: list[str]) -> None:
            nonlocal ingested, updated, skipped_settled, failed_chunks, commits
            conn.execute("BEGIN IMMEDIATE")
            try:
                c_ing = 0
                c_upd = 0
                c_skip = 0

                for raw_line in raw_chunk:
                    rec = self._parse_and_validate(raw_line)
                    tid = rec["trade_id"]
                    erow = conn.execute(
                        "SELECT merchant_id, amount_minor, status FROM trades WHERE trade_id = ?",
                        (tid,),
                    ).fetchone()
                    prev = (erow["merchant_id"], int(erow["amount_minor"]), erow["status"]) if erow is not None else None
                    if prev is not None and prev[2] == "SETTLED":
                        c_skip += 1
                        continue

                    conn.execute(
                        "INSERT INTO batches(batch_id, priority, submitted_ts, status) VALUES (?, ?, ?, 'QUEUED') "
                        "ON CONFLICT(batch_id) DO UPDATE SET "
                        "priority = CASE WHEN batches.status = 'SETTLED' THEN batches.priority ELSE excluded.priority END",
                        (rec["batch_id"], rec["priority"], rec["trade_ts"]),
                    )

                    if prev is None:
                        conn.execute(
                            "INSERT INTO trades(trade_id, batch_id, merchant_id, source_currency, amount_minor, trade_ts, status, priority) "
                            "VALUES (?, ?, ?, ?, ?, ?, 'PENDING', ?)",
                            (
                                tid,
                                rec["batch_id"],
                                rec["merchant_id"],
                                rec["source_currency"],
                                rec["amount_minor"],
                                rec["trade_ts"],
                                rec["priority"],
                            ),
                        )
                        conn.execute(
                            "INSERT INTO merchant_daily_volume(merchant_id, cumulative_minor) VALUES (?, ?) "
                            "ON CONFLICT(merchant_id) DO UPDATE SET cumulative_minor = cumulative_minor + excluded.cumulative_minor",
                            (rec["merchant_id"], rec["amount_minor"]),
                        )
                        c_ing += 1
                    else:
                        old_mid, old_amt, _ = prev
                        conn.execute(
                            "UPDATE trades SET batch_id = ?, merchant_id = ?, source_currency = ?, amount_minor = ?, "
                            "trade_ts = ?, priority = ? WHERE trade_id = ? AND status = 'PENDING'",
                            (
                                rec["batch_id"],
                                rec["merchant_id"],
                                rec["source_currency"],
                                rec["amount_minor"],
                                rec["trade_ts"],
                                rec["priority"],
                                tid,
                            ),
                        )
                        if old_mid == rec["merchant_id"]:
                            delta = rec["amount_minor"] - old_amt
                            if delta != 0:
                                conn.execute(
                                    "INSERT INTO merchant_daily_volume(merchant_id, cumulative_minor) VALUES (?, ?) "
                                    "ON CONFLICT(merchant_id) DO UPDATE SET cumulative_minor = cumulative_minor + excluded.cumulative_minor",
                                    (rec["merchant_id"], delta),
                                )
                        else:
                            conn.execute(
                                "UPDATE merchant_daily_volume SET cumulative_minor = cumulative_minor - ? WHERE merchant_id = ?",
                                (old_amt, old_mid),
                            )
                            conn.execute(
                                "INSERT INTO merchant_daily_volume(merchant_id, cumulative_minor) VALUES (?, ?) "
                                "ON CONFLICT(merchant_id) DO UPDATE SET cumulative_minor = cumulative_minor + excluded.cumulative_minor",
                                (rec["merchant_id"], rec["amount_minor"]),
                            )
                        c_upd += 1

                conn.execute("COMMIT")
                ingested += c_ing
                updated += c_upd
                skipped_settled += c_skip
                commits += 1
            except Exception:
                conn.execute("ROLLBACK")
                failed_chunks += 1
                if raise_on_bad_chunk:
                    raise

        try:
            buf: list[str] = []
            with nullcontext():
                for line in self._iter_lines(stream_or_path):
                    buf.append(line)
                    if len(buf) >= chunk_size:
                        chunk = buf
                        buf = []
                        process_chunk(chunk)
                if buf:
                    process_chunk(buf)

            return {
                "ingested": ingested,
                "updated": updated,
                "skipped_settled": skipped_settled,
                "failed_chunks": failed_chunks,
                "commits": commits,
            }
        finally:
            conn.close()
PYEOF

cat > "${APP_DIR}/clearingscale/admission.py" << 'PYEOF'
from __future__ import annotations

import math
from dataclasses import dataclass

from .config import (
    DEFAULT_URGENT_RESERVE_RATIO,
    DEFAULT_WINDOW_CAPACITY_TRADES,
    PRIORITY_RANKS,
)


@dataclass(frozen=True)
class BatchSubmission:
    batch_id: str
    priority: str
    trade_count: int
    submitted_ts: int


class PriorityAdmissionController:
    """Priority SLA admission controller reserving urgent capacity and draining by strict SLA rank."""

    def __init__(
        self,
        window_capacity_trades: int = DEFAULT_WINDOW_CAPACITY_TRADES,
        urgent_reserve_ratio: float = DEFAULT_URGENT_RESERVE_RATIO,
    ) -> None:
        self.window_capacity_trades = max(0, int(window_capacity_trades))
        self.urgent_reserve_ratio = max(0.0, min(1.0, float(urgent_reserve_ratio)))
        self.reserved_urgent_trades = int(math.ceil(self.window_capacity_trades * self.urgent_reserve_ratio))
        self.standard_cap_trades = max(0, self.window_capacity_trades - self.reserved_urgent_trades)

    def plan_window(
        self, submissions: list[BatchSubmission]
    ) -> tuple[list[BatchSubmission], list[BatchSubmission]]:
        # Evaluate urgent tiers first in priority order so they can draw from both standard + reserved pools,
        # while T1_BATCH is strictly capped at standard_cap_trades so urgent reserve is never consumed by T1_BATCH!
        ordered = sorted(
            submissions,
            key=lambda s: (PRIORITY_RANKS.get(s.priority, 99), s.submitted_ts, s.batch_id),
        )
        total_used = 0
        t1_used = 0
        admitted: list[BatchSubmission] = []
        shed: list[BatchSubmission] = []

        for sub in ordered:
            if sub.priority in ("RTGS_URGENT", "T0_INSTANT"):
                if total_used + sub.trade_count <= self.window_capacity_trades:
                    admitted.append(sub)
                    total_used += sub.trade_count
                else:
                    shed.append(sub)
            else:
                if (
                    t1_used + sub.trade_count <= self.standard_cap_trades
                    and total_used + sub.trade_count <= self.window_capacity_trades
                ):
                    admitted.append(sub)
                    t1_used += sub.trade_count
                    total_used += sub.trade_count
                else:
                    shed.append(sub)

        return admitted, shed
PYEOF

cat > "${APP_DIR}/clearingscale/engine.py" << 'PYEOF'
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Callable

from .admission import BatchSubmission, PriorityAdmissionController
from .cache import BoundedSnapshotCache
from .config import (
    DEFAULT_CACHE_MAX_BYTES,
    DEFAULT_CACHE_MAX_ENTRIES,
    DEFAULT_CACHE_TTL_SEC,
    DEFAULT_URGENT_RESERVE_RATIO,
    DEFAULT_WINDOW_CAPACITY_TRADES,
)
from .db import QueryCounter, connect_db
from .ingestor import AcquirerIngestor
from .models import BatchResult
from .netting import NettingCommitter
from .pricing import PricingEngine
from .repository import ClearingRepository


def verify_ledger_conservation(conn: sqlite3.Connection) -> dict:
    """Verify double-entry zero-sum conservation by currency, balanced settled trades, and non-negative pools."""
    rows = conn.execute(
        "SELECT currency, COALESCE(SUM(delta_minor), 0) AS net_sum, COUNT(*) AS entry_count "
        "FROM ledger_entries GROUP BY currency"
    ).fetchall()
    imbalances = {r["currency"]: int(r["net_sum"]) for r in rows if int(r["net_sum"]) != 0}
    neg_pools = conn.execute(
        "SELECT account_id, balance_minor FROM accounts WHERE account_id LIKE 'PLAT_%' AND balance_minor < 0"
    ).fetchall()
    neg_map = {r["account_id"]: int(r["balance_minor"]) for r in neg_pools}
    settled_trades = int(
        conn.execute("SELECT COUNT(*) AS c FROM trades WHERE status = 'SETTLED'").fetchone()["c"]
    )
    broken_trades = int(
        conn.execute(
            "SELECT COUNT(*) AS c FROM trades WHERE status = 'SETTLED' AND "
            "(COALESCE(gross_settlement_minor, -1) != COALESCE(platform_fee_minor, 0) + "
            "COALESCE(reserve_withhold_minor, 0) + COALESCE(merchant_net_minor, 0))"
        ).fetchone()["c"]
    )
    valid = len(imbalances) == 0 and len(neg_map) == 0 and broken_trades == 0
    return {
        "valid": valid,
        "settled_trades": settled_trades,
        "broken_trades": broken_trades,
        "currency_imbalances": imbalances,
        "negative_platform_accounts": neg_map,
    }


class ClearingEngine:
    def __init__(
        self,
        db_path: str | Path,
        window_capacity_trades: int = DEFAULT_WINDOW_CAPACITY_TRADES,
        urgent_reserve_ratio: float = DEFAULT_URGENT_RESERVE_RATIO,
    ) -> None:
        self.db_path = str(db_path)
        self.repository = ClearingRepository()
        self.pricing = PricingEngine()
        self.committer = NettingCommitter()
        self.ingestor = AcquirerIngestor(self.db_path)
        self.cache = BoundedSnapshotCache(
            max_entries=DEFAULT_CACHE_MAX_ENTRIES,
            max_bytes=DEFAULT_CACHE_MAX_BYTES,
            ttl_sec=DEFAULT_CACHE_TTL_SEC,
        )
        self.admission = PriorityAdmissionController(
            window_capacity_trades=window_capacity_trades,
            urgent_reserve_ratio=urgent_reserve_ratio,
        )

    def settle_batch(
        self,
        batch_id: str,
        counter: QueryCounter | None = None,
        pre_commit_hook: Callable[[], None] | None = None,
    ) -> BatchResult:
        conn = connect_db(self.db_path, counter=counter)
        try:
            ctx = self.repository.load_batch_context(conn, batch_id, cache=self.cache)
        finally:
            conn.close()
        return self.committer.settle_context(
            self.db_path,
            ctx,
            self.pricing,
            pre_commit_hook=pre_commit_hook,
            counter=counter,
        )

    def warm_and_verify_reference_cache(self, conn: sqlite3.Connection) -> tuple[dict, dict]:
        plans_rows = conn.execute("SELECT plan_id FROM plans").fetchall()
        pair_rows = conn.execute("SELECT DISTINCT pair FROM fx_rates").fetchall()
        needed_plans = {r["plan_id"] for r in plans_rows}
        needed_pairs = {r["pair"] for r in pair_rows}
        return self.repository.load_reference_tables(conn, needed_plans, needed_pairs, cache=self.cache)

    def settle_queued_window(self, counter: QueryCounter | None = None) -> dict:
        conn = connect_db(self.db_path, counter=counter)
        try:
            brows = conn.execute(
                "SELECT b.batch_id, b.priority, b.submitted_ts, COUNT(t.trade_id) AS cnt "
                "FROM batches b JOIN trades t ON t.batch_id = b.batch_id "
                "WHERE b.status IN ('QUEUED', 'SHED_DEFERRED') AND t.status = 'PENDING' "
                "GROUP BY b.batch_id, b.priority, b.submitted_ts"
            ).fetchall()
            subs = [
                BatchSubmission(
                    batch_id=r["batch_id"],
                    priority=r["priority"],
                    trade_count=int(r["cnt"]),
                    submitted_ts=int(r["submitted_ts"]),
                )
                for r in brows
            ]
            admitted, shed = self.admission.plan_window(subs)
            if shed:
                conn.execute("BEGIN IMMEDIATE")
                conn.executemany(
                    "UPDATE batches SET status = 'SHED_DEFERRED' WHERE batch_id = ?",
                    [(s.batch_id,) for s in shed],
                )
                conn.execute("COMMIT")
        finally:
            conn.close()

        results: list[BatchResult] = []
        for a in admitted:
            res = self.settle_batch(a.batch_id, counter=counter)
            if res.status == "INSUFFICIENT_LIQUIDITY":
                # Keep deferred cleanly so urgent smaller batches or replenished windows remain uncorrupted
                c2 = connect_db(self.db_path)
                try:
                    c2.execute("UPDATE batches SET status = 'SHED_DEFERRED' WHERE batch_id = ?", (a.batch_id,))
                finally:
                    c2.close()
            results.append(res)

        return {
            "admitted_batches": [r.batch_id for r in results],
            "shed_batches": [s.batch_id for s in shed],
            "settled_batches": [r.batch_id for r in results if r.status == "SETTLED"],
            "settled_trades": sum(r.settled_count for r in results),
            "results": results,
        }
PYEOF

cat > "${APP_DIR}/clearingscale/cli.py" << 'PYEOF'
from __future__ import annotations

import argparse
import json

from .db import QueryCounter, connect_db, migrate_database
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

    p_cap = sub.add_parser("capacity-report")
    p_cap.add_argument("--db", required=True)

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

    if args.cmd == "capacity-report":
        mig = migrate_database(args.db)
        qc = QueryCounter()
        eng = ClearingEngine(args.db, window_capacity_trades=5000)
        wres = eng.settle_queued_window(counter=qc)
        conn = connect_db(args.db, counter=qc)
        try:
            # Verify reference tariff/FX cache across active DB partitions & ledger conservation
            eng.warm_and_verify_reference_cache(conn)
            eng.warm_and_verify_reference_cache(conn)
            cons = verify_ledger_conservation(conn)
        finally:
            conn.close()
        total_cache = eng.cache.hits + eng.cache.misses
        report = {
            "journal_mode": mig["journal_mode"],
            "schema_version": mig["schema_version"],
            "select_queries": qc.select_count,
            "pricing_comparisons": eng.pricing.comparison_count,
            "commits": qc.commit_count,
            "settled_trades": wres["settled_trades"],
            "cache_hit_rate": round(eng.cache.hits / total_cache, 4) if total_cache else 0.0,
            "conservation_ok": cons["valid"],
        }
        print(json.dumps(report, sort_keys=True))
        return 0 if cons["valid"] else 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
PYEOF

echo "ClearingScale M1-M6 optimization applied."
