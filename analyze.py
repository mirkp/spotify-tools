"""Crunch the tracker data into stats for an insights summary, for a chosen time range.

    python3 analyze.py short    # last 6 hours, compared with your usual
    python3 analyze.py week     # last 7 days, compared with the 7 days before (default)
    python3 analyze.py month    # last 30 days, compared with the 30 days before
    python3 analyze.py all      # everything, compared with how you started

Reads server-data/ (copied from the server by server/pull.sh) and prints one JSON object.
Only songs currently in the playlist count; listening elsewhere (outside.jsonl) is used only to
suggest songs you might want to add. Each range has its own set of insights, tuned to how
much can honestly be said about that much listening.
"""

import collections
import datetime
import json
import os
import sys

from tracker import played_elsewhere

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "server-data")

RANGES = {"short": datetime.timedelta(hours=6), "week": datetime.timedelta(days=7),
          "month": datetime.timedelta(days=30), "all": None}
ALIASES = {"today": "short", "day": "short", "now": "short", "session": "short", "medium": "week",
           "weekly": "week", "long": "month", "monthly": "month", "extra-long": "all", "xl": "all",
           "alltime": "all", "all-time": "all", "everything": "all"}
SESSION_GAP = datetime.timedelta(minutes=20)  # a longer break than this starts a new listening session


# --- small helpers ------------------------------------------------------------

def _read_jsonl(path):
    if not os.path.exists(path):
        return []
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


def _rate(skips, plays):
    return round(skips / (plays + skips), 2) if plays + skips else None


def _hours(seconds):
    return round(seconds / 3600, 1)


def _t(e):
    return datetime.datetime.fromisoformat(e["time"])


def _part_of_day(hour):
    if 5 <= hour < 12:
        return "morning (5-12)"
    if 12 <= hour < 17:
        return "afternoon (12-5)"
    if 17 <= hour < 22:
        return "evening (5-10)"
    return "late night (10-5)"


def _live(events):
    """Tracked as they happened. History fill-ins only ever contain plays, so they'd hide skips."""
    return [e for e in events if e.get("source") != "history"]


def _timed(e):
    """Events whose time is when the song was really played (older history fill-ins aren't)."""
    return e.get("source") != "history" or e.get("real_time")


def _first_artist(e):
    return (e.get("artists") or "?").split(",")[0].strip()


def _group(events, key):
    out = collections.defaultdict(list)
    for e in events:
        out[key(e)].append(e)
    return out


def _skip_stats(evs):
    plays = sum(e["type"] == "play" for e in evs)
    skips = len(evs) - plays
    return {"plays": plays, "skips": skips, "skip_rate": _rate(skips, plays)}


def _song_line(s):
    return {"name": s["name"], "artists": s["artists"], "points": s["points"], "plays": s["plays"],
            "skips": s["skips"]}


def activity(events):
    """Headline numbers for a stretch of time. Skip rate uses live events only."""
    live = _live(events)
    return {
        "plays": sum(e["type"] == "play" for e in events),
        "skips": sum(e["type"] == "skip" for e in events),
        "skip_rate": _skip_stats(live)["skip_rate"],
        "listen_hours": _hours(sum(e.get("listened_s") or 0 for e in events)),
        "different_songs": len({e["uri"] for e in events}),
        "different_artists": len({_first_artist(e) for e in events}),
        "sessions": len(sessions(live)),
        "from_history_pct": round(100 * (len(events) - len(live)) / len(events)) if events else None,
    }


def sessions(live):
    """Split live events into listening sessions wherever there's a break of 20+ minutes."""
    out = []
    for e in sorted(live, key=lambda e: e["time"]):
        if out and _t(e) - _t(out[-1][-1]) <= SESSION_GAP:
            out[-1].append(e)
        else:
            out.append([e])
    return out


def _session_rows(live):
    rows = []
    for s in sessions(live):
        start = _t(s[0]) - datetime.timedelta(seconds=s[0].get("listened_s") or 0)
        rows.append({"start": start.isoformat(timespec="minutes"), "end": s[-1]["time"][:16],
                     "minutes": round((_t(s[-1]) - start).total_seconds() / 60), **_skip_stats(s)})
    return rows


# --- insight builders (each returns plain data; the skill turns it into words) -----------

