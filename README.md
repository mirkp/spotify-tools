# Spotify playlist tools

1. **Duplicate remover** (`dedupe.py`): cleans up repeated songs.
2. **Points tracker** (`tracker.py`): scores songs by how you listen, sorts the playlist and
   flags songs you keep skipping.

No installs needed, just Python 3.

## One-time setup: create your Spotify app (~5 min)

1. Go to https://developer.spotify.com/dashboard and log in with your Spotify account.
2. Click **Create app** and fill in:
   - **App name:** anything, e.g. `My Playlist Tools`
   - **App description:** anything, e.g. `Personal playlist cleanup`
   - **Redirect URI:** `http://127.0.0.1:8888/callback`. Type it exactly and click **Add**.
     (It has to be `127.0.0.1`. Spotify no longer accepts `localhost`.)
   - **Which API/SDKs are you planning to use?** Tick **Web API**.
3. Read and accept the terms, then click **Save**.
4. Open the app's **Settings** and copy the **Client ID**. You don't need the client secret.

## Remove duplicates

```bash
python3 dedupe.py
```

The first run asks for your Client ID, then opens your browser so you can log in to Spotify and
click **Agree**. Next it lists your playlists. Pick one by number, and the script shows every
duplicate it found: which copy it keeps and which it would remove. **Nothing is changed yet.**

When the list looks right, run it again with `--apply`. You can pass the playlist link instead of
picking from the list (in Spotify: Share → Copy link to playlist):

```bash
python3 dedupe.py "https://open.spotify.com/playlist/..." --apply
```

It asks you to type `yes`, saves a backup of the playlist to `backups/`, then removes the extra copies.

### What counts as a duplicate
- The exact same track added more than once.
- The same recording from a different release (single vs. album, remaster). It's matched by
  the song's ISRC code, or by the same title and main artist with a similar length.
- Explicit and clean versions of the same song.
- **Not** duplicates: live, acoustic, remix, sped-up, slowed, instrumental, "Taylor's Version"
  and so on.

**Which copy is kept:** the **explicit** version always wins over a clean one, and it keeps its
own spot in the playlist. Otherwise the **earliest** copy is kept. In the preview, explicit
songs are marked `[E]`. If a song had extra copies of the exact same
track, the kept copy is removed and put back in the same spot, so its "date added" resets to today.

## Points tracker

Each time a song from the tracked playlist plays past 30 seconds, it gets **+1**. Skipping it
before 30 seconds gives **−1**. At **−5** the song is flagged and your phone gets an alert, but
**nothing is removed until you say so**.

`tracker.py watch` runs around the clock on a small Google Cloud server (see
[server/SERVER_SETUP.md](server/SERVER_SETUP.md)), so listening on any device counts. Run the
other commands from this folder on your Mac; `remote.sh` runs them on the server:

```bash
bash server/remote.sh scores     # see every song's points
bash server/remote.sh top 20     # just the top 20, compact
bash server/remote.sh review     # flagged songs: remove / keep (reset to 0) / later
bash server/remote.sh sort       # reorder the playlist, highest points first (keeps "date added")
bash server/remote.sh sort --fast  # same order in seconds, but "date added" becomes today
bash server/remote.sh elsewhere  # songs you keep playing outside the playlist (maybe add them?)
bash server/pull.sh              # copy the server's data to server-data/ here
bash server/deploy.sh            # after changing the code: run the tests, update the server
```

**What counts**
- Only songs played *from this playlist* count, including in shuffle. Songs from other
  playlists, albums, search or radio, and Smart Shuffle suggestions, don't.
- That other listening is logged separately in `data/outside.jsonl`, from Spotify's history every
  30 minutes (so plays only). It's **never scored and
  never changes the playlist**. `elsewhere` uses it to point out songs you keep coming back to:
  3+ plays on 2+ days, rarely skipped, gets "maybe add it?".
- Pausing, stopping, or restarting a song isn't a skip. Pressing "previous" to go back to
  an earlier song does count as skipping the one you left.
