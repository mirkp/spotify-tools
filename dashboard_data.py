"""Turn the tracker data into the files the online dashboard reads.

    python3 dashboard_data.py           # on the Mac: server-data/ -> server-data/dashboard/*.json
    python3 dashboard_data.py data      # on the server: data/ -> data/dashboard/*.json

On the server, drive_sync.py runs this every few minutes and uploads the files to Google Drive,
where the dashboard reads them. Only reads the data folder, apart from writing dashboard/.
"""

import datetime
import glob
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "server-data")

# Spotify no longer returns artist genres, so you group artists by hand in genres.json:
# {"Group name": ["Artist", ...], ...}. Start from genres.example.json. Anyone missing is "Other".
GENRES_PATH = os.path.join(HERE, "genres.json")


def load_genres(path=GENRES_PATH):
    """{group: [artist, ...]} from genres.json, or {} if there isn't one (everyone is then "Other")."""
    if not os.path.exists(path):
        return {}
    with open(path) as f:
        return json.load(f)


def _read_jsonl(path):
    if not os.path.exists(path):
        return []
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


def _main_artist(artists):
    return (artists or "").split(", ")[0]


LISTENING_COLS = ["time", "where", "type", "artist", "listened_s"]


def listening_rows(events, where):
    """Compact rows (see LISTENING_COLS); the dashboard expands them and works out day and hour."""
    return [[e["time"], where, e["type"], _main_artist(e["artists"]), e.get("listened_s")] for e in events]


def song_rows(report):
    rows = []
    for s in report["songs"]:
        if not s.get("in_playlist", True):
            continue
        rows.append({"rank": s["rank"], "song": s["name"], "artists": s["artists"],
                     "artist": _main_artist(s["artists"]), "points": s["points"], "plays": s["plays"],
                     "skips": s["skips"], "skip_rate": s["skip_rate"], "length_s": s.get("length_s"),
                     "added": (s.get("added_at") or "")[:10] or None,
                     "last_played": (s.get("last_played") or "")[:10] or None,
                     "flagged": bool(s.get("flagged")), "uri": s["uri"]})
    return rows


RANKING_DAYS = 60  # older snapshots are left out to keep the file small


def ranking_rows(report, data_dir):
    """{"snapshots": [times], "rows": [[snapshot index, uri, rank]]}, plus today's standings last."""
    snaps = []
    for path in sorted(glob.glob(os.path.join(data_dir, "rankings", "*.json"))):
        with open(path) as f:
            snaps.append(json.load(f))
    cutoff = (datetime.datetime.fromisoformat(report["generated_at"])
              - datetime.timedelta(days=RANKING_DAYS)).isoformat()
    snaps = [s for s in snaps if s["saved_at"] >= cutoff]
    snaps.append({"saved_at": report["generated_at"],
                  "songs": [{"uri": s["uri"], "rank": s["rank"]} for s in song_rows(report)]})
    return {"snapshots": [s["saved_at"] for s in snaps],
            "rows": [[i, s["uri"], s["rank"]] for i, snap in enumerate(snaps) for s in snap["songs"]]}


def save_daily_ranking(report, data_dir):
    """Keep one ranking per day in data_dir/rankings/, so the dashboard's rank history keeps growing."""
    folder = os.path.join(data_dir, "rankings")
    os.makedirs(folder, exist_ok=True)
    today = report["generated_at"][:10]
    if glob.glob(os.path.join(folder, today + "-*.json")):
        return None
    path = os.path.join(folder, f"{today}-{report['generated_at'][11:13]}{report['generated_at'][14:16]}.json")
    snap = {"saved_at": report["generated_at"], "report_generated_at": report["generated_at"],
            "songs": [{"rank": s["rank"], "song": s["song"], "artists": s["artists"], "points": s["points"],
                       "plays": s["plays"], "skips": s["skips"], "uri": s["uri"]} for s in song_rows(report)]}
    with open(path, "w") as f:
        json.dump(snap, f, ensure_ascii=False, indent=1)
    return path


def genre_rows(genres=None):
    genres = load_genres() if genres is None else genres
    return [{"artist": a, "genre": g} for g, artists in genres.items() for a in artists]


def elsewhere_rows(report):
    return [{"song": s["name"], "artist": _main_artist(s["artists"]), "plays": s["plays"], "skips": s["skips"],
             "days": s["days"], "mostly_from": s["mostly_from"], "last_played": s["last_played"][:10],
             "suggest": s["suggest"], "uri": s["uri"]} for s in report.get("played_elsewhere", [])]


def build(data_dir=DATA):
    """Write data_dir/dashboard/<name>.json for each dashboard file. Returns {name: path}."""
    with open(os.path.join(data_dir, "report.json")) as f:
        report = json.load(f)
    files = {
    "listening": {"cols": LISTENING_COLS,
                      "rows": listening_rows(_read_jsonl(os.path.join(data_dir, "events.jsonl")), "playlist")
                      + listening_rows(_read_jsonl(os.path.join(data_dir, "outside.jsonl")), "outside")},
        "songs": song_rows(report),
        "rankings": ranking_rows(report, data_dir),
        "genres": genre_rows(),
        "elsewhere": elsewhere_rows(report),
    }
    out = os.path.join(data_dir, "dashboard")
    os.makedirs(out, exist_ok=True)
    paths = {}
    for name, content in files.items():
        paths[name] = os.path.join(out, name + ".json")
        with open(paths[name], "w") as f:
            json.dump(content, f, ensure_ascii=False, separators=(",", ":"))
    return paths


if __name__ == "__main__":
    data_dir = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else DATA
    for name, path in build(data_dir).items():
        print(f"  {os.path.relpath(path)}: {os.path.getsize(path) // 1024} KB")
