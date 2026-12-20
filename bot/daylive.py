"""Live day trader: opening-range breakout, against the Alpaca PAPER account.

Run with:  python -m bot.daylive        (runs all day on the server)

Each trading day (rules in orb.py):
1. Before the open, work out each stock's usual opening volume (last 14 days).
   At 9:35:10 a.m. New York time, read each stock's opening 5-minute candle
   and keep only the "stocks in play": the 5 with the biggest opening volume
   compared with usual (and at least their usual amount).
2. For those: green candle -> buy; red candle -> sell short (if Alpaca allows shorting
   that stock); almost flat -> skip.
3. Every order is a BRACKET order: Alpaca itself holds the stop-loss (other
   end of the opening candle) and the profit target, so they work even if
   this program hiccups.
4. Every minute it adds up the day's profit/loss. Once it reaches the daily
   goal or the daily loss limit (orb.py), it closes everything and stops
   until tomorrow.
5. At 3:55 p.m. it cancels leftover orders and closes everything, so nothing
   is held overnight.

It only touches its own stocks and sizes trades from its own slice of the
account (`budget`), so it doesn't interfere with the other bots.
Needs ALPACA_API_KEY / ALPACA_SECRET_KEY in the environment.

SAFETY: always connects to Alpaca's paper (fake-money) endpoint.
"""

from __future__ import annotations

import logging
import math
import os
import signal
import sys
import time as systime
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd

from bot.orb import ORB, ORBConfig

PAPER = True  # Do not change without a deliberate decision to trade real money.
NY = ZoneInfo("America/New_York")
ORDER_PREFIX = "orb-"
ENTRY_AT = time(9, 35, 10)
log = logging.getLogger("daytrader")


def shares_for(sleeve_money: float, entry: float, stop: float, cfg: ORBConfig = ORB) -> int:
    """Whole shares so a stop-out loses about `risk_per_trade` of the money."""
    risk_per_share = abs(entry - stop)
    if risk_per_share <= 0 or entry <= 0:
        return 0
    by_risk = sleeve_money * cfg.risk_per_trade / risk_per_share
    by_size = sleeve_money * cfg.max_position / entry
    return max(int(math.floor(min(by_risk, by_size))), 0)


def plan_from_candle(o: float, h: float, l: float, c: float, cfg: ORBConfig = ORB) -> dict | None:
    """Decide the trade from the opening candle. Entry is estimated at its close."""
    if o <= 0 or abs(c - o) / o < cfg.min_range_pct or h <= l:
        return None
    if c > o:
        stop = round(l - 0.01, 2)
        risk = c - stop
        return {"side": "long", "entry": c, "stop": stop, "target": round(c + cfg.reward_risk * risk, 2)}
    if not cfg.allow_short:
        return None
    stop = round(h + 0.01, 2)
    risk = stop - c
    return {"side": "short", "entry": c, "stop": stop, "target": round(c - cfg.reward_risk * risk, 2)}


