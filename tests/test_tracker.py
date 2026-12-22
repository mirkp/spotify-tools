"""Offline tests: python3 -m unittest tests.test_tracker  (no Spotify login needed)."""

import argparse
import contextlib
import datetime as dt
import email.message
import io
import json
import os
import random
import tempfile
import unittest
import urllib.error
from unittest import mock

import spotify_client
import tracker

PL = "spotify:playlist:abc"


def setUpModule():
    # The tracker prints a line for every play and skip; keep that out of the test results.
    global _quiet
    _quiet = contextlib.redirect_stdout(io.StringIO())
    _quiet.__enter__()


def tearDownModule():
    _quiet.__exit__(None, None, None)


def snap(uri, progress_s, context=PL, playing=True, device="Smartphone", shuffle=True):
    return {"is_playing": playing, "progress_ms": int(progress_s * 1000), "currently_playing_type": "track",
            "device": {"type": device}, "shuffle_state": shuffle,
            "context": {"uri": context} if context else None,
            "item": {"uri": f"spotify:track:{uri}", "name": uri, "artists": [{"name": "Artist"}],
                     "duration_ms": 200_000}}


class Listen:
    """Feeds snapshots into a PlayTracker every `step` seconds and collects events."""

    def __init__(self):
        self.t = tracker.PlayTracker(PL)
        self.now = 1000.0
        self.events = []

    def play(self, uri, seconds, start=0, step=5, context=PL):
        for s in range(start, start + seconds + 1, step):
            self.at(snap(uri, s, context))

    def at(self, playing, advance=5):
        self.events += self.t.observe(self.now, playing)
        self.now += advance

    def kinds(self):
        return [(e["type"], e["name"]) for e in self.events]


class PlayTrackerTests(unittest.TestCase):
    def test_full_play_then_quick_skip(self):
        L = Listen()
        L.play("a", 180)   # listened to all of a
        L.play("b", 10)    # skipped b after 10s
        L.play("c", 5)     # c starts -> b is closed out
        self.assertEqual(L.kinds(), [("play", "a"), ("skip", "b")])

    def test_exactly_past_30s_is_a_play(self):
        L = Listen()
        L.play("a", 35)
        L.play("b", 5)
        self.assertEqual(L.kinds(), [("play", "a")])

    def test_events_say_where_they_came_from(self):
        L = Listen()
        L.play("a", 10, context="spotify:album:xyz")
        L.play("b", 100, context="spotify:album:xyz")
        L.play("c", 5)
        self.assertEqual(L.kinds(), [("skip", "a"), ("play", "b")])
        self.assertEqual({e["context"] for e in L.events}, {"spotify:album:xyz"})
        self.assertEqual(L.events[0]["duration_s"], 200)

    def test_pausing_is_not_a_skip(self):
        L = Listen()
        L.play("a", 10)
        for _ in range(20):                      # paused at 10s for a while
            L.at(snap("a", 10, playing=False))
        L.play("a", 60, start=10)                # resumed and finished
        L.play("b", 5)
        self.assertEqual(L.kinds(), [("play", "a")])

    def test_stopping_early_is_not_a_skip(self):
        L = Listen()
        L.play("a", 10)
        for _ in range(200):                     # nothing playing for a long time
            L.at(None, advance=30)
        self.assertEqual(L.kinds(), [])

    def test_play_counted_when_playback_just_ends(self):
        L = Listen()
        L.play("a", 200)
        for _ in range(30):
            L.at(None, advance=30)
        self.assertEqual(L.kinds(), [("play", "a")])

    def test_repeat_one_counts_each_play(self):
        L = Listen()
        L.play("a", 120)
        L.play("a", 120)
        L.play("b", 5)
        self.assertEqual(L.kinds(), [("play", "a"), ("play", "a")])

    def test_restarting_a_song_early_is_not_a_skip(self):
        L = Listen()
        L.play("a", 20)
        L.play("a", 60)          # hit back, started over, listened properly
        L.play("b", 5)
        self.assertEqual(L.kinds(), [("play", "a")])

    def test_no_skip_if_we_lost_track(self):
        L = Listen()
        L.play("a", 10)
        L.now += 3600            # laptop asleep
        L.play("b", 5)
        self.assertEqual(L.kinds(), [])

    def test_events_record_device_and_shuffle(self):
        L = Listen()
        for s in range(0, 61, 5):
            L.at(snap("a", s, device="Computer", shuffle=False))
        L.play("b", 5)
        self.assertEqual((L.events[0]["device"], L.events[0]["shuffle"]), ("computer", False))

    def test_ads_and_podcasts_ignored(self):
        L = Listen()
        L.at({"is_playing": True, "currently_playing_type": "ad", "item": None, "progress_ms": 0})
        L.play("a", 10)
        L.play("b", 5)
        self.assertEqual(L.kinds(), [("skip", "a")])


class ScoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old = tracker.DATA, tracker.EVENTS_PATH, tracker.OUTSIDE_PATH
        tracker.DATA = self.tmp.name
        tracker.EVENTS_PATH = os.path.join(self.tmp.name, "events.jsonl")
        tracker.OUTSIDE_PATH = os.path.join(self.tmp.name, "outside.jsonl")

    def tearDown(self):
        tracker.DATA, tracker.EVENTS_PATH, tracker.OUTSIDE_PATH = self._old
        self.tmp.cleanup()

    def test_points_add_up_and_hit_kick_level(self):
        scores = {"songs": {}}
        ev = {"uri": "spotify:track:a", "name": "a", "artists": "x", "listened_s": 5}
        tracker.apply_event(scores, {**ev, "type": "play"}, "live")
        for _ in range(11):
            song = tracker.apply_event(scores, {**ev, "type": "skip"}, "live")
        self.assertEqual(song["points"], -10)
        self.assertEqual((song["plays"], song["skips"]), (1, 11))
        with open(tracker.EVENTS_PATH) as f:
            self.assertEqual(len(f.readlines()), 12)


def _paths(tmp):
    return {"DATA": tmp, "SCORES_PATH": os.path.join(tmp, "scores.json"),
            "EVENTS_PATH": os.path.join(tmp, "events.jsonl"), "SESSIONS_PATH": os.path.join(tmp, "sessions.jsonl"),
            "REPORT_PATH": os.path.join(tmp, "report.json"), "REMOVED_PATH": os.path.join(tmp, "removed.jsonl"),
            "OUTSIDE_PATH": os.path.join(tmp, "outside.jsonl")}


def _hist(name, played_at, context):
    return {"played_at": played_at, "context": {"uri": context} if context else None,
            "track": {"uri": f"spotify:track:{name}", "name": name, "artists": [{"name": "x"}],
                      "duration_ms": 200_000}}


