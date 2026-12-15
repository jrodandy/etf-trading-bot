"""Live day trader: runs all day on a server, against the Alpaca PAPER account.

Run with:  python -m bot.daylive

Every 5 minutes during market hours it:
1. downloads today's 5-minute candles for the day-trading stocks,
2. checks the candle that just finished for a signal (rules in daytrade.py),
3. on a signal, buys with a BRACKET order: Alpaca itself holds the stop-loss
   and the profit target, so they work even if this program hiccups,
4. at 3:55 p.m. New York time cancels leftover orders and sells everything
   it holds, so it never keeps a position overnight.

It only touches its own stocks (see daytrade.py) and sizes trades from its
own slice of the account (`budget`), so it doesn't interfere with the other
bots. Needs ALPACA_API_KEY / ALPACA_SECRET_KEY in the environment.

SAFETY: always connects to Alpaca's paper (fake-money) endpoint.
"""

from __future__ import annotations

import logging
import math
import os
import signal
import sys
import time as systime
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd

from bot.daytrade import CONFIG, add_signals

PAPER = True  # Do not change without a deliberate decision to trade real money.
NY = ZoneInfo("America/New_York")
ORDER_PREFIX = "day-"   # tags this bot's orders so it can count them
log = logging.getLogger("daytrader")


def shares_for(sleeve_money: float, entry: float, stop: float, cfg=CONFIG) -> int:
    """Whole shares to buy so a stop-out loses about `risk_per_trade` of the money."""
    risk_per_share = entry - stop
    if risk_per_share <= 0 or entry <= 0:
        return 0
    by_risk = sleeve_money * cfg.risk_per_trade / risk_per_share
    by_size = sleeve_money * cfg.max_position / entry
    return max(int(math.floor(min(by_risk, by_size))), 0)


def entry_plan(df: pd.DataFrame, cfg=CONFIG) -> dict | None:
    """If the last finished candle is a signal, return entry/stop/target."""
    if df.empty or not bool(df["signal"].iloc[-1]):
        return None
    last = df.iloc[-1]
    entry = float(last["close"])          # the next candle opens about here
    stop = round(float(last["pattern_low"]) - 0.01, 2)
    if entry - stop <= 0 or (entry - stop) / entry < 0.0005:
        return None
    target = round(entry + cfg.reward_risk * (entry - stop), 2)
    return {"entry": entry, "stop": stop, "target": target,
            "pattern": "engulfing" if bool(last["engulfing"]) else "hammer"}


