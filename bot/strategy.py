"""The trading rule, in one place.

Rule: look at each ETF's latest close. If it is above its 200-day moving
average, it is in an uptrend and gets an equal share of the money. If not,
its share stays in cash. That's it.
"""

from __future__ import annotations

import pandas as pd

from bot import config


def uptrend_flags(closes: pd.DataFrame, window: int = config.SMA_WINDOW) -> pd.DataFrame:
    """For every day and ETF, True if the close is above its moving average.

    `closes` has one column per ETF and one row per trading day. Days without
    enough history for the average are False (the bot stays out).
    """
    sma = closes.rolling(window=window, min_periods=window).mean()
    return (closes > sma) & sma.notna()


def weights_from_flags(flags: pd.DataFrame, max_invested: float = config.MAX_INVESTED) -> pd.DataFrame:
    """Turn uptrend flags into target portfolio weights.

    Each ETF gets max_invested / N of the account, where N is the total
    number of ETFs in the list. ETFs not in an uptrend get 0, and that
    share stays in cash. Using the full list size (not just the ETFs that
    are trending) means the bot never piles everything into one ETF.
    """
    n = flags.shape[1]
    if n == 0:
        return flags.astype(float)
    return flags.astype(float) * (max_invested / n)


def target_weights(closes: pd.DataFrame,
                   window: int = config.SMA_WINDOW,
                   max_invested: float = config.MAX_INVESTED) -> dict[str, float]:
    """Target weights for today, based on the latest row of `closes`."""
    flags = uptrend_flags(closes, window)
    weights = weights_from_flags(flags, max_invested)
    latest = weights.iloc[-1]
    return {sym: float(w) for sym, w in latest.items()}
