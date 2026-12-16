#!/usr/bin/env bash
# Runs outside market hours: fetch the newest code; if it changed, reinstall and restart.
set -euo pipefail
DIR=/opt/daytrader
cd "$DIR"
git fetch -q origin main
if [ "$(git rev-parse HEAD)" != "$(git rev-parse origin/main)" ]; then
  git reset -q --hard origin/main
  .venv/bin/pip install -q -r requirements.txt
  cp server/*.service server/*.timer /etc/systemd/system/
  systemctl daemon-reload
  systemctl restart daytrader.service
  echo "Updated to $(git rev-parse --short HEAD) and restarted."
else
  echo "Already up to date."
fi
