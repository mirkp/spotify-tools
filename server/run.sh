#!/bin/bash
# Run on your Mac: runs any shell command on the server, in ~/spotify-tools (created if needed).
#   bash server/run.sh "sudo journalctl -u playlist-tracker -n 50 --no-pager"
set -euo pipefail
. "$(dirname "$0")/settings.sh"
[ $# -gt 0 ] || { echo 'Usage: bash server/run.sh "<command>"'; exit 1; }
gcloud compute ssh "$PLAYLIST_SERVER" --zone="$PLAYLIST_ZONE" --command "mkdir -p ~/spotify-tools && cd ~/spotify-tools && $*" -- -q "${SSH_OPTS[@]}"