def skip_streaks(live):
    """Longest run of skips in a row, and bursts of 3+ skips inside a minute (flicking past songs)."""
    longest, run, bursts = [], [], 0
    for e in sorted(live, key=lambda e: e["time"]):
        if e["type"] == "skip":
            run.append(e)
            if len(run) > len(longest):
                longest = list(run)
        else:
            run = []
    ordered = [e for e in sorted(live, key=lambda e: e["time"]) if e["type"] == "skip"]
    i = 0
    while i < len(ordered):
        j = i
        while j + 1 < len(ordered) and _t(ordered[j + 1]) - _t(ordered[i]) <= datetime.timedelta(seconds=60):
            j += 1
        if j - i + 1 >= 3:
            bursts += 1
            i = j + 1
        else:
            i += 1
    return {"longest_skip_streak": len(longest),
            "longest_streak_at": longest[0]["time"][:16] if longest else None,
            "longest_streak_songs": [e["name"] for e in longest][:8],
            "flick_bursts": bursts}


def rescue_songs(live):
    """Songs that ended a run of 3+ skips: what you settle on when nothing's landing."""
    found, run = collections.Counter(), 0
    for e in sorted(live, key=lambda e: e["time"]):
        if e["type"] == "skip":
            run += 1
        else:
            if run >= 3:
                found[e["name"]] += 1
            run = 0
    return [{"song": s, "times": n} for s, n in found.most_common(5)]


def session_fatigue(live):
    """Skip rate by how far into a listening session you are (do you get pickier as you go?)."""
    buckets = collections.defaultdict(list)
    for s in sessions(live):
        start = _t(s[0])
        for e in s:
            m = (_t(e) - start).total_seconds() / 60
            buckets["0-30 min" if m < 30 else "30-60 min" if m < 60 else "1-2 hours" if m < 120 else "2+ hours"].append(e)
    order = ["0-30 min", "30-60 min", "1-2 hours", "2+ hours"]
    return {k: {**_skip_stats(buckets[k]), "events": len(buckets[k])} for k in order if len(buckets[k]) >= 10}


def burnout(live):
    """Songs you used to play through but skip lately: possible overplay."""
    out = []
    for name, evs in _group(live, lambda e: e["name"]).items():
        if len(evs) < 4:
            continue
        evs = sorted(evs, key=lambda e: e["time"])
        half = len(evs) // 2
        early, late = _skip_stats(evs[:half]), _skip_stats(evs[half:])
        if early["skip_rate"] <= 0.34 and late["skip_rate"] >= 0.67:
            out.append({"song": name, "artists": evs[0].get("artists"), "early": early, "lately": late})
    return out


def hidden_gems(live):
    """Songs you always let play when shuffle serves them but have never picked yourself.

    Needs shuffle info, which older events (from before the tracker recorded it) don't have.
    """
    out = []
    for name, evs in _group([e for e in live if e.get("shuffle") is not None], lambda e: e["name"]).items():
        st = _skip_stats(evs)
        picked = any(e["shuffle"] is False for e in evs)
        if st["plays"] >= 2 and st["skips"] == 0 and not picked:
            out.append({"song": name, "artists": evs[0].get("artists"), "plays": st["plays"]})
    return sorted(out, key=lambda r: -r["plays"])[:8]


def rotation(events, playlist_size):
    """How concentrated your listening is: how few songs make up half your plays."""
    counts = sorted(collections.Counter(e["name"] for e in events if e["type"] == "play").values(), reverse=True)
    total, running, n = sum(counts), 0, 0
    for c in counts:
        if running >= total / 2:
            break
        running += c
        n += 1
    return {"songs_played": len(counts), "songs_making_half_of_plays": n if total else 0,
            "playlist_size": playlist_size,
            "played_at_least_once_pct": round(100 * len(counts) / playlist_size) if playlist_size else None}


def skip_style(live):
    """How fast you skip: instant flicks vs giving a song a chance."""
    secs = [e.get("listened_s") or 0 for e in live if e["type"] == "skip"]
    if not secs:
        return None
    return {"skips": len(secs), "instant_0_1s_pct": round(100 * sum(s <= 1 for s in secs) / len(secs)),
            "quick_2_9s_pct": round(100 * sum(2 <= s < 10 for s in secs) / len(secs)),
            "gave_it_a_chance_10s_plus_pct": round(100 * sum(s >= 10 for s in secs) / len(secs)),
            "songs_given_a_chance_then_skipped": sorted({e["name"] for e in live
                                                         if e["type"] == "skip" and (e.get("listened_s") or 0) >= 15})[:8]}