class FakeSp:
    """Plays a scripted list of 'now playing' snapshots, then acts like Ctrl+C."""

    def __init__(self, snapshots, history=()):
        self.snapshots = list(snapshots)
        self.history = list(history)
        self.history_calls = 0

    def playlist(self, pid):
        return {"id": pid, "name": "Test Mix"}

    def playlist_items(self, pid):
        names = ["a", "b", "c", "never"]
        return [{"is_local": False, "added_at": "2026-10-01T12:00:00Z",
                 "item": {"type": "track", "uri": f"spotify:track:{n}", "name": n, "duration_ms": 200_000,
                          "artists": [{"name": "Artist"}]}} for n in names]

    def request(self, method, path, params=None, body=None):
        if path == "/me/player":
            if not self.snapshots:
                raise KeyboardInterrupt
            return self.snapshots.pop(0)
        if path == "/me/player/recently-played":
            self.history_calls += 1
            return {"items": self.history}
        raise AssertionError(path)


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old = {k: getattr(tracker, k) for k in _paths(self.tmp.name)}
        for k, v in _paths(self.tmp.name).items():
            setattr(tracker, k, v)
        self._old_pid, tracker._playlist_id = tracker._playlist_id, lambda: "abc"
        self._old_time = tracker.time
        clock = {"now": 1000.0}

        class FakeTime:
            @staticmethod
            def time():
                return clock["now"]

            @staticmethod
            def sleep(s):
                clock["now"] += s

            strftime = staticmethod(self._old_time.strftime)
        tracker.time = FakeTime

    def tearDown(self):
        for k, v in self._old.items():
            setattr(tracker, k, v)
        tracker._playlist_id = self._old_pid
        tracker.time = self._old_time
        self.tmp.cleanup()

    def test_stopping_watch_writes_session_and_report(self):
        snaps = [snap("a", s) for s in range(0, 186, 5)]          # a: full play
        snaps += [snap("b", s) for s in range(0, 11, 5)]          # b: skipped at 10s
        snaps += [snap("c", s) for s in range(0, 41, 5)]          # c: closes b; c still playing at stop
        tracker.cmd_watch(FakeSp(snaps), None)

        with open(tracker.SESSIONS_PATH) as f:
            sessions = [json.loads(line) for line in f]
        self.assertEqual(len(sessions), 1)
        s = sessions[0]
        self.assertEqual((s["plays"], s["skips"]), (1, 1))
        self.assertEqual(s["listen_s"], 185 + 10)
        self.assertIn("ended", s)

        with open(tracker.REPORT_PATH) as f:
            r = json.load(f)
        self.assertEqual(r["playlist"]["name"], "Test Mix")
        self.assertEqual(r["totals"]["plays"], 1)
        self.assertEqual(r["totals"]["skips"], 1)
        self.assertEqual(r["totals"]["skip_rate"], 0.5)
        self.assertEqual(r["totals"]["listen_time"], "3m 15s")
        self.assertEqual([x["name"] for x in r["songs"]], ["a", "b"])
        self.assertEqual(r["songs"][0]["rank"], 1)
        self.assertEqual(r["songs"][1]["points"], -1)
        self.assertTrue(r["songs"][0]["in_playlist"])
        self.assertIsNotNone(r["songs"][0]["last_played"])
        self.assertIsNotNone(r["songs"][1]["last_skipped"])
        self.assertEqual(sorted(r["never_heard"]), ["c", "never"])
        self.assertEqual(r["last_session"]["plays"], 1)

    def test_songs_not_in_playlist_are_ignored(self):
        snaps = [snap("a", s) for s in range(0, 61, 5)]           # a: play
        snaps += [snap("suggested", s) for s in range(0, 6, 5)]   # Smart Shuffle song, skipped
        snaps += [snap("b", s) for s in range(0, 41, 5)]          # b: play (closes the suggestion)
        snaps += [snap("c", s) for s in range(0, 6, 5)]           # closes b
        tracker.cmd_watch(FakeSp(snaps), None)
        with open(tracker.SCORES_PATH) as f:
            scored = json.load(f)["songs"]
        self.assertEqual(sorted(scored), ["spotify:track:a", "spotify:track:b"])
        self.assertFalse(os.path.exists(tracker.OUTSIDE_PATH))  # not watched live any more

    def test_other_listening_comes_from_history_and_is_never_scored(self):
        snaps = [snap("a", s) for s in range(0, 61, 5)]                                  # a: play (playlist)
        snaps += [snap("x", s, context="spotify:album:z") for s in range(0, 101, 60)]    # x from an album
        snaps += [snap("a", s) for s in range(0, 6, 5)]                                  # back to the playlist
        history = [_hist("x", "2026-11-15T18:40:00.000Z", "spotify:album:z"),
                   _hist("a", "2026-11-15T18:30:00.000Z", PL)]
        sp = FakeSp(snaps, history)
        tracker.cmd_watch(sp, None)
        # once at the start for outside listening, once when the playlist came back on
        self.assertEqual(sp.history_calls, 2)
        with open(tracker.SCORES_PATH) as f:
            songs = json.load(f)["songs"]
        self.assertEqual(sorted(songs), ["spotify:track:a"])
        self.assertEqual(songs["spotify:track:a"]["plays"], 1)  # seen live, so history doesn't add it again
        with open(tracker.OUTSIDE_PATH) as f:
            outside = [json.loads(line) for line in f]
        self.assertEqual([(e["name"], e["type"], e["from"], e["source"]) for e in outside],
                         [("x", "play", "album", "history")])
        with open(tracker.REPORT_PATH) as f:
            r = json.load(f)
        self.assertEqual((r["songs"][0]["length_s"], r["songs"][0]["added_at"]), (200, "2026-10-01T12:00:00Z"))

    def test_played_elsewhere_suggests_repeat_favorites(self):
        def e(name, t, kind="play"):
            return {"time": t, "type": kind, "uri": name, "name": name, "artists": "x", "from": "album"}
        evs = [e("fav", "2026-10-20T10:00"), e("fav", "2026-10-21T10:00"), e("fav", "2026-10-21T11:00"),
               e("once", "2026-10-20T10:00"),
               e("meh", "2026-10-20T10:00"), e("meh", "2026-10-21T10:00"), e("meh", "2026-10-22T10:00"),
               e("meh", "2026-10-22T11:00", "skip"), e("meh", "2026-10-22T12:00", "skip"),
               e("mine", "2026-10-20T10:00"), e("mine", "2026-10-21T10:00"), e("mine", "2026-10-22T10:00")]
        found = tracker.played_elsewhere(evs, in_playlist={"mine"})
        self.assertEqual([(x["name"], x["suggest"]) for x in found], [("fav", True), ("meh", False)])
        self.assertEqual(found[0]["days"], 2)

    def test_report_leaves_out_songs_no_longer_in_playlist(self):
        scores = {"songs": {
            "spotify:track:a": {"name": "a", "artists": "x", "points": 1, "plays": 1, "skips": 0},
            "spotify:track:gone": {"name": "gone", "artists": "x", "points": -1, "plays": 0, "skips": 1},
        }}
        rows = [{"uri": "spotify:track:a", "name": "a"}, {"uri": "spotify:track:b", "name": "b"}]
        r = tracker.build_report(scores, rows)
        self.assertEqual([x["name"] for x in r["songs"]], ["a"])
        self.assertEqual(r["totals"]["skips"], 0)
        self.assertEqual(r["never_heard"], ["b"])

    def test_top_prints_compact_list(self):
        tracker.save_scores({"songs": {
            "spotify:track:a": {"name": "a", "artists": "x", "points": 1, "plays": 1, "skips": 0},
            "spotify:track:b": {"name": "b", "artists": "x", "points": 3, "plays": 3, "skips": 0},
            "spotify:track:c": {"name": "c", "artists": "x", "points": -2, "plays": 0, "skips": 2},
        }})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            tracker.cmd_top(FakeSp([]), argparse.Namespace(n=2))
        self.assertEqual(out.getvalue().splitlines(), ["1. b (+3)", "2. a (+1)"])

    def test_report_offline_still_works(self):
        scores = {"songs": {"spotify:track:a": {"name": "a", "artists": "x", "points": 2, "plays": 2, "skips": 0}}}
        r = tracker.build_report(scores)
        self.assertIsNone(r["never_heard"])
        self.assertEqual(r["songs"][0]["listen_s"], 0)   # old records without listen time still work
        self.assertEqual(r["most_played"], ["a"])


class BackfillTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old = tracker.DATA, tracker.EVENTS_PATH, tracker.OUTSIDE_PATH
        tracker.DATA = self.tmp.name
        tracker.EVENTS_PATH = os.path.join(self.tmp.name, "events.jsonl")
        tracker.OUTSIDE_PATH = os.path.join(self.tmp.name, "outside.jsonl")

    def tearDown(self):
        tracker.DATA, tracker.EVENTS_PATH, tracker.OUTSIDE_PATH = self._old
        self.tmp.cleanup()

    def test_history_plays_keep_their_real_time(self):

        class Sp:
            def request(self, *a, **k):
                return {"items": [
                    {"played_at": "2026-10-23T18:30:00.000Z", "context": {"uri": PL},
                     "track": {"uri": "spotify:track:a", "name": "a", "artists": [{"name": "x"}], "duration_ms": 200000}},
                    {"played_at": "2026-10-23T18:40:00.000Z", "context": {"uri": "spotify:album:z"},
                     "track": {"uri": "spotify:track:b", "name": "b", "artists": [{"name": "x"}], "duration_ms": 1000}},
                    {"played_at": "2026-10-23T18:50:00.000Z", "context": {"uri": PL},
                     "track": {"uri": "spotify:track:gone", "name": "g", "artists": [{"name": "x"}], "duration_ms": 1000}},
                ]}
        scores = {"songs": {}}
        n = tracker.backfill(Sp(), scores, PL, 0, in_playlist=lambda u: u != "spotify:track:gone")
        self.assertEqual(n, 1)
        with open(tracker.EVENTS_PATH) as f:
            logged = [json.loads(line) for line in f]
        expected = dt.datetime(2026, 10, 23, 18, 30, tzinfo=dt.timezone.utc).astimezone().replace(tzinfo=None)
        self.assertEqual(logged[0]["time"], expected.isoformat(timespec="seconds"))
        self.assertEqual(logged[0]["source"], "history")
        self.assertEqual(len(logged), 1)
        self.assertFalse(os.path.exists(tracker.OUTSIDE_PATH))  # left to collect_outside

    def test_outside_listening_is_collected_from_history(self):
        class Sp:
            def request(self, *a, **k):
                return {"items": [_hist("g", "2026-10-23T18:50:00.000Z", PL),
                                  _hist("b", "2026-10-23T18:40:00.000Z", "spotify:album:z"),
                                  _hist("a", "2026-10-23T18:30:00.000Z", PL)]}
        n = tracker.collect_outside(Sp(), PL, 0, in_playlist=lambda u: u != "spotify:track:g")
        self.assertEqual(n, 2)
        with open(tracker.OUTSIDE_PATH) as f:
            outside = [json.loads(line) for line in f]
        self.assertEqual([(e["name"], e["from"]) for e in outside], [("b", "album"), ("g", "smart shuffle")])


