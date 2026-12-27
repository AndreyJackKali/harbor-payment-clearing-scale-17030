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
    """Verify double-entry zero-sum conservation by currency and non-negative clearing pools."""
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
    valid = len(imbalances) == 0 and len(neg_map) == 0
    return {
        "valid": valid,
        "settled_trades": settled_trades,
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
            ctx = self.repository.load_batch_context(conn, batch_id)
        finally:
            conn.close()
        return self.committer.settle_context(
            self.db_path,
            ctx,
            self.pricing,
            pre_commit_hook=pre_commit_hook,
            counter=counter,
        )

    def settle_queued_window(self, counter: QueryCounter | None = None) -> dict:
        conn = connect_db(self.db_path, counter=counter)
        try:
            brows = conn.execute(
                "SELECT b.batch_id, b.priority, b.submitted_ts, COUNT(t.trade_id) AS cnt "
                "FROM batches b JOIN trades t ON t.batch_id = b.batch_id "
                "WHERE b.status IN ('QUEUED', 'SHED_DEFERRED') AND t.status = 'PENDING' "
                "GROUP BY b.batch_id, b.priority, b.submitted_ts "
                "ORDER BY b.submitted_ts ASC, b.batch_id ASC"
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
            for s in shed:
                conn.execute(
                    "UPDATE batches SET status = 'SHED_DEFERRED' WHERE batch_id = ?", (s.batch_id,)
                )
        finally:
            conn.close()

        results: list[BatchResult] = []
        for a in admitted:
            results.append(self.settle_batch(a.batch_id, counter=counter))

        return {
            "admitted_batches": [r.batch_id for r in results],
            "shed_batches": [s.batch_id for s in shed],
            "settled_batches": [r.batch_id for r in results if r.status == "SETTLED"],
            "settled_trades": sum(r.settled_count for r in results),
            "results": results,
        }
