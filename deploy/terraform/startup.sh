#!/usr/bin/env bash
# GCP startup script -- runs as root on every boot, not just the first.
#
# Written to be idempotent: a reboot re-runs it, and it must not clobber the
# event log or re-clone over a working checkout. The log is the whole point of
# the machine; it is the one thing here that cannot be recreated.
set -euo pipefail

DIR=/opt/algo
MD="http://metadata.google.internal/computeMetadata/v1/instance/attributes"
hdr=(-H "Metadata-Flavor: Google")

KEY="$(curl -fsS "${hdr[@]}" "$MD/parlay_api_key")"
REPO="$(curl -fsS "${hdr[@]}" "$MD/repo_url")"

if ! command -v git >/dev/null; then
  apt-get update -qq
  apt-get install -y -qq python3 python3-venv git
fi

if [[ -d "$DIR/.git" ]]; then
  git -C "$DIR" pull --ff-only || true
else
  git clone --depth 1 "$REPO" "$DIR"
fi

if [[ ! -x "$DIR/.venv/bin/python" ]]; then
  python3 -m venv "$DIR/.venv"
fi
# Only what the streamer imports. No Playwright, no browser stack -- this box
# never opens a browser, and a smaller surface is less to patch.
"$DIR/.venv/bin/pip" install -q --upgrade pip
"$DIR/.venv/bin/pip" install -q websockets curl_cffi

# Rewritten each boot so a rotated key takes effect, but 0600 and outside the
# git checkout's tracked files.
umask 077
printf '{\n  "parlay_api_key": "%s"\n}\n' "$KEY" > "$DIR/config.local.json"
chmod 600 "$DIR/config.local.json"

cat > /etc/systemd/system/algo-stream.service <<'UNIT'
[Unit]
Description=ParlayAPI headless event collector
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=/opt/algo
Environment=PYTHONUNBUFFERED=1
ExecStart=/opt/algo/.venv/bin/python -m run.stream --status-every 900
# Always restart: a collector that stays down after a transient fault loses
# history that cannot be bought back at any price.
Restart=always
RestartSec=15
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable algo-stream
systemctl restart algo-stream
