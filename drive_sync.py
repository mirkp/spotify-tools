"""Keep the online dashboard's data current: runs on the server every few minutes (systemd timer).

    python3 drive_sync.py     # refresh data/report.json, rebuild the dashboard files, upload changed ones

The files go to the "Music dashboard data" folder in your Google Drive, which the dashboard reads.
data/drive_files.json says which Drive file each one replaces. The upload uses the server's own
Google Cloud identity, so it can only touch files that were shared with it. Nothing else changes.
"""

import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.request

import dashboard_data

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
FILES_PATH = os.path.join(DATA, "drive_files.json")      # {"listening": "<Drive file id>", ...}
STATE_PATH = os.path.join(DATA, "drive_uploaded.json")   # {"listening": "<sha256 last uploaded>", ...}
TOKEN_URL = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"
REPORT_MAX_AGE_S = 3600
UPLOAD_URL = "https://www.googleapis.com/upload/drive/v3/files/{}?uploadType=media"


def _load(path, default):
    if not os.path.exists(path):
        return default
    with open(path) as f:
        return json.load(f)


def _token():
    req = urllib.request.Request(TOKEN_URL, headers={"Metadata-Flavor": "Google"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)["access_token"]


def _upload(file_id, body, token):
    req = urllib.request.Request(UPLOAD_URL.format(file_id), data=body, method="PATCH",
                                 headers={"Authorization": "Bearer " + token,
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        r.read()


def changed_files(paths, uploaded):
    """{name: (bytes, sha256)} for the files whose content differs from the last upload."""
    out = {}
    for name, path in paths.items():
        with open(path, "rb") as f:
            body = f.read()
        digest = hashlib.sha256(body).hexdigest()
        if uploaded.get(name) != digest:
            out[name] = (body, digest)
    return out


def sync(upload=_upload, token=_token):
    files = _load(FILES_PATH, {})
    if not files:
        sys.exit(f"No Drive files set up yet: {FILES_PATH} is missing.")
    with open(os.path.join(DATA, "report.json")) as f:
        dashboard_data.save_daily_ranking(json.load(f), DATA)
    uploaded = _load(STATE_PATH, {})
    todo = {n: v for n, v in changed_files(dashboard_data.build(DATA), uploaded).items() if n in files}
    if todo:
        tok = token()
        for name, (body, digest) in todo.items():
            upload(files[name], body, tok)
            uploaded[name] = digest
            with open(STATE_PATH, "w") as f:
                json.dump(uploaded, f)
    return sorted(todo)


def report_is_stale(now=None):
    """Rebuilding the report reads the whole playlist from Spotify, so only do it when it can differ:
    new plays or skips (in the playlist or elsewhere) since the last one, or an hour gone by
    (songs added or removed in the Spotify app)."""
    report = os.path.join(DATA, "report.json")
    if not os.path.exists(report):
        return True
    made = os.path.getmtime(report)
    logs = [os.path.join(DATA, n) for n in ("events.jsonl", "outside.jsonl")]
    newer_events = any(os.path.exists(p) and os.path.getmtime(p) > made for p in logs)
    return newer_events or (now or time.time()) - made > REPORT_MAX_AGE_S


if __name__ == "__main__":
    # The report holds the points and playlist details; refresh it so the dashboard matches the tracker.
    if report_is_stale():
        done = subprocess.run([sys.executable, os.path.join(HERE, "tracker.py"), "report"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, timeout=300)
        if done.returncode:
            # Usually Spotify limiting requests; the last good report stays and the listening still uploads.
            print("couldn't refresh the report: " + (done.stderr.strip().splitlines() or ["?"])[-1])
    names = sync()
    print("uploaded: " + (", ".join(names) if names else "nothing changed"))
