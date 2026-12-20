import numpy as np
import pandas as pd

from bot.daytrade import (CONFIG, DayTradeConfig, add_signals, backtest_symbol, bullish_engulfing,
                          daily_equity, hammer, rsi, session_vwap)


def _bars(rows, start="2026-12-14 09:30"):
    idx = pd.date_range(start, periods=len(rows), freq="5min", tz="America/New_York")
    return pd.DataFrame(rows, columns=["open", "high", "low", "close", "volume"], index=idx, dtype=float)


def test_engulfing_and_hammer_detection():
    b = _bars([[10, 10.1, 9.8, 9.9, 100],     # red
               [9.85, 10.3, 9.8, 10.2, 100],  # green, engulfs the red body
               [10, 10.05, 9.5, 10.0, 100]])  # hammer: long lower wick, tiny body
    assert bullish_engulfing(b).tolist() == [False, True, False]
    assert hammer(b).iloc[2]


def test_vwap_resets_each_day():
    day1 = _bars([[10, 10, 10, 10, 100]] * 3)
    day2 = _bars([[20, 20, 20, 20, 100]] * 3, start="2026-12-15 09:30")
    v = session_vwap(pd.concat([day1, day2]))
    assert v.iloc[2] == 10 and v.iloc[3] == 20


def test_rsi_bounds():
    up = pd.Series(np.arange(1, 40, dtype=float))
    assert rsi(up).iloc[-1] == 100


def _trend_day_with_engulfing(after):
    rows = [[100 + i * 0.05, 100.1 + i * 0.05, 99.95 + i * 0.05, 100.05 + i * 0.05, 1000] for i in range(20)]
    rows += [[101.2, 101.25, 100.9, 101.0, 1000],      # red candle at 11:10
             [100.98, 101.5, 100.95, 101.4, 1000]]     # bullish engulfing
    rows += after
    return _bars(rows, start="2026-12-14 09:30")


def test_trade_hits_target():
    cfg = DayTradeConfig(rsi_min=0, rsi_max=100)
    b = _trend_day_with_engulfing([[101.4, 101.5, 101.3, 101.45, 1000], [101.45, 103, 101.4, 102.8, 1000]])
    trades = backtest_symbol(b, "X", cfg)
    assert trades and trades[0].reason == "target" and trades[0].pnl_r == 2.0


def test_trade_stopped_and_both_touched_counts_as_stop():
    cfg = DayTradeConfig(rsi_min=0, rsi_max=100)
    b = _trend_day_with_engulfing([[101.4, 105, 99, 101, 1000]])
    trades = backtest_symbol(b, "X", cfg)
    assert trades[0].reason == "stop" and trades[0].pnl_r == -1.0


def test_flat_by_close_and_equity():
    cfg = DayTradeConfig(rsi_min=0, rsi_max=100)
    b = _trend_day_with_engulfing([[101.4, 101.45, 101.35, 101.42, 1000]] * 3)
    trades = backtest_symbol(b, "X", cfg)
    assert trades[0].reason == "close"
    eq = daily_equity(trades, cfg)
    assert len(eq) == 1


def test_no_entries_in_first_15_minutes():
    b = _bars([[10, 10.1, 9.8, 9.9, 100], [9.85, 10.3, 9.8, 10.2, 100]])
    assert not add_signals(b).signal.any()
    assert CONFIG.max_position * len(CONFIG.symbols) <= 1.0  # never more than 100% at once


def test_live_sizing_and_plan():
    from bot.daylive import plan_from_candle, shares_for
    # $15,000, risk 1% = $150; $1 risk/share -> 150 shares, capped at 20% = $3,000 / $100 = 30
    assert shares_for(15_000, 100.0, 99.0) == 30
    assert shares_for(15_000, 100.0, 90.0) == 15
    assert shares_for(15_000, 100.0, 110.0) == 15   # shorts: stop above entry
    long = plan_from_candle(100, 101, 99.5, 100.8)
    assert long["side"] == "long" and long["stop"] == 99.49 and long["target"] > 100.8
    short = plan_from_candle(100, 100.5, 99, 99.2)
    assert short["side"] == "short" and short["stop"] == 100.51 and short["target"] < 99.2
    assert plan_from_candle(100, 100.1, 99.9, 100.02) is None   # too flat