- The −5 alert goes to your phone through [ntfy](https://ntfy.sh) when the server's `config.json`
  has an `"ntfy_topic"` (see [server/SERVER_SETUP.md](server/SERVER_SETUP.md)).

**How often it asks Spotify.** Every 5 seconds during the first 30 seconds of a playlist song
(the only time a skip can happen), every 15 seconds after that plus once right when the song
should end, every 30 seconds while the playlist is paused (for 10 minutes), and every 3 minutes
otherwise. When the playlist starts, it reads Spotify's history once so songs played before it
noticed still count. That's about 1,500 requests on a day with 2 hours of playlist listening.
Spotify blocks apps that ask too often (in testing, somewhere around 2,000–3,000 requests a day)
for several hours. If that happens, the log says "Spotify is limiting requests… Pausing until HH:MM",
and plays from that time are filled in from history afterwards (skips are lost).

**The data** (in `data/` on the server; `pull.sh` copies it to `server-data/` here)
- `scores.json`: everyone's points, kept up to date while `watch` runs.
- `events.jsonl`: every +1/−1, with when, where and how long you listened.
- `report.json`: the full picture, kept current by the dashboard sync (after new listening, or
  hourly), or rewritten any time with `remote.sh report`. Totals, most played and skipped songs, songs that haven't come up yet,
  and for every song: rank, points, plays, skips, listen time, when it was first heard, last
  played and skipped, length, date added, and whether it's flagged. Plus `played_elsewhere`.
- `outside.jsonl` (listening outside the playlist), `removed.jsonl` (songs removed, in case you
  want one back), `sessions.jsonl` (one line each time `watch` stops) and `rankings/` (one ranking
  per day, for the dashboard).

## Insights and the dashboard

- `python3 analyze.py short|week|month|all`: listening stats from `server-data/`, each range
  compared with the period before it. Prints JSON, made to be read by a Claude skill or your own
  scripts.
- `dashboard_data.py` turns the tracker's data into five small JSON files (listening, songs,
  rankings, genres, played elsewhere) for a dashboard. On the server, `drive_sync.py` runs every
  10 minutes (set up by `server/drive_setup.sh`), rebuilds them and uploads the changed ones to
  existing files in a Google Drive folder. `data/drive_files.json` on the server says which:
  `{"listening": "<Drive file id>", "songs": "...", "rankings": "...", "genres": "...", "elsewhere": "..."}`.
  The dashboard page itself isn't part of this repo; point anything that reads Google Drive at
  those files.
- **Genres:** Spotify no longer gives apps artist genres, so you group artists yourself in
  `genres.json`: `{"Group name": ["Artist", ...]}`. Copy `genres.example.json` to start. Artists
  you don't list show up as "Other". `deploy.sh` copies it to the server.

## Files
- `spotify_client.py`: login and Spotify API calls, shared by everything else.
- `dedupe.py`: the duplicate remover.
- `tracker.py`: the points tracker.
- `analyze.py`, `dashboard_data.py`, `drive_sync.py`: insights and the dashboard (above).
- `server/`: setting up and using the server (`SERVER_SETUP.md`, `install.sh`, `drive_setup.sh`,
  `remote.sh`, `run.sh`, `pull.sh`, `deploy.sh`) and two double-click shortcuts in `desktop/`.
- `tests/`: offline tests, no Spotify login needed. Run them with `python3 -m unittest`.
- `server-data/`: your copy of the server's data, from `pull.sh`.
- `backups/`: the playlist as it was before each `dedupe.py --apply`.
**Your own settings** stay out of the repo (they're in `.gitignore`):
- `config.json` (your Spotify app's Client ID, the tracked playlist, the ntfy topic) and
  `.spotify_token.json` (your Spotify login) are created on first run. **Keep these private**:
  the token file lets the scripts access your Spotify account.
- `server/server.env`: your server's name and zone (copy `server/server.env.example`).
- `genres.json`: your artist groups (copy `genres.example.json`).
