# Shared by the scripts that run on your Mac: loads server/server.env and checks gcloud.
# Sourced, not run directly.
SERVER_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ -f "$SERVER_DIR/server.env" ]; then
  # shellcheck source=/dev/null
  . "$SERVER_DIR/server.env"
fi
: "${PLAYLIST_SERVER:?not set. Copy server/server.env.example to server/server.env and fill it in.}"
: "${PLAYLIST_ZONE:?not set. Copy server/server.env.example to server/server.env and fill it in.}"
command -v gcloud >/dev/null || { echo "gcloud isn't installed yet. See server/SERVER_SETUP.md."; exit 1; }
SSH_OPTS=(-o ConnectTimeout=15 -o ServerAliveInterval=10 -o ServerAliveCountMax=3)
