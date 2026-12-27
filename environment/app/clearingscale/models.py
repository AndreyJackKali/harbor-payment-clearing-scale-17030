from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class TradeRecord:
    trade_id: str
    batch_id: str
    merchant_id: str
    source_currency: str
    amount_minor: int
    trade_ts: int
    status: str = "PENDING"
    priority: str = "T1_BATCH"


@dataclass(frozen=True)
class FeeTier:
    plan_id: str
    min_volume_minor: int
    max_volume_minor: int | None
    fee_bps: int


@dataclass(frozen=True)
class MerchantPlan:
    merchant_id: str
    plan_id: str
    settlement_currency: str
    reserve_bps: int
    min_fee_minor: int
    max_fee_minor: int
    prior_daily_volume_minor: int = 0


@dataclass(frozen=True)
class FxQuote:
    id: int
    pair: str
    effective_ts: int
    rate_ppm: int  # 1_000_000 == 1.000000 settlement units per source minor unit


@dataclass(frozen=True)
class SettlementBreakdown:
    trade_id: str
    merchant_id: str
    settlement_currency: str
    gross_settlement_minor: int
    platform_fee_minor: int
    reserve_withhold_minor: int
    merchant_net_minor: int
    fx_quote_id: int


@dataclass
class BatchResult:
    batch_id: str
    status: str
    settled_count: int = 0
    total_gross_minor: int = 0
    total_fee_minor: int = 0
    total_reserve_minor: int = 0
    total_merchant_net_minor: int = 0
    commits: int = 0
    reason: str = ""
    breakdowns: list[SettlementBreakdown] = field(default_factory=list)