class DayTrader:
    def __init__(self, api_key: str, secret_key: str, cfg: ORBConfig = ORB):
        from alpaca.data.historical import StockHistoricalDataClient
        from alpaca.trading.client import TradingClient

        self.cfg = cfg
        self.trading = TradingClient(api_key, secret_key, paper=PAPER)
        self.data = StockHistoricalDataClient(api_key, secret_key)
        self.entered_on = None
        self.flattened_on = None
        self.done_for_day = None
        self.money_today = None
        self.usual_volume: dict[str, float] = {}
        self.usual_for = None

    def opening_candles(self, day_open: datetime) -> dict[str, pd.Series]:
        from alpaca.data.enums import DataFeed
        from alpaca.data.requests import StockBarsRequest
        from alpaca.data.timeframe import TimeFrame, TimeFrameUnit

        df = self.data.get_stock_bars(StockBarsRequest(
            symbol_or_symbols=self.cfg.symbols,
            timeframe=TimeFrame(self.cfg.opening_minutes, TimeFrameUnit.Minute),
            start=day_open, end=day_open + timedelta(minutes=self.cfg.opening_minutes),
            feed=DataFeed.IEX)).df
        out = {}
        if df.empty:
            return out
        for sym in self.cfg.symbols:
            if sym in df.index.get_level_values("symbol"):
                out[sym] = df.xs(sym, level="symbol").iloc[0]
        return out

    def load_usual_volume(self, day_open: datetime) -> None:
        """Average opening-range volume per stock over the previous days."""
        from alpaca.data.enums import DataFeed
        from alpaca.data.requests import StockBarsRequest
        from alpaca.data.timeframe import TimeFrame, TimeFrameUnit

        df = self.data.get_stock_bars(StockBarsRequest(
            symbol_or_symbols=self.cfg.symbols,
            timeframe=TimeFrame(self.cfg.opening_minutes, TimeFrameUnit.Minute),
            start=day_open - timedelta(days=self.cfg.rvol_lookback * 2 + 7), end=day_open,
            feed=DataFeed.IEX)).df
        usual = {}
        for sym in self.cfg.symbols:
            if df.empty or sym not in df.index.get_level_values("symbol"):
                continue
            bars = df.xs(sym, level="symbol")
            idx = pd.to_datetime(bars.index).tz_convert(NY)
            opening = bars["volume"][(idx.hour == 9) & (idx.minute == 30)]
            if len(opening) >= 5:
                usual[sym] = float(opening.tail(self.cfg.rvol_lookback).mean())
        self.usual_volume, self.usual_for = usual, day_open.date()
        log.info("Loaded usual opening volume for %d stocks", len(usual))

    def in_play(self, candles: dict[str, pd.Series]) -> list[str]:
        if self.cfg.in_play_top <= 0:
            return list(candles)
        rvol = {s: float(c["volume"]) / self.usual_volume[s] for s, c in candles.items()
                if self.usual_volume.get(s)}
        ranked = sorted((s for s, r in rvol.items() if r >= self.cfg.min_rvol), key=rvol.get, reverse=True)
        picks = ranked[:self.cfg.in_play_top]
        log.info("Stocks in play today: %s", ", ".join(f"{s} ({rvol[s]:.1f}x)" for s in picks) or "none")
        return picks

    def enter(self, now: datetime) -> None:
        from alpaca.trading.enums import OrderClass, OrderSide, TimeInForce
        from alpaca.trading.requests import MarketOrderRequest, StopLossRequest, TakeProfitRequest

        ny = now.astimezone(NY)
        day_open = ny.replace(hour=9, minute=30, second=0, microsecond=0)
        money = float(self.trading.get_account().equity) * self.cfg.budget
        self.money_today = money
        held = {p.symbol for p in self.trading.get_all_positions()}
        if self.usual_for != day_open.date():
            self.load_usual_volume(day_open)
        candles = self.opening_candles(day_open)
        for sym in self.in_play(candles):
            bar = candles[sym]
            if sym in held:
                continue
            plan = plan_from_candle(bar["open"], bar["high"], bar["low"], bar["close"], self.cfg)
            if not plan:
                log.info("%s: opening candle too flat, skipping today", sym)
                continue
            if plan["side"] == "short":
                asset = self.trading.get_asset(sym)
                if not (asset.shortable and asset.easy_to_borrow):
                    log.info("%s: can't short today, skipping", sym)
                    continue
            qty = shares_for(money, plan["entry"], plan["stop"], self.cfg)
            if qty < 1:
                continue
            order = MarketOrderRequest(
                symbol=sym, qty=qty, time_in_force=TimeInForce.DAY,
                side=OrderSide.BUY if plan["side"] == "long" else OrderSide.SELL,
                order_class=OrderClass.BRACKET,
                take_profit=TakeProfitRequest(limit_price=plan["target"]),
                stop_loss=StopLossRequest(stop_price=plan["stop"]),
                client_order_id=f"{ORDER_PREFIX}{sym}-{ny:%Y%m%d}",
            )
            try:
                self.trading.submit_order(order)
                log.info("%s %s x%d entry~%.2f stop %.2f target %.2f", plan["side"].upper(), sym, qty,
                         plan["entry"], plan["stop"], plan["target"])
            except Exception as exc:
                log.warning("Order for %s failed: %s", sym, exc)
        self.entered_on = ny.date()

    def day_pnl(self, now: datetime) -> float:
        """Today's profit/loss on this bot's stocks: cash from today's fills + value still held."""
        from alpaca.trading.enums import QueryOrderStatus
        from alpaca.trading.requests import GetOrdersRequest

        midnight = now.astimezone(NY).replace(hour=0, minute=0, second=0, microsecond=0)
        orders = self.trading.get_orders(GetOrdersRequest(
            status=QueryOrderStatus.ALL, after=midnight, symbols=self.cfg.symbols, nested=True, limit=500))
        cash = 0.0

        def walk(o):
            nonlocal cash
            qty = float(o.filled_qty or 0)
            if qty and o.filled_avg_price:
                side = str(o.side.value if hasattr(o.side, "value") else o.side)
                cash += (1 if side == "sell" else -1) * qty * float(o.filled_avg_price)
            for leg in (o.legs or []):
                walk(leg)

        for o in orders:
            walk(o)
        held = sum(float(p.market_value) for p in self.trading.get_all_positions() if p.symbol in self.cfg.symbols)
        return cash + held

    def check_goal(self, now: datetime) -> None:
        money = self.money_today or float(self.trading.get_account().equity) * self.cfg.budget
        goal, limit = self.cfg.goal_dollars(money), self.cfg.max_loss_dollars(money)
        pnl = self.day_pnl(now)
        hit = ("goal" if goal and pnl >= goal else "loss limit" if limit and pnl <= -limit else None)
        if hit:
            log.info("Day P&L %+.2f hit the daily %s; closing everything until tomorrow.", pnl, hit)
            self.flatten(now)
            self.done_for_day = now.astimezone(NY).date()

    def flatten(self, now: datetime) -> None:
        from alpaca.trading.enums import QueryOrderStatus
        from alpaca.trading.requests import GetOrdersRequest

        for o in self.trading.get_orders(GetOrdersRequest(status=QueryOrderStatus.OPEN, symbols=self.cfg.symbols)):
            try:
                self.trading.cancel_order_by_id(o.id)
            except Exception as exc:
                log.warning("Cancel %s failed: %s", o.symbol, exc)
        systime.sleep(2)
        for p in self.trading.get_all_positions():
            if p.symbol in self.cfg.symbols:
                try:
                    self.trading.close_position(p.symbol)
                    log.info("End of day: closed %s", p.symbol)
                except Exception as exc:
                    log.warning("Closing %s failed: %s", p.symbol, exc)
        self.flattened_on = now.astimezone(NY).date()

    def step(self, now: datetime) -> float:
        """Do whatever is due now; return seconds to sleep."""
        clock = self.trading.get_clock()
        if not clock.is_open:
            log.info("Market closed. Next open %s.", clock.next_open.astimezone(NY))
            return max(min((clock.next_open - now).total_seconds(), 3600), 30)
        ny = now.astimezone(NY)
        flat_by = time(*map(int, self.cfg.flat_by.split(":")))
        if ny.time() >= flat_by:
            if self.flattened_on != ny.date():
                self.flatten(now)
            return 60
        entry_at = ENTRY_AT if self.cfg.opening_minutes == 5 else \
            time(9, 30 + self.cfg.opening_minutes, 10)
        if ny.time() < entry_at:
            day_open = ny.replace(hour=9, minute=30, second=0, microsecond=0)
            if self.usual_for != ny.date():
                self.load_usual_volume(day_open)   # do the slow part before 9:35
            target = ny.replace(hour=entry_at.hour, minute=entry_at.minute, second=entry_at.second, microsecond=0)
            return max((target - ny).total_seconds(), 1)
        if self.entered_on != ny.date():
            late = (datetime.combine(ny.date(), ny.time()) - datetime.combine(ny.date(), entry_at)) > timedelta(minutes=10)
            if late:
                # Started too long after the open: the opening signal is stale, so sit today out.
                log.info("Too late for today's opening trade; waiting for tomorrow.")
                self.entered_on = ny.date()
            else:
                self.enter(now)
        elif self.done_for_day != ny.date():
            self.check_goal(now)
        return 60


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    api_key, secret_key = os.environ.get("ALPACA_API_KEY"), os.environ.get("ALPACA_SECRET_KEY")
    if not api_key or not secret_key:
        log.error("Missing ALPACA_API_KEY / ALPACA_SECRET_KEY.")
        return 1
    bot = DayTrader(api_key, secret_key)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    log.info("Day trader started (paper, opening-range breakout). Stocks: %s", ", ".join(ORB.symbols))
    while True:
        try:
            wait = bot.step(datetime.now(timezone.utc))
        except Exception as exc:
            log.exception("Error in loop: %s", exc)
            wait = 30
        systime.sleep(wait)


if __name__ == "__main__":
    sys.exit(main())
