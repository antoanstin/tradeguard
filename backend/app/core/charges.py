"""Indian equity intraday (MIS) trading charges.

Rates are configurable because they change. Defaults reflect typical discount-broker
NSE intraday rates as of late 2026 -- verify against your broker's charge sheet.
"""
from dataclasses import dataclass, asdict
from typing import Dict


@dataclass(frozen=True)
class ChargeRates:
    brokerage_pct: float = 0.0003        # 0.03% per executed order ...
    brokerage_cap: float = 20.0          # ... or Rs 20, whichever is lower
    stt_sell_pct: float = 0.00025        # 0.025% on sell side (intraday)
    exchange_txn_pct: float = 0.0000297  # NSE transaction charge, both sides
    sebi_per_crore: float = 10.0         # Rs 10 per crore turnover
    stamp_buy_pct: float = 0.00003       # 0.003% on buy side (intraday)
    gst_pct: float = 0.18                # on brokerage + exchange + SEBI fees
    regulatory_sell_pct: float = 0.0     # US: SEC fee on the sell side (not used on NSE)


DEFAULT_RATES = ChargeRates()


@dataclass(frozen=True)
class USChargeRates(ChargeRates):
    """US stocks bought from India through an overseas (LRS) account. Values are percentages of the
    rupee value, so they apply unchanged after prices are converted to INR. Assumptions to verify
    against your platform: platforms differ a lot, and the SEC resets its fee every year."""
    brokerage_pct: float = 0.0005        # 0.05% per order (many platforms charge more; some 0)
    brokerage_cap: float = float("inf")  # no per-order cap
    stt_sell_pct: float = 0.0            # no STT, exchange charge, SEBI fee or stamp duty in the US
    exchange_txn_pct: float = 0.0
    sebi_per_crore: float = 0.0
    stamp_buy_pct: float = 0.0
    gst_pct: float = 0.18                # GST on the Indian platform's brokerage
    regulatory_sell_pct: float = 0.0000278  # SEC fee, $27.80 per $1M sold (FINRA's per-share fee is negligible here)


@dataclass
class ChargeBreakdown:
    brokerage: float
    stt: float
    exchange: float
    sebi: float
    stamp: float
    gst: float
    regulatory: float = 0.0

    @property
    def total(self) -> float:
        return round(self.brokerage + self.stt + self.exchange + self.sebi + self.stamp + self.gst + self.regulatory, 2)

    def to_dict(self) -> Dict[str, float]:
        d = {k: round(v, 2) for k, v in asdict(self).items()}
        d["total"] = self.total
        return d


def round_trip_charges(buy_price: float, sell_price: float, qty: int,
                       rates: ChargeRates = DEFAULT_RATES) -> ChargeBreakdown:
    """Charges for one buy + one sell of `qty` shares (either order of execution)."""
    buy_value = buy_price * qty
    sell_value = sell_price * qty
    turnover = buy_value + sell_value

    brokerage = (min(buy_value * rates.brokerage_pct, rates.brokerage_cap)
                 + min(sell_value * rates.brokerage_pct, rates.brokerage_cap))
    stt = round(sell_value * rates.stt_sell_pct)  # STT is rounded to the nearest rupee
    exchange = turnover * rates.exchange_txn_pct
    sebi = turnover * rates.sebi_per_crore / 1e7
    stamp = buy_value * rates.stamp_buy_pct
    gst = (brokerage + exchange + sebi) * rates.gst_pct
    regulatory = sell_value * rates.regulatory_sell_pct
    return ChargeBreakdown(brokerage, stt, exchange, sebi, stamp, gst, regulatory)