def peak_hours(events):
    timed = [e for e in events if _timed(e)]
    if len(timed) < 20:
        return None
    hours = collections.Counter(int(e["time"][11:13]) for e in timed)
    return [{"hour": f"{h:02d}:00", "events": n} for h, n in hours.most_common(3)]


def by_part_of_day(events):
    parts = _group([e for e in events if _timed(e)], lambda e: _part_of_day(int(e["time"][11:13])))
    return {k: {**_skip_stats(_live(v)), "events": len(v)} for k, v in sorted(parts.items())}


def _song_facts(report):
    """uri -> (length in seconds, when it was added to the playlist as local time)."""
    out = {}
    for s in report["songs"]:
        added = s.get("added_at")
        if added:
            added = datetime.datetime.fromisoformat(added.replace("Z", "+00:00")).astimezone().replace(tzinfo=None)
        out[s["uri"]] = (s.get("length_s"), added)
    return out


def added_dates_reset(report):
    """True when lots of songs share one "date added", meaning a fast sort or re-add reset them,
    so song-age stats can't be trusted for those songs."""
    stamps = collections.Counter((s.get("added_at") or "")[:13] for s in report["songs"] if s.get("added_at"))
    top = stamps.most_common(1)[0][1] if stamps else 0
    return top >= 5 and top >= 0.25 * sum(stamps.values())


def _bucketed(live, bucket, order, min_events=15):
    groups = _group([e for e in live if bucket(e)], bucket)
    out = {k: _skip_stats(groups[k]) for k in order if len(groups.get(k, ())) >= min_events}
    return out if len(out) >= 2 else None


def by_length(live, report):
    """Skip rate by song length: do long songs wear on you?"""
    facts = _song_facts(report)

    def bucket(e):
        secs = e.get("duration_s") or facts.get(e["uri"], (None, None))[0]
        if not secs:
            return None
        return "under 2:30" if secs < 150 else "2:30-3:30" if secs < 210 else "3:30-4:30" if secs < 270 else "over 4:30"
    return _bucketed(live, bucket, ["under 2:30", "2:30-3:30", "3:30-4:30", "over 4:30"])


def by_song_age(live, report):
    """Skip rate by how long a song had been in the playlist when it came up (the honeymoon effect)."""
    facts = _song_facts(report)

    def bucket(e):
        added = facts.get(e["uri"], (None, None))[1]
        if not added or added > _t(e):
            return None
        days = (_t(e) - added).days
        return "first 2 weeks" if days < 14 else "2-8 weeks" if days < 56 else "2+ months"
    return _bucketed(live, bucket, ["first 2 weeks", "2-8 weeks", "2+ months"])


def new_additions(win, report, now, days=14):
    """How the songs added in the last two weeks are doing."""
    facts = _song_facts(report)
    since = now - datetime.timedelta(days=days)
    fresh = {uri for uri, (_, added) in facts.items() if added and added >= since}
    if not fresh:
        return None
    by_uri = _group([e for e in _live(win) if e["uri"] in fresh], lambda e: e["uri"])
    names = {s["uri"]: s["name"] for s in report["songs"]}
    heard = [{"song": names[u], **_skip_stats(evs)} for u, evs in by_uri.items()]
    return {"added_lately": len(fresh), "how_they_are_doing": sorted(heard, key=lambda r: r["skip_rate"]),
            "not_come_up_yet": len(fresh - set(by_uri))}


def elsewhere(outside, report):
    """Listening outside the playlist (never scored): songs you keep coming back to, and where from."""
    if not outside:
        return None
    in_playlist = {s["uri"] for s in report["songs"]}
    other = [e for e in outside if e.get("uri") not in in_playlist]
    return {"plays_outside_playlist": sum(e["type"] == "play" for e in other),
            "from": collections.Counter(e.get("from", "other") for e in other).most_common(),
            "songs_you_keep_playing": played_elsewhere(other, in_playlist)[:10]}


def artist_shifts(win, prev, min_plays=4):
    """Artists taking a bigger or smaller share of your plays than in the previous period."""
    def shares(evs):
        plays = [e for e in evs if e["type"] == "play"]
        c = collections.Counter(_first_artist(e) for e in plays)
        return c, len(plays) or 1
    now_c, now_n = shares(win)
    then_c, then_n = shares(prev)
    out = []
    for a in set(now_c) | set(then_c):
        if max(now_c[a], then_c[a]) < min_plays:
            continue
        now_s, then_s = 100 * now_c[a] / now_n, 100 * then_c[a] / then_n
        if abs(now_s - then_s) >= 4:
            out.append({"artist": a, "share_now_pct": round(now_s), "share_before_pct": round(then_s),
                        "plays_now": now_c[a], "plays_before": then_c[a]})
    return sorted(out, key=lambda r: -(r["share_now_pct"] - r["share_before_pct"]))


