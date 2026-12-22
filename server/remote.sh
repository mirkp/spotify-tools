#!/bin/bash
# Run on your Mac: runs a tracker.py command on the server and shows the output here.
#   bash server/remote.sh review     (or scores, top 20, sort, sort --fast, report, elsewhere)
set -euo pipefail
. "$(dirname "$0")/settings.sh"

if [ $# -eq 0 ]; then
  echo "Usage: bash server/remote.sh <scores|top [n]|review|sort|sort --fast|report|elsewhere>"
  exit 1
fi
# -t gives a real terminal, so commands that ask questions (review, sort --fast) work.
gcloud compute ssh "$PLAYLIST_SERVER" --zone="$PLAYLIST_ZONE" \
  --command "cd ~/spotify-tools && python3 tracker.py $*" -- -t -q "${SSH_OPTS[@]}"
