"""Replay a bot's rule on historical prices to see how it would have done.

Run it with:  python -m bot.backtest etf      (or: crypto, stocks)

It downloads daily prices from Yahoo Finance, applies the same rule the live
bot uses, and prints a short report comparing the bot to simply buying and
holding its benchmark (SPY for ETFs and stocks, Bitcoin for crypto). It also writes the
report and an equity-curve CSV into the `output/` folder.

The backtest treats the bot's own slice of the account as 100%, so the
numbers show how that bot's money would have grown.

Important honesty notes:
- Decisions use the close of day t and trades happen at the close of day
  t+1, so the backtest never "peeks" at a price it couldn't have known.
- Trading costs are included (see trading_cost_bps in config.py).
- Past results do not predict future results.
"""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from bot.config import SLEEVES, Sleeve
from bot.strategy import uptrend_flags, weights_from_flags

OUTPUT_DIR = Path("output")


@dataclass
class Result:
    equity: pd.Series          # money over time, starting at 1.0
    turnover: float            # average fraction of the money traded per year
    trades: int                # number of individual trades


def simulate(closes: pd.DataFrame,
             window: int,
             max_invested: float = 1.0,
             threshold: float = 0.02,
             cost_bps: float = 5.0,
             days_per_year: int = 252) -> Result:
    """Simulate the strategy day by day.

    On each day: holdings move with that day's returns, then the bot compares
    yesterday's target weights with what it holds and trades the gaps that
    are bigger than `threshold` (always fully exiting a symbol whose target is
    zero). Trading costs come out of the money.
    """
    closes = closes.dropna(how="all").ffill()
    returns = closes.pct_change().fillna(0.0).to_numpy()
    targets = weights_from_flags(uptrend_flags(closes, window), max_invested).to_numpy()

    n_days, n_syms = closes.shape
    cost = cost_bps / 10_000.0
    weights = np.zeros(n_syms)       # current weight of each symbol
    equity = np.ones(n_days)
    traded_total = 0.0
    trades = 0

    for t in range(1, n_days):
        # 1) Market moves: holdings grow/shrink with today's returns.
        day_return = (weights * returns[t]).sum()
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

    years = max(n_days / days_per_year, 1e-9)
    return Result(pd.Series(equity, index=closes.index), traded_total / years, trades)


def stats(equity: pd.Series, days_per_year: int = 252) -> dict[str, float]:
    """Standard performance numbers for an equity curve."""
    equity = equity.dropna()
    daily = equity.pct_change().dropna()
    years = len(daily) / days_per_year
    cagr = (equity.iloc[-1] / equity.iloc[0]) ** (1 / years) - 1 if years > 0 else float("nan")
    vol = daily.std() * math.sqrt(days_per_year)
    sharpe = (daily.mean() * days_per_year) / vol if vol > 0 else float("nan")
    drawdown = (equity / equity.cummax() - 1).min()
    return {
        "Total return": equity.iloc[-1] / equity.iloc[0] - 1,
        "Yearly return (CAGR)": cagr,
        "Volatility (yearly)": vol,
        "Sharpe ratio (no risk-free)": sharpe,
        "Worst drop (max drawdown)": drawdown,
    }


def download_closes(sleeve: Sleeve) -> pd.DataFrame:
    """Daily closes adjusted for dividends and splits, from Yahoo Finance.

    Columns are named with the Alpaca symbols so everything else matches.
    """
    import yfinance as yf

    wanted = list(dict.fromkeys(sleeve.symbols + [sleeve.benchmark]))
    yahoo = [sleeve.yahoo_symbols.get(s, s) for s in wanted]
    data = yf.download(yahoo, start=sleeve.backtest_start, auto_adjust=True, progress=False, threads=False)
    closes = data["Close"] if isinstance(data.columns, pd.MultiIndex) else data[["Close"]]
    closes = closes.reindex(columns=yahoo)
    closes.columns = wanted
    missing = [s for s in wanted if closes[s].dropna().empty]
    if missing:
        raise RuntimeError(f"No price data downloaded for: {', '.join(missing)}")
    return closes


