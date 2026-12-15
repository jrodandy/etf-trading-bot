"""Day-trading strategy: reads 5-minute candles and is always flat by the close.

The rule, in plain words:
1. Watch 5-minute candles for a handful of busy US stocks.
2. Look for a BULLISH CANDLE PATTERN:
   - Bullish engulfing: a red candle followed by a bigger green candle whose
     body swallows the red one (buyers took over).
   - Hammer: a candle with a small body near the top and a long lower wick
     (sellers pushed it down, buyers pushed it right back up).
3. Only act if the bigger picture agrees:
   - price is above VWAP (the day's volume-weighted average price, the line
     day traders use to tell whether buyers or sellers control the day), and
   - RSI(14) is between 40 and 70 (momentum is healthy, not overbought).
4. Buy at the open of the next candle. Put a STOP-LOSS just under the
   pattern's low and a PROFIT TARGET at twice the distance (2:1 reward/risk).
5. Exit at the stop, at the target, or at 3:55 p.m. New York time, whichever
   comes first. Never hold overnight.

Long only (no short selling). No new trades in the first 15 minutes, which
are the most chaotic, or after 3:00 p.m.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import time

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class DayTradeConfig:
    symbols: list[str] = field(default_factory=lambda: ["AAPL", "NVDA", "TSLA", "AMD", "MSFT"])
    timeframe_minutes: int = 5
    budget: float = 0.15                 # fraction of the account the day trader may use
    risk_per_trade: float = 0.01         # lose at most 1% of the day trader's money per trade
    max_position: float = 0.20           # one trade may use at most 20% of the day trader's money
    reward_risk: float = 2.0             # profit target = 2x the distance to the stop
    rsi_period: int = 14
    rsi_min: float = 40.0
    rsi_max: float = 70.0
    first_entry: time = time(9, 45)      # New York time
    last_entry: time = time(15, 0)
    flat_by: time = time(15, 55)
    max_trades_per_symbol_per_day: int = 3
    slippage_bps: float = 3.0            # assumed cost per side (spread + slippage)
    patterns: tuple[str, ...] = ("engulfing", "hammer")
    trend_ema: int = 0                   # >0: also require price above this EMA and above the day's open


CONFIG = DayTradeConfig()


# ---------------------------------------------------------------- indicators

def rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """Relative Strength Index (Wilder's smoothing), 0-100."""
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = gain / loss.replace(0, np.nan)
    out = 100 - 100 / (1 + rs)
    return out.where(loss != 0, 100.0)


def session_vwap(bars: pd.DataFrame) -> pd.Series:
    """VWAP that restarts every trading day."""
    typical = (bars["high"] + bars["low"] + bars["close"]) / 3
    day = bars.index.date
    pv = (typical * bars["volume"]).groupby(day).cumsum()
    vol = bars["volume"].groupby(day).cumsum()
    return pv / vol.replace(0, np.nan)


# ------------------------------------------------------------ candle patterns

def bullish_engulfing(bars: pd.DataFrame) -> pd.Series:
    o, c = bars["open"], bars["close"]
    po, pc = o.shift(1), c.shift(1)
    return (pc < po) & (c > o) & (o <= pc) & (c >= po) & ((c - o) > (po - pc))


def hammer(bars: pd.DataFrame) -> pd.Series:
    o, h, l, c = bars["open"], bars["high"], bars["low"], bars["close"]
    body = (c - o).abs()
    rng = (h - l).replace(0, np.nan)
    lower_wick = np.minimum(o, c) - l
    upper_wick = h - np.maximum(o, c)
    return (body / rng <= 0.35) & (lower_wick >= 2 * body) & (upper_wick <= np.maximum(body, rng * 0.1)) & rng.notna()


def add_signals(bars: pd.DataFrame, cfg: DayTradeConfig = CONFIG) -> pd.DataFrame:
    """Add indicator, pattern and entry-signal columns to one symbol's bars.

    `bars` is indexed by New York time with open/high/low/close/volume.
    A True in `signal` means: buy at the NEXT candle's open.
    """
    df = bars.copy()
    df["vwap"] = session_vwap(df)
    df["rsi"] = rsi(df["close"], cfg.rsi_period)
    df["engulfing"] = bullish_engulfing(df)
    df["hammer"] = hammer(df)
    same_day_as_prev = pd.Series(df.index.date, index=df.index) == pd.Series(df.index.date, index=df.index).shift(1)
    df["engulfing"] &= same_day_as_prev  # the two candles must be from the same day
    use_engulfing = df["engulfing"] & ("engulfing" in cfg.patterns)
    df["pattern_low"] = np.where(use_engulfing, np.minimum(df["low"], df["low"].shift(1)), df["low"])
    t = pd.Series(df.index.time, index=df.index)
    pattern = pd.Series(False, index=df.index)
    for name in cfg.patterns:
        pattern |= df[name]
    if cfg.trend_ema > 0:
        ema = df["close"].ewm(span=cfg.trend_ema, adjust=False).mean()
        day_open = df["open"].groupby(df.index.date).transform("first")
        pattern &= (df["close"] > ema) & (df["close"] > day_open)
    df["signal"] = (
        pattern
        & (df["close"] > df["vwap"])
        & df["rsi"].between(cfg.rsi_min, cfg.rsi_max)
        & (t >= cfg.first_entry) & (t < cfg.last_entry)
    )
    return df


# ------------------------------------------------------------------ backtest

@dataclass
class Trade:
    symbol: str
    entry_time: pd.Timestamp
    exit_time: pd.Timestamp
    entry: float
    exit: float
    stop: float
    target: float
    pattern: str
    reason: str          # "target", "stop" or "close"
    pnl_r: float         # result in units of risk (1R = the planned loss)
    ret: float           # return on the money put into this trade, after costs


def backtest_symbol(bars: pd.DataFrame, symbol: str, cfg: DayTradeConfig = CONFIG) -> list[Trade]:
    """Walk through one symbol's candles and record every trade the rule makes.

    Conservative fills: if a candle touches both the stop and the target, we
    assume the stop was hit first. If the price opens past the stop, we exit
    at that open (a gap), not at the stop price.
    """
    df = add_signals(bars, cfg)
    cost = cfg.slippage_bps / 10_000
    o, h, l, c = (df[k].to_numpy() for k in ("open", "high", "low", "close"))
    sig, plow = df["signal"].to_numpy(), df["pattern_low"].to_numpy()
    eng = df["engulfing"].to_numpy()
    idx, dates, times = df.index, df.index.date, df.index.time

    trades: list[Trade] = []
    per_day: dict = {}
    i, n = 0, len(df)
    while i < n - 1:
        if not sig[i] or dates[i + 1] != dates[i] or per_day.get(dates[i], 0) >= cfg.max_trades_per_symbol_per_day:
            i += 1
            continue
        entry_i = i + 1
        entry = o[entry_i]
        stop = plow[i] - 0.01
        risk = entry - stop
        if risk <= 0 or risk / entry < 0.0005:   # stop too close to be meaningful
            i += 1
            continue
        target = entry + cfg.reward_risk * risk

        exit_price, reason, j = None, "close", entry_i
        while True:
            if o[j] <= stop and j > entry_i:
                exit_price, reason = o[j], "stop"
                break
            if l[j] <= stop:
                exit_price, reason = stop, "stop"
                break
            if h[j] >= target:
                exit_price, reason = (o[j] if o[j] > target and j > entry_i else target), "target"
                break
            last_of_day = j + 1 >= n or dates[j + 1] != dates[j]
            if times[j] >= cfg.flat_by or last_of_day:
                exit_price, reason = c[j], "close"
                break
            j += 1

        ret = (exit_price * (1 - cost)) / (entry * (1 + cost)) - 1
        trades.append(Trade(symbol, idx[entry_i], idx[j], entry, exit_price, stop, target,
                            "engulfing" if eng[i] and "engulfing" in cfg.patterns else "hammer", reason,
                            (exit_price - entry) / risk, ret))
        per_day[dates[i]] = per_day.get(dates[i], 0) + 1
        i = j + 1
    return trades


def position_fraction(trade: Trade, cfg: DayTradeConfig = CONFIG) -> float:
    """Share of the day trader's money put into a trade (risk-based sizing)."""
    risk_pct = (trade.entry - trade.stop) / trade.entry
    return min(cfg.risk_per_trade / risk_pct, cfg.max_position)


def daily_equity(trades: list[Trade], cfg: DayTradeConfig = CONFIG) -> pd.Series:
    """Grow the day trader's money (starting at 1.0) trade by trade, day by day.

    Trades are sized off the money at the start of each day, so trades on the
    same day don't compound into each other.
    """
    if not trades:
        return pd.Series(dtype=float)
    df = pd.DataFrame({
        "day": [t.exit_time.normalize() for t in trades],
        "contrib": [position_fraction(t, cfg) * t.ret for t in trades],
    })
    daily = df.groupby("day")["contrib"].sum().sort_index()
    return (1 + daily).cumprod()


def resample(bars: pd.DataFrame, minutes: int) -> pd.DataFrame:
    """Turn 5-minute candles into bigger ones (e.g. 15-minute), day by day."""
    if minutes == 5:
        return bars
    agg = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    return bars.resample(f"{minutes}min").agg(agg).dropna(subset=["open"])
