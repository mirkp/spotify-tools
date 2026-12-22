#!/bin/bash
# Run on your Mac: copies the server's data into server-data/ here, for looking at or analysis.
# It only reads from the server; nothing there changes. The report there is kept current by the
# dashboard sync, so this doesn't ask Spotify for anything.
#   bash server/pull.sh
set -euo pipefail
cd "$(dirname "$0")/.."
. server/settings.sh

# One compressed stream is faster and more reliable than copying file by file.
mkdir -p server-data
gcloud compute ssh "$PLAYLIST_SERVER" --zone="$PLAYLIST_ZONE" --command "tar czf - -C ~/spotify-tools/data ." \
  -- -q "${SSH_OPTS[@]}" \
  | tar xzf - -C server-data
echo "Copied to server-data/ (report from $(python3 -c "import json; print(json.load(open('server-data/report.json'))['generated_at'])"))."

# A local copy of the dashboard's files (the server keeps the online dashboard current by itself).
python3 dashboard_data.py >/dev/null
