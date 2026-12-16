"""Backtest the opening-range-breakout rule, with an honest train/test check.

Run with:  python -m bot.orb_backtest [days]     (default 730 = about 2 years)

1. Tries a few settings on the first two thirds of the history (training).
2. Reports the best one AND the plain default on the last third, which the
   choice never saw (test). Only the test numbers count.
"""

from __future__ import annotations

import os
import sys
from dataclasses import replace

import pandas as pd

from bot.daytrade_backtest import fetch_intraday, max_drawdown
from bot.daytrade_tune import split
from bot.orb import ACTIVE_UNIVERSE, ORB, backtest_universe, daily_equity


def evaluate(bars, cfg):
    bars = {s: b for s, b in bars.items() if s in cfg.symbols}
    trades = backtest_universe(bars, cfg)
    eq = daily_equity(trades, cfg)
    if eq.empty:
        return {"ret": 0.0, "dd": 0.0, "trades": 0, "win": 0.0, "avg_r": 0.0}
    return {"ret": eq.iloc[-1] - 1, "dd": max_drawdown(pd.concat([pd.Series([1.0]), eq])), "trades": len(trades),
            "win": sum(t.ret > 0 for t in trades) / len(trades), "avg_r": sum(t.pnl_r for t in trades) / len(trades)}


def row(name, r):
    return (f"| {name} | {r['ret']*100:+.1f}% | {r['dd']*100:.1f}% | {r['trades']} | "
            f"{r['win']*100:.0f}% | {r['avg_r']:+.2f}R |")


def main(argv):
    days = int(argv[0]) if argv else 730
    bars = fetch_intraday(ACTIVE_UNIVERSE, days, 5)
    train, test, cut = split(bars)
    universe = [s for s in ACTIVE_UNIVERSE if s in bars]

    versions = {
        "Old: 5 stocks, every day": replace(ORB, symbols=["AAPL", "NVDA", "TSLA", "AMD", "MSFT"], in_play_top=0),
        "25 stocks, every day": replace(ORB, symbols=universe, in_play_top=0, max_position=0.04),
        "25 stocks, top 10 in play": replace(ORB, symbols=universe, in_play_top=10, max_position=0.10),
        "Live: 25 stocks, top 5 in play": replace(ORB, symbols=universe, in_play_top=5),
        "25 stocks, top 5 in play, 2% risk": replace(ORB, symbols=universe, in_play_top=5, risk_per_trade=0.02),
        "25 stocks, top 3 in play, 15-min range": replace(ORB, symbols=universe, in_play_top=3, opening_minutes=15,
                                                          max_position=0.33),
    }
    hdr = ["| Version | Return | Worst drop | Trades | Win rate | Avg per trade |", "|---|---|---|---|---|---|"]
    lines = [
        "# Opening-range breakout: more active versions",
        "",
        f"5-minute candles, {days} days, costs {ORB.slippage_bps:g} bps per side. Universe: {', '.join(universe)}.",
        "Each version never puts more than 100% of the day trader's money to work at once.",
        "",
        "## Whole period",
        "", *hdr,
    ]
    lines += [row(name, evaluate(bars, cfg)) for name, cfg in versions.items()]
    lines += ["", f"## Training only (start to {cut.date()})", "", *hdr]
    lines += [row(name, evaluate(train, cfg)) for name, cfg in versions.items()]
    lines += ["", f"## The honest check: unseen test period ({cut.date()} to end)", "", *hdr]
    lines += [row(name, evaluate(test, cfg)) for name, cfg in versions.items()]
    lines += ["", "_Past results do not predict future results._"]
    text = "\n".join(lines)
    print(text)
    os.makedirs("output", exist_ok=True)
    with open("output/orb_report.md", "w") as f:
        f.write(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
