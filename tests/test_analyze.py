"""Offline tests: python3 -m unittest tests.test_analyze"""

import datetime
import json
import tempfile
import unittest

import analyze


def song(uri, name, points, plays, skips):
    return {"uri": uri, "name": name, "artists": "Artist", "points": points, "plays": plays, "skips": skips}


def report(songs):
    return {"playlist": {"id": "p", "name": "music", "songs": len(songs) + 1}, "rules": {"flag_at_points": -5},
            "totals": {"songs_heard": len(songs), "songs_never_heard": 1, "flagged": 0, "skip_rate": 0.3},
            "songs": songs}


def ev(t, kind, uri, secs, source="live"):
    return {"time": t, "type": kind, "uri": uri, "listened_s": secs, "source": source}


def named(e, name, artist):
    return {**e, "name": name, "artists": artist}


class RangeTests(unittest.TestCase):
    NOW = datetime.datetime(2026, 10, 31, 20, 0)

    def rep(self, uris):
        return report([song(u, u, 0, 0, 0) for u in uris])

    def test_windows_and_comparisons(self):
        evs = [named(ev("2026-10-31T18:00:00", "play", "a", 200), "a", "A"),      # in short, week, month
               named(ev("2026-10-27T12:00:00", "skip", "a", 1), "a", "A"),         # in week, month
               named(ev("2026-10-20T12:00:00", "play", "a", 200), "a", "A"),       # previous week
               named(ev("2026-10-20T12:05:00", "play", "gone", 200), "gone", "Z")]  # not in playlist
        rep = self.rep(["a"])
        short = analyze.range_report(rep, evs, "short", self.NOW)
        self.assertEqual(short["activity"]["plays"], 1)
        self.assertEqual(short["comparison"]["activity"]["plays"], 1)  # "your usual" = everything before
        week = analyze.range_report(rep, evs, "week", self.NOW)
        self.assertEqual((week["activity"]["plays"], week["activity"]["skips"]), (1, 1))
        self.assertEqual(week["comparison"]["activity"]["plays"], 1)
        self.assertTrue(week["window_fully_covered"])
        month = analyze.range_report(rep, evs, "month", self.NOW)
        self.assertFalse(month["window_fully_covered"])  # data only starts Oct 20
        self.assertEqual(analyze.range_report(rep, evs, "all", self.NOW)["activity"]["plays"], 2)

    def test_empty_window_says_so(self):
        evs = [named(ev("2026-10-20T12:00:00", "play", "a", 200), "a", "A")]
        r = analyze.range_report(self.rep(["a"]), evs, "short", self.NOW)
        self.assertEqual(r["status"], "no listening in this window")

    def test_short_spots_unusual_mood_and_streaks(self):
        evs = []
        for d in range(1, 6):  # usually: always play artist W
            evs.append(named(ev(f"2026-10-2{d}T14:00:00", "play", "w", 200), "w", "W"))
        evs += [named(ev("2026-10-31T17:00:00", "skip", "w", 1), "w", "W"),
                named(ev("2026-10-31T17:00:20", "skip", "x", 1), "x", "X"),
                named(ev("2026-10-31T17:00:40", "skip", "w", 1), "w", "W"),
                named(ev("2026-10-31T17:05:00", "play", "y", 200), "y", "Y")]
        r = analyze.range_report(self.rep(["w", "x", "y"]), evs, "short", self.NOW)["insights"]
        self.assertEqual(r["artists_unusual_for_you"][0]["artist"], "W")
        self.assertEqual(r["streaks"]["longest_skip_streak"], 3)
        self.assertEqual(r["streaks"]["flick_bursts"], 1)
        self.assertEqual(r["first_time_these_came_up"], ["x", "y"])
        self.assertEqual(len(r["sessions"]), 1)

    def test_week_recap(self):
        evs = [named(ev(f"2026-10-{d}T14:00:00", "play", "hit", 200), "hit", "H") for d in (26, 27, 28)]
        evs += [named(ev(f"2026-10-{d}T15:00:00", "skip", "meh", 1), "meh", "M") for d in (26, 27)]
        r = analyze.range_report(self.rep(["hit", "meh"]), evs, "week", self.NOW)["insights"]
        self.assertEqual(r["on_repeat"], ["hit"])
        self.assertEqual(r["risers"][0]["song"], "hit")
        self.assertEqual(r["fallers"][0]["song"], "meh")
        self.assertEqual(r["most_skipped"][0]["song"], "meh")