def traits(events, now):
    """All-time-style listening personality plus recent-vs-earlier trends for the given events.

    Skip rates use only live events. Time-of-day uses only events with a real play time.
    """
    live = _live(events)
    timed = [e for e in events if _timed(e)]

    artist_rows = []
    for artist, evs in _group(live, _first_artist).items():
        st = _skip_stats(evs)
        st.update(artist=artist, events=len(evs),
                  songs_played=len({e["uri"] for e in evs if e["type"] == "play"}),
                  songs_skipped=len({e["uri"] for e in evs if e["type"] == "skip"}))
        artist_rows.append(st)
    artist_rows.sort(key=lambda r: -r["events"])

    baseline = collections.Counter(_part_of_day(int(e["time"][11:13])) for e in timed)
    total = sum(baseline.values()) or 1
    time_leans, time_dependent_skips = [], []
    for artist, evs in _group(timed, _first_artist).items():
        if len(evs) < 6:
            continue
        parts = collections.Counter(_part_of_day(int(e["time"][11:13])) for e in evs)
        for part, n in parts.items():
            share, usual = n / len(evs), baseline[part] / total
            if n >= 3 and usual and share / usual >= 1.75:
                time_leans.append({"artist": artist, "part_of_day": part, "events": len(evs),
                                   "share_pct": round(100 * share), "your_usual_pct": round(100 * usual)})
    for artist, evs in _group(live, _first_artist).items():
        for part in {_part_of_day(int(e["time"][11:13])) for e in evs}:
            inside = [e for e in evs if _part_of_day(int(e["time"][11:13])) == part]
            outside = [e for e in evs if _part_of_day(int(e["time"][11:13])) != part]
            if len(inside) >= 3 and len(outside) >= 3:
                a, b = _skip_stats(inside)["skip_rate"], _skip_stats(outside)["skip_rate"]
                if abs(a - b) >= 0.4:
                    time_dependent_skips.append({"artist": artist, "part_of_day": part, "skip_rate_then": a,
                                                 "skip_rate_other_times": b,
                                                 "events_then": len(inside), "events_other": len(outside)})

    def breakdown(key, min_events):
        return {k: {**_skip_stats(v), "events": len(v)} for k, v in sorted(_group(live, key).items(), key=str)
                if k is not None and len(v) >= min_events}

    picked = collections.Counter(e["name"] for e in live if e.get("shuffle") is False and e["type"] == "play")

    first = _t(events[0]) if events else now
    span = (now - first).days
    if span < 21:
        trends = {"status": f"not enough history yet: {span} days in range, trends need about 21"}
    else:
        cut = (now - datetime.timedelta(days=14)).isoformat()
        earlier_days, recent_days = max(span - 14, 1), 14

        def compare(key, label):
            cooling, warming, more, less = [], [], [], []
            for k, evs in _group(live, key).items():
                e_, r_ = [e for e in evs if e["time"] < cut], [e for e in evs if e["time"] >= cut]
                if len(e_) >= 3 and len(r_) >= 3:
                    a, b = _skip_stats(e_)["skip_rate"], _skip_stats(r_)["skip_rate"]
                    row = {label: k, "skip_rate_before": a, "skip_rate_recent": b,
                           "events_before": len(e_), "events_recent": len(r_)}
                    if b - a >= 0.4:
                        cooling.append(row)
                    elif a - b >= 0.4:
                        warming.append(row)
            for k, evs in _group(events, key).items():
                pe = sum(e["type"] == "play" and e["time"] < cut for e in evs) / earlier_days
                pr = sum(e["type"] == "play" and e["time"] >= cut for e in evs) / recent_days
                if max(pe * earlier_days, pr * recent_days) >= 4:
                    row = {label: k, "plays_per_week_before": round(7 * pe, 1),
                           "plays_per_week_recent": round(7 * pr, 1)}
                    if pr >= 2 * pe:
                        more.append(row)
                    elif pr <= pe / 2:
                        less.append(row)
            return {"skipping_more_now": cooling, "skipping_less_now": warming,
                    "playing_more_now": more, "playing_less_now": less}

        trends = {"recent_window": "last 14 days", "artists": compare(_first_artist, "artist"),
                  "songs": compare(lambda e: e["name"], "song")}

    return {
        "rules_of_thumb": "artists need 5+ live events; time-of-day needs 6+; trends need 3+ events in each window",
        "reliable_favorite_artists": [r for r in artist_rows if r["events"] >= 5 and r["skip_rate"] <= 0.1],
        "mood_dependent_artists": [r for r in artist_rows if r["events"] >= 6 and 0.35 <= r["skip_rate"] <= 0.65
                                   and r["songs_played"] >= 2 and r["songs_skipped"] >= 2],
        "mostly_skipped_artists": [r for r in artist_rows if r["events"] >= 5 and r["skip_rate"] >= 0.75],
        "time_of_day_leans": sorted(time_leans, key=lambda r: -r["share_pct"]),
        "skips_depend_on_time_of_day": time_dependent_skips,
        "by_device": breakdown(lambda e: e.get("device"), 5),
        "by_shuffle": breakdown(lambda e: None if e.get("shuffle") is None else ("on" if e["shuffle"] else "off"), 5),
        "played_with_shuffle_off": [{"song": n, "plays": c} for n, c in picked.most_common(10) if c >= 2],
        "by_weekday": breakdown(lambda e: _t(e).strftime("%a"), 10),
        "trends": trends,
    }


