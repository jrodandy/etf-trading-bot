"""Backtest the opening-range-breakout rule, with an honest train/test check.

Run with:  python -m bot.orb_backtest [days]     (default 730 = about 2 years)

1. Tries a few settings on the first two thirds of the history (training).
2. Reports the best one AND the plain default on the last third, which the
   choice never saw (test). Only the test numbers count.
"""

from __future__ import annotations

import itertools
import os
import sys
from dataclasses import replace

import pandas as pd

from bot.daytrade_backtest import fetch_intraday, max_drawdown
from bot.daytrade_tune import split
from bot.orb import ORB, backtest_symbol, daily_equity


def evaluate(bars, cfg):
    trades = [t for s, b in bars.items() for t in backtest_symbol(b, s, cfg)]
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
    bars = fetch_intraday(ORB.symbols, days, 5)
    train, test, cut = split(bars)
    full = evaluate(bars, ORB)

    variants = []
    for minutes, rr, short in itertools.product([5, 15, 30], [2.0, 5.0, 10.0], [True, False]):
        cfg = replace(ORB, opening_minutes=minutes, reward_risk=rr, allow_short=short)
        variants.append((cfg, evaluate(train, cfg)))
    variants.sort(key=lambda v: v[1]["ret"], reverse=True)
    best_cfg = variants[0][0]

    hdr = ["| Version | Return | Worst drop | Trades | Win rate | Avg per trade |", "|---|---|---|---|---|---|"]
    lines = [
        "# Opening-range breakout backtest",
        "",
        f"Stocks: {', '.join(ORB.symbols)}. 5-minute candles, {days} days. Costs {ORB.slippage_bps:g} bps per side. "
        f"Risk {ORB.risk_per_trade*100:g}% of the day trader's money per trade.",
        "",
        "## Default rule, whole period",
        "", *hdr, row("Default (5-min range, 10R, long+short)", full),
        "",
        f"## Settings tried on training data (start to {cut.date()}), top 6",
        "", "| Opening range | Target | Shorts | Return | Worst drop | Trades | Win rate | Avg |", "|---|---|---|---|---|---|---|---|",
    ]
    for cfg, r in variants[:6]:
        lines.append(f"| {cfg.opening_minutes} min | {cfg.reward_risk:g}R | {'yes' if cfg.allow_short else 'no'} | "
                     f"{r['ret']*100:+.1f}% | {r['dd']*100:.1f}% | {r['trades']} | {r['win']*100:.0f}% | {r['avg_r']:+.2f}R |")
    lines += [
        "",
        f"## The honest check: unseen test period ({cut.date()} to end)",
        "", *hdr,
        row(f"Best training setting ({best_cfg.opening_minutes} min, {best_cfg.reward_risk:g}R, shorts {'yes' if best_cfg.allow_short else 'no'})",
            evaluate(test, best_cfg)),
        row("Default rule", evaluate(test, ORB)),
        "",
        "_Past results do not predict future results._",
    ]
    text = "\n".join(lines)
    print(text)
    os.makedirs("output", exist_ok=True)
    with open("output/orb_report.md", "w") as f:
        f.write(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
