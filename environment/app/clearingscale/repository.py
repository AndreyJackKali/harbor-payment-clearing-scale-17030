from __future__ import annotations

import sqlite3
from dataclasses import dataclass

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
    """Baseline v1 repository using per-trade N+1 nested SQL queries."""

    def load_batch_context(self, conn: sqlite3.Connection, batch_id: str) -> BatchContext:
        brow = conn.execute(
            "SELECT batch_id, priority, submitted_ts FROM batches WHERE batch_id = ?",
            (batch_id,),
        ).fetchone()
        priority = brow["priority"] if brow else "T1_BATCH"
        submitted_ts = int(brow["submitted_ts"]) if brow else 0

        trows = conn.execute(
            "SELECT trade_id, batch_id, merchant_id, source_currency, amount_minor, trade_ts, status, priority "
            "FROM trades WHERE batch_id = ? AND status = 'PENDING' ORDER BY trade_ts ASC, trade_id ASC",
            (batch_id,),
        ).fetchall()

        trades: list[TradeRecord] = []
        merchant_plans: dict[str, MerchantPlan] = {}
        tiers_by_plan: dict[str, list[FeeTier]] = {}
        fx_by_pair: dict[str, list[FxQuote]] = {}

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

            # N+1 bottleneck 1: per-trade merchant + plan lookup
            mrow = conn.execute(
                "SELECT merchant_id, plan_id FROM merchants WHERE merchant_id = ?",
                (tr.merchant_id,),
            ).fetchone()
            plan_id = mrow["plan_id"] if mrow else DEFAULT_PLAN_ID
            prow = conn.execute(
                "SELECT plan_id, settlement_currency, reserve_bps, min_fee_minor, max_fee_minor FROM plans WHERE plan_id = ?",
                (plan_id,),
            ).fetchone()
            if prow is None:
                prow = conn.execute(
                    "SELECT plan_id, settlement_currency, reserve_bps, min_fee_minor, max_fee_minor FROM plans WHERE plan_id = ?",
                    (DEFAULT_PLAN_ID,),
                ).fetchone()
            vrow = conn.execute(
                "SELECT cumulative_minor FROM merchant_daily_volume WHERE merchant_id = ?",
                (tr.merchant_id,),
            ).fetchone()
            prior_vol = int(vrow["cumulative_minor"]) if vrow else 0
            merchant_plans[tr.merchant_id] = MerchantPlan(
                merchant_id=tr.merchant_id,
                plan_id=prow["plan_id"],
                settlement_currency=prow["settlement_currency"],
                reserve_bps=int(prow["reserve_bps"]),
                min_fee_minor=int(prow["min_fee_minor"]),
                max_fee_minor=int(prow["max_fee_minor"]),
                prior_daily_volume_minor=prior_vol,
            )

            # N+1 bottleneck 2: per-trade fee tiers lookup
            frows = conn.execute(
                "SELECT plan_id, min_volume_minor, max_volume_minor, fee_bps FROM fee_tiers WHERE plan_id = ? ORDER BY min_volume_minor ASC",
                (prow["plan_id"],),
            ).fetchall()
            tiers_by_plan[prow["plan_id"]] = [
                FeeTier(
                    plan_id=fr["plan_id"],
                    min_volume_minor=int(fr["min_volume_minor"]),
                    max_volume_minor=int(fr["max_volume_minor"]) if fr["max_volume_minor"] is not None else None,
                    fee_bps=int(fr["fee_bps"]),
                )
                for fr in frows
            ]

            # N+1 bottleneck 3: per-trade FX table lookup
            pair = f"{tr.source_currency}/{prow['settlement_currency'] or SETTLEMENT_CURRENCY}"
            if tr.source_currency != prow["settlement_currency"]:
                xrows = conn.execute(
                    "SELECT id, pair, effective_ts, rate_ppm FROM fx_rates WHERE pair = ?",
                    (pair,),
                ).fetchall()
                fx_by_pair[pair] = [
                    FxQuote(
                        id=int(xr["id"]),
                        pair=xr["pair"],
                        effective_ts=int(xr["effective_ts"]),
                        rate_ppm=int(xr["rate_ppm"]),
                    )
                    for xr in xrows
                ]

        return BatchContext(
            batch_id=batch_id,
            priority=priority,
            submitted_ts=submitted_ts,
            trades=trades,
            merchant_plans=merchant_plans,
            tiers_by_plan=tiers_by_plan,
            fx_by_pair=fx_by_pair,
        )