# --- per-range insight sets ---------------------------------------------------

def short_insights(win, before):
    """A few hours: about this session and your mood right now, measured against your usual."""
    live, base = _live(win), _live(before)
    usual = {a: _skip_stats(evs) for a, evs in _group(base, _first_artist).items() if len(evs) >= 4}
    unusual_artists, working = [], []
    for a, evs in _group(live, _first_artist).items():
        st = _skip_stats(evs)
        if len(evs) >= 2 and a in usual and abs(st["skip_rate"] - usual[a]["skip_rate"]) >= 0.34:
            unusual_artists.append({"artist": a, "now": st, "usually_skip_rate": usual[a]["skip_rate"]})
        if st["plays"] >= 2 and st["skips"] == 0:
            working.append({"artist": a, "plays": st["plays"]})

    song_usual = {n: _skip_stats(evs) for n, evs in _group(base, lambda e: e["name"]).items() if len(evs) >= 2}
    against_type = {}
    for e in live:
        u = song_usual.get(e["name"])
        if u and ((e["type"] == "play" and u["skip_rate"] >= 0.67) or (e["type"] == "skip" and u["skip_rate"] <= 0.2)):
            against_type.setdefault((e["name"], e["type"]), {"song": e["name"], "today": e["type"],
                                                             "usually_skip_rate": u["skip_rate"]})
    against_type = list(against_type.values())

    first_seen = {}
    for e in sorted(before + win, key=lambda e: e["time"]):
        first_seen.setdefault(e["uri"], e)
    new_to_you = sorted({e["name"] for e in win if first_seen[e["uri"]] is e})

    ordered = sorted(live, key=lambda e: e["time"])
    halves = None
    if len(ordered) >= 8:
        h = len(ordered) // 2
        halves = {"first_half_skip_rate": _skip_stats(ordered[:h])["skip_rate"],
                  "second_half_skip_rate": _skip_stats(ordered[h:])["skip_rate"]}

    part_now = collections.Counter(_part_of_day(int(e["time"][11:13])) for e in live).most_common(1)
    usual_same_time = None
    if part_now:
        p = part_now[0][0]
        same = [e for e in base if _part_of_day(int(e["time"][11:13])) == p]
        if len(same) >= 10:
            usual_same_time = {"part_of_day": p, **_skip_stats(same)}

    return {
        "sessions": _session_rows(live),
        "streaks": skip_streaks(live),
        "artists_unusual_for_you": unusual_artists,
        "artists_working_right_now": sorted(working, key=lambda r: -r["plays"]),
        "songs_against_type": against_type[:8],
        "first_time_these_came_up": new_to_you[:10],
        "getting_pickier_or_settling": halves,
        "your_usual_at_this_time_of_day": usual_same_time,
        "devices": {k: _skip_stats(v) for k, v in _group(live, lambda e: e.get("device")).items() if k},
    }


