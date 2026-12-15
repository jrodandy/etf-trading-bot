"""The live bot: runs once a day against an Alpaca PAPER account.

Run it with:  python -m bot.trader

What it does each run:
1. Checks the market is open (otherwise it does nothing).
2. Downloads recent daily prices for the ETFs from Alpaca.
3. Applies the trend rule from strategy.py, using only fully completed days.
4. Compares the target with what the account holds and places market orders
   for the differences: sells first, then buys.

It needs two environment variables (set as GitHub secrets for the cloud run):
    ALPACA_API_KEY, ALPACA_SECRET_KEY   (keys from the PAPER trading dashboard)

Set DRY_RUN=1 to print the planned orders without placing them.

SAFETY: this file always connects to Alpaca's paper (fake-money) endpoint.
Switching to real money would need a deliberate code change.
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone

import pandas as pd

from bot import config
from bot.strategy import target_weights

PAPER = True  # Do not change without a deliberate decision to trade real money.


def plan_orders(targets: dict[str, float],
                holdings: dict[str, float],
                equity: float,
                threshold: float = config.REBALANCE_THRESHOLD) -> list[dict]:
    """Work out which trades bring the account to its target weights.

    `holdings` maps symbol -> current market value in dollars. Returns a list
    of {"symbol", "side", "amount"} with sells listed before buys. A position
    whose target is zero is always closed fully ("amount" = "all").
    """
    orders: list[dict] = []
    if equity <= 0:
        return orders
    for sym in sorted(set(targets) | set(holdings)):
        target_w = targets.get(sym, 0.0)
        held = holdings.get(sym, 0.0)
        if target_w == 0.0 and held > 0:
            orders.append({"symbol": sym, "side": "sell", "amount": "all"})
            continue
        gap_value = target_w * equity - held
        if abs(gap_value) / equity > threshold:
            side = "buy" if gap_value > 0 else "sell"
            orders.append({"symbol": sym, "side": side, "amount": round(abs(gap_value), 2)})
    return sorted(orders, key=lambda o: o["side"] != "sell")


def fetch_closes(api_key: str, secret_key: str) -> pd.DataFrame:
    """Daily closes (split/dividend adjusted) for the configured ETFs."""
    from alpaca.data.enums import Adjustment, DataFeed
    from alpaca.data.historical import StockHistoricalDataClient
    from alpaca.data.requests import StockBarsRequest
    from alpaca.data.timeframe import TimeFrame

    client = StockHistoricalDataClient(api_key, secret_key)
    start = datetime.now(timezone.utc) - timedelta(days=int(config.SMA_WINDOW * 1.6) + 30)
    request = StockBarsRequest(
        symbol_or_symbols=config.SYMBOLS,
        timeframe=TimeFrame.Day,
        start=start,
        adjustment=Adjustment.ALL,
        feed=DataFeed.IEX,  # free data feed
    )
    df = client.get_stock_bars(request).df.reset_index()
    df["date"] = pd.to_datetime(df["timestamp"]).dt.tz_convert("America/New_York").dt.date
    closes = df.pivot_table(index="date", columns="symbol", values="close").sort_index()
    # The free feed occasionally skips a day for one ETF; carry the last price
    # forward so a single gap doesn't blank out the 200-day average.
    return closes.reindex(columns=config.SYMBOLS).ffill()


def summary(lines: list[str]) -> None:
    """Print, and also show the text on the GitHub Actions run page."""
    text = "\n".join(lines)
    print(text)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a") as f:
            f.write(text + "\n")


def main() -> int:
    from alpaca.trading.client import TradingClient
    from alpaca.trading.enums import OrderSide, TimeInForce
    from alpaca.trading.requests import MarketOrderRequest

    api_key = os.environ.get("ALPACA_API_KEY")
    secret_key = os.environ.get("ALPACA_SECRET_KEY")
    if not api_key or not secret_key:
        summary(["## Bot run", "Alpaca keys are not set up yet (ALPACA_API_KEY / ALPACA_SECRET_KEY), "
                 "so nothing was done. Add them as repository secrets to switch the bot on."])
        return 0
    dry_run = os.environ.get("DRY_RUN", "").lower() in ("1", "true", "yes")

    trading = TradingClient(api_key, secret_key, paper=PAPER)
    if not trading.get_clock().is_open and not dry_run:
        summary(["## Bot run", "Market is closed today, so nothing was done."])
        return 0

    account = trading.get_account()
    if account.trading_blocked or account.account_blocked:
        summary(["## Bot run", "The Alpaca account is blocked from trading. Nothing was done."])
        return 1
    equity = float(account.equity)

    closes = fetch_closes(api_key, secret_key)
    ny_today = pd.Timestamp.now(tz="America/New_York").date()
    closes = closes[closes.index < ny_today]  # completed days only, like the backtest
    if len(closes) < config.SMA_WINDOW:
        summary(["## Bot run", f"Only {len(closes)} days of prices; need {config.SMA_WINDOW}. Nothing was done."])
        return 1

    targets = target_weights(closes)
    holdings = {p.symbol: float(p.market_value) for p in trading.get_all_positions()}
    orders = plan_orders(targets, holdings, equity)

    lines = [
        f"## Bot run ({'DRY RUN, no orders placed' if dry_run else 'paper account'})",
        f"Account value: ${equity:,.2f}. Prices up to {closes.index[-1]}.",
        "",
        f"Days of price history: {len(closes)}.",
        "",
        f"| ETF | Last close | {config.SMA_WINDOW}-day average | Trend | Target | Holding now |",
        "|---|---|---|---|---|---|",
    ]
    sma = closes.rolling(config.SMA_WINDOW, min_periods=config.SMA_WINDOW).mean().iloc[-1]
    last = closes.iloc[-1]
    for sym in config.SYMBOLS:
        w = targets.get(sym, 0.0)
        lines.append(f"| {sym} | {last[sym]:,.2f} | {sma[sym]:,.2f} | {'up' if w > 0 else 'down'} | "
                     f"{w * 100:.1f}% | ${holdings.get(sym, 0.0):,.2f} |")
    lines.append("")
    if not orders:
        lines.append("No trades needed today.")

    for o in orders:
        desc = f"{o['side'].upper()} {o['symbol']} " + ("(whole position)" if o["amount"] == "all" else f"${o['amount']:,.2f}")
        if dry_run:
            lines.append(f"- Would {desc}")
            continue
        try:
            if o["amount"] == "all":
                trading.close_position(o["symbol"])
            else:
                trading.submit_order(MarketOrderRequest(
                    symbol=o["symbol"],
                    notional=o["amount"],
                    side=OrderSide.BUY if o["side"] == "buy" else OrderSide.SELL,
                    time_in_force=TimeInForce.DAY,
                ))
            lines.append(f"- Placed: {desc}")
        except Exception as exc:  # keep going so one bad order doesn't stop the rest
            lines.append(f"- FAILED: {desc} ({exc})")

    summary(lines)
    return 0 if not any(l.startswith("- FAILED") for l in lines) else 1


if __name__ == "__main__":
    sys.exit(main())
