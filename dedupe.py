"""Find and remove duplicate songs in one of your Spotify playlists.

    python3 dedupe.py                # pick a playlist, show what would be removed
    python3 dedupe.py <link>         # same, for a playlist link
    python3 dedupe.py <link> --apply # actually remove them (asks to confirm)

A "duplicate" is the same Spotify track added twice, or the same song from a
different release (single vs. album, remaster, explicit vs. clean). Live,
acoustic, remix, sped-up and similar versions are treated as different songs.
The explicit version is kept over a clean one; otherwise the earliest copy in
the playlist is kept. A backup of the playlist order is saved before any change.
"""

import datetime
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

# Bracketed or " - " suffixes that don't make a song a different recording.
_SAME_SONG = re.compile(
    r"\b(feat\.?|ft\.?|featuring|with|remaster(ed)?|\d{4} remaster(ed)?|"
    r"single|album|original|explicit|clean|edited|radio)\b"
)
# If one of these is in the suffix, it's a genuinely different version: keep the suffix.
_DIFFERENT_VERSION = re.compile(
    r"\b(live|acoustic|remix|mix|instrumental|demo|sped|slowed|reverb|karaoke|"
    r"cover|unplugged|session|rework|vip|extended)\b"
)
_DURATION_TOLERANCE_MS = 10_000


def _drop_if_same_song(suffix):
    s = suffix.lower()
    if _SAME_SONG.search(s) and not _DIFFERENT_VERSION.search(s):
        return ""
    return " " + s


def normalize_title(name):
    t = name.lower()
    t = re.sub(r"[\(\[]([^\)\]]*)[\)\]]", lambda m: _drop_if_same_song(m.group(1)), t)
    t = re.sub(r"\s+-\s+(.*)$", lambda m: _drop_if_same_song(m.group(1)), t)
    t = re.sub(r"[^\w\s]", "", t)
    return re.sub(r"\s+", " ", t).strip()


def track_of(entry):
    """The track inside a playlist entry, or None for local files / unavailable items."""
    if entry.get("is_local"):
        return None
    t = entry.get("item") or entry.get("track")  # "item" since the Feb 2026 API change
    if not t or not t.get("uri") or t.get("type", "track") != "track":
        return None
    return t


def entry_uri(entry):
    t = track_of(entry)
    return t["uri"] if t else None