class SortTests(unittest.TestCase):
    def check(self, current, desired):
        cur = list(current)
        moves = tracker.sort_moves(current, desired)
        for frm, to in moves:
            tracker.apply_move(cur, frm, to)
        self.assertEqual(cur, desired)
        return moves

    def test_random_orders(self):
        rng = random.Random(1)
        for n in [0, 1, 2, 3, 5, 40, 173]:
            for _ in range(30):
                current = list(range(n))
                desired = current[:]
                rng.shuffle(desired)
                moves = self.check(current, desired)
                rank = {k: i for i, k in enumerate(desired)}
                lis = len(tracker._longest_increasing([rank[k] for k in current]))
                self.assertEqual(len(moves), n - lis)  # the fewest single moves possible

    def test_one_song_dropping_to_bottom_is_one_move(self):
        current = list(range(173))
        self.assertEqual(len(self.check(current, current[1:] + [0])), 1)

    def test_one_song_rising_to_top_is_one_move(self):
        current = list(range(173))
        self.assertEqual(len(self.check(current, [172] + current[:-1])), 1)

    def test_already_sorted_needs_no_moves(self):
        self.assertEqual(tracker.sort_moves([1, 2, 3], [1, 2, 3]), [])

    def test_spotify_move_semantics(self):
        items = list("abcde")
        tracker.apply_move(items, 0, 5)   # docs example: first item to the end
        self.assertEqual(items, list("bcdea"))
        items = list("abcde")
        tracker.apply_move(items, 4, 0)   # docs example: last item to the start
        self.assertEqual(items, list("eabcd"))


