"""The live bots: each runs once a day against an Alpaca PAPER account.

Run with:  python -m bot.trader etf      (or: crypto, stocks)

What a run does:
1. ETF and stocks bots: check the stock market is open (otherwise does nothing).
   Crypto trades around the clock, so the crypto bot runs every day.
2. Downloads recent daily prices from Alpaca.
3. Applies the trend rule from strategy.py, using only fully completed days.
4. Compares the target with what it holds and places market orders for the
   differences: sells first, then buys.

Each bot only looks at and trades its own symbols and only uses its own
slice of the account (see `budget` in config.py), so the two never interfere.

Needs two environment variables (set as GitHub secrets for the cloud runs):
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

from bot.config import SLEEVES, Sleeve
from bot.strategy import target_weights

PAPER = True  # Do not change without a deliberate decision to trade real money.


def position_key(symbol: str) -> str:
    """Alpaca lists crypto positions without the slash (BTC/USD -> BTCUSD)."""
    return symbol.replace("/", "")


def plan_orders(targets: dict[str, float],
                holdings: dict[str, float],
                equity: float,
                threshold: float) -> list[dict]:
    """Work out which trades bring the bot to its target weights.

    `targets` are fractions of the whole account; `holdings` maps symbol ->
    current market value in dollars (only this bot's symbols). Returns a list
    of {"symbol", "side", "amount"} with sells before buys. A position whose
    target is zero is always closed fully ("amount" = "all").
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


def completed_days(bars: pd.DataFrame, now: datetime) -> pd.DataFrame:
    """Keep only daily bars whose day has fully finished."""
    ts = pd.to_datetime(bars["timestamp"], utc=True)
    return bars[ts + pd.Timedelta(days=1) <= pd.Timestamp(now)]


def fetch_closes(sleeve: Sleeve, api_key: str, secret_key: str) -> pd.DataFrame:
    """Daily closes for the bot's symbols, one column per symbol."""
    from alpaca.data.timeframe import TimeFrame

    days_back = int(sleeve.sma_window * (1.0 if sleeve.crypto else 1.6)) + 40
    start = datetime.now(timezone.utc) - timedelta(days=days_back)
    if sleeve.crypto:
        from alpaca.data.historical import CryptoHistoricalDataClient
        from alpaca.data.requests import CryptoBarsRequest

        client = CryptoHistoricalDataClient(api_key, secret_key)
        bars = client.get_crypto_bars(CryptoBarsRequest(
            symbol_or_symbols=sleeve.symbols, timeframe=TimeFrame.Day, start=start)).df
    else:
        from alpaca.data.enums import Adjustment, DataFeed
        from alpaca.data.historical import StockHistoricalDataClient
        from alpaca.data.requests import StockBarsRequest

        client = StockHistoricalDataClient(api_key, secret_key)
        bars = client.get_stock_bars(StockBarsRequest(
            symbol_or_symbols=sleeve.symbols, timeframe=TimeFrame.Day, start=start,
            adjustment=Adjustment.ALL, feed=DataFeed.IEX)).df  # IEX = free data feed

    bars = completed_days(bars.reset_index(), datetime.now(timezone.utc))
    closes = bars.pivot_table(index="timestamp", columns="symbol", values="close").sort_index()
    # The free feed occasionally skips a day for one symbol; carry the last price
    # forward so a single gap doesn't blank out the moving average.
    return closes.reindex(columns=sleeve.symbols).ffill()


def summary(lines: list[str]) -> None:
    """Print, and also show the text on the GitHub Actions run page."""
    text = "\n".join(lines)
    print(text)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a") as f:
            f.write(text + "\n")


def main(argv: list[str]) -> int:
    from alpaca.trading.client import TradingClient
    from alpaca.trading.enums import OrderSide, TimeInForce
    from alpaca.trading.requests import MarketOrderRequest

    name = argv[0] if argv else "etf"
    if name not in SLEEVES:
        print(f"Unknown bot '{name}'. Choose one of: {', '.join(SLEEVES)}")
        return 2
    sleeve = SLEEVES[name]
    title = f"## {sleeve.name.upper()} bot run"

    api_key = os.environ.get("ALPACA_API_KEY")
    secret_key = os.environ.get("ALPACA_SECRET_KEY")
    if not api_key or not secret_key:
        summary([title, "Alpaca keys are not set up yet (ALPACA_API_KEY / ALPACA_SECRET_KEY), "
                 "so nothing was done. Add them as repository secrets to switch the bot on."])
        return 0
    dry_run = os.environ.get("DRY_RUN", "").lower() in ("1", "true", "yes")

    trading = TradingClient(api_key, secret_key, paper=PAPER)
    if not sleeve.crypto and not trading.get_clock().is_open and not dry_run:
        summary([title, "Stock market is closed today, so nothing was done."])
        return 0

    account = trading.get_account()
    if account.trading_blocked or account.account_blocked:
        summary([title, "The Alpaca account is blocked from trading. Nothing was done."])
        return 1
    equity = float(account.equity)

    closes = fetch_closes(sleeve, api_key, secret_key)
    if len(closes) < sleeve.sma_window:
        summary([title, f"Only {len(closes)} days of prices; need {sleeve.sma_window}. Nothing was done."])
        return 1

    targets = target_weights(closes, sleeve.sma_window, sleeve.budget)
    mine = {position_key(s): s for s in sleeve.symbols}
    holdings = {mine[p.symbol]: float(p.market_value)
                for p in trading.get_all_positions() if p.symbol in mine}
    orders = plan_orders(targets, holdings, equity, sleeve.rebalance_threshold)

    lines = [
        f"{title} ({'DRY RUN, no orders placed' if dry_run else 'paper account'})",
        f"Account value: ${equity:,.2f}. This bot's slice: {sleeve.budget * 100:.0f}% "
        f"(${equity * sleeve.budget:,.2f}). Prices up to {closes.index[-1].date()} "
        f"({len(closes)} days of history).",
    ]
    if sleeve.crypto:
        lines.append(f"Crypto trading status on the account: {getattr(account, 'crypto_status', 'unknown')}.")
    lines += [
        "",
        f"| Symbol | Last close | {sleeve.sma_window}-day average | Trend | Target | Holding now |",
        "|---|---|---|---|---|---|",
    ]
    sma = closes.rolling(sleeve.sma_window, min_periods=sleeve.sma_window).mean().iloc[-1]
    last = closes.iloc[-1]
    for sym in sleeve.symbols:
        w = targets.get(sym, 0.0)
        if pd.isna(sma[sym]):
            lines.append(f"| {sym} | {last[sym]:,.2f} | not enough history yet | waiting | 0.0% of account | "
                         f"${holdings.get(sym, 0.0):,.2f} |")
            continue
        lines.append(f"| {sym} | {last[sym]:,.2f} | {sma[sym]:,.2f} | {'up' if w > 0 else 'down'} | "
                     f"{w * 100:.1f}% of account | ${holdings.get(sym, 0.0):,.2f} |")
    lines.append("")
    if not orders:
        lines.append("No trades needed today.")

    tif = TimeInForce.GTC if sleeve.crypto else TimeInForce.DAY
    for o in orders:
        desc = f"{o['side'].upper()} {o['symbol']} " + ("(whole position)" if o["amount"] == "all" else f"${o['amount']:,.2f}")
        if dry_run:
            lines.append(f"- Would {desc}")
            continue
        try:
            if o["amount"] == "all":
                trading.close_position(position_key(o["symbol"]))
            else:
                side = OrderSide.BUY if o["side"] == "buy" else OrderSide.SELL
                asset = trading.get_asset(position_key(o["symbol"]))
                if not asset.tradable:
                    raise RuntimeError("Alpaca says this symbol is not tradable")
                if asset.fractionable or sleeve.crypto:
                    order = MarketOrderRequest(symbol=o["symbol"], notional=o["amount"],
                                               side=side, time_in_force=tif)
                else:
                    # Some newly listed stocks can't be bought in fractions yet,
                    # so buy whole shares only.
                    shares = int(o["amount"] // float(last[o["symbol"]]))
                    if shares < 1:
                        lines.append(f"- Skipped: {desc} (less than one whole share)")
                        continue
                    order = MarketOrderRequest(symbol=o["symbol"], qty=shares, side=side, time_in_force=tif)
                    desc += f" ({shares} whole shares)"
                trading.submit_order(order)
            lines.append(f"- Placed: {desc}")
        except Exception as exc:  # keep going so one bad order doesn't stop the rest
            lines.append(f"- FAILED: {desc} ({exc})")

    summary(lines)
    return 0 if not any(l.startswith("- FAILED") for l in lines) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
