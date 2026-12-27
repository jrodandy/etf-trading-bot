"""Build a dashboard page showing how both bots are doing.

Run with:  python -m bot.dashboard  [output_file]

Writes a Markdown page (default: dashboard.md) with:
- account value, cash and change over the last day, week and month
- a chart of the account value
- what each bot holds right now, with profit/loss
- each symbol's price vs its moving average (the bots' signal)
- the most recent orders

The cloud workflow refreshes it every couple of hours and publishes it to the
`dashboard` branch, where GitHub shows it as a page. It never contains keys.
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pandas as pd

from bot.config import SLEEVES
from bot.trader import fetch_closes, position_key

TORONTO = ZoneInfo("America/Toronto")


# Links shown in the bar at the top of the page.
ALPACA_URL = "https://app.alpaca.markets/paper/dashboard/overview"
DASHBOARD_URL = "https://github.com/jrodandy/etf-trading-bot/tree/dashboard"


def pct(x: float) -> str:
    return f"{'+' if x >= 0 else ''}{x * 100:.2f}%"


def money(x: float) -> str:
    return f"{'-' if x < 0 else ''}${abs(x):,.2f}"


def change_since(history: pd.Series, days: int) -> str:
    """Percent change of the account over the last `days` days."""
    if history.empty:
        return "n/a"
    cutoff = history.index[-1] - pd.Timedelta(days=days)
    past = history[history.index <= cutoff]
    base = past.iloc[-1] if not past.empty else history.iloc[0]
    return pct(history.iloc[-1] / base - 1) if base else "n/a"


def equity_chart(history: pd.Series) -> list[str]:
    """A Mermaid line chart, which GitHub draws as a picture."""
    if len(history) < 2:
        return ["_The chart appears once there are two days of history._"]
    labels = ", ".join(f'"{d:%b %d}"' for d in history.index)
    values = ", ".join(f"{v:.0f}" for v in history.values)
    lo, hi = history.min(), history.max()
    pad = max((hi - lo) * 0.1, hi * 0.005)
    return [
        "```mermaid",
        "xychart-beta",
        '    title "Account value (USD)"',
        f"    x-axis [{labels}]",
        f'    y-axis "USD" {lo - pad:.0f} --> {hi + pad:.0f}',
        f"    line [{values}]",
        "```",
    ]


def build(trading, api_key: str, secret_key: str, now: datetime) -> str:
    from alpaca.trading.enums import QueryOrderStatus
    from alpaca.trading.requests import GetOrdersRequest, GetPortfolioHistoryRequest

    account = trading.get_account()
    equity, cash = float(account.equity), float(account.cash)

    hist = trading.get_portfolio_history(GetPortfolioHistoryRequest(period="3M", timeframe="1D"))
    history = pd.Series(
        [e for e in hist.equity],
        index=[datetime.fromtimestamp(t, tz=timezone.utc).astimezone(TORONTO).date() for t in hist.timestamp],
        dtype="float64",
    ).dropna()
    history = history[history > 0]
    history.index = pd.to_datetime(history.index)
    # Add today's live value as the latest point.
    history.loc[pd.Timestamp(now.astimezone(TORONTO).date())] = equity
    history = history[~history.index.duplicated(keep="last")].sort_index()

    positions = {p.symbol: p for p in trading.get_all_positions()}
    orders = trading.get_orders(GetOrdersRequest(status=QueryOrderStatus.ALL, limit=15))

    lines = [
        "# Trading bots: live dashboard",
        "",
        f"**[📊 Dashboard]({DASHBOARD_URL})** &nbsp;|&nbsp; "
        f"**[🦙 Open my Alpaca paper account ↗]({ALPACA_URL})**",
        "",
        "---",
        "",
        f"_Updated {now.astimezone(TORONTO):%a %b %d, %Y at %I:%M %p} Toronto time. "
        "Refreshes every 2 hours and after each bot run. Paper account (fake money)._",
        "",
        "| Account value | Cash | Last day | Last 7 days | Last 30 days |",
        "|---|---|---|---|---|",
        f"| **{money(equity)}** | {money(cash)} | {change_since(history, 1)} | "
        f"{change_since(history, 7)} | {change_since(history, 30)} |",
        "",
        *equity_chart(history),
        "",
    ]

    for sleeve in SLEEVES.values():
        closes = fetch_closes(sleeve, api_key, secret_key)
        sma = closes.rolling(sleeve.sma_window, min_periods=sleeve.sma_window).mean().iloc[-1]
        last = closes.iloc[-1]
        held_total = 0.0
        rows = []
        for sym in sleeve.symbols:
            p = positions.get(position_key(sym))
            value = float(p.market_value) if p else 0.0
            pl = float(p.unrealized_pl) if p else 0.0
            held_total += value
            trend = "up" if pd.notna(sma[sym]) and last[sym] > sma[sym] else "down"
            gap = (last[sym] / sma[sym] - 1) if pd.notna(sma[sym]) and sma[sym] else float("nan")
            if pd.isna(sma[sym]):
                days = int(closes[sym].notna().sum())
                rows.append(f"| {sym} | {last[sym]:,.2f} | {days} of {sleeve.sma_window} days so far | – | "
                            f"⏳ waiting | {money(value)} | {money(pl) if p else '–'} |")
                continue
            rows.append(f"| {sym} | {last[sym]:,.2f} | {sma[sym]:,.2f} | {pct(gap)} | "
                        f"{'🟢 up' if trend == 'up' else '🔴 down'} | {money(value)} | {money(pl) if p else '–'} |")
        budget = equity * sleeve.budget
        lines += [
            f"## {sleeve.name.upper()} bot ({sleeve.budget * 100:.0f}% of the account, about {money(budget)})",
            "",
            f"Invested: {money(held_total)}. In cash: {money(max(budget - held_total, 0))}.",
            "",
            f"| Symbol | Price | {sleeve.sma_window}-day average | Price vs average | Trend | Holding | Profit/loss |",
            "|---|---|---|---|---|---|---|",
            *rows,
            "",
        ]

    lines += ["## Recent orders", ""]
    if not orders:
        lines.append("_No orders yet. The bots buy when a price climbs above its average._")
    else:
        lines += ["| When (Toronto) | Symbol | Side | Amount | Filled at | Status |", "|---|---|---|---|---|---|"]
        for o in orders:
            when = (o.submitted_at or o.created_at).astimezone(TORONTO)
            amount = money(float(o.notional)) if o.notional else f"{float(o.qty or 0):g} units"
            filled = f"{float(o.filled_avg_price):,.2f}" if o.filled_avg_price else "–"
            status = str(o.status.value if hasattr(o.status, "value") else o.status)
            side = str(o.side.value if hasattr(o.side, "value") else o.side)
            lines.append(f"| {when:%b %d %I:%M %p} | {o.symbol} | {side} | {amount} | {filled} | {status} |")

    lines += ["", "---", "_This is a learning project, not financial advice. Past results don't predict future results._"]
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    from alpaca.trading.client import TradingClient

    out = argv[0] if argv else "dashboard.md"
    api_key, secret_key = os.environ.get("ALPACA_API_KEY"), os.environ.get("ALPACA_SECRET_KEY")
    if not api_key or not secret_key:
        print("Missing ALPACA_API_KEY / ALPACA_SECRET_KEY.")
        return 1
    trading = TradingClient(api_key, secret_key, paper=True)
    page = build(trading, api_key, secret_key, datetime.now(timezone.utc))
    with open(out, "w") as f:
        f.write(page)
    print(page)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
