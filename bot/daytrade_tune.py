"""Try a small set of stricter variants of the day-trading rule, fairly.

Run with:  python -m bot.daytrade_tune [days]

To avoid fooling ourselves, the history is split in two:
- the first two thirds ("training") is used to pick the best variant;
- the last third ("test") is data the choice never saw. Only the test
  result says anything about whether the edge is real.
"""

from __future__ import annotations

import itertools
import os
import sys
from dataclasses import replace

import pandas as pd

from bot.daytrade import CONFIG, backtest_symbol, daily_equity, resample
from bot.daytrade_backtest import fetch_intraday, max_drawdown


def evaluate(bars: dict[str, pd.DataFrame], cfg) -> dict:
    trades = [t for sym, b in bars.items() for t in backtest_symbol(resample(b, cfg.timeframe_minutes), sym, cfg)]
    eq = daily_equity(trades, cfg)
    if eq.empty:
        return {"ret": 0.0, "dd": 0.0, "trades": 0, "win": 0.0}
    return {"ret": eq.iloc[-1] - 1, "dd": max_drawdown(pd.concat([pd.Series([1.0]), eq])),
            "trades": len(trades), "win": sum(t.ret > 0 for t in trades) / len(trades)}


def split(bars: dict[str, pd.DataFrame], frac: float = 2 / 3):
    days = sorted({d for b in bars.values() for d in b.index.normalize()})
    cut = days[int(len(days) * frac)]
    return ({s: b[b.index < cut] for s, b in bars.items()},
            {s: b[b.index >= cut] for s, b in bars.items()}, cut)


def main(argv: list[str]) -> int:
    days = int(argv[0]) if argv else 365
    bars = fetch_intraday(CONFIG.symbols, days, 5)
    train, test, cut = split(bars)

    grid = itertools.product([5, 15], [("engulfing", "hammer"), ("engulfing",)], [0, 50], [1, 3], [1.5, 2.0])
    rows = []
    for tf, pats, ema, maxn, rr in grid:
        cfg = replace(CONFIG, timeframe_minutes=tf, patterns=pats, trend_ema=ema,
                      max_trades_per_symbol_per_day=maxn, reward_risk=rr)
        r = evaluate(train, cfg)
        rows.append({"cfg": cfg, "candles": f"{tf}m", "patterns": "+".join(pats), "trend filter": "on" if ema else "off",
                     "max/day": maxn, "target": f"{rr:g}R", **{f"train_{k}": v for k, v in r.items()}})
    rows.sort(key=lambda r: r["train_ret"], reverse=True)

    best = rows[0]
    test_best = evaluate(test, best["cfg"])
    test_orig = evaluate(test, CONFIG)

    def fmt(r, p=""):
        return f"{r[p+'ret']*100:+.1f}% | {r[p+'dd']*100:.1f}% | {r[p+'trades']} | {r[p+'win']*100:.0f}%"

    lines = [
        "# Day-trading tuning",
        "",
        f"Training: start to {cut.date()} · Test (unseen): {cut.date()} to end.",
        "",
        "## Top 8 variants on training data",
        "",
        "| Candles | Patterns | Trend filter | Max trades/stock/day | Target | Return | Worst drop | Trades | Win rate |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows[:8]:
        lines.append(f"| {r['candles']} | {r['patterns']} | {r['trend filter']} | {r['max/day']} | {r['target']} | {fmt(r, 'train_')} |")
    lines += [
        "",
        "## The honest check: unseen test period",
        "",
        "| Version | Return | Worst drop | Trades | Win rate |",
        "|---|---|---|---|---|",
        f"| Best training variant | {fmt(test_best)} |",
        f"| Original rule | {fmt(test_orig)} |",
        "",
        "_Past results do not predict future results._",
    ]
    text = "\n".join(lines)
    print(text)
    os.makedirs("output", exist_ok=True)
    with open("output/daytrade_tuning.md", "w") as f:
        f.write(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
