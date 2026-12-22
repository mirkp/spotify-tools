#!/bin/bash
# Run on the server, from ~/spotify-tools:  bash server/install.sh <timezone>  (see SERVER_SETUP.md)
# Sets up tracker.py watch as a background service that starts on boot and restarts if it crashes.
set -euo pipefail
cd "$(dirname "$0")/.."
DIR="$PWD"
TZ_NAME="${1:?Give your timezone, e.g.  bash server/install.sh America/Chicago}"

python3 -c 'import sys; assert sys.version_info >= (3, 9), sys.version' \
  || { echo "Needs Python 3.9 or newer."; exit 1; }
[ -f .spotify_token.json ] || { echo "No .spotify_token.json here. Copy it over first (SERVER_SETUP.md, 'Rebuilding')."; exit 1; }

echo "Setting the server clock to $TZ_NAME so report times match yours..."
sudo timedatectl set-timezone "$TZ_NAME"

sudo tee /etc/systemd/system/playlist-tracker.service >/dev/null <<UNIT
[Unit]
Description=Spotify playlist tracker (tracker.py watch)
After=network-online.target
Wants=network-online.target

[Service]
User=$USER
WorkingDirectory=$DIR
ExecStart=/usr/bin/python3 -u $DIR/tracker.py watch
Restart=always
RestartSec=60
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
UNIT

sudo systemctl daemon-reload
sudo systemctl enable --now playlist-tracker
sleep 3
echo
sudo systemctl --no-pager --lines=8 status playlist-tracker || true
echo
echo "Done. It's running and will start again by itself after a reboot."
echo "  Live log:     sudo journalctl -u playlist-tracker -f      (Ctrl+C to stop watching the log)"
echo "  Stop / start: sudo systemctl stop playlist-tracker   /   sudo systemctl start playlist-tracker"
