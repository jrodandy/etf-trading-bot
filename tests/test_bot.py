import numpy as np
import pandas as pd

from bot.backtest import simulate, stats
from bot.strategy import target_weights, uptrend_flags
from bot.trader import plan_orders


def _closes(**series):
    idx = pd.bdate_range("2020-01-01", periods=len(next(iter(series.values()))))
    return pd.DataFrame(series, index=idx)


def test_uptrend_needs_full_window():
    closes = _closes(A=np.arange(1, 11, dtype=float))
    flags = uptrend_flags(closes, window=5)
    assert not flags["A"].iloc[:4].any()
    assert flags["A"].iloc[4:].all()  # rising prices are above their average


def test_target_weights_equal_share_and_cash_for_downtrend():
    up = np.linspace(100, 200, 30)
    down = np.linspace(200, 100, 30)
    closes = _closes(UP=up, DOWN=down)
    w = target_weights(closes, window=10, max_invested=1.0)
    assert w == {"UP": 0.5, "DOWN": 0.0}


def test_simulate_does_not_peek_ahead():
    # Price jumps 10% on the very last day. A bot that only decides at the
    # previous close cannot have known, so a fully flat-before bot gains 0.
    prices = np.r_[np.full(20, 100.0), 110.0]
    res = simulate(_closes(A=prices), window=5, threshold=0.0, cost_bps=0.0)
    assert res.equity.iloc[-1] == 1.0


def test_simulate_follows_uptrend_and_charges_costs():
    prices = np.linspace(100, 150, 60)
    free = simulate(_closes(A=prices), window=5, threshold=0.0, cost_bps=0.0)
    costly = simulate(_closes(A=prices), window=5, threshold=0.0, cost_bps=50.0)
    assert free.equity.iloc[-1] > 1.3
    assert costly.equity.iloc[-1] < free.equity.iloc[-1]


def test_stats_drawdown():
    eq = pd.Series([1.0, 1.2, 0.9, 1.1], index=pd.bdate_range("2020-01-01", periods=4))
    assert abs(stats(eq)["Worst drop (max drawdown)"] - (0.9 / 1.2 - 1)) < 1e-12


def test_plan_orders_sells_first_and_skips_small_gaps():
    targets = {"A": 0.5, "B": 0.5, "C": 0.0}
    holdings = {"A": 4_950.0, "C": 3_000.0}
    orders = plan_orders(targets, holdings, equity=10_000.0, threshold=0.02)
    assert orders[0] == {"symbol": "C", "side": "sell", "amount": "all"}
    assert {"symbol": "B", "side": "buy", "amount": 5_000.0} in orders
    assert not any(o["symbol"] == "A" for o in orders)  # 0.5% off target: no trade
