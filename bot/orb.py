"""Opening-range breakout (ORB): a day-trading rule that acts right after the open.

The idea: the first few minutes after 9:30 a.m. New York time show which side
(buyers or sellers) is in control that day. Research on US stocks (for example
Zarattini & Aziz, "Can Day Trading Really Be Profitable?", 2023) found that
simply following the direction of the opening candle, with a tight stop, has
historically had an edge, because strong opening moves tend to continue.

The rule, in plain words, for each stock every day:
1. Wait for the opening candle (9:30 to 9:35 with 5-minute candles).
2. Green candle (closed higher than it opened)  -> BUY at 9:35.
   Red candle (closed lower)                     -> SELL SHORT at 9:35.
   Almost flat candle                            -> skip the stock today.
3. Stop-loss at the other end of the opening candle (its low for a buy, its
   high for a short). Profit target at `reward_risk` times that distance.
4. Whatever is still open at 3:55 p.m. is closed. Never held overnight.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from bot.daytrade import Trade


# Fast-moving, heavily traded US stocks for the active version. None of them
# are held by the other bots.
ACTIVE_UNIVERSE = [
    "AAPL", "NVDA", "TSLA", "AMD", "MSFT", "META", "AMZN", "GOOGL", "NFLX", "AVGO",
    "PLTR", "COIN", "MSTR", "SMCI", "MU", "INTC", "BA", "JPM", "UBER", "SHOP",
    "SOFI", "MARA", "HOOD", "ARM", "RIVN",
]


@dataclass(frozen=True)
class ORBConfig:
    symbols: list[str] = field(default_factory=lambda: list(ACTIVE_UNIVERSE))
    opening_minutes: int = 5        # length of the opening range
    reward_risk: float = 10.0       # 10R is far away: most winners exit at the close
    allow_short: bool = True
    min_range_pct: float = 0.001    # skip if the opening candle moved less than 0.1%
    budget: float = 0.15            # day trader's share of the account
    risk_per_trade: float = 0.01    # lose at most 1% of the day trader's money per stock per day
    max_position: float = 0.20      # at most 20% of the day trader's money in one stock
    slippage_bps: float = 3.0       # assumed cost per side
    flat_by: str = "15:55"
    # "Stocks in play": each morning, only trade the stocks whose opening
    # candle had the most volume compared with their usual opening volume.
    # 0 = trade every stock in `symbols` every day. Backtests found the top 5
    # worked best (see orb_backtest.py).
    in_play_top: int = 4
    rvol_lookback: int = 14         # days used for "usual" opening volume
    min_rvol: float = 1.0           # opening volume must be at least this times usual
    # Daily goal: once the day's profit reaches the goal, or the loss reaches
    # the limit, close everything and stop until tomorrow. Set in dollars, or
    # as a percent of the day trader's money (a percent > 0 wins over dollars).
    # 0 turns that side off. Backtest best: +$100 / -$100 on $15,000 (~0.67%).
    daily_goal_usd: float = 100.0
    daily_goal_pct: float = 0.0
    daily_max_loss_usd: float = 100.0
    daily_max_loss_pct: float = 0.0

    def goal_dollars(self, money: float) -> float:
        return money * self.daily_goal_pct / 100 if self.daily_goal_pct > 0 else self.daily_goal_usd

    def max_loss_dollars(self, money: float) -> float:
        return money * self.daily_max_loss_pct / 100 if self.daily_max_loss_pct > 0 else self.daily_max_loss_usd




ORB = ORBConfig()


def opening_signal(day: pd.DataFrame, cfg: ORBConfig = ORB) -> dict | None:
    """Look at one day's 5-minute candles and decide the trade, if any."""
    n = cfg.opening_minutes // 5
    if len(day) <= n:
        return None
    first = day.iloc[:n]
    o, c = float(first["open"].iloc[0]), float(first["close"].iloc[-1])
    hi, lo = float(first["high"].max()), float(first["low"].min())
    if abs(c - o) / o < cfg.min_range_pct or hi <= lo:
        return None
    side = "long" if c > o else "short"
    if side == "short" and not cfg.allow_short:
        return None
    entry = float(day["open"].iloc[n])
    stop = lo - 0.01 if side == "long" else hi + 0.01
    risk = entry - stop if side == "long" else stop - entry
    if risk <= 0:
        return None
    target = entry + cfg.reward_risk * risk if side == "long" else entry - cfg.reward_risk * risk
    return {"side": side, "entry_i": n, "entry": entry, "stop": stop, "target": target}


