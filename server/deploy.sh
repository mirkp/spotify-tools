#!/bin/bash
# Run on your Mac after changing the code: runs the tests, copies the code (and genres.json, if
# you have one) to the server, and restarts the tracker. Scores and login there aren't touched.
#   bash server/deploy.sh
set -euo pipefail
cd "$(dirname "$0")/.."
. server/settings.sh

echo "Running tests..."
python3 -m unittest -q 2>&1 | grep -E "^(OK|FAILED)" || true
python3 -m unittest -q >/dev/null 2>&1 || { echo "Tests failed; not deploying."; exit 1; }

echo "Copying code to the server..."
files=(./*.py server/*.sh)
[ -f genres.json ] && files+=(genres.json)
gcloud compute scp --zone="$PLAYLIST_ZONE" --quiet "${files[@]}" "$PLAYLIST_SERVER:~/spotify-tools/" >/dev/null
gcloud compute ssh "$PLAYLIST_SERVER" --zone="$PLAYLIST_ZONE" --command \
  "mv ~/spotify-tools/*.sh ~/spotify-tools/server/ && sudo systemctl restart playlist-tracker && sleep 3 && systemctl is-active playlist-tracker && sudo journalctl -u playlist-tracker -n 3 --no-pager" \
  -- -q "${SSH_OPTS[@]}"
