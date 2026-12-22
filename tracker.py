"""Score the songs in one playlist by how you actually listen to them.

    python3 tracker.py setup    # pick the playlist to track (once)
    python3 tracker.py watch    # keep running: counts plays (+1) and quick skips (-1)
    python3 tracker.py scores   # see every song's points
    python3 tracker.py top 10   # just the top 10, compact (for widgets)
    python3 tracker.py review   # songs at -5 or lower: you decide remove / keep
    python3 tracker.py sort     # reorder the playlist, highest points first (--fast: rebuild it)
    python3 tracker.py report   # write data/report.json (also written when watch stops)

    python3 tracker.py elsewhere  # songs you play outside the playlist (maybe add them?)

Only plays started from the tracked playlist count. Everything else you listen to (other
playlists, albums, search, Smart Shuffle suggestions) goes to data/outside.jsonl and is never
scored. Nothing is ever removed without you confirming it in `review`.
"""

import argparse
import bisect
import collections
import datetime
import json
import os
import signal
import sys
import time
import urllib.error
import urllib.request

from dedupe import choose_playlist, entry_uri, playlist_id_from, track_of
from spotify_client import CONFIG_PATH, RateLimited, Spotify, SpotifyError, _load_json, _save_json

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
SCORES_PATH = os.path.join(DATA, "scores.json")
EVENTS_PATH = os.path.join(DATA, "events.jsonl")
REMOVED_PATH = os.path.join(DATA, "removed.jsonl")
SESSIONS_PATH = os.path.join(DATA, "sessions.jsonl")
REPORT_PATH = os.path.join(DATA, "report.json")
OUTSIDE_PATH = os.path.join(DATA, "outside.jsonl")  # listening outside the playlist: logged, never scored

PLAY_POINTS = 1
SKIP_POINTS = -1
SKIP_UNDER_MS = 30_000
KICK_AT = -5

# How often to ask Spotify what's playing. Spotify cuts the app off for the day after roughly
# 2,000-3,000 requests, so the fast check is kept for when a skip can actually happen.
POLL_PLAYING_S = 5    # the first 30 seconds of a playlist song (the only time a skip can happen)
POLL_LATE_S = 15      # the rest of a playlist song (also checked right when it should end)
POLL_PAUSED_S = 30    # the playlist is paused (for up to PAUSE_WATCH_S, then it counts as idle)
PAUSE_WATCH_S = 600
POLL_IDLE_S = 180     # nothing playing, or something outside the playlist
# Listening outside the playlist isn't watched live: Spotify's "recently played" history is read
# this often instead (it holds the last 50 songs listened to, so plays only, no skips).
OUTSIDE_EVERY_S = 30 * 60
# Longer than this between checks (server restart, offline, Spotify pause): fill in from Spotify's history.
# Must stay well above the slowest regular check, or every idle check would also fetch the history.
GAP_S = 3 * POLL_IDLE_S


class PlayTracker:
    """Turns a stream of "what's playing now" snapshots into play / skip events.

    Pure logic with no API calls, so it can be tested offline. Events from any context come out;
    each one says its context, and the caller decides whether it counts for the playlist.
    """

    def __init__(self, playlist_uri, skip_ms=SKIP_UNDER_MS, max_gap_s=POLL_IDLE_S + 15, idle_s=600):
        self.playlist_uri = playlist_uri
        self.skip_ms = skip_ms
        self.max_gap_s = max_gap_s  # a "skip" only counts if we saw the song recently
        self.idle_s = idle_s        # nothing playing this long: close out the last song
        self.cur = None

    def reset(self):
        self.cur = None

    def observe(self, now, playing):
        item = None
        if playing and playing.get("currently_playing_type", "track") == "track":
            item = playing.get("item")
        if not item or not item.get("uri"):
            if self.cur and now - self.cur["last_seen"] > self.idle_s:
                return self._finish(now, changed=False)
            return []

        progress = playing.get("progress_ms") or 0
        events = []
        if self.cur and item["uri"] != self.cur["uri"]:
            events = self._finish(now, changed=True)
        elif self.cur and progress < self.cur["last_progress"] - 5000 and progress < 15_000:
            events = self._finish(now, changed=False)  # same song started over

        if self.cur:
            self.cur["max_progress"] = max(self.cur["max_progress"], progress)
            self.cur["last_progress"] = progress
            self.cur["last_seen"] = now
        else:
            self.cur = {
                "uri": item["uri"],
                "name": item.get("name", "?"),
                "artists": ", ".join(a["name"] for a in item.get("artists", [])),
                "duration_s": (item.get("duration_ms") or 0) // 1000 or None,
                "context": (playing.get("context") or {}).get("uri"),
                "device": ((playing.get("device") or {}).get("type") or "").lower() or None,
                "shuffle": playing.get("shuffle_state"),
                "max_progress": progress,
                "last_progress": progress,
                "last_seen": now,
            }
        return events

    def _finish(self, now, changed):
        cur, self.cur = self.cur, None
        if cur["max_progress"] >= self.skip_ms:
            kind = "play"
        elif changed and now - cur["last_seen"] <= self.max_gap_s:
            kind = "skip"
        else:
            return []  # stopped early but didn't move on, or we lost track: don't guess
        return [{"type": kind, "uri": cur["uri"], "name": cur["name"], "artists": cur["artists"],
                 "listened_s": cur["max_progress"] // 1000, "duration_s": cur.get("duration_s"),
                 "context": cur["context"], "device": cur.get("device"), "shuffle": cur.get("shuffle")}]