def backtest_symbol(bars: pd.DataFrame, symbol: str, cfg: ORBConfig = ORB) -> list[Trade]:
    """One trade per stock per day at most. Conservative fills (stop wins ties; gaps fill at the open)."""
    cost = cfg.slippage_bps / 10_000
    trades = []
    for _, day in bars.groupby(bars.index.date):
        sig = opening_signal(day, cfg)
        if not sig:
            continue
        long = sig["side"] == "long"
        stop, target, entry = sig["stop"], sig["target"], sig["entry"]
        exit_price, reason, j = None, "close", sig["entry_i"]
        rows = day.iloc[sig["entry_i"]:]
        for k, (ts, bar) in enumerate(rows.iterrows()):
            o, h, l, c = bar["open"], bar["high"], bar["low"], bar["close"]
            if long:
                if k > 0 and o <= stop:
                    exit_price, reason = o, "stop"
                elif l <= stop:
                    exit_price, reason = stop, "stop"
                elif h >= target:
                    exit_price, reason = max(o, target) if k > 0 else target, "target"
            else:
                if k > 0 and o >= stop:
                    exit_price, reason = o, "stop"
                elif h >= stop:
                    exit_price, reason = stop, "stop"
                elif l <= target:
                    exit_price, reason = min(o, target) if k > 0 else target, "target"
            if exit_price is None and (ts.strftime("%H:%M") >= cfg.flat_by or k == len(rows) - 1):
                exit_price, reason = c, "close"
            if exit_price is not None:
                exit_ts = ts
                break
        risk = abs(entry - stop)
        if long:
            ret = exit_price * (1 - cost) / (entry * (1 + cost)) - 1
            pnl_r = (exit_price - entry) / risk
        else:
            ret = entry * (1 - cost) / (exit_price * (1 + cost)) - 1
            pnl_r = (entry - exit_price) / risk
        trades.append(Trade(symbol, rows.index[0], exit_ts, entry, exit_price, stop, target,
                            f"orb-{sig['side']}", reason, pnl_r, ret))
    return trades


def position_fraction(trade: Trade, cfg: ORBConfig = ORB) -> float:
    risk_pct = abs(trade.entry - trade.stop) / trade.entry
    return min(cfg.risk_per_trade / risk_pct, cfg.max_position)


def daily_equity(trades: list[Trade], cfg: ORBConfig = ORB) -> pd.Series:
    if not trades:
        return pd.Series(dtype=float)
    df = pd.DataFrame({"day": [t.exit_time.normalize() for t in trades],
                       "contrib": [position_fraction(t, cfg) * t.ret for t in trades]})
    return (1 + df.groupby("day")["contrib"].sum().sort_index()).cumprod()


def opening_rvol(bars: dict[str, pd.DataFrame], cfg: ORBConfig = ORB) -> pd.DataFrame:
    """Relative volume of each day's opening range vs the previous `rvol_lookback` days.

    Rows are dates, columns are symbols. Uses only past days for the average,
    so it is known at 9:35 a.m.
    """
    n = cfg.opening_minutes // 5
    cols = {}
    for sym, b in bars.items():
        first = b.groupby(b.index.date).head(n)
        vol = first.groupby(first.index.date)["volume"].sum()
        usual = vol.shift(1).rolling(cfg.rvol_lookback, min_periods=5).mean()
        cols[sym] = vol / usual
    return pd.DataFrame(cols)


def backtest_universe(bars: dict[str, pd.DataFrame], cfg: ORBConfig = ORB) -> list[Trade]:
    """Backtest every symbol, keeping only each day's stocks in play if in_play_top > 0."""
    trades = [t for s, b in bars.items() for t in backtest_symbol(b, s, cfg)]
    if cfg.in_play_top <= 0:
        return trades
    rvol = opening_rvol(bars, cfg)
    keep = set()
    for day, row in rvol.iterrows():
        top = row[row >= cfg.min_rvol].dropna().sort_values(ascending=False).head(cfg.in_play_top)
        keep.update((day, sym) for sym in top.index)
    return [t for t in trades if (t.entry_time.date(), t.symbol) in keep]