class FastSortTests(unittest.TestCase):
    def rows(self, n, local_at=None):
        return [{"pos": i, "uri": None if i == local_at else f"spotify:track:{i}", "points": 0, "plays": 0}
                for i in range(n)]

    def test_fast_sort_replaces_then_appends_in_order(self):
        calls = []

        class Sp:
            def request(self, method, path, params=None, body=None):
                calls.append((method, body["uris"]))
        rows = self.rows(173)
        ranked = rows[::-1]
        orig_input, tracker.input = getattr(tracker, "input", None), lambda _: "yes"
        try:
            self.assertTrue(tracker._sort_by_replacing(Sp(), "pid", rows, ranked))
        finally:
            del tracker.input
        self.assertEqual([m for m, _ in calls], ["PUT", "POST"])
        self.assertEqual(calls[0][1] + calls[1][1], [r["uri"] for r in ranked])

    def test_fast_sort_refuses_local_files(self):
        rows = self.rows(5, local_at=2)
        with self.assertRaises(SystemExit):
            tracker._sort_by_replacing(None, "pid", rows, rows[::-1])



class NotifyTests(unittest.TestCase):
    def test_phone_push_only_when_a_topic_is_set(self):
        sent = []
        fake = mock.MagicMock()
        fake.__enter__.return_value.read.return_value = b""
        def urlopen(req, timeout):
            sent.append((req.full_url, req.data))
            return fake
        with mock.patch.object(tracker.sys, "platform", "linux"), \
                mock.patch.object(tracker.urllib.request, "urlopen", urlopen):
            with mock.patch.object(tracker, "_load_json", lambda p: {"playlist_id": "x"}):
                tracker._notify("Song hit -5 points.")
            with mock.patch.object(tracker, "_load_json", lambda p: {"ntfy_topic": "secret-topic"}):
                tracker._notify("Song hit -5 points.")
        self.assertEqual(sent, [("https://ntfy.sh/secret-topic", b"Song hit -5 points.")])


class RateLimitTests(unittest.TestCase):
    """Spotify can say "too many requests, wait 3 hours". That must not freeze the tracker silently."""

    def _client(self, retry_after_s, then=b"{}"):
        sp = object.__new__(spotify_client.Spotify)
        sp.token = {"access_token": "t", "expires_at": float("inf")}
        calls = []

        def urlopen(req, timeout):
            calls.append(req.full_url)
            if len(calls) == 1:
                headers = email.message.Message()
                headers["Retry-After"] = str(retry_after_s)
                raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", headers, io.BytesIO(b""))
            return mock.MagicMock(__enter__=lambda s: io.BytesIO(then), __exit__=lambda *a: False)
        return sp, calls, urlopen

    def test_long_wait_raises_instead_of_sleeping(self):
        sp, calls, urlopen = self._client(11_700)
        with mock.patch.object(spotify_client.urllib.request, "urlopen", urlopen), \
                mock.patch.object(spotify_client.time, "sleep") as sleep:
            with self.assertRaises(spotify_client.RateLimited) as caught:
                sp.request("GET", "/me/player")
        self.assertEqual(caught.exception.wait_s, 11_701)
        sleep.assert_not_called()
        self.assertEqual(len(calls), 1)

    def test_short_wait_is_slept_through(self):
        sp, calls, urlopen = self._client(2, then=b'{"ok": 1}')
        with mock.patch.object(spotify_client.urllib.request, "urlopen", urlopen), \
                mock.patch.object(spotify_client.time, "sleep") as sleep:
            self.assertEqual(sp.request("GET", "/me/player"), {"ok": 1})
        sleep.assert_called_once_with(3)

    def test_rate_limit_keeps_the_last_good_report(self):
        class Limited:
            def playlist(self, pid):
                raise spotify_client.RateLimited(600)
        with mock.patch.object(tracker, "_playlist_id", return_value="abc"):
            with self.assertRaises(spotify_client.RateLimited):
                tracker.write_report(Limited(), {"songs": {}, "last_poll": None})


