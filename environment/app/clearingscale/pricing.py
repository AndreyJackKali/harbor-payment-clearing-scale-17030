from __future__ import annotations

from decimal import Decimal, ROUND_HALF_EVEN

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


class PricingEngine:
    """Baseline v1 pricing engine: accurate ROUND_HALF_EVEN math, but O(N*(F+T)) linear scans."""

    def __init__(self) -> None:
        self.comparison_count = 0

    def reset_metrics(self) -> None:
        self.comparison_count = 0

    def _find_as_of_fx_linear(self, quotes: list[FxQuote], trade_ts: int) -> FxQuote:
        best: FxQuote | None = None
        for q in quotes:
            self.comparison_count += 1
            if q.effective_ts <= trade_ts:
                if best is None or (q.effective_ts, q.id) > (best.effective_ts, best.id):
                    best = q
        if best is None:
            raise ValueError(f"No FX quote effective at or before ts={trade_ts}")
        return best

    def _compute_progressive_fee_linear(
        self,
        gross_minor: int,
        prior_volume_minor: int,
        tiers: list[FeeTier],
        min_fee_minor: int,
        max_fee_minor: int,
    ) -> int:
        start = prior_volume_minor
        end = prior_volume_minor + gross_minor
        acc_bps_minor = 0
        for t in sorted(tiers, key=lambda x: x.min_volume_minor):
            self.comparison_count += 1
            lo = max(start, t.min_volume_minor)
            hi = end if t.max_volume_minor is None else min(end, t.max_volume_minor)
            if hi > lo:
                acc_bps_minor += (hi - lo) * t.fee_bps
        raw_fee = int(
            (Decimal(acc_bps_minor) / Decimal(10_000)).quantize(Decimal("1"), rounding=ROUND_HALF_EVEN)
        )
        return max(min_fee_minor, min(max_fee_minor, raw_fee))

    def price_batch(
        self,
        trades: list[TradeRecord],
        merchant_plans: dict[str, MerchantPlan],
        tiers_by_plan: dict[str, list[FeeTier]],
        fx_by_pair: dict[str, list[FxQuote]],
    ) -> list[SettlementBreakdown]:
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
                q = self._find_as_of_fx_linear(fx_by_pair.get(pair, []), tr.trade_ts)
                fx_id = q.id
                gross = round_half_even_div(tr.amount_minor * q.rate_ppm, 1_000_000)

            prior = running_vol.get(tr.merchant_id, mp.prior_daily_volume_minor)
            fee = self._compute_progressive_fee_linear(
                gross_minor=gross,
                prior_volume_minor=prior,
                tiers=tiers_by_plan[mp.plan_id],
                min_fee_minor=mp.min_fee_minor,
                max_fee_minor=mp.max_fee_minor,
            )
            reserve = round_half_even_div(gross * mp.reserve_bps, 10_000)
            net = gross - fee - reserve
            running_vol[tr.merchant_id] = prior + gross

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
