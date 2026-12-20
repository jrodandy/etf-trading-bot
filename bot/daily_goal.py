"""Day trading with a daily profit goal: take the day's best setups, stop once up $X.

Built on the opening-range breakout (orb.py):
- Each morning pick up to `max_trades` stocks in play (strongest opening volume).
- Enter them at 9:35 with their usual stop-loss and target.
- Watch the combined profit/loss of the day, candle by candle:
    * once it reaches +`goal` dollars -> close everything and stop for the day;
    * once it falls to -`max_loss` dollars -> close everything and stop for the day;
    * otherwise everything is closed at 3:55 p.m.

The backtest is conservative: within a candle, stops are assumed to hit before
targets, and the daily goal is only checked at each candle's close.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import pandas as pd

from bot.orb import ORB, ORBConfig, opening_rvol, opening_signal


@dataclass(frozen=True)
class GoalConfig:
    money: float = 15_000.0     # day trader's money (its 15% slice of a $100k account)
    goal: float = 25.0          # stop for the day once up this many dollars (0 = no goal)
    max_loss: float = 0.0       # stop for the day once down this many dollars (0 = no limit)
    max_trades: int = 4


def _qty(money: float, entry: float, stop: float, cfg: ORBConfig) -> int:
    risk = abs(entry - stop)
    if risk <= 0:
        return 0
    return max(int(math.floor(min(money * cfg.risk_per_trade / risk, money * cfg.max_position / entry))), 0)


def simulate_days(bars: dict[str, pd.DataFrame], goal: GoalConfig, cfg: ORBConfig = ORB) -> pd.DataFrame:
    """One row per trading day: dollar P&L, trades taken, and how the day ended."""
    cost = cfg.slippage_bps / 10_000
    rvol = opening_rvol(bars, cfg)
    by_day = {s: dict(tuple(b.groupby(b.index.date))) for s, b in bars.items()}
    rows = []
    for day in sorted(rvol.index):
        r = rvol.loc[day]
        picks = r[r >= cfg.min_rvol].dropna().sort_values(ascending=False).index
        positions = []
        for sym in picks:
            d = by_day.get(sym, {}).get(day)
            if d is None:
                continue
            sig = opening_signal(d, cfg)
            if not sig:
                continue
            qty = _qty(goal.money, sig["entry"], sig["stop"], cfg)
            if qty < 1:
                continue
            positions.append({"sym": sym, "bars": d.iloc[sig["entry_i"]:], "qty": qty,
                              "dir": 1 if sig["side"] == "long" else -1, **sig, "done": None})
            if len(positions) >= goal.max_trades:
                break
        if not positions:
            continue

        times = sorted(set().union(*[set(p["bars"].index) for p in positions]))
        ended = "close"
        for ts in times:
            stop_day = None
            for p in positions:
                if p["done"] is not None or ts not in p["bars"].index:
                    continue
                bar = p["bars"].loc[ts]
                o, h, l = bar["open"], bar["high"], bar["low"]
                first = ts == p["bars"].index[0]
                if p["dir"] == 1:
                    if not first and o <= p["stop"]:
                        p["done"] = o
                    elif l <= p["stop"]:
                        p["done"] = p["stop"]
                    elif h >= p["target"]:
                        p["done"] = p["target"] if first else max(o, p["target"])
                else:
                    if not first and o >= p["stop"]:
                        p["done"] = o
                    elif h >= p["stop"]:
                        p["done"] = p["stop"]
                    elif l <= p["target"]:
                        p["done"] = p["target"] if first else min(o, p["target"])

            def pnl(p, mark):
                price = p["done"] if p["done"] is not None else mark
                gross = p["dir"] * (price - p["entry"]) * p["qty"]
                return gross - cost * (p["entry"] + price) * p["qty"]

            marks = {p["sym"]: (p["bars"].loc[ts, "close"] if ts in p["bars"].index else
                                p["bars"]["close"][p["bars"].index <= ts].iloc[-1]) for p in positions}
            total = sum(pnl(p, marks[p["sym"]]) for p in positions)
            if goal.goal and total >= goal.goal:
                stop_day = "goal"
            elif goal.max_loss and total <= -goal.max_loss:
                stop_day = "loss limit"
            elif ts.strftime("%H:%M") >= cfg.flat_by:
                stop_day = "close"
            if stop_day:
                ended = stop_day
                break
        rows.append({"day": pd.Timestamp(day), "pnl": total, "trades": len(positions), "ended": ended})
    return pd.DataFrame(rows).set_index("day")


def summary(days: pd.DataFrame, money: float) -> dict:
    if days.empty:
        return {}
    eq = money + days["pnl"].cumsum()
    peak = eq.cummax().clip(lower=money)
    return {
        "total": days["pnl"].sum(),
        "per_day": days["pnl"].mean(),
        "goal_days": (days["ended"] == "goal").mean(),
        "green_days": (days["pnl"] > 0).mean(),
        "worst_day": days["pnl"].min(),
        "best_day": days["pnl"].max(),
        "max_dd": (eq - peak).min(),
        "days": len(days),
    }