class DayTrader:
    def __init__(self, api_key: str, secret_key: str, cfg=CONFIG):
        from alpaca.data.historical import StockHistoricalDataClient
        from alpaca.trading.client import TradingClient

        self.cfg = cfg
        self.trading = TradingClient(api_key, secret_key, paper=PAPER)
        self.data = StockHistoricalDataClient(api_key, secret_key)
        self.flattened_on = None

    # ------------------------------------------------------------ helpers
    def candles(self, now: datetime) -> dict[str, pd.DataFrame]:
        """Finished 5-minute candles from the last two sessions (RSI needs history)."""
        from alpaca.data.enums import DataFeed
        from alpaca.data.requests import StockBarsRequest
        from alpaca.data.timeframe import TimeFrame, TimeFrameUnit

        df = self.data.get_stock_bars(StockBarsRequest(
            symbol_or_symbols=self.cfg.symbols,
            timeframe=TimeFrame(self.cfg.timeframe_minutes, TimeFrameUnit.Minute),
            start=now - timedelta(days=4), end=now, feed=DataFeed.IEX)).df
        out = {}
        if df.empty:
            return out
        for sym in self.cfg.symbols:
            if sym not in df.index.get_level_values("symbol"):
                continue
            bars = df.xs(sym, level="symbol").copy()
            bars.index = pd.to_datetime(bars.index).tz_convert(NY)
            bars = bars.between_time("09:30", "15:59")
            # Drop the candle that is still forming.
            bars = bars[bars.index + pd.Timedelta(minutes=self.cfg.timeframe_minutes) <= now.astimezone(NY)]
            out[sym] = bars[["open", "high", "low", "close", "volume"]]
        return out

    def trades_today(self, now: datetime) -> dict[str, int]:
        from alpaca.trading.enums import QueryOrderStatus
        from alpaca.trading.requests import GetOrdersRequest

        midnight = now.astimezone(NY).replace(hour=0, minute=0, second=0, microsecond=0)
        orders = self.trading.get_orders(GetOrdersRequest(
            status=QueryOrderStatus.ALL, after=midnight, symbols=self.cfg.symbols, limit=500))
        counts: dict[str, int] = {}
        for o in orders:
            if (o.client_order_id or "").startswith(ORDER_PREFIX):
                counts[o.symbol] = counts.get(o.symbol, 0) + 1
        return counts

    def my_positions(self) -> dict[str, float]:
        return {p.symbol: float(p.qty) for p in self.trading.get_all_positions() if p.symbol in self.cfg.symbols}

    # ------------------------------------------------------------ actions
    def check_entries(self, now: datetime) -> None:
        from alpaca.trading.enums import OrderClass, OrderSide, TimeInForce
        from alpaca.trading.requests import MarketOrderRequest, StopLossRequest, TakeProfitRequest

        t = now.astimezone(NY).time()
        if not (self.cfg.first_entry <= t < self.cfg.last_entry):
            return
        held = self.my_positions()
        counts = self.trades_today(now)
        money = float(self.trading.get_account().equity) * self.cfg.budget
        today = now.astimezone(NY).date()
        for sym, bars in self.candles(now).items():
            if sym in held or counts.get(sym, 0) >= self.cfg.max_trades_per_symbol_per_day:
                continue
            if bars.empty or bars.index[-1].date() != today:
                continue
            plan = entry_plan(add_signals(bars, self.cfg), self.cfg)
            if not plan:
                continue
            qty = shares_for(money, plan["entry"], plan["stop"], self.cfg)
            if qty < 1:
                log.info("%s signal skipped: less than one share fits the risk limit", sym)
                continue
            order = MarketOrderRequest(
                symbol=sym, qty=qty, side=OrderSide.BUY, time_in_force=TimeInForce.DAY,
                order_class=OrderClass.BRACKET,
                take_profit=TakeProfitRequest(limit_price=plan["target"]),
                stop_loss=StopLossRequest(stop_price=plan["stop"]),
                client_order_id=f"{ORDER_PREFIX}{sym}-{now:%Y%m%d%H%M%S}",
            )
            try:
                self.trading.submit_order(order)
                log.info("BUY %s x%d (%s) entry~%.2f stop %.2f target %.2f",
                         sym, qty, plan["pattern"], plan["entry"], plan["stop"], plan["target"])
            except Exception as exc:
                log.warning("Order for %s failed: %s", sym, exc)

    def flatten(self, now: datetime) -> None:
        """Cancel this bot's open orders and sell all its positions."""
        from alpaca.trading.enums import QueryOrderStatus
        from alpaca.trading.requests import GetOrdersRequest

        for o in self.trading.get_orders(GetOrdersRequest(status=QueryOrderStatus.OPEN, symbols=self.cfg.symbols)):
            try:
                self.trading.cancel_order_by_id(o.id)
            except Exception as exc:
                log.warning("Cancel %s failed: %s", o.symbol, exc)
        systime.sleep(2)
        for sym in self.my_positions():
            try:
                self.trading.close_position(sym)
                log.info("End of day: closed %s", sym)
            except Exception as exc:
                log.warning("Closing %s failed: %s", sym, exc)
        self.flattened_on = now.astimezone(NY).date()

    # ------------------------------------------------------------ main loop
    def step(self, now: datetime) -> float:
        """Do whatever is due now; return seconds to sleep."""
        clock = self.trading.get_clock()
        if not clock.is_open:
            wait = (clock.next_open - now).total_seconds()
            log.info("Market closed. Next open %s.", clock.next_open.astimezone(NY))
            return max(min(wait, 3600), 30)
        ny = now.astimezone(NY)
        if ny.time() >= self.cfg.flat_by:
            if self.flattened_on != ny.date():
                self.flatten(now)
            return 60
        self.check_entries(now)
        # Wake 15 seconds after the next 5-minute candle closes.
        m = self.cfg.timeframe_minutes
        nxt = ny.replace(second=0, microsecond=0) + timedelta(minutes=m - ny.minute % m)
        return max((nxt - ny).total_seconds() + 15, 5)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    api_key, secret_key = os.environ.get("ALPACA_API_KEY"), os.environ.get("ALPACA_SECRET_KEY")
    if not api_key or not secret_key:
        log.error("Missing ALPACA_API_KEY / ALPACA_SECRET_KEY.")
        return 1
    bot = DayTrader(api_key, secret_key)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    log.info("Day trader started (paper). Stocks: %s", ", ".join(CONFIG.symbols))
    while True:
        try:
            wait = bot.step(datetime.now(timezone.utc))
        except Exception as exc:  # network blips etc.: log and try again shortly
            log.exception("Error in loop: %s", exc)
            wait = 30
        systime.sleep(wait)


if __name__ == "__main__":
    sys.exit(main())
