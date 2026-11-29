"""Market-data quality checks. The engine must not trade a symbol whose data fails these."""
from typing import Dict, List, Sequence

from ..models import Candle

BAR_SECONDS = 300
MAX_BAR_MOVE_PCT = 8.0       # a single 5-min bar moving more than this is treated as suspect
MAX_MISSING_BARS = 3         # missing 5-min bars tolerated in a session so far
MAX_ZERO_VOLUME_FRAC = 0.2


def check_candles(candles: Sequence[Candle], expected: int = 0) -> Dict:
    """Return {'ok': bool, 'issues': [...]}. `expected` = bars that should exist so far."""
    issues: List[str] = []
    if not candles:
        return {"ok": False, "issues": ["no data"]}
    bad_ohlc = sum(1 for c in candles
                   if c.low <= 0 or c.high < c.low or not (c.low <= c.open <= c.high) or not (c.low <= c.close <= c.high))
    if bad_ohlc:
        issues.append(f"{bad_ohlc} inconsistent OHLC bar(s)")
    if expected and expected - len(candles) > MAX_MISSING_BARS:
        issues.append(f"{expected - len(candles)} missing bar(s)")
    zero = sum(1 for c in candles if c.volume == 0)
    if len(candles) >= 5 and zero / len(candles) > MAX_ZERO_VOLUME_FRAC:
        issues.append(f"{zero} zero-volume bar(s)")
    for prev, cur in zip(candles, candles[1:]):
        if cur.time <= prev.time:
            issues.append("timestamps out of order")
            break
        if prev.close > 0 and abs(cur.close / prev.close - 1) * 100 > MAX_BAR_MOVE_PCT:
            issues.append(f"suspicious {abs(cur.close / prev.close - 1) * 100:.1f}% jump in one bar")
            break
    return {"ok": not issues, "issues": issues}