def find_duplicate_groups(entries):
    """Return groups of playlist positions that are the same song.

    The first position in each group is the copy to keep (see _keeper_first); the rest are
    in playlist order. Only groups with 2+ positions are returned.
    """
    parent = list(range(len(entries)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    by_uri, by_isrc, by_title = {}, {}, {}
    for pos, entry in enumerate(entries):
        t = track_of(entry)
        if not t:
            continue
        by_uri.setdefault(t["uri"], []).append(pos)
        isrc = (t.get("external_ids") or {}).get("isrc")
        if isrc:
            by_isrc.setdefault(isrc.upper(), []).append(pos)
        artist = (t.get("artists") or [{}])[0].get("name", "").lower()
        by_title.setdefault((normalize_title(t["name"]), artist), []).append(pos)

    for bucket in list(by_uri.values()) + list(by_isrc.values()):
        for p in bucket[1:]:
            union(bucket[0], p)

    # Same title + main artist only counts if the lengths are close too.
    for bucket in by_title.values():
        for i, a in enumerate(bucket):
            for b in bucket[i + 1:]:
                da = track_of(entries[a]).get("duration_ms", 0)
                db = track_of(entries[b]).get("duration_ms", 0)
                if abs(da - db) <= _DURATION_TOLERANCE_MS:
                    union(a, b)

    groups = {}
    for pos, entry in enumerate(entries):
        if track_of(entry):
            groups.setdefault(find(pos), []).append(pos)
    return [_keeper_first(entries, g) for g in groups.values() if len(g) > 1]


def _keeper_first(entries, group):
    """Move the copy to keep to the front: the earliest explicit copy, else the earliest copy."""
    explicit = [p for p in group if track_of(entries[p]).get("explicit")]
    keeper = explicit[0] if explicit else group[0]
    return [keeper] + [p for p in group if p != keeper]


def plan(entries):
    """Work out what to change.

    Returns (groups, remove_uris, readd, desired_uris):
      remove_uris  - URIs to delete from the playlist (Spotify removes every copy of a URI)
      readd        - [(position, uri)] keepers to put back because their URI had extra copies
      desired_uris - the full playlist order we expect at the end (None for local/unavailable)
    """
    groups = find_duplicate_groups(entries)
    drop_positions = set()
    remove, readd = [], []
    uri_at = [entry_uri(e) for e in entries]

    for g in groups:
        keeper_pos = g[0]
        keeper_uri = uri_at[keeper_pos]
        drop_positions.update(g[1:])
        for p in g[1:]:
            if uri_at[p] != keeper_uri and uri_at[p] not in remove:
                remove.append(uri_at[p])
        if any(uri_at[p] == keeper_uri for p in g[1:]):
            remove.append(keeper_uri)
            readd.append(keeper_pos)

    desired = [u for p, u in enumerate(uri_at) if p not in drop_positions]
    # Re-insert positions are indexes into the final (desired) list.
    final_index = {}
    i = 0
    for p in range(len(entries)):
        if p not in drop_positions:
            final_index[p] = i
            i += 1
    readd = sorted((final_index[p], uri_at[p]) for p in readd)
    return groups, remove, readd, desired


def apply(sp, playlist_id, entries):
    groups, remove, readd, desired = plan(entries)

    sp.remove_uris(playlist_id, remove)
    # Make sure every copy of each removed URI is really gone before re-adding.
    for _ in range(10):
        current = [entry_uri(e) for e in sp.playlist_items(playlist_id)]
        leftover = [u for u in remove if u in current]
        if not leftover:
            break
        sp.remove_uris(playlist_id, leftover)
    else:
        raise RuntimeError("Spotify didn't remove every copy; stopping. Your backup file has the original order.")

    for index, uri in readd:  # ascending order, so earlier inserts don't shift later ones
        sp.add_uris(playlist_id, [uri], position=index)

    final = [entry_uri(e) for e in sp.playlist_items(playlist_id)]
    return final == desired, desired, final


# --- command line ------------------------------------------------------------

def playlist_id_from(arg):
    m = re.search(r"playlist[/:]([A-Za-z0-9]{22})", arg)
    if m:
        return m.group(1)
    if re.fullmatch(r"[A-Za-z0-9]{22}", arg):
        return arg
    raise SystemExit(f"Couldn't find a playlist ID in: {arg}")


def choose_playlist(sp):
    me = sp.me()["id"]
    mine = [p for p in sp.my_playlists() if p["owner"]["id"] == me or p.get("collaborative")]
    if not mine:
        raise SystemExit("No playlists you own were found.")
    for i, p in enumerate(mine, 1):
        count = (p.get("items") or p.get("tracks") or {}).get("total", "?")
        print(f"{i:3}. {p['name']}  ({count} songs)")
    choice = input("\nWhich playlist? Number: ").strip()
    return mine[int(choice) - 1]["id"]


def _describe(t):
    e = " [E]" if t.get("explicit") else ""
    artists = ", ".join(a["name"] for a in t.get("artists", []))
    album = (t.get("album") or {}).get("name", "")
    secs = t.get("duration_ms", 0) // 1000
    return f"{t['name']}{e} — {artists}  [{album}, {secs // 60}:{secs % 60:02d}]"


def main():
    from spotify_client import Spotify

    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    do_apply = "--apply" in sys.argv

    sp = Spotify()
    playlist_id = playlist_id_from(args[0]) if args else choose_playlist(sp)
    info = sp.playlist(playlist_id)
    entries = sp.playlist_items(playlist_id)
    print(f"\n\"{info['name']}\": {len(entries)} songs")

    groups, remove, readd, desired = plan(entries)
    if not groups:
        print("No duplicates found.")
        return

    extra = sum(len(g) - 1 for g in groups)
    print(f"Found {len(groups)} song(s) with duplicates ({extra} extra copies):\n")
    for g in groups:
        print(f"  KEEP   #{g[0] + 1:<4} {_describe(track_of(entries[g[0]]))}")
        for p in g[1:]:
            print(f"  remove #{p + 1:<4} {_describe(track_of(entries[p]))}")
        print()

    if not do_apply:
        print("Nothing was changed. To remove these, run again with --apply")
        return

    if input(f"Remove {extra} extra copies from \"{info['name']}\"? Type yes: ").strip().lower() != "yes":
        print("Cancelled. Nothing was changed.")
        return

    os.makedirs(os.path.join(HERE, "backups"), exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = os.path.join(HERE, "backups", f"{playlist_id}-{stamp}.json")
    with open(backup, "w") as f:
        json.dump({"playlist": info, "entries": entries}, f, indent=1)
    print(f"Backup saved to {os.path.relpath(backup)}")

    ok, _, final = apply(sp, playlist_id, entries)
    if ok:
        print(f"Done. \"{info['name']}\" now has {len(final)} songs, no duplicates.")
    else:
        print("Finished, but the final order isn't exactly what was expected. Check the playlist; "
              "the backup has the original order.")


if __name__ == "__main__":
    main()
