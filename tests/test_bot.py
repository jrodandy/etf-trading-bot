import numpy as np
import pandas as pd

from bot.backtest import simulate, stats
from bot.strategy import target_weights, uptrend_flags
from datetime import datetime, timezone

from bot.config import CRYPTO, ETF, SLEEVES
from bot.trader import completed_days, plan_orders, position_key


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


def test_budgets_split_the_account():
    from bot.daytrade import CONFIG as DAY
    assert abs(sum(s.budget for s in SLEEVES.values()) + DAY.budget - 1.0) < 1e-9
    from bot.orb import ORB
    assert ORB.budget == DAY.budget
    all_symbols = [sym for s in SLEEVES.values() for sym in s.symbols] + ORB.symbols
    assert len(all_symbols) == len(set(all_symbols))  # no symbol in two bots


def test_crypto_target_uses_its_budget():
    closes = _closes(**{"BTC/USD": np.linspace(100, 200, 60), "ETH/USD": np.linspace(200, 100, 60)})
    w = target_weights(closes, window=CRYPTO.sma_window, max_invested=CRYPTO.budget)
    assert w == {"BTC/USD": CRYPTO.budget / 2, "ETH/USD": 0.0}


def test_position_key_matches_alpaca_crypto_symbols():
    assert position_key("BTC/USD") == "BTCUSD"
    assert position_key("SPY") == "SPY"


def test_completed_days_drops_todays_unfinished_bar():
    bars = pd.DataFrame({"timestamp": pd.to_datetime(
        ["2026-12-13T00:00Z", "2026-12-14T00:00Z", "2026-12-15T00:00Z"]), "close": [1, 2, 3]})
    kept = completed_days(bars, datetime(2026, 12, 15, 15, 30, tzinfo=timezone.utc))
    assert kept["close"].tolist() == [1, 2]


def test_dashboard_builds_without_network(monkeypatch):
    from types import SimpleNamespace as NS

    import bot.dashboard as dash
    from bot.config import SLEEVES

    def fake_closes(sleeve, *_):
        return _closes(**{s: np.linspace(100, 200, sleeve.sma_window + 5) for s in sleeve.symbols})

    monkeypatch.setattr(dash, "fetch_closes", fake_closes)
    ts = [1765800000 + 86400 * i for i in range(5)]
    trading = NS(
        get_account=lambda: NS(equity="101000", cash="50000"),
        get_portfolio_history=lambda req: NS(timestamp=ts, equity=[100000, 100500, 0, 100800, 101000]),
        get_all_positions=lambda: [NS(symbol="BTCUSD", market_value="15000", unrealized_pl="250")],
        get_orders=lambda req: [NS(submitted_at=datetime(2026, 12, 15, 15, 30, tzinfo=timezone.utc), created_at=None,
                                   notional="15000", qty=None, filled_avg_price="45000", status="filled",
                                   side="buy", symbol="BTC/USD")],
    )
    page = dash.build(trading, "k", "s", datetime(2026, 12, 16, 12, tzinfo=timezone.utc))
    assert "$101,000.00" in page and "xychart-beta" in page and "BTC/USD" in page
    assert all(s in page for sl in SLEEVES.values() for s in sl.symbols)


def test_new_stock_without_enough_history_stays_out():
    closes = _closes(OLD=np.linspace(100, 200, 60), NEW=np.r_[np.full(40, np.nan), np.linspace(50, 80, 20)])
    w = target_weights(closes, window=50, max_invested=0.15)
    assert w["NEW"] == 0.0 and abs(w["OLD"] - 0.075) < 1e-12