class ExtraInsightTests(unittest.TestCase):
    def seq(self, kinds, start="2026-10-31T12:00:00", gap_min=3, names=None):
        t0 = datetime.datetime.fromisoformat(start)
        return [named(ev((t0 + datetime.timedelta(minutes=gap_min * i)).isoformat(), k,
                         (names[i] if names else f"s{i}"), 1 if k == "skip" else 200),
                      names[i] if names else f"s{i}", "A") for i, k in enumerate(kinds)]

    def test_rescue_songs(self):
        evs = self.seq(["skip", "skip", "skip", "play"], names=["a", "b", "c", "comfort"])
        self.assertEqual(analyze.rescue_songs(evs), [{"song": "comfort", "times": 1}])

    def test_burnout(self):
        evs = self.seq(["play", "play", "skip", "skip"], gap_min=60 * 24, names=["tired"] * 4)
        self.assertEqual(analyze.burnout(evs)[0]["song"], "tired")

    def test_hidden_gems_exclude_picked_songs(self):
        evs = [{**e, "shuffle": True} for e in self.seq(["play", "play"], names=["gem", "gem"])] + \
            self.seq(["play", "play"], start="2026-10-31T13:00:00", names=["unknown", "unknown"]) + \
            [{**e, "shuffle": False} for e in self.seq(["play", "play"], start="2026-10-31T15:00:00",
                                                        names=["picked", "picked"])]
        self.assertEqual([g["song"] for g in analyze.hidden_gems(evs)], ["gem"])

    def test_rotation(self):
        evs = self.seq(["play"] * 6, names=["a", "a", "a", "a", "b", "c"])
        r = analyze.rotation(evs, 10)
        self.assertEqual((r["songs_making_half_of_plays"], r["played_at_least_once_pct"]), (1, 30))

    def test_session_fatigue(self):
        evs = self.seq(["play"] * 10 + ["skip"] * 10, gap_min=6)  # one 2-hour session, pickier later
        f = analyze.session_fatigue(evs)
        self.assertEqual(f["1-2 hours"]["skip_rate"], 1.0)


class TraitTests(unittest.TestCase):
    def month(self):
        """30 days: Fav always played; Moody half skipped; Faded loved early, skipped lately;
        NightOwl mostly at 11pm; a stale history fill-in that must not count as night."""
        evs = []
        start = datetime.datetime(2026, 10, 1)
        for d in range(30):
            day = start + datetime.timedelta(days=d)
            t = lambda h, m=0: (day + datetime.timedelta(hours=h, minutes=m)).isoformat()
            evs.append({**ev(t(14), "play", "fav", 200), "artists": "Fav", "name": "f"})
            evs.append({**ev(t(15), "skip" if d % 2 else "play", "moody%d" % (d % 3), 3), "artists": "Moody",
                        "name": "m%d" % (d % 3)})
            evs.append({**ev(t(16), "skip" if d >= 20 else "play", "faded", 2), "artists": "Faded", "name": "fd"})
            evs.append({**ev(t(23), "play", "night", 200), "artists": "NightOwl", "name": "n"})
            evs.append({**ev(t(13), "play", "night", 200), "artists": "NightOwl", "name": "n"}) if d % 5 == 0 else None
        evs = [e for e in evs if e]
        evs.append({**ev("2026-10-05T23:30:00", "play", "fav", 200, source="history"), "artists": "Fav", "name": "f"})
        return sorted(evs, key=lambda e: e["time"])

    def test_traits(self):
        tr = analyze.traits(self.month(), datetime.datetime(2026, 10, 31))
        self.assertIn("Fav", [r["artist"] for r in tr["reliable_favorite_artists"]])
        self.assertIn("Moody", [r["artist"] for r in tr["mood_dependent_artists"]])
        night = [r for r in tr["time_of_day_leans"] if r["artist"] == "NightOwl"]
        self.assertEqual(night[0]["part_of_day"], "late night (10-5)")
        self.assertNotIn("Fav", [r["artist"] for r in tr["time_of_day_leans"]])  # stale history ignored
        cooling = [r["artist"] for r in tr["trends"]["artists"]["skipping_more_now"]]
        self.assertEqual(cooling, ["Faded"])

    def test_trends_wait_for_enough_history(self):
        evs = [e for e in self.month() if e["time"] < "2026-10-08"]
        tr = analyze.traits(evs, datetime.datetime(2026, 10, 8))
        self.assertIn("not enough history", tr["trends"]["status"])

