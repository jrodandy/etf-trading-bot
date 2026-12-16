#!/usr/bin/env bash
# One-time setup (and safe to re-run) for the trading-bot server.
# Paste into the DigitalOcean Droplet Console:
#   curl -fsSL https://raw.githubusercontent.com/jrodandy/etf-trading-bot/main/server/setup.sh | bash
set -euo pipefail
REPO=https://github.com/jrodandy/etf-trading-bot.git
DIR=/opt/daytrader
export DEBIAN_FRONTEND=noninteractive

echo "==> Installing system packages (1-2 minutes)..."
apt-get update -qq
apt-get install -y -qq git python3-venv >/dev/null

echo "==> Getting the bot code..."
if [ -d "$DIR/.git" ]; then
  git -C "$DIR" fetch -q origin main && git -C "$DIR" reset -q --hard origin/main
else
  rm -rf "$DIR"
  git clone -q "$REPO" "$DIR"
fi

echo "==> Installing Python libraries (2-3 minutes)..."
[ -d "$DIR/.venv" ] || python3 -m venv "$DIR/.venv"
"$DIR/.venv/bin/pip" install -q --upgrade pip
"$DIR/.venv/bin/pip" install -q -r "$DIR/requirements.txt"

if [ ! -s /etc/daytrader.env ] || [ "${RESET_KEYS:-}" = "1" ]; then
  echo
  echo "==> Alpaca PAPER keys (from the Paper Trading dashboard)."
  read -rp  "Paste the API Key ID, then press Enter: " K </dev/tty
  read -rsp "Paste the Secret Key, then press Enter (it stays hidden): " S </dev/tty; echo
  umask 077
  printf 'ALPACA_API_KEY=%s\nALPACA_SECRET_KEY=%s\n' "$K" "$S" > /etc/daytrader.env
fi

echo "==> Checking the keys with Alpaca..."
set -a; . /etc/daytrader.env; set +a
if ! "$DIR/.venv/bin/python" - <<'PY'
import os
from alpaca.trading.client import TradingClient
a = TradingClient(os.environ["ALPACA_API_KEY"], os.environ["ALPACA_SECRET_KEY"], paper=True).get_account()
print(f"    Connected to the paper account. Value: ${float(a.equity):,.2f}")
PY
then
  echo "!! Alpaca rejected those keys. Re-run with:  RESET_KEYS=1 bash $DIR/server/setup.sh"
  exit 1
fi

echo "==> Starting the bots..."
timedatectl set-timezone America/Toronto || true
cp "$DIR"/server/*.service "$DIR"/server/*.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now daytrader.service dailybots.timer autoupdate.timer >/dev/null 2>&1
systemctl restart daytrader.service

# Close the remote password login that was opened for the old setup method.
if [ -f /etc/ssh/sshd_config.d/00-bot.conf ]; then
  rm -f /etc/ssh/sshd_config.d/00-bot.conf
  systemctl restart ssh || true
fi

sleep 5
echo
echo "Day trader: $(systemctl is-active daytrader)"
systemctl list-timers dailybots.timer autoupdate.timer --no-pager | head -4
echo
echo "ALL SET. You can close this window; the bots keep running."
