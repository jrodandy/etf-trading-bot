"""All the knobs for the bots live here.

Several bots ("sleeves") share one Alpaca paper account. The day trader's
settings are in daytrade.py; its 15% slice is part of the split below. Each one
gets its own slice of the account (BUDGET) and only ever looks at and trades
its own symbols, so they never step on each other.

Change these values to change how the bots behave. The backtest and the live
paper trader read from here, so they always use the same settings.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Sleeve:
    name: str
    symbols: list[str]            # symbols as Alpaca names them
    yahoo_symbols: dict[str, str]  # same symbols as Yahoo Finance names them (for the backtest)
    sma_window: int               # trend rule: above this many days' average = uptrend
    budget: float                 # fraction of the account this bot may use
    rebalance_threshold: float    # ignore gaps smaller than this fraction of the whole account
    trading_cost_bps: float       # assumed cost per trade in the backtest (basis points)
    benchmark: str                # compared against simply buying and holding this
    backtest_start: str
    days_per_year: int            # 252 for stock markets, 365 for crypto (trades every day)
    crypto: bool = False


ETF = Sleeve(
    name="etf",
    symbols=[
        "SPY",  # S&P 500 (large US companies)
        "QQQ",  # Nasdaq-100 (large US tech-heavy companies)
        "IWM",  # Russell 2000 (small US companies)
        "EFA",  # Developed markets outside North America
        "TLT",  # Long-term US Treasury bonds
        "GLD",  # Gold
        "VT",   # Whole world stock market (closest US-listed match to XEQT)
    ],
    yahoo_symbols={s: s for s in ["SPY", "QQQ", "IWM", "EFA", "TLT", "GLD", "VT"]},
    sma_window=200,          # roughly 10 months of trading days
    budget=0.50,             # 50% of the account
    rebalance_threshold=0.02,
    trading_cost_bps=5.0,
    benchmark="SPY",
    backtest_start="2007-01-01",
    days_per_year=252,
)

CRYPTO = Sleeve(
    name="crypto",
    symbols=["BTC/USD", "ETH/USD"],
    yahoo_symbols={"BTC/USD": "BTC-USD", "ETH/USD": "ETH-USD"},
    sma_window=50,           # crypto trends turn faster, so a shorter average (50 days)
    budget=0.20,             # 20% of the account
    rebalance_threshold=0.03,
    trading_cost_bps=25.0,   # crypto trading fees and spreads are higher than for ETFs
    benchmark="BTC/USD",
    backtest_start="2017-11-09",  # first day Yahoo has Ethereum prices
    days_per_year=365,
    crypto=True,
)

STOCKS = Sleeve(
    name="stocks",
    symbols=[
        "ANT",   # Anthropic (Nasdaq, listed Nov 19, 2026)
        "SPCX",  # SpaceX (Nasdaq, listed Jun 12, 2026)
    ],
    yahoo_symbols={"ANT": "ANT", "SPCX": "SPCX", "SPY": "SPY"},
    sma_window=50,           # these companies are new to the market, so a 50-day average.
                             # A stock is skipped until it has 50 days of trading history.
    budget=0.15,             # 15% of the account: single companies are riskier than funds
    rebalance_threshold=0.02,
    trading_cost_bps=10.0,
    benchmark="SPY",
    backtest_start="2026-06-01",
    days_per_year=252,
)

SLEEVES = {"etf": ETF, "crypto": CRYPTO, "stocks": STOCKS}
