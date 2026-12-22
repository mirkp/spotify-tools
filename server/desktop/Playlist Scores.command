#!/bin/bash
# Double-click to run "tracker.py scores" on the server. Opens in Terminal.
# To put it on your Desktop, make an alias of this file (Option+Cmd-drag) rather than a copy,
# or set PLAYLIST_TOOLS_DIR to the spotify-tools folder.
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
here="$(cd "$(dirname "$(realpath "$0")")/../.." 2>/dev/null && pwd)"
cd "${PLAYLIST_TOOLS_DIR:-$here}" && [ -f server/remote.sh ] \
  || { echo "Can't find the spotify-tools folder (see the note at the top of this file)."; read -r; exit 1; }
clear
echo "Running scores on the server..."
echo
bash server/remote.sh scores 2>&1 | grep -v -e "Pseudo-terminal will not be allocated" -e "^Connection to .* closed"
echo
read -r -p "Press Enter to close." _
