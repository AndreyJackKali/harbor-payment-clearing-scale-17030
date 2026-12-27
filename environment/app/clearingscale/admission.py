from __future__ import annotations

from dataclasses import dataclass

from .config import DEFAULT_URGENT_RESERVE_RATIO, DEFAULT_WINDOW_CAPACITY_TRADES


@dataclass(frozen=True)
class BatchSubmission:
    batch_id: str
    priority: str
    trade_count: int
    submitted_ts: int


class PriorityAdmissionController:
    """Baseline v1 controller: naive FIFO admission without urgent reserves or priority ordering."""

    def __init__(
        self,
        window_capacity_trades: int = DEFAULT_WINDOW_CAPACITY_TRADES,
        urgent_reserve_ratio: float = DEFAULT_URGENT_RESERVE_RATIO,
    ) -> None:
        self.window_capacity_trades = window_capacity_trades
        self.urgent_reserve_ratio = urgent_reserve_ratio

    def plan_window(
        self, submissions: list[BatchSubmission]
    ) -> tuple[list[BatchSubmission], list[BatchSubmission]]:
        used = 0
        admitted: list[BatchSubmission] = []
        shed: list[BatchSubmission] = []
        for sub in submissions:
            if used + sub.trade_count <= self.window_capacity_trades:
                admitted.append(sub)
                used += sub.trade_count
            else:
                shed.append(sub)
        return admitted, shed
