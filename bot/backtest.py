"""Replay the strategy on historical prices to see how it would have done.

Run it with:  python -m bot.backtest

It downloads daily prices from Yahoo Finance, applies the same rule the live
bot uses, and prints a short report comparing the bot to simply buying and
holding the S&P 500 (SPY). It also writes `backtest_report.md` and an
equity-curve CSV into the `output/` folder.

Important honesty notes:
- Decisions use the close of day t and trades happen at the close of day
  t+1, so the backtest never "peeks" at a price it couldn't have known.
- Trading costs are included (see TRADING_COST_BPS in config.py).
- Past results do not predict future results.
"""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from bot import config
from bot.strategy import uptrend_flags, weights_from_flags

OUTPUT_DIR = Path("output")


@dataclass
class Result:
    equity: pd.Series          # account value over time, starting at 1.0
    turnover: float            # average fraction of the account traded per year
    trades: int                # number of individual ETF trades


def simulate(closes: pd.DataFrame,
             window: int = config.SMA_WINDOW,
             max_invested: float = config.MAX_INVESTED,
             threshold: float = config.REBALANCE_THRESHOLD,
             cost_bps: float = config.TRADING_COST_BPS) -> Result:
    """Simulate the strategy day by day.

    On each day: holdings move with that day's returns, then the bot compares
    yesterday's target weights with what it holds and trades the gaps that
    are bigger than `threshold` (always fully exiting an ETF whose target is
    zero). Trading costs come out of the account.
    """
    closes = closes.dropna(how="all").ffill()
    returns = closes.pct_change().fillna(0.0).to_numpy()
    targets = weights_from_flags(uptrend_flags(closes, window), max_invested).to_numpy()

    n_days, n_syms = closes.shape
    cost = cost_bps / 10_000.0
    weights = np.zeros(n_syms)       # current weight of each ETF
    equity = np.ones(n_days)
    traded_total = 0.0
    trades = 0

    for t in range(1, n_days):
        # 1) Market moves: holdings grow/shrink with today's returns.
        growth = weights * returns[t]
        day_return = growth.sum()
        value = equity[t - 1] * (1.0 + day_return)
        if 1.0 + day_return > 0:
            weights = weights * (1.0 + returns[t]) / (1.0 + day_return)

        # 2) Trade at today's close toward the target decided yesterday.
        target = targets[t - 1]
        gap = target - weights
        to_trade = (np.abs(gap) > threshold) | ((target == 0) & (weights > 1e-9))
        if to_trade.any():
            traded = np.abs(gap[to_trade]).sum()
            weights[to_trade] = target[to_trade]
            value *= (1.0 - traded * cost)
            traded_total += traded
            trades += int(to_trade.sum())

        equity[t] = value

    years = max(n_days / 252.0, 1e-9)
    return Result(pd.Series(equity, index=closes.index), traded_total / years, trades)


def stats(equity: pd.Series) -> dict[str, float]:
    """Standard performance numbers for an equity curve."""
    equity = equity.dropna()
    daily = equity.pct_change().dropna()
    years = len(daily) / 252.0
    cagr = (equity.iloc[-1] / equity.iloc[0]) ** (1 / years) - 1 if years > 0 else float("nan")
    vol = daily.std() * math.sqrt(252)
    sharpe = (daily.mean() * 252) / vol if vol > 0 else float("nan")
    drawdown = (equity / equity.cummax() - 1).min()
    return {
        "Total return": equity.iloc[-1] / equity.iloc[0] - 1,
        "Yearly return (CAGR)": cagr,
        "Volatility (yearly)": vol,
        "Sharpe ratio (no risk-free)": sharpe,
        "Worst drop (max drawdown)": drawdown,
    }


def download_closes(symbols: list[str], start: str) -> pd.DataFrame:
    """Daily closes adjusted for dividends and splits, from Yahoo Finance."""
    import yfinance as yf

    data = yf.download(symbols, start=start, auto_adjust=True, progress=False)
    closes = data["Close"] if isinstance(data.columns, pd.MultiIndex) else data[["Close"]]
    closes = closes.reindex(columns=symbols)
    missing = [s for s in symbols if closes[s].dropna().empty]
    if missing:
        raise RuntimeError(f"No price data downloaded for: {', '.join(missing)}")
    return closes


def _fmt(name: str, value: float) -> str:
    if "Sharpe" in name:
        return f"{value:.2f}"
    return f"{value * 100:.1f}%"


def build_report(bot: Result, bench_equity: pd.Series, bench_name: str) -> str:
    s_bot, s_bench = stats(bot.equity), stats(bench_equity)
    start, end = bot.equity.index[0].date(), bot.equity.index[-1].date()
    lines = [
        "# Backtest report",
        "",
        f"Period: {start} to {end}. ETFs: {', '.join(config.SYMBOLS)}.",
        f"Rule: hold an equal share of each ETF whose close is above its "
        f"{config.SMA_WINDOW}-day average; otherwise cash. Costs: {config.TRADING_COST_BPS:g} bps per trade.",
        "",
        f"| Measure | Bot | Buy & hold {bench_name} |",
        "|---|---|---|",
    ]
    for k in s_bot:
        lines.append(f"| {k} | {_fmt(k, s_bot[k])} | {_fmt(k, s_bench[k])} |")
    lines += [
        "",
        f"Trades: {bot.trades} over the period (about {bot.trades / (len(bot.equity) / 252):.0f} per year). "
        f"Share of account traded per year: {bot.turnover * 100:.0f}%.",
        "",
        "_Past results do not predict future results. Cash earns 0% in this backtest._",
    ]
    return "\n".join(lines)


def main() -> int:
    symbols = list(dict.fromkeys(config.SYMBOLS + [config.BENCHMARK]))
    closes = download_closes(symbols, config.BACKTEST_START)

    # Start once every ETF has a full moving-average window of history.
    first_full = max(closes[s].first_valid_index() for s in config.SYMBOLS)
    closes = closes.loc[first_full:]

    bot = simulate(closes[config.SYMBOLS])
    trade_start = bot.equity.index[config.SMA_WINDOW]
    bot = Result(bot.equity.loc[trade_start:] / bot.equity.loc[trade_start], bot.turnover, bot.trades)
    bench = closes[config.BENCHMARK].loc[trade_start:]
    bench = bench / bench.iloc[0]

    report = build_report(bot, bench, config.BENCHMARK)
    sma = closes[config.SYMBOLS].ffill().rolling(config.SMA_WINDOW).mean().iloc[-1]
    last = closes[config.SYMBOLS].ffill().iloc[-1]
    report += f"\n\n## Signal as of {closes.index[-1].date()}\n\n| ETF | Close | {config.SMA_WINDOW}-day average | Trend |\n|---|---|---|---|\n"
    report += "\n".join(f"| {s} | {last[s]:,.2f} | {sma[s]:,.2f} | {'up' if last[s] > sma[s] else 'down'} |"
                        for s in config.SYMBOLS)
    print(report)

    OUTPUT_DIR.mkdir(exist_ok=True)
    (OUTPUT_DIR / "backtest_report.md").write_text(report + "\n")
    pd.DataFrame({"bot": bot.equity, f"buy_hold_{config.BENCHMARK}": bench}).to_csv(OUTPUT_DIR / "equity_curve.csv")
    return 0


if __name__ == "__main__":
    sys.exit(main())