def test_orb_long_and_short_days():
    from bot.orb import ORBConfig, backtest_symbol as orb_bt
    cfg = ORBConfig(reward_risk=2.0, slippage_bps=0)
    up = _bars([[100, 101, 99.5, 100.8, 1], [100.8, 102, 100.7, 101.9, 1], [101.9, 104, 101.8, 103.5, 1]])
    t = orb_bt(up, "X", cfg)[0]
    assert t.pattern == "orb-long" and t.stop == 99.49 and t.reason == "target"
    down = _bars([[100, 100.5, 99, 99.2, 1], [99.2, 99.3, 98, 98.1, 1], [98.1, 98.2, 97.9, 98.0, 1]],
                 start="2026-12-15 09:30")
    t = orb_bt(down, "X", cfg)[0]
    assert t.pattern == "orb-short" and t.stop == 100.51 and t.reason == "close" and t.ret > 0


def test_in_play_filter_keeps_highest_relative_volume():
    from bot.orb import ORBConfig, backtest_universe
    cfg = ORBConfig(in_play_top=1, rvol_lookback=5, slippage_bps=0, reward_risk=2.0)
    def days(vol_last):
        frames = []
        for d in range(7):
            v = vol_last if d == 6 else 100
            frames.append(_bars([[100, 101, 99.5, 100.8, v], [100.8, 101, 100.7, 100.9, 1]],
                                start=f"2026-12-{7 + d:02d} 09:30"))
        return pd.concat(frames)
    trades = backtest_universe({"HOT": days(500), "COLD": days(100)}, cfg)
    last_day = {t.symbol for t in trades if t.entry_time.day == 13}
    assert last_day == {"HOT"}


def test_live_in_play_picks_top_relative_volume():
    from bot.daylive import DayTrader
    from bot.orb import ORBConfig
    bot = object.__new__(DayTrader)
    bot.cfg = ORBConfig(in_play_top=2)
    bot.usual_volume = {"A": 100, "B": 100, "C": 100, "D": 100}
    candles = {s: pd.Series({"volume": v}) for s, v in {"A": 300, "B": 50, "C": 500, "D": 150}.items()}
    assert bot.in_play(candles) == ["C", "A"]


def test_daily_goal_stops_when_up_25():
    from bot.daily_goal import GoalConfig, simulate_days
    from bot.orb import ORBConfig
    cfg = ORBConfig(rvol_lookback=5, in_play_top=4, slippage_bps=0, min_rvol=0.0)
    frames = []
    for d in range(7):
        rows = [[100, 101, 99.5, 100.8, 100], [100.8, 101.0, 100.7, 100.9, 1],
                [100.9, 103, 100.8, 102.5, 1], [102.5, 102.6, 99.0, 99.2, 1]]
        frames.append(_bars(rows, start=f"2026-12-{7 + d:02d} 09:30"))
    bars = {"X": pd.concat(frames)}
    capped = simulate_days(bars, GoalConfig(goal=25), cfg)
    uncapped = simulate_days(bars, GoalConfig(goal=0), cfg)
    assert (capped["ended"] == "goal").all() and (capped["pnl"] >= 25).all()
    assert (uncapped["pnl"] < capped["pnl"]).all()   # without the goal it gave the gain back


def test_goal_in_dollars_or_percent():
    from bot.orb import ORBConfig
    assert ORBConfig().goal_dollars(15_000) == 100
    assert ORBConfig(daily_goal_pct=0.5).goal_dollars(15_000) == 75
    assert ORBConfig(daily_max_loss_pct=1).max_loss_dollars(100) == 1


def test_live_day_pnl_counts_fills_and_open_positions():
    from types import SimpleNamespace as NS
    from datetime import datetime, timezone
    from bot.daylive import DayTrader
    from bot.orb import ORBConfig
    bot = object.__new__(DayTrader)
    bot.cfg = ORBConfig()
    leg = NS(filled_qty="10", filled_avg_price="103", side="sell", legs=None)      # target hit: +$30
    entry = NS(filled_qty="10", filled_avg_price="100", side="buy", legs=[leg])
    short = NS(filled_qty="5", filled_avg_price="50", side="sell", legs=None)     # still open short
    bot.trading = NS(get_orders=lambda req: [entry, short],
                     get_all_positions=lambda: [NS(symbol="AMD", market_value="-245")])  # worth $49 now
    assert bot.day_pnl(datetime(2026, 12, 21, 15, tzinfo=timezone.utc)) == 30 + 250 - 245