def _fmt(name: str, value: float) -> str:
    if "Sharpe" in name:
        return f"{value:.2f}"
    return f"{value * 100:.1f}%"


def build_report(sleeve: Sleeve, bot: Result, bench_equity: pd.Series) -> str:
    s_bot = stats(bot.equity, sleeve.days_per_year)
    s_bench = stats(bench_equity, sleeve.days_per_year)
    start, end = bot.equity.index[0].date(), bot.equity.index[-1].date()
    years = len(bot.equity) / sleeve.days_per_year
    lines = [
        f"# Backtest report: {sleeve.name} bot",
        "",
        f"Period: {start} to {end}. Holdings: {', '.join(sleeve.symbols)}.",
        f"Rule: hold an equal share of each symbol whose close is above its "
        f"{sleeve.sma_window}-day average; otherwise cash. Costs: {sleeve.trading_cost_bps:g} bps per trade.",
        "",
        f"| Measure | Bot | Buy & hold {sleeve.benchmark} |",
        "|---|---|---|",
    ]
    for k in s_bot:
        lines.append(f"| {k} | {_fmt(k, s_bot[k])} | {_fmt(k, s_bench[k])} |")
    lines += [
        "",
        f"Trades: {bot.trades} over the period (about {bot.trades / years:.0f} per year). "
        f"Share of the bot's money traded per year: {bot.turnover * 100:.0f}%.",
        "",
        "_Past results do not predict future results. Cash earns 0% in this backtest._",
    ]
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    name = argv[0] if argv else "etf"
    if name not in SLEEVES:
        print(f"Unknown bot '{name}'. Choose one of: {', '.join(SLEEVES)}")
        return 2
    sleeve = SLEEVES[name]
    closes = download_closes(sleeve)

    # Start once every symbol has prices. If that leaves too little history
    # (a very new stock), start when the first one has prices instead; newer
    # ones simply stay out until they have enough history.
    starts = [closes[s].first_valid_index() for s in sleeve.symbols]
    if len(closes.loc[max(starts):]) > sleeve.sma_window + 20:
        closes = closes.loc[max(starts):]
    else:
        closes = closes.loc[min(starts):]
    closes = closes.ffill()
    if len(closes) <= sleeve.sma_window + 1:
        print(f"Not enough price history yet to backtest the {sleeve.name} bot.")
        return 0

    # The bot's slice is treated as 100%, so the threshold is scaled up to match.
    bot = simulate(closes[sleeve.symbols], sleeve.sma_window, 1.0,
                   sleeve.rebalance_threshold / sleeve.budget, sleeve.trading_cost_bps,
                   sleeve.days_per_year)
    trade_start = bot.equity.index[sleeve.sma_window]
    bot = Result(bot.equity.loc[trade_start:] / bot.equity.loc[trade_start], bot.turnover, bot.trades)
    bench = closes[sleeve.benchmark].loc[trade_start:]
    bench = bench / bench.iloc[0]

    report = build_report(sleeve, bot, bench)
    sma = closes[sleeve.symbols].rolling(sleeve.sma_window).mean().iloc[-1]
    last = closes[sleeve.symbols].iloc[-1]
    report += (f"\n\n## Signal as of {closes.index[-1].date()}\n\n"
               f"| Symbol | Close | {sleeve.sma_window}-day average | Trend |\n|---|---|---|---|\n")
    report += "\n".join(
        f"| {s} | {last[s]:,.2f} | {sma[s]:,.2f} | {'up' if last[s] > sma[s] else 'down'} |" if pd.notna(sma[s])
        else f"| {s} | {last[s]:,.2f} | not enough history yet | out |"
        for s in sleeve.symbols)
    print(report)

    OUTPUT_DIR.mkdir(exist_ok=True)
    (OUTPUT_DIR / f"backtest_report_{sleeve.name}.md").write_text(report + "\n")
    pd.DataFrame({"bot": bot.equity, f"buy_hold_{sleeve.benchmark}": bench}).to_csv(
        OUTPUT_DIR / f"equity_curve_{sleeve.name}.csv")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