def week_insights(win, prev, report, history, now=None, outside=()):
    """A week: a recap. What you played most, what rose and fell, your best and worst days."""
    live = _live(win)
    by_song = _group(win, lambda e: e["name"])
    net = sorted(((n, sum(1 if e["type"] == "play" else -1 for e in evs), evs) for n, evs in by_song.items()),
                 key=lambda r: -r[1])
    days = []
    for d, evs in sorted(_group(win, lambda e: e["time"][:10]).items()):
        days.append({"date": d, "weekday": _t(evs[0]).strftime("%a"), **activity(evs)})
    rated = [d for d in days if d["plays"] + d["skips"] >= 8 and d["skip_rate"] is not None]
    weekend = [e for e in live if _t(e).weekday() >= 5]
    weekday = [e for e in live if _t(e).weekday() < 5]
    first_seen = {}
    for e in history:  # everything, oldest first
        first_seen.setdefault(e["uri"], e["time"])
    return {
        "most_played": [{"song": n, "plays": sum(e["type"] == "play" for e in evs),
                         "skips": sum(e["type"] == "skip" for e in evs)}
                        for n, _, evs in sorted(net, key=lambda r: -sum(e["type"] == "play" for e in r[2]))[:8]
                        if sum(e["type"] == "play" for e in evs) >= 2],
        "most_skipped": [{"song": n, "skips": s} for n, s in collections.Counter(
            e["name"] for e in live if e["type"] == "skip").most_common(8) if s >= 2],
        "risers": [{"song": n, "net_points_this_week": p} for n, p, _ in net[:5] if p > 0],
        "fallers": [{"song": n, "net_points_this_week": p} for n, p, _ in net[::-1][:5] if p < 0],
        "artist_of_the_week": collections.Counter(_first_artist(e) for e in win if e["type"] == "play").most_common(3),
        "artist_shifts_vs_last_week": artist_shifts(win, prev, min_plays=3),
        "days": days,
        "best_day": min(rated, key=lambda d: d["skip_rate"])["date"] if rated else None,
        "roughest_day": max(rated, key=lambda d: d["skip_rate"])["date"] if rated else None,
        "weekday_vs_weekend": {"weekday": _skip_stats(weekday), "weekend": _skip_stats(weekend)}
        if len(weekday) >= 10 and len(weekend) >= 10 else None,
        "on_repeat": sorted((n for n, evs in by_song.items() if sum(e["type"] == "play" for e in evs) >= 3),
                            key=lambda n: -sum(e["type"] == "play" for e in by_song[n]))[:10],
        "first_heard_this_week": len([u for u, t in first_seen.items() if t >= win[0]["time"]]) if win else 0,
        "streaks": skip_streaks(live),
        "close_to_flag": [_song_line(s) for s in report["songs"]
                          if report["rules"]["flag_at_points"] < s["points"] <= report["rules"]["flag_at_points"] + 2],
        "flagged": [_song_line(s) for s in report["songs"] if s["points"] <= report["rules"]["flag_at_points"]],
        "new_additions": new_additions(win, report, now or datetime.datetime.now()),
        "played_elsewhere": elsewhere(outside, report),
    }


def month_insights(win, prev, report, now, outside=()):
    """A month: your taste. Habits, mood artists, shifts vs last month, rotation, burnout."""
    live = _live(win)
    longest = max(_session_rows(live), key=lambda r: r["minutes"], default=None)
    return {
        "traits": traits(win, now),
        "artist_shifts_vs_last_month": artist_shifts(win, prev),
        "by_part_of_day": by_part_of_day(win),
        "rotation": rotation(win, (report.get("playlist") or {}).get("songs")),
        "burnout_candidates": burnout(live),
        "hidden_gems": hidden_gems(live),
        "session_fatigue": session_fatigue(live),
        "rescue_songs": rescue_songs(live),
        "skip_style": skip_style(live),
        "peak_hours": peak_hours(win),
        "longest_session": longest,
        "never_came_up": (report["totals"] or {}).get("songs_never_heard"),
        "by_song_length": by_length(live, report),
        "by_time_in_playlist": by_song_age(live, report),
        "new_additions": new_additions(win, report, now),
        "played_elsewhere": elsewhere(outside, report),
    }


