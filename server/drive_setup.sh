#!/bin/bash
# Run once on the server: uploads the dashboard's data to Google Drive every 10 minutes.
#   bash ~/spotify-tools/server/drive_setup.sh
# Needs data/drive_files.json (which Drive file each dashboard file replaces).
set -euo pipefail
DIR="$HOME/spotify-tools"
sudo tee /etc/systemd/system/dashboard-sync.service >/dev/null <<UNIT
[Unit]
Description=Upload the music dashboard's data to Google Drive
After=network-online.target

[Service]
Type=oneshot
User=$USER
WorkingDirectory=$DIR
ExecStart=/usr/bin/python3 $DIR/drive_sync.py
UNIT
sudo tee /etc/systemd/system/dashboard-sync.timer >/dev/null <<UNIT
[Unit]
Description=Upload the music dashboard's data every 10 minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=10min

[Install]
WantedBy=timers.target
UNIT
sudo systemctl daemon-reload
sudo systemctl enable --now dashboard-sync.timer
systemctl list-timers dashboard-sync.timer --no-pager
