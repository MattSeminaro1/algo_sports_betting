#!/usr/bin/env bash
# Stand up the headless ParlayAPI collector on a Linux VM.
#
#   curl -fsSL <this file> | bash -s -- <PARLAY_API_KEY>
# or, on a checkout:
#   sudo bash deploy/stream_vm.sh <PARLAY_API_KEY>
#
# Target: GCP e2-micro (always-free in us-west1/us-central1/us-east1), AWS
# t3.micro, or any 1GB box. This collector needs a websocket and a disk -- no
# browser, no DataDome, no residential IP -- which is why it is the one part of
# the system that can live off the laptop.
#
# WHAT IT DOES NOT DO: the PrizePicks scrape. That needs a headed Chrome on a
# residential IP and cannot run here at any instance size.
#
# Disk is the only real constraint. Roughly 10-30MB/day compacted, so a 30GB
# free-tier volume holds years -- but the collector halts writes below 500MB
# free rather than taking the machine down with it.

set -euo pipefail

KEY="${1:-}"
if [[ -z "$KEY" ]]; then
  echo "usage: $0 <PARLAY_API_KEY>" >&2
  exit 2
fi

REPO="${REPO:-https://github.com/MattSeminaro1/algo_sports_betting.git}"
DIR="${DIR:-/opt/algo}"
USER_NAME="${SUDO_USER:-$(whoami)}"

echo "==> packages"
sudo apt-get update -qq
sudo apt-get install -y -qq python3 python3-venv python3-pip git

echo "==> checkout at $DIR"
if [[ -d "$DIR/.git" ]]; then
  sudo git -C "$DIR" pull --ff-only
else
  sudo git clone --depth 1 "$REPO" "$DIR"
fi
sudo chown -R "$USER_NAME:$USER_NAME" "$DIR"

echo "==> venv"
python3 -m venv "$DIR/.venv"
"$DIR/.venv/bin/pip" install -q --upgrade pip
# Only what the streamer imports. Playwright, curl_cffi's browser impersonation
# and the scraping stack are deliberately NOT installed -- this box never opens
# a browser, and a smaller surface is a smaller thing to patch.
"$DIR/.venv/bin/pip" install -q websockets curl_cffi

echo "==> config"
# 0600: the API key is in here.
umask 077
cat > "$DIR/config.local.json" <<JSON
{
  "parlay_api_key": "${KEY}"
}
JSON
chmod 600 "$DIR/config.local.json"

echo "==> systemd unit"
sudo tee /etc/systemd/system/algo-stream.service >/dev/null <<UNIT
[Unit]
Description=ParlayAPI headless event collector
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${USER_NAME}
WorkingDirectory=${DIR}
Environment=PYTHONUNBUFFERED=1
ExecStart=${DIR}/.venv/bin/python -m run.stream --status-every 900
# Always restart: a collector that stays down after a transient network fault
# loses history that cannot be bought back. ParlayWS reconnects on its own, so
# this only fires for a real process death.
Restart=always
RestartSec=15
# Journal only -- no log file to rotate, and journald caps its own size.
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
UNIT

sudo systemctl daemon-reload
sudo systemctl enable --now algo-stream

echo
echo "==> running"
sleep 5
sudo systemctl --no-pager status algo-stream | head -n 12
echo
echo "follow it:      sudo journalctl -u algo-stream -f"
echo "events land in: $DIR/data/events/date=*/venue=parlayapi/events.jsonl"
echo
echo "NOTE: this box streams only. The PrizePicks scrape and account batch"
echo "still need the machine with a headed Chrome and a residential IP."
