from datetime import datetime
from enum import Enum
from typing import Dict, List, Optional, Union

from pydantic import BaseModel, Field, model_validator


class Mode(str, Enum):
    PAPER = "paper"
    MANUAL_APPROVAL = "manual_approval"
    AUTOMATED = "automated"


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


# Share quantity: whole shares on NSE (int), fractional on US stocks (float, e.g. 0.6214).
# Union keeps an int an int, so whole-share quantities still serialize as 2, not 2.0.
Qty = Union[int, float]


class TradingConfig(BaseModel):
    capital: float = Field(gt=0, description="Money allocated to trading (Rs)")
    max_daily_loss: float = Field(gt=0, description="Stop trading for the day after losing this much (Rs)")
    max_loss_per_trade: float = Field(gt=0, description="Max planned loss on any one trade (Rs)")
    daily_profit_target: float = Field(ge=0, description="Optional: stop opening new trades after reaching this (Rs)")
    capital_per_trade_pct: float = Field(gt=0, le=100, description="Max % of capital in a single position")
    max_exposure_pct: float = Field(default=50, gt=0, le=100, description="Max % of capital across all open positions")
    max_trades_per_day: int = Field(default=5, ge=1, le=50)
    min_risk_reward: float = Field(default=1.5, ge=1)
    max_atr_pct: float = Field(default=4.0, gt=0, description="Skip stocks whose ATR is above this % of price")
    max_index_move_pct: float = Field(default=1.5, gt=0, description="Pause when NIFTY moves more than this % intraday")
    mode: Mode = Mode.PAPER
    live_enabled: bool = False

    @model_validator(mode="after")
    def _check(self):
        if self.max_daily_loss > self.capital:
            raise ValueError("max_daily_loss cannot exceed capital")
        if self.max_loss_per_trade > self.max_daily_loss:
            raise ValueError("max_loss_per_trade cannot exceed max_daily_loss")
        if self.mode == Mode.AUTOMATED:
            raise ValueError("Automated live trading is Phase 9 and is not available.")
        if self.mode != Mode.PAPER and not self.live_enabled:
            raise ValueError("Live modes are locked. Complete the paper-trading gate first.")
        return self


class Candle(BaseModel):
    time: int  # unix seconds
    open: float
    high: float
    low: float
    close: float
    volume: int


class Quote(BaseModel):
    symbol: str
    ltp: float
    change_pct: float
    volume: int
    timestamp: datetime
    source: str
    is_live: bool  # False for demo/delayed data


class Signal(BaseModel):
    id: str
    symbol: str
    side: Side
    entry: float
    stop_loss: float
    target: float
    quantity: Qty
    risk_amount: float
    reward_amount: float
    risk_reward: float
    est_charges: float
    net_reward_after_charges: float
    confidence: str  # low | medium | high (rule-based, not a calibrated probability)
    reasons: List[str]
    status: str = "proposed"
    block_reason: Optional[str] = None
    strategy: Optional[str] = None
    probability: Optional[float] = None          # calibrated model probability (ML signals only)
    expected_return_pct: Optional[float] = None  # after estimated charges + slippage
    downside_pct: Optional[float] = None
    range_low: Optional[float] = None            # 80% band for price by square-off
    range_high: Optional[float] = None
    model_id: Optional[str] = None
    created_at: datetime
    expires_at: datetime


class Order(BaseModel):
    id: str
    idempotency_key: str
    signal_id: Optional[str]
    symbol: str
    side: Side
    quantity: Qty
    order_type: str
    price: Optional[float]
    status: str
    filled_qty: Qty = 0
    avg_fill_price: Optional[float] = None
    message: Optional[str] = None
    mode: Mode
    created_at: datetime


class Position(BaseModel):
    id: str
    symbol: str
    side: Side
    quantity: Qty
    avg_price: float
    stop_loss: float
    target: float
    ltp: float
    unrealized_pnl: float
    opened_at: datetime
    strategy: str
    trail_dist: Optional[float] = None   # trailing-stop distance (None = fixed stop)
    stop_moved: bool = False
    live: bool = False                   # real position at the broker (Phase 8)
    entry_order_id: Optional[str] = None
    stop_order_id: Optional[str] = None  # protective stop held at the broker
    stop_mods: int = 0


class Trade(BaseModel):
    id: str
    symbol: str
    side: Side
    quantity: Qty
    entry_price: float
    exit_price: float
    gross_pnl: float
    charges: Dict[str, float]
    net_pnl: float
    exit_reason: str
    strategy: str
    opened_at: datetime
    closed_at: datetime


class AuditEntry(BaseModel):
    at: datetime
    actor: str
    event: str
    details: Dict = {}