# --- stored data --------------------------------------------------------------

def load_scores():
    return _load_json(SCORES_PATH) or {"songs": {}, "last_poll": None}


def save_scores(scores):
    os.makedirs(DATA, exist_ok=True)
    tmp = SCORES_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(scores, f, indent=1)
    os.replace(tmp, SCORES_PATH)


def apply_event(scores, event, source):
    """Add an event to the scores. Returns the song's record."""
    now = _now_iso()
    song = scores["songs"].setdefault(event["uri"], {"name": event["name"], "artists": event["artists"],
                                                     "points": 0, "plays": 0, "skips": 0})
    for key, default in [("listen_s", 0), ("first_heard", now), ("last_played", None), ("last_skipped", None)]:
        song.setdefault(key, default)
    song["points"] += PLAY_POINTS if event["type"] == "play" else SKIP_POINTS
    song["plays" if event["type"] == "play" else "skips"] += 1
    song["listen_s"] += event.get("listened_s") or 0
    song["last_played" if event["type"] == "play" else "last_skipped"] = now
    os.makedirs(DATA, exist_ok=True)
    with open(EVENTS_PATH, "a") as f:
        f.write(json.dumps({"time": _now_iso(), "source": source, **event, "points": song["points"]}) + "\n")
    return song


def where_from(context, playlist_uri):
    """Where a song outside the playlist was played from, in plain words."""
    if context == playlist_uri:
        return "smart shuffle"  # served inside the playlist, but not one of its songs
    if not context:
        return "search / queue"
    if context.endswith(":collection"):
        return "liked songs"
    return {"playlist": "another playlist", "album": "album", "artist": "artist page"}.get(
        context.split(":")[1], "other")


def log_outside(event, playlist_uri, source):
    """Record listening that isn't from the playlist. It's never scored and never changes the playlist."""
    os.makedirs(DATA, exist_ok=True)
    row = {"time": event.get("time") or _now_iso(), "source": source,
           **{k: v for k, v in event.items() if k != "time"},
           "from": where_from(event.get("context"), playlist_uri)}
    with open(OUTSIDE_PATH, "a") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def played_elsewhere(outside_events, in_playlist, min_plays=2):
    """Songs not in the playlist that you keep playing elsewhere, most played first.

    `suggest` marks the ones worth adding: 3+ plays on 2+ different days and rarely skipped.
    """
    by_uri = {}
    for e in outside_events:
        if e.get("uri") in in_playlist:
            continue
        s = by_uri.setdefault(e["uri"], {"name": e["name"], "artists": e["artists"], "plays": 0, "skips": 0,
                                         "days": set(), "from": collections.Counter(), "last": None})
        s["plays" if e["type"] == "play" else "skips"] += 1
        if e["type"] == "play":
            s["days"].add(e["time"][:10])
        s["from"][e.get("from", "other")] += 1
        s["last"] = max(s["last"] or "", e["time"])
    out = []
    for uri, s in by_uri.items():
        if s["plays"] < min_plays:
            continue
        out.append({"name": s["name"], "artists": s["artists"], "plays": s["plays"], "skips": s["skips"],
                    "days": len(s["days"]), "mostly_from": s["from"].most_common(1)[0][0],
                    "last_played": s["last"], "uri": uri,
                    "suggest": s["plays"] >= 3 and len(s["days"]) >= 2 and s["skips"] <= s["plays"] / 3})
    out.sort(key=lambda x: (-x["suggest"], -x["plays"], -x["days"], x["name"].lower()))
    return out


