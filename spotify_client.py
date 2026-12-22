"""Minimal Spotify Web API client with PKCE login. Standard library only.

Shared by dedupe.py now and by the play/skip tracker later.
Uses the post-February-2026 endpoints (/playlists/{id}/items).
"""

import base64
import hashlib
import http.server
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "config.json")
TOKEN_PATH = os.path.join(HERE, ".spotify_token.json")

REDIRECT_URI = "http://127.0.0.1:8888/callback"
API = "https://api.spotify.com/v1"
ACCOUNTS = "https://accounts.spotify.com"

# Ask for everything the later features need too, so you only log in once.
SCOPES = " ".join([
    "playlist-read-private",
    "playlist-read-collaborative",
    "playlist-modify-private",
    "playlist-modify-public",
    "user-read-currently-playing",
    "user-read-playback-state",
    "user-read-recently-played",
])


class SpotifyError(Exception):
    pass


class RateLimited(SpotifyError):
    """Spotify said "too many requests" and asked for a long wait. Raised instead of sleeping for hours."""

    def __init__(self, wait_s):
        super().__init__(f"Spotify is limiting requests; it asked to wait {wait_s // 60} min")
        self.wait_s = wait_s


MAX_RETRY_WAIT_S = 60  # a short "too many requests" wait is slept through; a longer one raises RateLimited


def _load_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def _save_json(path, data):
    with open(path, "w") as f:
        json.dump(data, f, indent=2)
    os.chmod(path, 0o600)


def get_client_id():
    cfg = _load_json(CONFIG_PATH) or {}
    if cfg.get("client_id"):
        return cfg["client_id"]
    print("First run: paste the Client ID from your app in the Spotify Developer Dashboard.")
    client_id = input("Client ID: ").strip()
    if len(client_id) != 32:
        raise SystemExit("That doesn't look like a Client ID (it should be 32 characters).")
    cfg["client_id"] = client_id
    _save_json(CONFIG_PATH, cfg)
    return client_id


def _post_form(url, data):
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as e:
        raise SpotifyError(f"Token request failed ({e.code}): {e.read().decode(errors='replace')}")


def _browser_login(client_id):
    """Authorization Code + PKCE: opens the browser and catches the redirect locally."""
    if not sys.stdin.isatty():
        # Running as a background service (e.g. on the server): there's no browser to log in with.
        raise SystemExit("Spotify login needed, but this is running unattended. Log in on your laptop "
                         "(run any tracker.py command there), then copy .spotify_token.json to the server.")
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    auth_url = f"{ACCOUNTS}/authorize?" + urllib.parse.urlencode({
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": REDIRECT_URI,
        "code_challenge_method": "S256",
        "code_challenge": challenge,
        "scope": SCOPES,
        "state": state,
    })

    result = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            result.update({k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()})
            ok = "code" in result and result.get("state") == state
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            msg = "Logged in. You can close this tab." if ok else "Login failed. Check the terminal."
            self.wfile.write(f"<h2>{msg}</h2>".encode())

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 8888), Handler)
    print("Opening your browser to log in to Spotify...")
    print(f"If it doesn't open, visit:\n{auth_url}\n")
    webbrowser.open(auth_url)
    while "code" not in result and "error" not in result:
        server.handle_request()
    server.server_close()

    if "error" in result:
        raise SpotifyError(f"Login was cancelled or refused: {result['error']}")
    if result.get("state") != state:
        raise SpotifyError("Login response didn't match (state mismatch). Try again.")

    return _post_form(f"{ACCOUNTS}/api/token", {
        "grant_type": "authorization_code",
        "code": result["code"],
        "redirect_uri": REDIRECT_URI,
        "client_id": client_id,
        "code_verifier": verifier,
    })


class Spotify:
    def __init__(self):
        self.client_id = get_client_id()
        self.token = _load_json(TOKEN_PATH)
        if not self.token:
            self._store(_browser_login(self.client_id))

    def _store(self, tok):
        # Refresh responses may omit refresh_token; keep the old one then.
        if self.token and "refresh_token" not in tok:
            tok["refresh_token"] = self.token["refresh_token"]
        tok["expires_at"] = time.time() + tok["expires_in"] - 60
        self.token = tok
        _save_json(TOKEN_PATH, tok)

    def _access_token(self):
        if time.time() >= self.token["expires_at"]:
            try:
                self._store(_post_form(f"{ACCOUNTS}/api/token", {
                    "grant_type": "refresh_token",
                    "refresh_token": self.token["refresh_token"],
                    "client_id": self.client_id,
                }))
            except SpotifyError:
                # Refresh token expired or revoked: log in again.
                self.token = None
                self._store(_browser_login(self.client_id))
        return self.token["access_token"]

    def request(self, method, path, params=None, body=None):
        url = path if path.startswith("http") else API + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = json.dumps(body).encode() if body is not None else None
        for _ in range(5):
            req = urllib.request.Request(url, data=data, method=method, headers={
                "Authorization": f"Bearer {self._access_token()}",
                "Content-Type": "application/json",
            })
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    raw = resp.read()
                    return json.loads(raw) if raw else None
            except urllib.error.HTTPError as e:
                if e.code in (429, 401):
                    e.close()  # retried below; the error response itself isn't needed
                if e.code == 429:
                    wait = int(e.headers.get("Retry-After", "2")) + 1
                    if wait > MAX_RETRY_WAIT_S:
                        raise RateLimited(wait)
                    time.sleep(wait)
                    continue
                if e.code == 401:
                    self.token["expires_at"] = 0  # force a refresh, then retry
                    continue
                raise SpotifyError(f"{method} {path} failed ({e.code}): {e.read().decode(errors='replace')}")
        raise SpotifyError(f"{method} {path} kept failing; giving up.")

    # --- convenience wrappers -------------------------------------------

    def me(self):
        return self.request("GET", "/me")

    def my_playlists(self):
        out, url = [], "/me/playlists"
        params = {"limit": 50}
        while url:
            page = self.request("GET", url, params)
            out.extend(p for p in page["items"] if p)
            url, params = page.get("next"), None
        return out

    def playlist(self, playlist_id):
        return self.request("GET", f"/playlists/{playlist_id}", {"fields": "id,name,owner(id,display_name),snapshot_id"})

    def playlist_items(self, playlist_id):
        """Every entry in the playlist, in order. Each entry is the raw playlist-item object."""
        out, url = [], f"/playlists/{playlist_id}/items"
        params = {"limit": 50, "additional_types": "track,episode"}
        while url:
            page = self.request("GET", url, params)
            out.extend(page["items"])
            url, params = page.get("next"), None
        return out

    def remove_uris(self, playlist_id, uris):
        for i in range(0, len(uris), 100):
            chunk = uris[i:i + 100]
            self.request("DELETE", f"/playlists/{playlist_id}/items",
                         body={"items": [{"uri": u} for u in chunk]})

    def add_uris(self, playlist_id, uris, position=None):
        for i in range(0, len(uris), 100):
            body = {"uris": uris[i:i + 100]}
            if position is not None:
                body["position"] = position + i
            self.request("POST", f"/playlists/{playlist_id}/items", body=body)