def all_insights(events, report, now, outside=()):
    """All time: your profile and how it's changed since you started tracking."""
    live = _live(events)
    span = (now - _t(events[0])).days if events else 0
    started = None
    if span >= 28:
        first_cut = (_t(events[0]) + datetime.timedelta(days=14)).isoformat()
        last_cut = (now - datetime.timedelta(days=14)).isoformat()
        early = [e for e in events if e["time"] < first_cut]
        late = [e for e in events if e["time"] >= last_cut]
        started = {"first_two_weeks": activity(early), "last_two_weeks": activity(late),
                   "artist_shifts": artist_shifts(late, early)}
    days_played = {n: len({e["time"][:10] for e in evs if e["type"] == "play"})
                   for n, evs in _group(events, lambda e: e["name"]).items()}
    skips_by_song = collections.Counter(e["name"] for e in live if e["type"] == "skip")
    staples = sorted(((n, d) for n, d in days_played.items() if d >= 3 and skips_by_song[n] <= 1),
                     key=lambda r: -r[1])
    return {
        "lifetime": {**activity(events), "days_tracked": span + 1,
                     "songs_heard": report["totals"]["songs_heard"],
                     "songs_never_heard": report["totals"]["songs_never_heard"]},
        "traits": traits(events, now),
        "how_you_started_vs_now": started or {"status": f"needs about 4 weeks of data; have {span + 1} days"},
        "staples": [{"song": n, "days_played": d} for n, d in staples[:10]],
        "by_part_of_day": by_part_of_day(events),
        "rotation": rotation(events, (report.get("playlist") or {}).get("songs")),
        "burnout_candidates": burnout(live),
        "hidden_gems": hidden_gems(live),
        "session_fatigue": session_fatigue(live),
        "rescue_songs": rescue_songs(live),
        "skip_style": skip_style(live),
        "peak_hours": peak_hours(events),
        "top_songs": [_song_line(s) for s in sorted(report["songs"], key=lambda s: (-s["points"], -s["plays"]))[:20]],
        "by_song_length": by_length(live, report),
        "by_time_in_playlist": by_song_age(live, report),
        "played_elsewhere": elsewhere(outside, report),
    }


def _ranks(points):
    """uri -> place in the playlist order (1 = top), from uri -> (points, plays, name).
    Same order as `tracker.py sort`, except ties after plays go by name (the playlist uses position)."""
    order = sorted(points, key=lambda u: (-points[u][0], -points[u][1], points[u][2].lower()))
    return {u: i + 1 for i, u in enumerate(order)}


def rank_changes(report, events, since, top=20, min_move=5):
    """How the ranking (the order `sort` puts the playlist in) moved since `since`.

    The old ranking is rebuilt by taking every play (+1) and skip (-1) since then back off today's
    points. Songs added since then have no old place. Most songs sit within a few points of each
    other, so one play or skip can move a mid-playlist song dozens of places."""
    if events and events[0]["time"] >= since.isoformat():
        return {"status": "tracking started after this point, so there's no earlier ranking to compare with"}
    facts = _song_facts(report)
    now = {s["uri"]: (s["points"], s["plays"], s["name"]) for s in report["songs"]}
    then = {u: list(v) for u, v in now.items() if not (facts[u][1] and facts[u][1] >= since)}
    touched = set()
    for e in events:
        if e["time"] >= since.isoformat() and e["uri"] in then:
            touched.add(e["uri"])
            then[e["uri"]][0] -= 1 if e["type"] == "play" else -1
            then[e["uri"]][1] -= e["type"] == "play"
    rank_now, rank_then = _ranks(now), _ranks({u: tuple(v) for u, v in then.items()})

    def row(u):
        return {"song": now[u][2], "rank": rank_now[u], "was": rank_then.get(u),
                "points": now[u][0], "points_were": then[u][0] if u in then else None}

    old = [u for u in then]
    moved = sorted(old, key=lambda u: rank_now[u] - rank_then[u])
    top_now = {u for u in now if rank_now[u] <= top}
    top_then = {u for u in old if rank_then[u] <= top}
    return {
        "since": since.isoformat(timespec="minutes"),
        "top": [row(u) for u in sorted(top_now, key=rank_now.get)],
        "entered_top": [row(u) for u in sorted(top_now - top_then, key=rank_now.get)],
        "left_top": [row(u) for u in sorted(top_then - top_now, key=rank_now.get)],
        # climbs and drops of songs that were actually played or skipped since then
        "climbs": [row(u) for u in moved if u in touched and rank_then[u] - rank_now[u] >= min_move][:8],
        "drops": [row(u) for u in reversed(moved) if u in touched and rank_now[u] - rank_then[u] >= min_move][:8],
        # songs high up that slid only because others passed them (they didn't come up)
        "slipped_without_playing": [row(u) for u in reversed(moved) if u not in touched and rank_then[u] <= 25
                                    and rank_now[u] - rank_then[u] >= min_move][:5],
        "bottom": [row(u) for u in sorted(now, key=rank_now.get)[-5:]],
        "new_since": sorted(now[u][2] for u in now if u not in then),
    }