def _read_outside():
    if not os.path.exists(OUTSIDE_PATH):
        return []
    with open(OUTSIDE_PATH) as f:
        return [json.loads(line) for line in f if line.strip()]


def _now_iso():
    return datetime.datetime.now().isoformat(timespec="seconds")


def _playlist_id():
    pid = (_load_json(CONFIG_PATH) or {}).get("playlist_id")
    if not pid:
        raise SystemExit("No playlist chosen yet. Run:  python3 tracker.py setup")
    return pid


NTFY_URL = "https://ntfy.sh/{}"


def _notify(message):
    """A phone push via ntfy, if config.json has an "ntfy_topic"."""
    topic = (_load_json(CONFIG_PATH) or {}).get("ntfy_topic")
    if topic:
        req = urllib.request.Request(NTFY_URL.format(topic), data=message.encode(), method="POST",
                                     headers={"Title": "Playlist tracker", "Tags": "headphones"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                r.read()
        except (urllib.error.URLError, OSError) as e:
            print(f"     (couldn't send the phone alert: {e})")


def fmt_duration(seconds):
    seconds = int(seconds or 0)
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return f"{h}h {m:02d}m" if h else f"{m}m {s:02d}s"


def _skip_rate(plays, skips):
    return round(skips / (plays + skips), 2) if plays + skips else None


def build_report(scores, rows=None, playlist=None, last_session=None):
    """Everything worth knowing, as one dict. `rows` is the current playlist (None if offline)."""
    in_playlist = {r["uri"] for r in rows if r["uri"]} if rows is not None else None
    row_of = {r["uri"]: r for r in rows or [] if r["uri"]}
    songs = []
    for uri, s in scores["songs"].items():
        if in_playlist is not None and uri not in in_playlist:
            continue  # not in the playlist (removed, or a Smart Shuffle suggestion): leave it out
        plays, skips, listen = s.get("plays", 0), s.get("skips", 0), s.get("listen_s", 0)
        songs.append({
            "name": s["name"], "artists": s["artists"], "points": s["points"],
            "plays": plays, "skips": skips, "skip_rate": _skip_rate(plays, skips),
            "listen_time": fmt_duration(listen), "listen_s": listen,
            "avg_listen_s": round(listen / (plays + skips)) if plays + skips else 0,
            "first_heard": s.get("first_heard"), "last_played": s.get("last_played"),
            "last_skipped": s.get("last_skipped"),
            "flagged": s["points"] <= KICK_AT,
            "length_s": row_of.get(uri, {}).get("length_s"),
            "added_at": row_of.get(uri, {}).get("added_at"),
            "in_playlist": None if in_playlist is None else uri in in_playlist,
            "uri": uri,
        })
    songs.sort(key=lambda x: (-x["points"], -x["plays"], x["name"].lower()))
    for rank, x in enumerate(songs, 1):
        x["rank"] = rank

    plays = sum(x["plays"] for x in songs)
    skips = sum(x["skips"] for x in songs)
    listen = sum(x["listen_s"] for x in songs)
    never = [r["name"] for r in rows if r["uri"] and r["uri"] not in scores["songs"]] if rows is not None else None
    return {
        "generated_at": _now_iso(),
        "playlist": playlist,
        "rules": {"play_points": PLAY_POINTS, "skip_points": SKIP_POINTS,
                  "skip_if_under_s": SKIP_UNDER_MS // 1000, "flag_at_points": KICK_AT},
        "totals": {
            "listen_time": fmt_duration(listen), "listen_s": listen,
            "plays": plays, "skips": skips, "skip_rate": _skip_rate(plays, skips),
            "songs_heard": len(songs),
            "songs_never_heard": len(never) if never is not None else None,
            "flagged": sum(x["flagged"] for x in songs),
        },
        "last_session": last_session,
        "most_played": [x["name"] for x in sorted(songs, key=lambda x: -x["plays"])[:10] if x["plays"]],
        "most_skipped": [x["name"] for x in sorted(songs, key=lambda x: -x["skips"])[:10] if x["skips"]],
        "songs": songs,
        "never_heard": never,
        "played_elsewhere": played_elsewhere(_read_outside(), in_playlist or set(scores["songs"]))[:25],
    }


def write_report(sp, scores, last_session=None):
    """Write data/report.json. Works offline too, just without playlist details."""
    rows = playlist = None
    try:
        pid = _playlist_id()
        info = sp.playlist(pid)
        rows = _playlist_rows(sp, pid, scores)
        playlist = {"id": pid, "name": info["name"], "songs": len(rows)}
    except RateLimited:
        raise  # keep the last good report rather than overwrite it with one missing the playlist
    except (SpotifyError, urllib.error.URLError, TimeoutError, OSError):
        pass
    report = build_report(scores, rows, playlist, last_session)
    os.makedirs(DATA, exist_ok=True)
    with open(REPORT_PATH, "w") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)
    return report


# --- commands -----------------------------------------------------------------

def cmd_setup(sp, args):
    pid = playlist_id_from(args.playlist) if args.playlist else choose_playlist(sp)
    cfg = _load_json(CONFIG_PATH) or {}
    cfg["playlist_id"] = pid
    _save_json(CONFIG_PATH, cfg)
    print(f"Tracking \"{sp.playlist(pid)['name']}\". Every song starts at 0 points.")
    print("Next: python3 tracker.py watch")


def _add_to_session(session, event, source="live"):
    session["plays" if event["type"] == "play" else "skips"] += 1
    session["listen_s"] += event.get("listened_s") or 0
    if source == "history":
        session["history_plays"] += 1
    session["events"].append({"time": _now_iso(), "type": event["type"], "name": event["name"], "source": source})


def _history(sp, since_ts):
    """Plays from Spotify's history (its last 50) since a time, oldest first, as events with a context."""
    page = sp.request("GET", "/me/player/recently-played", {"limit": 50, "after": int(since_ts * 1000)})
    events = []
    for h in page.get("items", []):
        t = h.get("track") or h.get("item")
        played_at = datetime.datetime.fromisoformat(h["played_at"].replace("Z", "+00:00"))
        events.append({"type": "play", "uri": t["uri"], "name": t["name"],
                       "artists": ", ".join(a["name"] for a in t.get("artists", [])),
                       # history has no listen length; assume the whole song
                       "listened_s": t.get("duration_ms", 0) // 1000,
                       "duration_s": t.get("duration_ms", 0) // 1000 or None,
                       # When it was actually played (in local time), not when we filled it in.
                       "time": played_at.astimezone().replace(tzinfo=None).isoformat(timespec="seconds"),
                       "real_time": True,  # older history entries were stamped with the fill-in time instead
                       "context": (h.get("context") or {}).get("uri")})
    return sorted(events, key=lambda e: e["time"])


def collect_outside(sp, playlist_uri, since_ts, in_playlist=lambda uri: True):
    """Log what you listened to outside the playlist (and Smart Shuffle suggestions) since a time,
    from Spotify's history. Never scored. Returns how many were logged."""
    n = 0
    for event in _history(sp, since_ts):
        if event["context"] != playlist_uri or not in_playlist(event["uri"]):
            log_outside(event, playlist_uri, source="history")
            n += 1
    return n


def _counted_recently(scores, event, window_s=300):
    """The tracker already saw this play live (history is read right after a live stretch too)."""
    song = scores["songs"].get(event["uri"]) or {}
    seen = max(song.get("last_played") or "", song.get("last_skipped") or "")
    played = datetime.datetime.fromisoformat(event["time"]) - datetime.timedelta(seconds=window_s)
    return bool(seen) and seen >= played.isoformat(timespec="seconds")


def backfill(sp, scores, playlist_uri, since_ts, session=None, in_playlist=lambda uri: True):
    """Count plays from Spotify's history (last 50 plays) for a stretch we weren't watching.

    Spotify's history only has plays, not skips, so skips during these gaps aren't counted.
    Listening outside the playlist is left to collect_outside.
    """
    counted = 0
    for event in _history(sp, since_ts):
        if event["context"] != playlist_uri or not in_playlist(event["uri"]):
            continue
        if _counted_recently(scores, event):
            continue
        event = {k: v for k, v in event.items() if k != "context"}
        song = apply_event(scores, event, source="history")
        if session is not None:
            _add_to_session(session, event, source="history")
        print(f"  +1  {event['name']} — {event['artists']}  (from history, now {song['points']})")
        counted += 1
    return counted


class PlaylistMembers:
    """Which songs are in the playlist, re-read from Spotify only when needed.

    Smart Shuffle mixes songs from outside the playlist into it; those must never be scored.
    """

    REFRESH_S = 600     # re-read the playlist at most this often...
    NEW_SONG_S = 60     # ...or sooner for a song we haven't seen, which may have just been added

    def __init__(self, sp, playlist_id, clock=time.time):
        self.sp, self.playlist_id, self.clock = sp, playlist_id, clock
        self.uris, self.read_at, self.absent = None, 0.0, set()

    def __contains__(self, uri):
        return self.contains(uri)

    def contains(self, uri, fresh=True):
        """fresh=False: the last copy of the playlist will do (for history, not live scoring)."""
        if not fresh and self.uris is not None:
            return uri in self.uris
        now = self.clock()
        stale = now - self.read_at > self.REFRESH_S
        # Look again for an unknown song, but only once per song until the next full refresh
        # (otherwise every Smart Shuffle song would trigger a fetch every minute).
        maybe_new = (self.uris is not None and uri not in self.uris and uri not in self.absent
                     and now - self.read_at > self.NEW_SONG_S)
        if self.uris is None or stale or maybe_new:
            self.uris = {entry_uri(e) for e in self.sp.playlist_items(self.playlist_id)}
            self.read_at, self.absent = now, set()
        if uri not in self.uris:
            self.absent.add(uri)
        return uri in self.uris


def _log(message):
    print(f"[{time.strftime('%H:%M')}] {message}", flush=True)


def _clock_in(seconds):
    return time.strftime("%H:%M", time.localtime(time.time() + seconds))


def _score_live(scores, session, event):
    """Count one live play or skip, print it, and send the phone alert if it just hit the flag."""
    song = apply_event(scores, event, source="live")
    _add_to_session(session, event)
    sign = "+1" if event["type"] == "play" else "-1"
    _log(f"{sign}  {event['name']} — {event['artists']}  "
         f"(listened {event['listened_s']}s, now {song['points']} pts)")
    if event["type"] == "skip" and song["points"] == KICK_AT:
        msg = f"{event['name']} hit {KICK_AT} points. Run 'tracker.py review' to decide."
        print("     " + msg)
        _notify(msg)


def poll_interval(playing, playlist_uri, paused_for_s=None):
    """Seconds until the next "what's playing" check.

    Fast only in the first 30 seconds of a playlist song, where a skip can happen. After that the
    song already counts as played, so it's checked less often, and once more right when it should
    end so the next song's first seconds aren't missed. `paused_for_s`: how long the playlist has
    been paused, if it is.
    """
    in_playlist = bool(playing) and (playing.get("context") or {}).get("uri") == playlist_uri
    if not in_playlist:
        return POLL_IDLE_S
    if not playing.get("is_playing"):
        return POLL_PAUSED_S if paused_for_s is not None and paused_for_s < PAUSE_WATCH_S else POLL_IDLE_S
    progress_ms = playing.get("progress_ms") or 0
    if progress_ms < SKIP_UNDER_MS:
        return POLL_PLAYING_S
    duration_ms = ((playing.get("item") or {}).get("duration_ms")) or 0
    until_end_s = (duration_ms - progress_ms) / 1000 + 1
    return max(POLL_PLAYING_S, min(POLL_LATE_S, until_end_s))


def cmd_watch(sp, args):
    pid = _playlist_id()
    playlist_uri = f"spotify:playlist:{pid}"
    hint = " Leave this window open. Ctrl+C to stop." if sys.stdin.isatty() else ""
    while True:
        try:
            name = sp.playlist(pid)["name"]
            break
        except RateLimited as e:  # don't crash (and get restarted into more requests): wait it out
            _log(f"{e}. Starting at {_clock_in(e.wait_s)}.")
            time.sleep(e.wait_s)
    print(f"Watching \"{name}\".{hint}\n")
    tracker = PlayTracker(playlist_uri)
    scores = load_scores()
    session = {"started": _now_iso(), "plays": 0, "skips": 0, "listen_s": 0, "history_plays": 0, "events": []}

    members = PlaylistMembers(sp, pid)

    def stop(*_):
        raise KeyboardInterrupt  # systemd stopping the service ends things the same way as Ctrl+C
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)

    in_playlist_before = False  # was the playlist playing (or paused) at the last check?
    paused_at = None
    while True:
        now = time.time()
        playing = None
        pause_s = 0
        try:
            scores = load_scores()  # pick up changes from other commands, e.g. "keep" in review
            last = scores.get("last_poll")
            filled_gap = False
            if last and now - last > GAP_S:
                tracker.reset()
                n = backfill(sp, scores, playlist_uri, last, session, members.contains)
                filled_gap = True
                mins = int((now - last) // 60)
                _log(f"Wasn't watching for {mins} min; added {n} play(s) from history.")
            # Listening outside the playlist: read from history every so often instead of watched live.
            outside_since = scores.get("outside_checked") or last or now - OUTSIDE_EVERY_S
            if now - outside_since >= OUTSIDE_EVERY_S:
                collect_outside(sp, playlist_uri, outside_since, lambda uri: members.contains(uri, fresh=False))
                scores["outside_checked"] = now

            # /me/player = what's playing, plus which device and whether shuffle is on.
            playing = sp.request("GET", "/me/player", {"additional_types": "track"})
            playlist_now = bool(playing) and (playing.get("context") or {}).get("uri") == playlist_uri
            if playlist_now and playing.get("is_playing") and not in_playlist_before and last and not filled_gap:
                # Checks are minutes apart when the playlist isn't on, so a song or two may have
                # played before we noticed. History has them (plays only).
                n = backfill(sp, scores, playlist_uri, last, session, members.contains)
                if n:
                    _log(f"Playlist started; added {n} play(s) from history.")
            in_playlist_before = playlist_now
            paused_at = (paused_at or now) if playlist_now and not playing.get("is_playing") else None
            for event in tracker.observe(now, playing):
                # Anything else is never scored; outside listening comes from history (collect_outside).
                if event["context"] == playlist_uri and event["uri"] in members:
                    _score_live(scores, session, event)
            scores["last_poll"] = now
            save_scores(scores)
        except RateLimited as e:
            pause_s = e.wait_s
            _log(f"{e}. Pausing until {_clock_in(pause_s)}; songs played meanwhile get filled in from history.")
        except (SpotifyError, urllib.error.URLError, TimeoutError, OSError) as e:
            _log(f"Couldn't reach Spotify ({e}). Trying again shortly.")
        except KeyboardInterrupt:
            break

        try:
            time.sleep(pause_s or poll_interval(playing, playlist_uri,
                                                None if paused_at is None else time.time() - paused_at))
        except KeyboardInterrupt:
            break
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    signal.signal(signal.SIGHUP, signal.SIG_IGN)  # finish saving even while being stopped
    save_scores(scores)
    session["ended"] = _now_iso()
    session["length"] = fmt_duration(time.time() - datetime.datetime.fromisoformat(session["started"]).timestamp())
    session["listen_time"] = fmt_duration(session["listen_s"])
    with open(SESSIONS_PATH, "a") as f:
        f.write(json.dumps(session, ensure_ascii=False) + "\n")
    write_report(sp, scores, last_session=session)
    print(f"\nStopped. This session: {session['plays']} plays, {session['skips']} skips, "
          f"{session['listen_time']} listened.")
    print(f"Scores saved. Full report: {os.path.relpath(REPORT_PATH)}")


def _playlist_rows(sp, pid, scores):
    rows = []
    for pos, e in enumerate(sp.playlist_items(pid)):
        t = track_of(e)
        uri = entry_uri(e)
        s = scores["songs"].get(uri, {}) if uri else {}
        rows.append({
            "pos": pos, "uri": uri,
            "name": t["name"] if t else "(local file / unavailable)",
            "artists": ", ".join(a["name"] for a in t.get("artists", [])) if t else "",
            "points": s.get("points", 0), "plays": s.get("plays", 0), "skips": s.get("skips", 0),
            "length_s": (t.get("duration_ms") or 0) // 1000 or None if t else None,
            "added_at": e.get("added_at"),
        })
    return rows


def cmd_scores(sp, args):
    pid = _playlist_id()
    rows = sorted(_playlist_rows(sp, pid, load_scores()), key=lambda r: (-r["points"], -r["plays"], r["pos"]))
    print(f"{'pts':>5} {'plays':>5} {'skips':>5}  song")
    for r in rows:
        flag = "  <- review" if r["points"] <= KICK_AT else ""
        print(f"{r['points']:>5} {r['plays']:>5} {r['skips']:>5}  {r['name']}{flag}")


def cmd_top(sp, args):
    """Short list for widgets and notifications: rank, points, song."""
    rows = sorted(_playlist_rows(sp, _playlist_id(), load_scores()), key=lambda r: (-r["points"], -r["plays"], r["pos"]))
    for i, r in enumerate(rows[:args.n], 1):
        print(f"{i}. {r['name']} ({r['points']:+d})")


def cmd_review(sp, args):
    pid = _playlist_id()
    scores = load_scores()
    flagged = [r for r in _playlist_rows(sp, pid, scores) if r["uri"] and r["points"] <= KICK_AT]
    if not flagged:
        print(f"No songs at {KICK_AT} points or lower. Nothing to review.")
        return
    print(f"{len(flagged)} song(s) at {KICK_AT} points or lower.\n")
    for r in flagged:
        print(f"{r['name']} — {r['artists']}   ({r['points']} pts: {r['plays']} plays, {r['skips']} quick skips)")
        answer = input("  [r]emove from playlist / [k]eep and reset to 0 / [l]ater: ").strip().lower()
        if answer.startswith("r"):
            sp.remove_uris(pid, [r["uri"]])
            os.makedirs(DATA, exist_ok=True)
            with open(REMOVED_PATH, "a") as f:
                f.write(json.dumps({"time": _now_iso(), **r}) + "\n")
            print("  Removed. (Logged in data/removed.jsonl if you want it back.)\n")
        elif answer.startswith("k"):
            scores["songs"][r["uri"]]["points"] = 0
            save_scores(scores)
            print("  Kept. Points reset to 0.\n")
        else:
            print("  Left for later.\n")


def cmd_report(sp, args):
    r = write_report(sp, load_scores())
    t = r["totals"]
    print(f"Listened {t['listen_time']} total: {t['plays']} plays, {t['skips']} skips "
          f"(skip rate {t['skip_rate']}), {t['songs_heard']} songs heard.")
    if t["songs_never_heard"] is not None:
        print(f"{t['songs_never_heard']} songs in the playlist haven't come up yet.")
    print(f"Full report: {os.path.relpath(REPORT_PATH)}")


def cmd_elsewhere(sp, args):
    """Songs you keep playing outside the playlist. Only a suggestion: nothing gets added."""
    rows = _playlist_rows(sp, _playlist_id(), load_scores())
    found = played_elsewhere(_read_outside(), {r["uri"] for r in rows if r["uri"]})
    if not found:
        print("Nothing yet: no song outside the playlist has been played twice.")
        return
    for x in found[:args.n]:
        mark = "  <- maybe add it?" if x["suggest"] else ""
        print(f"{x['plays']:>3}x  {x['name']} — {x['artists']}  ({x['days']} days, "
              f"mostly {x['mostly_from']}){mark}")


def apply_move(items, range_start, insert_before):
    """Move one item the way Spotify's reorder does (insert_before is counted before the item is taken out)."""
    item = items.pop(range_start)
    items.insert(insert_before - 1 if insert_before > range_start else insert_before, item)


def _longest_increasing(seq):
    """Indexes of one longest increasing subsequence of seq (O(n log n))."""
    tails, tail_idx, prev = [], [], [None] * len(seq)
    for i, v in enumerate(seq):
        k = bisect.bisect_left(tails, v)
        if k == len(tails):
            tails.append(v)
            tail_idx.append(i)
        else:
            tails[k] = v
            tail_idx[k] = i
        prev[i] = tail_idx[k - 1] if k else None
    out, i = [], tail_idx[-1] if tail_idx else None
    while i is not None:
        out.append(i)
        i = prev[i]
    return out[::-1]


def sort_moves(current, desired):
    """The fewest single-song moves (range_start, insert_before) that turn `current` into `desired`.

    Songs that are already in the right order relative to each other stay put; only the rest move.
    Both arguments are lists of the same unique keys.
    """
    rank = {key: i for i, key in enumerate(desired)}
    keep = {current[i] for i in _longest_increasing([rank[k] for k in current])}
    cur = list(current)
    moves = []
    for d, key in enumerate(desired):
        if key in keep:
            continue
        j = cur.index(key)
        target = cur.index(desired[d - 1]) + 1 if d else 0  # right after the song that should precede it
        if target in (j, j + 1):
            continue
        moves.append((j, target))
        apply_move(cur, j, target)
    return moves


def _sort_by_moving(sp, pid, rows, ranked):
    moves = sort_moves([r["pos"] for r in rows], [r["pos"] for r in ranked])
    if not moves:
        return False
    print(f"Moving {len(moves)} of {len(rows)} songs (the rest are already in the right order)...")
    for n, (frm, to) in enumerate(moves, 1):
        sp.request("PUT", f"/playlists/{pid}/items", body={"range_start": frm, "insert_before": to})
        if n % 25 == 0:
            print(f"  {n}/{len(moves)}")
    return True


def _sort_by_replacing(sp, pid, rows, ranked):
    if [r["pos"] for r in rows] == [r["pos"] for r in ranked]:
        return False
    if any(r["uri"] is None for r in rows):
        raise SystemExit("This playlist has local files or unavailable songs, which can't be re-added. "
                         "Use plain 'sort' instead.")
    print("Fast sort rebuilds the playlist in the new order. It takes a few seconds, but every song's")
    print("\"date added\" becomes today. (Plain 'sort' keeps the dates but takes longer.)")
    if input("Continue? Type yes: ").strip().lower() != "yes":
        raise SystemExit("Cancelled. Nothing was changed.")
    uris = [r["uri"] for r in ranked]
    sp.request("PUT", f"/playlists/{pid}/items", body={"uris": uris[:100]})  # replaces everything
    for i in range(100, len(uris), 100):
        sp.request("POST", f"/playlists/{pid}/items", body={"uris": uris[i:i + 100]})
    return True


def cmd_sort(sp, args):
    pid = _playlist_id()
    rows = _playlist_rows(sp, pid, load_scores())
    ranked = sorted(rows, key=lambda r: (-r["points"], -r["plays"], r["pos"]))
    changed = (_sort_by_replacing if args.fast else _sort_by_moving)(sp, pid, rows, ranked)
    if not changed:
        print("Already in order.")
        return
    print("Done. Top of the playlist now:")
    for r in ranked[:10]:
        print(f"  {r['points']:>4}  {r['name']} — {r['artists']}")


def main():
    parser = argparse.ArgumentParser(description="Score and sort one Spotify playlist by how you listen.")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("setup", help="choose the playlist to track")
    p.add_argument("playlist", nargs="?", help="playlist link (optional; otherwise pick from a list)")
    sub.add_parser("watch", help="keep running and count plays / skips")
    sub.add_parser("scores", help="show points for every song")
    p = sub.add_parser("top", help="short list of the top songs (for widgets)")
    p.add_argument("n", nargs="?", type=int, default=10, help="how many (default 10)")
    sub.add_parser("review", help="decide what to do with songs at -5 or lower")
    p = sub.add_parser("sort", help="reorder the playlist by points")
    p.add_argument("--fast", action="store_true",
                   help="rebuild the playlist in one go (seconds, but resets every song's date added)")
    sub.add_parser("report", help="write data/report.json with all stats")
    p = sub.add_parser("elsewhere", help="songs you play outside the playlist (maybe add them?)")
    p.add_argument("n", nargs="?", type=int, default=15, help="how many (default 15)")
    args = parser.parse_args()

    sp = Spotify()
    {"setup": cmd_setup, "watch": cmd_watch, "scores": cmd_scores, "top": cmd_top,
     "review": cmd_review, "sort": cmd_sort, "report": cmd_report,
     "elsewhere": cmd_elsewhere}[args.command](sp, args)


if __name__ == "__main__":
    main()
