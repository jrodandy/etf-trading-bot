"""All the knobs for the bot live here.

Change these values to change how the bot behaves. Every other file reads
from this one, so the backtest and the live paper trader always use the
same settings.
"""

# The ETFs the bot is allowed to hold. A mix of US stocks, international
# stocks, bonds and gold, so that something is usually trending up.
SYMBOLS = [
    "SPY",  # S&P 500 (large US companies)
    "QQQ",  # Nasdaq-100 (large US tech-heavy companies)
    "IWM",  # Russell 2000 (small US companies)
    "EFA",  # Developed markets outside North America
    "TLT",  # Long-term US Treasury bonds
    "GLD",  # Gold
]

# Trend rule: an ETF is "in an uptrend" when its latest close is above its
# average close over this many trading days (200 is roughly 10 months).
SMA_WINDOW = 200

# Fraction of the account the bot may invest. 1.0 = 100%. Anything not
# invested in an uptrending ETF stays in cash.
MAX_INVESTED = 1.0

# Only trade an ETF when its weight is off target by more than this much
# of the account. Stops the bot from making tiny, pointless trades.
REBALANCE_THRESHOLD = 0.02

# Assumed cost of each trade in the backtest (spread + slippage), in basis
# points of the amount traded. 5 bps = 0.05%.
TRADING_COST_BPS = 5.0

# Benchmark the backtest is compared against (simply buying and holding).
BENCHMARK = "SPY"

# How far back the backtest starts.
BACKTEST_START = "2007-01-01"
