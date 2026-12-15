"""Backtest the day-trading strategy on real 5-minute candles from Alpaca.

Run with:  python -m bot.daytrade_backtest [days]     (default: 365 days)

Needs ALPACA_API_KEY / ALPACA_SECRET_KEY (the paper keys work), because the
5-minute history comes from Alpaca's free data feed. Writes a plain-language
report to output/daytrade_report.md and every trade to output/daytrades.csv.
"""

from __future__ import annotations

import os
import sys
from dataclasses import asdict
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

from bot.daytrade import CONFIG, Trade, backtest_symbol, daily_equity, position_fraction

OUTPUT = "output"


def fetch_intraday(symbols: list[str], days: int, minutes: int) -> dict[str, pd.DataFrame]:
    """Regular-hours candles per symbol, indexed by New York time."""
    from alpaca.data.enums import Adjustment, DataFeed
    from alpaca.data.historical import StockHistoricalDataClient
    from alpaca.data.requests import StockBarsRequest
    from alpaca.data.timeframe import TimeFrame, TimeFrameUnit

    client = StockHistoricalDataClient(os.environ["ALPACA_API_KEY"], os.environ["ALPACA_SECRET_KEY"])
    end = datetime.now(timezone.utc) - timedelta(minutes=20)   # free data must be 15+ minutes old
    df = client.get_stock_bars(StockBarsRequest(
        symbol_or_symbols=symbols, timeframe=TimeFrame(minutes, TimeFrameUnit.Minute),
        start=end - timedelta(days=days), end=end, adjustment=Adjustment.ALL, feed=DataFeed.IEX)).df
    out = {}
    for sym in symbols:
        bars = df.xs(sym, level="symbol").copy()
        bars.index = pd.to_datetime(bars.index).tz_convert("America/New_York")
        bars = bars.between_time("09:30", "15:59")
        out[sym] = bars[["open", "high", "low", "close", "volume"]]
    return out


def max_drawdown(equity: pd.Series) -> float:
    return float((equity / equity.cummax() - 1).min()) if len(equity) else 0.0


def report(trades: list[Trade], bars: dict[str, pd.DataFrame]) -> str:
    cfg = CONFIG
    first = min(b.index[0] for b in bars.values()).date()
    last = max(b.index[-1] for b in bars.values()).date()
    lines = [
        "# Day-trading backtest",
        "",
        f"Period: {first} to {last}, {cfg.timeframe_minutes}-minute candles. Stocks: {', '.join(cfg.symbols)}.",
        f"Costs: {cfg.slippage_bps:g} bps per side. Risk per trade: {cfg.risk_per_trade * 100:g}% of the day trader's money.",
        "",
    ]
    if not trades:
        return "\n".join(lines + ["No trades were triggered."])

    t = pd.DataFrame([asdict(x) for x in trades])
    t["size"] = [position_fraction(x) for x in trades]
    wins, losses = t[t.ret > 0], t[t.ret <= 0]
    pf = wins.ret.mul(wins["size"]).sum() / -losses.ret.mul(losses["size"]).sum() if len(losses) else float("inf")
    eq = daily_equity(trades)
    days = len(pd.bdate_range(first, last))

    # Benchmark: equal amounts in each stock, bought at the start and held.
    bh = np.mean([b["close"].iloc[-1] / b["open"].iloc[0] - 1 for b in bars.values()])

    lines += [
        "| Measure | Result |",
        "|---|---|",
        f"| Total return of the day trader's money | {(eq.iloc[-1] - 1) * 100:+.1f}% |",
        f"| Just buying these stocks and holding | {bh * 100:+.1f}% |",
        f"| Worst drop (max drawdown) | {max_drawdown(pd.concat([pd.Series([1.0]), eq])) * 100:.1f}% |",
        f"| Trades | {len(t)} (about {len(t) / max(days, 1):.1f} per day) |",
        f"| Winning trades | {len(wins) / len(t) * 100:.0f}% |",
        f"| Average win / average loss | {wins.ret.mean() * 100:+.2f}% / {losses.ret.mean() * 100:+.2f}% |",
        f"| Average result per trade, in risk units (R) | {t.pnl_r.mean():+.2f}R |",
        f"| Profit factor (money won / money lost; above 1 = profitable) | {pf:.2f} |",
        "",
        "**How trades ended**",
        "",
        "| Exit | Trades | Share |",
        "|---|---|---|",
    ]
    for reason in ("target", "stop", "close"):
        k = int((t.reason == reason).sum())
        lines.append(f"| {reason} | {k} | {k / len(t) * 100:.0f}% |")
    lines += ["", "**By pattern and stock**", "", "| Group | Trades | Win rate | Avg R |", "|---|---|---|---|"]
    for col in ("pattern", "symbol"):
        for key, g in t.groupby(col):
            lines.append(f"| {key} | {len(g)} | {(g.ret > 0).mean() * 100:.0f}% | {g.pnl_r.mean():+.2f}R |")
    lines += ["", "_Past results do not predict future results. Real fills can be worse than a backtest assumes._"]
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    days = int(argv[0]) if argv else 365
    if not os.environ.get("ALPACA_API_KEY"):
        print("Missing ALPACA_API_KEY / ALPACA_SECRET_KEY.")
        return 1
    bars = fetch_intraday(CONFIG.symbols, days, CONFIG.timeframe_minutes)
    trades = [tr for sym, b in bars.items() for tr in backtest_symbol(b, sym)]
    trades.sort(key=lambda x: x.entry_time)
    text = report(trades, bars)
    print(text)
    os.makedirs(OUTPUT, exist_ok=True)
    with open(f"{OUTPUT}/daytrade_report.md", "w") as f:
        f.write(text + "\n")
    pd.DataFrame([asdict(x) for x in trades]).to_csv(f"{OUTPUT}/daytrades.csv", index=False)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
