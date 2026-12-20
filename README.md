# Trading bots (paper trading)

Four small bots that share one **Alpaca paper account** (fake money):

| Bot | Trades | Share of the account | Runs |
|---|---|---|---|
| ETF bot | Seven US ETFs | 50% | Weekdays |
| Crypto bot | Bitcoin and Ethereum | 20% | Every day |
| Stocks bot | Anthropic (ANT) and SpaceX (SPCX) | 15% | Weekdays |
| Day trader | The 5 hottest of 25 fast stocks each morning, from the open, out by 3:55 | 15% | All day, on a small cloud server |

Each bot only touches its own symbols and its own share of the money, so
they never interfere. Both run by themselves on GitHub's servers. No
computer of yours needs to be on.

> **This is not financial advice.** The bot is a learning project. Past
> backtest results don't predict future results, and it is wired to paper
> trading only. Using real money would need a deliberate code change.

## The ETF bot's rule

Every weekday, for each of seven ETFs:

| ETF | What it holds |
|---|---|
| SPY | S&P 500 (large US companies) |
| QQQ | Nasdaq-100 (large US tech-heavy companies) |
| IWM | Small US companies |
| EFA | Developed markets outside North America |
| TLT | Long-term US government bonds |
| GLD | Gold |
| VT | The whole world stock market (closest US-listed match to Canada's XEQT, which Alpaca can't trade) |

* If the ETF's price is **above its 200-day average**, it's in an uptrend
  and gets 1/7 of the ETF bot's money.
* If not, that 1/6 sits in **cash**.
* Small differences (under 2% of the account) are ignored to avoid
  pointless trades.

The idea is to ride long trends and step aside during long slides (like
2008 or 2022). The cost is that it can lag in choppy markets.

## The crypto bot's rule

Same idea, tuned for crypto: every day, Bitcoin and Ethereum each get half
of the crypto bot's money **if their price is above its 50-day average**.
Otherwise that half sits in cash. Crypto trends turn faster than stock
trends, so it uses a shorter average.

Crypto is far more volatile than ETFs. Even with the trend rule, drops of
30% or more in the crypto bot's share are normal.

## The stocks bot's rule

Anthropic and SpaceX each get half of the stocks bot's money when their
price is above its **50-day average**. Both are newly listed, so a stock is
skipped until it has 50 days of trading history (Anthropic listed on Nov
19, 2026, so it qualifies around early February 2027). Single companies
can move far more than funds, which is why this bot gets the smallest share.

## The day trader's rule

An **opening-range breakout on the morning's "stocks in play"**, a
well-studied day-trading approach. It watches 25 fast-moving, heavily traded
US stocks (see `ACTIVE_UNIVERSE` in `bot/orb.py`). Each trading day:

* At 9:35 a.m. New York time it reads every stock's **opening 5-minute
  candle** and picks up to **4 stocks in play**: the ones trading the most
  volume compared with their usual opening volume. That's where the action is.
* For each of those: green candle → **buy**. Red candle → **sell short**.
* The stop-loss sits at the other end of the opening candle. The profit
  target is 10× that distance, so most winners ride until the close. Alpaca
  holds both as a bracket order.
* **Daily goal:** once the day's profit reaches **+$100** or the loss reaches
  **−$100**, it closes everything and stops until tomorrow. Change
  `daily_goal_usd` / `daily_max_loss_usd` in `bot/orb.py`, or use
  `daily_goal_pct` / `daily_max_loss_pct` for a percent of its money.
  (Backtests: a +$25 goal hit 68% of days but lost money overall, because it
  cut off the big winning days. +$100/−$100 did best on unseen data.)
* Everything still open is closed at 3:55 p.m. Never held overnight.
* Each trade risks about 1% of the day trader's money.

Backtest (last 2 years, with costs): **+60%** on the day trader's money,
worst drop −17%. On the last 8 months, kept aside as an unseen check:
**+12.7%**. Caveats: the 25 stocks were picked from today's popular names,
which flatters the past, and real fills on fast stocks can be worse than a
backtest assumes. Trading every stock every day (more trades) did worse, and
an earlier candle-pattern version lost money.

It runs on a small cloud server because it has to watch the market all
day. The server also runs the daily ETF, stocks and crypto bots at 10:24 a.m.
Toronto time, and pulls the newest code from this repo by itself at 8:00 a.m.,
8:45 a.m. and 5:00 p.m.

**Server setup (one time):** open the droplet's **Access → Launch Droplet
Console** and paste:

```
curl -fsSL https://raw.githubusercontent.com/jrodandy/etf-trading-bot/main/server/setup.sh | bash
```

It asks for the Alpaca paper keys once and starts everything. Useful
commands in the console: `journalctl -u daytrader -n 50` (what the day
trader did), `journalctl -u dailybots -n 50` (daily bots),
`systemctl stop daytrader` (switch the day trader off).

The setup downloads the code from this repo without a password, which works
while the repo is public. If you make it private, tell Claude so the server
can be given read access.

## How it runs

| Workflow | When | What it does |
|---|---|---|
| **Tests and backtest** | Every code change, or by hand | Checks the code, replays both rules on historical prices, and posts a report on the run page |
| **Daily paper trade (ETFs)** | Weekdays, 10:30 a.m. Toronto time (11:30 in summer) | Runs the ETF bot and the stocks bot: reads prices from Alpaca, works out the targets, and places the paper orders |
| **Daily paper trade (crypto)** | Every day, same time | Same, for Bitcoin and Ethereum |
| **Update dashboard** | Every 2 hours and after each bot run | Rebuilds the live dashboard page |

**Live dashboard:** open the [`dashboard` branch](../../tree/dashboard) for the account value chart, holdings, signals and recent orders. It refreshes every 2 hours and after each bot run.

For details of a single run, open the repo's **Actions** tab and click a run. The
summary shows the trend of each ETF, the targets and any orders placed.

## Switching it on (one-time setup)

1. Sign up at [alpaca.markets](https://alpaca.markets) and open the
   **Paper Trading** dashboard (no money or ID needed for paper).
2. Generate an API key there. Copy the **Key** and the **Secret**.
3. In this GitHub repo, go to **Settings → Secrets and variables → Actions →
   New repository secret** and add two secrets:
   `ALPACA_API_KEY` and `ALPACA_SECRET_KEY`.
4. Go to **Actions → Daily paper trade (ETFs or crypto) → Run workflow**. Leave "dry run"
   ticked to see what it would do without trading.

Until the keys are added, the daily run just notes that it isn't set up.

Note: GitHub pauses scheduled workflows in repos with no activity for 60
days. If that happens, the Actions tab shows a button to turn it back on.

## Changing the settings

Everything adjustable (symbols, average length, each bot's share of the
account, threshold, trading costs) is in [`bot/config.py`](bot/config.py).

## Files

* `bot/config.py` – all settings for both bots
* `bot/strategy.py` – the trend rule
* `bot/backtest.py` – the historical replay (`python -m bot.backtest etf` or `crypto`)
* `bot/trader.py` – the live paper trader (`python -m bot.trader etf` or `crypto`)
* `bot/dashboard.py` – builds the live dashboard page
* `bot/orb.py` – the day trader's opening-range-breakout rule
* `bot/daylive.py` – the live day trader that runs on the server
* `bot/orb_backtest.py` – its backtest
* `bot/daytrade*.py` – the earlier candle-pattern version (kept for reference)
* `tests/` – automatic checks
