from __future__ import annotations

from typing import Callable

from .db import QueryCounter, connect_db
from .models import BatchResult, SettlementBreakdown
from .pricing import PricingEngine
from .repository import BatchContext


class NettingCommitter:
    """Baseline v1 committer: holds write lock during pricing/hooks and updates hot rows per trade."""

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

        conn = connect_db(db_path, counter=counter, timeout=0.05)
        try:
            conn.execute("BEGIN IMMEDIATE")
            if pre_commit_hook is not None:
                pre_commit_hook()
            breakdowns = pricing.price_batch(
                ctx.trades, ctx.merchant_plans, ctx.tiers_by_plan, ctx.fx_by_pair
            )
            total_gross = sum(b.gross_settlement_minor for b in breakdowns)
            ccy = breakdowns[0].settlement_currency
            clearing_acct = f"PLAT_CLEARING_{ccy}"
            fee_acct = f"PLAT_FEE_{ccy}"
            reserve_acct = f"PLAT_RESERVE_{ccy}"

            row = conn.execute(
                "SELECT balance_minor FROM accounts WHERE account_id = ?", (clearing_acct,)
            ).fetchone()
            avail = int(row["balance_minor"]) if row else 0
            if avail < total_gross:
                conn.execute("ROLLBACK")
                return BatchResult(
                    batch_id=ctx.batch_id,
                    status="INSUFFICIENT_LIQUIDITY",
                    reason=f"avail={avail} < gross={total_gross}",
                )

            # Per-trade hot-account writes inside write transaction
            for b in breakdowns:
                m_acct = f"MCH_SETTLE_{b.merchant_id}_{b.settlement_currency}"
                conn.execute(
                    "INSERT OR IGNORE INTO accounts(account_id, currency, balance_minor, version) VALUES (?, ?, 0, 0)",
                    (m_acct, b.settlement_currency),
                )
                conn.execute(
                    "UPDATE accounts SET balance_minor = balance_minor - ?, version = version + 1 WHERE account_id = ?",
                    (b.gross_settlement_minor, clearing_acct),
                )
                conn.execute(
                    "UPDATE accounts SET balance_minor = balance_minor + ?, version = version + 1 WHERE account_id = ?",
                    (b.merchant_net_minor, m_acct),
                )
                conn.execute(
                    "UPDATE accounts SET balance_minor = balance_minor + ?, version = version + 1 WHERE account_id = ?",
                    (b.platform_fee_minor, fee_acct),
                )
                conn.execute(
                    "UPDATE accounts SET balance_minor = balance_minor + ?, version = version + 1 WHERE account_id = ?",
                    (b.reserve_withhold_minor, reserve_acct),
                )
                conn.execute(
                    "UPDATE trades SET status = 'SETTLED', gross_settlement_minor = ?, platform_fee_minor = ?, "
                    "reserve_withhold_minor = ?, merchant_net_minor = ? WHERE trade_id = ?",
                    (
                        b.gross_settlement_minor,
                        b.platform_fee_minor,
                        b.reserve_withhold_minor,
                        b.merchant_net_minor,
                        b.trade_id,
                    ),
                )
                conn.execute(
                    "INSERT INTO merchant_daily_volume(merchant_id, cumulative_minor) VALUES (?, ?) "
                    "ON CONFLICT(merchant_id) DO UPDATE SET cumulative_minor = cumulative_minor + excluded.cumulative_minor",
                    (b.merchant_id, b.gross_settlement_minor),
                )
                for acct, delta, kind in (
                    (clearing_acct, -b.gross_settlement_minor, "CLEARING_DEBIT"),
                    (m_acct, b.merchant_net_minor, "MERCHANT_NET"),
                    (fee_acct, b.platform_fee_minor, "PLATFORM_FEE"),
                    (reserve_acct, b.reserve_withhold_minor, "RESERVE_WITHHOLD"),
                ):
                    conn.execute(
                        "INSERT INTO ledger_entries(batch_id, trade_id, account_id, currency, delta_minor, entry_kind) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (ctx.batch_id, b.trade_id, acct, b.settlement_currency, delta, kind),
                    )

            conn.execute("UPDATE batches SET status = 'SETTLED' WHERE batch_id = ?", (ctx.batch_id,))
            conn.execute("COMMIT")
            return BatchResult(
                batch_id=ctx.batch_id,
                status="SETTLED",
                settled_count=len(breakdowns),
                total_gross_minor=total_gross,
                total_fee_minor=sum(b.platform_fee_minor for b in breakdowns),
                total_reserve_minor=sum(b.reserve_withhold_minor for b in breakdowns),
                total_merchant_net_minor=sum(b.merchant_net_minor for b in breakdowns),
                commits=1,
                breakdowns=breakdowns,
            )
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            conn.close()
