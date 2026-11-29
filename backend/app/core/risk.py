"""Risk manager. Every order -- paper or live -- must pass `check_entry` first.

Design rules:
- Position size comes only from fixed config and the *remaining* loss budget, so it can
  only shrink after losses. There is no code path that sizes up to recover losses.
- A stop-loss is mandatory and on the correct side of entry.
- A stop-loss limits *planned* loss; gaps and slippage can make real losses larger.
  We size using a slippage buffer for that reason.
"""
import math
from dataclasses import dataclass, field
from typing import List, Optional, Set

from ..models import Side, TradingConfig

SLIPPAGE_BUFFER = 0.15  # assume real loss can be 15% worse than stop distance


@dataclass
class RiskState:
    realized_pnl_today: float = 0.0
    trades_today: int = 0
    open_exposure: float = 0.0
    open_symbols: Set[str] = field(default_factory=set)
    suspended: bool = False
    suspend_reason: Optional[str] = None
    kill_switch: bool = False
    seen_keys: Set[str] = field(default_factory=set)


@dataclass
class RiskDecision:
    allowed: bool
    quantity: float  # int for whole-share markets
    reasons: List[str]

    @property
    def message(self) -> str:
        return "; ".join(self.reasons)


def remaining_loss_budget(cfg: TradingConfig, st: RiskState) -> float:
    return max(0.0, cfg.max_daily_loss + min(st.realized_pnl_today, 0.0))


def floor_qty(x: float, step: float = 1) -> float:
    """Round a quantity DOWN to the market's share step (1 = whole shares, 0.0001 = fractional)."""
    if step >= 1:
        return math.floor(x)
    n = math.floor(x / step + 1e-9)  # tolerance: 0.3/0.0001 must not become 2999
    return round(n * step, 6)


def position_size(cfg: TradingConfig, st: RiskState, entry: float, stop: float, qty_step: float = 1):
    per_share_risk = abs(entry - stop) * (1 + SLIPPAGE_BUFFER)
    if per_share_risk <= 0 or entry <= 0:
        return 0
    risk_budget = min(cfg.max_loss_per_trade, remaining_loss_budget(cfg, st))
    exposure_left = cfg.capital * cfg.max_exposure_pct / 100 - st.open_exposure
    raw = min(risk_budget / per_share_risk, cfg.capital * cfg.capital_per_trade_pct / 100 / entry,
              max(exposure_left, 0) / entry)
    return max(0, floor_qty(raw, qty_step))


def update_suspension(cfg: TradingConfig, st: RiskState) -> None:
    if st.realized_pnl_today <= -cfg.max_daily_loss and not st.suspended:
        st.suspended = True
        st.suspend_reason = "Daily loss limit reached. Trading suspended until next session."


def check_entry(cfg: TradingConfig, st: RiskState, *, symbol: str, side: Side, entry: float,
                stop: Optional[float], target: Optional[float], idempotency_key: str,
                data_ok: bool, data_reason: str = "", market_ok: bool = True,
                market_reason: str = "", requested_qty: Optional[float] = None, qty_step: float = 1,
                min_order_value: float = 0) -> RiskDecision:
    reasons: List[str] = []

    if st.kill_switch:
        reasons.append("Emergency stop is active")
    if st.suspended:
        reasons.append(st.suspend_reason or "Trading suspended")
    if idempotency_key in st.seen_keys:
        reasons.append("Duplicate order (same idempotency key already submitted)")
    if not data_ok:
        reasons.append(f"Market data unreliable: {data_reason}")
    if not market_ok:
        reasons.append(f"Market conditions unsuitable: {market_reason}")
    if st.trades_today >= cfg.max_trades_per_day:
        reasons.append(f"Max trades per day ({cfg.max_trades_per_day}) reached")
    if symbol in st.open_symbols:
        reasons.append(f"Already holding a position in {symbol}")
    if cfg.daily_profit_target and st.realized_pnl_today >= cfg.daily_profit_target:
        reasons.append("Daily profit target reached; no new entries today")

    if stop is None or stop <= 0:
        reasons.append("Stop-loss is mandatory")
    elif side == Side.BUY and stop >= entry:
        reasons.append("Stop-loss must be below entry for a BUY")
    elif side == Side.SELL and stop <= entry:
        reasons.append("Stop-loss must be above entry for a SELL")

    if target is None:
        reasons.append("Target is required")
    elif stop is not None and stop > 0 and not reasons:
        rr = abs(target - entry) / abs(entry - stop)
        if rr < cfg.min_risk_reward:
            reasons.append(f"Risk/reward {rr:.2f} below minimum {cfg.min_risk_reward}")

    qty = 0
    if not reasons:
        qty = position_size(cfg, st, entry, stop, qty_step)  # type: ignore[arg-type]
        if requested_qty is not None:
            qty = min(qty, requested_qty)  # caller can ask for less, never more
        if qty < qty_step:
            reasons.append("Position size is zero within risk/capital limits")
        elif qty * entry < min_order_value:
            reasons.append(f"Order value below the platform minimum (Rs {min_order_value:,.0f})")

    return RiskDecision(allowed=not reasons, quantity=qty if not reasons else 0, reasons=reasons or ["OK"])