class PollIntervalTests(unittest.TestCase):
    def test_fast_only_in_a_songs_first_30_seconds(self):
        self.assertEqual(tracker.poll_interval(snap("a", 29), PL), tracker.POLL_PLAYING_S)
        self.assertEqual(tracker.poll_interval(snap("a", 31), PL), tracker.POLL_LATE_S)
        self.assertEqual(tracker.poll_interval(snap("a", 192), PL), 9)      # 200s song: check right at its end
        self.assertEqual(tracker.poll_interval(snap("a", 199), PL), tracker.POLL_PLAYING_S)

    def test_pauses_are_watched_for_a_while(self):
        paused = snap("a", 10, playing=False)
        self.assertEqual(tracker.poll_interval(paused, PL, paused_for_s=60), tracker.POLL_PAUSED_S)
        self.assertEqual(tracker.poll_interval(paused, PL, paused_for_s=tracker.PAUSE_WATCH_S),
                         tracker.POLL_IDLE_S)

    def test_slow_when_the_playlist_isnt_on(self):
        self.assertEqual(tracker.poll_interval(snap("a", 10, context="spotify:album:x"), PL),
                         tracker.POLL_IDLE_S)
        self.assertEqual(tracker.poll_interval(None, PL), tracker.POLL_IDLE_S)

    def test_skip_right_after_a_long_pause_still_counts(self):
        t = tracker.PlayTracker(PL)
        t.observe(0, snap("a", 5))
        t.observe(tracker.POLL_IDLE_S, snap("a", 5, playing=False))   # paused, checked once a minute
        events = t.observe(tracker.POLL_IDLE_S * 2, snap("b", 1))       # unpaused and skipped right away
        self.assertEqual([e["type"] for e in events], ["skip"])

    def test_regular_checks_never_count_as_a_gap(self):
        slowest = max(tracker.POLL_PLAYING_S, tracker.POLL_IDLE_S)
        self.assertGreater(tracker.GAP_S, slowest + 30)  # room for slow responses too


class PlaylistMembersTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.reads = 0
        test = self

        class Sp:
            def playlist_items(self, pid):
                test.reads += 1
                return FakeSp([]).playlist_items(pid)
        self.members = tracker.PlaylistMembers(Sp(), "abc", clock=lambda: self.now)

    def test_reads_the_playlist_once_then_reuses_it(self):
        self.assertIn("spotify:track:a", self.members)
        self.now += 30
        self.assertIn("spotify:track:b", self.members)
        self.assertEqual(self.reads, 1)

    def test_unknown_song_is_looked_up_once_not_every_minute(self):
        self.assertIn("spotify:track:a", self.members)                   # first read
        self.now += tracker.PlaylistMembers.NEW_SONG_S + 1
        self.assertNotIn("spotify:track:suggested", self.members)       # maybe just added: read again
        for _ in range(5):
            self.now += tracker.PlaylistMembers.NEW_SONG_S + 1
            self.assertNotIn("spotify:track:suggested", self.members)   # known to be absent: no more reads
        self.assertEqual(self.reads, 2)

    def test_refreshes_after_a_while_and_history_uses_the_last_copy(self):
        self.members.contains("spotify:track:a")
        self.now += tracker.PlaylistMembers.REFRESH_S + 1
        self.assertTrue(self.members.contains("spotify:track:a", fresh=False))
        self.assertEqual(self.reads, 1)
        self.assertTrue(self.members.contains("spotify:track:a"))
        self.assertEqual(self.reads, 2)

if __name__ == "__main__":
    unittest.main()