class NewDataTests(unittest.TestCase):
    NOW = datetime.datetime(2026, 12, 31, 12, 0)

    def rep(self):
        songs = [{**song("short", "short", 0, 0, 0), "length_s": 120, "added_at": "2026-12-20T12:00:00Z"},
                 {**song("long", "long", 0, 0, 0), "length_s": 300, "added_at": "2026-11-20T12:00:00Z"},
                 {**song("mid", "mid", 0, 0, 0), "length_s": 200, "added_at": "2026-09-01T12:00:00Z"}]
        return report(songs)

    def test_length_and_song_age(self):
        evs = []
        for d in range(20):
            day = f"2026-12-{d + 10:02d}T"
            evs.append(ev(day + "10:00:00", "skip", "long", 2))
            evs.append(ev(day + "11:00:00", "play", "mid", 200))
            evs.append(ev(day + "12:00:00", "play", "short", 120))
        rep = self.rep()
        lengths = analyze.by_length(evs, rep)
        self.assertEqual(lengths["over 4:30"]["skip_rate"], 1.0)
        self.assertEqual(lengths["under 2:30"]["skip_rate"], 0.0)
        ages = analyze.by_song_age(evs, rep)
        self.assertEqual(ages["2-8 weeks"]["skip_rate"], 1.0)  # long
        self.assertEqual(ages["2+ months"]["skip_rate"], 0.0)  # mid
        self.assertNotIn("first 2 weeks", ages)   # short: only 10 events after it was added
        self.assertFalse(analyze.added_dates_reset(rep))
        fresh = analyze.new_additions(evs, rep, self.NOW)
        self.assertEqual((fresh["added_lately"], fresh["how_they_are_doing"][0]["song"]), (1, "short"))

    def test_reset_dates_are_noticed(self):
        rep = report([{**song(u, u, 0, 0, 0), "added_at": "2026-10-26T15:00:00Z"} for u in "abcdef"] +
                     [{**song("e", "e", 0, 0, 0), "added_at": "2026-09-01T12:00:00Z"}])
        self.assertTrue(analyze.added_dates_reset(rep))

    def test_rank_changes(self):
        # now: up 3 (played 3x lately), steady 2, down -1 (skipped 2x lately), new 1 (added Dec 30)
        songs = [song("up", "up", 3, 3, 0), song("steady", "steady", 2, 2, 0), song("down", "down", -1, 0, 1),
                 {**song("new", "new", 1, 1, 0), "added_at": "2026-12-30T12:00:00Z"}]
        songs += [song(f"f{i}", f"f{i}", 0, 0, 0) for i in range(6)]
        evs = [ev("2026-12-01T10:00:00", "play", "steady", 200), ev("2026-12-01T10:05:00", "play", "steady", 200),
               ev("2026-12-01T10:10:00", "play", "down", 200)]
        evs += [ev(f"2026-12-{d}T10:00:00", "play", "up", 200) for d in (28, 29, 30)]
        evs += [ev(f"2026-12-{d}T11:00:00", "skip", "down", 1) for d in (28, 29)]
        evs += [ev("2026-12-30T13:00:00", "play", "new", 200)]
        r = analyze.rank_changes(report(songs), evs, datetime.datetime(2026, 12, 25), top=2, min_move=2)
        # before: steady 2, down 1, then everyone at 0 (ties by name, so "up" was 9th)
        self.assertEqual([(x["song"], x["rank"], x["was"]) for x in r["top"]], [("up", 1, 9), ("steady", 2, 1)])
        self.assertEqual(r["left_top"][0]["song"], "down")
        self.assertEqual((r["climbs"][0]["points_were"], r["climbs"][0]["points"]), (0, 3))
        self.assertEqual((r["drops"][0]["song"], r["drops"][0]["was"], r["drops"][0]["rank"]), ("down", 2, 10))
        self.assertEqual(r["new_since"], ["new"])
        self.assertEqual(r["bottom"][-1]["song"], "down")
        too_early = analyze.rank_changes(report(songs), evs, datetime.datetime(2026, 11, 1))
        self.assertIn("status", too_early)

    def test_save_ranking(self):
        songs = [song("a", "a", 1, 1, 0), song("b", "b", 4, 4, 0)]
        with tempfile.TemporaryDirectory() as d:
            path = analyze.save_ranking(report(songs), d, self.NOW)
            with open(path) as f:
                saved = json.load(f)
        self.assertTrue(path.endswith("2026-12-31-1200.json"))
        self.assertEqual([(r["rank"], r["song"]) for r in saved["songs"]], [(1, "b"), (2, "a")])

    def test_played_elsewhere_in_week(self):
        out = [{**named(ev(f"2026-12-{d}T10:00:00", "play", "x", 200), "x", "X"), "from": "album"}
               for d in (28, 29, 30)]
        out.append({**named(ev("2026-11-01T10:00:00", "play", "old", 200), "old", "O"), "from": "album"})
        evs = [named(ev("2026-12-30T09:00:00", "play", "short", 120), "short", "S")]
        r = analyze.range_report(self.rep(), evs, "week", self.NOW, outside=out)["insights"]["played_elsewhere"]
        self.assertEqual(r["plays_outside_playlist"], 3)  # the November play is outside the window
        self.assertTrue(r["songs_you_keep_playing"][0]["suggest"])


if __name__ == "__main__":
    unittest.main()