def save_ranking(report, folder, now):
    """Keep a copy of the current ranking in server-data/rankings/, one file per run."""
    ranks = _ranks({s["uri"]: (s["points"], s["plays"], s["name"]) for s in report["songs"]})
    rows = sorted(({"rank": ranks[s["uri"]], "song": s["name"], "artists": s["artists"], "points": s["points"],
                    "plays": s["plays"], "skips": s["skips"], "uri": s["uri"]} for s in report["songs"]),
                  key=lambda r: r["rank"])
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, now.strftime("%Y-%m-%d-%H%M") + ".json")
    with open(path, "w") as f:
        json.dump({"saved_at": now.isoformat(timespec="seconds"), "report_generated_at": report.get("generated_at"),
                   "songs": rows}, f, indent=1, ensure_ascii=False)
    return path


# --- putting it together --------------------------------------------------------

def range_report(report, events, rng, now=None, outside=()):
    """`outside` is listening from outside the playlist (outside.jsonl), used only for suggestions."""
    now = now or datetime.datetime.now()
    in_playlist = {s["uri"] for s in report["songs"]}
    events = sorted((e for e in events if e.get("uri") in in_playlist), key=lambda e: e["time"])
    if not events:
        return {"range": rng, "status": "no listening data yet"}
    first = _t(events[0])

    if rng == "all":
        start, win, prev = first, events, []
        comparison_label = "how you started (first two weeks vs last two weeks)"
    else:
        start = now - RANGES[rng]
        win = [e for e in events if e["time"] >= start.isoformat()]
        prev_start = start - RANGES[rng] if rng != "short" else first
        prev = [e for e in events if prev_start.isoformat() <= e["time"] < start.isoformat()]
        comparison_label = {"short": "your usual (everything before this window)",
                            "week": "the 7 days before", "month": "the 30 days before"}[rng]

    out = {
        "range": rng,
        "analyzed_at": now.isoformat(timespec="seconds"),
        "window": {"from": start.isoformat(timespec="minutes"), "to": now.isoformat(timespec="minutes")},
        "data_since": first.isoformat(timespec="minutes"),
        "window_fully_covered": first <= start,
        "playlist": report.get("playlist"),
        "flag_at_points": report["rules"]["flag_at_points"],
        "activity": activity(win),
        "comparison": {"label": comparison_label, "activity": activity(prev) if prev else None},
        "added_dates_reset": added_dates_reset(report),
    }
    outside = [e for e in outside if rng == "all" or e["time"] >= start.isoformat()]
    if not win:
        out["status"] = "no listening in this window"
        return out
    if rng == "short":
        out["insights"] = short_insights(win, prev)
    elif rng == "week":
        out["insights"] = week_insights(win, prev, report, events, now, outside)
    elif rng == "month":
        out["insights"] = month_insights(win, prev, report, now, outside)
    else:
        out["insights"] = all_insights(events, report, now, outside)
    # "all" has no earlier window of its own, so its ranking compares with two weeks ago
    out["rank_changes"] = rank_changes(report, events, now - datetime.timedelta(days=14) if rng == "all" else start)
    return out


def main():
    args = [a.lower() for a in sys.argv[1:] if not a.startswith("-")]
    rng = ALIASES.get(args[0], args[0]) if args else "week"
    if rng not in RANGES:
        raise SystemExit(f"Unknown range '{args[0]}'. Use: short, week, month or all.")
    report_path = os.path.join(DATA, "report.json")
    if not os.path.exists(report_path):
        raise SystemExit("No server-data/report.json. Run: bash server/pull.sh")
    with open(report_path) as f:
        report = json.load(f)
    if report.get("playlist") is None:
        raise SystemExit("The report was made without playlist info (server offline?). Run server/pull.sh again.")
    result = range_report(report, _read_jsonl(os.path.join(DATA, "events.jsonl")), rng,
                          outside=_read_jsonl(os.path.join(DATA, "outside.jsonl")))
    if "--no-save" not in sys.argv:
        result["ranking_saved_to"] = os.path.relpath(
            save_ranking(report, os.path.join(DATA, "rankings"), datetime.datetime.now()), HERE)
    print(json.dumps(result, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
